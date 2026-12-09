# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A jump's destination and its refusals (orthostudio.live.jump): along the SimBrief route from the
aircraft's point on it, straight ahead without a plan, never behind or past the route's end."""

from __future__ import annotations

import math

import pytest

from orthostudio.live.flightplan import FlightPlan
from orthostudio.live.jump import (
    JumpRefusedError,
    destination,
    refusal,
    too_low_for_ground,
)

# due north along 6° E, a point every degree: TOC at 46, TOD at 49
PLAN = FlightPlan(
    "LSGG-EDDF",
    [(45.0, 6.0), (46.0, 6.0), (47.0, 6.0), (48.0, 6.0), (49.0, 6.0), (50.0, 6.0)],
    "1",
    ["LSGG", "TOC", "ABC", "DEF", "TOD", "EDDF"],
)
KM_PER_DEG = 111.32


def test_ten_miles_before_the_top_of_descent_and_a_point_ahead() -> None:
    to = destination("tod", None, PLAN, 46.5, 6.0, 0.0, 230.0)
    assert to.lat == pytest.approx(49.0 - 18.52 / KM_PER_DEG, abs=0.01)  # 10 NM before it
    assert (to.lon, to.name) == (6.0, "TOD -10 NM")
    assert to.track_deg == pytest.approx(0.0, abs=0.5)
    with pytest.raises(JumpRefusedError) as e:  # already less than 10 NM before it
        destination("tod", None, PLAN, 48.9, 6.0, 0.0, 230.0)
    assert e.value.code == "tod-near"
    with pytest.raises(JumpRefusedError) as e:  # past it: none ahead
        destination("tod", None, PLAN, 49.5, 6.0, 0.0, 230.0)
    assert e.value.code == "no-tod"
    assert destination("point", 3, PLAN, 46.5, 6.0, 0.0, 230.0).name == "DEF"


def test_at_a_point_of_the_plan_the_track_of_the_leg_leaving_it() -> None:
    """A jump to a point where the route turns takes the track of the leg leaving it, not the
    one arriving; at the route's end, the last leg's."""
    turning = FlightPlan("A-B", [(45.0, 6.0), (46.0, 6.0), (46.0, 7.0)], "1", ["A", "X", "B"])
    to = destination("point", 1, turning, 45.5, 6.0, 0.0, 230.0)
    assert to.track_deg == pytest.approx(90.0, abs=0.5)
    assert destination("point", 2, turning, 45.5, 6.0, 0.0, 230.0).track_deg == pytest.approx(
        90.0, abs=0.5
    )  # at its end: the last leg's
    # a plan whose sum of legs falls a hair short of DDM: still the leg leaving DDM
    lgav_lgkl = FlightPlan(
        "LGAV-LGKL",
        [(37.9367, 23.9445), (38.0772, 24.0908), (37.8887, 23.8045), (37.6573, 23.4726),
         (37.4777, 23.2172), (37.4208, 22.5344), (37.419, 22.5136), (37.4038, 22.3403)],
        "1",
        ["LGAV", "AV031", "ATV", "TOC", "DDM", "ASTOV", "TOD", "TRL"],
    )  # fmt: skip
    to = destination("point", 4, lgav_lgkl, 37.63, 23.43, 228.0, 216.0)
    assert to.track_deg == pytest.approx(263.0, abs=1.5)


def test_the_direct_to_the_plan_s_next_real_point() -> None:
    """Each jump along the plan names the plan's next point past its arrival, for the FMS's
    DIRECT TO: never TOC or TOD, which an FMS computes; none off the plan."""
    assert destination("point", 2, PLAN, 46.5, 6.0, 0.0, 230.0).direct_to == "DEF"
    assert destination("tod", None, PLAN, 46.5, 6.0, 0.0, 230.0).direct_to == "EDDF"  # TOD skipped
    assert destination("minutes", 6, PLAN, 46.5, 6.0, 0.0, 250.0).direct_to == "DEF"  # 90 km on
    assert destination("minutes", 6, None, 46.5, 6.0, 0.0, 250.0).direct_to == ""


def test_a_point_behind_or_no_top_of_descent_is_refused() -> None:
    with pytest.raises(JumpRefusedError) as e:
        destination("point", 1, PLAN, 46.5, 6.0, 0.0, 230.0)
    assert e.value.code == "behind"
    no_tod = FlightPlan("A-B", PLAN.points, "1", ["A", "B", "C", "D", "E", "F"])
    with pytest.raises(JumpRefusedError) as e:
        destination("tod", None, no_tod, 46.5, 6.0, 0.0, 230.0)
    assert e.value.code == "no-tod"
    with pytest.raises(JumpRefusedError) as e:
        destination("tod", None, None, 46.5, 6.0, 0.0, 230.0)
    assert e.value.code == "no-plan"


def test_minutes_along_the_route() -> None:
    # 10 minutes at 250 m/s from 46.5 N northward: 150 km
    to = destination("minutes", 10, PLAN, 46.5, 6.0, 0.0, 250.0)
    assert to.lat == pytest.approx(46.5 + 150.0 / KM_PER_DEG, abs=0.01)
    assert to.lon == pytest.approx(6.0, abs=1e-6)
    # off the route, 20 km east of it: from its nearest point all the same
    east = 6.0 + 20.0 / (KM_PER_DEG * math.cos(math.radians(46.5)))
    off = destination("minutes", 10, PLAN, 46.5, east, 0.0, 250.0)
    assert off.lon == pytest.approx(6.0, abs=1e-6)


def test_a_plan_far_from_the_aircraft_is_not_this_flight_s() -> None:
    """A plan far from the aircraft, or flown the other way: no point of it, the minutes
    straight ahead; within PLAN_NEAR_KM of the aircraft and flown its way, the plan's."""
    with pytest.raises(JumpRefusedError) as e:
        destination("tod", None, PLAN, 46.5, 9.0, 0.0, 250.0)  # 230 km east of the route
    assert e.value.code == "off-plan"
    far = destination("minutes", 10, PLAN, 46.5, 9.0, 90.0, 250.0)
    assert (far.lat, far.track_deg, far.direct_to) == (pytest.approx(46.5), 90.0, "")
    near = destination("minutes", 10, PLAN, 46.5, 6.5, 0.0, 250.0)  # 38 km off it, its way
    assert (near.lon, near.direct_to) == (pytest.approx(6.0, abs=1e-6), "DEF")
    home = destination("minutes", 10, PLAN, 46.5, 6.0, 180.0, 250.0)  # on it the other way: home
    assert (home.lat, home.track_deg, home.direct_to) == (pytest.approx(45.15, abs=0.01), 180.0, "")
    with pytest.raises(JumpRefusedError) as e:
        destination("point", 3, PLAN, 46.5, 6.0, 180.0, 250.0)
    assert e.value.code == "off-plan"


