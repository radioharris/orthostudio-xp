# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""What the tests of OrthoStudio XP Live share: an AutoOrtho-like source pack, an X-Plane folder,
a downloader that answers at once, and a look at where a file's blocks sit on the disk."""

from __future__ import annotations

import io
import math
import struct
import time
from collections.abc import Iterable
from pathlib import Path


def atom(atom_id: bytes, payload: bytes) -> bytes:
    return atom_id[::-1] + struct.pack("<I", len(payload) + 8) + payload


def fake_dsf(terrains: Iterable[str]) -> bytes:
    tert = atom(b"TERT", b"".join(t.encode() + b"\0" for t in terrains))
    defn = atom(b"DEFN", tert + atom(b"OBJT", b"") + atom(b"POLY", b""))
    head = atom(b"HEAD", atom(b"PROP", b"sim/west\0" + b"6\0"))
    return b"XPLNEDSF" + struct.pack("<i", 1) + head + defn + atom(b"GEOD", b"\0" * 16) + b"\0" * 16


def put(pack: Path, square: tuple[int, int], data: bytes = b"XPLNEDSF") -> Path:
    """A DSF of ``pack`` on ``square``, holding ``data``, where X-Plane looks for it."""
    from orthostudio.live.geo import dsf_rel_path

    path = pack / dsf_rel_path(*square)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def make_source(root: Path, tile=(45, 6), textures=("23296_33152_BI16",)) -> Path:
    """A source pack with a DSF on ``tile`` and on each square its textures lie on, as a region's
    DSFs name the textures of their squares (``names.RegionTextures.owner``), each naming one plain
    and one water-overlay .ter per texture lying on it, as a real DSF does."""
    from orthostudio.live.evict import tiles_of
    from orthostudio.live.geo import parse_texture_name

    src = root / "z_ao_test"
    on = {name: tiles_of(parse_texture_name(f"{name}.dds")) for name in textures}
    squares = {tile}.union(*on.values())
    (src / "terrain").mkdir(parents=True)
    (src / "textures").mkdir()
    for name in textures:
        (src / "terrain" / f"{name}.ter").write_text(
            f"A\n800\nTERRAIN\n\nLOAD_CENTER 45.5 6.5 7000 4096\nBASE_TEX_NOWRAP "
            f"../textures/{name}.dds\nNO_ALPHA\n"
        )
        (src / "terrain" / f"{name}_water_overlay.ter").write_text(
            f"A\n800\nTERRAIN\n\nBASE_TEX_NOWRAP ../textures/{name}.dds\nBORDER_TEX "
            f"../textures/water_transition.png\nWET\n"
        )
    (src / "textures" / "water_transition.png").write_bytes(b"\x89PNG fake")
    for square in sorted(squares):
        named = [n for n in textures if square in on[n]]
        terrains = [f"terrain/{n}{kind}.ter" for n in named for kind in ("", "_water_overlay")]
        put(src, square, fake_dsf(["terrain_Water", *terrains]))
    return src


def live_names(
    pack: Path, busy=lambda name: False, forget=lambda name: None, log=None, night=False, **more
):
    """The ``Names`` of a pack set up (``orthostudio.live.names``), as the streamer makes it,
    nothing made yet; ``more``: its other arguments (``water``, ``level_of``...)."""
    import threading

    from orthostudio.live.geo import parse_texture_name
    from orthostudio.live.names import Names, RegionTextures
    from orthostudio.live.region import front_of_pack, pack_held, region_zooms, sources_of_pack
    from orthostudio.live.streamer import TextureIndex

    sources = sources_of_pack(pack)
    region = RegionTextures(sources, front=front_of_pack(pack), held=pack_held(pack))
    index = TextureIndex(region.entries())
    zooms = region_zooms(pack)

    def top_of(name: str) -> int:
        return zooms.top(parse_texture_name(name).zoom)

    more.setdefault("ground", region.dsf_of)  # each DSF put in after its files, as in a flight
    return Names(
        pack,
        index.by_tile,
        sources,
        top_of,
        threading.Lock(),
        busy=busy,
        forget=forget,
        log=log or (lambda _: None),
        others=region.others,
        night=night,
        **more,
    )


