# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Night textures as drawn, and the work that makes them."""

import unittest
from unittest import mock

import numpy as np

from live_helpers import decode_bc1, lights_of, set_up, texture_at
from orthostudio.live import meshstore, names, night, nightwork

_everywhere = [
    mock.patch.object(module, "may_hold_light", return_value=True) for module in (names, nightwork)
]


def setUpModule():
    """The tests' textures may hold a light wherever they lie in the world."""
    for patch in _everywhere:
        patch.start()


def tearDownModule():
    for patch in _everywhere:
        patch.stop()


def grid_of_streets(
    lat: float, lon: float, span: float = 0.02, step: float = 0.002, rural=False, kind="residential"
):
    """A town of straight streets round a point."""
    out = []
    for k in np.arange(-span, span + 1e-9, step):
        xs = np.linspace(lon - span, lon + span, 40)
        out.append(night.Road(kind, rural, xs, np.full_like(xs, lat + k)))
        ys = np.linspace(lat - span, lat + span, 40)
        out.append(night.Road(kind, rural, np.full_like(ys, lon + k), ys))
    return out


class DrawTest(unittest.TestCase):
    lat, lon = 43.70, 7.25

    def test_the_same_roads_give_the_same_image(self):
        x0, y0 = texture_at(self.lat, self.lon)
        roads = grid_of_streets(self.lat, self.lon)
        a = lights_of(roads, None, x0, y0, 16, 256, seed=night.seed_of(x0, y0))
        b = lights_of(roads, None, x0, y0, 16, 256, seed=night.seed_of(x0, y0))
        np.testing.assert_array_equal(a, b)
        self.assertGreater(a.mean(), 0.0)

    def test_a_texture_with_nothing_to_light_is_not_drawn(self):
        x0, y0 = texture_at(self.lat, self.lon)
        far = grid_of_streets(self.lat + 1.0, self.lon + 1.0)
        self.assertIsNone(night.draw(far, None, x0, y0, 16, 512))

    def test_zl18_has_the_light_of_zl16_where_they_overlap(self):
        roads = grid_of_streets(self.lat, self.lon, span=0.05)
        x16, y16 = texture_at(self.lat, self.lon, 16)
        x18, y18 = texture_at(self.lat, self.lon, 18)
        z16 = lights_of(roads, None, x16, y16, 16, 1024)
        z18 = lights_of(roads, None, x18, y18, 18, 1024)
        # the ZL18 texture's square inside the ZL16 one: 4 x 4 of its 16 x 16 tiles
        cx, cy = (x18 // 4 - x16) * 64, (y18 // 4 - y16) * 64
        inner = z16[cy : cy + 256, cx : cx + 256]
        self.assertAlmostEqual(z18.mean() / inner.mean(), 1.0, delta=0.2)

    def test_a_rural_road_is_dimmer(self):
        x0, y0 = texture_at(self.lat, self.lon)
        town = lights_of(grid_of_streets(self.lat, self.lon), None, x0, y0, 16, 256)
        fields = lights_of(grid_of_streets(self.lat, self.lon, rural=True), None, x0, y0, 16, 256)
        self.assertLess(fields.mean(), town.mean() * 0.6)

    def test_only_a_town_is_lit_in_the_dark(self):
        """Without light around, a village keeps some lamps and a country road has none."""
        x0, y0 = texture_at(self.lat, self.lon)
        bright = night.Density(np.full((10, 10), 255, np.uint8), 7.0, 44.0, 0.1)
        dark = night.Density(np.zeros((10, 10), np.uint8), 7.0, 44.0, 0.1)

        def light(density, **road):
            roads = grid_of_streets(self.lat, self.lon, **road)
            return lights_of(roads, density, x0, y0, 16, 256).mean()

        self.assertGreater(light(dark), light(bright) * 0.05)
        self.assertLess(light(dark), light(bright) * 0.5)
        for road in ({"rural": True}, {"kind": "motorway"}, {"kind": "motorway_link"}):
            with self.subTest(**road):
                self.assertEqual(light(dark, **road), 0.0)
                self.assertGreater(light(bright, **road), 0.0)

    def test_a_village_keeps_its_lamps_and_its_lines(self):
        x0, y0 = texture_at(self.lat, self.lon)
        dark = night.Density(np.zeros((10, 10), np.uint8), 7.0, 44.0, 0.1)
        roads = grid_of_streets(self.lat, self.lon)
        lines, lamps, _ = night.WEIGHTS
        for weights in ((lines, 0.0, 0.0), (0.0, lamps, 0.0)):
            with self.subTest(weights=weights), mock.patch.object(night, "WEIGHTS", weights):
                self.assertGreater(lights_of(roads, dark, x0, y0, 16, 256).mean(), 0.0)

    def test_villages_are_not_all_lit_the_same(self):
        x0, y0 = texture_at(self.lat, self.lon)
        dark = night.Density(np.zeros((10, 10), np.uint8), 7.0, 44.0, 0.1)
        roads = grid_of_streets(self.lat, self.lon)
        lit = []
        for value in (0.0, 1.0):
            with mock.patch.object(
                night, "village_at", lambda lon, lat, v=value: np.full(lon.shape, v)
            ):
                lit.append(lights_of(roads, dark, x0, y0, 16, 256).mean())
        self.assertGreater(lit[1], lit[0] * 1.5)

    def test_the_least_share_changes_nothing_in_a_city(self):
        x0, y0 = texture_at(self.lat, self.lon)
        roads = grid_of_streets(self.lat, self.lon)
        level = round(255 * night.LIT_FULL) + 1
        city = night.Density(np.full((10, 10), level, np.uint8), 7.0, 44.0, 0.1)
        lit = lights_of(roads, city, x0, y0, 16, 256)
        with mock.patch.object(night, "LIT_SHARE_MIN", (0.0, 0.0)):
            np.testing.assert_allclose(lights_of(roads, city, x0, y0, 16, 256), lit, atol=1e-6)


class VillagesTest(unittest.TestCase):
    def test_the_same_at_the_same_place(self):
        lon, lat = np.array([9.55, -1.5, 175.0]), np.array([49.72, 46.8, -40.3])
        np.testing.assert_allclose(night.village_at(lon, lat), [0.4216, 0.2107, 0.4005], atol=1e-4)

    def test_no_edge(self):
        lon = np.append(np.linspace(170.0, 180.0, 5000), np.linspace(-180.0, -170.0, 5000))
        values = night.village_at(lon, np.full(len(lon), -17.0))
        self.assertLess(np.abs(np.diff(values)).max(), 0.1)


class DensityTest(unittest.TestCase):
    def test_between_the_cells(self):
        d = night.Density(np.array([[0, 255], [0, 255]], np.uint8), 7.0, 44.0, 0.5)
        # cell centres at 7.25 and 7.75: halfway between them, half
        self.assertAlmostEqual(float(d.at(np.array([7.5]), np.array([43.5]))[0]), 0.5, places=3)
        self.assertAlmostEqual(float(d.at(np.array([7.25]), np.array([43.75]))[0]), 0.0, places=3)


def shown(rgb: np.ndarray) -> np.ndarray:
    """The light a screen gives for stored sRGB values (the standard's own curve)."""
    c = rgb / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


class LevelsTest(unittest.TestCase):
    def test_black_between_the_lights(self):
        """No photo under them, and no faint glow BC1 would turn purple or green (LSGG,
        2026-11-10)."""
        lights = np.zeros((4, 4, 3), np.float32)
        lights[0, 0] = 0.8  # a lamp
        lights[1, 1] = 2 / 255  # the faint edge of a glow
        rgb = night.night_rgb(lights, gain=1.0)
        self.assertEqual(int(rgb[0, 0, 0]), 204)
        self.assertEqual(int(rgb[1, 1].max()), 0)
        self.assertEqual(int(rgb[2:, 2:].max()), 0)

    def test_smaller_levels_keep_the_light_the_screen_shows(self):
        """Each smaller level is as bright on the screen as the top one, for bright and faint
        lamps."""
        for lamp in (200, 90):
            rgb = np.zeros((64, 64, 3), np.uint8)
            rgb[::4, ::4] = lamp
            levels = night.lit_levels(rgb)
            self.assertEqual([lv.shape[0] for lv in levels], [64, 32, 16, 8, 4, 2, 1])
            light = [float(shown(lv).mean()) for lv in levels]
            for smaller in light[1:]:
                self.assertAlmostEqual(smaller / light[0], 1.0, delta=0.04, msg=str(lamp))
        black = night.lit_levels(np.zeros((64, 64, 3), np.uint8))
        self.assertEqual([lv.shape for lv in black], [lv.shape for lv in levels])
        self.assertFalse(any(lv.any() for lv in black))

    def test_the_table_back_to_stored_values_is_the_curve_s(self):
        light = np.linspace(0, 1.5, 1 << 18, dtype=np.float32).reshape(512, 512)
        off = night._to_srgb(light) != night.from_linear(light, "srgb")
        self.assertLess(off.mean(), 1e-4)
        codes = np.arange(256, dtype=np.uint8)
        self.assertTrue(np.array_equal(night._to_srgb(night.to_linear_lut("srgb")[codes]), codes))

    def test_a_strength_keeps_the_same_share_of_every_light(self):
        """Soft and normal show the share of the light Build's terrain files ask for, whether a
        light is bright or faint."""
        from orthostudio.textures.ter import LUMINANCE

        lights = np.linspace(0.3, 1.0, 48, dtype=np.float32).reshape(4, 4, 3)
        full = shown(night.night_rgb(lights.copy(), 1.0))
        for name, gain in night.LIGHTS.items():
            share = shown(night.night_rgb(lights.copy(), gain)) / full
            expected = LUMINANCE[name] / LUMINANCE["strong"]
            self.assertLess(float(np.abs(share / expected - 1).max()), 0.06, name)


if __name__ == "__main__":
    unittest.main()


# --- in the pack: the night lines of the terrain files, the black names, taken away with a square

TER_LAND = (
    b"A\n800\nTERRAIN\n\nLOAD_CENTER 36.99378 -93.15308 1953 4096\n"
    b"BASE_TEX_NOWRAP ../textures/102032_63232_BI18.dds\n"
    b"DECAL_LIB lib/g10/decals/maquify_2_green_key.dcl\nNO_ALPHA\n"
)


class TerrainLineTest(unittest.TestCase):
    def test_the_night_texture_right_after_the_photo_and_gone_again(self):
        from orthostudio.live.names import with_night

        lit = with_night(TER_LAND, "102032_63232_BI18_LIT.dds")
        self.assertIn(
            b"BASE_TEX_NOWRAP ../textures/102032_63232_BI18.dds\n"
            b"LIT_TEX_NOWRAP ../textures_night/102032_63232_BI18_LIT.dds\n",
            lit,
        )
        self.assertEqual(with_night(lit, "102032_63232_BI18_LIT.dds"), lit)  # once only
        self.assertEqual(with_night(lit, None), TER_LAND)


class PackTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        from live_helpers import make_source

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.row = tuple(f"23296_{33152 + 16 * k}_BI16" for k in range(12))
        self.pack = root / "pack"
        set_up(make_source(root, tile=(46, 2), textures=self.row), self.pack, log=lambda _: None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_square_made_with_the_night_lights_and_taken_away(self):
        import os

        from live_helpers import live_names
        from orthostudio.live.region import NIGHT_FOLDER, NIGHT_NEUTRAL

        names = live_names(self.pack, night=True)
        names.make((46, 2))
        night = self.pack / NIGHT_FOLDER
        for name in self.row[:11]:
            lit = night / f"{name}_LIT.dds"
            self.assertTrue(os.path.samefile(lit, self.pack / NIGHT_NEUTRAL))
            land = (self.pack / "terrain" / f"{name}.ter").read_bytes()
            self.assertIn(f"LIT_TEX_NOWRAP ../{NIGHT_FOLDER}/{name}_LIT.dds".encode(), land)
            water = (self.pack / "terrain" / f"{name}_water_overlay.ter").read_bytes()
            self.assertNotIn(b"LIT_TEX", water)
        built = night / f"{self.row[0]}_LIT.dds"
        built.unlink()
        built.write_bytes(b"a night texture built")
        names.done.add((46, 2))
        names.take_away((46, 2))
        self.assertTrue(built.exists())  # built: kept, as a day texture built is
        self.assertFalse((night / f"{self.row[1]}_LIT.dds").exists())

    def test_without_the_night_lights_no_line_and_no_name(self):
        from live_helpers import live_names
        from orthostudio.live.region import NIGHT_FOLDER

        live_names(self.pack).make((46, 2))
        land = (self.pack / "terrain" / f"{self.row[0]}.ter").read_bytes()
        self.assertNotIn(b"LIT_TEX", land)
        self.assertFalse((self.pack / NIGHT_FOLDER).exists())

    def test_turning_them_on_makes_the_terrain_files_again_but_not_under_x_plane(self):
        from live_helpers import live_names
        from orthostudio.live.region import set_night

        live_names(self.pack).make((46, 2))
        said: list[str] = []
        set_night(self.pack, True, log=said.append, xplane_running=lambda: True)
        self.assertTrue(any((self.pack / "terrain").iterdir()))  # X-Plane may read them
        set_night(self.pack, True, log=said.append)
        self.assertEqual(list((self.pack / "terrain").iterdir()), [])
        self.assertIn("night lights on", said[-1])
        set_night(self.pack, True, log=said.append)  # recorded: nothing more
        self.assertEqual(len(said), 2)

    def test_the_terrain_files_follow_the_pack_s_record_not_the_settings(self):
        """Turned off while X-Plane ran, then on again: the squares flown meanwhile were made with
        no night line, and the record, on all along, never made them again (the review of
        2026-11-11)."""
        from live_helpers import live_names
        from orthostudio.live.cache import ChunkCache
        from orthostudio.live.region import night_on, set_night
        from orthostudio.live.streamer import Streamer

        set_night(self.pack, True, log=lambda _: None)
        live_names(self.pack, night=True).make((46, 2))  # flown at night
        set_night(self.pack, False, log=lambda _: None, xplane_running=lambda: True)  # "No"
        self.assertTrue(night_on(self.pack))  # its terrain files made already name them
        cache = ChunkCache(self.pack.parent / "c.sqlite")
        try:
            s = Streamer(self.pack, cache, lambda on_piece: None, log=lambda _: None)
            self.assertIsNone(s.night)  # no night texture made
            self.assertTrue(s.names.night)  # the files name them as the others do
        finally:
            cache.close()

    # --- the land names its night texture near night alone (the Shadow, 2026-12-11)

    def lands(self) -> list[bool]:
        """Whether each land .ter of the square names its night texture."""
        return [
            b"LIT_TEX" in (self.pack / f"terrain/{name}.ter").read_bytes() for name in self.row[:11]
        ]

    def turn(self, names, near: bool) -> None:
        """The night turned near or away, read by the squares' thread."""
        names.named_now = lambda: near
        with names._cond:
            names._named_turned()

    def test_a_land_with_nothing_to_light_names_no_night(self):
        """A file an older Live wrote loses the name too, once its square is made again."""
        from live_helpers import live_names
        from orthostudio.live.region import NIGHT_FOLDER

        live_names(self.pack, night=True).make((46, 2))
        self.assertEqual(self.lands(), [True] * 11)
        dark = {f"{name}.dds" for name in self.row[3:]}
        with mock.patch.object(names, "may_hold_light", side_effect=lambda name: name not in dark):
            live_names(self.pack, night=True).make((46, 2))
            self.assertEqual(self.lands(), [True] * 3 + [False] * 8)
            for file in [*(self.pack / "terrain").iterdir(), *(self.pack / NIGHT_FOLDER).iterdir()]:
                file.unlink()
            live_names(self.pack, night=True).make((46, 2))
            self.assertEqual(self.lands(), [True] * 3 + [False] * 8)
        made = {file.name for file in (self.pack / NIGHT_FOLDER).iterdir()}
        self.assertEqual(made, {f"{name}_LIT.dds" for name in self.row[:3]})

    def test_by_day_the_night_read_between_two_squares_and_none_named(self):
        """A batch may take minutes: the turn is read before each square, made as now; by day a
        square made names no night texture and makes no black name."""
        from live_helpers import live_names
        from orthostudio.live.region import NIGHT_FOLDER

        names = live_names(self.pack, night=True)  # named while X-Plane's time is not known
        names.named_now = lambda: False  # day, read once made known
        names.want({(46, 2)}, set())
        names._make_batch([(46, 2)])
        self.assertEqual((names.named, self.lands()), (False, [False] * 11))
        self.assertEqual(list((self.pack / NIGHT_FOLDER).iterdir()), [])

    def test_night_near_or_away_the_squares_made_are_made_again_as_now(self):
        """Made by day, the night coming: a start waits for them until the squares' thread reads
        it (the review of 2026-12-11: the start's count read the plugin's time first); then made
        again, their land names its night, its black name made first, never a file naming a
        texture not there; the day back, none, the black name kept (X-Plane may have read the
        .ter naming it) and dropped with its square."""
        from live_helpers import live_names
        from orthostudio.live.region import NIGHT_FOLDER

        names = live_names(self.pack, night=True)
        self.turn(names, near=False)
        names.make((46, 2))
        names.done.add((46, 2))
        names.named_now = lambda: True  # turned, not read by the squares' thread yet
        self.assertEqual(names.waiting({(46, 2)}), {(46, 2)})
        self.assertFalse(names.wait_ready({(46, 2)}, 0))
        with names._cond:
            names._named_turned()
        self.assertEqual(((46, 2) in names.present, (46, 2) in names.done), (True, False))
        names.make((46, 2))  # made again, as the thread does
        names.done.add((46, 2))
        self.assertEqual(self.lands(), [True] * 11)
        self.assertEqual(self.dangling(), [])
        self.assertEqual(names.waiting({(46, 2)}), set())
        self.turn(names, near=False)
        names.make((46, 2))
        self.assertEqual(self.lands(), [False] * 11)
        night = self.pack / NIGHT_FOLDER
        self.assertTrue((night / f"{self.row[0]}_LIT.dds").exists())  # kept until it goes
        names.take_away((46, 2))
        self.assertEqual(list(night.iterdir()), [])

    def test_a_source_s_own_night_line_never_names_a_night_not_there(self):
        """A region's .ter naming a night of its own, which Live's pack has not: laid as the
        pack's night says, by day none, and none where its black name is refused (the review of
        2026-12-11)."""
        from live_helpers import live_names
        from orthostudio.live.region import sources_of_pack

        ter = f"terrain/{self.row[0]}.ter"
        src = sources_of_pack(self.pack)[0] / ter
        src.write_bytes(
            src.read_bytes().replace(
                b"NO_ALPHA", b"LIT_TEX_NOWRAP ../textures_night/theirs_LIT.dds\nNO_ALPHA"
            )
        )
        names = live_names(self.pack, night=True)
        self.turn(names, near=False)
        names.make((46, 2))
        self.assertNotIn(b"LIT_TEX", (self.pack / ter).read_bytes())
        (self.pack / ter).unlink()
        self.turn(names, near=True)
        with self.flaky_night(99):
            names.make((46, 2))
        self.assertNotIn(b"LIT_TEX", (self.pack / ter).read_bytes())
        self.assertEqual(self.dangling(), [])

    def test_a_pack_without_night_reads_no_terrain_file_again(self):
        """A pack whose files name no night (its record off), a square there made again opens
        none of its land .ter files: only whether they are there is asked, as before."""
        from unittest import mock

        from live_helpers import live_names
        from orthostudio.live import names as names_module

        live_names(self.pack).make((46, 2))
        with mock.patch.object(names_module, "_lay_night") as laid:
            live_names(self.pack).make((46, 2))
        laid.assert_not_called()

    # --- never a land .ter naming a night texture that is not there (discussion 37)

    def dangling(self) -> list[str]:
        """The land .ter files naming a night texture that is not there, their photo there."""
        import os

        out = []
        for ter in sorted((self.pack / "terrain").glob("*.ter")):
            for line in ter.read_bytes().split(b"\n"):
                if line.startswith(b"LIT_TEX"):
                    lit = ter.parent / line.split()[-1].decode()
                    day = self.pack / "textures" / ter.name.replace(".ter", ".dds")
                    if not os.path.lexists(lit) and os.path.lexists(day):
                        out.append(ter.name)
        return out

    def flaky_night(self, times: int):
        """The black night names failing ``times`` times as not found, then made."""
        from unittest import mock

        from orthostudio.live.names import NeutralPool, NightPool

        real, left = NeutralPool.link, [times]

        def link(pool, top, dst):
            if isinstance(pool, NightPool) and left[0] > 0:
                left[0] -= 1
                raise FileNotFoundError(2, "simulated", str(dst))
            return real(pool, top, dst)

        return mock.patch.object(NeutralPool, "link", link)

    def test_a_night_name_not_found_is_said_and_never_named(self):
        """Its black name failing as not found was passed over in silence: the .ter named it all
        the same, the square counted made, and X-Plane could not load it. Refused (Windows), it
        was said, but named all the same. Now the land names none, the square is made, and the
        log says it: counted a square's error, it held the start up to a minute for its lights."""
        from live_helpers import live_names

        logged: list[str] = []
        names = live_names(self.pack, night=True, log=logged.append)
        with self.flaky_night(4):
            names.make((46, 2))
        self.assertEqual(self.dangling(), [])
        lands = [(self.pack / f"terrain/{t}.ter").read_bytes() for t in self.row[:11]]
        self.assertEqual(sum(b"LIT_TEX" in land for land in lands), 7)  # the others name none
        self.assertEqual(sum("has no lights at night" in line for line in logged), 1)

    def test_a_ter_naming_a_night_that_cannot_be_named_is_written_without_it(self):
        """A land .ter there naming its night, the night gone and its black name refused: the
        .ter is written again naming none, the rest of it kept, X-Plane never left a file naming
        a texture that is not there."""
        from live_helpers import live_names
        from orthostudio.live.region import NIGHT_FOLDER

        live_names(self.pack, night=True).make((46, 2))
        ter = self.pack / f"terrain/{self.row[0]}.ter"
        before = ter.read_bytes()
        (self.pack / NIGHT_FOLDER / f"{self.row[0]}_LIT.dds").unlink()
        with self.flaky_night(1):
            live_names(self.pack, night=True).make((46, 2))  # the next start, the square there
        self.assertEqual(self.dangling(), [])
        after = ter.read_bytes()
        night_lines = (b"LIT_TEX", b"LUMINANCE ")
        kept = [x for x in before.split(b"\n") if not x.startswith(night_lines)]
        self.assertEqual(after, b"\n".join(kept))

    def test_a_night_missing_under_its_ter_comes_back_at_the_next_start(self):
        """A land .ter naming a night not there (an older Live's, discussion 37): its square made
        again at the next start, its .ter there, gets its black name back."""
        from live_helpers import live_names
        from orthostudio.live.region import NIGHT_FOLDER

        live_names(self.pack, night=True).make((46, 2))
        (self.pack / NIGHT_FOLDER / f"{self.row[0]}_LIT.dds").unlink()
        self.assertEqual(self.dangling(), [f"{self.row[0]}.ter"])
        names = live_names(self.pack, night=True)  # the next start, the square there
        names.make((46, 2))
        self.assertEqual(self.dangling(), [])

    def test_a_ter_x_plane_holds_keeps_its_night(self):
        """Windows refusing to delete a land .ter X-Plane holds, its black night went all the
        same, and the aircraft back, the .ter named a deleted file."""
        import os
        from unittest import mock

        from live_helpers import live_names
        from orthostudio.live.names import SquareError

        names = live_names(self.pack, night=True, busy=lambda name: True)  # their photos built
        names.make((46, 2))
        held, real = f"{self.row[3]}.ter", os.unlink

        def unlink(path, *args, **kwargs):
            if str(path).endswith(held):
                raise PermissionError(13, "X-Plane holds it", str(path))
            return real(path, *args, **kwargs)

        with mock.patch("os.unlink", unlink), self.assertRaises(SquareError):
            names.take_away((46, 2))
        self.assertEqual(self.dangling(), [])

    def test_a_night_whose_photo_went_goes_with_its_ter(self):
        """Lit, a night stays when its square is taken away, as its photo does; its photo gone,
        its black name is dropped by the squares' files, its .ter gone: none piles up."""
        import time

        from live_helpers import live_names
        from orthostudio.live.nightwork import NightWork
        from orthostudio.live.region import NIGHT_FOLDER

        names = live_names(self.pack, night=True, busy=lambda name: True)
        names.make((46, 2))
        name = f"{self.row[0]}.dds"
        lit = self.pack / NIGHT_FOLDER / f"{self.row[0]}_LIT.dds"
        lit.unlink()
        lit.write_bytes(b"lit")
        names.done.add((46, 2))
        names.take_away((46, 2))
        (self.pack / "textures" / name).unlink()  # made neutral far from every square made
        night = NightWork(self.pack, None, None, [], log=lambda _: None)
        night.day_gone = names.day_gone  # as the streamer does
        names.start(own_process=False)
        try:
            night.back_to_black(name)
            deadline = time.monotonic() + 10.0
            while lit.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            names.close()
        self.assertFalse(lit.exists())


# --- the worker: a night texture made from the day texture on the disk


class ResetNightTest(unittest.TestCase):
    def test_a_reset_puts_the_nights_back_to_black(self):
        """Every built texture back to neutral: its night black again, never left over it."""
        import json
        import os
        import tempfile
        from pathlib import Path

        from orthostudio.live.region import NIGHT_FOLDER, ensure_night_neutral, reset_built

        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "textures").mkdir()
            (pack / NIGHT_FOLDER).mkdir()
            black = ensure_night_neutral(pack)
            name = "23904_34080_BI16.dds"
            lit = pack / NIGHT_FOLDER / "23904_34080_BI16_LIT.dds"
            lit.write_bytes(b"a night made before")
            (pack / "_live" / "ortho.json").write_text(json.dumps({"textures": {name: 0}}))
            reset_built(pack, log=lambda _: None)
            self.assertEqual(os.stat(lit).st_ino, os.stat(black).st_ino)


class Bc1Test(unittest.TestCase):
    def test_a_level_reads_back_as_it_was_encoded(self):
        from orthostudio.live.imaging import encode_bc1

        y, x = np.mgrid[0:64, 0:64]
        rgb = np.stack([x * 4, y * 4, np.full_like(x, 128)], axis=-1).astype(np.uint8)
        back = decode_bc1(encode_bc1(rgb), 64)
        self.assertEqual(back.shape, (64, 64, 3))
        self.assertLess(np.abs(back.astype(int) - rgb.astype(int)).mean(), 6)


def make_one(pack, name, level, gain=None, town=None):
    """A night texture made as the night's processes make it (nightwork.night_batch)."""
    from unittest import mock

    from orthostudio.live import nightwork

    roads = town or []
    with mock.patch.object(nightwork, "roads_from", lambda *_: roads):
        return nightwork.night_batch([(str(pack), name, level, [], None, gain, False, None)])


class NightJobTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        from orthostudio.live.region import NIGHT_FOLDER, neutral_levels
        from orthostudio.live.texture import write_sparse

        self.tmp = tempfile.TemporaryDirectory()
        self.pack = Path(self.tmp.name)
        self.name = "23904_34080_BI16.dds"
        (self.pack / "textures").mkdir()
        (self.pack / NIGHT_FOLDER).mkdir()
        write_sparse(self.pack / "textures" / self.name, 0, neutral_levels(0, rgb=(200, 200, 200)))
        self.lit = self.pack / NIGHT_FOLDER / "23904_34080_BI16_LIT.dds"

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_night_file_lights_its_car_parks(self):
        """Drawn from its square's night file, its grid named as grids are, with no road: nothing
        lit without a car park, its car parks light every level."""
        from unittest import mock

        from PIL import Image

        from orthostudio.live import dds, nightwork
        from orthostudio.live.region import NIGHT_TOP

        files = self.pack / ".night"
        folder = files / "+43+007"
        folder.mkdir(parents=True)
        grid = folder / "+43+007.png"
        Image.fromarray(np.full((288, 288), 200, np.uint8)).save(grid)
        job = (str(self.pack), self.name, 0, [], str(grid), None, False, str(files))
        with mock.patch.object(nightwork, "roads_from", lambda *_: []):
            [(_, _, lit)] = nightwork.night_batch([job])
        self.assertFalse(lit)
        write_layer(folder / "lots.layer", np.full((64, 64), 255, np.uint8))
        for name, dark in ((self.name, 1), ("95616_136352_BI18.dds", 3)):
            for made_from in (4, 0):
                job = (str(self.pack), name, made_from, [], str(grid), None, False, str(files))
                with mock.patch.object(nightwork, "roads_from", lambda *_: []):
                    [(got, said, lit)] = nightwork.night_batch([job])
                self.assertEqual(got, name)
                self.assertIsInstance(said, float)  # not an error
                self.assertTrue(lit, said)
                data = (self.lit.parent / name.replace(".dds", "_LIT.dds")).read_bytes()
                layout = dds.level_layout(NIGHT_TOP)
                for k in range(made_from, 6):
                    offset, length = layout[k]
                    brightest = int(decode_bc1(data[offset : offset + length], 2048 >> k).max())
                    self.assertEqual(brightest > 0, k >= dark, (name, 2048 >> k, made_from))
        [(_, _, lit)] = make_one(self.pack, self.name, 0)
        self.assertFalse(lit)  # without it, no road no light

    def test_a_small_car_park_is_lit_near(self):
        from orthostudio.live import dds, nightwork
        from orthostudio.live.geo import parse_texture_name
        from orthostudio.live.region import NIGHT_TOP

        tex = parse_texture_name(self.name)
        files = self.pack / ".night"
        for metres, large in ((60, False), (300, True)):
            lots = np.zeros((2000, 2000), np.uint8)
            lat, lon = tex.center
            wide = max(1, round(metres / 111200 * 2000)), max(1, round(metres / 80400 * 2000))
            y, x = int((44 - lat) * 2000), int((lon - 7) * 2000)
            lots[y : y + wide[0], x : x + wide[1]] = 255
            write_layer(files / "+43+007" / "lots.layer", lots)
            self.assertIs(night.large_lots(files, tex.x, tex.y, tex.zoom), large, metres)
            job = (str(self.pack), self.name, 0, [], None, None, False, str(files))
            with mock.patch.object(nightwork, "roads_from", lambda *_: []):
                self.assertTrue(nightwork.night_batch([job])[0][2])
            offset, length = dds.level_layout(NIGHT_TOP)[0]
            near = decode_bc1(self.lit.read_bytes()[offset : offset + length], 2048)
            self.assertEqual(bool(near.any()), not large, metres)
        self.assertFalse(night.large_lots(None, tex.x, tex.y, tex.zoom))

    def test_a_car_park_across_an_edge_is_large_on_both_sides(self):
        from orthostudio.live.geo import parse_texture_name

        west = parse_texture_name(self.name)
        files = self.pack / ".night"
        lots = np.zeros((5000, 5000), np.uint8)
        lat = west.center[0]
        edge = (west.x + 16) / 2**16 * 360 - 180  # where the next texture to the east starts
        y, x, metre = int((44 - lat) * 5000), int((edge - 7) * 5000), 5000 / 80400
        lots[y - 9 : y + 9, x - round(40 * metre) : x + round(160 * metre)] = 255
        write_layer(files / "+43+007" / "lots.layer", lots)
        self.assertTrue(night.large_lots(files, west.x, west.y, 16))
        self.assertTrue(night.large_lots(files, west.x + 16, west.y, 16))
        self.assertFalse(night.large_lots(files, west.x - 16, west.y, 16))
        lots[:] = 0  # wholly the neighbour's, near the edge: its own alone
        lots[y - 9 : y + 9, x + round(30 * metre) : x + round(230 * metre)] = 255
        write_layer(files / "+43+007" / "lots.layer", lots)
        self.assertFalse(night.large_lots(files, west.x, west.y, 16))
        self.assertTrue(night.large_lots(files, west.x + 16, west.y, 16))

    def test_a_wide_car_park_has_soft_light(self):
        """A small one keeps its light, and one across an edge shows no line there."""
        from orthostudio.live.geo import parse_texture_name

        west = parse_texture_name(self.name)
        files = self.pack / ".night"
        lots = np.zeros((5000, 5000), np.uint8)
        edge = (west.x + 16) / 2**16 * 360 - 180  # where the next texture to the east starts
        y, x, metre = int((44 - west.center[0]) * 5000), int((edge - 7) * 5000), 5000 / 80400
        half = round(200 * metre)
        start = x - round(30 * metre)  # a little of it in the west
        lots[y - half : y + half, start : x + 2 * half] = 255
        small = x - round(1000 * metre)
        lots[y - 1 : y + 2, small - 1 : small + 2] = 255
        write_layer(files / "+43+007" / "lots.layer", lots)
        m_per_px = night._m_per_px(west.y, 16, 1024)
        left, right = (
            night._lit_grounds(files, (west.x + dx, west.y, 16, 1024), None, m_per_px)
            for dx in (0, 16)
        )
        middle = right[512, 14]
        steps = np.abs(np.diff([*left[512, -3:], *right[512, :3]]))
        self.assertLess(steps[2], 1.5 * steps[[1, 3]].max())
        self.assertGreater(right[:512, 14].max(), 1.08 * middle)
        self.assertGreater(left[:, : 1024 - round(800 / m_per_px)].max(), middle)

    def test_no_road_no_light(self):
        """No light (the sea, a forest): the black name, not zeros written."""
        import os

        from orthostudio.live import dds
        from orthostudio.live.region import NIGHT_NEUTRAL, NIGHT_TOP

        [(got, seconds, lit)] = make_one(self.pack, self.name, 0)
        self.assertEqual(got, self.name)
        self.assertIsInstance(seconds, float)
        self.assertFalse(lit)  # its black name takes no disk: not counted
        self.assertTrue(os.path.samefile(self.lit, self.pack / NIGHT_NEUTRAL))
        self.assertEqual(dds.read_top(self.lit), NIGHT_TOP)
        offset, length = dds.level_layout(NIGHT_TOP)[0]
        top = decode_bc1(self.lit.read_bytes()[offset : offset + length], 2048)
        self.assertEqual(int(top.max()), 0)  # black: nothing of the day photo under it

    def test_a_night_file_never_changes_size(self):
        """It has one size when it is black, made far or near, made with a night file, and black
        again."""
        from unittest import mock

        from orthostudio.live import dds, nightwork
        from orthostudio.live.names import NightPool
        from orthostudio.live.region import NIGHT_TOP

        town = [night.Roads.of(grid_of_streets(43.70, 7.27, span=0.03))]
        pool = NightPool(self.pack)
        pool.link(0, self.lit)
        self.assertEqual(dds.read_top(self.lit), NIGHT_TOP)
        for level in (4, 1, 0):
            make_one(self.pack, self.name, level, town=town)
            self.assertEqual(dds.read_top(self.lit), NIGHT_TOP, level)
        files = self.pack / ".night"
        write_layer(files / "+43+007" / "lots.layer", np.full((64, 64), 255, np.uint8))
        with mock.patch.object(nightwork, "roads_from", lambda *_: town):
            nightwork.make_night(self.pack, self.name, 0, [], None, files=str(files))
        self.assertEqual(dds.read_top(self.lit), NIGHT_TOP)
        pool.replace(0, self.lit)
        self.assertEqual(dds.read_top(self.lit), NIGHT_TOP)

    def test_far_away_only_its_small_levels(self):
        from orthostudio.live import dds
        from orthostudio.live.region import NIGHT_TOP

        town = [night.Roads.of(grid_of_streets(43.70, 7.27, span=0.03))]
        make_one(self.pack, self.name, 4, town=town)  # a 256 px day level: a 64 px night one
        lit = self.lit.read_bytes()
        layout = dds.level_layout(NIGHT_TOP)
        o0, n0 = layout[0]
        o4, n4 = layout[4]
        self.assertEqual(lit[o0 : o0 + n0].count(0), n0)  # the 1024 px level black
        self.assertNotEqual(lit[o4 : o4 + n4].count(0), n4)  # the 64 px one written

    def test_a_far_night_is_the_near_one_made_smaller(self):
        """The small levels stay the same, byte for byte, when a texture is made again larger, at
        ZL16 and ZL18."""
        from orthostudio.live import dds
        from orthostudio.live.region import NIGHT_FOLDER, NIGHT_TOP

        town = [night.Roads.of(grid_of_streets(43.70, 7.27, span=0.03))]
        layout = dds.level_layout(NIGHT_TOP)
        for name in (self.name, "95616_136352_BI18.dds"):
            lit = self.pack / NIGHT_FOLDER / name.replace(".dds", "_LIT.dds")
            files = {}
            for made_from in (4, 3, 2, 1, 0):
                [(_, said, made)] = make_one(self.pack, name, made_from, town=town)
                self.assertIs(made, True, said)  # made with lights, never the file of before
                files[made_from] = lit.read_bytes()
            for made_from in (4, 3, 2, 1):
                start = layout[made_from][0]
                self.assertTrue(files[made_from][start:] == files[0][start:], (name, made_from))

    def test_a_level_enlarged_is_smooth_and_as_bright(self):
        rgb = np.zeros((16, 16, 3), np.uint8)
        rgb[4, 9] = (200, 150, 94)  # a lamp
        rgb[0, 0] = (120, 90, 56)  # one on the edge
        out = night.doubled(rgb)
        self.assertEqual(out.shape, (32, 32, 3))
        self.assertAlmostEqual(float(shown(out).mean() / shown(rgb).mean()), 1.0, delta=0.03)
        row = out[8, 16:22, 0].astype(int)
        self.assertTrue(0 < row[1] < row[2] and row[2] == row[3] and row[3] > row[4] > 0, row)

    def test_the_sharpest_level_has_the_light_of_the_next_one(self):
        """Each part of it is as bright as in the level below."""
        x, y = texture_at(43.70, 7.27)
        town = [night.Roads.of(grid_of_streets(43.70, 7.27, span=0.03))]
        sharp = night.night_rgb(lights_of(town, None, x, y, 16, 1024, seed=1), 0.5)
        half = night.night_rgb(lights_of(town, None, x, y, 16, 512, seed=1), 0.5)
        light = [
            shown(rgb).reshape(8, n, 8, n, 3).mean(axis=(1, 3, 4))
            for rgb, n in ((night.matched(sharp, half), 128), (half, 64))
        ]
        lit = light[1] > 1e-3
        self.assertGreater(int(lit.sum()), 3)
        self.assertLess(float(np.abs(light[0][lit] / light[1][lit] - 1).max()), 0.05)

    def test_a_lamp_gives_the_same_light_at_every_scale(self):
        """A lamp is as bright on a near texture as on a far one."""
        for level in (0.3, 0.8):
            light = {}
            for k in (1, 2, 4):
                lamps = np.zeros((16, 16), dtype=np.float32)
                lamps[5, 5] = level
                lit = np.clip(night._lamp_pixels(lamps, k), 0.0, 1.0)
                light[k] = float(shown(lit * 255.0).sum()) * k * k
            for k in (2, 4):
                self.assertAlmostEqual(light[k] / light[1], 1.0, delta=0.02, msg=f"{level} k={k}")

    def test_the_lights_as_bright_as_chosen(self):
        """Live's "Night lights": soft, normal or strong, the same lamps fainter or brighter."""
        from orthostudio.live import dds
        from orthostudio.live.night import GAIN, LIGHTS
        from orthostudio.live.region import NIGHT_TOP

        self.assertEqual(GAIN, LIGHTS["normal"])
        self.assertLess(LIGHTS["soft"], LIGHTS["normal"])
        self.assertLess(LIGHTS["normal"], LIGHTS["strong"])
        town = [night.Roads.of(grid_of_streets(43.70, 7.27, span=0.03))]
        means = {}
        for light, gain in LIGHTS.items():
            make_one(self.pack, self.name, 0, gain=gain, town=town)
            offset, length = dds.level_layout(NIGHT_TOP)[0]
            level = self.lit.read_bytes()[offset : offset + length]
            means[light] = float(decode_bc1(level, 2048).mean())
        self.assertGreater(means["soft"], 0)
        self.assertLess(means["soft"], means["normal"])
        self.assertLess(means["normal"], means["strong"])

    def test_a_failure_said_the_others_made(self):
        from unittest import mock

        from orthostudio.live import nightwork

        jobs = [(str(self.pack), name, 0, [], None, None, False, None) for name in ("a", "b")]
        with mock.patch.object(nightwork, "make_night", side_effect=[OSError("full"), True]):
            out = nightwork.night_batch(jobs)
        self.assertEqual(out[0], ("a", "OSError: full", False))
        self.assertEqual((out[1][0], out[1][2]), ("b", True))  # it holds lights
        self.assertIsInstance(out[1][1], float)


# --- the night's one rule (NightWork.pump): its processes, what they get, what they made


class _Pool:
    """The night's processes: their jobs end when the test says."""

    def __init__(self, size):
        self.size, self.futures, self.given, self.shut, self.refuse = size, [], [], False, None

    def submit(self, fn, jobs):
        from concurrent.futures import Future

        if self.refuse is not None:
            raise self.refuse
        fut = Future()
        self.futures.append((fut, jobs))
        self.given.append([job[1] for job in jobs])
        return fut

    def finish(self, said=None, lit=True):
        """Every job given so far ended: made (with lights, or black), or ``said`` (an error) for
        each texture."""
        for fut, jobs in self.futures:
            if not fut.done():
                fut.set_result(
                    [(job[1], 0.01, lit) if said is None else (job[1], said, False) for job in jobs]
                )

    def die(self):
        from concurrent.futures.process import BrokenProcessPool

        for fut, _ in self.futures:
            if not fut.done():
                fut.set_exception(BrokenProcessPool("a process died"))

    def shutdown(self, wait=True, cancel_futures=False):
        self.shut = True


def at_night(prefs, hours=22.0, lat=43.70, lon=7.25, day=314):
    import json

    when = {"day_of_year": day, "latitude": lat, "longitude": lon, "time_in_24_hours": hours}
    prefs.write_text(f"_time {json.dumps({'local_time': when})}\n")
    return prefs


class NightWorkTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        from orthostudio.live.nightwork import NightWork

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.pools: list[_Pool] = []
        self.said: list[str] = []
        self.prefs = self.root / "Freeflight.prf"
        self.work = NightWork(self.root, None, None, [], log=self.said.append,
                              make_pool=self.pool, prefs=self.prefs)  # fmt: skip
        self.work.team = 12
        x, y = texture_at(43.70, 7.25)
        self.near = f"{y}_{x}_BI16.dds"
        xf, yf = texture_at(43.30, 7.60)
        self.far = f"{yf}_{xf}_BI16.dds"
        xp, yp = texture_at(48.85, 2.35)
        self.paris = f"{yp}_{xp}_BI16.dds"

    def tearDown(self):
        self.tmp.cleanup()

    def pool(self, size):
        self.pools.append(_Pool(size))
        return self.pools[-1]

    def turn(self):
        """A turn of the streamer's loop."""
        self.work._pumped = 0.0
        self.work.pump()

    def test_night_from_two_hours_before_sunset_to_sunrise(self):
        """A winter's day in Europe, the sun never above 26°, is day: by the sun's height alone
        (below 20°) it was night all day long (the review of 2026-11-11)."""
        from orthostudio.live.nightwork import night_at

        for day in (314, 354):  # 11 November, 21 December, at Geneva, in solar time
            self.assertEqual(
                "".join("N" if night_at(day, h, 46.24) else "." for h in range(24)),
                "NNNNNNNN.......NNNNNNNNN",
            )
        self.assertFalse(night_at(195, 17.0, 46.24))  # 15 July: day until two hours to sunset
        self.assertTrue(night_at(195, 18.0, 46.24))

    def test_a_start_s_time_known_to_two_hours(self):
        """X-Plane's local time is its zone's, up to two hours ahead of the sun's: a start at dawn
        in Europe was day (the review of 2026-11-11)."""
        from orthostudio.live.nightwork import START_UNSURE_H, night_at

        self.assertFalse(night_at(314, 7.5, 46.24))
        self.assertTrue(night_at(314, 7.5, 46.24, unsure_h=START_UNSURE_H))
        self.assertFalse(night_at(314, 11.0, 46.24, unsure_h=START_UNSURE_H))

    def test_a_start_s_time_as_the_plugin_read_it_in_x_plane_decides(self):
        """Freeflight.prf saves a start's local time, its zone's: with two hours of doubt, a start
        at Geneva at 17:30 in June waited for its night textures in daylight; the plugin reads
        X-Plane's UTC time as it loads the flight (the review of 2026-11-11)."""
        at_night(self.prefs, hours=17.5, lat=46.24, lon=6.11, day=172)
        self.work.start(46.24, 6.11, lambda: {self.near: 0})
        self.assertTrue(self.work.night)  # maybe night, by the local time alone
        self.work.tick((46.24, 6.11), (171, 15.5), lambda: {})  # 17:30 in summer: 15:30 UTC
        self.assertFalse(self.work.night)
        self.work.tick((46.24, 6.11), (171, 17.5), lambda: {self.near: 0})  # 19:30: dusk
        self.assertTrue(self.work.night)

    def test_in_flight_by_x_plane_s_utc_time_at_the_aircraft(self):
        built = {self.near: 0}
        self.work.tick((43.70, 7.25), (314, 10.0), lambda: built)  # 10:30 solar at Nice: day
        self.assertFalse(self.work.night)
        self.work.tick((43.70, 7.25), (314, 15.0), lambda: built)
        self.assertTrue(self.work.night)
        self.assertEqual(self.work.wanted, {self.near: 0})  # those built: their night at once

    def test_the_ground_names_its_night_near_it_or_while_the_time_is_not_known(self):
        self.assertTrue(self.work.named())  # X-Plane's time not read yet: as before, named
        self.work.tick((43.70, 7.25), (314, 10.0), lambda: {})  # 10:30 solar at Nice: day
        self.assertFalse(self.work.named())
        self.work.tick((43.70, 7.25), (314, 15.0), lambda: {})  # 15:30: within two hours of it
        self.assertTrue(self.work.named())

    def test_nothing_by_day(self):
        self.work.want(self.near, 0)
        self.turn()
        self.assertEqual((self.work.wanted, self.pools), ({}, []))

    def test_one_process_in_flight_the_near_ones_first_a_square_a_job(self):
        built = {self.paris: 6, self.far: 4, self.near: 0}
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: built)
        self.turn()
        [pool] = self.pools
        self.assertEqual(pool.size, 1)
        # two jobs, each of one square, Nice's first, its near one at the head
        self.assertEqual(pool.given, [[self.near, self.far], [self.paris]])
        pool.finish()
        self.turn()
        self.assertEqual(self.work.made, {self.near: 0, self.far: 4, self.paris: 6})

    def test_none_made_while_live_is_paused(self):
        """Live paused (the streamer's standby): the jobs under way end and are recorded, no
        process is kept and nothing is given; what is wanted meanwhile is made once it resumes."""
        built = {self.near: 0}
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: built)
        self.turn()
        [pool] = self.pools
        paused = [True]
        self.work.resting = lambda: paused[0]  # the streamer's: Live paused
        self.work.want(self.paris, 6)
        pool.finish()
        self.turn()
        self.assertEqual(self.work.made, {self.near: 0})
        self.assertTrue(pool.shut)
        self.assertEqual((pool.given, self.work.wanted), ([[self.near]], {self.paris: 6}))
        self.turn()
        self.assertEqual(len(self.pools), 1)  # none made again while paused
        paused[0] = False
        self.turn()
        self.assertEqual(self.pools[-1].given, [[self.paris]])

    def test_busy_until_its_textures_are_made_and_never_by_day(self):
        self.assertFalse(self.work.busy())
        at_night(self.prefs)
        self.work.start(43.70, 7.25, lambda: {self.near: 0})
        self.assertTrue(self.work.busy())
        self.turn()
        self.assertEqual(self.work.wanted, {})  # its process has it
        self.assertTrue(self.work.busy())
        self.pools[0].finish()
        self.turn()
        self.assertFalse(self.work.busy())
        self.work.wanted[self.far] = 4  # left over at sunrise
        self.assertTrue(self.work.busy())
        self.work.night = False
        self.assertFalse(self.work.busy())
        self.work.night, self.work.broken = True, True
        self.assertFalse(self.work.busy())

    def test_a_team_while_a_start_at_night_waits_then_one_process(self):
        """Kept until X-Plane flew there, the team held its memory while X-Plane loaded once its
        night textures were made, and for good after a Prepare never flown (the review of
        2026-11-11): it ends once the start waits for none."""
        at_night(self.prefs)
        self.work.start(43.70, 7.25, lambda: {self.near: 0, self.far: 4})
        self.assertTrue(self.work.night)
        self.turn()
        self.assertEqual(self.pools[0].size, nightwork_team_max())  # from the first texture
        self.assertEqual(self.work.start_left(day_left=0), 2)
        self.pools[0].finish()
        self.turn()
        self.assertEqual(self.work.start_left(day_left=0), 0)
        self.work.want(self.paris, 6)  # X-Plane not there yet: farther ones, by one process
        self.turn()
        self.assertTrue(self.pools[0].shut)  # the team ends, its memory with it
        self.assertNotIn(self.pools[0], self.work._jobs)
        self.assertEqual([p.size for p in self.pools], [nightwork_team_max(), 1])
        self.assertEqual(self.work.start_left(day_left=3), 0)  # new photos round it: Paris away
        self.assertTrue(self.work.waiting)  # the start waits again
        self.pools[1].finish()
        self.turn()
        self.assertEqual(self.pools[-1].size, nightwork_team_max())

    def test_the_team_never_waits_for_the_one_process(self):
        """The team starts as soon as the start waits, even if the first process still has jobs."""
        at_night(self.prefs)
        self.work.start(43.70, 7.25, lambda: {})
        self.assertEqual(self.work.start_left(day_left=0), 0)
        self.work.want(self.near, 0)
        self.turn()
        self.assertEqual([p.size for p in self.pools], [1])
        self.work.want(self.far, 4)
        self.assertEqual(self.work.start_left(day_left=5), 2)
        self.turn()
        self.assertEqual([p.size for p in self.pools], [1, nightwork_team_max()])
        self.assertEqual(self.pools[1].given, [[self.far]])  # never the one being made
        self.pools[0].finish()  # its job ends all the same, and is counted
        self.pools[1].finish()
        self.turn()
        self.assertEqual(set(self.work.made), {self.near, self.far})
        self.assertNotIn(self.pools[0], self.work._jobs)

    def test_what_x_plane_reads_first_is_made_first(self):
        """An urgent texture goes before a nearer one that is not, and before far ones never
        made."""
        self.work.reads_km = lambda level, zoom: (26.0, 44.0, 81.0, 160.0)[level]
        self.work._at = (43.70, 7.25)
        near, far, new = (
            "{1}_{0}_BI16.dds".format(*texture_at(43.70, lon))
            for lon in (7.75, 8.24, 9.50)  # 40, 80 and 180 km away
        )
        self.work.made = {near: 1, far: 3}  # their next levels: read at 26 km, and at 81 km
        for name, level in ((near, 0), (far, 1), (new, 4)):
            self.work.wanted[name] = level
        self.assertEqual(self.work.late(), 0)  # by day
        self.work.night = True
        self.assertEqual(self.work.late(), 1)
        for _ in range(4):
            self.turn()
            self.pools[0].finish()
        self.turn()
        given = [name for job in self.pools[0].given for name in job]
        self.assertEqual(given, [far, near, new])
        self.assertEqual(self.work.late(), 0)

    def test_a_night_drawn_again_still_shows_its_lights(self):
        """It is no more urgent than a texture already made."""
        self.work.reads_km = lambda level, zoom: (26.0, 44.0, 81.0, 160.0)[level]
        self.work.lit = {self.near: 1}
        self.assertEqual(self.work._due(self.near, 30.0), 4.0)
        self.assertEqual(self.work._due(self.far, 30.0), -130.0)

    def test_a_job_holds_few_near_textures_and_many_far_ones(self):
        x, y = texture_at(43.70, 7.25)
        names = [f"{y + 16 * i}_{x + 16 * j}_BI16.dds" for i in range(3) for j in range(3)]
        self.work.night = True
        for level, most in ((0, 4), (4, 9)):
            self.work.made.clear()
            for name in names:
                self.work.want(name, level)
            self.turn()
            self.assertEqual(max(len(job) for job in self.pools[-1].given), most, level)
            for _ in range(4):
                self.pools[-1].finish()
                self.turn()
            self.pools[-1].given.clear()

    def test_a_start_by_day_then_dusk_in_flight_one_process(self):
        at_night(self.prefs, hours=11.0)
        self.work.start(43.70, 7.25, lambda: {self.near: 0})
        self.assertFalse(self.work.night)
        self.work.arrived()
        self.work.tick((43.70, 7.25), (314, 16.0), lambda: {self.near: 0})
        self.turn()
        self.assertEqual([p.size for p in self.pools], [1])

    def test_a_start_waits_for_x_plane_s_squares_round_it_only(self):
        """A start waits for the night textures of X-Plane's squares round it, not for the whole
        pack's."""
        at_night(self.prefs)
        self.work.start(43.70, 7.25, lambda: {self.near: 0, self.paris: 4})
        self.assertEqual(self.work.start_left(day_left=3), 1)
        self.assertEqual(self.work.start_left(day_left=0), 1)
        self.work.want(self.far, 4)  # in X-Plane's squares round it
        self.assertEqual(self.work.start_left(day_left=0), 2)
        self.work.want(self.paris, 2)  # elsewhere
        self.assertEqual(self.work.start_left(day_left=0), 2)

    def test_a_start_waits_three_minutes_at_most(self):
        from unittest import mock

        from orthostudio.live import nightwork

        at_night(self.prefs)
        self.work.start(43.70, 7.25, lambda: {self.near: 0})
        clock = [1000.0]
        with mock.patch.object(nightwork.time, "monotonic", lambda: clock[0]):
            self.assertEqual(self.work.start_left(day_left=0), 1)
            clock[0] += nightwork.NIGHT_WAIT_S + 1
            self.assertEqual(self.work.start_left(day_left=0), 0)
        self.assertTrue(self.work.gave_up)

    def test_a_texture_is_never_made_by_two_jobs_at_once(self):
        """Two at once wrote its file in either order: a coarse one last left it black where
        X-Plane looks."""
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {})
        self.work.want(self.near, 4)
        self.turn()
        self.work.want(self.near, 0)  # built sharper meanwhile
        self.turn()
        self.assertEqual(self.pools[0].given, [[self.near]])
        self.pools[0].finish()
        self.turn()
        self.assertEqual(self.pools[0].given, [[self.near], [self.near]])
        self.pools[0].finish()
        self.turn()
        self.assertEqual(self.work.made, {self.near: 0})

    def test_its_level_counted_from_its_file_s_top(self):
        """X-Plane reads a 2048 px file's levels from its top: its night was a hole there."""
        self.work.top_of = lambda name: 1
        self.work.night = True
        self.work.want(self.near, 1)
        self.assertEqual(self.work.wanted, {self.near: 0})

    def test_the_jobs_only_say_they_ended(self):
        """Nothing given from a pool's own thread: it blocked for good when one of its processes
        died (Python 3.14, the review of 2026-11-11)."""
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0})
        self.turn()
        self.pools[0].finish()  # its thread: the job ended
        self.assertEqual((self.work.made, len(self.work._ended)), ({}, 1))
        self.turn()
        self.assertEqual(self.work.made, {self.near: 0})

    def test_a_process_lost_its_textures_given_again_never_live_stopped(self):
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0, self.far: 4})
        self.turn()
        self.pools[0].die()
        self.turn()  # never raises
        self.assertTrue(self.pools[0].shut)
        self.turn()
        self.assertEqual(len(self.pools), 2)
        given = [name for job in self.pools[1].given for name in job]
        self.assertEqual(sorted(given), sorted([self.near, self.far]))
        self.assertTrue(any("a night process stopped" in s for s in self.said))

    def test_processes_lost_too_often_end_the_night_for_the_flight(self):
        from orthostudio.live.nightwork import LOST_MAX

        at_night(self.prefs)
        self.work.start(43.70, 7.25, lambda: {self.near: 0})
        for _ in range(LOST_MAX + 1):
            self.turn()
            self.pools[-1].die()
            self.turn()
        self.assertTrue(self.work.broken)
        self.assertEqual(self.work.start_left(day_left=0), 0)  # X-Plane never held for it
        self.turn()
        self.assertEqual(len(self.pools), LOST_MAX + 1)

    def test_a_pool_that_refuses_a_job_gives_it_back(self):
        from concurrent.futures.process import BrokenProcessPool

        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0})
        real = self.pool
        self.pool = lambda size: (p := real(size), setattr(p, "refuse", BrokenProcessPool("x")))[0]
        self.work._make_pool = self.pool
        self.turn()  # never raises
        self.assertEqual((self.work.wanted, self.work.running), ({self.near: 0}, {}))

    def test_a_failing_night_texture_is_said_tried_once_more_then_left(self):
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0})
        for _ in range(3):
            self.turn()
            self.pools[0].finish(said="OSError: the disk is full")
        self.turn()
        self.assertEqual(self.pools[0].given, [[self.near], [self.near]])  # twice, then left
        failed = [s for s in self.said if "failed" in s]
        self.assertEqual(len(failed), 2)
        self.assertIn("the disk is full", failed[0])
        self.assertIn("left for this flight", failed[1])
        self.work.want(self.near, 0)  # left: not asked again...
        self.assertEqual(self.work.wanted, {})
        self.work.back_to_black(self.near)  # ...until its texture is made again
        self.work.want(self.near, 0)
        self.assertEqual(self.work.wanted, {self.near: 0})

    def test_a_night_counted_from_its_job_until_it_is_black(self):
        """Never short: a Live stopped while it was made, Windows refusing to put one back black
        (the reviews of 2026-11-11)."""
        from unittest import mock

        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0, self.far: 4})
        self.turn()
        self.assertEqual(self.work.counted(), {self.near: 0, self.far: 4})  # being made: counted
        self.pools[0].finish(lit=False)  # no light there: the black name
        self.turn()
        self.assertEqual(self.work.counted(), {})
        self.work.want(self.near, 0)
        self.work.lit[self.near] = 0
        with (
            mock.patch("orthostudio.live.names.NightPool.replace", side_effect=PermissionError),
            mock.patch("pathlib.Path.exists", return_value=True),
            self.assertRaises(PermissionError),
        ):
            self.work.back_to_black(self.near)  # Windows refuses
        self.assertEqual(self.work.lit, {self.near: 0})  # its lights there: still counted

    def test_a_night_counted_at_the_sharpest_it_may_hold(self):
        """Made coarser while its job wrote it sharp, or refused black by Windows then given
        coarser: counted as the job left it, never as the coarser one asked (the reviews of
        2026-11-11)."""
        from unittest import mock

        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0})
        self.turn()
        self.work.back_to_black(self.near)  # made coarser while its job runs
        self.work.want(self.near, 4)
        self.assertEqual(self.work.counted(), {self.near: 0})  # its job writes it sharp
        self.pools[0].finish()
        self.turn()  # back: black, then given again from its new level
        self.assertEqual(self.work.counted(), {self.near: 4})
        self.pools[0].finish()
        self.turn()
        self.assertEqual(self.work.lit, {self.near: 4})
        self.work.lit[self.near] = 0  # say it is sharp again, and Windows refuses it black
        with (
            mock.patch("orthostudio.live.names.NightPool.replace", side_effect=PermissionError),
            mock.patch("pathlib.Path.exists", return_value=True),
            self.assertRaises(PermissionError),
        ):
            self.work.back_to_black(self.near)
        self.work.want(self.near, 4)
        self.turn()
        self.assertEqual(self.work.counted(), {self.near: 0})  # given coarser: still the sharp one
        self.pools[0].finish(said="OSError: full")  # and that job writes nothing
        self.turn()
        self.assertEqual(self.work.counted(), {self.near: 0})  # the sharp one, as it is

    def test_a_night_that_fails_is_not_counted(self):
        """Noted when given, a night whose job failed for good stayed counted, from one session
        to the next (the review of 2026-11-11)."""
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0})
        for _ in range(2):  # tried twice, then left
            self.turn()
            self.pools[0].finish(said="OSError: DSF unreadable")
            self.turn()
        self.assertEqual(self.work.counted(), {})

    def test_back_to_black_and_while_being_made(self):
        import os

        from orthostudio.live.names import night_name
        from orthostudio.live.region import NIGHT_FOLDER, NIGHT_NEUTRAL

        lit = self.root / NIGHT_FOLDER / night_name(self.near)
        lit.parent.mkdir(parents=True)
        lit.write_bytes(b"lit")
        self.work.made[self.near] = 0
        gone: list[str] = []
        self.work.day_gone = gone.append
        self.work.back_to_black(self.near)  # its day file gone with its square: black, never
        self.assertTrue(os.path.samefile(lit, self.root / NIGHT_NEUTRAL))  # deleted here...
        self.assertEqual(gone, [self.near])  # ... but with its .ter (Names.day_gone)
        self.assertEqual(self.work.made, {})
        day = self.root / "textures" / self.near
        day.parent.mkdir()
        day.write_bytes(b"neutral")
        lit.unlink()
        lit.write_bytes(b"lit")
        self.work.back_to_black(self.near)  # its day file there, X-Plane may read it: black
        self.assertTrue(os.path.samefile(lit, self.root / NIGHT_NEUTRAL))
        self.assertEqual(gone, [self.near])
        # made coarser while its night was made: not counted made, black, made again from its
        # new level (a 1024 px night stayed over a 256 px texture, the review of 2026-11-11)
        self.work.tick((43.70, 7.25), (314, 20.0), lambda: {self.near: 0})
        self.turn()
        self.work.back_to_black(self.near)
        self.work.want(self.near, 4)
        lit.unlink()
        lit.write_bytes(b"lit sharp")  # the job writes it after
        self.pools[0].finish()
        self.turn()
        self.assertTrue(os.path.samefile(lit, self.root / NIGHT_NEUTRAL))
        self.assertNotIn(self.near, self.work.made)
        _, jobs = self.pools[0].futures[-1]
        self.assertEqual([(job[1], job[2]) for job in jobs], [(self.near, 4)])  # given again
        self.pools[0].finish()
        self.turn()
        self.assertEqual(self.work.made, {self.near: 4})

    def test_the_lights_chosen_go_with_each_job(self):
        work = self.work
        work.gain = 1.0
        self.assertEqual(work._job(self.near, 0, True)[5], 1.0)


