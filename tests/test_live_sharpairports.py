# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Which airports Live makes sharper (orthostudio.live.sharpairports): the squares of X-Plane's own
mesh made again when that changes, and the textures of the ready-made meshes given another size."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

import test_live_xpsquares as squares
from live_helpers import make_source, make_squares, make_xplane
from orthostudio.airports import AirportIndex, default_index_path
from orthostudio.dsf.zones import listed_airports, listed_airports_by_square
from orthostudio.live import dds, meshstore, session, xpsquares
from orthostudio.live.control import options_for
from orthostudio.live.filesystem import folder_link
from orthostudio.live.flightplan import FlightPlan, airports_of, plan_of
from orthostudio.live.geo import Texture, dsf_rel_path, parse_texture_name, tile_name
from orthostudio.live.names import SquareWaitError, named_by
from orthostudio.live.region import (
    REGION_MARKER,
    Zooms,
    changed_regions,
    file_tops,
    region_zooms,
    set_zooms,
    squares_cut_here,
    texture_tops,
)
from orthostudio.live.settings import LiveSettings
from orthostudio.live.sharpairports import (
    AS_MADE,
    EVERY,
    AirportChoice,
    SharpTextures,
    choose,
    of_flight,
    token,
    tokens,
)
from orthostudio.live.streamer import Fix, Streamer, run
from orthostudio.model import TileRef
from test_live_gate import ScriptedXPlane

home = squares.home
square = squares.square
quiet = squares.quiet
SQ, BESIDE = squares.SQ, squares.BESIDE
TILE = TileRef(*SQ)
Prepare = Callable[..., tuple[int, int, list[str]]]


def airport(ident: str, lat: float, lon: float, icao: bool) -> str:
    code = f"1302 icao_code {ident}\n" if icao else ""
    runway = f"100 30 1 0 0.25 0 2 1 09 {lat} {lon} 0 0 3 0 0 0 27 {lat} {lon + 0.02} 0 0 3 0 0 0"
    return f"1 1000 0 0 {ident} {ident} field\n{code}{runway}\n\n"


@pytest.fixture
def airports(home: Path, tmp_path: Path) -> Path:
    """X-Plane's airport list: an ICAO airport and a strip without a code on the square, and
    another ICAO airport on the square to the south."""
    apt = tmp_path / "apt.dat"
    text = (
        airport("LAAA", 47.5, 11.3, True)
        + airport("XSTRIP", 47.5, 11.7, False)
        + airport("LBBB", 46.5, 11.5, True)
    )
    apt.write_text(f"I\n1200 Version\n\n{text}99\n")
    AirportIndex(default_index_path()).build(apt)
    return default_index_path()


def flight(*codes: str) -> FlightPlan:
    return FlightPlan("LAAA-LBBB", [(47.5, 11.3), (46.5, 11.5)], "1", [], codes)


def sharp_at(mesh: Path) -> set[str]:
    """The square's airports with ZL18 textures, recognised by longitude."""
    lons = [
        t.center[1]
        for name in named_by(mesh, SQ)
        if (t := parse_texture_name(name)) is not None and t.zoom == 18
    ]
    return {"LAAA" if lon < 11.5 else "XSTRIP" for lon in lons}


def test_the_airports_a_choice_picks(airports: Path) -> None:
    """The token is empty when all the square's airports are picked, as on older squares."""
    icao, none = AirportChoice("icao"), AirportChoice("none", remake=False)
    south = TileRef(*BESIDE)
    assert token(airports, TILE, EVERY) == token(airports, TILE, AS_MADE) == ""
    assert token(airports, TILE, icao) not in ("", None)
    assert token(airports, south, icao) == ""  # its one airport has a code: nothing changes
    assert token(airports, TILE, none) != token(airports, TILE, icao)
    assert token(airports, TileRef(10, 10), none) == ""  # no airport there
    there = of_flight(flight("laaa"))
    # picking the same airport another way gives the same token
    assert token(airports, TILE, there) == token(airports, TILE, icao)
    assert token(airports, south, there) == token(airports, south, none) != ""


