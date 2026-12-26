# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Which airports get sharper textures (ZL18) than the ground around them.

How the choice is made real depends on the mesh:

- X-Plane's own: Live makes its squares on this computer (:mod:`orthostudio.live.xpsquares`), with
  ZL18 textures at the chosen airports only. Each square's record keeps which (:func:`token`), so
  a new choice only remakes the squares it changes.
- The others come ready-made, with ZL18 textures at every airport. They also give the squares
  X-Plane's mesh lacks. The textures of the airports not chosen are built at the ground's zoom
  (:func:`sharp_textures`, ``region.Zooms``)."""

from __future__ import annotations

import functools
import hashlib
import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from orthostudio.model import TileRef

from .rings import AIRPORT_EXTENT_KM, AIRPORT_ZOOM
from .route import KM_PER_DEG

if TYPE_CHECKING:
    from orthostudio.airports import Airport

    from .flightplan import FlightPlan
    from .geo import Texture

Which = Literal["flight", "icao", "all"]  # LiveSettings.airports


@dataclass(frozen=True)
class AirportChoice:
    """The airports to make sharper, decided at each start (:func:`choose`)."""

    which: Literal["all", "icao", "none"] = "all"
    """Every airport, those with an ICAO code, or none. Ignored when :attr:`flight` is set."""
    flight: frozenset[str] = frozenset()
    """Codes of the SimBrief flight's airports: only these are made sharper. Empty when not used."""
    remake: bool = True
    """Whether to remake squares made with other airports. False when airports use the ground's
    zoom, as nothing would look different."""

    def picks(self, airport: Airport) -> bool:
        if self.flight:
            return airport.icao.upper() in self.flight or airport.ident.upper() in self.flight
        return self.which == "all" or (self.which == "icao" and airport.icao_explicit)


EVERY = AirportChoice()
AS_MADE = AirportChoice(remake=False)
"""Every airport, keeping squares already made as they are."""


def token(airports: Path | None, tile: TileRef, choice: AirportChoice) -> str | None:
    """A short code for the airports ``choice`` makes sharper on ``tile``, kept in the square's
    record. Empty when that is all of them, as in records older than this choice, or when the tile
    has none. None when the list ``airports`` cannot be read."""
    from orthostudio.airports import AirportIndex
    from orthostudio.dsf.zones import listed_airports

    if airports is None or choice in (EVERY, AS_MADE):
        return ""
    try:
        return _token(listed_airports(AirportIndex(airports), tile), choice)
    except (OSError, sqlite3.Error):
        return None


def tokens(airports: Path | None, choice: AirportChoice) -> Callable[[TileRef], str | None]:
    """:func:`token` for many squares, the list read once."""
    from orthostudio.airports import AirportIndex
    from orthostudio.dsf.zones import listed_airports_by_square

    if airports is None or choice in (EVERY, AS_MADE):
        return lambda tile: ""
    try:
        listed = listed_airports_by_square(AirportIndex(airports))
    except (OSError, sqlite3.Error):
        return lambda tile: None
    return lambda tile: _token(listed.get((tile.lat, tile.lon), []), choice)


def _token(every: list[Airport], choice: AirportChoice) -> str:
    picked = sorted(a.icao for a in every if choice.picks(a))
    if len(picked) == len(every):
        return ""
    return hashlib.blake2s(" ".join(picked).encode(), digest_size=4).hexdigest()


OWN_KM = AIRPORT_EXTENT_KM + 0.25
"""A ZL18 texture this close to a chosen airport's runways is always sharp, as on X-Plane's mesh
(``zones.RUNWAY_MARGIN_M``)."""
REACH_KM = 3.0
"""Farther out, up to here, a texture goes with its nearest airport. On Live's mesh of North
America, 99 % of an airport's ZL18 textures lie within this distance of its runways."""