def nightwork_team_max():
    from orthostudio.live.nightwork import TEAM_MAX

    return TEAM_MAX


class NightsKeptTest(unittest.TestCase):
    """The night textures made, kept from one start of Live to the next (NightWork.recall)."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from orthostudio.live.geo import dsf_rel_path
        from orthostudio.live.names import night_name
        from orthostudio.live.region import NIGHT_FOLDER

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.said: list[str] = []
        self.near, self.sea, self.edge, self.paris = (
            f"{y}_{x}_BI16.dds"
            for x, y in (
                texture_at(43.70, 7.25),
                texture_at(43.30, 7.60),
                texture_at(43.70, 8.00),  # on two squares, Nice's and the next
                texture_at(48.85, 2.35),
            )
        )
        self.built = {self.near: 0, self.sea: 4, self.edge: 0, self.paris: 6}
        self.dsf = self.root / "scenery" / dsf_rel_path(43, 7)
        for file in (self.dsf, self.root / "scenery" / dsf_rel_path(48, 2)):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"dsf")
        self.grids = self.root / "grids"
        self.grids.mkdir()
        night = self.root / NIGHT_FOLDER
        night.mkdir()
        self.lights = night / night_name(self.near)
        for name in (self.near, self.edge, self.paris):
            (night / night_name(name)).write_bytes(b"lights")

        work = self.live()
        pools: list[_Pool] = []
        work._make_pool = lambda size: pools.append(_Pool(size)) or pools[-1]
        work.tick((43.70, 7.25), (314, 20.0), lambda: self.built)
        while work.wanted or work.running:
            work._pumped = 0.0
            work.pump()
            for fut, jobs in pools[0].futures:
                if not fut.done():
                    fut.set_result([(job[1], 0.01, job[1] != self.sea) for job in jobs])
        self.assertEqual(work.made, self.built)
        self.meta = {"updated": "now", "nights": work.record("now")}

    def tearDown(self):
        self.tmp.cleanup()

    def live(self, gain=0.75, files=None):
        from orthostudio.live.nightwork import NightWork

        return NightWork(self.root, self.root / "scenery", None, [self.grids],
                         log=self.said.append, make_pool=_Pool, gain=gain, files=files)  # fmt: skip

    def wanted(self, **how):
        """What a new start of Live makes as night comes, its record read from the disk."""
        import json

        self.work = work = self.live(**how)
        work.recall(json.loads(json.dumps(self.meta)))
        work.tick((43.70, 7.25), (314, 20.0), lambda: self.built)
        return work.wanted

    def test_none_is_made_again_while_nothing_changed(self):
        self.said.clear()
        self.assertEqual(self.wanted(), {})
        self.assertIn("night textures made before: 4 of 4 kept", self.said)
        self.assertEqual(self.work.record("now"), self.meta["nights"])  # and so at the next

    def test_none_is_wanted_nor_kept_where_there_is_nothing_to_light(self):
        """Not even once its square's night file comes."""
        files = _Files(self.root / ".night")
        lit = mock.patch.object(nightwork, "may_hold_light", side_effect=lambda n: n != self.sea)
        with lit:
            self.assertEqual(self.wanted(files=files), {})
            self.assertNotIn(self.sea, self.work.made)
            files.arrive((43, 7))
            self.work._pumped = 0.0
            self.work.pump()
            self.assertNotIn(self.sea, {**self.work.wanted, **self.work.running})
            self.meta["nights"]["made"].clear()
            self.assertEqual(set(self.wanted()), {self.near, self.edge, self.paris})

    def test_a_square_s_roads_come_from_the_demo_areas_too(self):
        """Live's own overlays are used only for a square X-Plane has no roads for."""
        from orthostudio.live.geo import dsf_rel_path
        from orthostudio.live.nightwork import NightWork

        scenery = self.root / "Global Scenery" / "X-Plane 12 Global Scenery"
        demo = scenery.with_name("X-Plane 12 Demo Areas") / dsf_rel_path(21, -158)
        both = [root / dsf_rel_path(43, 7) for root in (scenery, demo.parents[2])]
        overlay, second = (self.root / "overlays" / dsf_rel_path(*sq) for sq in ((50, 1), (43, 7)))
        for file in (demo, *both, overlay, second):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"dsf")
        work = NightWork(self.root, scenery, self.root / "overlays", [], log=self.said.append)
        for square, dsf in (((21, -158), demo), ((43, 7), both[0]), ((50, 1), overlay)):
            self.assertEqual(work._dsf(*square), dsf)
        self.assertIsNone(work._dsf(0, 0))

    def test_the_log_says_a_map_missing(self):
        for read, said in ((None, True), (np.zeros(1), False)):
            self.said.clear()
            with mock.patch.object(nightwork, "read_map", return_value=read):
                self.live()
            self.assertEqual(any("night map" in line for line in self.said), said)

    def test_those_of_a_square_drawn_from_something_else_are(self):
        from unittest import mock

        from orthostudio.live import night

        nice = {self.near: 0, self.sea: 4, self.edge: 0}
        self.assertEqual(self.wanted(gain=1.0), self.built)  # the lights' strength
        with mock.patch.object(night, "DRAWN", night.DRAWN + 1):
            self.assertEqual(self.wanted(), self.built)
        grid = self.grids / "+43+007.png"
        grid.write_bytes(b"grid")
        self.assertEqual(self.wanted(), nice)
        grid.unlink()
        self.dsf.write_bytes(b"a newer dsf")
        self.assertEqual(self.wanted(), nice)

    def test_those_of_a_square_whose_night_file_comes_are(self):
        """Kept while no night file comes (no host, the host failing); made again once one does,
        those of the other squares kept."""
        files = _Files(self.root / ".night")
        self.assertEqual(self.wanted(files=files), {})
        self.assertIn((43, 7), files.asked)  # the aircraft's square, for those kept
        files.arrive((43, 7))
        self.work._pumped = 0.0
        self.work.pump()
        nice = {self.near: 0, self.sea: 4, self.edge: 0}
        self.assertEqual({**self.work.wanted, **self.work.running}, nice)  # given at once
        self.assertEqual(self.wanted(files=files), nice)  # and so at the next start

    def test_one_whose_lights_are_gone_is(self):
        """Put back black by a Live that stopped before it said so, or deleted; one that never had
        any has none to lose."""
        from orthostudio.live.names import NightPool

        NightPool(self.root).replace(0, self.lights)
        self.assertEqual(self.wanted(), {self.near: 0})
        self.lights.unlink()
        self.assertEqual(self.wanted(), {self.near: 0})

    def test_one_put_back_black_is_made_no_more(self):
        """Made again meanwhile too, while Windows held its file."""
        self.assertEqual(self.wanted(), {})
        self.work._black(self.near)
        self.assertNotIn(self.near, self.work.record("now")["made"])

    def test_all_are_after_an_older_live(self):
        """It keeps what it does not know in the record, and puts nights back black."""
        self.meta["updated"] = "later"
        self.assertEqual(self.wanted(), self.built)


