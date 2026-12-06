# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A flight's route: airports and waypoints, and how close it passes to a point.

Airports come from X-Plane's own airport data (``Global Airports/Earth nav data/apt.dat``): the
``1302 datum_lat/datum_lon`` of the airport, else the middle of its first runway. A start on one of
its runways or stands is that runway's threshold or that stand (:func:`start_spot`), from the
airport X-Plane loads: a custom scenery's, listed above Global Airports in ``scenery_packs.ini``,
before X-Plane's own (:func:`airport_files`).
"""

from __future__ import annotations

import contextlib
import itertools
import math
import re
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .geo import haversine_m

KM_PER_DEG = 111.195
_AIRPORT_ROW = (b"1 ", b"16 ", b"17 ")  # land airport, seaplane base, heliport
# where the latitude of a runway's two ends are among a row's fields (its longitude next), the row
# code first: a land runway, a water runway, a helipad (one point: both "ends" the same)
_RUNWAY_ENDS = {b"100": (9, 18), b"101": (4, 7), b"102": (2, 2)}
_RUNWAY_ROWS = tuple(code + b" " for code in _RUNWAY_ENDS)


def lon_diff(lon: float, lon0: float) -> float:
    """How far east of ``lon0`` ``lon`` is, degrees from -180 to 180: across the 180th meridian
    the short way (170 W is 20 degrees east of 170 E, not 340 west)."""
    return (lon - lon0 + 180.0) % 360.0 - 180.0


def wrap_lon(lon: float) -> float:
    """A longitude brought back between -180 and 180 (180.5 is -179.5)."""
    return (lon + 180.0) % 360.0 - 180.0


def ahead_km(lat: float, lon: float, track_deg: float, km: float) -> tuple[float, float]:
    """The point ``km`` straight ahead of (lat, lon) on ``track_deg``, flattened there."""
    rad = math.radians(track_deg)
    return (
        max(-90.0, min(90.0, lat + km * math.cos(rad) / KM_PER_DEG)),
        wrap_lon(lon + km * math.sin(rad) / (KM_PER_DEG * max(0.01, math.cos(math.radians(lat))))),
    )


def apt_dat(xplane: Path) -> Path:
    return xplane / "Global Scenery" / "Global Airports" / "Earth nav data" / "apt.dat"


def airport_positions(apt: Path, icaos: Iterable[str] | None) -> dict:
    """{ICAO: (lat, lon)} of the airports found in ``apt`` (one pass over the file); every
    airport's with ``icaos`` None. Its datum, else the middle of its first runway, on land or on
    water, or its first helipad: a heliport has only helipads (EGLW: "X-Plane knows no airport",
    a forum user, 2026-11-14); Build's airport index takes them too, by another point of them."""
    wanted = None if icaos is None else {i.upper() for i in icaos}
    found: dict = {}
    current: str | None = None
    datum: dict = {}
    runway: tuple[float, float] | None = None  # the first runway's middle, or helipad

    def close() -> None:
        if current is None:
            return
        if "lat" in datum and "lon" in datum:
            found[current] = (datum["lat"], datum["lon"])
        elif runway is not None:
            found[current] = runway

    with open(apt, "rb") as f:
        for line in f:
            if line.startswith(_AIRPORT_ROW):
                close()
                parts = line.split()
                current = parts[4].decode("ascii", "replace").upper() if len(parts) > 4 else None
                if wanted is not None and current not in wanted:
                    current = None
                datum, runway = {}, None
                if wanted is not None and len(found) == len(wanted):
                    break
            elif current is None:
                continue
            elif line.startswith(b"1302 datum_lat ") or line.startswith(b"1302 datum_lon "):
                parts = line.split()
                with contextlib.suppress(IndexError, ValueError):
                    datum["lat" if parts[1] == b"datum_lat" else "lon"] = float(parts[2])
            elif runway is None and line.startswith(_RUNWAY_ROWS):
                parts = line.split()
                a, b = _RUNWAY_ENDS[parts[0]]
                with contextlib.suppress(IndexError, ValueError):
                    runway = (
                        (float(parts[a]) + float(parts[b])) / 2,
                        (float(parts[a + 1]) + float(parts[b + 1])) / 2,
                    )
        else:
            close()
    return found


