# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""AutoOrtho's regions as one pack X-Plane can load from the start, and stream into later.

The pack holds every DSF its regions have as a start sets it up (clones of AutoOrtho's, or hard
links, on the same disk: 0.2 s for the 1,981 DSFs of ``z_ao_eur``; from another disk a link to each
file, or to a 10-degree folder of a region nothing comes into in flight, :func:`_fill_in`).
X-Plane looks for a square's DSF when it loads that square, not as it starts: one put in place
while it ran was loaded, a 10-degree folder made meanwhile too, on a Mac and on Windows
(2026-11-25). So a square of Live's own mesh downloaded in flight goes into the pack as it comes,
its DSF after every file it names (``names.Names.make``). The files those DSFs name, their
``.ter`` files, water masks and textures, it holds only for the squares round the aircraft, made as
X-Plane comes (:mod:`orthostudio.live.names`): a real texture where one was built, else a name of
one neutral file, a dull uniform colour at every level. The streamer replaces textures with real
ones as the aircraft comes, each written over the neutral texture (a clone, or a hole where the
disk clones nothing): whatever level X-Plane reads, it finds imagery or the neutral colour, never
black on APFS (``orthostudio.live.filesystem``).

Each texture's file is laid out for the zoom set (:class:`Zooms`, AutoOrtho's max_zoom and
max_zoom_near_airports): 4096 px at the mesh's zoom, smaller below it, 8192 px one zoom above, with
a neutral texture of each size. The size is set once, before X-Plane loads anything, and never
changes while it runs: X-Plane reads a file's size when it loads its tile and often keeps it (an
fs_usage trace, 2026-09-28: textures grown from 4096 to 8192 px in flight were not read at 8192 px).
A new zoom lays the pack's textures out again (:func:`relayout`), with X-Plane not running: a few
thousand, round where the aircraft last was.
"""

from __future__ import annotations

import contextlib
import json
import os
import struct
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from orthostudio.install.library import tile_from_name
from orthostudio.textures.ter import NIGHT_FOLDER

from . import dds, filesystem
from .clone import same_disk
from .filesystem import (
    folder_link,
    in_linked_folder,
    is_folder_link,
    link_target,
    place_file,
    remove_folder_link,
)
from .filesystem import replace as replace_file
from .geo import dsf_rel_path, dsf_tile_of, parse_texture_name, tile_name
from .rings import file_top, zoom_for
from .texture import write_sparse

NEUTRAL_RGB = (86, 92, 74)
NEUTRAL_LEVEL = 5  # the "built level" of a neutral texture: coarser than any real one
REGION_MARKER = Path("_live") / "region.json"
NEUTRAL_FILE = Path("_live") / "neutral.dds"
# 3: the files DSFs name made per square round the aircraft (orthostudio.live.names); 2: the neutral
# texture complete at every level (1 had holes: black up close)
REGION_VERSION = 3
# region.json "layout": 1, every file at its zoom's size; 2, above the mesh's zoom 4096 px files
# that grew to 8192 px in flight; 3, every file at its zoom's size, an 8192 px one with the copy of
# its sharpest level built above it (orthostudio.live.texture.write_sparse)
LAYOUT_GROWING = 2
LAYOUT_FIXED = 3


@dataclass(frozen=True)
class Zooms:
    """The zoom the textures are built to: AutoOrtho's max_zoom and max_zoom_near_airports, None
    for the mesh's own (a file of 4096 px, the pack as it was before zooms could be set)."""

    max_zoom: int | None = None
    max_zoom_airports: int | None = None

    def top(self, zoom: int) -> int:
        """The sharpest level a texture of ``zoom`` gets, its file's size: -1 (8192 px) one zoom
        above the mesh's."""
        cap = zoom_for(zoom, self.max_zoom, self.max_zoom_airports)  # type: ignore[arg-type]
        return 0 if cap is None else file_top(zoom, cap)


def _laid_out_top(zooms: Zooms, layout: int, zoom: int) -> int:
    """The size of a texture's file (its sharpest level) in a pack of ``layout``: at most 4096 px
    in one whose textures grew, but for those grown (recorded apart)."""
    top = zooms.top(zoom)
    return max(0, top) if layout == LAYOUT_GROWING else top


def file_tops(pack_dir: Path) -> Callable[[str], int]:
    """Each texture's file size in the pack (its sharpest level), from its name."""
    zooms, layout = region_layout(pack_dir)

    def top_of(name: str) -> int:
        tex = parse_texture_name(name)
        return 0 if tex is None else _laid_out_top(zooms, layout, tex.zoom)

    return top_of


def neutral_file(top: int = 0) -> Path:
    """The neutral texture of a file whose sharpest level is ``top`` (``neutral.dds``: 4096 px)."""
    return NEUTRAL_FILE if top == 0 else Path("_live") / f"neutral-{dds.size_of(top)}.dds"


