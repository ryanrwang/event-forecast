"""One-time re-score of the archive (2026-12-04).

Archived days written before the add-on fix counted Ticketmaster
add-ons ("Fan Access Plus Ups", poster add-ons) and duplicate listings
as extra crowds, and all of them used the old four verdict levels. This
rewrites each archived day the way the pipeline would model it today:

* listings at the same venue and start time collapse to one crowd, the
  same rule as ``eventfilter.collapse_same_start`` (the archive keeps no
  TM classification type, but every Upsell add-on shares its game's
  venue and start, so this one rule removes all of them);
* score, timeline, peak and per-event peak intensity are rebuilt from
  the surviving events' start, end and category with the live
  ``timecurves`` math (checked to reproduce every stored timeline to
  rounding before the rewrite);
* avoid windows of removed listings are dropped;
* verdict and thresholds use the current five levels, rated on the
  timeline peak like the live pipeline.

Kept events' own fields (curve, stations, during windows) are untouched,
and no new field is added, so a record stays a field-subset of the live
shape. Safe to run twice: a re-scored day re-scores to itself.

    python -m pipeline.rescore_history            # rewrite history/
    python -m pipeline.rescore_history --dry-run  # report only
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import history, scoring, timecurves
from .config import load_cities_list, load_city_config


def collapse_events(events: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split archived event rows into (kept, removed): one per venue + start."""
    groups: dict[tuple, list[dict]] = {}
    order: list = []
    for ev in events:
        venue, start = ev.get("venue_id"), ev.get("start_local")
        if not venue or not start:
            order.append(ev)
            continue
        key = (venue, start)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(ev)

    kept: list[dict] = []
    removed: list[dict] = []
    for item in order:
        if isinstance(item, dict):
            kept.append(item)
            continue
        rows = groups[item]
        best = next(
            (r for r in rows if (r.get("segment") or "").lower() != "miscellaneous"),
            rows[0],
        )
        kept.append(best)
        removed.extend(r for r in rows if r is not best)
    return kept, removed


def _score(events: list[dict]) -> float:
    """peak_proxy exactly as scoring.daily_verdict computes it."""
    total = 0.0
    for ev in events:
        impact = ev.get("impact")
        if impact is None:
            continue
        try:
            hour = datetime.fromisoformat(ev["start_local"]).hour
        except (KeyError, TypeError, ValueError):
            hour = 19
        total += float(impact) * scoring._tod_weight(hour)
    return round(total, 2)


def rescore_day(day: dict, tz: ZoneInfo) -> tuple[dict, list[dict]]:
    """Return (re-scored record, removed event rows) for one archived day."""
    kept, removed = collapse_events(day.get("events") or [])

    # Exact curves for the survivors, from their own start / end / category.
    modeled = copy.deepcopy(kept)
    timecurves.build_event_curves(modeled, day["date"], tz)
    timeline = timecurves.build_daily_timeline(modeled)
    buckets = day.get("buckets") or len(day.get("timeline") or [])
    timeline = (timeline + [0.0] * buckets)[:buckets]
    peak_bucket, peak_value = timecurves.pick_peak_bucket(timeline)
    timecurves.annotate_peak_intensity(modeled, peak_bucket)

    events = []
    for row, model in zip(kept, modeled):
        row = dict(row)
        if "peak_intensity" in row:
            row["peak_intensity"] = history._r(model.get("peak_intensity"))
        events.append(row)

    removed_ids = {ev.get("id") for ev in removed}
    score = _score(kept)
    out = dict(day)
    out.update({
        "verdict": scoring.verdict_label(round(peak_value, 3)),
        "score": history._r(score),
        "peak_bucket": peak_bucket,
        "peak_value": history._r(peak_value),
        "thresholds": {k: history._r(v) for k, v in scoring.THRESHOLDS.items()},
        "timeline": [history._r(v) for v in timeline],
        "event_count": len(events),
        "avoid_windows": [
            w for w in (day.get("avoid_windows") or [])
            if w.get("event_id") not in removed_ids
        ],
        "events": events,
    })
    return out, removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pipeline.rescore_history")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    for city_id in load_cities_list():
        tz = ZoneInfo(load_city_config(city_id)["timezone"])
        before: Counter[str] = Counter()
        after: Counter[str] = Counter()
        removed_total = 0
        for month in history.list_months(city_id):
            path = history.month_path(city_id, month)
            data = json.loads(path.read_text(encoding="utf-8"))
            days = data.get("days") or []
            new_days = []
            for day in days:
                new_day, removed = rescore_day(day, tz)
                before[day.get("verdict")] += 1
                after[new_day["verdict"]] += 1
                removed_total += len(removed)
                if day.get("verdict") != new_day["verdict"] or removed:
                    print(
                        f"{city_id} {day['date']}: {day.get('verdict')} {day.get('score')}"
                        f" -> {new_day['verdict']} {new_day['score']}"
                        f" ({len(removed)} listings removed)"
                    )
                new_days.append(new_day)
            if not args.dry_run:
                history.upsert_days(city_id, new_days)
        print(f"{city_id}: {removed_total} listings removed")
        print(f"{city_id}: before {dict(before)}")
        print(f"{city_id}: after  {dict(after)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