def airport_files(xplane: Path) -> list[Path]:
    """The ``apt.dat`` files X-Plane takes its airports from, the first one winning: the enabled
    packs of ``Custom Scenery/scenery_packs.ini`` in its order, Global Airports at its
    ``*GLOBAL_AIRPORTS*`` line (or last)."""
    own = apt_dat(xplane)
    files: list[Path] = []
    with contextlib.suppress(OSError):
        for raw in (
            (xplane / "Custom Scenery" / "scenery_packs.ini")
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()
        ):
            if not raw.startswith("SCENERY_PACK "):
                continue  # SCENERY_PACK_DISABLED too
            pack = raw[len("SCENERY_PACK ") :].strip()
            if pack == "*GLOBAL_AIRPORTS*":
                files.append(own)
                continue
            folder = Path(pack) if Path(pack).is_absolute() else xplane / pack
            apt = folder / "Earth nav data" / "apt.dat"
            if apt.is_file():
                files.append(apt)
    if own not in files:
        files.append(own)
    return files


def airport_offsets(apt: Path) -> dict[str, int]:
    """{ICAO: where its row starts in ``apt``}, for :func:`start_spot`."""
    found: dict[str, int] = {}
    with open(apt, "rb") as f:
        while True:
            at = f.tell()
            line = f.readline()
            if not line:
                return found
            if line.startswith(_AIRPORT_ROW):
                parts = line.split()
                if len(parts) > 4:
                    found.setdefault(parts[4].decode("ascii", "replace").upper(), at)


def _same_runway(a: str, b: str) -> bool:
    """``04`` and ``4`` are one runway; ``04L`` is not ``04``."""
    return a.strip().upper().lstrip("0") == b.strip().upper().lstrip("0")


def start_spot(
    apt: Path, offset: int, runway: str | None, ramp: str | None
) -> tuple[float, float] | None:
    """Where X-Plane places the aircraft for a start on ``runway`` (its threshold: a land runway's
    end, a water runway's, a helipad) or at ``ramp`` (the stand of that name) of the airport whose
    row starts at ``offset``; None when the airport has none of that name. The airport's own point
    is 2 km from LSGG's threshold of runway 04: X-Plane took at 2048 px a texture 20.2 km from the
    threshold, 22 km from that point, which Live had built at 1024 px (2026-10-20)."""
    runway = runway.strip() if isinstance(runway, str) and runway.strip() else None
    ramp = " ".join(ramp.split()) if isinstance(ramp, str) and ramp.strip() else None
    if runway is None and ramp is None:
        return None
    with open(apt, "rb") as f:
        f.seek(offset)
        f.readline()  # the airport's own row
        for line in f:
            if line.startswith(_AIRPORT_ROW) or line.startswith(b"99"):
                return None
            parts = line.decode("utf-8", "replace").split()
            with contextlib.suppress(IndexError, ValueError):
                if runway is not None and parts[0] == "100":  # land: two ends of nine fields
                    for name, lat, lon in ((parts[8], parts[9], parts[10]), parts[17:20]):
                        if _same_runway(name, runway):
                            return float(lat), float(lon)
                elif runway is not None and parts[0] == "101":  # water
                    for name, lat, lon in (parts[3:6], parts[6:9]):
                        if _same_runway(name, runway):
                            return float(lat), float(lon)
                elif runway is not None and parts[0] == "102" and _same_runway(parts[1], runway):
                    return float(parts[2]), float(parts[3])  # a helipad
                elif ramp is not None and parts[0] == "1300" and " ".join(parts[6:]) == ramp:
                    return float(parts[1]), float(parts[2])
    return None