def neutral_levels(top: int = 0, rgb=NEUTRAL_RGB, file_top: int = 0) -> list[bytes]:
    """Levels from ``top`` down to 1 x 1 of a uniform BC1 texture whose sharpest level is
    ``file_top``."""
    r, g, b = rgb
    c = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
    block = struct.pack("<HHI", c, c, 0)
    layout = dds.level_layout(file_top)[top - file_top :]
    return [block * (length // dds.BLOCK_BYTES) for _, length in layout]


def write_neutral(pack_dir: Path, top: int = 0) -> Path:
    neutral = pack_dir / neutral_file(top)
    neutral.parent.mkdir(parents=True, exist_ok=True)
    write_sparse(neutral, top, neutral_levels(top, file_top=top), file_top=top)
    return neutral


def ensure_neutral(pack_dir: Path, top: int) -> Path:
    path = pack_dir / neutral_file(top)
    return path if path.exists() else write_neutral(pack_dir, top)


NIGHT_NEUTRAL = Path("_live") / "night.dds"
"""What a night texture not built leads to: black, which X-Plane adds to the photo as nothing."""

NIGHT_TOP = 2
"""A night texture's sharpest level, counted as a texture's: 1024 px."""


def ensure_night_neutral(pack_dir: Path) -> Path:
    """The black night texture of the pack, written once: a hole but for its 1 x 1 level, zeros
    being black in BC1, so that what X-Plane reads of it costs no reading of the disk."""
    path = pack_dir / NIGHT_NEUTRAL
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        smallest = NIGHT_TOP + len(dds.level_layout(NIGHT_TOP)) - 1
        black = neutral_levels(smallest, rgb=(0, 0, 0), file_top=NIGHT_TOP)
        write_sparse(path, smallest, black, file_top=NIGHT_TOP)
    return path


NIGHT_UNCOMPRESSED = Path("_live") / "night-uncompressed"
"""There while the disk does not compress a file of its own in the night textures' folder (a disk
that cannot: NTFS of clusters over 4 KB, ReFS): said once, the window quiet, tried again at each
start with that one small file."""


def _night_folder_unmarked(pack_dir: Path) -> Path | None:
    """The night textures' folder where :func:`compress_nights` has work: on Windows, the night
    on, the folder not marked yet."""
    folder = pack_dir / NIGHT_FOLDER
    if filesystem.WINDOWS and night_on(pack_dir) and not filesystem.compressed(folder):
        return folder
    return None


def nights_to_compress(pack_dir: Path) -> bool:
    """Whether a start compresses night textures made before (:func:`compress_nights`), read from
    the disk each time asked: what Live's window says while it does."""
    folder = _night_folder_unmarked(pack_dir)
    if folder is None or (pack_dir / NIGHT_UNCOMPRESSED).exists():
        return False
    try:
        with os.scandir(folder) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def night_block(pack_dir: Path) -> int:
    """The disk's step for the pack's night textures (evict.night_bytes): its clusters' 4 KB where
    :func:`compress_nights` marked their folder, else evict.ALLOC_BLOCK."""
    from .evict import ALLOC_BLOCK, COMPRESSED_BLOCK

    return COMPRESSED_BLOCK if filesystem.compressed(pack_dir / NIGHT_FOLDER) else ALLOC_BLOCK


def compress_nights(pack_dir: Path, log: Callable[[str], None] = print) -> None:
    """Windows: the night textures' folder compressed by NTFS, the files in it once. A night
    texture is black but for its lights, and NTFS gives a sparse file's data 64 KB at a time
    (evict.ALLOC_BLOCK); compressed, it takes a few KB. Not the photos, which X-Plane would read
    unpacked as it flies. The folder is marked last, once every file in it is: its mark says its
    nights are counted in 4 KB steps (:func:`night_block`). A disk that does not compress a file of
    its own is said once (:data:`NIGHT_UNCOMPRESSED`); a file refused (held open), the folder stays
    as it was; both tried again at the next start."""
    folder = _night_folder_unmarked(pack_dir)
    if folder is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    unable = pack_dir / NIGHT_UNCOMPRESSED
    if not filesystem.compresses(folder / f"{TEMP_PREFIX}probe-{os.getpid()}"):  # swept if left
        if not unable.exists():
            unable.touch()
            log("night textures left uncompressed: the disk of Live's folder does not compress")
        return
    unable.unlink(missing_ok=True)
    t0, done, refused = time.monotonic(), 0, folder.name
    with os.scandir(folder) as entries:
        for entry in entries:
            if not entry.is_file(follow_symlinks=False) or filesystem.compressed(entry.path):
                continue  # another name of a file done (the black one's)
            if not filesystem.compress(entry.path):
                refused = entry.name
                break
            done += 1
        else:
            if filesystem.compress(folder):
                s = time.monotonic() - t0
                log(f"night textures' folder compressed, {done} files in it in {s:.0f} s")
                return
    log(f"night textures left uncompressed, Windows refused {refused}: tried at the next start")


def region_layout(pack_dir: Path) -> tuple[Zooms, int]:
    """The zoom the pack's textures are laid out for, and how: :data:`LAYOUT_FIXED`, or one of the
    layouts before it (the constants' comment)."""
    try:
        meta = json.loads((pack_dir / REGION_MARKER).read_text())
    except (OSError, ValueError):
        return Zooms(), LAYOUT_FIXED
    return Zooms(**meta.get("zooms", {})), meta.get("layout", 1)


def region_zooms(pack_dir: Path) -> Zooms:
    """The zoom the pack's textures are laid out for."""
    return region_layout(pack_dir)[0]


def _marker(pack_dir: Path) -> dict:
    try:
        return json.loads((pack_dir / REGION_MARKER).read_text())
    except (OSError, ValueError):
        return {}


def region_version(pack_dir: Path) -> int:
    """How the pack is made (:data:`REGION_VERSION`); 0 where it is not set up."""
    meta = _marker(pack_dir)
    return int(meta.get("version", 1)) if meta else 0


def sources_of_pack(pack_dir: Path) -> list[Path]:
    """The AutoOrtho regions the pack is made from, as its marker records them."""
    return [Path(s) for s in sources_of(_marker(pack_dir))]


def front_of_pack(pack_dir: Path) -> dict[tuple[int, int], Path]:
    """The squares put in front of Live the pack holds, as its marker records them
    (:func:`_front_record`): each one's DSF from that region, another tool's mesh, whatever the
    regions' order (``scenery.default_meshes``). Empty for a pack of before."""
    front = _marker(pack_dir).get("front")
    out: dict[tuple[int, int], Path] = {}
    for name, said in front.items() if isinstance(front, dict) else ():
        square = tile_from_name(name)
        source = said.get("source") if isinstance(said, dict) else None
        if square is not None and isinstance(source, str):
            out[square] = Path(source)
    return out


def _textures_by_zoom(pack_dir: Path) -> dict[int, list[str]]:
    """The pack's textures by their zoom: not their water photos, whose names are read as theirs
    (orthostudio.live.waterphoto.is_water_name), and which follow them."""
    from .waterphoto import is_water_name

    out: dict[int, list[str]] = defaultdict(list)
    for entry in os.scandir(pack_dir / "textures"):
        name = entry.name
        if name.endswith(".dds") and not name.startswith(".") and not is_water_name(name):
            tex = parse_texture_name(entry.name)
            if tex is not None:
                out[tex.zoom].append(entry.name)
    return out


def _layout_plan(pack_dir: Path, zooms: Zooms) -> dict[int, list[tuple[str, int]]]:
    """What laying the pack out for ``zooms`` changes: by zoom, the textures whose file gets another
    size, with the size it gets (its sharpest level). From a layout before :data:`LAYOUT_FIXED`,
    an 8192 px file built from a far level is written again too, for the copy above it
    (orthostudio.live.texture.needs_copy)."""
    from .pack import load_built
    from .texture import needs_copy

    old, layout = region_layout(pack_dir)
    meta = load_built(pack_dir)
    built = meta.get("textures", {})
    grown = set(meta.get("grown", []))  # a pack whose textures grew: those at 8192 px
    changes: dict[int, list[tuple[str, int]]] = {}
    for zoom, names in _textures_by_zoom(pack_dir).items():
        was, now = _laid_out_top(old, layout, zoom), zooms.top(zoom)
        change = []
        for name in names:
            size = -1 if name in grown else was
            level = built.get(name)
            uncopied = layout < LAYOUT_FIXED and level is not None and needs_copy(level, now)
            if size != now or uncopied:
                change.append((name, now))
        if change:
            changes[zoom] = change
    return changes


def needs_relayout(pack_dir: Path, zooms: Zooms) -> bool:
    """Whether some textures of the pack are laid out for another zoom than ``zooms``: X-Plane must
    not be running while they change size."""
    return bool(_layout_plan(pack_dir, zooms))


RELAYOUT_CHUNK = 500  # textures a process lays out at a time: the processes kept busy to the end


def _relayout_chunk(pack_dir: str, items: list[tuple[str, int, int | None]]) -> dict[str, int]:
    """Worker: ``items``, (name, new top, level built or None), each texture in a file of its new
    size (:func:`relayout`). Returns the level each built one holds now."""
    from .names import NeutralPool
    from .texture import resize

    pack = Path(pack_dir)
    pool = NeutralPool(pack)
    out: dict[str, int] = {}
    for name, new_top, level in items:
        path = pack / "textures" / name
        if level is None:
            pool.replace(new_top, path)
        else:  # the file's size from its header: what it is, whatever was recorded
            out[name] = resize(
                path, level, dds.read_top(path), new_top, pack / neutral_file(new_top)
            )
    return out


def relayout(
    pack_dir: Path, zooms: Zooms, log: Callable[[str], None] = print, workers: int = 1
) -> int:
    """Lay the pack out for ``zooms``: every texture whose file changes size, in a file of the new
    size. A neutral one becomes a name of the neutral texture of that size; a built one keeps its
    levels from the one built down (those sharper than the new file are dropped), nothing
    downloaded. Only while X-Plane does not run: it keeps a texture at the size it first read.
    Records the zoom and the layout even when no file changes. Returns how many textures changed.

    ``workers``: the processes sharing the textures, this computer's encoders at a start (X-Plane
    not running): one alone took 41 to 67 s for 44,305 textures on a Mac (the user: « c'est
    long », 2026-10-10). A pool that cannot start, the textures are laid out here, one by one."""
    from .pack import load_built, save_built

    marker = pack_dir / REGION_MARKER
    meta = json.loads(marker.read_text())
    changes = _layout_plan(pack_dir, zooms)
    built_meta = load_built(pack_dir)
    built = built_meta.get("textures", {})
    t0 = time.monotonic()
    items: list[tuple[str, int, int | None]] = []
    for zoom in sorted(changes):
        tops = Counter(top for _, top in changes[zoom])
        after = ", ".join(f"{dds.size_of(top)} px" for top in sorted(tops))
        log(f"ZL{zoom} textures: {len(changes[zoom])} to {after} (nothing to download)")
        items += [(name, top, built.get(name)) for name, top in changes[zoom]]
    for top in {top for _, top, _ in items}:
        ensure_neutral(pack_dir, top)  # made once, before the processes share them
    chunks = [items[i : i + RELAYOUT_CHUNK] for i in range(0, len(items), RELAYOUT_CHUNK)]
    n = max(1, min(workers, len(chunks)))
    levels: dict[str, int] = {}
    if n > 1:
        from concurrent.futures import ProcessPoolExecutor
        from concurrent.futures.process import BrokenProcessPool

        from . import pools

        try:
            with ProcessPoolExecutor(max_workers=n, mp_context=pools.context()) as ex:
                for got in ex.map(_relayout_chunk, [str(pack_dir)] * len(chunks), chunks):
                    levels.update(got)
            chunks = []
        except (OSError, BrokenProcessPool) as e:  # the rest here, one by one
            log(f"  the textures laid out in Live's own process: {e}")
            chunks = [[item for item in items if item[0] not in levels]]
    for chunk in chunks:
        levels.update(_relayout_chunk(str(pack_dir), chunk))
    built.update(levels)
    if built_meta:
        built_meta.pop("grown", None)  # every file at its size now: nothing grows any more
        save_built(pack_dir, built_meta)
    meta["zooms"] = asdict(zooms)
    meta["layout"] = LAYOUT_FIXED
    marker.write_text(json.dumps(meta))
    if items:
        how = f" by {n} processes" if n > 1 else ""
        log(f"textures laid out for the zoom in {time.monotonic() - t0:.0f} s{how}")
    return len(items)


ASIDE_PREFIX = ".terrain-old-"  # the squares' terrain files set aside by a new zoom, removed behind


def set_zooms(pack_dir: Path, zooms: Zooms, log: Callable[[str], None] = print) -> None:
    """A new zoom, in an instant: no texture touched. Each one is set to its new size when its
    square's files are made (``orthostudio.live.names``), round a start or ahead of the aircraft,
    before X-Plane can read it; one never flown near again is never touched. Laying every texture
    out at the start took 41 to 67 s for the 44,305 of a pilot's flights, longer with each flight
    (the user: « si j'ai 100000 textures ... il va appliquer aux 100000 », 2026-10-10).

    So that X-Plane reads none at its old size, the squares made before lose their terrain files
    at once (their folder set aside, a rename, removed behind by a thread): they are made again
    as X-Plane comes. The levels recorded as built stay those the files hold: a texture's are
    lowered only when its file is set to the new size (``resize``, as its square is made).
    Lowering them all here forgot 8192 px levels the files still held, and a zoom set back had
    them downloaded and built again (29 textures at a start round Toulouse, 2026-10-10). Only
    while X-Plane does not run, as :func:`relayout`."""
    import threading

    marker = pack_dir / REGION_MARKER
    meta = json.loads(marker.read_text())
    terrain = pack_dir / "terrain"
    if terrain.is_dir() and not is_folder_link(terrain):
        replace_file(terrain, pack_dir / f"{ASIDE_PREFIX}{time.time_ns()}")
    terrain.mkdir(exist_ok=True)
    meta["zooms"] = asdict(zooms)
    meta["layout"] = LAYOUT_FIXED
    marker.write_text(json.dumps(meta))
    log(
        f"zoom {zooms.max_zoom}/{zooms.max_zoom_airports}: each texture set to it as its square's "
        f"files are made, nothing to download"
    )
    threading.Thread(
        target=remove_aside, args=(pack_dir,), name="live-terrain-aside", daemon=True
    ).start()


TEMP_PREFIX = ".live-tmp-"  # a file being written, renamed over its name once whole


def remove_temps(pack_dir: Path) -> int:
    """The files a Live stopped in the middle of a write left beside the textures, removed: at a
    start, before anything writes there (the next writes' own names are the same kind). The
    night textures' too, and the roads' half written (``.<square>.<pid>.tmp``) and their locks,
    none of which a start finds in use (the review of 2026-11-11). The record of the textures
    built's too (``ortho.json.tmp-…``, ``ortho.tmp`` before 2.2.1), and a land ``.ter`` written
    again without its night (``names._unlit``)."""
    from .nightwork import ROADS_FOLDER
    from .pack import MARKER

    removed = 0
    for folder, gone in (
        (
            pack_dir / MARKER.parent,
            lambda n: n.startswith(f"{MARKER.name}.tmp-") or n == MARKER.with_suffix(".tmp").name,
        ),
        (pack_dir / "textures", lambda n: n.startswith(TEMP_PREFIX)),
        (pack_dir / NIGHT_FOLDER, lambda n: n.startswith(TEMP_PREFIX)),
        (pack_dir / "terrain", lambda n: n.startswith(TEMP_PREFIX)),  # names._unlit
        (
            pack_dir / ROADS_FOLDER,
            lambda n: (n.startswith(".") and n.endswith(".tmp")) or n.endswith(".lock"),
        ),
    ):
        with contextlib.suppress(FileNotFoundError, NotADirectoryError):
            for entry in os.scandir(folder):
                if gone(entry.name):
                    with contextlib.suppress(OSError):
                        os.unlink(entry.path)
                        removed += 1
    return removed


def remove_aside(pack_dir: Path) -> int:
    """The terrain files a new zoom set aside (:func:`set_zooms`), removed: those of a start that
    stopped before they were gone too."""
    removed = 0
    for folder in pack_dir.glob(f"{ASIDE_PREFIX}*"):
        with contextlib.suppress(OSError):
            removed += _remove_tree(folder, lambda _: None, "terrain files")
    return removed


def _upgrade(pack_dir: Path, log: Callable[[str], None]) -> None:
    """From version 1: the complete neutral texture, every built texture's larger levels made
    neutral instead of a hole."""
    from .pack import load_built
    from .texture import downgrade

    t0 = time.monotonic()
    log(f"updating the region in {pack_dir}: textures never black (once)")
    neutral = write_neutral(pack_dir)
    built = load_built(pack_dir).get("textures", {})
    redone = 0
    for name, level in built.items():
        path = pack_dir / "textures" / name
        if level > 0 and path.exists():
            downgrade(path, level, neutral)
            redone += 1
    log(f"  {redone} textures updated in {time.monotonic() - t0:.0f} s")


def _remove_tree(folder: Path, log: Callable[[str], None], what: str) -> int:
    """Every file of ``folder`` removed, then it: file by file, the count logged as it goes (a
    whole tree at once held the disk and froze other programs, 2026-09-28)."""
    removed = 0
    if is_folder_link(folder):
        remove_folder_link(folder)
        return 0
    if not folder.is_dir():
        return 0
    for entry in os.scandir(folder):
        if entry.is_dir(follow_symlinks=False):
            removed += _remove_tree(Path(entry.path), log, what)
            continue
        with contextlib.suppress(FileNotFoundError):
            os.unlink(entry.path)
        removed += 1
        if removed % 100_000 == 0:
            log(f"  {removed} {what} removed...")
    folder.rmdir()
    return removed


def _to_squares(
    pack_dir: Path, log: Callable[[str], None], forget: Collection[str] = frozenset()
) -> None:
    """A pack that had every square's files (versions 1 and 2), or set up again: the ``.ter``
    files, the water masks, the water photos and the neutral textures taken away, the textures
    built kept, made again per square as X-Plane comes (orthostudio.live.names), and the night
    textures of no texture (:func:`_drop_orphan_nights`). With X-Plane not running: a minute or two
    for the 684,000 ``.ter`` and 400,000 textures of Europe. ``forget``: built textures no square
    names any more (:func:`_unnamed`), forgotten first, so that they go as the neutral ones do."""
    from .names import MASK_RE
    from .pack import load_built, save_built

    t0 = time.monotonic()
    log(f"updating the pack in {pack_dir}: its files made per square from now on (once)")
    meta = load_built(pack_dir)
    if forget:
        for key in ("textures", "seen", "stale"):
            if isinstance(meta.get(key), dict):
                meta[key] = {n: v for n, v in meta[key].items() if n not in forget}
        for key in ("patchy", "copied"):
            if isinstance(meta.get(key), list):
                meta[key] = [n for n in meta[key] if n not in forget]
        save_built(pack_dir, meta)
        log(f"  {len(forget)} textures no square names any more forgotten, deleted with them")
    built = set(meta.get("textures", {}))
    removed = 0
    textures = pack_dir / "textures"
    if is_folder_link(textures):
        remove_folder_link(textures)
    textures.mkdir(exist_ok=True)
    for entry in os.scandir(textures):
        name = entry.name
        texture = name.endswith(".dds") and parse_texture_name(name) is not None
        if (texture and name not in built) or MASK_RE.match(name) or name.startswith(".live-tmp-"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(entry.path)
            removed += 1
            if removed % 100_000 == 0:
                log(f"  {removed} neutral textures and masks removed...")
    terrain = _remove_tree(pack_dir / "terrain", log, "terrain files")
    (pack_dir / "terrain").mkdir(exist_ok=True)
    _forget_water(pack_dir)  # every water photo went with the neutral textures: made again
    nights = _drop_orphan_nights(pack_dir)
    log(
        f"  {removed} neutral textures and masks, {terrain} terrain files, {nights} night "
        f"textures of no texture removed in {time.monotonic() - t0:.0f} s; {len(built)} built "
        "textures kept"
    )


def _drop_orphan_nights(pack_dir: Path) -> int:
    """The night textures whose texture is gone from the pack's ``textures`` deleted, and
    forgotten in the textures' record (``lit``): left, they stayed on the disk for good, counted
    in Live's space while their lights were, never named again (a square's files take away only
    the names of the regions' lists). Returns how many."""
    from .names import night_name
    from .pack import load_built, save_built

    night, textures = pack_dir / NIGHT_FOLDER, pack_dir / "textures"
    gone: set[str] = set()
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        for entry in os.scandir(night):
            if not entry.name.endswith("_LIT.dds"):
                continue
            day = entry.name[: -len("_LIT.dds")] + ".dds"
            if night_name(day) == entry.name and not os.path.lexists(textures / day):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(entry.path)
                gone.add(day)
    meta = load_built(pack_dir)
    lit = meta.get("lit")
    if gone and isinstance(lit, dict) and gone & set(lit):
        meta["lit"] = {n: lv for n, lv in lit.items() if n not in gone}
        save_built(pack_dir, meta)
    return len(gone)


def _unnamed(
    pack_dir: Path, sources: Sequence[Path], changed: Sequence[Path], lists: Path | None
) -> set[str]:
    """The textures built on the squares of the regions that ``changed`` (updated: their textures
    made again, some under other names) that no square of the regions names any more: kept, they
    took Live's space for good. Never one of a square no region changed, so that a region only
    away for a while (another tool's mesh on a disk unplugged) loses nothing; none where a region
    reads as no texture at all (its folder unreadable a moment)."""
    from .evict import tiles_of
    from .names import one_region
    from .overlays import squares_of
    from .pack import load_built

    squares = {square for source in changed for square in squares_of(source)}
    if not squares:
        return set()
    named: set[str] = set()
    for source in sources:
        try:
            one = one_region(source, lists)
        except OSError:
            return set()
        names = {name for square in one.squares.values() for name in square}
        if not names:
            return set()
        named |= names
    meta = load_built(pack_dir)
    out = set()
    for key in ("textures", "stale"):
        for name in meta.get(key) or {}:
            texture = parse_texture_name(name)
            if texture is not None and name not in named and tiles_of(texture) & squares:
                out.add(name)
    return out


def texture_names(terrain_dir: Path) -> set[str]:
    """The ``.dds`` names the ``.ter`` files of a directory use (AutoOrtho names them alike)."""
    names = set()
    for entry in os.scandir(terrain_dir):
        tex = parse_texture_name(entry.name) if entry.name.endswith(".ter") else None
        if tex is not None:
            names.add(tex.dds_name)
    return names


def sources_of(meta: dict) -> list[str]:
    """The AutoOrtho regions a pack holds, as its marker records them (one, before regions)."""
    sources = meta.get("sources")
    if isinstance(sources, list):
        return [str(s) for s in sources]
    return [str(meta["source"])] if meta.get("source") else []


def _front_record(front: Mapping[tuple[int, int], Path]) -> dict[str, dict]:
    """``front`` as the pack's marker records it, {"+45+006": {"source": region, "size": bytes,
    "mtime_ns": time}}: the region and its DSF there as it is now, so that the DSF edited again
    sets the pack up again (:func:`front_changed`), where the times of its region's folders do not
    change (:func:`_fingerprints`)."""
    record = {}
    for square, source in sorted(front.items()):
        try:
            st = os.stat(source / dsf_rel_path(*square))
            size, mtime = st.st_size, st.st_mtime_ns
        except OSError:
            size = mtime = 0
        record[tile_name(*square)] = {"source": str(source), "size": size, "mtime_ns": mtime}
    return record


Square = tuple[int, int]
Held = Mapping[str, Collection[Square]]


def held_now(sources: Sequence[Path]) -> dict[str, frozenset[Square]]:
    """What each region of Live's own mesh among ``sources`` (``names.own_mesh``) holds now, by
    region: the squares its list offers, as last read and kept (``meshstore.offered``), and those
    on its disk; empty for one whose list was never read and that has nothing on the disk yet."""
    from .meshstore import offered
    from .names import own_mesh
    from .overlays import squares_of

    return {str(s): frozenset(squares_of(s)) | offered(s) for s in sources if own_mesh(s)}


def pack_held(pack_dir: Path) -> dict[str, frozenset[Square]]:
    """What Live's own regions held as the pack was set up (:func:`setup_region` records it):
    what a flight on it reads (``names.RegionTextures``, ``meshfetch``). None recorded (a pack set
    up before it was, or none set up): nothing held beyond the squares on their disks, the rule of
    the Lives before, so that a start with X-Plane closed sets such a pack up again where Live's
    lists move a square (:func:`_merges`)."""
    held = _marker(pack_dir).get("held")
    if not isinstance(held, dict):
        return {}
    return {
        key: frozenset(sq for name in names if (sq := tile_from_name(name)) is not None)
        for key, names in held.items()
        if isinstance(names, list)
    }


def start_held(sources: Sequence[Path], pack_dir: Path, xplane_running: bool) -> dict:
    """What Live's own regions hold for a start (:func:`owners`), which sets the pack up with it
    and its flight reads: the one rule that a flight uses the claims its pack was set up with. With
    X-Plane running on a pack set up, what the pack recorded; else as now (:func:`held_now`), a
    change setting the pack up again where it moves a square's DSF (:func:`_merges`)."""
    return pack_held(pack_dir) if xplane_running and _marker(pack_dir) else held_now(sources)


def owners(
    sources: Sequence[Path], held: Held, front: Mapping[Square, Path] | None = None
) -> dict[Square, int]:
    """Each square's owner among ``sources``: the index of the one whose DSF the pack takes there,
    the one rule of a set-up (:func:`_fill_in`, :func:`_merges`), of the folders' comparison
    (``scenery``) and of a flight (``names.RegionTextures``). The one put in front of Live there
    (``front``); else the first in their order that holds it: a region of Live's own mesh (a key
    of ``held``, :func:`start_held`) the squares it held as the pack was set up, those its list
    offered and those on its disk, any other the squares it has a DSF of; else a region of Live's
    own mesh whose DSF of it came since, on a square none held."""
    from .overlays import squares_of

    out: dict[Square, int] = {}
    for i, source in enumerate(sources):
        mine = held.get(str(source))
        for square in squares_of(source) if mine is None else mine:
            out.setdefault(square, i)
    for i, source in enumerate(sources):
        if str(source) in held:
            for square in squares_of(source):
                out.setdefault(square, i)
    keys = [str(s) for s in sources]
    for square, ahead in (front or {}).items():
        if str(ahead) in keys:
            out[square] = keys.index(str(ahead))
    return out


def _holds_dsf(pack_dir: Path, square: tuple[int, int], source: Path) -> bool:
    """Whether the pack's DSF of ``square`` is ``source``'s as it is now: the same file (a link),
    or one of its size and time (a clone or a copy, given its time by :func:`_place_front`)."""
    dsf = dsf_rel_path(*square)
    try:
        mine, theirs = os.stat(pack_dir / dsf), os.stat(source / dsf)
    except OSError:
        return False
    same = (mine.st_size, mine.st_mtime_ns) == (theirs.st_size, theirs.st_mtime_ns)
    return same or os.path.samestat(mine, theirs)


def _place_front(pack_dir: Path, front: Mapping[tuple[int, int], Path]) -> None:
    """The DSF of each square put in front of Live, its region's, in place of the one the regions'
    order gave it, where the pack does not hold it already (:func:`_holds_dsf`): nothing written
    for those it holds. Only in a set-up of the pack (:func:`setup_region`), which a start refuses
    while X-Plane runs (:func:`pack_to_redo`). A folder of the pack that is a link to a region's
    is made a real one first (:func:`_unlink_dir`), so that nothing is written into a region's own
    folder."""
    for square, source in sorted(front.items()):
        if _holds_dsf(pack_dir, square, source):
            continue
        dsf = Path(dsf_rel_path(*square))
        target = pack_dir / dsf
        for folder in (pack_dir / "Earth nav data", target.parent):
            if is_folder_link(folder):
                _unlink_dir(folder)
        target.parent.mkdir(exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            target.unlink()  # the pack's own name of another region's DSF
        if place_file(source / dsf, target, symlink=True) in ("cloned", "copied"):
            st = os.stat(source / dsf)  # its time, which the next set-up compares
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))


def _lacks(src: Path, dst: Path) -> bool:
    """Whether ``dst`` lacks an entry of ``src``, at any depth."""
    for entry in os.scandir(src):
        target = dst / entry.name
        if not os.path.lexists(target):
            return True
        if entry.is_dir() and _lacks(Path(entry.path), target):
            return True
    return False


def _merge_dir(
    src: Path, dst: Path, unlink: bool, mine: Collection[Square], real: Collection[str] = ()
) -> int:
    """Put into ``dst`` what of ``src`` it lacks: a whole folder where ``dst`` has none of that
    name, file by file where both have one; clones or hard links on the same disk, from another
    disk a link to the folder, a link to each file in those named in ``real`` (a copy on Windows,
    where a file's link needs Developer Mode), a DSF only for a square of ``mine``, those ``src``'s
    region owns (:func:`owners`). A linked folder of ``dst`` is made a real
    one first (:func:`_unlink_dir`) where it lacks something or is named in ``real``, so that
    nothing is ever written into another region's own folder; never without ``unlink`` (X-Plane
    running, which may be reading through it): that waits for a start with X-Plane not running.
    Returns how many were put in."""
    if is_folder_link(dst):
        if not unlink or not (dst.name in real or _lacks(src, dst)):
            return 0
        _unlink_dir(dst)
    same = same_disk(src, dst)
    done = 0
    for entry in os.scandir(src):
        target = dst / entry.name
        if entry.is_dir():
            if entry.name in real:
                if not os.path.lexists(target):
                    target.mkdir()
                done += _merge_dir(Path(entry.path), target, unlink, mine, {entry.name})
            elif not os.path.lexists(target):
                if same:
                    _place_tree(Path(entry.path), target, lambda _: None, [0])
                else:
                    folder_link(Path(entry.path), target)
                done += 1
            else:
                done += _merge_dir(Path(entry.path), target, unlink, mine)
        elif not os.path.lexists(target) and _placed(entry.name, mine):
            place_file(Path(entry.path), target, symlink=True)
            done += 1
    return done


def _placed(name: str, mine: Collection[Square]) -> bool:
    """Whether a file of a region's ``Earth nav data`` goes into the pack (:func:`_merge_dir`): a
    DSF of a square its region owns; any other file."""
    square = dsf_tile_of(name)
    return square is None or square in mine


def _unlink_dir(link: Path) -> None:
    """A link to a folder made a real folder of links to what that one holds, so that another
    region's files can go in beside them."""
    target = link_target(link)
    remove_folder_link(link)
    link.mkdir()
    for entry in os.scandir(target):
        if entry.is_dir():
            folder_link(Path(entry.path), link / entry.name)
        else:
            place_file(Path(entry.path), link / entry.name, symlink=True)


def _place_tree(
    src: Path, dst: Path, log: Callable[[str], None], done: list[int], symlink: bool = False
) -> None:
    """``dst`` made the same as ``src``, entry by entry, each file a clone, else a hard link (else
    a link to it with ``symlink``, from another disk, else a copy): many short calls, where one
    call for a whole tree (684,000 terrain files) held the disk for 53 s and froze other programs
    twice (2026-09-28)."""
    dst.mkdir()
    for entry in os.scandir(src):
        target = dst / entry.name
        if entry.is_dir(follow_symlinks=False):
            _place_tree(Path(entry.path), target, log, done, symlink)
        else:
            place_file(Path(entry.path), target, symlink=symlink)
            done[0] += 1
            if done[0] % 100_000 == 0:
                log(f"  {done[0]} files placed...")


def _new_dir(dst: Path, log: Callable[[str], None]) -> None:
    """``dst`` made a new empty folder, the one there renamed aside, then deleted."""
    old = dst.with_name(dst.name + ".old")
    # what a set-up stopped while taking it away left (a Ctrl-C): renamed onto, it refused the
    # start with "Directory not empty" (2026-10-18)
    if is_folder_link(old):
        remove_folder_link(old)
    elif old.exists():
        _remove_tree(old, log, "files")
    if dst.exists() or is_folder_link(dst):
        replace_file(dst, old)
    dst.mkdir(parents=True)
    if is_folder_link(old):
        remove_folder_link(old)
    elif old.exists():
        _remove_tree(old, log, "files")


def _fill_in(
    pack_dir: Path, sources: Sequence[Path], unlink: bool, log: Callable[[str], None], held: Held
) -> int:
    """What the regions hold that the pack lacks merged in, in their order (:func:`_merge_dir`): a
    square's DSF from its owner only (:func:`owners`, with what Live's own regions hold for this
    start, ``held``), which stays the region's that gave it (:func:`_merges`). At every start:
    every region at a set-up, the regions added since, what X-Plane running kept out. Not Live's
    own mesh (``names.own_mesh``): its DSFs go into the pack square by square, each after every
    file it names (``names.Names.make``), never with a set-up; until its own comes on a square it
    owns, X-Plane shows what is under Live's pack there. The pack's « Earth nav data » is a real
    folder; its 10-degree folders where Live's own mesh owns a square are real folders, the other
    regions' files placed one by one there, so that a square of Live's goes in in flight and never
    through a link into another region's folder; elsewhere a region's own placed file by file, or
    links to them from another disk, which neither clones nor hard links cross. One of before, a
    link to a whole region's, is made a real folder (:func:`_unlink_dir`). Never without
    ``unlink`` (X-Plane running, which may be reading through a link). Returns how many folders
    and files went in."""
    from .names import own_mesh

    enav = pack_dir / "Earth nav data"
    if not os.path.lexists(enav):
        enav.mkdir(parents=True)
    elif unlink and is_folder_link(enav):
        _unlink_dir(enav)
    owner = owners(sources, held)
    live = {i for i, source in enumerate(sources) if own_mesh(source)}
    real = {Path(dsf_rel_path(*sq)).parent.name for sq, i in owner.items() if i in live}
    done = 0
    for i, source in enumerate(sources):
        if i in live or not (source / "Earth nav data").is_dir():
            continue
        mine = {sq for sq, at in owner.items() if at == i}
        merged = _merge_dir(source / "Earth nav data", enav, unlink, mine, real)
        if merged:
            log(f"  {source.name}: {merged} folders and files of its mesh placed")
        done += merged
    return done


def _shared_files(sources: Sequence[Path], textures: Path) -> tuple[int, int]:
    """The files of the regions' ``textures`` folders that are neither textures nor water masks,
    which every square's ``.ter`` may name (``water_transition.png``): placed at each set-up, the
    first region's where two have one, and placed again where the pack's is not the region's any
    more (an update of the region brought another). Returns (how many placed, how many copied from
    another disk)."""
    from .names import MASK_RE

    placed = copied = 0
    seen: set[str] = set()
    for region in sources:
        with contextlib.suppress(OSError), os.scandir(region / "textures") as entries:
            for entry in entries:
                name = entry.name
                if name.endswith(".dds") or MASK_RE.match(name) or not entry.is_file():
                    continue
                if name in seen:  # a region before this one's
                    continue
                seen.add(name)
                target = textures / name
                if os.path.lexists(target):
                    if _same_bytes(Path(entry.path), target):
                        continue
                    target.unlink()
                if place_file(Path(entry.path), target) == "copied":
                    copied += 1
                placed += 1
    return placed, copied


def _same_bytes(one: Path, other: Path) -> bool:
    """Whether two files hold the same bytes: one file under two names, or alike."""
    try:
        a, b = os.stat(one), os.stat(other)
        if os.path.samestat(a, b):
            return True
        if a.st_size != b.st_size:
            return False
        return one.read_bytes() == other.read_bytes()
    except OSError:
        return False


def _fingerprints(sources: Sequence[Path]) -> dict[str, list[int] | dict]:
    """What changes when a region is installed again or updated. A region of Live's own mesh by
    square: its marker's squares, each file's world (``meshstore``), which only grows as squares
    come in flight and changes where a square's file is put in place again; never its folders'
    times, which every square downloaded changes; none for one not on the disk yet. Any other: its
    folders' times. The pack takes
    the files its DSFs name from the regions while Live streams (orthostudio.live.names), so DSFs
    of before beside ``.ter`` files of now must not meet. Its river masks' folder too, where it has
    one (2026-11-17): put in place or made again, it changes what the terrain files of its rivers
    name with soft banks, and squares made before must not keep X-Plane's water alone beside faded
    ones. Only where it has one, so that every pack of before keeps its fingerprints and is not set
    up again for nothing."""
    from .meshstore import read_marker, unread
    from .names import RIVER_MASKS, terrain_folder

    out: dict[str, list[int] | dict] = {}
    for source in sources:
        marker = read_marker(source)
        if (marker and not unread(marker)) or not os.path.lexists(source):  # none yet: they come
            out[str(source)] = marker.get("squares") or {}
            continue
        times = []
        for sub in ("Earth nav data", terrain_folder(source).name):
            try:
                times.append(os.stat(source / sub).st_mtime_ns)
            except OSError:
                times.append(0)
        with contextlib.suppress(OSError):
            times.append(os.stat(source / RIVER_MASKS.parts[0]).st_mtime_ns)
        out[str(source)] = times
    return out


def _changed(was, now) -> bool:
    """Whether a region changed since its fingerprint ``was`` (:func:`_fingerprints`): a region of
    squares where a square of before has a file of another world now, or none (squares and files
    added in flight only add); any other where its folders' times differ."""
    if isinstance(was, dict) and isinstance(now, dict):
        return any(
            not isinstance(kinds, dict)
            or any(now.get(square, {}).get(kind) != world for kind, world in kinds.items())
            for square, kinds in was.items()
        )
    return was != now


DECAL_RECORD = "_live/decal.json"
"""The decal the ``.ter`` files of the pack name (:func:`set_decal`)."""

DECAL_ON_WATER = True
"""The photo laid on the water through a mask takes the decal too (``names.photo_on_water``,
2026-11-16 for the sea, 2026-11-18 for rivers and lakes with soft banks): a pack whose record does
not say so had its water's files made without it, and makes them again once."""


def set_decal(
    pack_dir: Path,
    decal: str | None,
    log: Callable[[str], None] = print,
    xplane_running: Callable[[], bool] = lambda: False,
) -> None:
    """The ``.ter`` files of the pack made again when the decal Live's settings choose is not the
    one they name, or when they were made before the photo on the water took it too
    (:data:`DECAL_ON_WATER`, :func:`orthostudio.live.names.photo_on_water`): taken away, made
    again per square as X-Plane comes. Not while X-Plane runs, which may be reading them: at the
    next start. ``None``: the regions' own decals, nothing to do."""
    if decal is None:
        return
    record = pack_dir / DECAL_RECORD
    try:
        said = json.loads(record.read_text(encoding="utf-8"))
        was, was_on_water = said.get("decal"), said.get("on_water", False)
    except (OSError, ValueError, AttributeError):
        was, was_on_water = None, False  # a pack of before: its .ter files name the regions' decals
    if was == decal and (was_on_water == DECAL_ON_WATER or not decal):
        return
    terrain = pack_dir / "terrain"
    if terrain.is_dir() and next(terrain.glob("*.ter"), None) is not None:
        if xplane_running():
            log(
                f"the decal {decal or 'none'}, on the photo over the water too: the terrain files "
                "made already keep theirs until Live's next start with X-Plane not running"
            )
            return
        removed = _remove_tree(terrain, log, "terrain files")
        terrain.mkdir(exist_ok=True)
        log(
            f"the decal is {decal or 'none'}, on the photo over the water too: {removed} terrain "
            "files made again as X-Plane comes"
        )
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"decal": decal, "on_water": DECAL_ON_WATER}), encoding="utf-8")


