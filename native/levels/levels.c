/* OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
   Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.

   Live's smaller levels of a texture (orthostudio.live.imaging.mip_chain): each texel the mean of
   four in linear light, summed in numpy's order, ((top left + bottom left) + top right) + bottom
   right, then times a quarter, in float32, so that the values are numpy's to the bit; and the way
   back to stored values by a table of the thresholds numpy's own conversion has.

   And what goes around their encoding (orthostudio.live.imaging.encode_bc1): the RGBA pixels the
   compressor reads, and its BC1 blocks put in four-colour mode.

   Nothing here checks its arguments: imaging.py does, before each call. */

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

/* The level below ``rgb`` (stored values, ``side`` x ``side`` texels of ``channels``) in linear
   light: ``linear`` gives each stored value's light. */
EXPORT void osxp_levels_first(const uint8_t *rgb, int side, int channels, const float *linear,
                              float *out) {
    size_t half = (size_t)side / 2, row = (size_t)side * channels, two = 2 * (size_t)channels;
    for (size_t y = 0; y < half; y++) {
        const uint8_t *top = rgb + 2 * y * row, *bottom = top + row;
        float *o = out + y * half * channels;
        for (size_t x = 0; x < half; x++)
            for (int c = 0; c < channels; c++) {
                size_t i = two * x + c;
                o[x * channels + c] = (((linear[top[i]] + linear[bottom[i]]) + linear[top[i + channels]])
                                       + linear[bottom[i + channels]]) * 0.25f;
            }
    }
}

/* The level below ``lin``, a level in linear light, the same sums. */
EXPORT void osxp_levels_next(const float *lin, int side, int channels, float *out) {
    size_t half = (size_t)side / 2, row = (size_t)side * channels, two = 2 * (size_t)channels;
    for (size_t y = 0; y < half; y++) {
        const float *top = lin + 2 * y * row, *bottom = top + row;
        float *o = out + y * half * channels;
        for (size_t x = 0; x < half; x++)
            for (int c = 0; c < channels; c++) {
                size_t i = two * x + c;
                o[x * channels + c] = (((top[i] + bottom[i]) + top[i + channels]) + bottom[i + channels]) * 0.25f;
            }
    }
}

/* ``count`` values in linear light back to stored values: ``start`` holds the stored value at the
   first float of each run of floats sharing all their bits but the ``run_bits`` low ones, ``next``
   the first float of each value's successor; a run never holds two of them. */
EXPORT void osxp_levels_stored(const float *lin, size_t count, const uint8_t *start, const float *next,
                               int run_bits, uint8_t *out) {
    for (size_t i = 0; i < count; i++) {
        float x = lin[i];
        uint32_t bits;
        memcpy(&bits, &x, sizeof bits);
        uint8_t k = start[bits >> run_bits];
        out[i] = (uint8_t)(k + (x >= next[k]));
    }
}

/* ``rgb`` (``width`` x ``height`` texels) as opaque RGBA of ``padded_width`` x ``padded_height``,
   neither smaller: each row's last texel repeated to its right, then the last row below. No side
   is 0. */
EXPORT void osxp_levels_rgba(const uint8_t *rgb, size_t width, size_t height, size_t padded_width,
                             size_t padded_height, uint8_t *out) {
    size_t row = 4 * padded_width;
    for (size_t y = 0; y < height; y++) {
        const uint8_t *in = rgb + 3 * y * width;
        uint8_t *o = out + y * row;
        for (size_t x = 0; x < width; x++) {
            o[4 * x] = in[3 * x];
            o[4 * x + 1] = in[3 * x + 1];
            o[4 * x + 2] = in[3 * x + 2];
            o[4 * x + 3] = 255;
        }
        for (size_t x = width; x < padded_width; x++)
            memcpy(o + 4 * x, o + 4 * (width - 1), 4);
    }
    for (size_t y = height; y < padded_height; y++)
        memcpy(out + y * row, out + (height - 1) * row, row);
}

/* ``count`` BC1 blocks (8 bytes each: two 5:6:5 colours, then sixteen 2-bit indices) in
   four-colour mode, the first colour the larger. Equal colours: every index 0. The first smaller:
   the two swapped, and indices 0, 1, 2, 3 become 1, 0, 2, 2. In an index of bits (high, low) that
   is the high bit kept and the low one set where both were clear, so all sixteen are done at once,
   whatever the machine's byte order. */
EXPORT void osxp_levels_four_colour(const uint8_t *blocks, size_t count, uint8_t *out) {
    for (size_t i = 0; i < count; i++) {
        const uint8_t *in = blocks + 8 * i;
        uint8_t *o = out + 8 * i;
        uint32_t c0 = in[0] | (uint32_t)in[1] << 8, c1 = in[2] | (uint32_t)in[3] << 8, idx;
        memcpy(&idx, in + 4, sizeof idx);
        uint32_t swapped = (idx & 0xAAAAAAAAu) | (~(idx | idx >> 1) & 0x55555555u);
        uint32_t first = c0 < c1 ? c1 : c0, second = c0 < c1 ? c0 : c1;
        idx = c0 < c1 ? swapped : c0 == c1 ? 0 : idx;
        o[0] = (uint8_t)first;
        o[1] = (uint8_t)(first >> 8);
        o[2] = (uint8_t)second;
        o[3] = (uint8_t)(second >> 8);
        memcpy(o + 4, &idx, sizeof idx);
    }
}
