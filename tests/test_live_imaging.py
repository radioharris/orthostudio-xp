# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The imagery sources (OrthoStudio XP's), decoding, levels and BC1."""

import io
import math
import struct
import unittest
from pathlib import Path

from live_helpers import bc1_texel
from orthostudio.live.providers import (
    Provider,
    cache_key,
    covers,
    fallback_for,
    listing,
    no_imagery,
    quadkey,
    registry,
    tile_url,
)

try:
    import ispc_texcomp
    import numpy as np
    from PIL import Image
except ImportError:  # pragma: no cover - outside the project's environment
    np = None


class ProvidersTest(unittest.TestCase):
    def test_quadkey(self):
        # Microsoft's example: tile (3, 5) at level 3 is quadkey 213
        self.assertEqual(quadkey(3, 5, 3), "213")
        self.assertEqual(quadkey(16968, 11760, 15), "120221223221000")

    def test_urls(self):
        template = "https://t{switch:a,b}.example/{zoom}/{x}/{y}/{quadkey}"
        p = Provider(code="T", url_template=template, max_zl=19)
        self.assertEqual(tile_url(p, 3, 5, 3), "https://ta.example/3/3/5/213")  # (3 + 5) % 2 = 0
        self.assertEqual(tile_url(p, 3, 4, 3), "https://tb.example/3/3/4/211")
        bi = registry()["BI"]
        self.assertTrue(
            tile_url(bi, 16968, 11760, 15).startswith(
                "https://ecn.t0.tiles.virtualearth.net/tiles/a120221223221000.jpeg"
            )
        )
        # the same piece, another server
        self.assertTrue(tile_url(bi, 16968, 11760, 15, shift=1).startswith("https://ecn.t1."))

    def test_no_imagery(self):
        bi = registry()["BI"]
        self.assertTrue(no_imagery(bi, {"x-ve-tile-info": "no-tile"}))
        self.assertFalse(no_imagery(bi, {"Content-Type": "image/jpeg"}, b"a photo"))

    def test_osxp_sources_and_bing_beyond_a_country(self):
        sources = registry()
        self.assertEqual(next(iter(sources)), "BI")  # OrthoStudio XP's order: Bing Maps first
        self.assertIsNone(fallback_for(sources["BI"]))
        self.assertIsNone(fallback_for(sources["Arc"]))  # the whole world: nothing beyond
        spain = sources["SP"]
        self.assertEqual(fallback_for(spain).code, "BI")
        self.assertTrue(covers(spain, *_tile(40.42, -3.70, 16), 16))  # Madrid
        self.assertFalse(covers(spain, *_tile(45.76, 4.84, 16), 16))  # Lyon
        self.assertEqual(cache_key("BI"), "BI")  # where Live's imagery always was
        self.assertEqual(cache_key("SP"), "SP+BI")
        codes = [p["code"] for p in listing()]
        self.assertIn("PDOK", codes)
        self.assertNotIn("NL", codes)  # the very same imagery as PDOK: listed once

    def test_live_s_own_sources_after_osxp_s(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        from orthostudio.imagery.providers import load_registry

        with tempfile.TemporaryDirectory() as home, mock.patch.dict("os.environ", OSXP_HOME=home):
            Path(home, "sources.toml").write_text(
                "schema = 1\n"
                '[providers.NAIP]\nurl_template = "https://mine.example/{zoom}/{x}/{y}"\n'
                "max_zl = 17\n"
                '[providers.Mine]\nurl_template = "https://mine.example/{zoom}/{x}/{y}"\n'
                "max_zl = 17\n"
            )
            codes = list(registry())
            osxp = [c for c, p in load_registry().items() if not p.custom]
            self.assertEqual(codes, [*osxp, "FIREFLY", "NAIP", "Mine"])  # the user's own last
            self.assertNotIn("FIREFLY", osxp)  # OrthoStudio XP's own lists do not change
            naip = registry()["NAIP"]
            self.assertFalse(naip.custom)  # Live's, not the user's of the same code
        self.assertIsNone(fallback_for(registry()["FIREFLY"]))  # the whole world
        self.assertEqual(
            tile_url(registry()["FIREFLY"], 16100, 11740, 15),
            "https://fly.maptiles.arcgis.com/arcgis/rest/services/World_Imagery_Firefly/MapServer"
            "/tile/15/11740/16100",
        )
        self.assertEqual(fallback_for(naip).code, "BI")  # Bing Maps beyond the United States
        self.assertTrue(covers(naip, *_tile(39.1, -94.58, 16), 16))  # Kansas City
        self.assertFalse(covers(naip, *_tile(45.76, 4.84, 16), 16))  # Lyon
        self.assertEqual(cache_key("NAIP"), "NAIP+BI")
        listed = {p["code"]: p for p in listing()}
        self.assertEqual(listed["NAIP"]["extent"], "United States")  # the Live window's country
        self.assertIsNone(listed["FIREFLY"]["extent"])
        for code in ("GO2", "YNDX", "APPLE"):  # their terms keep them out (registry.toml)
            self.assertNotIn(code, listed)


def _tile(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    n = 2**zoom
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return int((lon + 180) / 360 * n), int(y)


def numpy_four_colour(blocks):
    """``imaging.four_colour`` as numpy did it before the library: the bytes it must give."""
    a = np.frombuffer(blocks, dtype=np.uint8).reshape(-1, 8).copy()
    c0 = a[:, 0].astype(np.uint16) | (a[:, 1].astype(np.uint16) << 8)
    c1 = a[:, 2].astype(np.uint16) | (a[:, 3].astype(np.uint16) << 8)
    idx = a[:, 4:8].copy().view("<u4").ravel()
    idx[c0 == c1] = 0
    three = c0 < c1
    a[three, 0:2], a[three, 2:4] = a[three, 2:4].copy(), a[three, 0:2].copy()
    old, new = idx[three], np.zeros(int(three.sum()), dtype=np.uint32)
    remap = np.array([1, 0, 2, 2], dtype=np.uint32)
    for texel in range(16):
        shift = np.uint32(2 * texel)
        new |= remap[(old >> shift) & np.uint32(3)] << shift
    idx[three] = new
    a[:, 4:8] = idx.view(np.uint8).reshape(-1, 4)
    return a.tobytes()


def numpy_rgba(rgb):
    """The compressor's pixels as numpy made them before the library: opaque, the sides padded to
    a multiple of 4 with their last texels."""
    h, w = rgb.shape[:2]
    ph, pw = max(4, (h + 3) // 4 * 4), max(4, (w + 3) // 4 * 4)
    rgba = np.empty((ph, pw, 4), dtype=np.uint8)
    rgba[:h, :w, :3] = rgb
    rgba[:h, :w, 3] = 255
    rgba[h:, :w] = rgba[h - 1 : h, :w]
    rgba[:, w:] = rgba[:, w - 1 : w]
    return rgba


def numpy_bc1(rgb):
    """``imaging.encode_bc1`` around the same compressor, all else numpy's."""
    rgba = numpy_rgba(rgb)
    h, w = rgba.shape[:2]
    blocks = ispc_texcomp.compress_blocks_bc1(ispc_texcomp.RGBASurface(rgba, w, h))
    return numpy_four_colour(blocks[: h * w // 2])


GUARD = 64


def guarded(size):
    """``size`` bytes to write to, with :data:`GUARD` bytes on each side, all 0xA5."""
    return np.full(size + 2 * GUARD, 0xA5, dtype=np.uint8)


@unittest.skipIf(np is None, "needs numpy, Pillow and ispc_texcomp")
class ImagingTest(unittest.TestCase):
    def assert_guards_kept(self, buffer, said):
        kept = (buffer[:GUARD] == 0xA5).all() and (buffer[-GUARD:] == 0xA5).all()
        self.assertTrue(kept, f"written outside the buffer: {said}")

    def test_a_see_through_piece_is_no_imagery(self):
        """A see-through PNG, wholly or partly empty (USGS's where it has no photo), is "no
        imagery"; a photo is not."""

        def encoded(im, fmt="PNG"):
            out = io.BytesIO()
            im.save(out, format=fmt)
            return out.getvalue()

        usgs = registry()["USGS"]
        empty = encoded(Image.new("RGBA", (256, 256), (0, 0, 0, 0)))
        edge = Image.new("RGBA", (256, 256), (90, 80, 60, 255))
        edge.paste((0, 0, 0, 0), (0, 0, 40, 256))
        palette = Image.new("P", (256, 256), 1)
        palette.info["transparency"] = 0
        palette.paste(0, (0, 0, 1, 1))
        for body in (empty, encoded(edge), encoded(palette), encoded(edge, "WEBP")):
            self.assertTrue(no_imagery(usgs, {"Content-Type": "image/png"}, body))
        photo = Image.new("RGB", (256, 256), (90, 80, 60))
        for body in (
            encoded(photo, "JPEG"),
            encoded(photo),
            encoded(photo.convert("RGBA")),  # an alpha channel, every pixel shown
            empty[: len(empty) // 2],  # cut short: the image's own checks say so
        ):
            self.assertFalse(no_imagery(usgs, {}, body))

    def test_a_source_s_map_says_where_bing_fills_its_white(self):
        """Where geoportail.lu's map says it has no photo, the piece is Bing's; along its border,
        the source's white is filled from Bing's piece, its photo kept; inside the country, white
        (a roof, a glasshouse) is never touched. A source without a map is never touched."""
        from orthostudio.live.providers import (
            FILLED,
            cache_key,
            cells_under,
            empty_map,
            fill_white,
            no_photo,
            white_mask,
        )

        def jpeg(colour, white=None):
            im = Image.new("RGB", (256, 256), colour)
            if white is not None:
                im.paste((255, 255, 255), white)
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=95)
            return out.getvalue()

        lux, bing = registry()["Lux"], registry()["BI"]
        x0, y0, cells = empty_map("Lux")
        photo, border, none = (
            (16, x0 + int(c), y0 + int(r))
            for r, c in (np.argwhere(cells == v)[0] for v in (0, 1, 2))
        )
        self.assertTrue(no_photo(lux, none))
        self.assertFalse(no_photo(lux, border) or no_photo(lux, photo) or no_photo(bing, none))
        half = jpeg((60, 90, 40), (128, 0, 256, 256))  # its right half white
        self.assertIsNone(white_mask(lux, photo, half))  # a white roof inside the country
        self.assertIsNone(white_mask(bing, border, half))
        mask = white_mask(lux, border, half)
        self.assertGreater(mask[:, 140:].mean(), 0.99)
        self.assertEqual(mask[:, :120].sum(), 0)
        filled = np.asarray(Image.open(io.BytesIO(fill_white(half, jpeg((20, 40, 200)), mask))))
        self.assertLess(abs(int(filled[10, 60, 1]) - 90), 8)  # the source's photo kept
        self.assertLess(abs(int(filled[10, 200, 2]) - 200), 8)  # Bing's in its white
        z18 = (18, border[1] * 4 + 1, border[2] * 4 + 2)  # a sharper piece in the same cell
        self.assertTrue((cells_under(lux, z18) == 1).all())
        across = (  # coarser pieces across the border, photo and border both under them
            (13, (x0 + int(c)) // 8, (y0 + int(r)) // 8) for r, c in np.argwhere(cells == 1)
        )
        far = next(k for k in across if {0, 1} <= set(np.unique(cells_under(lux, k))))
        under = cells_under(lux, far)
        white = jpeg((255, 255, 255))
        self.assertTrue((white_mask(lux, far, white) == (under > 0)).all())  # photo cells kept
        off = x0 % 8  # the map's first column inside a ZL13 piece: what lies west of it is none
        self.assertGreater(off, 0)
        west = cells_under(lux, (13, x0 // 8, (y0 + 100) // 8))
        self.assertTrue((west[:, : off * 32] == 2).all())
        self.assertTrue(cache_key("Lux").endswith(f"~{FILLED}"))
        self.assertFalse(cache_key("SP").endswith(f"~{FILLED}"))

    def test_a_map_that_does_not_read_is_no_map(self):
        """A damaged map: the source taken as it is, never an error."""
        from unittest import mock

        from orthostudio.live import providers

        lux = registry()["Lux"]
        providers.empty_map.cache_clear()
        try:
            with mock.patch.object(providers, "map_path", lambda code: Path(__file__)):
                self.assertIsNone(providers.empty_map("Lux"))
                self.assertIsNone(providers.cells_under(lux, (16, 33884, 22270)))
                self.assertFalse(providers.no_photo(lux, (16, 33884, 22270)))
        finally:
            providers.empty_map.cache_clear()

    def test_a_map_of_no_photo_keeps_a_photo_s_own_white(self):
        """The tool's cells: the white joined to the rectangle's edge is "none", a cell it meets
        and the cell next to it "border"; white inside the country (a glasshouse's glare), however
        large, stays "photo"."""
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "live"))
        from empty_maps import CELL, classify

        white = np.zeros((8 * CELL, 8 * CELL), bool)
        white[:, 5 * CELL + 3 :] = True  # past the border, from x = 5.4 cells on
        white[CELL : 3 * CELL, CELL : 3 * CELL] = True  # a glare inside, two cells wide
        cells = classify(white)
        self.assertTrue((cells[:, 6:] == 2).all())
        self.assertTrue((cells[:, 4:6] == 1).all())
        self.assertTrue((cells[:, :4] == 0).all())

    def test_decode_piece(self):
        from orthostudio.live.imaging import decode_piece

        buf = io.BytesIO()
        Image.new("RGB", (256, 256), (10, 200, 30)).save(buf, "PNG")
        rgb = decode_piece(buf.getvalue())
        self.assertEqual(rgb.shape, (256, 256, 3))
        self.assertEqual(tuple(rgb[5, 5]), (10, 200, 30))
        small = io.BytesIO()
        Image.new("RGB", (64, 64)).save(small, "PNG")
        with self.assertRaises(ValueError):
            decode_piece(small.getvalue())

    def test_levels_in_linear_light(self):
        from orthostudio.live.imaging import mip_chain

        img = np.zeros((4, 4, 3), dtype=np.uint8)
        img[::2, ::2] = 255  # a quarter of the texels white: 25 % of the light
        chain = mip_chain(img)
        self.assertEqual([lv.shape[0] for lv in chain], [4, 2, 1])
        # 25 % light is 136 once gamma-encoded, not the 64 an average of the stored values gives
        self.assertAlmostEqual(int(chain[1][0, 0, 0]), round(255 * 0.25 ** (1 / 2.2)), delta=1)

    def test_levels_are_numpy_s_to_the_bit(self):
        """The library (native/levels) makes numpy's very values: the mean of four in linear light
        summed in numpy's order, then back to stored values as numpy rounds them, every level."""
        from orthostudio.live import imaging

        def numpy_s(rgb):
            out, lin = [rgb], imaging._TO_LINEAR[rgb]
            while lin.shape[0] > 1:
                lin = 0.25 * (lin[0::2, 0::2] + lin[1::2, 0::2] + lin[0::2, 1::2] + lin[1::2, 1::2])
                out.append(np.clip(np.round(255.0 * lin ** (1 / 2.2)), 0, 255).astype(np.uint8))
            return out

        rng = np.random.default_rng(3)
        ramp = np.broadcast_to(np.arange(256, dtype=np.uint8)[:, None, None], (256, 256, 3))
        images = [rng.integers(0, 256, (side, side, 3), dtype=np.uint8) for side in (1, 2, 4, 256)]
        images += [rng.integers(0, 8, (64, 64, 3), dtype=np.uint8), ramp]  # dark, and every value
        for rgb in images:
            got = imaging.mip_chain(rgb)
            want = numpy_s(np.ascontiguousarray(rgb))
            self.assertEqual(len(got), len(want))
            self.assertIs(got[0], rgb)
            for level, (g, w) in enumerate(zip(got, want, strict=True)):
                np.testing.assert_array_equal(g, w, err_msg=f"side {rgb.shape[0]}, level {level}")

    def test_the_way_back_is_numpy_s_at_every_threshold(self):
        """Linear light back to stored values by the library's table: numpy's values on every
        value's first float and the float before it, and on one float in 97 from 0 to 1."""
        from orthostudio.live import imaging

        start, following = imaging._way_back()
        firsts = following[:-1]
        before = np.nextafter(firsts, np.float32(0))
        one = np.float32(1.0).view(np.uint32)
        spread = np.arange(0, one + 1, 97, dtype=np.uint32).view(np.float32)
        lin = np.concatenate([firsts, before, spread, np.float32([0.0, 1.0])])
        out = np.empty(lin.size, dtype=np.uint8)
        imaging._levels().osxp_levels_stored(
            np.ascontiguousarray(lin).ctypes.data,
            lin.size,
            start.ctypes.data,
            following.ctypes.data,
            imaging.RUN_BITS,
            out.ctypes.data,
        )
        np.testing.assert_array_equal(out, imaging._stored(lin))
        runs = firsts.view(np.uint32) >> imaging.RUN_BITS
        self.assertEqual(len(set(runs.tolist())), 255)  # no run holds two values' first floats

    def test_a_missing_levels_library_says_how_to_build_it(self):
        from unittest import mock

        from orthostudio.live import imaging

        imaging._levels.cache_clear()
        try:
            with (
                mock.patch.object(imaging, "native_library", return_value=None),
                self.assertRaisesRegex(RuntimeError, "cmake -S native/levels"),
            ):
                imaging.mip_chain(np.zeros((4, 4, 3), dtype=np.uint8))
        finally:
            imaging._levels.cache_clear()

    def test_a_library_that_cannot_be_loaded_says_so(self):
        """A file that is no library for this computer (another machine's build): what to do,
        not ctypes' error alone."""
        import tempfile
        from pathlib import Path
        from unittest import mock

        from orthostudio.live import imaging

        imaging._levels.cache_clear()
        with tempfile.TemporaryDirectory() as tmp:
            junk = Path(tmp) / "osxp_levels.so"
            junk.write_bytes(b"not a library")
            try:
                with (
                    mock.patch.object(imaging, "native_library", return_value=junk),
                    self.assertRaisesRegex(RuntimeError, "cannot be loaded.*cmake -S native"),
                ):
                    imaging.check_levels()
            finally:
                imaging._levels.cache_clear()
        imaging.check_levels()  # this checkout's own build loads

    def test_a_library_older_than_the_code_says_so(self):
        """A checkout pulled and not built again: its library loads but lacks a function. Said
        with what to do, at Live's start and by each function that needs it, never ctypes'
        AttributeError."""
        from types import SimpleNamespace
        from unittest import mock

        from orthostudio.live import imaging

        def function():
            return SimpleNamespace(argtypes=None, restype=None)

        names = ["first", "next", "stored", "rgba", "four_colour"]
        rgb = np.zeros((4, 4, 3), dtype=np.uint8)
        calls = (
            imaging.check_levels,
            lambda: imaging.mip_chain(rgb),
            lambda: imaging.encode_bc1(rgb),
            lambda: imaging.four_colour(bytes(8)),
        )
        self.addCleanup(imaging._levels.cache_clear)
        for missing in ("rgba", "four_colour"):
            old = SimpleNamespace(
                **{f"osxp_levels_{name}": function() for name in names if name != missing}
            )
            for call in calls:
                imaging._levels.cache_clear()
                with (
                    mock.patch.object(imaging.ctypes, "CDLL", return_value=old),
                    self.assertRaisesRegex(
                        RuntimeError,
                        f"older.*osxp_levels_{missing}.*quit OrthoStudio XP.*cmake -S native",
                    ),
                ):
                    call()

    def test_blocks_need_the_library(self):
        """No library: the encoding of a level says how to build it, as its smaller levels do."""
        from unittest import mock

        from orthostudio.live import imaging

        self.addCleanup(imaging._levels.cache_clear)
        for call in (
            lambda: imaging.encode_bc1(np.zeros((4, 4, 3), dtype=np.uint8)),
            lambda: imaging.four_colour(bytes(8)),
        ):
            imaging._levels.cache_clear()
            with (
                mock.patch.object(imaging, "native_library", return_value=None),
                self.assertRaisesRegex(RuntimeError, "missing.*cmake -S native/levels"),
            ):
                call()

    def test_four_colour_is_numpy_s_for_every_index_byte(self):
        """Each of the 256 index bytes, at each of a block's four places, the others taking other
        values, with the first colour smaller, equal and larger, by its low or its high byte."""
        from orthostudio.live.imaging import four_colour

        pairs = [
            (0x0000, 0x0000), (0xFFFF, 0xFFFF), (0x1234, 0x1234),
            (0x0000, 0xFFFF), (0xFFFF, 0x0000), (0x7FFF, 0x8000), (0x8000, 0x7FFF),
            (0x1234, 0x1235), (0x1235, 0x1234), (0x12FF, 0x1300), (0x1300, 0x12FF),
        ]  # fmt: skip
        blocks = b"".join(
            struct.pack("<HH", *pair)
            + bytes((byte + (k != place) * 85 * k) % 256 for k in range(4))
            for pair in pairs
            for place in range(4)
            for byte in range(256)
        )
        idx = np.frombuffer(blocks, dtype=np.uint8).reshape(len(pairs), 4, 256, 8)[..., 4:]
        for place in range(4):
            self.assertEqual(len(np.unique(idx[0, place, :, place])), 256)
        out = four_colour(blocks)
        self.assertIsInstance(out, bytes)
        self.assertEqual(out, numpy_four_colour(blocks))
        self.assertEqual(four_colour(out), out)  # already in the mode: left as they are

    def test_four_colour_is_numpy_s_on_any_blocks(self):
        """Random blocks, one to more than a texture's band has, in any buffer of bytes."""
        from orthostudio.live.imaging import four_colour

        rng = np.random.default_rng(7)
        for count in (0, 1, 2, 3, 5, 15, 16, 17, 33, 200_001):
            blocks = rng.bytes(8 * count)
            want = numpy_four_colour(blocks)
            self.assertEqual(four_colour(blocks), want, f"{count} blocks")
            self.assertEqual(four_colour(memoryview(blocks)), want)
            self.assertEqual(four_colour(np.frombuffer(blocks, dtype="<u2").reshape(-1, 4)), want)

    def test_four_colour_refuses_what_is_not_whole_blocks(self):
        from orthostudio.live.imaging import four_colour

        for size in (1, 7, 9, 12):
            with self.assertRaises(ValueError, msg=f"{size} bytes"):
                four_colour(bytes(size))
        with self.assertRaises(ValueError):  # not in a row in memory
            four_colour(np.zeros((6, 8), dtype=np.uint8)[::2])
        with self.assertRaises(TypeError):
            four_colour("a" * 8)

    def test_the_library_writes_only_its_blocks(self):
        """Nothing written before or after the blocks, nor in the ones read; the blocks may be
        read at any address."""
        from orthostudio.live import imaging

        rng = np.random.default_rng(8)
        for count in (0, 1, 2, 7, 16, 33):
            for shift in (0, 1, 3):
                room = np.frombuffer(rng.bytes(8 * count + shift + 1), dtype=np.uint8).copy()
                blocks, before = room[shift : shift + 8 * count], room.copy()
                out = guarded(8 * count + shift)
                imaging._levels().osxp_levels_four_colour(
                    room.ctypes.data + shift, count, out.ctypes.data + GUARD + shift
                )
                said = f"{count} blocks, {shift} bytes off"
                got = out[GUARD + shift : GUARD + shift + 8 * count].tobytes()
                self.assertEqual(got, numpy_four_colour(blocks.tobytes()), said)
                self.assertTrue((out[: GUARD + shift] == 0xA5).all(), said)
                self.assert_guards_kept(out, said)
                np.testing.assert_array_equal(room, before, err_msg=said)

    def test_the_compressor_s_pixels_are_numpy_s_at_any_size(self):
        """Every side from 1 to 9 and around the widths a processor takes at once: numpy's pixels
        and padding, nothing written outside them nor in the texels read."""
        from orthostudio.live import imaging

        rng = np.random.default_rng(9)
        sizes = [(h, w) for h in range(1, 10) for w in range(1, 10)]
        sizes += [(h, w) for h in (1, 3, 4) for w in (15, 16, 17, 31, 32, 33, 47, 63, 65, 257)]
        for h, w in sizes:
            rgb = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
            before, want = rgb.copy(), numpy_rgba(rgb)
            out = guarded(want.size)
            imaging._levels().osxp_levels_rgba(
                rgb.ctypes.data, w, h, want.shape[1], want.shape[0], out.ctypes.data + GUARD
            )
            got = out[GUARD:-GUARD].reshape(want.shape)
            np.testing.assert_array_equal(got, want, err_msg=f"{w}x{h}")
            self.assert_guards_kept(out, f"{w}x{h}")
            np.testing.assert_array_equal(rgb, before)

    def test_bc1_is_numpy_s(self):
        """A level's blocks, the compressor's pixels and the four-colour pass by the library, are
        those numpy made around the same compressor: odd sizes, more than a band, and arrays
        numpy took whose texels do not follow each other in memory or are not RGB bytes."""
        from orthostudio.live import imaging

        rng = np.random.default_rng(10)
        rgb = rng.integers(0, 256, (70, 90, 3), dtype=np.uint8)
        images = {f"{w}x{h}": rgb[:h, :w] for h in (1, 2, 3, 4, 5, 18) for w in (1, 2, 3, 4, 7, 90)}
        images |= {
            "more than a band": rng.integers(0, 256, (imaging.STRIP + 6, 9, 3), dtype=np.uint8),
            "every other row and column": rgb[::2, ::2],
            "upside down, BGR": rgb[::-1, :, ::-1],
            "by columns": np.asfortranarray(rgb),
            "one row repeated": np.broadcast_to(rgb[:1], (12, 90, 3)),
            "grey": rgb[:, :, :1],
            "float32": rgb.astype(np.float32) + np.float32(0.7),
            "int64": rgb.astype(np.int64),
        }
        for said, image in images.items():
            self.assertEqual(imaging.encode_bc1(image), numpy_bc1(image), said)

    def test_bc1_refuses_what_is_no_image(self):
        """The library reads and writes where it is told: a wrong shape stops before it."""
        from unittest import mock

        from orthostudio.live import imaging

        library = mock.Mock()
        with mock.patch.object(imaging, "_levels", return_value=library):
            for shape in ((4,), (4, 4), (4, 0, 3), (4, 4, 0), (4, 4, 2), (4, 4, 4), (4, 4, 3, 1)):
                with self.assertRaises(ValueError, msg=str(shape)):
                    imaging.encode_bc1(np.zeros(shape, dtype=np.uint8))
            self.assertEqual(imaging.encode_bc1(np.zeros((0, 4, 3), dtype=np.uint8)), b"")
        self.assertEqual(library.mock_calls, [])

    def test_bc1_by_bands_is_the_same(self):
        """A level is encoded a band of rows at a time, to spare memory: the very blocks, in the
        same order, that the level encoded whole gives, its last band padded included."""
        from unittest import mock

        from orthostudio.live import imaging

        rng = np.random.default_rng(5)
        for shape in ((256, 256, 3), (64, 128, 3), (18, 7, 3)):
            rgb = rng.integers(0, 256, shape, dtype=np.uint8)
            with mock.patch.object(imaging, "STRIP", 1 << 20):
                whole = imaging.encode_bc1(rgb)
            with mock.patch.object(imaging, "STRIP", 16):
                self.assertEqual(imaging.encode_bc1(rgb), whole)

    def test_four_colour(self):
        from orthostudio.live.imaging import four_colour

        red, blue = 0xF800, 0x001F
        flat = struct.pack(
            "<HHI", red, red, 0xFFFFFFFF
        )  # every index 3: black in three-colour mode
        three = struct.pack("<HHI", blue, red, 0b00_01_00_01)  # blue < red: three-colour mode
        before = flat + three
        out = four_colour(before)
        self.assertEqual(
            bc1_texel(out, 8, 0, 0), (255, 0, 0)
        )  # the flat block is all red, not black
        self.assertEqual(struct.unpack_from("<HH", out, 8), (red, blue))  # endpoints swapped
        self.assertEqual(bc1_texel(out, 8, 4, 0), bc1_texel(before, 8, 4, 0))  # the colours kept
        self.assertEqual(bc1_texel(out, 8, 5, 0), bc1_texel(before, 8, 5, 0))

    def test_encode_every_level(self):
        from orthostudio.live import dds
        from orthostudio.live.imaging import encode_levels

        img = np.zeros((256, 256, 3), dtype=np.uint8)
        img[:, :128] = (200, 30, 30)
        img[:, 128:] = (30, 30, 200)
        levels = encode_levels(img)
        self.assertEqual([len(b) for b in levels], [length for _, length in dds.mip_layout()[4:]])
        self.assertGreater(bc1_texel(levels[0], 256, 10, 10)[0], 150)
        self.assertGreater(bc1_texel(levels[0], 256, 250, 10)[2], 150)
        for blob in levels:  # nothing left in three-colour mode
            for i in range(0, len(blob), 8):
                c0, c1 = struct.unpack_from("<HH", blob, i)
                self.assertTrue(c0 > c1 or (c0 == c1 and blob[i + 4 : i + 8] == bytes(4)))


if __name__ == "__main__":
    unittest.main()
