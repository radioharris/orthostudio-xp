# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The night lights of OrthoStudio XP's tiles: each tile in X-Plane with its night textures has
the floodlights of its square, as Live's squares have (:mod:`orthostudio.live.lights`), in one
pack, :data:`orthostudio.model.LIGHTS_PACK`, one line in X-Plane's list.

:func:`sync` brings it up to date from the list itself: the tiles checked there whose manifest says
they hold night textures. It runs when a build ends, when a tile goes in or out of X-Plane, gets or
loses its night, when Live's night lights change strength (their No puts the tiles' out too), once
X-Plane has quit after any of these, and as the app starts, on Build or on Live. A tile filed
elsewhere finds its lights again when it is installed: they come from its square's night file
(:func:`_lights_of`), never from the tile's folder.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from orthostudio.home import osxp_home
from orthostudio.install.packs import SCENERY_PACKS_INI
from orthostudio.install.scenery_packs import SceneryPacks
from orthostudio.model import LIGHTS_PACK, PACK_PREFIX, TileRef

log = logging.getLogger(__name__)

AFTER_XPLANE = "tiles-lights-after-xplane"


def lights_dir() -> Path:
    """The tiles' lights pack, in OrthoStudio XP's own folder."""
    return osxp_home() / "lights"


def _lit_tiles(custom_scenery: Path) -> list[TileRef]:
    """Return the tiles checked in X-Plane's list whose manifest says they hold night textures, or
    none when Live's night lights are off. A tile that cannot be read, on an unplugged disk for
    example, stays lit if it was."""
    from orthostudio.install.library import pack_tile
    from orthostudio.live.lights import place_of
    from orthostudio.pipeline.night import luminance
    from orthostudio.pipeline.pack import read_manifest

    out: list[TileRef] = []
    if luminance() == 0:
        return out
    for entry in SceneryPacks.load(custom_scenery / SCENERY_PACKS_INI).entries:
        if not entry.enabled or not entry.name.startswith(PACK_PREFIX):
            continue
        try:
            manifest = read_manifest(custom_scenery / entry.name)
            if manifest.files.get("night") and manifest.files.get("night_lum") != 0:  # 0: off
                out.append(TileRef.parse(manifest.tile))
        except (OSError, ValueError, KeyError):
            tile = pack_tile(entry.name)
            if tile is not None and place_of(lights_dir(), (tile.lat, tile.lon)).is_file():
                out.append(tile)
    return out


def _lights_of(files: Path, tile: TileRef) -> Path | None:
    """Return a copy of the lights of the tile's square, or None when it has none. The copy is in
    OrthoStudio XP's own folder, since Live's, which holds the night files, may change or be on an
    unplugged disk."""
    from orthostudio.live import lights, overlays
    from orthostudio.live.filesystem import replace
    from orthostudio.live.meshstore import folder_state

    kept = lights_dir() / "kept" / f"{tile.name}.dsf"
    if folder_state(files / tile.name)[0]:
        src = lights.source(files, (tile.lat, tile.lon))
        if src is None:
            kept.unlink(missing_ok=True)
        elif not overlays.same_place(src, kept):
            new = kept.with_suffix(".new")  # so a full disk keeps the last copy
            new.unlink(missing_ok=True)
            overlays.place(src, new, symlink=False)
            replace(new, kept)
    return kept if kept.is_file() else None


def _sync_after_xplane(custom_scenery: Path) -> None:
    """Call :func:`sync` once X-Plane has quit. One thread waits at a time."""
    from orthostudio.live import scenery

    def wait() -> None:
        while scenery.xplane_running():
            time.sleep(scenery.WAIT_FOR_XPLANE_S)
        sync(custom_scenery)

    others = set(threading.enumerate()) - {threading.current_thread()}
    if all(t.name != AFTER_XPLANE for t in others):
        threading.Thread(target=wait, name=AFTER_XPLANE, daemon=True).start()


def sync(custom_scenery: Path) -> int:
    """The tiles' lights pack as X-Plane's list says (:func:`_lit_tiles`), linked and listed right
    under the airports while it lights a tile, out of X-Plane when it lights none. A line the pilot
    unchecked stays as it is. While X-Plane runs, lights are only added. The others change once it
    has quit, because it may be reading them. When the list cannot be read, or X-Plane holds one
    of the pack's files open (Windows), the pack stays as it was until the next time, and a build or
    an install never fails for its lights. Returns how many tiles it lights."""
    from orthostudio.errors import OsxpError
    from orthostudio.live import lights
    from orthostudio.live.filesystem import is_folder_link
    from orthostudio.live.nightwork import night_files
    from orthostudio.live.pack import live_root
    from orthostudio.live.scenery import install_link, uninstall_link, xplane_running
    from orthostudio.pipeline.pack import _INSTALL_LOCK, links_to

    custom_scenery = Path(custom_scenery)
    xplane, folder = custom_scenery.parent, lights_dir()
    files = night_files(live_root())
    wanted = {}
    try:
        with _INSTALL_LOCK:  # installs write X-Plane's list under the same lock
            for tile in _lit_tiles(custom_scenery):
                src = _lights_of(files, tile)
                if src is not None:
                    wanted[lights.place_of(folder, (tile.lat, tile.lon))] = src
            if xplane_running():
                # keep each file already there by naming it as its own source
                wanted |= {place: place for place in folder.glob("Earth nav data/*/*.dsf")}
                _sync_after_xplane(custom_scenery)
            lights.lay(folder, wanted)
            link = custom_scenery / LIGHTS_PACK
            listed = SceneryPacks.load(custom_scenery / SCENERY_PACKS_INI).find(LIGHTS_PACK)
            unchecked = listed is not None and not listed.enabled
            if wanted:
                lights.objects_in(folder)
                if not (links_to(link, folder) and listed):
                    install_link(
                        xplane, folder, LIGHTS_PACK, log=log.info, kind="lights", reenable=False
                    )
            elif not unchecked and (listed or is_folder_link(link)):
                uninstall_link(xplane, LIGHTS_PACK, log=log.info)
    except (OSError, OsxpError) as exc:
        log.warning("the tiles' night lights stay as they were: %s", exc)
    return len(wanted)


def sync_chosen() -> int:
    """:func:`sync` in the X-Plane Build works with (``live.scenery.find_xplane``), 0 without."""
    from orthostudio.errors import OsxpError
    from orthostudio.install.xplane import custom_scenery_dir
    from orthostudio.live.scenery import find_xplane

    try:
        xplane = find_xplane()
    except (OSError, OsxpError):  # none, or the settings cannot be read
        return 0
    return sync(custom_scenery_dir(xplane))


def sync_at_start() -> None:
    """As the app starts, on Build or on Live: bring the tiles' night to Live's choice, and their
    lights to X-Plane's list, in case either changed while the app was closed. In a thread, so
    that the start does not wait for the tiles' disk."""
    from orthostudio.pipeline.night import library_strength

    threading.Thread(
        target=library_strength, kwargs={"noted": True}, name="night-lights", daemon=True
    ).start()