def write_layer(path, a, chunk=8):
    """Write a night layer as orthostudio.live.night.read_layers reads it."""
    import struct

    import zstandard

    h, w = a.shape
    body, offsets = b"", [0]
    for top in range(0, h, chunk):
        for left in range(0, w, chunk):
            block = np.zeros((chunk, chunk), np.uint8)
            part = a[top : top + chunk, left : left + chunk]
            block[: part.shape[0], : part.shape[1]] = part
            if block.any():
                body += zstandard.ZstdCompressor().compress(block.tobytes())
            offsets.append(len(body))
    path.parent.mkdir(parents=True, exist_ok=True)
    head = b"OSXN" + struct.pack("<4i", w, h, chunk, 8)
    path.write_bytes(head + struct.pack(f"<{len(offsets)}Q", *offsets) + body)


class _Files:
    """The squares' night files: those ``coming`` wait, the others are on the disk or not."""

    def __init__(self, folder, coming=()):
        self.folder, self.coming_now, self.asked, self.closed = folder, set(coming), [], False
        self.arrived = set()

    def came(self):
        came, self.arrived = self.arrived, set()
        return came

    def folder_of(self, square):
        return night.square_folder(self.folder, *square)

    def ask(self, square):
        self.asked.append(square)

    def coming(self, square, patient=False):
        return square in self.coming_now

    def close(self):
        self.closed = True

    def arrive(self, square):
        """``square``'s night file on the disk."""
        folder = self.folder_of(square)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{folder.name}.png").write_bytes(b"grid")
        (folder / meshstore.STAMP).write_text("night=2026-01-01")
        self.coming_now.discard(square)
        self.arrived.add(square)


