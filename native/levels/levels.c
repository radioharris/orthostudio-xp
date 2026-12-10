/* OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
   Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.

   Live's smaller levels of a texture (orthostudio.live.imaging.mip_chain): each texel the mean of
   four in linear light, summed in numpy's order, ((top left + bottom left) + top right) + bottom
   right, then times a quarter, in float32, so that the values are numpy's to the bit; and the way
   back to stored values by a table of the thresholds numpy's own conversion has. */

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
