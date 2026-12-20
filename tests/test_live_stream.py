# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The region pack and the streamer's loop, with stand-ins for the imagery and X-Plane."""

import io
import json
import math
import tempfile
import threading
import time
import unittest
from pathlib import Path

from live_helpers import (
    NAMES,
    FakeDownloader,
    Image,
    decode_bc1,
    disk_clones,
    jpeg_body,
    make_source,
    make_squares,
    set_up,
)
from orthostudio.live import dds
from orthostudio.live.cache import ChunkCache
from orthostudio.live.downloader import BACKUP
from orthostudio.live.filesystem import allocated
from orthostudio.live.geo import parse_texture_name
from orthostudio.live.region import NEUTRAL_FILE, REGION_MARKER, REGION_VERSION
from orthostudio.live.streamer import Fix, Streamer, TextureIndex, ahead
from orthostudio.live.texture import piece_keys
from serving import serve


class RegionTest(unittest.TestCase):
    def test_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = make_source(root, tile=(45, 6), textures=NAMES)
            pack = root / "stream_pack"
            (pack / "textures").mkdir(parents=True)
            (pack / "textures" / f"{NAMES[0]}.dds").write_bytes(b"built already")
            meta = set_up(src, pack, log=lambda _: None)
            self.assertEqual(meta["version"], REGION_VERSION)
            dsf = pack / "Earth nav data" / "+40+000" / "+45+006.dsf"
            self.assertFalse(dsf.exists())  # put in with its square's files, last
            self.assertTrue((pack / "textures" / "water_transition.png").exists())
            water = pack / "terrain" / f"{NAMES[1]}_water_overlay.ter"
            self.assertFalse(water.exists())  # made with its square, round the aircraft
            make_squares(pack)
            self.assertTrue(water.exists() and dsf.exists())
            self.assertEqual((pack / "textures" / f"{NAMES[0]}.dds").read_bytes(), b"built already")
            neutral = (pack / "textures" / f"{NAMES[1]}.dds").read_bytes()
            self.assertEqual(neutral, (pack / NEUTRAL_FILE).read_bytes())
            self.assertEqual(len(neutral), dds.file_size())
            before = (pack / REGION_MARKER).stat().st_mtime_ns
            set_up(src, pack, log=lambda _: None)  # already done: nothing redone
            self.assertEqual((pack / REGION_MARKER).stat().st_mtime_ns, before)
            # the neutral texture is complete: every level readable, none a hole (black)
            layout = dds.mip_layout()
            for start, length in layout[:4]:
                self.assertNotEqual(set(neutral[start : start + min(length, 4096)]), {0})

    def _pack_of_before(self, root: Path, version: int | None) -> tuple[Path, Path, Path]:
        """A pack as an older Live left it: every square's files, a texture built to 2 (holed
        above it with version 1), the other a neutral name (holed with version 1)."""
        from orthostudio.live.region import neutral_levels
        from orthostudio.live.texture import write_sparse

        src = make_source(root, tile=(45, 6), textures=NAMES)
        pack = root / "stream_pack"
        set_up(src, pack, log=lambda _: None)
        make_squares(pack)
        if version == 1:
            write_sparse(pack / "textures" / f"{NAMES[1]}.dds", 4, neutral_levels(4))
        built = pack / "textures" / f"{NAMES[0]}.dds"
        write_sparse(built, 2, [bytes([9]) * length for _, length in dds.mip_layout()[2:]])
        (pack / "_live" / "ortho.json").write_text(json.dumps({"textures": {built.name: 2}}))
        meta = json.loads((pack / REGION_MARKER).read_text())
        if version is None or version == 1:
            meta.pop("version")
        else:
            meta["version"] = version
        (pack / REGION_MARKER).write_text(json.dumps(meta))
        return src, pack, built

    def test_upgrade_from_version_1(self):
        """A pack set up with the first, holed neutral texture and every square's files is
        brought up to date once: its built textures never black, the rest made per square."""
        with tempfile.TemporaryDirectory() as tmp:
            src, pack, built = self._pack_of_before(Path(tmp), 1)
            logged = []
            set_up(src, pack, log=logged.append)
            self.assertTrue(any("never black" in line for line in logged))
            self.assertTrue(any("made per square" in line for line in logged))
            self.assertEqual(
                json.loads((pack / REGION_MARKER).read_text())["version"], REGION_VERSION
            )
            self.assertEqual(list((pack / "Earth nav data").iterdir()), [])
            self.assertFalse((pack / "textures" / f"{NAMES[1]}.dds").exists())
            self.assertEqual(list((pack / "terrain").iterdir()), [])
            self.assertTrue((pack / "textures" / "water_transition.png").exists())
            layout = dds.mip_layout()
            upgraded = built.read_bytes()
            if disk_clones(Path(tmp)):  # a hole still where the disk clones nothing (NTFS, ext4)
                self.assertNotEqual(
                    set(upgraded[layout[0][0] : layout[0][0] + 4096]), {0}
                )  # neutral, not a hole
            self.assertEqual(
                set(upgraded[layout[2][0] : layout[2][0] + 4096]), {9}
            )  # its own level kept

    def test_a_pack_of_before_is_set_up_again_once_x_plane_is_closed(self):
        """A pack of version 2 (every square's files) or 3 (every region's DSFs from its set-up,
        before their files): set up again as a changed mesh is, a start with X-Plane running
        refused once (``session.refuse_redo``); X-Plane closed, its DSFs and terrain files out, its
        built textures kept, each DSF put back with its square's files."""
        import shutil

        from orthostudio.live.geo import dsf_rel_path
        from orthostudio.live.region import pack_to_redo, sources_of_pack, start_held

        for version in (2, 3):
            with tempfile.TemporaryDirectory() as tmp:
                src, pack, built = self._pack_of_before(Path(tmp), version)
                shutil.rmtree(pack / "Earth nav data")
                shutil.copytree(src / "Earth nav data", pack / "Earth nav data")  # as set up then
                sources = sources_of_pack(pack)
                held = start_held(sources, pack, xplane_running=True)
                self.assertTrue(pack_to_redo(sources, pack, held=held))
                set_up(src, pack, log=lambda _: None)
                marker = json.loads((pack / REGION_MARKER).read_text())
                self.assertEqual(marker["version"], REGION_VERSION)
                self.assertEqual(list((pack / "Earth nav data").iterdir()), [])
                self.assertEqual(list((pack / "terrain").iterdir()), [])
                self.assertTrue(built.exists())
                make_squares(pack)
                self.assertTrue((pack / dsf_rel_path(46, 2)).exists())