def ground_of(pack: Path, square: tuple[int, int]) -> Path | None:
    """The DSF the pack takes for ``square`` (``names.RegionTextures.dsf_of``, from the claims it
    was set up with): what ``Names.make`` puts in after the square's files."""
    from orthostudio.live.names import RegionTextures
    from orthostudio.live.region import front_of_pack, pack_held, sources_of_pack

    region = RegionTextures(sources_of_pack(pack), front=front_of_pack(pack), held=pack_held(pack))
    return region.dsf_of(square)


def square_of(name: str) -> tuple[int, int]:
    """The square of a texture's centre."""
    import math

    from orthostudio.live.geo import parse_texture_name

    lat, lon = parse_texture_name(f"{name.removesuffix('.dds')}.dds").center
    return math.floor(lat), math.floor(lon)


def make_squares(pack: Path, busy=lambda name: False):
    """The files of every square of the pack's regions made, its DSF last, as Live makes those
    round the aircraft (``orthostudio.live.names``): the ``Names`` that made them."""
    from orthostudio.live.evict import tiles_of
    from orthostudio.live.geo import parse_texture_name
    from orthostudio.live.overlays import squares_of

    names = live_names(pack, busy)
    squares = {
        square
        for entries in names.by_tile.values()
        for entry in entries
        for square in tiles_of(parse_texture_name(entry[0]))
    } | {square for source in names.sources for square in squares_of(source)}
    for square in sorted(squares):
        names.make(square)
        names.done.add(square)
    return names


def make_xplane(root: Path) -> Path:
    xp = root / "X-Plane 12"
    scenery = xp / "Custom Scenery"
    (scenery / "z_ao_eur").mkdir(parents=True)
    (scenery / "scenery_packs.ini").write_text(
        "I\n1000 Version\nSCENERY\n\n"
        "SCENERY_PACK Custom Scenery/Aerosoft - LFMN Nice Cote d Azur X/\n"
        "SCENERY_PACK *GLOBAL_AIRPORTS*\n"
        "SCENERY_PACK Custom Scenery/simHeaven_X-WORLD-Pro_Library/\n"
        "SCENERY_PACK Custom Scenery/z_ao_eur/\n"
        "SCENERY_PACK Custom Scenery/z_autoortho/\n"
    )
    return xp


def put_airports(xp: Path, *airports: tuple[str, float, float]) -> None:
    """X-Plane's airport file in ``xp``, with one runway at each (code, latitude, longitude)."""
    lines = ["A", "1200 Generated by hand", ""]
    for code, lat, lon in airports:
        ends = f"09 {lat} {lon} 0 0 1 0 0 0 27 {lat} {lon + 0.02} 0 0 1 0 0 0"
        lines += [f"1 0 0 0 {code} {code}", f"1302 icao_code {code}", f"100 45 1 0 0 0 0 0 {ends}"]
    path = xp / "Global Scenery" / "Global Airports" / "Earth nav data" / "apt.dat"
    path.parent.mkdir(parents=True, exist_ok=True)
    (xp / "Resources").mkdir(exist_ok=True)  # a folder Build takes for X-Plane's
    path.write_text("\n".join([*lines, "99", ""]), encoding="utf-8")