class NightFilesTest(unittest.TestCase):
    """Each square's night file: waited for before its night textures are made, then drawn
    from."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.near = "{1}_{0}_BI16.dds".format(*texture_at(43.70, 7.25))
        self.edge = "{1}_{0}_BI16.dds".format(*texture_at(43.70, 8.00))  # Nice's and the next

    def tearDown(self):
        self.tmp.cleanup()

    def given(self, files, built):
        """The jobs given at night for ``built``: those of the first pump."""
        from orthostudio.live.nightwork import NightWork

        pools: list[_Pool] = []
        work = NightWork(self.root, None, None, [], log=lambda _: None,
                         make_pool=lambda size: pools.append(_Pool(size)) or pools[-1],
                         files=files)  # fmt: skip
        work.tick((43.70, 7.25), (314, 20.0), lambda: built)
        work._pumped = 0.0
        work.pump()
        return work, [job for _, jobs in pools[0].futures for job in jobs] if pools else []

    def test_a_texture_waits_for_the_night_files_of_its_squares(self):
        files = _Files(self.root / ".night", coming={(43, 7), (43, 8)})
        work, jobs = self.given(files, {self.near: 0, self.edge: 0})
        self.assertEqual(jobs, [])
        self.assertIn((43, 7), files.asked)
        self.assertIn((43, 8), files.asked)
        files.arrive((43, 7))
        work._pumped = 0.0
        work.pump()
        given = [job for _, jobs in work._pool.futures for job in jobs]
        self.assertEqual([job[1] for job in given], [self.near])  # the edge waits for +43+008
        self.assertEqual(given[0][4], str(files.folder_of((43, 7)) / "+43+007.png"))
        self.assertEqual(given[0][7], str(files.folder))
        work.close()
        self.assertTrue(files.closed)

    def test_a_night_file_that_does_not_come_is_waited_for_a_while_only(self):
        """After FILE_WAIT_S, its textures are drawn without it."""
        import time
        from unittest import mock

        from orthostudio.live import nightwork

        files = _Files(self.root / ".night", coming={(43, 7)})
        work, jobs = self.given(files, {self.near: 0})
        self.assertEqual(jobs, [])  # it waits
        later = time.monotonic() + nightwork.FILE_WAIT_S + 1
        with mock.patch.object(nightwork.time, "monotonic", lambda: later):
            work._pumped = 0.0
            work.pump()
        given = [job for _, jobs in work._pool.futures for job in jobs]
        self.assertEqual([(job[1], job[7]) for job in given], [(self.near, None)])  # without it

    def test_one_being_made_when_its_file_comes_is_made_again(self):
        """Drawn without the file that came meanwhile: wanted again, at its level, once it ends."""
        files = _Files(self.root / ".night")
        work, jobs = self.given(files, {self.near: 0})
        self.assertEqual([job[1] for job in jobs], [self.near])
        files.arrive((43, 7))
        work._pumped = 0.0
        work.pump()
        self.assertEqual(work.wanted, {self.near: 0})
        work._pool.finish()
        work._pumped = 0.0
        work.pump()
        self.assertNotIn(self.near, work.made)  # drawn without it: never kept as made
        self.assertEqual(work.running, {self.near: 0})  # given again, now with its file

    def test_without_a_night_file_it_is_drawn_as_before(self):
        files = _Files(self.root / ".night")
        _, jobs = self.given(files, {self.near: 0})
        self.assertEqual([(job[1], job[4], job[7]) for job in jobs], [(self.near, None, None)])
        _, jobs = self.given(None, {self.near: 0})
        self.assertEqual([(job[1], job[4], job[7]) for job in jobs], [(self.near, None, None)])

    def test_a_night_file_without_its_grid_has_none(self):
        """Never the grids of before under a night file's layers."""
        files = _Files(self.root / ".night")
        grids = self.root / "grids"
        grids.mkdir()
        (grids / "+43+007.png").write_bytes(b"grid of before")
        files.arrive((43, 7))
        (files.folder_of((43, 7)) / "+43+007.png").unlink()
        from orthostudio.live.nightwork import NightWork

        work = NightWork(self.root, None, None, [grids], log=lambda _: None, files=files)
        self.assertIsNone(work._grid(43, 7))
        self.assertEqual(work._grid(43, 8), None)
        (grids / "+43+008.png").write_bytes(b"grid of before")
        self.assertEqual(work._grid(43, 8), grids / "+43+008.png")  # no night file: as before

    def test_one_offered_none_is_drawn_as_before(self):
        files = _Files(self.root / ".night")
        folder = files.folder_of((43, 7))
        folder.mkdir(parents=True)
        (folder / "stamp").write_text("")
        _, jobs = self.given(files, {self.near: 0})
        self.assertEqual([(job[4], job[7]) for job in jobs], [(None, None)])

    def test_its_night_file_coming_redraws_its_square_only(self):
        """What a square is drawn from says its night file's world; a square without one says
        what it said before, its night textures kept."""
        from orthostudio.live.nightwork import NightWork

        files = _Files(self.root / ".night")

        def drawn(files):
            work = NightWork(self.root, None, None, [], log=lambda _: None, files=files)
            return work._drawn_from((43, 7)), work._drawn_from((43, 8))

        before = drawn(None)
        self.assertEqual(drawn(files), before)
        files.arrive((43, 7))
        now = drawn(files)
        self.assertNotEqual(now[0], before[0])
        self.assertTrue(now[0].endswith("| night file night=2026-01-01"))
        self.assertEqual(now[1], before[1])

    def test_the_layers_are_read_where_the_texture_is(self):
        """Each chunk of a layer is decoded where the texture needs it."""
        files = self.root / ".night"
        lots = np.zeros((16, 16), np.uint8)
        lots[9:, 9:] = 110
        write_layer(files / "+48+002" / "lots.layer", lots)
        write_layer(files / "+48+002" / "led.layer", np.full((16, 16), 255, np.uint8))
        zoom, side = 12, 64
        x, y = texture_at(48.9, 2.2, zoom)
        x0, y0 = x - 8, y - 8  # the square's middle in the texture's
        got = night.read_layers(files, x0, y0, zoom, side)
        z = 2.0**zoom
        t = (np.arange(side) + 0.5) * 16 / side
        lon = (x0 + t) / z * 360.0 - 180.0
        lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (y0 + t) / z))))
        inside_r = (lat >= 48) & (lat < 49)
        inside_c = (lon >= 2) & (lon < 3)
        rows = np.clip(((49 - lat) * 16).astype(int), 0, 15)
        cols = np.clip(((lon - 2) * 16).astype(int), 0, 15)
        inside = inside_r[:, None] & inside_c[None, :]
        want = np.where(inside, lots[rows[:, None], cols[None, :]] / 255, 0)
        np.testing.assert_allclose(got["lots"], want, atol=1e-6)
        led = np.where(inside, 1.0, night.WHITE_SHARE)
        np.testing.assert_allclose(got["led"], led, atol=1e-6)
        self.assertTrue(inside.any() and not inside.all())
        self.assertEqual(night.read_layers(self.root / "none", x0, y0, zoom, side), {})
        other = self.root / "other" / "+48+002" / "lots.layer"
        write_layer(other, lots)
        raw = bytearray(other.read_bytes())
        raw[16:20] = (1).to_bytes(4, "little")  # a header of another depth: not a layer
        other.write_bytes(raw)
        self.assertEqual(night.read_layers(self.root / "other", x0, y0, zoom, side), {})