class PlanningTest(unittest.TestCase):
    def test_ahead_and_index(self):
        lat, lon = ahead(Fix(45.0, 6.0, gs_ms=100.0, trk_deg=0.0), 10)  # 60 km north
        self.assertAlmostEqual(lat, 45.0 + 60 / 111.195, places=4)
        self.assertAlmostEqual(lon, 6.0, places=6)
        idx = TextureIndex([f"{n}.dds" for n in NAMES] + ["not_a_texture.dds"])
        self.assertEqual(len(idx), 2)
        c = parse_texture_name(f"{NAMES[0]}.dds").center
        self.assertEqual(len(list(idx.around(*c, 50))), 2)
        self.assertEqual(len(list(idx.around(c[0] + 5, c[1], 50))), 0)

    def test_index_across_the_180th_meridian(self):
        # Fiji: two ZL16 textures 9 km apart, one each side of the line; each found from both
        # sides, as the squares are (names.wrap), never the far side left unbuilt
        east, west = "35904_65520_BI16.dds", "35904_0_BI16.dds"
        self.assertGreater(parse_texture_name(east).center[1], 179.9)
        self.assertLess(parse_texture_name(west).center[1], -179.9)
        idx = TextureIndex([east, west])
        for lon in (179.9, -179.9):
            self.assertEqual(sorted(e[0] for e in idx.around(-17.0, lon, 50)), sorted([east, west]))
        # so wide it goes round the earth: each tile once
        self.assertEqual(sorted(e[0] for e in idx.around(-17.0, 0.0, 30_000)), sorted([east, west]))

    def test_airport_block_across_the_180th_meridian(self):
        from types import SimpleNamespace

        # ZL18 textures on one row, two east of the line within the 4096 px ring of the start
        # (3.4 km), two west of it beyond that ring but within BLOCK_KM: those join the block
        # only through their neighbour across the line (x 0 is east of the last x)
        last = 2**18 - 16
        names = [f"143408_{x}_BI18.dds" for x in (last - 16, last, 0, 16)]
        idx = TextureIndex(names)
        stand_in = SimpleNamespace(index=idx, scale=1.0)
        self.assertEqual(Streamer._airport_block(stand_in, -16.7, 179.97), set(names))


class FakeXPlane:
    def __init__(self):
        self.commands = []

    def command(self, name):
        self.commands.append(name)


class BrokenDownloader:
    def __init__(self, on_piece):
        pass

    def submit(self, key, priority):
        raise RuntimeError("no network")

    def close(self):
        pass


class CrashTest(unittest.TestCase):
    def test_a_dead_builder_stops_the_streamer(self):
        from orthostudio.live.streamer import run

        class QuietXPlane:
            def subscribe(self):
                pass

            def receive(self, timeout):
                time.sleep(timeout)
                return None

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / "stream_pack"
            set_up(make_source(root, tile=(45, 6), textures=NAMES), pack, log=lambda _: None)
            logged = []
            s = Streamer(
                pack,
                ChunkCache(root / "c.sqlite"),
                BrokenDownloader,
                workers=1,
                log=logged.append,
            )
            start = Fix(*parse_texture_name(f"{NAMES[0]}.dds").center)
            deadline = time.time() + 30
            with self.assertRaises(SystemExit) as cm:
                try:
                    run(
                        s,
                        QuietXPlane(),
                        start,
                        should_stop=lambda: time.time() > deadline,
                        log=lambda _: None,
                    )
                finally:
                    s.cache.close()
        self.assertIn("no network", str(cm.exception))
        self.assertTrue(any("the builder stopped" in line for line in logged))


@unittest.skipIf(Image is None, "needs numpy, Pillow and ispc_texcomp")
class StreamerTest(unittest.TestCase):
    def test_builds_what_xplane_will_read_then_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = make_source(root, tile=(45, 6), textures=NAMES)
            pack = root / "stream_pack"
            set_up(src, pack, log=lambda _: None)
            xp = FakeXPlane()
            s = Streamer(
                pack,
                ChunkCache(root / "c.sqlite"),
                FakeDownloader,
                workers=2,
                xplane=xp,
                log=lambda _: None,
            )
            lat, lon = parse_texture_name(f"{NAMES[0]}.dds").center
            jobs = s.plan(Fix(lat, lon))
            self.assertEqual(
                {n: lv for n, (_, lv) in jobs.items()}, {f"{NAMES[0]}.dds": 0, f"{NAMES[1]}.dds": 0}
            )
            self.assertTrue(s.read_early)
            s.start()
            deadline = time.time() + 60
            while (s.urgent_left() or s.read_early) and time.time() < deadline:
                time.sleep(0.1)
            s.close()
            s.cache.close()
            self.assertEqual(s.built, {f"{NAMES[0]}.dds": 0, f"{NAMES[1]}.dds": 0})
            self.assertEqual(xp.commands, [])  # no reload: X-Plane's keeps what it holds
            path = pack / "textures" / f"{NAMES[0]}.dds"
            self.assertGreater(allocated(path), 8_000_000)  # 4096 px written
            self.assertEqual(
                json.loads((pack / "_live" / "ortho.json").read_text())["textures"], s.built
            )
            self.assertEqual(s.plan(Fix(lat, lon)), {})  # nothing left to do there