def test_an_airport_named_by_either_of_its_codes(tmp_path: Path) -> None:
    """X-Plane's own identifier may differ from the ICAO code SimBrief gives."""
    apt = tmp_path / "apt.dat"
    apt.write_text(
        "I\n1200 Version\n\n"
        + airport("XLOCAL", 47.5, 11.3, True).replace("icao_code XLOCAL", "icao_code LAAA")
        + "99\n"
    )
    index = AirportIndex(tmp_path / "airports.sqlite")
    index.build(apt)
    (found,) = listed_airports(index, TILE)
    assert (found.icao, found.ident) == ("LAAA", "XLOCAL")
    for code, picked in (("LAAA", True), ("XLOCAL", True), ("LBBB", False)):
        assert of_flight(flight(code)).picks(found) is picked


def test_the_flight_s_airports_from_simbrief() -> None:
    """SimBrief gives one alternate as an object, several as a list, none as an empty one."""
    ends = {
        "origin": {"icao_code": "LAAA", "pos_lat": "47.5", "pos_long": "11.3"},
        "destination": {"icao_code": "LBBB", "pos_lat": "46.5", "pos_long": "11.5"},
    }
    one = plan_of({**ends, "alternate": {"icao_code": "LCCC"}})
    assert one is not None and one.airports == ("LAAA", "LBBB", "LCCC")
    several = {**ends, "alternate": [{"icao_code": "LCCC"}, {"icao_code": "LAAA"}]}
    assert airports_of(several) == ("LAAA", "LBBB", "LCCC")
    for nothing in ({}, [], None, {"icao_code": {}}):
        assert airports_of({**ends, "alternate": nothing}) == ("LAAA", "LBBB")
    assert airports_of({}) == ()


def test_what_a_start_chooses() -> None:
    """The flight's airports, or none without a plan. SimBrief is only asked for that choice."""
    asked: list[str] = []

    def plan(user: str):
        asked.append(user)
        return flight("LAAA", "LBBB", "LCCC"), ""

    def silent(user: str):
        return None, "no answer"

    said: list[str] = []
    assert choose(16, 18, "icao", "me", plan, said.append) == AirportChoice("icao")
    assert choose(16, 18, "all", "me", plan, said.append) == EVERY
    # airports use the ground's zoom: nothing to remake
    assert choose(17, 17, "flight", "me", plan, said.append) == AirportChoice("none", remake=False)
    assert choose(16, 18, "flight", " ", plan, said.append) == AirportChoice("none")
    assert not asked and "no SimBrief name" in said[-1]
    got = choose(16, 18, "flight", "me", plan, said.append)
    assert got == AirportChoice("none", frozenset({"LAAA", "LBBB", "LCCC"}))
    assert asked == ["me"] and "LAAA, LBBB, LCCC" in said[-1]
    got = choose(16, 18, "flight", "me", silent, said.append)
    assert got == AirportChoice("none") and "no answer" in said[-1]


def test_the_settings_reach_the_stream() -> None:
    assert options_for(LiveSettings()).airports == "icao"
    for which in ("flight", "all"):
        assert options_for(LiveSettings(airports=which)).airports == which
    assert LiveSettings(max_zoom=15, max_zoom_airports=15).max_zoom_airports == 15


def test_the_airports_are_never_less_sharp_than_the_ground() -> None:
    """An airport zoom below the ground's is raised to it; one out of range is still refused."""
    for ground, asked, given in ((17, 16, 17), (17, 15, 17), (16, 15, 16), (14, 15, 15)):
        got = LiveSettings(max_zoom=ground, max_zoom_airports=asked)
        assert (got.max_zoom, got.max_zoom_airports) == (ground, given)
    with pytest.raises(ValueError):
        LiveSettings(max_zoom_airports=14)


