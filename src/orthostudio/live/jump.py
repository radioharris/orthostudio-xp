# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A jump in flight, made by Live: where it goes, and when it is refused.

The pilot asks in Live's window, or X-Plane's Plugins menu, for :data:`TOD_BEFORE_NM` before the
plan's top of descent, a point of the plan, or a number of minutes along the route (straight ahead
without a plan; :data:`MAX_MINUTES` at most). Live works the destination out here, from the
SimBrief plan it follows (:class:`orthostudio.live.flightplan.FlightPlan`) and the aircraft's
position, track and ground speed; X-Plane's plugin then holds X-Plane while the ground there is
built, as at a flight's start, and moves the aircraft once it is
(``native/xplane_plugin/live_gate.c``, ``orthostudio.live.gate``). The aircraft keeps its height
and speed and takes the route's track there. Along the plan the jump names the plan's next real
point past the destination (:attr:`Destination.direct_to`), to which the plugin makes a DIRECT TO
in the aircraft's own FMS where its ``direct_to.txt`` knows the aircraft; in other aircraft the
pilot makes it.

A jump is refused under :data:`MIN_ALT_FT`, where the destination's ground is less than
:data:`GROUND_MARGIN_FT` below the aircraft, on the ground, paused, in a replay, while an online
network's client is loaded, or past the route's end. Each refusal is a code the window words.
"""

from __future__ import annotations

from dataclasses import dataclass

from .flightplan import MOVING_MS, FlightPlan
from .route import ahead_km

KINDS = ("tod", "point", "minutes")
MIN_ALT_FT = 10_000.0  # lower, the ground could be anywhere
GROUND_MARGIN_FT = 1_000.0  # the destination's highest ground at least this far below
FT_PER_M = 3.28084
KM_PER_NM = 1.852
MIN_GS_MS = 40.0  # slower: not cruising, no minutes to fly
MAX_MINUTES = 24 * 60.0  # more: a number typed wrong (straight ahead, round the earth)
TOD = "TOD"
TOD_BEFORE_NM = 10.0  # a jump to TOD stops this far before it: time to set the descent up
PSEUDO_POINTS = ("TOC", TOD)  # SimBrief's, computed by the FMS: no DIRECT TO to them
PLAN_NEAR_KM = 100.0  # the SimBrief plan farther from the aircraft: not this flight's (an old one)
UNDER_WAY = ("asked", "holding")  # a jump's states until it is made or not: one at a time


class JumpRefusedError(Exception):
    """A jump Live does not make: ``code`` says why, the window words it."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Destination:
    """Where a jump goes: the point, the track the aircraft takes there, its name, and the plan's
    next real point past it, for a DIRECT TO in the FMS ("" off the plan)."""

    lat: float
    lon: float
    track_deg: float
    name: str
    direct_to: str = ""


def next_point(plan: FlightPlan, km: float) -> str:
    """The plan's first point past ``km`` along it that an FMS can fly to (not
    :data:`PSEUDO_POINTS`); "" past its last."""
    for index, ident in enumerate(plan.idents):
        if ident not in PSEUDO_POINTS and plan.km_of(index) > km + 0.1:
            return ident
    return ""


def km_a_minute(gs_ms: float) -> float | None:
    """How far the aircraft flies in a minute at ``gs_ms``, km; None too slow to count minutes
    (:data:`MIN_GS_MS`)."""
    return gs_ms * 60.0 / 1000.0 if gs_ms >= MIN_GS_MS else None


def tod_jump_km(plan: FlightPlan) -> float | None:
    """How far along the plan a jump to its top of descent stops (:data:`TOD_BEFORE_NM` before
    it), km from its first point; None without one."""
    if TOD not in plan.idents:
        return None
    return plan.km_of(plan.idents.index(TOD)) - TOD_BEFORE_NM * KM_PER_NM


def tod_refusal(plan: FlightPlan, km_here: float) -> str | None:
    """Why no jump to the plan's top of descent from ``km_here`` along it: "no-tod" (none ahead),
    "tod-near" (ahead, but nearer than where the jump stops); None when one can be made."""
    stop = tod_jump_km(plan)
    if stop is None or stop + TOD_BEFORE_NM * KM_PER_NM <= km_here:
        return "no-tod"
    return "tod-near" if stop <= km_here else None


