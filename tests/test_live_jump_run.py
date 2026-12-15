# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A jump through the gate, as the plugin lives it (orthostudio.live.streamer.run): the window's
jump answers the plugin's next ASK with LIVE1 JUMP, its HOLD at the destination waits as a start's
until everything there is built, then GO, or STAY where the ground there is too high; refused at
once where that ground is known, low, on the ground or with a plugin that cannot jump, the ASK
getting its usual answer."""

from __future__ import annotations

import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from live_helpers import NAMES, FakeDownloader, Image, make_source, set_up
from orthostudio.live import streamer as streamer_module
from orthostudio.live.cache import ChunkCache
from orthostudio.live.gate import Gate, jump_state
from orthostudio.live.geo import parse_texture_name
from orthostudio.live.region import Zooms
from orthostudio.live.route import KM_PER_DEG
from orthostudio.live.streamer import Streamer, run

CAN = b"LIVE1 ASK max=16 n=60 jump=1 air=1 paused=0 replay=0 net=0"
FL350_M = 35_000 / 3.28084


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Cruise:
    """X-Plane's UDP side: the aircraft at ``position``, ``alt_m`` high, 230 m/s due north;
    silent while ``held`` (the plugin holding X-Plane's main thread)."""

    held = False

    def __init__(self, position, alt_m=FL350_M):
        self.commands = []
        self.position, self.alt_m = position, alt_m

    def subscribe(self):
        pass

    def command(self, name):
        self.commands.append(name)

    def receive(self, timeout):
        time.sleep(min(timeout, 0.02))
        if self.held:
            return None
        lat, lon = self.position
        return {0: lat, 1: lon, 2: self.alt_m, 3: 230.0, 4: 0.0}  # DATAREFS' first five


class EveryPiece:
    """Every photo piece is a slow one (FakeDownloader.slow): it comes once released."""

    def __contains__(self, key):
        return True


class Once:
    """The window's jump, handed to run() once it is asked."""

    def __init__(self):
        self.wanted = None
        self.lock = threading.Lock()

    def ask(self, kind, value):
        with self.lock:
            self.wanted = (kind, value)

    def __call__(self):
        with self.lock:
            wanted, self.wanted = self.wanted, None
        return wanted


class JumpStateTest(unittest.TestCase):
    def test_what_the_plugin_says_it_sees(self):
        self.assertIsNone(jump_state("max=16 n=60"))  # a plugin that cannot jump
        self.assertEqual(
            jump_state("max=16 n=60 jump=1 air=1 paused=0 replay=1 net=0"),
            {
                "air": True,
                "paused": False,
                "replay": True,
                "net": False,
                "dirto": None,
                "want": None,
            },
        )
        # what came of the last jump's DIRECT TO in the FMS
        self.assertEqual(jump_state("jump=1 air=1 dirto=ok")["dirto"], "ok")
        # a jump clicked in X-Plane's Plugins menu, as Live's window asks it
        self.assertEqual(jump_state("jump=1 air=1 want=tod")["want"], ("tod", None))
        self.assertEqual(jump_state("jump=1 air=1 want=minutes:30")["want"], ("minutes", "30"))
        self.assertIsNone(jump_state("jump=1 air=1 want=warp:4")["want"])  # no such jump


@unittest.skipIf(Image is None, "needs numpy, Pillow and ispc_texcomp")
class JumpRun(unittest.TestCase):
    """A stream in cruise, its plugin played by the test; the photos come at once, or once
    ``photos`` is set where ``photos_held``."""

    photos_held = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        pack = root / "stream_pack"
        source = make_source(root, tile=(45, 6), textures=NAMES)
        set_up(source, pack, log=lambda _: None, zooms=Zooms(16, 18))
        self.cache = ChunkCache(root / "c.sqlite")
        self.port = free_port()
        self.gate = Gate(root / "X-Plane 12", lambda icao: None, port=self.port)
        self.to = parse_texture_name(f"{NAMES[0]}.dds").center
        self.hold = f"LIVE1 HOLD {self.to[0]:.6f} {self.to[1]:.6f} jump day=300 utc=36000".encode()
        self.xp = Cruise((self.to[0] - 0.4, self.to[1]))  # in flight, 45 km south of it
        self.log = []
        self.photos = threading.Event()
        if not self.photos_held:
            self.photos.set()

        def downloader(on_piece):
            fake = FakeDownloader(on_piece, released=self.photos)
            fake.slow = EveryPiece()
            return fake

        self.streamer = Streamer(
            pack, self.cache, downloader, workers=2, xplane=self.xp, log=self.log.append
        )
        self.stop = threading.Event()
        self.jump = Once()
        self.seasons = []  # each start's season asked: (lat, day)
        patch = mock.patch.object(streamer_module, "PLAN_EVERY_S", 0.2)
        patch.start()
        self.addCleanup(patch.stop)
        self.thread = threading.Thread(
            target=run,
            daemon=True,
            kwargs=dict(
                streamer=self.streamer,
                xp=self.xp,
                gate=self.gate,
                should_stop=self.stop.is_set,
                log=self.log.append,
                jump=self.jump,
                season_for=lambda lat, day=None: self.seasons.append((lat, day)) or ("winter", ""),
            ),
        )
        self.thread.start()

    def tearDown(self):
        self.photos.set()
        self.stop.set()
        self.thread.join(30)
        self.gate.close()
        self.cache.close()
        self.tmp.cleanup()

    def say(self, p, line: bytes) -> str:
        """Live's answer to ``line``, past its word on X-Plane's menu that comes with each answer
        to an ASK (``LIVE1 MENU minutes``)."""
        end = time.time() + 30
        p.send(line)
        while True:
            try:
                said = p.recv(200).decode()
            except TimeoutError:
                self.assertLess(time.time(), end, f"no answer to {line!r}")
                p.send(line)
                continue
            if not said.startswith("LIVE1 MENU"):
                return said

    def ordered(self, p, ask: bytes = CAN) -> str:
        """The answer to the plugin's ASKs once the jump is asked: its JUMP, or its usual one."""
        time.sleep(0.3)  # the stream sees the aircraft flying
        south_km = (self.to[0] - self.xp.position[0]) * KM_PER_DEG  # flying due north onto it
        self.jump.ask("minutes", south_km / (230.0 * 60.0 / 1000.0))
        time.sleep(0.3)
        return self.say(p, ask)

    def hold_until(self, p, prefix: str) -> str:
        end = time.time() + 60
        while True:
            said = self.say(p, self.hold)
            if said.startswith(prefix):
                return said
            self.assertTrue(said.startswith("LIVE1 WAIT"), said)
            self.assertLess(time.time(), end, said)
            time.sleep(0.1)


class JumpRunTest(JumpRun):
    def test_a_jump_holds_as_a_start_then_goes(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            said = self.ordered(p)
            self.assertEqual(said, f"LIVE1 JUMP {self.to[0]:.6f} {self.to[1]:.6f} 0.0")
            self.assertEqual(self.streamer.jump["state"], "holding")
            self.assertTrue(self.streamer.jumping)
            # its squares wait for their masks
            self.assertGreater(self.streamer.masks_until, time.time())
            self.hold_until(p, "LIVE1 GO")
            self.assertEqual(self.streamer.jump["state"], "done")
            self.assertEqual(set(self.streamer.built.values()), {0})  # as a start: 4096 px
            self.say(p, CAN + b" dirto=ok")  # the plugin's word on its DIRECT TO
            self.assertEqual(self.streamer.jump["fms"], "ok")
        self.assertEqual(self.seasons, [])  # the flight's season kept: its HOLD's date unread

    def test_a_jump_waits_for_its_squares_without_internet(self):
        """A jump waits for its squares even when no photo arrives."""
        shown = dict(left=5, building=0, night=0, progress=0.0, squares=3)
        shown.update(ready=False, stalled=True)
        counted = mock.patch.object(streamer_module, "start_count", lambda *a, **k: dict(shown))
        with counted, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            self.assertTrue(self.ordered(p).startswith("LIVE1 JUMP"))
            for _ in range(5):
                self.assertTrue(self.say(p, self.hold).startswith("LIVE1 WAIT"))
                time.sleep(0.1)
            shown["squares"] = 0
            self.hold_until(p, "LIVE1 GO")

    def test_x_plane_s_plugins_menu(self):
        """X-Plane's Plugins menu: with each answer Live says which jumps can be made (no plan:
        the minutes, no top of descent); one clicked there (want=) is made as the window's."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            time.sleep(0.3)  # the stream sees the aircraft flying
            self.say(p, CAN)
            self.assertEqual(p.recv(200), b"LIVE1 MENU minutes")  # with its answer
            minutes = 0.4 * KM_PER_DEG / (230.0 * 60.0 / 1000.0)  # onto the texture, due north
            said = self.say(p, CAN + f" want=minutes:{minutes}".encode())
            self.assertEqual(said, f"LIVE1 JUMP {self.to[0]:.6f} {self.to[1]:.6f} 0.0")
            self.assertEqual(self.streamer.jump["state"], "holding")

    def test_one_jump_at_a_time(self):
        """A jump asked while one is held for: not made, the first one's hold kept."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            self.assertTrue(self.ordered(p).startswith("LIVE1 JUMP"))
            self.jump.ask("minutes", 1.0)
            time.sleep(0.3)
            self.assertFalse(self.say(p, CAN).startswith("LIVE1 JUMP"))
            self.assertEqual(self.streamer.jump["state"], "holding")
            self.assertTrue(any("asked while one is under way" in line for line in self.log))

    def test_the_destination_s_ground_known_at_once_refuses_at_once(self):
        """Its heights on the disk (a region of Live's mesh, a square made before): the jump is
        refused at the click, nothing held, nothing built."""
        high = np.full((20, 20), 11_000.0)  # metres: above FL350
        self.streamer.ground.read = lambda square: high
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            self.assertTrue(self.ordered(p).startswith("LIVE1 NONE"))
            self.assertEqual(self.streamer.jump["code"], "ground")
            self.assertEqual(self.streamer.jump["ground_ft"], 36089)

    def test_the_destination_s_ground_known_once_built_keeps_the_aircraft(self):
        """Its heights known only once the hold made its squares (X-Plane's mesh, made in flight):
        STAY, X-Plane let go without the move; each later hold gets STAY again, should that answer
        be lost, never a start's GO there."""
        high = np.full((20, 20), 11_000.0)
        self.streamer.ground.read = lambda square: (
            high if self.streamer.jump.get("state") == "holding" else None
        )
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            self.assertTrue(self.ordered(p).startswith("LIVE1 JUMP"))
            self.assertEqual(self.hold_until(p, "LIVE1 STAY"), "LIVE1 STAY ground")
            self.assertEqual(self.streamer.jump["code"], "ground")
            time.sleep(0.5)
            for _ in range(3):
                self.assertEqual(self.say(p, self.hold), "LIVE1 STAY ground")

    def test_refused_low_or_by_a_plugin_that_cannot_jump(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            self.xp.alt_m = 2000.0
            self.assertTrue(self.ordered(p).startswith("LIVE1 NONE"))
            self.assertEqual(self.streamer.jump, {"state": "refused", "code": "low"})
            self.assertEqual(self.streamer.jump_can, {"ok": False, "why": "low"})
            self.xp.alt_m = FL350_M
            self.assertTrue(self.ordered(p, b"LIVE1 ASK max=16 n=60").startswith("LIVE1 NONE"))
            self.assertEqual(self.streamer.jump, {"state": "refused", "code": "plugin"})
            self.assertIsNone(self.streamer.jump_can)


class SilentHoldTest(JumpRun):
    photos_held = True

    def test_a_short_jump_waits_for_x_plane_moved(self):
        """A jump 5.6 km on, its photos still coming: neither the positions X-Plane sends until
        the plugin's next second nor the last one before the plugin holds it (fresh for 2 s),
        both near the destination, count as X-Plane there; the jump waits, then goes."""
        self.xp.position = (self.to[0] - 0.05, self.to[1])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(2)
            self.assertTrue(self.ordered(p).startswith("LIVE1 JUMP"))
            time.sleep(1.0)  # X-Plane flies on near it until the plugin's next second
            self.xp.held = True  # then the plugin holds it: its packets stop
            self.assertTrue(self.say(p, self.hold).startswith("LIVE1 WAIT"))
            time.sleep(0.8)  # the stream's plans, within 2 s of the last packet
            self.assertTrue(self.say(p, self.hold).startswith("LIVE1 WAIT"))
            self.assertEqual(self.streamer.jump["state"], "holding")
            self.photos.set()
            self.hold_until(p, "LIVE1 GO")
            self.assertEqual(self.streamer.jump["state"], "done")