@unittest.skipIf(Image is None, "needs numpy, Pillow and ispc_texcomp")
class NoHeadOfLineTest(unittest.TestCase):
    def test_a_slow_piece_delays_only_its_texture(self):
        """The first streamer waited for a whole batch: one slow piece stalled everything for 40
        s."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / "stream_pack"
            set_up(make_source(root, tile=(45, 6), textures=NAMES), pack, log=lambda _: None)
            slow_tex, _fast_tex = (parse_texture_name(f"{n}.dds") for n in NAMES)
            slow_piece = piece_keys(slow_tex, 0)[0]
            made = []
            released = threading.Event()  # the slow piece comes when the test lets it

            def factory(on_piece):
                d = FakeDownloader(on_piece, slow=[slow_piece], released=released)
                made.append(d)
                return d

            s = Streamer(
                pack,
                ChunkCache(root / "c.sqlite"),
                factory,
                workers=2,
                log=lambda _: None,
            )
            s.plan(Fix(*slow_tex.center), x_plane_there=False)
            t0 = time.time()
            s.start()
            try:
                while f"{NAMES[1]}.dds" not in s.built and time.time() - t0 < 30:
                    time.sleep(0.05)
                fast_done = f"{NAMES[1]}.dds" in s.built
                slow_waited = f"{NAMES[0]}.dds" not in s.built
                released.set()
                while f"{NAMES[0]}.dds" not in s.built and time.time() - t0 < 60:
                    time.sleep(0.05)
                slow_done = f"{NAMES[0]}.dds" in s.built
            finally:
                released.set()
                s.close()
                s.cache.close()
        self.assertTrue(fast_done, "the fast texture waited for the slow piece")
        self.assertTrue(slow_waited, "the slow texture was built before its piece came")
        self.assertTrue(slow_done)
        self.assertEqual(made[0].asked.count(slow_piece), 1)


class FailingDownloader(FakeDownloader):
    """Pieces in ``fail`` fail every try, once each (FAILED), then come as any."""

    def __init__(self, on_piece, fail=()):
        super().__init__(on_piece)
        self.fail = set(fail)

    def submit(self, key, priority):
        if key in self.fail:
            self.fail.discard(key)
            self.asked.append(key)
            self.on_piece(key, 3, None)  # orthostudio.live.downloader.FAILED
            return
        super().submit(key, priority)


class BackupDownloader(FailingDownloader):
    """Pieces in ``backup`` come once from the backup source, the chosen one having failed them
    (BACKUP), then as a FailingDownloader's."""

    def __init__(self, on_piece, backup=(), fail=()):
        super().__init__(on_piece, fail=fail)
        self.backup = set(backup)
        buf = io.BytesIO()
        Image.new("RGB", (256, 256), (40, 60, 200)).save(buf, "JPEG")
        self.backup_body = buf.getvalue()  # blue, where the source's photos are red

    def submit(self, key, priority):
        if key in self.backup:
            self.backup.discard(key)
            self.asked.append(key)
            self.on_piece(key, BACKUP, self.backup_body)
            return
        super().submit(key, priority)