class PlanNightTest(unittest.TestCase):
    """The night textures :meth:`Streamer.plan` wants, at night only; a start waits for those
    round it."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from live_helpers import NAMES, make_source
        from orthostudio.live.cache import ChunkCache
        from orthostudio.live.nightwork import NightWork
        from orthostudio.live.streamer import Streamer

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        pack = root / "stream_pack"
        set_up(make_source(root, tile=(45, 6), textures=NAMES), pack, log=lambda _: None)
        self.night = NightWork(pack, None, None, [], log=lambda _: None, make_pool=_Pool)
        self.cache = ChunkCache(root / "c.sqlite")
        self.s = Streamer(pack, self.cache, lambda on: None, workers=1, log=lambda _: None,
                          night=self.night)  # fmt: skip
        self.names = [f"{n}.dds" for n in NAMES]

    def tearDown(self):
        self.cache.close()
        self.tmp.cleanup()

    def fix(self, dlat=0.0):
        from orthostudio.live.geo import parse_texture_name
        from orthostudio.live.streamer import Fix

        lat, lon = parse_texture_name(self.names[0]).center
        return Fix(lat + dlat, lon)

    def levels(self, jobs):
        """The night levels of the textures in ``jobs``, as :meth:`NightWork.want` keeps them."""
        return {n: max(0, lv - max(0, self.s.top_of(n))) for n, (_, lv) in jobs.items()}

    def test_by_day_none_is_wanted(self):
        self.s.plan(self.fix(), x_plane_there=False)
        self.assertEqual(self.night.wanted, {})

    def test_only_what_changes_and_one_made_black_again(self):
        """Made, a night is not wanted again by the next plans; made black (its texture made
        coarser, set to a new size), the next plan wants it again; wanted sharper as the aircraft
        comes closer."""
        self.night.night = True
        far = self.s.plan(self.fix(-1.0), x_plane_there=False)  # 110 km south
        self.night.made.update(self.night.wanted)  # made
        self.night.wanted.clear()
        self.s.plan(self.fix(-1.0), x_plane_there=False)
        self.assertEqual(self.night.wanted, {})
        self.s._night_black(self.names[0])
        self.s.plan(self.fix(-1.0), x_plane_there=False)
        self.assertEqual(self.night.wanted, {self.names[0]: self.levels(far)[self.names[0]]})
        near = self.s.plan(self.fix(), x_plane_there=False)
        self.assertEqual(self.night.wanted, self.levels(near))
        self.assertTrue(all(self.levels(near)[n] < self.levels(far)[n] for n in self.names))

    def test_the_next_start_of_live_has_those_made(self):
        """That of a season before too, its day texture not built again yet; not one whose day
        texture a set-up meanwhile took away, its file gone with it."""
        from orthostudio.live.nightwork import NightWork
        from orthostudio.live.region import _drop_orphan_nights
        from orthostudio.live.streamer import Streamer

        kept, gone = self.names
        self.s.stale.update({kept: 3, gone: 3})
        for name in (kept, gone):
            self.night._job(name, 2, False)
            self.night.made[name] = self.night.lit[name] = 2
            self.night._file(name).parent.mkdir(exist_ok=True)
            self.night._file(name).write_bytes(b"lights")
            (self.s.pack_dir / "textures" / name).write_bytes(b"photo")
        self.s.save()
        (self.s.pack_dir / "textures" / gone).unlink()
        _drop_orphan_nights(self.s.pack_dir)
        night = NightWork(self.s.pack_dir, None, None, [], log=lambda _: None, make_pool=_Pool)
        Streamer(self.s.pack_dir, self.cache, lambda on: None, workers=1, log=lambda _: None,
                 night=night)  # fmt: skip
        self.assertEqual(night.made, {kept: 2})

    def test_a_start_waits_for_the_nights_its_plan_wants_round_it(self):
        lat, lon = self.fix().lat, self.fix().lon
        self.night.start(lat, lon, self.s.built_copy)
        self.night.tick((lat, lon), (314, 20.0), self.s.built_copy)
        jobs = self.s.plan(self.fix(), x_plane_there=False, starting=True)
        self.assertEqual(self.night.start_left(day_left=len(jobs)), len(self.names))
        self.assertEqual(self.night.start_left(day_left=0), len(self.names))


class RoadsOnceTest(unittest.TestCase):
    """The night's one process reads a square's roads once, in a Python of its own, and keeps the
    last few squares'."""

    def test_a_square_read_once(self):
        from pathlib import Path
        from unittest import mock

        from orthostudio.live import nightwork

        reads = []

        def read(path):
            reads.append(str(path))
            return night.Roads.of(grid_of_streets(43.70, 7.25))

        nightwork._ROADS.clear()
        self.addCleanup(nightwork._ROADS.clear)
        squares = [Path(f"Earth nav data/+40+000/+43+{lon:03d}.dsf") for lon in range(12)]
        with mock.patch.object(nightwork, "_read_apart", read):
            first = nightwork.roads_from([squares[0]])
            again = nightwork.roads_from([squares[0]])
            self.assertEqual(len(reads), 1)
            self.assertIs(first[0], again[0])
            nightwork.roads_from(squares)  # more squares than kept: the first ones dropped
            self.assertEqual(len(nightwork._ROADS), nightwork._ROADS_KEPT)
            nightwork.roads_from([squares[-1]])
            self.assertEqual(len(reads), 12)

    def test_a_dsf_that_cannot_be_read_raises(self):
        from orthostudio.errors import OsxpError
        from orthostudio.live.nightwork import read_roads

        with self.assertRaises(OsxpError):
            read_roads("/nowhere/Earth nav data/+40+000/+43+007.dsf")

    def test_read_apart_as_here(self):
        """Nice's square, where X-Plane is installed: the same roads from the Python apart."""
        from pathlib import Path

        from orthostudio.live.nightwork import _read_apart, read_roads

        dsf = (
            Path.home() / "X-Plane 12" / "Global Scenery" / "X-Plane 12 Global Scenery"
            / "Earth nav data" / "+40+000" / "+43+007.dsf"
        )  # fmt: skip
        if not dsf.is_file():
            self.skipTest("no X-Plane 12 Global Scenery here")
        here, apart = read_roads(str(dsf)), _read_apart(dsf)
        self.assertGreater(len(here), 1000)
        for key in ("lon", "lat", "start", "kind", "rural", "box"):
            np.testing.assert_array_equal(getattr(here, key), getattr(apart, key), err_msg=key)