def plan_here(
    plan: FlightPlan | None, lat: float, lon: float, track_deg: float, gs_ms: float
) -> tuple[FlightPlan | None, str | None]:
    """The SimBrief plan and None if it is this flight's; else None and why: "no-plan" (none), or
    "off-plan" (the last plan of another flight, kept since): farther than :data:`PLAN_NEAR_KM`
    from the aircraft at (lat, lon), or flown the other way on ``track_deg`` (the outbound plan
    flown home), the route's own rule (``FlightPlan.follows``), the track counted above
    ``MOVING_MS`` as for the textures' route ahead."""
    if plan is None or len(plan.points) < 2:
        return None, "no-plan"
    track = track_deg if gs_ms > MOVING_MS else None
    if not plan.follows(lat, lon, PLAN_NEAR_KM, track):
        return None, "off-plan"
    return plan, None


def destination(
    kind: str,
    value: object,
    plan: FlightPlan | None,
    lat: float,
    lon: float,
    track_deg: float,
    gs_ms: float,
) -> Destination:
    """The destination of a jump of ``kind`` (:data:`KINDS`) from the aircraft at (lat, lon) on
    ``track_deg`` at ``gs_ms``: ``value`` is a point's index in the plan or a number of minutes.
    Along the route from the aircraft's point on it, the plan this flight's (:func:`plan_here`:
    near, flown its way); straight ahead without one. Raises :class:`JumpRefusedError`."""
    if kind == "minutes":
        try:
            amount = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise JumpRefusedError("amount") from None
        if not 0 < amount <= MAX_MINUTES:  # NaN too
            raise JumpRefusedError("amount")
        per_min = km_a_minute(gs_ms)
        if per_min is None:
            raise JumpRefusedError("slow")
        km = per_min * amount
        name = f"+{amount:g} min"
        plan, _ = plan_here(plan, lat, lon, track_deg, gs_ms)
        if plan is None:
            to = ahead_km(lat, lon, track_deg, km)
            return Destination(to[0], to[1], track_deg % 360.0, name)
        along = plan.km_at(lat, lon) + km
        found = plan.at_km(along)
        if found is None:
            raise JumpRefusedError("beyond")
        (to_lat, to_lon), track = found
        return Destination(to_lat, to_lon, track, name, next_point(plan, along))
    # a point of the plan: the top of descent, or one the pilot chose
    plan, why = plan_here(plan, lat, lon, track_deg, gs_ms)
    if plan is None:
        assert why is not None
        raise JumpRefusedError(why)
    if kind == "tod":
        why = tod_refusal(plan, plan.km_at(lat, lon))
        if why is not None:
            raise JumpRefusedError(why)
        km = tod_jump_km(plan)
        assert km is not None  # a top of descent ahead
        found = plan.at_km(km)
        assert found is not None  # before the top of descent, within the route
        (to_lat, to_lon), track = found
        return Destination(
            to_lat, to_lon, track, f"TOD -{TOD_BEFORE_NM:g} NM", next_point(plan, km)
        )
    try:
        index = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        raise JumpRefusedError("point") from None
    if not 0 <= index < len(plan.points):
        raise JumpRefusedError("point")
    if plan.km_of(index) <= plan.km_at(lat, lon):
        raise JumpRefusedError("behind")
    found = plan.at_km(plan.km_of(index))
    track = found[1] if found is not None else track_deg % 360.0
    name = plan.idents[index] if index < len(plan.idents) else f"{index}"
    to_lat, to_lon = plan.points[index]
    return Destination(to_lat, to_lon, track, name, next_point(plan, plan.km_of(index)))


def refusal(
    alt_m: float | None,
    on_ground: bool,
    paused: bool,
    replay: bool,
    network: bool,
    *,
    standby: bool = False,
) -> str | None:
    """Why the aircraft cannot jump now, a code, or None: the pause asked (``standby``, the
    streamer's, any phase), on the ground, X-Plane paused, in a replay, an online network's client
    loaded, or under :data:`MIN_ALT_FT`."""
    if standby:
        return "standby"
    if on_ground:
        return "ground-start"
    if paused:
        return "paused"
    if replay:
        return "replay"
    if network:
        return "network"
    if alt_m is None or alt_m * FT_PER_M < MIN_ALT_FT:
        return "low"
    return None


def too_low_for_ground(alt_m: float, highest_m: float | None) -> bool:
    """Whether an aircraft at ``alt_m`` would fly less than :data:`GROUND_MARGIN_FT` above the
    destination's highest ground (None, unknown: no ground said, no refusal)."""
    if highest_m is None:
        return False
    return (alt_m - highest_m) * FT_PER_M < GROUND_MARGIN_FT