@unittest.skipIf(Image is None, "needs numpy, Pillow and ispc_texcomp")
class MissingPieceTest(unittest.TestCase):
    """A piece that does not come: the texture is built without it, from the zoom below, and
    built again later with it. X-Plane waits for no piece more than STUCK_S, but at a start while
    photos it waits for still come."""

    def streamer(self, root: Path, factory) -> Streamer:
        pack = root / "stream_pack"
        set_up(make_source(root, tile=(45, 6), textures=NAMES), pack, log=lambda _: None)
        return Streamer(
            pack,
            ChunkCache(root / "c.sqlite"),
            factory,
            workers=2,
            log=lambda _: None,
        )

    def wait(self, test, timeout=30.0):
        end = time.time() + timeout
        while not test() and time.time() < end:
            time.sleep(0.05)
        return test()

    def test_a_stuck_piece_while_xplane_waits(self):
        """A piece that does not come, for a texture X-Plane waits for: the texture is built without
        it (from the zoom below) and X-Plane goes on; once it comes, the texture is built again
        with it, at the same level. The piece comes when the test lets it: on a Windows on ARM
        running Live's x64 Python, the first encoder took seconds to start (2026-10-01)."""
        from unittest import mock

        from orthostudio.live import streamer as streamer_module

        tex = parse_texture_name(f"{NAMES[0]}.dds")
        stuck = piece_keys(tex, 0)[0]
        name = f"{NAMES[0]}.dds"
        released = threading.Event()
        logged: list[str] = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(streamer_module, "STUCK_S", 0.5),
            mock.patch.object(streamer_module, "PATCH_RETRY_S", 0.2),
        ):
            s = self.streamer(
                Path(tmp), lambda on: FakeDownloader(on, slow=[stuck], released=released)
            )
            s.log = logged.append
            try:
                jobs = s.plan(Fix(*tex.center), x_plane_there=False, starting=True)
                self.assertLessEqual(jobs[name][0], 0)  # what X-Plane waits for
                s.start()
                self.assertTrue(self.wait(lambda: name in s.built))  # without the piece
                self.assertIn(name, s.patchy)
                # counted in the status line, never a line per texture
                self.assertIn("| built without some pieces: 1", s.status())
                self.assertFalse([line for line in logged if name in line], logged)
                # X-Plane goes on once all it waits for is built, the other texture too, which a
                # slower computer was still encoding at that moment (a Windows PC, 2026-11-12)
                self.assertTrue(self.wait(lambda: s.urgent_left() == 0))
                released.set()  # the piece comes, into the cache
                self.assertTrue(self.wait(lambda: s.patchy[name][0] <= time.time()))
                again = s.plan(Fix(*tex.center), x_plane_there=False)
                self.assertEqual(again[name], (1.0, 0))  # the same level, never waited for
                self.assertTrue(self.wait(lambda: name not in s.patchy))
            finally:
                released.set()
                s.close()
                s.cache.close()
            meta = json.loads((s.pack_dir / "_live" / "ortho.json").read_text())
            self.assertEqual(meta["patchy"], [])

    def test_a_stuck_piece_at_a_start_waits_while_photos_come_then_comes_whole(self):
        """At a start, X-Plane held, a piece awaited past STUCK_S never gives its texture a hole
        while photos X-Plane waits for still come (a slow line: pieces queued that long are not
        late), and its texture is built whole once it comes."""
        from unittest import mock

        from orthostudio.live import streamer as streamer_module

        tex = parse_texture_name(f"{NAMES[0]}.dds")
        stuck = piece_keys(tex, 0)[0]
        name = f"{NAMES[0]}.dds"
        released, done = threading.Event(), threading.Event()

        class Trickle(FakeDownloader):
            """Every other piece one at a time, a slow line's pace; the stuck one when let."""

            def __init__(self, on_piece):
                super().__init__(on_piece, slow=[stuck], released=released)
                self.line: list = []
                threading.Thread(target=self.serve, daemon=True).start()

            def close(self):
                done.set()

            def submit(self, key, priority):
                if key == stuck:
                    super().submit(key, priority)
                else:
                    self.line.append(key)

            def serve(self):
                while not done.wait(0.004):
                    if self.line:
                        self.on_piece(self.line.pop(0), 1, self.body)

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(streamer_module, "STUCK_S", 0.3),
        ):
            s = self.streamer(Path(tmp), Trickle)
            s.starting = True
            try:
                s.plan(Fix(*tex.center), x_plane_there=False, starting=True)
                s.start()
                time.sleep(1.0)  # well past STUCK_S, photos still coming
                self.assertNotIn(name, s.built)  # aside, no hole
                released.set()  # the piece comes
                self.assertTrue(self.wait(lambda: name in s.built))
                self.assertNotIn(name, s.patchy)  # whole
            finally:
                released.set()
                done.set()
                s.close()
                s.cache.close()

    def test_a_piece_that_never_comes_at_a_start_takes_the_zoom_below_at_the_end(self):
        """At a start, a piece that never comes: once no photo X-Plane waits for has come for
        STUCK_S, its texture is built from the zoom below, never the neutral colour, and X-Plane
        goes on."""
        from unittest import mock

        from orthostudio.live import streamer as streamer_module

        tex = parse_texture_name(f"{NAMES[0]}.dds")
        stuck = piece_keys(tex, 0)[0]
        name = f"{NAMES[0]}.dds"
        never = threading.Event()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(streamer_module, "STUCK_S", 0.3),
        ):
            s = self.streamer(
                Path(tmp), lambda on: FakeDownloader(on, slow=[stuck], released=never)
            )
            s.starting = True
            try:
                s.plan(Fix(*tex.center), x_plane_there=False, starting=True)
                s.start()
                self.assertTrue(self.wait(lambda: name in s.built))
                self.assertIn(name, s.patchy)  # built again later
                with Image.open(s.pack_dir / "textures" / name) as im:  # its first piece's place
                    corner = (
                        im.convert("RGB").crop((0, 0, 256, 256)).resize((1, 1)).getpixel((0, 0))
                    )
                self.assertGreater(corner[0], 120)  # the zoom below's red photo, no hole
                self.assertEqual(s.urgent_left(), 0)  # X-Plane goes on
            finally:
                never.set()
                s.close()
                s.cache.close()

    def test_a_piece_that_failed_at_a_start_is_asked_again(self):
        """At a start, a piece whose every try failed is asked again, never the zoom below at
        once: its texture built whole once it comes."""
        tex = parse_texture_name(f"{NAMES[0]}.dds")
        failing = piece_keys(tex, 0)[0]
        name = f"{NAMES[0]}.dds"
        made: list[FailingDownloader] = []

        def factory(on):
            made.append(FailingDownloader(on, fail=[failing]))
            return made[-1]

        with tempfile.TemporaryDirectory() as tmp:
            s = self.streamer(Path(tmp), factory)
            s.starting = True
            try:
                s.plan(Fix(*tex.center), x_plane_there=False, starting=True)
                s.start()
                self.assertTrue(self.wait(lambda: name in s.built))
                self.assertEqual(made[0].asked.count(failing), 2)  # failed, then asked again
                self.assertNotIn(name, s.patchy)  # whole
            finally:
                s.close()
                s.cache.close()

    def test_a_piece_failing_faster_than_stuck_at_a_start_is_given_up(self):
        """At a start, a piece failing again and again faster than STUCK_S: asked again each time,
        its clock kept, so that once no photo X-Plane waits for has come for STUCK_S its texture
        is built from the zoom below and X-Plane goes on."""
        from unittest import mock

        from orthostudio.live import streamer as streamer_module

        tex = parse_texture_name(f"{NAMES[0]}.dds")
        failing = piece_keys(tex, 0)[0]

        class Failing(FakeDownloader):
            def submit(self, key, priority):
                if key == failing:
                    threading.Timer(0.1, self.on_piece, (key, 3, None)).start()
                else:
                    super().submit(key, priority)

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(streamer_module, "STUCK_S", 0.4),
        ):
            s = self.streamer(Path(tmp), Failing)
            s.starting = True
            try:
                s.plan(Fix(*tex.center), x_plane_there=False, starting=True)
                s.start()
                self.assertTrue(self.wait(lambda: s.urgent_left() == 0, timeout=10.0))
                self.assertIn(f"{NAMES[0]}.dds", s.patchy)
            finally:
                s.close()
                s.cache.close()

    def test_a_piece_that_failed_is_asked_again_later(self):
        from unittest import mock

        from orthostudio.live import streamer as streamer_module

        tex = parse_texture_name(f"{NAMES[0]}.dds")
        failing = piece_keys(tex, 0)[0]
        name = f"{NAMES[0]}.dds"
        made = []

        def factory(on_piece):
            made.append(FailingDownloader(on_piece, fail=[failing]))
            return made[-1]

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(streamer_module, "PATCH_RETRY_S", 0.2),
        ):
            s = self.streamer(Path(tmp), factory)
            s.plan(Fix(*tex.center), x_plane_there=False, starting=True)
            s.start()
            self.assertTrue(self.wait(lambda: name in s.patchy))
            self.assertTrue(s.patchy[name][2])  # a photo lacking, not the backup's
            s.save()
            meta = json.loads((s.pack_dir / "_live" / "ortho.json").read_text())
            self.assertEqual(meta["patchy"], [name])  # remembered, should Live stop now
            self.assertTrue(self.wait(lambda: s.patchy[name][0] <= time.time()))
            s.plan(Fix(*tex.center), x_plane_there=False)
            self.assertTrue(self.wait(lambda: name not in s.patchy))
            self.assertEqual(made[0].asked.count(failing), 2)  # failed, then asked again
            s.close()
            s.cache.close()

    def test_no_texture_is_built_again_while_the_source_is_down(self):
        """A texture to build again, its time come, while the chosen source is down: it waits, as
        it would take the backup's photos again, or fail them again; built again once the source
        answers."""
        from unittest import mock

        from orthostudio.live import streamer as streamer_module

        tex = parse_texture_name(f"{NAMES[0]}.dds")
        name = f"{NAMES[0]}.dds"
        made = []

        def factory(on_piece):
            made.append(FailingDownloader(on_piece, fail=[piece_keys(tex, 0)[0]]))
            return made[-1]

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(streamer_module, "PATCH_RETRY_S", 0.2),
        ):
            s = self.streamer(Path(tmp), factory)
            try:
                s.plan(Fix(*tex.center), x_plane_there=False, starting=True)
                s.start()
                self.assertTrue(self.wait(lambda: name in s.patchy))
                self.assertTrue(self.wait(lambda: s.patchy[name][0] <= time.time()))
                made[0].down = lambda: True
                self.assertNotIn(name, s.plan(Fix(*tex.center), x_plane_there=False))
                made[0].down = lambda: False
                self.assertEqual(s.plan(Fix(*tex.center), x_plane_there=False)[name], (1.0, 0))
            finally:
                s.close()
                s.cache.close()

    def test_a_backup_photo_is_used_never_kept_and_its_texture_built_again(self):
        """A piece the backup gave where the chosen source failed it: the texture built with it at
        once, the piece never kept in the cache (its other pieces are), the texture built again
        later with the piece asked of the source anew (which fails it again here: nothing can
        have taken the backup's place in the cache). Built 0.3 degrees away, at 2048 px: its own
        pieces are kept there (UNCACHED_FROM)."""
        from unittest import mock

        from orthostudio.live import streamer as streamer_module

        tex = parse_texture_name(f"{NAMES[0]}.dds")
        name = f"{NAMES[0]}.dds"
        fix = Fix(tex.center[0], tex.center[1] + 0.3)
        backed, *kept = piece_keys(tex, 1)
        made = []

        def factory(on_piece):
            made.append(BackupDownloader(on_piece, backup=[backed], fail=[backed]))
            return made[-1]

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(streamer_module, "PATCH_RETRY_S", 0.2),
        ):
            s = self.streamer(Path(tmp), factory)
            try:
                self.assertEqual(s.plan(fix, x_plane_there=False, starting=True)[name][1], 1)
                s.start()
                self.assertTrue(self.wait(lambda: name in s.patchy))
                self.assertEqual(s.built.get(name), 1)  # built at once, with the backup's photo
                self.assertFalse(s.patchy[name][2])  # no photo lacking
                self.assertTrue(self.wait(lambda: s.patchy[name][0] <= time.time()))
                s.plan(fix, x_plane_there=False)
                self.assertTrue(self.wait(lambda: s.patchy.get(name, (0, 0))[1] == 2))
                self.assertTrue(s.patchy[name][2])  # failed by both this time: lacking
                self.assertEqual(made[0].asked.count(backed), 2)  # the backup's, then the source's
            finally:
                s.close()
            cached = s.cache.get_many(s.provider, [backed, *kept])
            s.cache.close()
        self.assertNotIn(backed, cached)
        self.assertEqual(set(cached), set(kept))

    def test_a_sharper_build_writes_a_backup_built_texture_whole(self):
        """A texture built with a backup photo, then sharper before it is built again: every level
        written from the source's photos, none of the backup's left in its coarser ones, which a
        sharper build keeps otherwise; the texture no longer to be built again."""
        tex = parse_texture_name(f"{NAMES[0]}.dds")
        name = f"{NAMES[0]}.dds"
        backed = piece_keys(tex, 1)[0]

        def blue_at_2048(s) -> int:
            data = (s.pack_dir / "textures" / name).read_bytes()
            offset, length = dds.level_layout(s.top_of(name))[1 - s.top_of(name)]
            pixels = decode_bc1(data[offset : offset + length], dds.size_of(1)).astype(int)
            return int((pixels[..., 2] > pixels[..., 0] + 40).sum())

        with tempfile.TemporaryDirectory() as tmp:
            s = self.streamer(Path(tmp), lambda on: BackupDownloader(on, backup=[backed]))
            try:
                s.plan(Fix(tex.center[0], tex.center[1] + 0.3), x_plane_there=False, starting=True)
                s.start()
                self.assertTrue(self.wait(lambda: name in s.patchy))
                self.assertGreater(blue_at_2048(s), 0)  # the backup's photo in its 2048 px level
                s.plan(Fix(*tex.center), x_plane_there=False)  # nearer, before its retry
                self.assertTrue(self.wait(lambda: s.built.get(name) == 0))
                self.assertNotIn(name, s.patchy)
                self.assertEqual(blue_at_2048(s), 0)
            finally:
                s.close()
                s.cache.close()

    def test_a_save_refused_never_stops_live(self):
        """The textures' record held by another program past Live's tries: that save is skipped
        and said, as a stop between two saves, and the next one writes it whole (the review of
        2026-11-11)."""
        from unittest import mock

        from orthostudio import fsutil

        said = []
        with tempfile.TemporaryDirectory() as tmp:
            s = self.streamer(Path(tmp), lambda on_piece: None)
            s.log = said.append
            record = s.pack_dir / "_live" / "ortho.json"
            before = record.read_text() if record.exists() else None
            refused = PermissionError(13, "The process cannot access the file")
            with mock.patch.object(fsutil, "replace", side_effect=refused):  # pack.save_built
                s.save()
            self.assertTrue(any("not saved" in m for m in said), said)
            self.assertEqual(record.read_text() if record.exists() else None, before)
            s.save()
            self.assertIn("updated", json.loads(record.read_text()))
            s.close()
            s.cache.close()