class LeanDrawingTest(unittest.TestCase):
    """The night's process draws without scipy (17 MB it no longer loads), its roads in float32
    from their square's corner, several squares never copied into one (2026-11-10)."""

    def test_the_filters_as_scipy_drew_them(self):
        try:
            from scipy.ndimage import gaussian_filter, zoom
        except ImportError:
            self.skipTest("no scipy to compare with")
        rng = np.random.default_rng(3)
        a = (rng.random((300, 300), dtype=np.float32) ** 20).astype(np.float32)
        for sigma in (1.5, 1.74, 4.0):
            np.testing.assert_allclose(night._blur(a, sigma), gaussian_filter(a, sigma), atol=1e-6)
        small = rng.random((64, 64), dtype=np.float32)
        np.testing.assert_allclose(
            night._zoom_linear(small, 1024), zoom(small, 16, order=1), atol=1e-6
        )
        rgb = rng.random((256, 256, 3), dtype=np.float32)
        np.testing.assert_allclose(
            night._zoom_linear(rgb, 1024), zoom(rgb, (4, 4, 1), order=1), atol=1e-6
        )

    def test_a_point_to_a_centimetre_anywhere(self):
        lon = np.array([179.123456789, 179.987654321])
        lat = np.array([-45.5555555, -45.0000001])
        roads = night.Roads.of([night.Road("residential", False, lon, lat)])
        got_lon, got_lat = roads.points(0)
        self.assertLess(np.abs(got_lon - lon).max() * 111_320, 0.01)
        self.assertLess(np.abs(got_lat - lat).max() * 111_320, 0.01)

    def test_two_squares_drawn_as_one(self):
        west = grid_of_streets(43.70, 6.99, span=0.008)  # a town astride two squares
        east = grid_of_streets(43.70, 7.01, span=0.008)
        x0, y0 = texture_at(43.70, 7.0)
        apart = lights_of([night.Roads.of(west), night.Roads.of(east)], None, x0, y0, 16, 256)
        whole = lights_of(night.Roads.of(west + east), None, x0, y0, 16, 256)
        self.assertGreater(float(whole.sum()), 0.0)
        self.assertLess(abs(float(apart.sum()) / float(whole.sum()) - 1.0), 0.01)