class AirportIndex:
    """Every airport's position in X-Plane's apt.dat, read once in a thread of its own when Live
    starts: a click on Start Flight is then placed at once. One pass over the file for one airport
    took 3 s in the streamer's loop under a start's load, and the plugin, unanswered for a second,
    let X-Plane go (LGAV and LCLK, 2026-09-29). Until the index is read, one pass as before."""

    def __init__(self, apt: Path, files: Sequence[Path] | None = None) -> None:
        """``files``: the ``apt.dat`` files X-Plane loads, the first one winning
        (:func:`airport_files`); ``apt`` alone by default."""
        self.apt = apt
        self.files = list(files) if files is not None else [apt]
        self._all: dict | None = None
        self._offsets: dict[str, tuple[Path, int]] | None = None
        threading.Thread(target=self._read, name="live-airports", daemon=True).start()

    def _read(self) -> None:
        with contextlib.suppress(OSError):
            self._all = airport_positions(self.apt, None)
        offsets: dict[str, tuple[Path, int]] = {}
        for apt in self.files:
            with contextlib.suppress(OSError):
                for icao, at in airport_offsets(apt).items():
                    offsets.setdefault(icao, (apt, at))
        self._offsets = offsets

    def spot(self, icao: str, runway: str | None, ramp: str | None) -> tuple[float, float] | None:
        """A start's runway threshold or stand (:func:`start_spot`) in the airport X-Plane loads;
        None until the index is read (the airport's point serves then), or for an airport
        without it."""
        found = None if self._offsets is None else self._offsets.get(icao.upper())
        if found is None:
            return None
        try:
            return start_spot(found[0], found[1], runway, ramp)
        except OSError:
            return None

    def __call__(self, icao: str) -> tuple[float, float] | None:
        icao = icao.upper()
        if self._all is not None:
            return self._all.get(icao)
        try:
            return airport_positions(self.apt, [icao]).get(icao)
        except OSError:
            return None


_LATLON = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


@dataclass
class Route:
    names: list[str]
    points: list[tuple[float, float]]

    @classmethod
    def resolve(cls, xplane: Path, items: Sequence[str]) -> Route:
        """A route from airport codes and ``lat,lon`` waypoints, in order."""
        icaos = [i for i in items if not _LATLON.match(i)]
        positions = airport_positions(apt_dat(xplane), icaos) if icaos else {}
        missing = [i for i in icaos if i.upper() not in positions]
        if missing:
            raise SystemExit(f"not found in X-Plane's airports: {', '.join(missing)}")
        points = []
        for i in items:
            m = _LATLON.match(i)
            points.append((float(m[1]), float(m[2])) if m else positions[i.upper()])
        return cls(list(items), points)

    def length_km(self) -> float:
        return (
            sum(haversine_m(*a, *b) for a, b in zip(self.points, self.points[1:], strict=False))
            / 1000.0
        )

    def distance_km(self, lat: float, lon: float) -> float:
        """Distance from a point to the nearest point of the route's legs (:meth:`nearest`)."""
        return self.nearest(lat, lon)[0]

    def nearest(self, lat: float, lon: float) -> tuple[float, float, float, float]:
        """The route's nearest point to (lat, lon): its distance, how far along the route it lies
        (km from the first point) and where it is.

        Each leg is flattened around the point (an equirectangular view): close to the route, where
        the distance matters, the error is well under the rings' margin.
        """
        k = math.cos(math.radians(lat))
        pts = [
            (lon_diff(plon, lon) * k * KM_PER_DEG, (plat - lat) * KM_PER_DEG)
            for plat, plon in self.points
        ]
        if len(pts) == 1:
            return math.hypot(*pts[0]), 0.0, *self.points[0]
        best = (math.inf, 0.0, 0.0, 0.0)
        along = 0.0
        for (ax, ay), (bx, by) in itertools.pairwise(pts):
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
            x, y = ax + t * dx, ay + t * dy
            d = math.hypot(x, y)
            if d < best[0]:
                best = (
                    d,
                    along + t * math.sqrt(seg2),
                    lat + y / KM_PER_DEG,
                    wrap_lon(lon + x / (k * KM_PER_DEG)),
                )
            along += math.sqrt(seg2)
        return best

    def tiles_within(self, km: float) -> list[tuple[int, int]]:
        """The 1-degree tiles some part of which lies within ``km`` of the route."""
        lats = [p[0] for p in self.points]
        lons = [p[1] for p in self.points]
        pad_lat = km / KM_PER_DEG + 1
        pad_lon = (
            km
            / (KM_PER_DEG * math.cos(math.radians(max(abs(min(lats)), abs(max(lats))) + pad_lat)))
            + 1
        )
        out = []
        for lat in range(math.floor(min(lats) - pad_lat), math.floor(max(lats) + pad_lat) + 1):
            for lon in range(math.floor(min(lons) - pad_lon), math.floor(max(lons) + pad_lon) + 1):
                # nearest point of the tile to the route, sampled on a 5 x 5 grid over the tile
                d = min(
                    self.distance_km(lat + i / 4, lon + j / 4) for i in range(5) for j in range(5)
                )
                if d <= km:
                    out.append((lat, lon))
        return out