def test_across_the_180th_meridian() -> None:
    """170 W is 20 degrees east of 170 E, not 340 west: along a plan across it, eastward, and
    straight ahead without one, the longitude back between -180 and 180."""
    pacific = FlightPlan(
        "RJAA-KSFO",
        [(35.0, 170.0), (35.0, 179.0), (35.0, -170.0), (35.0, -160.0)],
        "1",
        ["RJAA", "A", "B", "KSFO"],
    )
    east_km = 111.195 * math.cos(math.radians(35.0))  # a degree of longitude there
    to = destination("minutes", 40, pacific, 35.0, 175.0, 90.0, 250.0)  # 600 km east
    assert to.lon == pytest.approx(175.0 + 600.0 / east_km - 360.0, abs=0.01)
    assert to.track_deg == pytest.approx(90.0, abs=0.5)  # eastward still
    assert to.direct_to == "B"
    to = destination("point", 2, pacific, 35.0, 175.0, 90.0, 250.0)  # B is ahead, not behind
    assert (to.lon, to.track_deg) == (-170.0, pytest.approx(90.0, abs=0.5))
    alone = destination("minutes", 10, None, 35.0, 179.0, 90.0, 250.0)  # 150 km east
    assert alone.lon == pytest.approx(179.0 + 150.0 / east_km - 360.0, abs=0.01)


def test_past_the_route_s_end_slow_or_wrong_amounts_are_refused() -> None:
    for kind, value, gs, code in (
        ("minutes", 120, 230.0, "beyond"),
        ("minutes", 10, 20.0, "slow"),
        ("minutes", 0, 230.0, "amount"),
        ("minutes", 1e308, 230.0, "amount"),  # straight ahead round the earth: typed wrong
        ("minutes", "abc", 230.0, "amount"),
        ("point", 99, 230.0, "point"),
    ):
        with pytest.raises(JumpRefusedError) as e:
            destination(kind, value, PLAN, 46.5, 6.0, 0.0, gs)
        assert e.value.code == code, kind


def test_without_a_plan_straight_ahead() -> None:
    to = destination("minutes", 10, None, 45.0, 6.0, 90.0, 250.0)  # 150 km east
    assert to.lat == pytest.approx(45.0, abs=1e-6)
    assert to.lon == pytest.approx(
        6.0 + 150.0 / (KM_PER_DEG * math.cos(math.radians(45.0))), abs=0.01
    )
    assert to.track_deg == 90.0


def test_when_the_aircraft_cannot_jump() -> None:
    cruise = 35_000 / 3.28084
    assert refusal(cruise, False, False, False, False) is None
    assert refusal(cruise, True, False, False, False) == "ground-start"
    assert refusal(cruise, False, True, False, False) == "paused"
    assert refusal(cruise, False, False, True, False) == "replay"
    assert refusal(cruise, False, False, False, True) == "network"
    assert refusal(9_000 / 3.28084, False, False, False, False) == "low"
    assert refusal(None, False, False, False, False) == "low"
    # the pause asked (Streamer.standby, any phase) comes first, whatever the rest
    assert refusal(None, True, True, False, False, standby=True) == "standby"


def test_the_destination_s_ground() -> None:
    assert too_low_for_ground(4200.0, 4000.0)  # 656 ft above it
    assert not too_low_for_ground(4400.0, 4000.0)  # 1,312 ft above it
    assert not too_low_for_ground(100.0, None)
