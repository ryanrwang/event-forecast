"""Tests for the add-on and duplicate-listing rules (pipeline.eventfilter).

Ticketmaster lists add-ons ("Leafs Fan Access Plus Ups: Fanboni", poster
add-ons) at the same venue and time as the game or concert. Each one used
to score the venue's full capacity, so one Leafs night counted as four or
five arena crowds. The invariants here: add-ons are excluded, copies at
the same venue and start collapse to one crowd, and real second shows and
doubleheaders are never merged.
"""

from __future__ import annotations

from pipeline import eventfilter


def _event(name, start="2026-12-08T00:30:00Z", venue="scotiabank-arena",
           segment="Sports", type_="Game", sub_type="Regular Season"):
    return {
        "name": name,
        "dates": {"start": {"dateTime": start}},
        "classifications": [{
            "segment": {"name": segment},
            "genre": {"name": "Undefined"},
            "type": {"name": type_},
            "subType": {"name": sub_type},
        }],
        "_venue": venue,
    }


def _venue(ev):
    return ev.get("_venue")


def test_upsell_add_ons_are_excluded_by_the_shipped_rules():
    filters = eventfilter.load_filters()
    plus_up = _event(
        "Raptors Fan Access Plus Ups - On-Court Flag Bearer",
        segment="Miscellaneous", type_="Upsell", sub_type="Special Entry",
    )
    poster = _event(
        "Mt. Joy - Signed Poster Add-on",
        segment="Miscellaneous", type_="Upsell", sub_type="Merchandise Voucher",
    )
    assert eventfilter.exclusion_reason(plus_up, filters)
    assert eventfilter.exclusion_reason(poster, filters)


def test_real_events_classified_miscellaneous_are_kept():
    # Raffi at Massey Hall is Miscellaneous / Undefined in TM — a real crowd.
    filters = eventfilter.load_filters()
    raffi = _event("Raffi", segment="Miscellaneous", type_="Undefined", sub_type="Undefined")
    game = _event("Toronto Raptors vs. Charlotte Hornets")
    assert eventfilter.exclusion_reason(raffi, filters) is None
    assert eventfilter.exclusion_reason(game, filters) is None


def test_same_venue_same_start_collapses_to_one_crowd():
    a = _event("Toronto Marlies vs. Cleveland Monsters", venue="coca-cola-coliseum")
    b = _event("Toronto Marlies vs. Cleveland Monsters", venue="coca-cola-coliseum")
    kept = eventfilter.collapse_same_start([a, b], _venue)
    assert kept == [a]


def test_collapse_prefers_the_main_event_over_a_miscellaneous_copy():
    extra = _event("Some add-on we have no rule for", segment="Miscellaneous", type_="Undefined")
    game = _event("Toronto Raptors vs. Charlotte Hornets")
    kept = eventfilter.collapse_same_start([extra, game], _venue)
    assert kept == [game]


def test_early_and_late_shows_are_two_crowds():
    early = _event("Daniel Sloss: BITTER", start="2026-11-21T00:00:00Z", venue="massey-hall")
    late = _event("Daniel Sloss: BITTER", start="2026-11-21T02:30:00Z", venue="massey-hall")
    assert eventfilter.collapse_same_start([early, late], _venue) == [early, late]


def test_doubleheader_and_other_venues_are_kept():
    marlies = _event("Toronto Marlies vs. Chicago Wolves", start="2026-11-21T18:30:00Z")
    leafs = _event("Toronto Maple Leafs v Columbus Blue Jackets", start="2026-11-22T00:00:00Z")
    coliseum = _event("Show at the same time elsewhere", start="2026-11-22T00:00:00Z",
                      venue="coca-cola-coliseum")
    kept = eventfilter.collapse_same_start([marlies, leafs, coliseum], _venue)
    assert kept == [marlies, leafs, coliseum]


def test_listings_without_a_venue_or_start_pass_through():
    no_venue = _event("No venue", venue=None)
    no_start = _event("No start")
    no_start["dates"] = {}
    kept = eventfilter.collapse_same_start([no_venue, no_start], _venue)
    assert kept == [no_venue, no_start]


def test_local_date_and_time_key_when_no_datetime():
    a = _event("A", venue="massey-hall")
    b = _event("A again", venue="massey-hall")
    for ev in (a, b):
        ev["dates"] = {"start": {"localDate": "2026-12-05", "localTime": "19:00:00"}}
    assert eventfilter.collapse_same_start([a, b], _venue) == [a]
