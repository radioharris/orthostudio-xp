# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The pilot's flight plan, from SimBrief, for the path ahead.

Live looks ahead along the aircraft's track, two minutes straight on, which a turn, a departure
procedure or an approach leaves: after a tight turn, a few textures near the aircraft could not
grow to 8192 px in time. With the pilot's last SimBrief plan, the path ahead follows the route
instead, as far as the track's look-ahead (``streamer.LOOKAHEAD_MIN``), while the aircraft is on
it (within ROUTE_KM, going its way): ten minutes until 2026-10-12, which nothing measured as
needed, the track's two minutes having late none in tight turns, and which downloaded ten minutes
of route for nothing when the pilot left it (the user: « mets 2 min pour les deux »).

SimBrief serves a pilot's last plan without a key or a password, from their name or pilot ID
(``orthostudio.api.simbrief``, OrthoStudio XP's own reading of it). The name is Live's setting,
empty unless the pilot gives it, and only that name goes to simbrief.com: when Live starts, when a
flight starts, at most once a minute, and while the Live window is open, to offer the departure of
the last plan and say when a new one came (``LiveControl.departure_suggestion``).
"""

from __future__ import annotations

import bisect
import json
import math
from dataclasses import dataclass, field
from functools import cached_property

from .route import KM_PER_DEG, lon_diff, wrap_lon

PLAN_WAIT_S = 5.0  # a start, or a flight's squares, wait at most this long for the plan
ROUTE_KM = 15.0  # the aircraft this near the route follows it
WRONG_WAY_DEG = 100.0  # an aircraft flying this far from the route's way is not following it
MOVING_MS = 25.0  # slower, taxiing or turning on the ground: its track says nothing of the route

LatLon = tuple[float, float]


def _xy(p: LatLon, lat0: float, lon0: float) -> tuple[float, float]:
    """``p`` in km east and north of (lat0, lon0), flattened there (equirectangular), across the
    180th meridian the short way."""
    k = math.cos(math.radians(lat0))
    return lon_diff(p[1], lon0) * k * KM_PER_DEG, (p[0] - lat0) * KM_PER_DEG


def _between(a: LatLon, b: LatLon, f: float) -> LatLon:
    """The point ``f`` (0 to 1) of the way from ``a`` to ``b``, across the 180th meridian the
    short way."""
    return a[0] + f * (b[0] - a[0]), wrap_lon(a[1] + f * lon_diff(b[1], a[1]))


@dataclass
class FlightPlan:
    """A route: its name (``LFLL-LSGG``) and its points, departure and arrival included, with their
    names (``TOD``, ``LUMAV``... in SimBrief's navigation log); and the briefing it comes from
    (SimBrief's number for it, or when it was made): another plan of the same route is another
    briefing."""

    name: str
    points: list[LatLon]
    briefing: str = ""
    idents: list[str] = field(default_factory=list)
    airports: tuple[str, ...] = ()
    """ICAO codes of the departure, arrival and alternates (:func:`airports_of`)."""

    def nearest(self, lat: float, lon: float) -> tuple[float, int, float]:
        """The route's point nearest (lat, lon): how far it is (km), its leg (from point ``leg``
        to the next) and how far along that leg (0 to 1)."""
        return self._nearest([_xy(p, lat, lon) for p in self.points])

    @staticmethod
    def _nearest(pts: list[tuple[float, float]]) -> tuple[float, int, float]:
        """:meth:`nearest`, from the points flattened round the place."""
        best = (math.inf, 0, 0.0)
        for i in range(len(pts) - 1):
            (ax, ay), (bx, by) = pts[i], pts[i + 1]
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
            d = math.hypot(ax + t * dx, ay + t * dy)
            if d < best[0]:
                best = (d, i, t)
        return best

    def _near(
        self, pts: list[tuple[float, float]], within_km: float, track_deg: float | None
    ) -> tuple[int, float] | None:
        """The leg and how far along it (0 to 1) of the route's point nearest the place ``pts``
        are flattened round, when within ``within_km`` of it and, given the aircraft's
        ``track_deg``, going its way; None otherwise."""
        d, leg, t = self._nearest(pts)
        if d > within_km:
            return None
        (ax, ay), (bx, by) = pts[leg], pts[leg + 1]
        if track_deg is not None and (bx, by) != (ax, ay):
            way = math.degrees(math.atan2(bx - ax, by - ay))
            if abs((track_deg - way + 180.0) % 360.0 - 180.0) > WRONG_WAY_DEG:
                return None
        return leg, t

    def follows(self, lat: float, lon: float, within_km: float, track_deg: float | None) -> bool:
        """Whether an aircraft at (lat, lon) is within ``within_km`` of the route and, given its
        ``track_deg``, goes its way (:meth:`_near`, :meth:`ahead`'s rule)."""
        return self._near([_xy(p, lat, lon) for p in self.points], within_km, track_deg) is not None

    def ahead(
        self, lat: float, lon: float, km: float, track_deg: float | None = None
    ) -> list[LatLon] | None:
        """The route from its point nearest (lat, lon) on, over ``km``; None when (lat, lon) is
        more than ROUTE_KM from it, or, given the aircraft's ``track_deg``, flies against it."""
        if len(self.points) < 2:
            return None
        pts = [_xy(p, lat, lon) for p in self.points]
        near = self._near(pts, ROUTE_KM, track_deg)
        if near is None:
            return None
        leg, t = near
        (ax, ay), (bx, by) = pts[leg], pts[leg + 1]
        a, b = self.points[leg], self.points[leg + 1]
        here = _between(a, b, t)
        out = [here]
        left = km
        prev, prev_xy = here, (ax + t * (bx - ax), ay + t * (by - ay))
        for p, p_xy in zip(self.points[leg + 1 :], pts[leg + 1 :], strict=True):
            step = math.hypot(p_xy[0] - prev_xy[0], p_xy[1] - prev_xy[1])
            if step >= left:  # the last point, part of the way along this leg
                f = left / step if step else 0.0
                out.append(_between(prev, p, f))
                return out
            out.append(p)
            left -= step
            prev, prev_xy = p, p_xy
        return out

    def leg_km(self, leg: int) -> float:
        """The length of leg ``leg`` (point ``leg`` to the next), km, flattened at its start."""
        a, b = self.points[leg], self.points[leg + 1]
        return math.hypot(*_xy(b, *a))

    @cached_property
    def _km(self) -> list[float]:
        """How far along the route each point is, km from the first: summed once."""
        out = [0.0]
        for leg in range(len(self.points) - 1):
            out.append(out[-1] + self.leg_km(leg))
        return out

    def km_at(self, lat: float, lon: float) -> float:
        """How far along the route its point nearest (lat, lon) is, km from its first point."""
        _, leg, t = self.nearest(lat, lon)
        return self._km[leg] + t * self.leg_km(leg)

    def km_of(self, index: int) -> float:
        """How far along the route its point ``index`` is, km from its first point."""
        return self._km[index]

    def at_km(self, km: float) -> tuple[LatLon, float] | None:
        """The route's point ``km`` from its first, and the route's track there (degrees true; at
        one of its points, the leg leaving it, the last one's at its end); None past its end."""
        km = max(km, 0.0)
        last = len(self.points) - 2
        leg = bisect.bisect_right(self._km, km + 1e-6) - 1  # a millimetre's rounding
        if leg > last:  # its end, or past it
            if km > self._km[-1] + 1e-6:
                return None
            leg = last
        a, b = self.points[leg], self.points[leg + 1]
        east, north = _xy(b, *a)
        length = self.leg_km(leg)
        f = min(1.0, max(0.0, (km - self._km[leg]) / length)) if length else 0.0
        return _between(a, b, f), math.degrees(math.atan2(east, north)) % 360.0


def airports_of(doc: dict) -> tuple[str, ...]:
    """The ICAO codes of a SimBrief briefing's departure, arrival and alternates, without repeats.
    SimBrief gives one alternate as an object and several as a list; either is empty for none."""
    alternates = doc.get("alternate")
    ends = [doc.get("origin"), doc.get("destination")]
    ends += alternates if isinstance(alternates, list) else [alternates]
    codes = [end.get("icao_code") for end in ends if isinstance(end, dict)]
    return tuple(
        dict.fromkeys(c.strip().upper() for c in codes if isinstance(c, str) and c.strip())
    )


def plan_of(doc: dict) -> FlightPlan | None:
    """A SimBrief briefing (its JSON) as a route, or None when it holds none."""
    from orthostudio.api.simbrief import route_of

    route = route_of(doc)
    points = [(p["lat"], p["lon"]) for p in route["points"]]
    if len(points) < 2:
        return None
    params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
    briefing = str(params.get("request_id") or params.get("time_generated") or "")
    idents = [p["ident"] for p in route["points"]]
    name = f"{route['from']}-{route['to']}"
    return FlightPlan(name, points, briefing, idents, airports_of(doc))


def last_plan(user: str, wait_s: float | None = None) -> tuple[FlightPlan | None, str]:
    """The pilot's last SimBrief plan, or None and why (the network, an unknown name...). Gives up
    after ``wait_s`` seconds, 20 by default."""
    try:
        from orthostudio.api.simbrief import DEADLINE_S, _fetch, simbrief_url
    except ImportError as e:  # the engine's server part is not installed
        return None, str(e)
    body, error = _fetch(simbrief_url(user.strip()), wait_s or DEADLINE_S)
    if body is None:
        return None, error
    try:
        doc = json.loads(body)
    except ValueError:
        return None, "not a SimBrief briefing"
    plan = plan_of(doc) if isinstance(doc, dict) else None
    return plan, "" if plan is not None else "no flight plan in it"