NIGHT_RECORD = "_live/night.json"
"""Whether the pack's ``.ter`` files name night textures (:func:`set_night`)."""


def night_on(pack_dir: Path) -> bool:
    """Whether the pack's ``.ter`` files name night textures (:func:`set_night`): the night is
    made only then, not for files X-Plane would never read (turned on while X-Plane ran)."""
    try:
        return bool(json.loads((pack_dir / NIGHT_RECORD).read_text(encoding="utf-8")).get("night"))
    except (OSError, ValueError, AttributeError):
        return False  # a pack of before: no night lines


def set_night(
    pack_dir: Path,
    night: bool,
    log: Callable[[str], None] = print,
    xplane_running: Callable[[], bool] = lambda: False,
) -> None:
    """The ``.ter`` files of the pack made again when Live's settings turn its night lights on or
    off and the files say otherwise (orthostudio.live.names.with_night), as :func:`set_decal`
    does: not while X-Plane runs, at the next start then. Turned off, the night textures go with
    them, and the roads kept for them: "No" said no night texture, and they stayed on the disk,
    uncounted (the review of 2026-11-11)."""
    record = pack_dir / NIGHT_RECORD
    was = night_on(pack_dir)
    if was == night:
        return
    terrain = pack_dir / "terrain"
    if terrain.is_dir() and next(terrain.glob("*.ter"), None) is not None:
        if xplane_running():
            log(
                f"night lights {'on' if night else 'off'}: the terrain files made already stay as "
                "they are until Live's next start with X-Plane not running"
            )
            return
        removed = _remove_tree(terrain, log, "terrain files")
        terrain.mkdir(exist_ok=True)
        log(
            f"night lights {'on' if night else 'off'}: {removed} terrain files made again as "
            "X-Plane comes"
        )
    if not night:
        _drop_night(pack_dir, log)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"night": night}), encoding="utf-8")
    _forget_lit(pack_dir)  # none made yet, or none left: never counted from an old record