def bc1_texel(blocks: bytes, width: int, x: int, y: int):
    """The RGB of texel (x, y) of a BC1 level ``width`` texels wide."""
    bw = max(1, width // 4)
    c0, c1, idx = struct.unpack_from("<HHI", blocks, ((y // 4) * bw + x // 4) * 8)

    def rgb(c):
        return ((c >> 11) & 31) * 255 // 31, ((c >> 5) & 63) * 255 // 63, (c & 31) * 255 // 31

    p0, p1 = rgb(c0), rgb(c1)
    if c0 > c1:
        palette = [
            p0,
            p1,
            tuple((2 * a + b) // 3 for a, b in zip(p0, p1, strict=False)),
            tuple((a + 2 * b) // 3 for a, b in zip(p0, p1, strict=False)),
        ]
    else:
        palette = [p0, p1, tuple((a + b) // 2 for a, b in zip(p0, p1, strict=False)), (0, 0, 0)]
    return palette[(idx >> (2 * ((y % 4) * 4 + x % 4))) & 3]


try:
    import ispc_texcomp  # noqa: F401
    import numpy  # noqa: F401
    from PIL import Image
except ImportError:  # pragma: no cover - outside the project's environment
    Image = None

NAMES = ("23296_33152_BI16", "23296_33168_BI16")


def jpeg_body():
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (180, 60, 60)).save(buf, "JPEG")
    return buf.getvalue()


def decode_bc1(blob: bytes, side: int):
    """The RGB uint8 pixels of one BC1 level ``side`` px wide (at least 4)."""
    from orthostudio.textures.bcdecode import decode_blocks

    return decode_blocks(blob, side, side, "bc1")[..., :3]


class FakeDownloader:
    """Answers every piece from a thread of its own; pieces in ``slow`` after ``delay`` seconds,
    or once ``released`` is set (a threading.Event): when the test says, whatever the machine's
    speed."""

    def __init__(self, on_piece, slow=(), delay=0.0, released=None):
        import threading

        self.on_piece, self.slow, self.delay = on_piece, set(slow), delay
        self.released = released
        self.body = jpeg_body()
        self.downloaded = self.bytes = self.failed = 0
        self.asked = []
        self._threads = []
        self._lock = threading.Lock()

    def submit(self, key, priority):
        import threading

        with self._lock:
            self.asked.append(key)

        def answer():
            if key in self.slow:
                if self.released is not None:
                    self.released.wait(60)
                else:
                    time.sleep(self.delay)
            self.downloaded += 1
            self.on_piece(key, 1, self.body)

        t = threading.Thread(target=answer, daemon=True)
        t.start()
        self._threads.append(t)

    def close(self):
        pass


def disk_clones(folder: Path) -> bool:
    """Whether the disk of ``folder`` clones files (APFS, btrfs, xfs): a texture's unbuilt levels
    are the neutral texture's there, and a hole elsewhere (NTFS, ext4), which reads as zeros
    (orthostudio.live.filesystem)."""
    from orthostudio.live.clone import clones_work

    return clones_work(folder)


def unbuilt(neutral_level: bytes, folder: Path) -> bytes:
    """What a level of a texture that is not built reads as on the disk of ``folder``: the neutral
    texture's own, or zeros where the disk clones nothing."""
    return neutral_level if disk_clones(folder) else bytes(len(neutral_level))


F_LOG2PHYS_EXT = 65


def file_extents(path: Path) -> list[tuple[int, int, int]]:
    """[(file offset, device offset, length)] of every contiguous run of the file, in bytes
    (APFS)."""
    import fcntl
    import os

    fd = os.open(path, os.O_RDONLY)
    try:
        size = os.fstat(fd).st_size
        out = []
        offset = 0
        while offset < size:
            # struct log2phys { uint l2p_flags; off_t l2p_contigbytes; off_t l2p_devoffset; },
            # packed 4
            res = fcntl.fcntl(fd, F_LOG2PHYS_EXT, struct.pack("=Iqq", 0, size - offset, offset))
            _, contig, dev = struct.unpack("=Iqq", res)
            if contig <= 0:
                break
            out.append((offset, dev, contig))
            offset += contig
        return out
    finally:
        os.close(fd)


def save_settings(settings) -> None:
    """Live's settings (``LiveSettings``) written as they are, the rest of ``live.toml`` as it was
    (``settings.saved_with``, the one way Live writes them)."""
    from orthostudio.live.settings import saved_with

    saved_with(lambda _: settings.model_dump())


def other_meshes(folders, given=(), front=()):
    """The folders of other tools' meshes ``folders``, top first, read on the disk now, after the
    regions ``given``, with the squares put in front of Live ``front``: as Live finds them
    (``scenery.other_mesh_found``), neither its settings nor what it kept read."""
    from orthostudio.live.region import start_held
    from orthostudio.live.scenery import _given_by, read_folders

    folders, given = list(folders), list(given)
    held = start_held(given, Path("no pack"), xplane_running=False)
    return _given_by(folders, read_folders(folders, given, held), front)


def set_up(source, pack: Path, **kw):
    """``region.setup_region`` as a start calls it, with what Live's own regions hold for it
    (``region.start_held``, X-Plane as ``xplane_running`` says, closed where not given)."""
    from orthostudio.live.region import setup_region, start_held

    sources = [source] if isinstance(source, Path) else list(source)
    running = kw.pop("xplane_running", lambda: False)()
    return setup_region(sources, pack, held=start_held(sources, pack, running), **kw)


def to_redo(sources, pack: Path, front=None) -> bool:
    """``region.pack_to_redo`` for a start with X-Plane closed (``region.start_held``)."""
    from orthostudio.live.region import pack_to_redo, start_held

    sources = list(sources)
    return pack_to_redo(sources, pack, front, held=start_held(sources, pack, False))


def textures(sources, **kw):
    """``names.RegionTextures`` as a start with X-Plane closed would hold Live's own regions
    (``region.start_held``), no pack named."""
    from orthostudio.live.names import RegionTextures
    from orthostudio.live.region import start_held

    sources = list(sources)
    return RegionTextures(sources, held=start_held(sources, Path("no pack"), False), **kw)


def under_x_plane(tmp_path: Path, monkeypatch, pack: Path):
    """A start (``session.Options``) on Live's pack ``pack``, set up already, with X-Plane running
    and Live's line in its list, nothing else looked at: the meshes it sets the pack up from the
    test's (``session.default_meshes``, or the option ``source``)."""
    from orthostudio.live import osxpregions, scenery, session, winsearch
    from orthostudio.live.filesystem import folder_link
    from orthostudio.live.pack import LINK_NAME

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = make_xplane(tmp_path)
    monkeypatch.setattr(winsearch, "keep_out", lambda folder, log=None: None)
    monkeypatch.setattr(osxpregions, "settle", lambda root, log, swap: None)
    monkeypatch.setattr(session, "_overlays", lambda *args, **kwargs: None)
    monkeypatch.setattr(session, "is_installed", lambda *a: True)
    folder_link(pack, xp / "Custom Scenery" / LINK_NAME)  # as Live links it there
    monkeypatch.setattr(session, "xplane_running", lambda: True)
    monkeypatch.setattr(scenery, "xplane_running", lambda: True)  # what a start's claims read
    return session.Options(xplane=xp, pack=pack, no_plugin=True)


# --- Live's mesh by square: a stand-in for its host, and a world of two squares --------------

MESH_URL = "https://host.test"
MESH_WORLD = "2026-11-18"
WEST, EAST = (45, 5), (45, 6)
LAND_W = "23440_33760_BI16"  # on WEST alone, its rivers faded
EDGE = "23440_33856_BI16"  # on both, centred in EAST: WEST names its land, EAST its rivers too
SEA_E = "23440_33872_BI16"  # on EAST alone, with sea (its mask in EAST's mesh file)


def zipped(members: dict[str, bytes]) -> bytes:
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return out.getvalue()


class MeshHost:
    """A stand-in for the host that serves Live's mesh (no network): files by path, the paths
    asked, a switch to go down, a status to answer every request with or some paths alone
    (``answers``), files to spoil."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.down = False
        self.status: int | None = None
        self.answers: dict[str, int] = {}
        self.asked: list[str] = []
        self.agents: set[str] = set()

    def client(self):
        import httpx

        from orthostudio.live import meshstore

        def answer(request: httpx.Request) -> httpx.Response:
            self.asked.append(request.url.path)
            self.agents.add(request.headers.get("user-agent", ""))
            if self.down:
                raise httpx.ConnectError("down", request=request)
            if self.status is not None:
                return httpx.Response(self.status)
            if request.url.path in self.answers:
                return httpx.Response(self.answers[request.url.path])
            data = self.files.get(request.url.path.lstrip("/"))
            return httpx.Response(404) if data is None else httpx.Response(200, content=data)

        return httpx.Client(
            transport=httpx.MockTransport(answer), headers={"User-Agent": meshstore.USER_AGENT}
        )

    def zips(self) -> list[str]:
        return [p for p in self.asked if p.endswith(".zip")]

    def world(
        self,
        squares: dict[str, dict[str, bytes]],
        world: str = MESH_WORLD,
        since: dict | None = None,
        min_live: str | None = None,
        region: str = "eur",
    ) -> None:
        """A world of squares {square: {kind: zip bytes}} in ``region``, live.json naming it."""
        import hashlib
        import json

        from orthostudio import __version__
        from orthostudio.live import meshstore

        def entry(path: str, data: bytes, when: str) -> dict:
            self.files[path] = data
            return {
                "path": path,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "unpacked": len(data),
                "since": when,
            }

        folders = {
            "mesh": f"{world}/squares",
            "rivers": f"{world}/squares/rivers",
            "sea": f"{world}/squares/sea",
            "overlay": "overlay-squares",
            "night": "night-squares",
            "xplane-water": "xplane-water",
        }
        listed = {}
        for square, kinds in squares.items():
            listed[square] = {}
            for kind, data in kinds.items():
                path = f"{region}/{folders[kind]}/{square}.zip"
                listed[square][kind] = entry(path, data, (since or {}).get((square, kind), world))
        lst = json.dumps({"format": 3, "region": region, "release": world, "squares": listed})
        top_entry = entry(f"{region}/{world}/squares.json", lst.encode(), world)
        del top_entry["since"]
        top = {
            "format": 3,
            "min_live": min_live or __version__,
            "world": world,
            "regions": {region: top_entry},
        }
        self.files[meshstore.ENTRY] = json.dumps(top).encode()


def mesh_files(
    square: tuple[int, int], dsf: bytes = b"XPLNEDSF", rivers: bool = True, overlay: bool = True
) -> dict[str, bytes]:
    """A square's files on the host, as the host packs them: its mesh (DSF, terrain list, sea
    masks, ``water_transition.png``, night grid), its river masks, its overlay."""
    from orthostudio.live.geo import dsf_rel_path, tile_name
    from orthostudio.live.names import mask_name

    name = tile_name(*square)
    if square == WEST:
        ters = [f"{LAND_W}.ter", f"{LAND_W}_water_overlay.ter", f"{EDGE}.ter"]
        river_masks = [mask_name(f"{LAND_W}.dds")]
        sea_masks: list[str] = []
    else:
        ters = [
            f"{EDGE}.ter",
            f"{EDGE}_water_overlay.ter",
            f"{SEA_E}.ter",
            f"{SEA_E}_sea_overlay.ter",
        ]
        river_masks = [mask_name(f"{EDGE}.dds")]
        sea_masks = [mask_name(f"{SEA_E}.dds")]
    mesh = {
        dsf_rel_path(*square): dsf,
        f"terrain-lists/{name}.txt": ("\n".join(ters) + "\n").encode(),
        "textures/water_transition.png": b"\x89PNG transition",
        f"night/{name}.png": b"grid",
        **{f"textures/{m}": b"sea mask" for m in sea_masks},
    }
    out = {"mesh": zipped(mesh)}
    if rivers:
        out["rivers"] = zipped({f"rivers/textures/{m}": b"river mask" for m in river_masks})
    if overlay:
        out["overlay"] = zipped({dsf_rel_path(*square): b"roads " + name.encode()})
    return out


def lights_of(*args, **kw):
    """A night texture's lights as they are shown far, their car parks' glow with them."""
    from orthostudio.live import night

    return night.with_glow(*night.draw(*args, **kw))


def texture_at(lat: float, lon: float, zoom_level: int = 16) -> tuple[int, int]:
    """``x0``, ``y0`` of the texture (16 x 16 tiles) holding a point."""
    n = 2.0**zoom_level
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return int(x) // 16 * 16, int(y) // 16 * 16
