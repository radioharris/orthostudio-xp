# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The map of where a night texture may hold a light (orthostudio.live.nightmap)."""

from __future__ import annotations

import gzip
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from live_helpers import texture_at
from orthostudio.live import nightmap
from orthostudio.live.geo import Texture

SIDE = nightmap.SIDE


def texture_of(row: int, col: int, zoom: int = 16) -> str:
    """The name of the texture in this row and column of its zoom."""
    return Texture(row * 16, col * 16, "BI", zoom).dds_name


class WorldTest(unittest.TestCase):
    def test_the_app_s_map_lights_towns_and_leaves_the_sea_and_the_desert(self):
        self.assertIsNotNone(nightmap.read_map())
        for lat, lon, lit in (
            (48.85, 2.35, True),  # Paris
            (34.05, -118.25, True),  # Los Angeles
            (-33.87, 151.21, True),  # Sydney
            (69.65, 18.95, True),  # Tromso
            (-16.85, 179.98, True),  # Taveuni, by the date line
            (46.71, -123.09, True),  # a road of Washington, in X-Plane's Demo Areas alone
            (45.0, -30.0, False),  # the Atlantic
            (23.0, 10.0, False),  # the Sahara
            (75.0, -40.0, False),  # Greenland's ice
        ):
            for zoom in (14, 16, 18):
                x, y = texture_at(lat, lon, zoom)
                with self.subTest(lat=lat, lon=lon, zoom=zoom):
                    name = Texture(y, x, "BI", zoom).dds_name
                    self.assertIs(nightmap.may_hold_light(name), lit)


class MapTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "nightmap.gz"
        patch = mock.patch.object(nightmap, "NIGHT_MAP", self.file)
        patch.start()
        self.addCleanup(self._forget)
        self.addCleanup(patch.stop)
        self._forget()

    @staticmethod
    def _forget():
        nightmap.read_map.cache_clear()
        nightmap.may_hold_light.cache_clear()

    def lay(self, *lit: tuple[int, int]) -> bytes:
        """Write a map with a light in these textures alone, and return its bytes."""
        bits = np.zeros((SIDE, SIDE), bool)
        for row, col in lit:
            bits[row, col] = True
        data = gzip.compress(np.packbits(bits).tobytes(), 1)
        self.file.write_bytes(data)
        self._forget()
        return data

    def test_a_texture_is_where_the_map_says(self):
        self.lay((1500, 2093), (0, 0), (SIDE - 1, SIDE - 1))
        for row, col in ((1500, 2093), (0, 0), (SIDE - 1, SIDE - 1)):
            self.assertTrue(nightmap.may_hold_light(texture_of(row, col)))
        for row, col in ((1500, 2092), (1500, 2094), (1499, 2093), (2093, 1500), (0, 1)):
            self.assertFalse(nightmap.may_hold_light(texture_of(row, col)))

    def test_a_finer_texture_takes_the_answer_of_the_one_it_lies_in(self):
        self.lay((1500, 2093))
        self.assertTrue(nightmap.may_hold_light(texture_of(3001, 4186, 17)))
        self.assertTrue(nightmap.may_hold_light(texture_of(6003, 8375, 18)))
        self.assertFalse(nightmap.may_hold_light(texture_of(3002, 4186, 17)))
        self.assertFalse(nightmap.may_hold_light(texture_of(6003, 8376, 18)))

    def test_a_wider_texture_has_a_light_where_one_of_its_parts_has(self):
        self.lay((1501, 2093))
        for zoom in (15, 14, 12):
            n = 16 - zoom
            with self.subTest(zoom=zoom):
                self.assertTrue(nightmap.may_hold_light(texture_of(1501 >> n, 2093 >> n, zoom)))
                self.assertFalse(
                    nightmap.may_hold_light(texture_of(1501 >> n, (2093 >> n) + 1, zoom))
                )

    def test_in_doubt_every_texture_may_hold_a_light(self):
        rows = np.random.default_rng(1).integers(6, SIDE, 3000)
        whole = self.lay(*((int(row), int(row) * 7 % SIDE) for row in rows))
        self.assertFalse(nightmap.may_hold_light(texture_of(5, 5)))
        flipped = bytearray(whole)
        flipped[len(whole) // 2] ^= 1
        for why, data in {
            "cut": whole[: len(whole) // 2],
            "one bit changed": bytes(flipped),
            "empty": b"",
            "another file": b"not a map",
            "another size": gzip.compress(bytes(100)),
        }.items():
            with self.subTest(why):
                self.file.write_bytes(data)
                self._forget()
                self.assertIsNone(nightmap.read_map())
                self.assertTrue(nightmap.may_hold_light(texture_of(5, 5)))
        self.file.unlink()
        self._forget()
        self.assertTrue(nightmap.may_hold_light(texture_of(5, 5)))

    def test_the_map_lost_in_flight_changes_nothing(self):
        self.lay((7, 7))
        self.assertTrue(nightmap.may_hold_light(texture_of(7, 7)))
        self.file.unlink()
        self.assertFalse(nightmap.may_hold_light(texture_of(5, 5)))


if __name__ == "__main__":
    unittest.main()