class _Server:
    """A local tile server: an image, no imagery (404), a 429 then an image, a slow image (once
    ``slow`` is set)."""

    def __init__(self, body, missing=((15, 1, 1),)):
        import http.server

        self.hits = {}
        self.slow = threading.Event()
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                _, z, x, y = self.path.split("/")
                key = (int(z), int(x), int(y))
                server.hits[key] = server.hits.get(key, 0) + 1
                if key in missing:
                    self.send_response(404)
                    self.end_headers()
                    return
                if key == (15, 2, 2) and server.hits[key] == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "1")
                    self.end_headers()
                    return
                if key == (15, 3, 3):
                    server.slow.wait(30)
                if key == (15, 4, 4) and server.hits[key] == 1:
                    time.sleep(6.0)  # a stuck answer: a second server answers at once
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        serve(self.httpd)

    def close(self):
        self.slow.set()
        self.httpd.shutdown()


class _EdgeServer:
    """A local tile server in front of which an edge refuses some requests as Akamai's refused a
    user's address for Esri World Imagery (2026-10-07): 403, its « Access Denied » page."""

    DENIED = (
        b"<HTML><HEAD>\n<TITLE>Access Denied</TITLE>\n</HEAD><BODY>\n<H1>Access Denied</H1>\n \n"
        b"You don't have permission to access this resource on this server.<P>\n"
        b"Reference&#32;&#35;18&#46;5c2f1002&#46;1728300000&#46;1a2b3c4d\n"
        b"<P>https&#58;&#47;&#47;errors&#46;edgesuite&#46;net&#47;18&#46;5c2f1002</P>\n"
        b"</BODY>\n</HTML>\n"
    )

    def __init__(self, body, refuse):
        import http.server

        self.refuse = refuse
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                _, z, x, y = self.path.split("/")
                denied = server.refuse((int(z), int(x), int(y)))
                answer = server.DENIED if denied else body
                self.send_response(403 if denied else 200)
                self.send_header("Server", "AkamaiGHost" if denied else "local")
                self.send_header("Content-Type", "text/html" if denied else "image/jpeg")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        serve(self.httpd)

    def provider(self):
        from orthostudio.live.providers import Provider

        return Provider(
            code="LOCAL",
            name="Local imagery",
            url_template=f"http://127.0.0.1:{self.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
        )

    def close(self):
        self.httpd.shutdown()