def _forget_lit(pack_dir: Path) -> None:
    """The textures' record without night textures holding lights (orthostudio.live.evict.usage)."""
    from .pack import load_built, save_built

    meta = load_built(pack_dir)
    if meta.get("lit"):
        meta["lit"] = {}
        save_built(pack_dir, meta)


WATER_RECORD = "_live/water.json"
"""What the water terrain files of the pack name (:func:`set_water`)."""

WATER_PHOTOS = 1
"""The water photos' version (orthostudio.live.waterphoto) the pack's terrain files name: a pack
whose record says another, or none (made before them), has its terrain files and water photos made
again once."""


@dataclass(frozen=True)
class WaterRecord:
    """What the water terrain files of Live's own mesh in the pack name: a water photo for the
    sea's, and for rivers and lakes too where ``rivers_fade`` (``LiveSettings.rivers_fade``)."""

    rivers_fade: bool = False


def water_record(pack_dir: Path) -> WaterRecord | None:
    """What the pack's water terrain files name (:func:`set_water`); None for files made before the
    water photos, which name the masks: the squares made meanwhile follow them, until a start with
    X-Plane not running makes them all again. What the pack's files say, not the settings, as
    :func:`night_on`: a change while X-Plane ran must not leave squares of two kinds."""
    try:
        data = json.loads((pack_dir / WATER_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("water_photos") != WATER_PHOTOS:
        return None
    return WaterRecord(rivers_fade=bool(data.get("rivers_fade")))


def write_borders(pack_dir: Path) -> None:
    """The two borders of rivers and lakes in the pack's ``textures``, at each start, written only
    where missing or not as they should be (orthostudio.live.waterphoto.borders). Never into a
    folder that is a link: a pack of before's, the region's own."""
    from .waterphoto import borders

    textures = pack_dir / "textures"
    if is_folder_link(textures) or not textures.is_dir():
        return
    for name, data in borders().items():
        path = textures / name
        try:
            if path.read_bytes() == data:
                continue
        except OSError:
            pass
        tmp = path.with_name(f"{TEMP_PREFIX}{os.getpid()}-{name}")
        tmp.write_bytes(data)
        replace_file(tmp, path)


def set_water(
    pack_dir: Path,
    rivers_fade: bool,
    log: Callable[[str], None] = print,
    xplane_running: Callable[[], bool] = lambda: False,
) -> None:
    """The pack's terrain files made again when what their water should name is not what they
    name (:func:`water_record`), as :func:`set_night` does: Live's settings turned soft banks on
    rivers and lakes on or off, or the pack was made before the water photos (once). Not while
    X-Plane runs, which may be reading them: at the next start then. The water photos and the masks
    go with them, made again per square as X-Plane comes: a river's mask, copied for its water
    photo, is no use once its banks are even, and every water photo is made again from its land
    (orthostudio.live.names). With soft banks, the DSFs of Live's own mesh go too
    (:func:`_own_dsfs`): a square's DSF goes back into the pack only with every file it names, its
    rivers' terrain files once its river masks are on the disk (``names.Names.make``). Deferred
    only where files X-Plane may be reading go: a pack with none (a new one) takes its record at
    once.
    The two borders are written at each start (:func:`write_borders`)."""
    textures = pack_dir / "textures"
    if is_folder_link(textures):  # a pack of before, not made per square yet: X-Plane was running
        return
    write_borders(pack_dir)
    was = water_record(pack_dir)
    wanted = WaterRecord(rivers_fade=rivers_fade)
    if was == wanted:
        return
    what = (
        "water photos for the water that fades"
        if was is None
        else f"rivers and lakes {'faded at their banks' if rivers_fade else 'evenly see-through'}"
    )
    terrain = pack_dir / "terrain"
    made = terrain.is_dir() and next(terrain.glob("*.ter"), None) is not None
    dsfs = _own_dsfs(pack_dir) if rivers_fade else []
    if made or dsfs:  # files X-Plane may be reading, taken out
        if xplane_running():
            log(
                f"{what}: the terrain files made already stay as they are until Live's next "
                "start with X-Plane not running"
            )
            return
        if made:
            removed = _remove_tree(terrain, log, "terrain files")
            terrain.mkdir(exist_ok=True)
            log(f"{what}: {removed} terrain files made again as X-Plane comes")
        for dsf in dsfs:
            dsf.unlink(missing_ok=True)
        if dsfs:
            log(f"  {len(dsfs)} squares of Live's own mesh put in again as X-Plane comes, masks in")
    gone = _drop_water(pack_dir)
    if gone:
        log(f"  {gone} water photos and masks deleted, made again with their squares")
    record = pack_dir / WATER_RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps({"rivers_fade": rivers_fade, "water_photos": WATER_PHOTOS}), encoding="utf-8"
    )
    _forget_water(pack_dir)


def _own_dsfs(pack_dir: Path) -> list[Path]:
    """The pack's DSFs of Live's own mesh (``names.own_mesh``): soft banks chosen take them out,
    each going back square by square (``names.Names.make``)."""
    from .names import own_mesh

    return [dsf for source, dsf in _dsfs_by_owner(pack_dir) if own_mesh(source)]


def _dsfs_by_owner(pack_dir: Path) -> list[tuple[Path, Path]]:
    """Each DSF of the pack with the region it came from (:func:`owners`, as the pack was set up:
    the regions it holds, what Live's own held, the squares in front), never one seen through a
    folder that is a link to a region's (``filesystem.in_linked_folder``)."""
    from .overlays import squares_of

    sources = sources_of_pack(pack_dir)
    owner = owners(sources, pack_held(pack_dir), front_of_pack(pack_dir))
    out = []
    for square, dsf in squares_of(pack_dir).items():
        i = owner.get(square)
        if i is not None and not in_linked_folder(dsf):
            out.append((sources[i], dsf))
    return out


def drop_dsfs_of(pack_dir: Path, source: Path) -> int:
    """The pack's DSFs that ``source`` gave deleted: a region of Live's own mesh deleted
    (« Supprimer »), its squares come again as they are flown. Its DSFs come into the pack square
    by square, after the start that took its fingerprint (:func:`_fingerprints`): left there, a
    start counted its squares' mesh as there and was ready at once, its textures all « Late »
    (2026-11-26). A square in front of Live keeps its other mesh's. Returns how many."""
    gone = 0
    for owner, dsf in _dsfs_by_owner(pack_dir):
        if owner == source:
            with contextlib.suppress(FileNotFoundError):
                dsf.unlink()
                gone += 1
    return gone


def _drop_water(pack_dir: Path) -> int:
    """The pack's water photos and water masks deleted: no terrain file names them any more."""
    from .names import MASK_RE
    from .waterphoto import is_water_name

    gone = 0
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        for entry in os.scandir(pack_dir / "textures"):
            if is_water_name(entry.name) or MASK_RE.match(entry.name):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(entry.path)
                    gone += 1
    return gone


def _forget_water(pack_dir: Path) -> None:
    """The textures' record without water photos (orthostudio.live.evict.usage)."""
    from .pack import load_built, save_built

    meta = load_built(pack_dir)
    if meta.get("water"):
        meta["water"] = {}
        save_built(pack_dir, meta)


def _drop_night(pack_dir: Path, log: Callable[[str], None]) -> None:
    """The night textures, their black one and the roads kept for them, deleted (night lights off:
    no terrain file names them any more)."""
    from .nightwork import ROADS_FOLDER

    gone = _remove_tree(pack_dir / NIGHT_FOLDER, log, "night textures")
    gone += _remove_tree(pack_dir / ROADS_FOLDER, log, "roads kept for the night")
    neutral = pack_dir / NIGHT_NEUTRAL
    for black in neutral.parent.glob(f"{neutral.stem}*{neutral.suffix}"):  # its copies too (NTFS)
        with contextlib.suppress(OSError):
            black.unlink()
    if gone:
        log(f"night lights off: {gone} night files deleted")


def changed_regions(sources: Sequence[Path], pack_dir: Path) -> list[Path]:
    """The regions that changed since the pack was set up from them (:func:`_fingerprints`):
    updated, or given their river masks, the pack to be set up again with X-Plane not running."""
    try:
        old = json.loads((pack_dir / REGION_MARKER).read_text())
    except (OSError, ValueError):
        return []
    now = _fingerprints(sources)
    was = old.get("fingerprints", {}) if isinstance(old, dict) else {}
    return [Path(k) for k, v in was.items() if k in now and _changed(v, now[k])]


def _merges(had: Sequence[str], was: Held, keys: Sequence[str], now: Held) -> bool:
    """Whether the pack set up from the regions ``had``, Live's own holding ``was``, becomes, once
    what the regions of ``keys`` hold that it lacks is merged in (:func:`_fill_in`), the pack a
    set-up from ``keys`` makes, Live's own holding ``now``: every region of before still one of
    ``keys``, and every square keeping its DSF from the same region (:func:`owners`). The one rule
    of a start's set-up: a region added after the others, or holding squares none of before holds,
    merged in; a region of before gone (switched off, its disk not connected), one added before a
    region of before on a square that one holds, or Live's own mesh holding now a square another
    region gave (its list read since, a new world), the pack set up again: a merge never takes a
    region's DSFs out."""
    if list(had) == list(keys) and was == now:
        return True
    if any(key not in keys for key in had):
        return False
    before = owners([Path(key) for key in had], was)
    after = owners([Path(key) for key in keys], now)
    return all(square in after and keys[after[square]] == had[i] for square, i in before.items())


def front_changed(pack_dir: Path, front: Mapping[tuple[int, int], Path]) -> bool:
    """Whether the squares put in front of Live, or the DSF of one of them, are no longer those
    the pack was set up with (:func:`_front_record`), or the pack does not hold their DSFs
    (:func:`_holds_dsf`): after every set-up it holds them, whatever set it up."""
    if _marker(pack_dir).get("front", {}) != _front_record(front):
        return True
    return not all(_holds_dsf(pack_dir, square, source) for square, source in front.items())


def pack_to_redo(
    sources: Sequence[Path],
    pack_dir: Path,
    front: Mapping[tuple[int, int], Path] | None = None,
    *,
    held: Held,
) -> bool:
    """Whether a start on ``sources`` and ``front`` sets the pack up again (:func:`setup_region`),
    its DSFs replaced: a region changed since (:func:`changed_regions`: updated, given its river
    masks, a square of Live's own mesh put in place again); the regions no longer those it was set
    up from, unless what they add merges in (:func:`_merges`): one switched off, one whose disk is
    not connected, the mesh of a folder coming or going with the squares put in front of Live,
    Live's own mesh holding a square another region gave (``held``, :func:`start_held`, against what
    the pack recorded, :func:`pack_held`); or those squares, or the DSF of one of them, changed, or
    not in the pack (:func:`front_changed`). Never with X-Plane running, which may be reading the
    DSFs of before (``session.prepare``, which says why). A pack not set up: no."""
    had = sources_of(_marker(pack_dir))
    if not had:
        return False
    keys = [str(s) for s in sources]
    return (
        bool(changed_regions(sources, pack_dir))
        or not _merges(had, pack_held(pack_dir), keys, held)
        or front_changed(pack_dir, front or {})
    )


def setup_region(
    source: Path | Sequence[Path],
    pack_dir: Path,
    force: bool = False,
    log: Callable[[str], None] = print,
    zooms: Zooms | None = None,
    xplane_running: Callable[[], bool] = lambda: False,
    lists: Path | None = None,
    front: Mapping[tuple[int, int], Path] | None = None,
    *,
    held: Held,
) -> dict:
    """Make ``pack_dir`` hold the AutoOrtho regions of ``source`` (one, or several: Europe, North
    America...): their DSFs, a square's the first's that has one but on the squares of ``front``,
    each one's from the region it names (those put in front of Live, :func:`_place_front`: after
    every set-up the pack holds them, and one that does not is set up again,
    :func:`front_changed`); their shared files, the neutral texture; keep the textures already
    built. What the regions hold that the pack lacks is merged in at every start where that changes
    no square's DSF (:func:`_merges`, :func:`_fill_in`: a region added; Live's own mesh's DSFs go
    in square by square, ``names.Names.make``); one taken away, one added before another on a
    square that one gave, a square of Live's own mesh put in place again or another ``front`` set
    the pack up again. A pack of before, which had every
    square's files, has them taken away once (:func:`_to_squares`), not while X-Plane runs, which
    may be reading them. ``zooms``: what the textures are laid out for, the first time
    (:func:`relayout` after). A region changed since (:func:`changed_regions`) sets the pack up
    again, the textures built on its squares that no square names any more going too
    (:func:`_unnamed`, read from the lists kept in ``lists``: ``names.one_region``); a start with
    X-Plane running on a pack to set up again is refused before (:func:`pack_to_redo`,
    ``session.prepare``). ``held``: what Live's own regions hold for this start
    (:func:`start_held`), recorded with the pack for its flights (:func:`pack_held`)."""
    sources = [source] if isinstance(source, Path) else list(source)
    keys = [str(s) for s in sources]
    front = dict(front or {})
    marker = pack_dir / REGION_MARKER
    old: dict = json.loads(marker.read_text()) if marker.exists() else {}
    had = sources_of(old)
    version = old.get("version", 1) if old else REGION_VERSION
    now = _fingerprints(sources)
    held_record = {key: sorted(tile_name(*sq) for sq in sqs) for key, sqs in sorted(held.items())}
    # set up again or merged into by the one rule a start reads too (pack_to_redo): a start with
    # X-Plane running on a pack to set up again is refused before (session.prepare)
    changed = changed_regions(sources, pack_dir)
    if changed:
        log(f"the region {changed[0].name} changed since the pack was set up: set up again")
    redo = force or pack_to_redo(sources, pack_dir, front, held=held)
    if old and not redo and had == keys:
        # what its regions are from now on: a pack of before's, squares added in a flight before,
        # what Live's own regions hold where that moves no square's DSF
        if old.get("fingerprints") != now or old.get("held") != held_record:
            old["fingerprints"], old["held"] = now, held_record
            marker.write_text(json.dumps(old))
        # what the pack lacks: a region of before behind a link while X-Plane ran (a real folder
        # once X-Plane is closed), a folder where Live's own mesh may now bring a square
        _fill_in(pack_dir, sources, not xplane_running(), log, held)
        if version < REGION_VERSION:
            if xplane_running():
                log(
                    "the pack keeps every square's files while X-Plane runs: they are made per "
                    "square from Live's next start with X-Plane not running"
                )
                return old
            if version < 2:
                _upgrade(pack_dir, log)
            _to_squares(pack_dir, log)
            old["version"] = REGION_VERSION
            marker.write_text(json.dumps(old))
        return old
    t0 = time.monotonic()
    names_of = ", ".join(s.name for s in sources)
    # what the regions add merged in where that gives the pack what a set-up from them makes
    # (_merges, the one rule a start reads too: pack_to_redo); else set up again: a region that
    # comes first must take the squares it has, which merged in kept the DSFs of before, read by
    # X-Plane with that region's terrain files (2026-10-18); and a region of before changed would
    # leave its DSFs of before beside its lists of now
    adding = bool(old) and not redo
    if old and (version < REGION_VERSION or not adding) and not xplane_running():
        forget = _unnamed(pack_dir, sources, changed, lists) if changed else set()
        _to_squares(pack_dir, log, forget)  # the files of the regions of before
    if adding:
        new = [s.name for s in sources if str(s) not in had]
        log(f"adding {', '.join(new) or 'their new squares'} to the region in {pack_dir} (once)")
        _fill_in(pack_dir, sources, not xplane_running(), log, held)
    else:
        log(f"setting up the region of {names_of} in {pack_dir} (once)")
        (pack_dir / "_live").mkdir(parents=True, exist_ok=True)
        _new_dir(pack_dir / "Earth nav data", log)  # nothing X-Plane may be reading through
        _fill_in(pack_dir, sources, True, log, held)  # each region in its order
    if front:  # after every set-up the pack holds them (front_changed), merged into too
        _place_front(pack_dir, front)
        log(f"  {len(front)} squares in front of Live: their DSF from another tool's mesh")

    terrain = pack_dir / "terrain"  # made per square (orthostudio.live.names)
    if is_folder_link(terrain):
        remove_folder_link(terrain)
    terrain.mkdir(exist_ok=True)
    textures = pack_dir / "textures"
    textures.mkdir(exist_ok=True)
    placed, copied = _shared_files(sources, textures)
    log(
        f"  {placed} shared files placed"
        + (f", {copied} of them copied from another disk" if copied else "")
    )

    # a pack that is there keeps its layout, the textures added included: a new zoom lays them all
    # out again together (relayout)
    if old:
        zooms, layout = Zooms(**old.get("zooms", {})), old.get("layout", 1)
    else:
        zooms, layout = zooms or Zooms(), LAYOUT_FIXED
    write_neutral(pack_dir)
    meta = {
        **old,
        "source": keys[0] if keys else "",
        "sources": keys,
        "created": old.get("created") or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "version": REGION_VERSION,
        "zooms": asdict(zooms),
        "layout": layout,
        "fingerprints": now,
        "front": _front_record(front),
        "held": held_record,
    }
    meta.pop("textures", None)  # a count of before: the regions' own now (orthostudio.live.names)
    marker.write_text(json.dumps(meta))
    log(
        f"region ready in {time.monotonic() - t0:.0f} s: the files of its squares are made as "
        f"X-Plane comes"
    )
    return meta


def reset_built(pack_dir: Path, log: Callable[[str], None] = print) -> int:
    """Every built texture back to the neutral one, and forgotten: the pack as the first time.

    Only the textures the streamer recorded as built are touched (``_live/ortho.json``), so a reset
    takes seconds; those built in another season and not made neutral yet too (``stale``). Their
    night textures are black again too: one made before stayed over the neutral texture until its
    texture was built again at night. Their water photos are back to X-Plane's water alone, made
    again from them once built (orthostudio.live.waterphoto)."""
    from .names import NeutralPool, NightPool, WaterPool, night_name
    from .pack import load_built, save_built
    from .waterphoto import water_name, water_top

    meta = load_built(pack_dir)
    built = {**meta.get("stale", {}), **meta.get("textures", {})}
    zooms, layout = region_layout(pack_dir)
    pool = NeutralPool(pack_dir)
    nights: NightPool | None = None
    lit_too = meta.get("lit") if isinstance(meta.get("lit"), dict) else {}
    water_too = meta.get("water") if isinstance(meta.get("water"), dict) else {}
    waters = WaterPool(pack_dir)
    for name in {**built, **lit_too, **water_too}:  # a night lit over a neutral texture too
        path = pack_dir / "textures" / name
        tex = parse_texture_name(name)
        top = 0 if tex is None else _laid_out_top(zooms, layout, tex.zoom)
        if name in built and path.exists():
            pool.replace(top, path)
        water = path.with_name(water_name(name))
        if name in water_too and water.exists():
            waters.replace(water_top(top), water)
        lit = pack_dir / NIGHT_FOLDER / night_name(name)
        if lit.exists():
            nights = nights or NightPool(pack_dir)
            nights.replace(0, lit)
    if meta:
        meta["textures"], meta["seen"], meta["patchy"], meta["stale"] = {}, {}, [], {}
        meta["lit"], meta["copied"] = {}, []  # their nights black, their copies gone
        meta["water"] = {}  # their water photos X-Plane's water alone
        meta.pop("grown", None)
        save_built(pack_dir, meta)
    from .nightwork import ROADS_FOLDER

    _remove_tree(pack_dir / ROADS_FOLDER, lambda _: None, "roads")  # the night's, read again
    log(f"{len(built)} built textures back to the neutral one")
    return len(built)