def prepare(xp: Path, pack: Path, said: list[str] | None = None, **options) -> session.Prepared:
    log = quiet if said is None else said.append
    return session.prepare(session.Options(xplane=xp, pack=pack, no_plugin=True, **options), log)


def test_another_choice_makes_again_only_what_it_changes(
    tmp_path: Path, home: Path, square: bytes, airports: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new choice remakes a square only if it changes that square's airports, and never while
    X-Plane runs. The pack is not set up again for it."""
    xp = squares.xplane_with(tmp_path, {SQ: square})
    pack, mesh = tmp_path / "pack", xpsquares.mesh_dir(home)
    dsf, placed = mesh / dsf_rel_path(*SQ), pack / dsf_rel_path(*SQ)
    squares.choose(home)

    def fly(prepared: session.Prepared) -> None:
        st = squares.stream(pack, tmp_path, [], airports=prepared.airports)
        try:
            squares.made(st)
        finally:
            squares.close(st)

    fly(prepare(xp, pack, airports="all"))
    assert sharp_at(mesh) == {"LAAA", "XSTRIP"}
    assert "airports" not in meshstore.squares_of(mesh)["+47+011"]
    was = dsf.stat().st_mtime_ns
    prepare(xp, pack, airports="all")
    assert placed.is_file() and dsf.stat().st_mtime_ns == was

    icao = AirportChoice("icao")
    xpsquares.settle(home, xp, quiet, True, False, pack=pack, airports=icao)  # X-Plane running
    assert dsf.is_file() and placed.is_file()
    said: list[str] = []
    prepared = prepare(xp, pack, said)  # the default: those with an ICAO code
    assert any("the airports to make sharper changed" in line for line in said)
    assert not any("set up again" in line for line in said)
    assert not dsf.exists() and not placed.exists()
    fly(prepared)
    assert sharp_at(mesh) == {"LAAA"} and placed.is_file()
    assert not changed_regions([mesh], pack)  # a start is not refused with X-Plane running
    was = dsf.stat().st_mtime_ns

    # the flight's airports: the same one here, then none of the square's
    plans = [flight("LAAA", "LBBB"), flight("LBBB")]
    monkeypatch.setattr(session, "last_plan", lambda user, wait_s: (plans[0], ""))
    mine = {"airports": "flight", "simbrief_user": "someone"}
    prepare(xp, pack, **mine)
    assert dsf.stat().st_mtime_ns == was
    prepare(xp, pack, max_zoom_airports=16)  # airports use the ground's zoom: nothing to remake
    assert dsf.stat().st_mtime_ns == was
    plans.pop(0)
    prepared = prepare(xp, pack, **mine)
    assert not dsf.exists()
    said = []
    prepare(xp, pack, said, **mine)  # already deleted: not logged again
    assert not any("changed" in line for line in said)
    fly(prepared)
    assert sharp_at(mesh) == set() and placed.is_file()

    # no SimBrief plan: the square is remade with no sharper airport
    fly(prepare(xp, pack, airports="all"))
    assert sharp_at(mesh) == {"LAAA", "XSTRIP"}
    monkeypatch.setattr(session, "last_plan", lambda user, wait_s: (None, "no answer"))
    prepared = prepare(xp, pack, **mine)
    assert not dsf.exists()
    fly(prepared)
    assert sharp_at(mesh) == set() and placed.is_file()


def test_a_new_flight_while_live_runs(
    tmp_path: Path, home: Path, square: bytes, airports: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No square is made until the new flight's plan is read. A square made for the last flight is
    deleted unless the pack or X-Plane holds it."""
    xp = squares.xplane_with(tmp_path, {SQ: square})
    pack, mesh = tmp_path / "pack", xpsquares.mesh_dir(home)
    squares.choose(home)
    prepare(xp, pack, airports="all")
    st = squares.stream(pack, tmp_path, [])
    maker, dsf = st.xplane_mesh, mesh / dsf_rel_path(*SQ)
    try:
        st._airports_until = float("inf")
        with pytest.raises(SquareWaitError) as waits:
            maker.come(SQ)
        assert "flight plan" in str(waits.value.why) and not maker.making
        st._airports_until = 0.0
        squares.made(st)
        st.take_airports(flight("LAAA"))
        assert maker.choice == EVERY  # the settings do not follow the flight
        st.airports_follow = True
        assert (pack / dsf_rel_path(*SQ)).is_file()
        st.take_airports(flight("LAAA"))
        assert dsf.is_file() and maker.choice.flight == {"LAAA"}  # the pack holds it: it stays

        st.names.want(set(), set(), (0.5, 0.5))
        st.names.take_away(SQ)
        st.names.done.discard(SQ)
        st.names.present.discard(SQ)
        assert SQ not in st.names.held()
        maker.choose(EVERY, lambda sq: False)
        st.take_airports(flight("LBBB"))
        assert dsf.is_file()  # X-Plane may hold it still: the aircraft is over it
        maker.choose(EVERY, lambda sq: False)
        st.plan(Fix(10.5, 10.5), x_plane_there=False)  # gone far away
        st.take_airports(flight())  # a plan that names none changes nothing
        assert dsf.is_file()
        waited: list[bool] = []

        def asked(user: str):
            waited.append(maker.undecided())
            return flight("LBBB"), ""

        monkeypatch.setattr("orthostudio.live.streamer.last_plan", asked)
        st.simbrief_user = "someone"
        st.refresh_flight_plan()
        assert squares.wait_for(lambda: st.flight_plan is not None)
        assert not dsf.exists() and SQ not in maker.made
        assert waited == [True] and not maker.undecided()  # they wait only until SimBrief answers
        st.names.want({SQ}, {SQ}, (SQ[0] + 0.5, SQ[1] + 0.5))
        st.plan(Fix(SQ[0] + 0.5, SQ[1] + 0.5), x_plane_there=False, starting=True)
        squares.made(st)
        assert sharp_at(mesh) == set()
    finally:
        squares.close(st)


def test_the_plan_is_asked_before_the_squares_of_a_start(
    tmp_path: Path, home: Path, square: bytes, airports: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the first squares would be made with the last flight's airports."""
    xp = squares.xplane_with(tmp_path, {SQ: square})
    pack = tmp_path / "pack"
    squares.choose(home)
    prepare(xp, pack, airports="all")
    st = squares.stream(pack, tmp_path, [])
    did: list[str] = []
    monkeypatch.setattr(st, "refresh_flight_plan", lambda: did.append("SimBrief"))
    monkeypatch.setattr(st, "plan", lambda *a, **k: did.append("squares") or {})
    try:
        run(st, ScriptedXPlane(), Fix(47.5, 11.5), should_stop=lambda: bool(did), log=quiet)
        assert did[:2] == ["SimBrief", "squares"]
    finally:
        squares.close(st)


def test_a_new_flight_while_a_square_is_being_made(
    tmp_path: Path, home: Path, square: bytes, airports: Path
) -> None:
    """If the airports change while a square is being made, that square never goes into the pack:
    it is made again."""
    xp = squares.xplane_with(tmp_path, {SQ: square})
    pack, mesh = tmp_path / "pack", xpsquares.mesh_dir(home)
    squares.choose(home)
    prepare(xp, pack, airports="all")
    st = squares.stream(pack, tmp_path, [])
    maker = st.xplane_mesh
    st.airports_follow = True
    try:
        st.names._make_batch([SQ])
        assert SQ in maker.making
        st.take_airports(flight("LAAA"))
        maker.making[SQ].result(timeout=120)
        with pytest.raises(SquareWaitError):
            maker.come(SQ)
        assert SQ not in maker.made and SQ in maker.making
        squares.made(st)
        assert sharp_at(mesh) == {"LAAA"} and (pack / dsf_rel_path(*SQ)).is_file()
    finally:
        squares.close(st)


def test_a_start_with_x_plane_running_sees_the_squares_of_the_last_flight(
    tmp_path: Path, home: Path, square: bytes, airports: Path
) -> None:
    """A start with X-Plane running leaves the last flight's squares. Reading the plan in flight
    then deletes those that nothing holds, even if the plan is the same."""
    xp = squares.xplane_with(tmp_path, {SQ: square})
    pack, mesh = tmp_path / "pack", xpsquares.mesh_dir(home)
    squares.choose(home)
    prepare(xp, pack, airports="all")
    st = squares.stream(pack, tmp_path, [])
    squares.made(st)
    squares.close(st)
    mine = of_flight(flight("LAAA"))
    xpsquares.settle(home, xp, quiet, True, False, pack=pack, airports=mine)  # X-Plane running
    dsf = mesh / dsf_rel_path(*SQ)
    assert dsf.is_file()
    st = squares.stream(pack, tmp_path, [], airports=mine)
    maker = st.xplane_mesh
    try:
        maker.choose(mine, lambda sq: False)  # X-Plane or the pack holds it
        assert dsf.is_file()
        maker.compared = False
        maker.choose(mine, lambda sq: True)
        assert not dsf.exists() and SQ not in maker.made
    finally:
        squares.close(st)


# --- the ready-made meshes (Live's own, another tool's) ------------------------------------------


def zl18(lat: float, lon: float) -> Texture:
    """The ZL18 texture that holds a point."""
    n = 2**18
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return Texture(y - y % 16, x - x % 16, "BI", 18)


def test_the_textures_of_a_chosen_airport(airports: Path) -> None:
    """A texture goes with the nearest airport, up to 3 km from its runways. 0.01 degree of
    latitude is 1.1 km. LAAA's runway goes from 11.3 to 11.32, XSTRIP's from 11.7 to 11.72."""
    icao = SharpTextures(airports, AirportChoice("icao"))
    assert icao(zl18(47.5, 11.31)) and not icao(zl18(47.5, 11.71))
    assert icao(zl18(47.525, 11.31)) and not icao(zl18(47.55, 11.31))  # 2.5 km, 5 km
    assert not icao(zl18(47.2, 11.5))  # no airport of the list there
    assert icao(zl18(46.5, 11.51))  # the airport to the south
    flown = SharpTextures(airports, of_flight(flight("LBBB")))
    assert flown(zl18(46.5, 11.51)) and not flown(zl18(47.5, 11.31))
    none = SharpTextures(airports, AirportChoice("none"))
    assert not none(zl18(47.5, 11.31))
    assert none(Texture(0, 0, "BI", 16))  # not an airport's texture: nothing to choose
    assert SharpTextures(airports, EVERY)(zl18(47.2, 11.5))
    missing = SharpTextures(airports.with_name("none.sqlite"), AirportChoice("icao"))
    assert missing(zl18(47.5, 11.71))  # no list: every airport, as before the choice


def test_two_airports_side_by_side(tmp_path: Path) -> None:
    """Close to a chosen airport, a texture is sharp even when another one is nearer. Farther, the
    nearest decides."""
    tex = zl18(47.5, 11.31)
    south, west, north, _east = tex.bounds
    index = AirportIndex(tmp_path / "airports.sqlite")

    def sharp(chosen_km: float, other_km: float) -> bool:
        """LAAA that far south of the texture, a strip without a code that far north of it."""
        apt = tmp_path / "apt.dat"
        both = airport("LAAA", south - chosen_km / 111.2, 11.3, True)
        both += airport("XSTRIP", north + other_km / 111.2, 11.3, False)
        apt.write_text(f"I\n1200 Version\n\n{both}99\n")
        index.build(apt)
        return SharpTextures(index.db, AirportChoice("icao"))(tex)

    assert sharp(0.6, 0.1)
    assert not sharp(1.0, 0.1)
    assert sharp(1.0, 2.0)
    assert not sharp(3.5, 4.0)

    # to the east, a degree is shorter: 2.5 km there
    beside = west - 2.5 / (111.2 * math.cos(math.radians(south))) - 0.02
    (tmp_path / "apt.dat").write_text(
        f"I\n1200 Version\n\n{airport('LAAA', (south + north) / 2, beside, True)}99\n"
    )
    index.build(tmp_path / "apt.dat")
    assert SharpTextures(index.db, AirportChoice("icao"))(tex)


MAJOR, STRIP = zl18(45.4, 6.31).dds_name, zl18(45.4, 6.7).dds_name


@pytest.fixture
def ready_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Prepare:
    """Starts Live on a ready-made mesh with ZL18 textures at an ICAO airport and at a strip.
    Gives the width of both files once the squares are made, and what the start said."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    listed(tmp_path, airport("LAAA", 45.4, 6.3, True) + airport("XSTRIP", 45.4, 6.69, False))
    xp, pack = make_xplane(tmp_path), tmp_path / "pack"
    source = make_source(
        tmp_path, tile=(45, 6), textures=[MAJOR.removesuffix(".dds"), STRIP.removesuffix(".dds")]
    )
    monkeypatch.setattr(session, "last_plan", lambda user, wait_s: (flight("LAAA", "LBBB"), ""))
    monkeypatch.setattr(session, "is_installed", lambda *a: True)
    folder_link(pack, xp / "Custom Scenery" / "z_osxp_live")
    choice = session.airport_choice

    def start(which: str, running: bool = False, **changed) -> tuple[int, int, list[str]]:
        said: list[str] = []
        monkeypatch.setattr(session, "xplane_running", lambda: running)
        given = {"max_zoom": 16, "max_zoom_airports": 18, "simbrief_user": "someone", **changed}
        options = session.Options(
            xplane=xp, pack=pack, source=source, no_plugin=True, airports=which, **given
        )
        # a test flight's own region has every airport: chosen here as on an installed one
        monkeypatch.setattr(
            session, "airport_choice", lambda o, log: choice(replace(o, source=None), log)
        )
        session.prepare(options, log=said.append)
        make_squares(pack)
        return side(pack / "textures" / MAJOR), side(pack / "textures" / STRIP), said

    return start


def listed(tmp_path: Path, text: str) -> None:
    apt = tmp_path / "apt.dat"
    apt.write_text(f"I\n1200 Version\n\n{text}99\n")
    AirportIndex(default_index_path()).build(apt)


def side(path: Path) -> int:
    return dds.size_of(dds.read_top(path))


def test_the_choice_on_a_ready_made_mesh(ready_made: Prepare, tmp_path: Path) -> None:
    """The airports not chosen are built at the ground's zoom, in a smaller file."""
    pack = tmp_path / "pack"
    assert ready_made("icao")[:2] == (4096, 1024)
    assert region_zooms(pack) == Zooms(16, 18, AirportChoice("icao"))
    tops = file_tops(pack)
    assert (tops(MAJOR), tops(STRIP)) == (0, 2)
    st = Streamer(pack, None, lambda on_piece: None, 16, 18)
    assert (st.top_of(MAJOR), st.top_of(STRIP)) == (0, 2)  # what the stream builds
    assert ready_made("all")[:2] == (4096, 4096)
    assert region_zooms(pack) == Zooms(16, 18)
    assert ready_made("flight")[:2] == (4096, 1024)
    assert ready_made("flight", simbrief_user="")[:2] == (1024, 1024)  # none without a plan
    assert ready_made("icao", max_zoom=17, max_zoom_airports=19)[:2] == (8192, 2048)
    assert ready_made("icao", max_zoom=14)[:2] == (4096, 512)  # ZL15 at least at airports
    assert ready_made("flight", max_zoom_airports=16)[:2] == (1024, 1024)
    assert region_zooms(pack).airports == EVERY  # as the ground: nothing to choose


def test_the_choice_waits_for_x_plane_to_quit(ready_made: Prepare, tmp_path: Path) -> None:
    """X-Plane keeps a texture at the size it first read. A start with it running goes on with the
    airports as they were, never refused."""
    assert ready_made("all")[:2] == (4096, 4096)
    *sizes, said = ready_made("icao", running=True)
    assert sizes == [4096, 4096] and any("stay as they were" in line for line in said)
    assert region_zooms(tmp_path / "pack").airports == EVERY
    *sizes, said = ready_made("icao")
    assert sizes == [4096, 1024] and not any("stay as they were" in line for line in said)


def test_the_list_of_airports_changes(ready_made: Prepare, tmp_path: Path) -> None:
    """The pack keeps the list its textures were sized with until a start with X-Plane closed."""
    assert ready_made("icao")[:2] == (4096, 1024)
    listed(tmp_path, airport("LAAA", 45.4, 6.3, True) + airport("LCCC", 45.4, 6.69, True))
    assert file_tops(tmp_path / "pack")(STRIP) == 2
    assert ready_made("icao", running=True)[:2] == (4096, 1024)
    assert ready_made("icao")[:2] == (4096, 4096)  # the strip has an ICAO code now
    default_index_path().unlink()
    *sizes, said = ready_made("icao")
    assert sizes == [4096, 4096] and any("no airport list" in line for line in said)


def test_a_new_choice_leaves_the_other_squares_ready(ready_made: Prepare, tmp_path: Path) -> None:
    """Only the squares whose textures change size are taken out of the pack, so a start does not
    make every square again. A new zoom changes them all."""
    pack = tmp_path / "pack"
    ready_made("all")
    ours = pack / dsf_rel_path(45, 6)
    other, file = pack / dsf_rel_path(40, 6), pack / "terrain" / "kept.ter"
    other.parent.mkdir(parents=True, exist_ok=True)
    for path in (other, file):
        path.write_bytes(b"")
    assert ours.is_file()
    listed_now = default_index_path()
    set_zooms(pack, Zooms(16, 18, AirportChoice("icao")), quiet, listed_now)
    assert not ours.exists() and other.is_file() and file.is_file()
    set_zooms(pack, Zooms(17, 18, AirportChoice("icao")), quiet, listed_now)
    assert not other.exists() and not file.exists()


def test_the_squares_x_plane_s_mesh_lacks(tmp_path: Path, airports: Path) -> None:
    """With X-Plane's mesh, its squares have ZL18 textures at the chosen airports only: they keep
    their size. The choice sizes the textures of the squares another mesh gives."""
    pack = tmp_path / "pack"
    ours, live, other = (tmp_path / name for name in ("z_xplane_mesh", "z_osxp_eur", "z_other"))
    held = {str(ours): frozenset({SQ}), str(live): frozenset({SQ, BESIDE})}
    assert squares_cut_here([ours, live], held) == (2, {SQ})
    assert squares_cut_here([ours, live, other], held, {SQ: other}) == (2, frozenset())
    marker = {
        "sources": [str(ours), str(live)],
        "held": {key: [tile_name(*sq) for sq in squares] for key, squares in held.items()},
    }
    (pack / "_live").mkdir(parents=True)
    (pack / REGION_MARKER).write_text(json.dumps(marker))
    flown = Zooms(16, 18, of_flight(flight("LDDD")))  # neither airport
    tops = texture_tops(flown, pack, airports)
    assert tops(zl18(47.5, 11.71).dds_name) == 0 and tops(zl18(46.5, 11.51).dds_name) == 2
    assert tops("23296_33152_BI16.dds") == 0
    options, choice = session.Options(), flown.airports
    assert session.pack_zooms(options, choice, True, quiet) == flown
    assert session.pack_zooms(options, choice, False, quiet) == Zooms(16, 18)


def test_the_list_read_once_gives_the_same_airports(tmp_path: Path) -> None:
    """One reading for many squares, or one for each: the same airports, those just outside a
    square included."""
    apt = tmp_path / "apt.dat"
    text = airport("LAAA", 47.5, 11.3, True) + airport("LBBB", 46.95, 11.95, True)
    apt.write_text(f"I\n1200 Version\n\n{text}{airport('XSTRIP', 47.05, 11.02, False)}99\n")
    airports = tmp_path / "airports.sqlite"
    index = AirportIndex(airports)
    index.build(apt)
    every = listed_airports_by_square(index)
    icao = AirportChoice("icao")
    token_of = tokens(airports, icao)
    for lat in range(45, 49):
        for lon in range(10, 13):
            tile = TileRef(lat, lon)
            alone = {a.ident for a in listed_airports(index, tile)}
            assert {a.ident for a in every.get((lat, lon), [])} == alone
            assert token_of(tile) == token(airports, tile, icao)
    assert {a.ident for a in every[47, 12]} == {"LBBB"} and len(every[SQ]) == 3
    assert tokens(airports, EVERY)(TILE) == tokens(None, icao)(TILE) == ""


def test_a_start_does_not_wait_long_for_simbrief(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    def slow(user: str, wait_s: float):
        waits.append(wait_s)
        return None, "no answer"

    monkeypatch.setattr(session, "last_plan", slow)
    options = session.Options(airports="flight", simbrief_user="someone")
    assert session.airport_choice(options, quiet) == AirportChoice("none")
    assert waits == [5.0]


def test_the_smallest_textures_at_airports(tmp_path: Path) -> None:
    """With airports at ZL15, the mesh's ZL18 textures are 512 px files."""
    from orthostudio.live import dds
    from orthostudio.live.region import Zooms, ensure_neutral
    from orthostudio.live.waterphoto import water_top

    top = Zooms(15, 15).top(18)
    assert dds.size_of(top) == 512 and water_top(top) == 4
    assert dds.read_top(ensure_neutral(tmp_path, top)) == top


def test_the_command_line_takes_the_window_s_choice(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command line uses the airports chosen in the window. A ground zoom given there raises the
    airports' zoom."""
    from typer.testing import CliRunner

    from orthostudio.live import settings
    from orthostudio.live.__main__ import app

    taken: list[session.Options] = []
    saved = LiveSettings(airports="all")
    monkeypatch.setattr(settings, "settings_at_start", lambda xplane: saved)

    def prepare(options: session.Options, log) -> session.Prepared:
        taken.append(options)
        raise session.RefusedError("far enough")

    monkeypatch.setattr(session, "prepare", prepare)
    for given in ([], ["--max-zoom", "17", "--max-zoom-airports", "16"]):
        got = CliRunner().invoke(app, ["stream", *given])
        assert "far enough" in got.output
    assert [(o.max_zoom, o.max_zoom_airports, o.airports) for o in taken] == [
        (16, 18, "all"),
        (17, 17, "all"),
    ]


@pytest.mark.parametrize(
    ("which", "choice", "follows"),
    [
        ("flight", AirportChoice("none"), True),  # no plan yet: the next one counts
        ("flight", AirportChoice("none", remake=False), False),  # airports use the ground's zoom
        ("icao", AirportChoice("icao"), False),
    ],
)
def test_the_stream_follows_the_plan_only_where_asked(
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    which: str,
    choice: AirportChoice,
    follows: bool,
) -> None:
    given: dict = {}

    class StopHereError(Exception):
        pass

    def streamer(*args, **kwargs):
        given.update(kwargs)
        raise StopHereError

    monkeypatch.setattr("orthostudio.live.streamer.Streamer", streamer)
    monkeypatch.setattr(session, "default_cache_path", lambda: tmp_path / "photos.sqlite")
    prepared = session.Prepared(tmp_path, tmp_path, None, None, airports=choice)
    options = session.Options(airports=which, season="summer", port=49000)
    with pytest.raises(StopHereError):
        session.follow(prepared, options, quiet)
    assert (given["airports"], given["airports_follow"]) == (choice, follows)