@unittest.skipIf(Image is None, "needs numpy, Pillow and ispc_texcomp")
class DownloaderTest(unittest.TestCase):
    def test_pieces_arrive_as_they_come(self):
        import queue

        from orthostudio.live.cache import IMAGE, NO_IMAGERY
        from orthostudio.live.downloader import Downloader
        from orthostudio.live.providers import Provider

        body = jpeg_body()
        server = _Server(body)
        p = Provider(
            code="LOCAL",
            url_template=f"http://127.0.0.1:{server.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
        )
        got = queue.Queue()
        d = Downloader(
            p, lambda k, st, b: got.put((time.time(), k, st, b)), max_in_flight=8, backup=None
        )
        try:
            t0 = time.time()
            keys = [(15, 3, 3), (15, 1, 1), (15, 2, 2)] + [(15, 10 + i, 10) for i in range(20)]
            for i, k in enumerate(keys):
                d.submit(k, float(i))
            answers = {}
            order = []
            while len(answers) < len(keys) and time.time() - t0 < 20:
                if len(answers) == len(keys) - 1:
                    server.slow.set()  # every other piece came while the slow one was on its way
                _t, k, st, b = got.get(timeout=20)
                answers[k] = (st, b)
                order.append(k)
        finally:
            d.close()
            server.close()
        self.assertEqual(answers[(15, 1, 1)], (NO_IMAGERY, None))
        self.assertEqual(answers[(15, 2, 2)], (IMAGE, body))  # 429, paused, asked again
        self.assertEqual(server.hits[(15, 2, 2)], 2)
        self.assertEqual(answers[(15, 3, 3)], (IMAGE, body))
        self.assertEqual(order[-1], (15, 3, 3))  # the slow one did not hold the others back
        self.assertEqual(d.downloaded, 22)

    def test_while_x_plane_is_busy_only_what_it_shows_is_asked_for(self):
        """Live stopped for X-Plane's background workers (Streamer.holds, 2026-10-01): a piece
        ahead waits, put back in its place, and one X-Plane shows passes it, with a single
        request at once; a piece asked again more urgent passes the held ones, and comes once.
        The same in the downloader's own process (DownloadProcess), its counters sent back."""
        import queue

        from orthostudio.live.downloader import Downloader, DownloadProcess
        from orthostudio.live.providers import Provider

        server = _Server(jpeg_body())
        p = Provider(
            code="LOCAL",
            url_template=f"http://127.0.0.1:{server.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
        )
        try:
            for make in (Downloader, DownloadProcess):
                with self.subTest(make.__name__):
                    got: queue.Queue = queue.Queue()
                    busy = [True]
                    d = make(
                        p, lambda k, st, b, got=got: got.put(k), max_in_flight=1, fallback=None
                    )
                    d.hold_above = lambda busy=busy: 0.0 if busy[0] else math.inf
                    try:
                        d.submit((15, 20, 20), 5.0)  # ahead of the aircraft
                        d.submit((15, 22, 22), 2.0)  # nearer: first of those held
                        time.sleep(0.5)
                        d.submit((15, 21, 21), -1.0)  # X-Plane shows it
                        self.assertEqual(got.get(timeout=10), (15, 21, 21))
                        d.submit((15, 20, 20), -0.5)  # read now: asked again, passes the held
                        self.assertEqual(got.get(timeout=10), (15, 20, 20))
                        with self.assertRaises(queue.Empty):  # the held one, put back twice
                            got.get(timeout=0.5)
                        busy[0] = False  # X-Plane's workers free again
                        self.assertEqual(got.get(timeout=10), (15, 22, 22))
                        with self.assertRaises(queue.Empty):  # the piece asked twice came once
                            got.get(timeout=0.5)
                        self.assertEqual(d.downloaded, 3)
                        self.assertFalse(d.failing())
                    finally:
                        d.close()
        finally:
            server.close()

    def test_an_unexpected_error_fails_its_piece_only(self):
        """An error that is not the network's (a source's address that cannot be made) fails that
        piece; the request it ran in goes on with the next pieces, where it died with it until
        2026-09-30, one of the 128 fewer each time."""
        import queue
        from unittest import mock

        from orthostudio.live import downloader as downloader_module
        from orthostudio.live.cache import IMAGE
        from orthostudio.live.downloader import FAILED, Downloader
        from orthostudio.live.providers import Provider

        body = jpeg_body()
        server = _Server(body)
        p = Provider(
            code="LOCAL",
            url_template=f"http://127.0.0.1:{server.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
        )
        real_url = downloader_module.tile_url

        def tile_url(provider, x, y, z, server_index):
            if (z, x, y) == (15, 7, 7):
                raise KeyError("a bug")
            return real_url(provider, x, y, z, server_index)

        got, logged = queue.Queue(), []
        with mock.patch.object(downloader_module, "tile_url", tile_url):
            d = Downloader(
                p,
                lambda k, st, b: got.put((k, st)),
                max_in_flight=1,
                backup=None,
                log=logged.append,
            )
            try:
                for i, k in enumerate([(15, 7, 7), (15, 8, 8), (15, 9, 9)]):
                    d.submit(k, float(i))
                answers = dict(got.get(timeout=20) for _ in range(3))
            finally:
                d.close()
                server.close()
        self.assertEqual(answers[(15, 7, 7)], FAILED)
        self.assertEqual(answers[(15, 8, 8)], IMAGE)  # the one request left went on
        self.assertEqual(answers[(15, 9, 9)], IMAGE)
        self.assertEqual(len(logged), 1)

    def test_a_failing_request_is_told_once(self):
        """Every request failing at once (on the user's Windows, 2026-10-04: curl could not open
        its certificates' file, error 77) is in the log in curl's words, once for each way it
        fails, and kept for the message that lets X-Plane go, until a piece comes."""
        import queue
        import socket

        from orthostudio.live.downloader import FAILED, Downloader
        from orthostudio.live.providers import Provider

        with socket.socket() as s:  # a port nothing listens on: every connection refused
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        p = Provider(
            code="LOCAL", url_template=f"http://127.0.0.1:{port}/{{zoom}}/{{x}}/{{y}}", max_zl=19
        )
        got, logged = queue.Queue(), []
        d = Downloader(
            p,
            lambda k, st, b: got.put((k, st)),
            max_in_flight=4,
            attempts=1,
            fallback=None,
            backup=None,
            log=logged.append,
        )
        try:
            keys = [(15, 30 + i, 30) for i in range(4)]
            for i, k in enumerate(keys):
                d.submit(k, float(i))
            answers = dict(got.get(timeout=20) for _ in keys)
        finally:
            d.close()
        self.assertEqual(answers, dict.fromkeys(keys, FAILED))
        told = [line for line in logged if "a request for a piece failed" in line]
        self.assertEqual(len(told), 1, logged)
        self.assertIn("curl: (7)", told[0])  # curl's own words: could not connect
        self.assertIn("curl: (7)", d.last_error)

    def test_the_session_names_the_bundle_osxp_ships(self):
        """The certificate bundle by OrthoStudio XP's own name of it (orthostudio/net/certs.py):
        on Windows, in Python's UTF-8 mode, curl could not open certifi's own name of it from a
        folder named « ... fenêtre ... », and every request failed (2026-10-04)."""
        import inspect

        from orthostudio.live.downloader import Downloader

        self.assertIn("verify=ca_bundle()", inspect.getsource(Downloader._new_session))

    def test_a_source_refusing_this_computer_is_said(self):
        """A server that answers every request 403, as Esri's edge (Akamai) answered a user's
        address on 2026-10-07: the source is named as refusing this computer, the log says so
        once, and an image from it again ends it."""
        import queue

        from orthostudio.live.cache import IMAGE
        from orthostudio.live.downloader import FAILED, REFUSED_IN_A_ROW, Downloader

        server = _EdgeServer(jpeg_body(), refuse=lambda key: True)
        got, logged = queue.Queue(), []
        d = Downloader(
            server.provider(),
            lambda k, st, b: got.put((k, st)),
            max_in_flight=8,
            attempts=1,
            fallback=None,
            backup=None,
            log=logged.append,
        )
        try:
            keys = [(15, 100 + i, 100) for i in range(REFUSED_IN_A_ROW + 8)]
            for i, k in enumerate(keys):
                d.submit(k, float(i))
            answers = dict(got.get(timeout=20) for _ in keys)
            self.assertEqual(answers, dict.fromkeys(keys, FAILED))
            self.assertEqual(d.refusing(), ["Local imagery"])
            told = [line for line in logged if "refuses this computer" in line]
            self.assertEqual(len(told), 1, logged)
            self.assertIn("Local imagery refuses this computer (HTTP 403, access denied)", told[0])
            server.refuse = lambda key: False  # the edge lets this computer in again
            d.submit((15, 200, 200), 0.0)
            self.assertEqual(got.get(timeout=20), ((15, 200, 200), IMAGE))
            self.assertEqual(d.refusing(), [])
        finally:
            d.close()
            server.close()

    def test_a_403_now_and_then_is_no_refusal(self):
        """A server that answers 403 for a piece it lacks, among its images, as one that keeps
        them in a store answering 403 for a missing file: nothing refuses this computer."""
        import queue

        from orthostudio.live.downloader import REFUSED_IN_A_ROW, Downloader

        server = _EdgeServer(jpeg_body(), refuse=lambda key: key[1] % 4 == 0)
        got, logged = queue.Queue(), []
        d = Downloader(
            server.provider(),
            lambda k, st, b: got.put(st),
            max_in_flight=8,
            attempts=1,
            fallback=None,
            backup=None,
            log=logged.append,
        )
        try:
            keys = [(15, 100 + i, 100) for i in range(2 * REFUSED_IN_A_ROW)]
            for i, k in enumerate(keys):
                d.submit(k, float(i))
            for _ in keys:
                got.get(timeout=20)
        finally:
            d.close()
            server.close()
        self.assertEqual(d.refusing(), [])
        self.assertFalse([line for line in logged if "refuses this computer" in line], logged)

    def test_a_piece_that_comes_clears_the_failure(self):
        import queue

        from orthostudio.live.cache import IMAGE
        from orthostudio.live.downloader import Downloader
        from orthostudio.live.providers import Provider

        server = _Server(jpeg_body())
        p = Provider(
            code="LOCAL",
            url_template=f"http://127.0.0.1:{server.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
        )
        got = queue.Queue()
        d = Downloader(p, lambda k, st, b: got.put(st), max_in_flight=1, fallback=None, backup=None)
        try:
            d.last_error = "RequestsError: curl: (28) timed out"  # an earlier request's
            d.submit((15, 40, 40), 0.0)
            self.assertEqual(got.get(timeout=20), IMAGE)
        finally:
            d.close()
            server.close()
        self.assertEqual(d.last_error, "")

    def test_a_stuck_piece_is_asked_again_elsewhere(self):
        import queue
        from unittest import mock

        from orthostudio.live import downloader
        from orthostudio.live.cache import IMAGE
        from orthostudio.live.providers import Provider

        body = jpeg_body()
        server = _Server(body)
        p = Provider(
            code="LOCAL",
            url_template=f"http://127.0.0.1:{server.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
        )
        got = queue.Queue()
        with mock.patch.object(downloader, "HEDGE_S", 0.5):
            d = downloader.Downloader(
                p, lambda k, st, b: got.put((time.time(), st)), max_in_flight=4, backup=None
            )
            try:
                t0 = time.time()
                d.submit((15, 4, 4), 0.0)
                t, st = got.get(timeout=20)
            finally:
                d.close()
                server.close()
        self.assertEqual(st, IMAGE)
        self.assertLess(t - t0, 3.0)  # not the 6 s of the stuck answer
        self.assertEqual(server.hits[(15, 4, 4)], 2)
        self.assertEqual((d.hedged, d.downloaded), (1, 1))

    def test_bing_beyond_a_country_source(self):
        """Outside a country's bounds, a piece is asked of the fallback only; one the country's
        source has no imagery for (404) is asked of the fallback next."""
        import queue

        from orthostudio.live.cache import IMAGE
        from orthostudio.live.downloader import Downloader
        from orthostudio.live.providers import Provider

        body = jpeg_body()
        country, world = _Server(body), _Server(body, missing=())
        corner = -180 + 8 / 2**15 * 360  # ZL15 tiles 0-7 from the grid's top left corner
        lat0 = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * 8 / 2**15))))
        inside = Provider(
            code="C",
            url_template=f"http://127.0.0.1:{country.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
            extent="Testland",
            extent_bounds=(-180.0, lat0, corner, 85.05),
        )
        elsewhere = Provider(
            code="W", url_template=f"http://127.0.0.1:{world.port}/{{zoom}}/{{x}}/{{y}}", max_zl=19
        )
        got = queue.Queue()
        d = Downloader(
            inside,
            lambda k, st, b: got.put((k, st)),
            max_in_flight=4,
            fallback=elsewhere,
            backup=None,
        )
        try:
            keys = [(15, 1, 1), (15, 5, 5), (15, 20, 20)]  # no imagery, inside, outside
            for i, k in enumerate(keys):
                d.submit(k, float(i))
            answers = dict(got.get(timeout=20) for _ in keys)
        finally:
            d.close()
            country.close()
            world.close()
        self.assertEqual(answers, dict.fromkeys(keys, IMAGE))
        self.assertEqual(set(country.hits), {(15, 1, 1), (15, 5, 5)})
        self.assertEqual(set(world.hits), {(15, 1, 1), (15, 20, 20)})

    def test_a_server_with_a_ceiling_is_asked_no_faster(self):
        import queue

        from orthostudio.live.downloader import Downloader
        from orthostudio.live.providers import Provider

        server = _Server(jpeg_body())
        p = Provider(
            code="SLOW",
            url_template=f"http://127.0.0.1:{server.port}/{{zoom}}/{{x}}/{{y}}",
            max_zl=19,
            server_req_per_s=20,
        )
        got = queue.Queue()
        d = Downloader(p, lambda k, st, b: got.put(k), max_in_flight=8, fallback=None, backup=None)
        try:
            t0 = time.time()
            for i in range(10):
                d.submit((15, 10 + i, 10), float(i))
            for _ in range(10):
                got.get(timeout=20)
            took = time.time() - t0
        finally:
            d.close()
            server.close()
        self.assertGreater(took, 0.4)  # 10 requests at 20 a second: 9 gaps of 50 ms at least


if __name__ == "__main__":
    unittest.main()