class StartBarTest(unittest.TestCase):
    def test_the_bar_follows_the_count_it_shows(self):
        """Photos 40 % of it by their image pieces, night textures the rest once the photos were
        built. It shows the share done of the count, each part's most seen while wanted as the
        whole: never back, work added holding it, but for the night found, a new whole; never full
        with work left; the night of a start found to be day at the HOLD out of it."""
        from orthostudio.live.streamer import Arrival

        a = Arrival(43.63, 1.37, "LFBO", "plugin", 0.0)
        self.assertEqual(a.progress(1780, 1780, True), 0.0)
        self.assertAlmostEqual(a.progress(890, 890, True), 0.5)
        self.assertAlmostEqual(a.progress(890, 1010, True), 0.5)  # night ones added: held
        self.assertAlmostEqual(a.progress(0, 356, True), 0.9)
        self.assertEqual(a.progress(0, 0, True), 1.0)
        b = Arrival(46.24, 6.11, "LSGG", "click", 0.0)  # its photos all built already
        self.assertEqual(b.progress(0, 0, False), 1.0)
        self.assertEqual(b.progress(0, 8700, True), 0.0)  # then its night, known at the HOLD
        self.assertAlmostEqual(b.progress(0, 4350, True), 0.5)
        c = Arrival(46.24, 6.11, "LSGG", "click", 0.0)  # night by the time saved, unsure
        self.assertEqual(c.progress(1000, 8744, True), 0.0)
        self.assertEqual(c.progress(1000, 0, False), 0.0)  # day at the HOLD: its photos alone
        self.assertAlmostEqual(c.progress(500, 0, False), 0.5)
        d = Arrival(43.66, 7.22, "LFMN", "plugin", 0.0)  # its nights made, 6 photos still to come
        d.progress(8, 1000, True)
        self.assertEqual(d.progress(6, 0, True), 0.99)  # not 100 % with work left

    def test_the_bar_never_goes_back_nor_fills_with_squares_left(self):
        """Work added holds the bar, never taking it back; never full while squares round the
        start have files not made yet."""
        from orthostudio.live.streamer import Arrival

        a = Arrival(46.24, 6.11, "LSGG", "click", 0.0)
        self.assertEqual(a.progress(60, 0, False, 11), 0.0)
        self.assertEqual(a.progress(30, 0, False), 0.5)
        self.assertEqual(a.progress(300, 0, False), 0.5)  # work added: held
        self.assertEqual(a.progress(0, 0, False, 1), 0.99)  # its files
        self.assertEqual(a.progress(0, 0, False), 1.0)

    def test_a_start_waits_for_its_nights_only_while_they_can_come(self):
        """The one rule of start_left and of the bar's night part: a start, at night, the night's
        processes working, not given up; with the processes lost, the bar stood at 90 % with every
        photo still to build (the review of 2026-11-11)."""
        from types import SimpleNamespace

        from orthostudio.live.nightwork import NightWork

        def start_night(**change):
            state = {"start_at": (46.2, 6.1), "night": True, "gave_up": False, "broken": False}
            return NightWork.start_night.fget(SimpleNamespace(**{**state, **change}))

        self.assertTrue(start_night())
        for change in ({"broken": True}, {"gave_up": True}, {"night": False}, {"start_at": None}):
            with self.subTest(**change):
                self.assertFalse(start_night(**change))

    def test_the_count_the_start_shows_is_the_bar_s(self):
        """The bar is worked out from the count shown, night textures in it."""
        from types import SimpleNamespace

        from orthostudio.live.streamer import Arrival, start_count

        night = SimpleNamespace(left=600, start_night=True, night=True)
        night.tick = lambda at, when, built: None
        night.start_left = lambda day_left: night.left
        day = SimpleNamespace(left=400)
        s = SimpleNamespace(
            night=night,
            urgent_left=lambda: day.left,
            urgent_building=lambda: 0,
            built_copy=lambda: {},
            squares_left=lambda *points: 0,
            grounds_left=lambda *points: 0,
            stalled_s=lambda: 0.0,
        )
        a = Arrival(43.63, 1.37, "LFBO", "plugin", 0.0)
        self.assertEqual(start_count(s, a, 0.0, fresh=True)["progress"], 0.0)
        day.left, night.left = 0, 250
        shown = start_count(s, a, 1.0, fresh=True)
        self.assertEqual((shown["left"], shown["night"], shown["progress"]), (250, 250, 0.75))

    def test_a_start_stalled_after_its_night_textures(self):
        """No piece for STALL_S: NIGHT_WAIT_S at most, then stalled."""
        from types import SimpleNamespace

        from orthostudio.live.streamer import STALL_S, Arrival, start_count

        asked: list[int] = []
        night = SimpleNamespace(left=600, start_night=True, night=True)
        night.tick = lambda at, when, built: None
        night.start_left = lambda day_left: (asked.append(day_left), night.left)[1]
        quiet = [0.0]
        s = SimpleNamespace(
            night=night,
            urgent_left=lambda: 400,
            urgent_building=lambda: 0,
            built_copy=lambda: {},
            squares_left=lambda *points: 0,
            grounds_left=lambda *points: 0,
            stalled_s=lambda: quiet[0],
        )
        a = Arrival(46.24, 6.11, "LSGG", "plugin", 0.0)
        self.assertFalse(start_count(s, a, 0.0, fresh=True)["stalled"])
        self.assertEqual(asked[-1], 400)
        quiet[0] = STALL_S + 1
        shown = start_count(s, a, 1.0, fresh=True)
        self.assertEqual(asked[-1], 0)
        # the night textures left, as every screen says them (left, building, night)
        self.assertEqual((shown["left"], shown["building"], shown["night"]), (600, 600, 600))
        self.assertFalse(shown["stalled"] or shown["ready"])
        night.left = 0  # made, or NIGHT_WAIT_S passed
        self.assertTrue(start_count(s, a, 2.0, fresh=True)["stalled"])

    def test_a_night_beginning_at_the_hold_plans_the_start_again(self):
        """Night found as X-Plane loads the start (the time the plugin read): the start planned
        again at once, its night textures counted in the same count, never stalled before."""
        from types import SimpleNamespace

        from orthostudio.live.streamer import STALL_S, Arrival, start_count

        night = SimpleNamespace(left=0, start_night=True, night=False)
        night.tick = lambda at, when, built: setattr(night, "night", True)
        night.start_left = lambda day_left: night.left
        planned: list[tuple] = []

        def plan(fix, x_plane_there=True, starting=False):
            planned.append((round(fix.lat, 2), round(fix.lon, 2), x_plane_there, starting))
            night.left = 7  # the night textures it wants round the start

        s = SimpleNamespace(
            night=night,
            urgent_left=lambda: 400,
            urgent_building=lambda: 0,
            built_copy=lambda: {},
            squares_left=lambda *points: 0,
            grounds_left=lambda *points: 0,
            stalled_s=lambda: STALL_S + 1,
            plan=plan,
        )
        a = Arrival(46.24, 6.11, "LSGG", "plugin", 0.0, held_time=(330, 21.0))
        shown = start_count(s, a, 0.0, fresh=True)
        self.assertEqual(planned, [(46.24, 6.11, False, True)])
        self.assertEqual((shown["left"], shown["building"], shown["night"]), (7, 7, 7))
        self.assertFalse(shown["stalled"] or shown["ready"])
        start_count(s, a, 1.0, fresh=True)
        self.assertEqual(len(planned), 1)  # once, as the night begins


class NightWordsTest(unittest.TestCase):
    """Once the photos are built, the loading window says night textures (the user,
    2026-11-11: « possible de mettre "Night textures to build" ? »)."""

    def test_the_plugin_is_told_how_many_are_night_ones(self):
        from orthostudio.live.gate import _wait_line

        line = _wait_line(12, "LSGG", 0.5, 30.0, 0.0, "en", building=12, night=12)
        self.assertIn(" night=12 ", line)
        self.assertEqual(line.split(" at=")[1], "LSGG")  # at= stays last
        # 0 said too: the plugin keeps the last value it read (the review of 2026-11-11)
        self.assertIn(" night=0 ", _wait_line(4, "LSGG", 0.5, 30.0, 0.0, "en", building=4))

    def test_the_pause_window_says_night_textures(self):
        from orthostudio.live.pause_window import lines

        self.assertEqual(
            lines("LSGG", 7, 7, 0.0, 40.0, "en", night=7)[1],
            "7 night textures to build  -  40 s",
        )
        self.assertEqual(
            lines("LSGG", 7, 7, 0.0, 40.0, "fr", night=7)[1],
            "7 textures de nuit à construire  -  40 s",
        )
        self.assertNotIn("night", lines("LSGG", 9, 2, 3.0, 40.0, "en", night=7)[1])


# --- the review of 2026-11-11: what it found, mended


class ReviewTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.said: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_a_roads_read_that_worked_is_kept(self):
        """A failure kept as a square without roads left it dark for good (the review of
        2026-11-11): one that raises is read again the next time, whatever the error."""
        from unittest import mock

        from orthostudio.dsf import xp12
        from orthostudio.errors import OsxpError
        from orthostudio.live import nightwork

        dsf = self.root / "+43+007.dsf"
        dsf.write_bytes(b"dsf")
        pack = self.root / "pack"
        for error in (MemoryError(), OsxpError("DSF_SOURCE_DECOMPRESS_FAILED")):
            failing = mock.patch.object(xp12, "read_global_scenery_dsf", side_effect=error)
            with failing, self.assertRaises(type(error)):
                nightwork._roads_of(dsf, pack, apart=False)
            self.assertEqual(list((pack / nightwork.ROADS_FOLDER).glob("*.npz")), [])
        with mock.patch.object(nightwork, "read_roads", lambda path: night.Roads.empty()):
            self.assertEqual(len(nightwork._roads_of(dsf, pack, apart=False)), 0)
        self.assertEqual(len(list((pack / nightwork.ROADS_FOLDER).glob("*.npz"))), 1)
        with self.assertRaises(FileNotFoundError):  # X-Plane's disk gone for a while
            nightwork._roads_of(self.root / "+44+007.dsf", pack)

    def test_lights_keep_their_colour_in_the_file(self):
        from orthostudio.live.imaging import encode_bc1

        x, y = texture_at(43.70, 7.27)
        streets = [night.Roads.of(grid_of_streets(43.70, 7.27, span=0.03))]
        lights = lights_of(streets, None, x, y, 16, 1024, seed=1)
        turned = 0
        for level in night.lit_levels(night.night_rgb(lights, 0.75))[:3]:
            side = level.shape[0]
            plain = decode_bc1(encode_bc1(level), side).astype(int)
            warm = decode_bc1(night.warm_bc1(encode_bc1(level)), side).astype(int)
            turned += int((plain[..., 1] > plain[..., 0] + 1).sum())
            self.assertEqual(int((warm[..., 1] > warm[..., 0] + 1).sum()), 0, side)
            self.assertEqual(int((warm[..., 2] > warm[..., 0] + 1).sum()), 0, side)
            red, green, blue = (warm[..., ch] for ch in range(3))
            olive = green - blue > 0.75 * (red - blue) + 5
            self.assertEqual(int(olive.sum()), 0, side)
            self.assertLess(np.abs(warm - plain).mean(), 0.2, side)
            low = level.max(axis=-1)
            self.assertEqual(int(((low > 0) & (low < night.FLOOR)).sum()), 0, side)
        self.assertGreater(turned, 0)

    def test_night_lights_off_take_the_night_files_away(self):
        import json

        from orthostudio.live.names import NightPool
        from orthostudio.live.nightwork import ROADS_FOLDER
        from orthostudio.live.pack import MARKER
        from orthostudio.live.region import NIGHT_FOLDER, NIGHT_NEUTRAL, set_night

        pack = self.root / "pack"
        set_night(pack, True, log=self.said.append)
        (pack / NIGHT_FOLDER).mkdir(parents=True)
        (pack / NIGHT_FOLDER / "23904_34080_BI16_LIT.dds").write_bytes(b"lit")
        (pack / ROADS_FOLDER).mkdir(parents=True)
        (pack / ROADS_FOLDER / "a-1.npz").write_bytes(b"roads")
        (pack / NIGHT_NEUTRAL).write_bytes(b"black")
        copy = NightPool(pack).path(copy=1)  # past NTFS's 1,023 names
        copy.write_bytes(b"black")
        record = pack / MARKER  # the textures' record: those lit forgotten with them
        record.write_text(json.dumps({"textures": {"a": 0}, "lit": {"a": 0}}))
        self.assertTrue(any((pack / NIGHT_FOLDER).iterdir()))
        set_night(pack, False, log=self.said.append)
        self.assertEqual(json.loads(record.read_text()), {"textures": {"a": 0}, "lit": {}})
        self.assertFalse(
            any((pack / NIGHT_FOLDER).iterdir()) if (pack / NIGHT_FOLDER).exists() else False
        )
        self.assertFalse((pack / ROADS_FOLDER / "a-1.npz").exists())
        self.assertFalse((pack / NIGHT_NEUTRAL).exists())
        self.assertFalse(copy.exists())

    def test_night_textures_of_the_size_of_before_go_at_a_start(self):
        """They stay while X-Plane runs, and are deleted and made again once it is closed."""
        from orthostudio.live.nightwork import ROADS_FOLDER
        from orthostudio.live.region import NIGHT_FOLDER, NIGHT_SMALLER, night_smaller, set_night

        pack = self.root / "pack"
        set_night(pack, True, log=self.said.append)
        self.assertFalse(night_smaller(pack))
        (pack / NIGHT_FOLDER).mkdir(parents=True)
        lit = pack / NIGHT_FOLDER / "23904_34080_BI16_LIT.dds"
        lit.write_bytes(b"lit")
        (pack / "terrain").mkdir()
        (pack / "terrain" / "23904_34080_BI16.ter").write_bytes(b"A")
        (pack / NIGHT_SMALLER).write_bytes(b"black")
        roads = pack / ROADS_FOLDER / "a-1.npz"
        roads.parent.mkdir(parents=True)
        roads.write_bytes(b"roads")
        self.assertTrue(night_smaller(pack))
        set_night(pack, True, log=self.said.append, xplane_running=lambda: True)
        self.assertTrue(lit.exists())
        set_night(pack, True, log=self.said.append)
        self.assertFalse(lit.exists())
        self.assertFalse(night_smaller(pack))
        self.assertTrue(roads.exists())  # the same whatever the size
        self.assertEqual(list((pack / "terrain").glob("*.ter")), [])  # made again, X-Plane there

    def test_a_reset_puts_back_black_every_night_the_record_counts(self):
        """One lit over a neutral texture (Windows refused it black) was left lit, uncounted (the
        review of 2026-11-11)."""
        import json
        import os

        from orthostudio.live.names import night_name
        from orthostudio.live.pack import MARKER, copies_in
        from orthostudio.live.region import NIGHT_FOLDER, NIGHT_NEUTRAL, reset_built

        pack = self.root / "pack"
        (pack / NIGHT_FOLDER).mkdir(parents=True)
        (pack / NIGHT_NEUTRAL).parent.mkdir(parents=True, exist_ok=True)
        (pack / NIGHT_NEUTRAL).write_bytes(b"black")
        lit = pack / NIGHT_FOLDER / night_name("23904_34080_BI16.dds")
        lit.write_bytes(b"lit")
        (pack / MARKER).write_text(json.dumps({"lit": {"23904_34080_BI16.dds": 0}}))
        reset_built(pack, log=self.said.append)
        self.assertTrue(os.path.samefile(lit, pack / NIGHT_NEUTRAL))
        # the copies read back only from the record saved with them, not one an older Live wrote
        self.assertEqual(copies_in({"copied": ["a"], "copied_with": "t", "updated": "t"}), ["a"])
        self.assertEqual(copies_in({"copied": ["a"], "copied_with": "t", "updated": "u"}), [])

    def test_a_start_removes_the_night_s_half_written_files(self):
        from orthostudio.live.nightwork import ROADS_FOLDER
        from orthostudio.live.region import NIGHT_FOLDER, TEMP_PREFIX, remove_temps

        pack = self.root / "pack"
        (pack / NIGHT_FOLDER).mkdir(parents=True)
        (pack / ROADS_FOLDER).mkdir(parents=True)
        (pack / "terrain").mkdir(parents=True)
        half = [
            pack / NIGHT_FOLDER / f"{TEMP_PREFIX}a",
            pack / ROADS_FOLDER / ".+43+007-1.123.tmp",
            pack / ROADS_FOLDER / "+43+007-1.lock",
            pack / "terrain" / f"{TEMP_PREFIX}1-a.ter",  # a land written again without its night
        ]
        kept = [pack / NIGHT_FOLDER / "a_LIT.dds", pack / ROADS_FOLDER / "+43+007-1.npz"]
        for f in half + kept:
            f.write_bytes(b"x")
        self.assertEqual(remove_temps(pack), 4)
        self.assertEqual([f.exists() for f in half + kept], [False] * 4 + [True] * 2)


class RoadsReadTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_dsf_that_cannot_be_read_is_read_once_a_job(self):
        """Read again for each texture of a job: minutes. Kept for the flight's one process, a
        passing failure left the square dark for the flight (the review of 2026-11-11)."""
        from pathlib import Path
        from unittest import mock

        from orthostudio.live import nightwork

        nightwork._ROADS.clear()
        self.addCleanup(nightwork._ROADS.clear)
        reads = []

        def failing(path, pack, apart):
            reads.append(path)
            raise OSError("cannot read")

        with mock.patch.object(nightwork, "_roads_of", failing):
            for _ in range(3):
                with self.assertRaises(OSError):
                    nightwork.roads_from([Path("+43+007.dsf")], self.root)
            self.assertEqual(len(reads), 1)
            self.assertIsNone(nightwork._ROADS["+43+007.dsf"].__traceback__)  # not its memory
            nightwork.night_batch([])  # the job ended
            with self.assertRaises(OSError):
                nightwork.roads_from([Path("+43+007.dsf")], self.root)
        self.assertEqual(len(reads), 2)

    def test_a_damaged_roads_file_is_read_again(self):
        from orthostudio.live.nightwork import _load_roads

        file = self.root / "+43+007-1.npz"
        file.write_bytes(b"")  # cut short by a power cut
        self.assertIsNone(_load_roads(file))

    def test_a_lock_is_waited_for_from_its_own_time(self):
        """One left by a process that died (a team whose process died: Python ends the others
        with it) is not waited for."""
        import os
        import time

        from orthostudio.live.nightwork import ROADS_LOCK_S, _lock_square

        file = self.root / "square.npz"
        lock = file.with_suffix(".lock")
        lock.write_text("")
        old = time.time() - ROADS_LOCK_S - 1
        os.utime(lock, (old, old))
        t0 = time.monotonic()
        self.assertIsNone(_lock_square(file))
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_the_roads_kept_within_their_share(self):
        import os

        from orthostudio.live.nightwork import prune_roads

        for i in range(5):
            f = self.root / f"+43+00{i}-1.npz"
            f.write_bytes(b"x" * 1000)
            os.utime(f, (1000 + i, 1000 + i))
        self.assertEqual(prune_roads(self.root, 2500), 2000)
        self.assertEqual(sorted(f.name for f in self.root.glob("*.npz")),
                         ["+43+003-1.npz", "+43+004-1.npz"])  # fmt: skip


class NightDiskTest(unittest.TestCase):
    def test_each_texture_counts_its_night_with_it(self):
        from orthostudio.live.evict import held_bytes, night_bytes, texture_bytes

        for level, top in ((0, 0), (4, 0), (1, 1), (-1, -1)):
            night = level - max(0, top)
            both = held_bytes("a", level, top, {"a": night}) - texture_bytes(level, top)
            self.assertEqual(both, night_bytes(night))
        self.assertLess(night_bytes(0), texture_bytes(0) * 0.26)  # half its side: a quarter
        self.assertEqual(held_bytes("a", 9, 0), 0)  # neutral: nothing

    def test_one_count_worked_out_in_one_place_ready_with_its_nights(self):
        """Live's window said ready, or nothing, while X-Plane waited for 8,700 night textures,
        and its count stood still once X-Plane was let go (the review of 2026-11-11)."""
        from types import SimpleNamespace

        from orthostudio.live.streamer import COUNT_EVERY_S, Arrival, start_count

        night = SimpleNamespace(start_night=True, left=8700, when=None, night=True)
        night.tick = lambda at, when, built: setattr(night, "when", when)
        night.start_left = lambda day_left: night.left
        s = SimpleNamespace(
            night=night,
            urgent_left=lambda: 0,
            urgent_building=lambda: 0,
            built_copy=lambda: {},
            squares_left=lambda *points: 0,
            grounds_left=lambda *points: 0,
            stalled_s=lambda: 0.0,
        )
        a = Arrival(46.24, 6.11, "LSGG", "plugin", 0.0, held_time=(171, 15.5))
        self.assertEqual(start_count(s, a, 100.0)["left"], 8700)  # its photos built: not ready
        self.assertEqual(night.when, (171, 15.5))  # the start's time, as the plugin read it
        night.left = 0
        self.assertEqual(start_count(s, a, 100.5)["left"], 8700)  # the window: once a second
        self.assertEqual(start_count(s, a, 100.5, fresh=True)["left"], 0)  # the plugin: as it is
        night.left = 3
        self.assertEqual(start_count(s, a, 100.5 + COUNT_EVERY_S)["left"], 3)

    def test_the_roads_share_never_more_than_they_keep(self):
        """A fixed share of a 200 GB space set 10 GB aside for 1 GB of roads (the review of
        2026-11-11)."""
        from types import SimpleNamespace

        from orthostudio.live.nightwork import ROADS_KEPT_MB
        from orthostudio.live.streamer import ROADS_SHARE, Streamer

        for space in (20 * 10**9, 200 * 10**9):
            s = SimpleNamespace(disk_budget=space, cache_budget=0, _cache_size=0)
            s.night = SimpleNamespace(roads_cap=0)
            textures = Streamer.texture_budget(s)
            cap = min(int(space * ROADS_SHARE), ROADS_KEPT_MB * 10**6)
            self.assertEqual((s.night.roads_cap, textures), (cap, space - cap))

    def test_a_texture_set_to_a_new_size_has_its_night_follow(self):
        """Left as it was, counted from the old file's top, X-Plane read a hole there, black,
        until the next night (the review of 2026-11-11)."""
        from types import SimpleNamespace

        from orthostudio.live.streamer import Streamer

        said = []
        night = SimpleNamespace(back_to_black=lambda name: said.append(("black", name)))
        s = SimpleNamespace(
            built={"a.dds": 0}, night=night, log=print, copied_up={"a.dds"}, water={"a.dds": 0}
        )
        s._night_black = lambda name: Streamer._night_black(s, name)
        Streamer._refit(s, "a.dds", 1)
        self.assertEqual((s.built, s.copied_up), ({"a.dds": 1}, set()))  # written again: no copy
        self.assertEqual(said, [("black", "a.dds")])  # its night black
        Streamer._refit(s, "neutral.dds", 1)  # not built: nothing of its own
        self.assertEqual(len(said), 1)

    def test_only_what_a_file_holds_is_counted(self):
        """A texture's night counted once it holds lights, its 8192 px copy once made: counted
        for all, the night took half of Windows' space by day before any was made, and a copy,
        33 MB, went uncounted (the review of 2026-11-11)."""
        from orthostudio.live.evict import night_bytes, pick, texture_bytes, usage

        built = {"day": 0, "lit": 0, "copied": 0}
        tops = {"day": 0, "lit": 0, "copied": -1}.get
        day_only = usage(built, tops)
        self.assertEqual(day_only, 2 * texture_bytes(0) + texture_bytes(0, -1))  # by day: no night
        both = usage(built, tops, lit={"lit": 0}, copied={"copied"})
        copy = texture_bytes(-1, -1) - texture_bytes(0, -1)
        self.assertEqual(both - day_only, night_bytes(0) + copy)
        # made coarser, a texture frees its night and its copy with it
        coarser = pick(built, {"copied": 1.0}, lambda n: n == "copied", both - 1, tops,
                       lit={"lit": 0}, copied=["copied"])  # fmt: skip
        self.assertEqual(coarser, [("copied", 4)])

    def test_a_night_counted_on_its_own_made_black_as_a_256_px_texture_goes_neutral(self):
        """A night texture counted on its own: over the disk budget made black where a 256 px
        texture goes back to the neutral clone (beyond 300 km, not queued nor being built), those
        behind first."""
        from orthostudio.live.evict import night_bytes, pick, texture_bytes, usage
        from orthostudio.live.region import NEUTRAL_LEVEL

        built = {"day.dds": 4}
        lit = {"stale.dds": 0, "behind.dds": 1, "day.dds": 4}
        total = usage(built, None, lit)
        self.assertEqual(total, texture_bytes(4) + night_bytes(0) + night_bytes(1) + night_bytes(4))
        anywhere = pick(built, {}, lambda n: False, total // 2, neutral=lambda n: n != "day.dds",
                        behind=lambda n: n == "behind.dds", lit=lit)  # fmt: skip
        self.assertEqual(anywhere, [("behind.dds", NEUTRAL_LEVEL), ("stale.dds", NEUTRAL_LEVEL)])
        in_reach = pick(built, {}, lambda n: False, total // 2, neutral=lambda n: False, lit=lit)
        self.assertEqual(in_reach, [])

    def test_a_night_counted_by_itself_its_texture_built_or_stale(self):
        """Counted with their built texture only, a season's change left every night out (the
        review of 2026-11-11); a copy only where the file is built from the level it copies."""
        from orthostudio.live.evict import held_bytes, night_bytes, texture_bytes, usage

        self.assertEqual(usage({}, lit={"stale.dds": 0}), night_bytes(0))
        self.assertEqual(held_bytes("a", 4, -1, None, {"a"}), texture_bytes(4, -1))
        self.assertEqual(held_bytes("a", 0, -1, None, {"a"}), texture_bytes(-1, -1))

    def test_night_lights_off_under_x_plane_its_nights_counted_and_followed(self):
        """Turned off while X-Plane ran: the night textures made before stayed on the disk,
        neither counted nor made black with their day texture (the review of 2026-11-11). The
        night follows the pack's terrain files; the settings only say whether more are made."""
        import tempfile
        from pathlib import Path

        from orthostudio.live.nightwork import NightWork

        with tempfile.TemporaryDirectory() as tmp:
            work = NightWork(Path(tmp), None, None, [], log=lambda _: None, lights=False)
            work.lit = {"a.dds": 0}
            work.tick((43.70, 7.25), (314, 20.0), lambda: {"a.dds": 0})  # night in X-Plane
            self.assertFalse(work.night)  # none made
            work.back_to_black("a.dds")
            self.assertEqual(work.lit, {})  # followed: black, no longer counted

    def test_a_count_of_a_whole_flight_s_textures_in_milliseconds(self):
        """The record's lists looked up by name took 2.5 s for 28,800 night textures, every 3 s,
        in Live's own process (the reviews of 2026-11-11)."""
        import time

        from orthostudio.live.evict import usage

        built = {f"{i}.dds": 4 for i in range(30000)}
        lit = {f"{i}.dds": 2 for i in range(25000)}
        t = time.perf_counter()
        usage(built, lambda _: 0, lit, list(built)[:5000])
        self.assertLess(time.perf_counter() - t, 0.5)

    def test_a_file_counted_as_the_disk_takes_it(self):
        """In the disk's own steps, NTFS's and APFS's."""
        from orthostudio.live.evict import file_bytes
        from orthostudio.live.region import NIGHT_TOP

        ntfs = [file_bytes(NIGHT_TOP, NIGHT_TOP + k, 65536) for k in (4, 1)]
        self.assertEqual(ntfs, [131072, 786432])
        apfs = [file_bytes(NIGHT_TOP, NIGHT_TOP + k, 4096) for k in range(5)]
        self.assertEqual(apfs, [2797568, 704512, 180224, 49152, 16384])

    def test_a_start_s_count_is_what_every_display_shows(self):
        """Live's window said 0 textures to build at 100 % while the plugin counted the night
        ones (the review of 2026-11-11)."""
        from orthostudio.live.streamer import Arrival

        a = Arrival(43.70, 7.25, "LFMN", "plugin", 0.0)
        shown = a.count(0, 0, 8700, 0.4, squares=3)
        self.assertEqual(
            shown,
            {
                "left": 8700,
                "building": 8700,
                "night": 8700,
                "progress": 0.4,
                "squares": 3,
                "ready": False,
                "stalled": False,
            },
        )
        self.assertIs(a.shown, shown)


class NightLookTest(unittest.TestCase):
    """The lamps' look, and the brightness Live's textures are shown at."""

    def test_a_light_too_bright_keeps_its_colour(self):
        rgb = np.array([[[2.0, 1.4, 0.72], [0.5, 0.25, 0.1], [-0.1, 0.0, 0.3]]], np.float32)
        got = night._keep_tint(rgb.copy())
        np.testing.assert_allclose(got[0, 0], [1.0, 0.7, 0.36], atol=1e-6)
        np.testing.assert_allclose(got[0, 1], [0.5, 0.25, 0.1], atol=1e-6)
        np.testing.assert_allclose(got[0, 2], [0.0, 0.0, 0.3], atol=1e-6)

    def test_a_lamp_stays_small(self):
        """The lamps of a lone street seen near stay small."""
        x0, y0 = texture_at(43.70, 7.27, 16)
        s, w, n, e = night._bounds(x0, y0, 16)
        lat = (s + n) / 2
        street = night.Road("residential", False, np.array([w, e]), np.array([lat, lat]))
        rgb = lights_of([street], None, x0, y0, 16, 1024, seed=1)
        lit = rgb.max(axis=-1)
        peaks = (lit > 0.9 * lit.max()).astype(int)
        self.assertGreater(int(peaks.sum()), 3)
        blocks = peaks[:-1, :-1] + peaks[1:, :-1] + peaks[:-1, 1:] + peaks[1:, 1:]
        self.assertLess(int(blocks.max()), 4)

    def test_live_s_terrain_files_name_their_night_at_its_brightness(self):
        from orthostudio.live.names import with_night
        from orthostudio.textures.ter import LIVE_LUMINANCE

        ter = b"A\n800\nTERRAIN\n\nBASE_TEX_NOWRAP ../textures/1_2_BI16.dds\nNO_ALPHA\n"
        got = with_night(ter, "1_2_BI16_LIT.dds").decode("ascii").splitlines()
        i = got.index("LIT_TEX_NOWRAP ../textures_night/1_2_BI16_LIT.dds")
        self.assertEqual(got[i + 1], f"LUMINANCE {LIVE_LUMINANCE}")