def _gaps_km(tex: Texture, airports: list[Airport]) -> list[float]:
    """The distance from ``tex`` to the box round each airport's runways, 0 where they touch."""
    south, west, north, east = tex.bounds
    narrower = math.cos(math.radians(south))
    out = []
    for airport in airports:
        a_south, a_west, a_north, a_east = airport.runways or (airport.lat, airport.lon) * 2
        dlat = max(0.0, a_south - north, south - a_north)
        dlon = max(0.0, a_west - east, west - a_east) * narrower
        out.append(math.hypot(dlat, dlon) * KM_PER_DEG)
    return out


class SharpTextures:
    """Whether a texture of a ready-made mesh gets the airports' zoom, under ``choice`` and with
    the list ``airports``. Every texture does if the list cannot be read."""

    def __init__(self, airports: Path, choice: AirportChoice):
        self._airports = airports
        self._choice = choice
        self._listed: dict[tuple[int, int], list[Airport]] | None = None  # by square, once read
        self._sharp: dict[Texture, bool] = {}

    def __call__(self, tex: Texture) -> bool:
        if tex.zoom != AIRPORT_ZOOM or self._choice == EVERY:
            return True
        sharp = self._sharp.get(tex)
        if sharp is None:
            sharp = self._sharp[tex] = self._goes_with_a_chosen_one(tex)
        return sharp

    def _goes_with_a_chosen_one(self, tex: Texture) -> bool:
        if self._listed is None:
            from orthostudio.airports import AirportIndex
            from orthostudio.dsf.zones import listed_airports_by_square

            if not self._airports.is_file():
                return True
            try:
                self._listed = listed_airports_by_square(AirportIndex(self._airports))
            except (OSError, sqlite3.Error):
                return True
        lat, lon = tex.center
        near = self._listed.get((math.floor(lat), math.floor(lon)), [])
        gaps = _gaps_km(tex, near)
        nearest = min(gaps, default=math.inf)
        chosen = min(
            (gap for gap, a in zip(gaps, near, strict=True) if self._choice.picks(a)),
            default=math.inf,
        )
        return chosen <= OWN_KM or chosen <= min(REACH_KM, nearest)


@functools.lru_cache(maxsize=4)
def _sharp_textures(airports: Path, stamp: tuple[int, int], choice: AirportChoice) -> SharpTextures:
    return SharpTextures(airports, choice)


def list_stamp(airports: Path) -> tuple[int, int]:
    """The size and time of the list ``airports``, zeros where there is none."""
    try:
        st = airports.stat()
    except OSError:
        return 0, 0
    return st.st_size, st.st_mtime_ns


def sharp_textures(airports: Path, choice: AirportChoice) -> SharpTextures:
    """:class:`SharpTextures`, kept between calls while the list stays the same."""
    return _sharp_textures(airports, list_stamp(airports), choice)


def of_flight(plan: FlightPlan) -> AirportChoice:
    """Only the airports of ``plan``; none if it names none."""
    return AirportChoice("none", frozenset(code.upper() for code in plan.airports))


def choose(
    zoom: int,
    airport_zoom: int,
    which: Which,
    user: str,
    last_plan: Callable[[str], tuple[FlightPlan | None, str]],
    log: Callable[[str], None],
) -> AirportChoice:
    """The airports to make sharper, from the settings. None when ``airport_zoom`` is not above
    ``zoom``. For "flight", those of ``user``'s last SimBrief plan (read with ``last_plan``), or
    none without a plan, which is logged."""
    if airport_zoom <= zoom:
        return AirportChoice("none", remake=False)
    if which != "flight":
        return AirportChoice(which)
    if not user.strip():
        log("airports: no SimBrief name in the settings, none made sharper")
        return AirportChoice("none")
    plan, why = last_plan(user)
    if plan is None or not plan.airports:
        log(f"airports: no flight from SimBrief ({why or 'no airport in it'}), none made sharper")
        return AirportChoice("none")
    log(f"airports: ZL{airport_zoom} at your SimBrief flight's alone, {', '.join(plan.airports)}")
    return of_flight(plan)
