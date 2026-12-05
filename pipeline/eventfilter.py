"""Exclusion filter for non-crowd event listings at whitelisted venues.

The venue whitelist answers "does this venue matter?"; this module
answers "is this listing actually a crowd event?". Ticketmaster attaches
non-event inventory to major venues — facility tours, parking passes,
hotel/VIP packages — and because scoring uses venue capacity as the
attendance proxy, a daily stadium tour would otherwise be weighted like
a sold-out game (the observed failure: "Rogers Centre Ballpark Tours"
was the highest-impact "event" of the week, every day).

Rules live in ``config/event_filters.json`` — one global file, because
the rules are TM-taxonomy based rather than city-specific; every
configured city gets the same hygiene. Two rule kinds:

* ``exclude_classifications``: a list of {field: value} objects matched
  (case-insensitively) against the event's primary TM classification.
  An event is excluded when EVERY field in a rule matches. Fields:
  segment, genre, subGenre, type, subType.
* ``exclude_name_patterns``: case-insensitive substrings matched against
  the event name.

``collapse_same_start`` runs after the exclusion filter: listings at the
same venue with the same start time count as one crowd (a game listed
twice, a multi-day pass beside the game). Different start times are
never merged.

A missing or malformed config file disables filtering (fail-open: an
extra tour listing is a smaller error than an empty forecast). Every
exclusion is logged with its rule so the operator can audit what the
filter ate after any run.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from typing import Any

from .config import CONFIG_DIR

log = logging.getLogger("pipeline.eventfilter")

FILTERS_PATH = CONFIG_DIR / "event_filters.json"

_CLASSIFICATION_FIELDS = ("segment", "genre", "subGenre", "type", "subType")


def load_filters() -> dict[str, Any]:
    """Load config/event_filters.json. Returns an empty ruleset if missing."""
    empty = {"exclude_classifications": [], "exclude_name_patterns": []}
    if not FILTERS_PATH.exists():
        return empty
    try:
        data = json.loads(FILTERS_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        log.error("[filter] %s unreadable (%s); filtering disabled", FILTERS_PATH, exc)
        return empty
    if not isinstance(data, dict):
        log.error("[filter] %s is not a JSON object; filtering disabled", FILTERS_PATH)
        return empty
    return {
        "exclude_classifications": [
            r for r in (data.get("exclude_classifications") or [])
            if isinstance(r, dict)
        ],
        "exclude_name_patterns": [
            p.strip().lower() for p in (data.get("exclude_name_patterns") or [])
            if isinstance(p, str) and p.strip()
        ],
    }


def _classification_values(event: dict) -> dict[str, str]:
    """Flatten the event's primary TM classification to lowercase values."""
    cl = (event.get("classifications") or [{}])[0]
    if not isinstance(cl, dict):
        return {}
    out: dict[str, str] = {}
    for field in _CLASSIFICATION_FIELDS:
        name = ((cl.get(field) or {}).get("name") or "").strip().lower()
        if name:
            out[field] = name
    return out


def _matches_rule(values: dict[str, str], rule: dict) -> bool:
    """True when every non-underscore field in the rule matches the event."""
    checked = False
    for field, want in rule.items():
        if field.startswith("_"):
            continue  # _reason and friends are documentation, not criteria
        if not isinstance(want, str):
            return False
        checked = True
        if values.get(field, "") != want.strip().lower():
            return False
    return checked


def exclusion_reason(event: dict, filters: dict[str, Any]) -> str | None:
    """Return a short human-readable reason if the event is excluded, else None."""
    name = (event.get("name") or "").lower()
    for pattern in filters["exclude_name_patterns"]:
        if pattern in name:
            return f"name contains {pattern!r}"
    values = _classification_values(event)
    for rule in filters["exclude_classifications"]:
        if _matches_rule(values, rule):
            crit = {k: v for k, v in rule.items() if not k.startswith("_")}
            return f"classification matches {crit}"
    return None


def apply(events: list[dict]) -> list[dict]:
    """Return the events that survive the exclusion filter, logging the rest."""
    filters = load_filters()
    if not filters["exclude_classifications"] and not filters["exclude_name_patterns"]:
        return events

    kept: list[dict] = []
    excluded: Counter[str] = Counter()
    reasons: dict[str, str] = {}
    for ev in events:
        reason = exclusion_reason(ev, filters)
        if reason is None:
            kept.append(ev)
        else:
            ev_name = ev.get("name") or "(unnamed)"
            excluded[ev_name] += 1
            reasons.setdefault(ev_name, reason)

    if excluded:
        for ev_name, count in excluded.most_common():
            log.info(
                "[filter] excluded %r ×%d — %s", ev_name, count, reasons[ev_name],
            )
        log.info(
            "[filter] %d of %d whitelisted listings excluded as non-crowd events",
            sum(excluded.values()), len(events),
        )
    return kept


def _start_key(event: dict) -> str | None:
    """The event's start as listed: UTC dateTime, else localDate + localTime."""
    start = (event.get("dates") or {}).get("start") or {}
    if start.get("dateTime"):
        return start["dateTime"]
    if start.get("localDate"):
        return f"{start['localDate']}T{start.get('localTime') or ''}"
    return None


def _primary_segment(event: dict) -> str:
    cl = (event.get("classifications") or [{}])[0]
    if not isinstance(cl, dict):
        return ""
    return ((cl.get("segment") or {}).get("name") or "").strip().lower()


def collapse_same_start(events: list[dict], venue_key) -> list[dict]:
    """One crowd per venue per start time.

    Two listings at the same venue with the same start time are one
    audience: a game listed twice, or a multi-day pass listed beside the
    single game. Only the first is kept, preferring one whose segment is
    not Miscellaneous; every listing at one venue scores the same
    capacity, so which copy survives doesn't change the numbers.

    Listings with DIFFERENT start times are always kept, even when their
    crowd windows overlap: an early and a late show (7:00 and 9:30 PM)
    are two audiences, and a 1:30 PM + 7:00 PM doubleheader is two
    crowds. ``venue_key(event)`` returns the whitelist venue id, or None
    to leave the listing alone.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    order: list[dict | tuple[str, str]] = []
    for ev in events:
        venue = venue_key(ev)
        start = _start_key(ev)
        if venue is None or start is None:
            order.append(ev)
            continue
        key = (venue, start)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(ev)

    kept: list[dict] = []
    collapsed = 0
    for item in order:
        if isinstance(item, dict):
            kept.append(item)
            continue
        listings = groups[item]
        best = next(
            (ev for ev in listings if _primary_segment(ev) != "miscellaneous"),
            listings[0],
        )
        kept.append(best)
        for ev in listings:
            if ev is best:
                continue
            collapsed += 1
            log.info(
                "[filter] collapsed %r into %r — same venue and start time",
                ev.get("name") or "(unnamed)", best.get("name") or "(unnamed)",
            )
    if collapsed:
        log.info(
            "[filter] %d listings collapsed into another at the same venue and start",
            collapsed,
        )
    return kept
