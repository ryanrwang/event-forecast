"""Tests for the five verdict levels and the one-time archive re-score.

The levels, on the day's busyness peak:
Quiet < 5 <= Light < 18 <= Moderate < 30 <= Busy < 50 <= Severe.
The re-score: one crowd per venue + start, rebuilt from the live curve
math, and running it twice changes nothing.
"""

from __future__ import annotations

import copy
from zoneinfo import ZoneInfo

import pytest

from pipeline import rescore_history, scoring

TZ = ZoneInfo("America/Toronto")


@pytest.mark.parametrize("peak, label", [
    (0, "Quiet"), (4.99, "Quiet"),
    (5, "Light"), (8.78, "Light"), (17.99, "Light"),
    (18, "Moderate"), (21.4, "Moderate"), (29.99, "Moderate"),
    (30, "Busy"), (49.99, "Busy"),
    (50, "Severe"), (104.6, "Severe"),
])
def test_verdict_label_five_levels(peak, label):
    assert scoring.verdict_label(peak) == label


def test_thresholds_ship_the_moderate_line_and_keep_t3_as_severe():
    assert scoring.THRESHOLDS == {"T1": 5.0, "TM": 18.0, "T2": 30.0, "T3": 50.0}


def _row(id_, name, segment="Sports", start="2026-12-07T19:30:00-05:00"):
    return {
        "id": id_, "name": name, "venue_id": "scotiabank-arena",
        "category": "arena_sports", "segment": segment,
        "start_local": start, "end_local": "2026-12-07T22:30:00-05:00",
        "impact": 21.63, "peak_intensity": 21.4,
    }


def _day(events):
    return {
        "date": "2026-12-07", "verdict": "Severe", "score": 86.52,
        "peak_bucket": 0, "peak_value": 0, "buckets": 104,
        "thresholds": {"T1": 5.0, "T2": 30.0, "T3": 65.0},
        "timeline": [0.0] * 104, "event_count": len(events),
        "avoid_windows": [
            {"event_id": e["id"], "kind": "arrival", "from_minute": 1110,
             "to_minute": 1185, "from_bucket": 74, "to_bucket": 79}
            for e in events
        ],
        "events": events,
    }


def test_rescore_drops_add_ons_and_their_windows():
    day = _day([
        _row("plus1", "Raptors Fan Access Plus Ups - Post-Game Court Experience", "Miscellaneous"),
        _row("game", "Toronto Raptors vs. Charlotte Hornets"),
        _row("plus2", "Raptors Fan Access Plus Ups - On-Court Flag Bearer", "Miscellaneous"),
    ])
    out, removed = rescore_history.rescore_day(day, TZ)
    assert [e["id"] for e in out["events"]] == ["game"]
    assert {e["id"] for e in removed} == {"plus1", "plus2"}
    assert [w["event_id"] for w in out["avoid_windows"]] == ["game"]
    assert out["score"] == 21.63
    assert out["verdict"] == "Moderate"
    assert out["event_count"] == 1
    assert out["thresholds"]["TM"] == 18.0
    assert 20 < out["peak_value"] < 22


def test_rescore_keeps_early_and_late_shows():
    early = _row("a", "Show", "Arts & Theatre", "2026-12-07T19:00:00-05:00")
    late = _row("b", "Show", "Arts & Theatre", "2026-12-07T21:30:00-05:00")
    out, removed = rescore_history.rescore_day(_day([early, late]), TZ)
    assert removed == []
    assert [e["id"] for e in out["events"]] == ["a", "b"]


def test_rescore_is_idempotent():
    day = _day([_row("game", "Game"), _row("dup", "Game")])
    once, _ = rescore_history.rescore_day(day, TZ)
    twice, removed = rescore_history.rescore_day(copy.deepcopy(once), TZ)
    assert removed == []
    assert twice == once


def test_rescore_rates_by_peak_not_by_sum():
    # An afternoon game and an evening game at different venues never
    # overlap: the sum is Busy-sized, the curve's peak is one arena.
    afternoon = _row("a", "Matinee", start="2026-12-07T13:00:00-05:00")
    afternoon["end_local"] = "2026-12-07T16:00:00-05:00"
    evening = _row("b", "Night game")
    evening["venue_id"] = "coca-cola-coliseum"
    out, _ = rescore_history.rescore_day(_day([afternoon, evening]), TZ)
    assert out["score"] > 30
    assert out["peak_value"] < 30
    assert out["verdict"] == "Moderate"
