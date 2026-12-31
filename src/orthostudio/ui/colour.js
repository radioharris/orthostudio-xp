// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The colours of the photo, on the page: the same arithmetic as the engine's
// ``orthostudio/textures/colour.py``, so the preview shows what the build will encode.
//
// A test feeds both the same pixels and holds them equal to within one step
// (``tests/test_ui_colour.py``): the engine rounds half to even and JavaScript rounds half up,
// which is the only difference a pilot could never see.
//
// Values are deviations: 0 changes nothing, -0.3 takes 30 % away. Order: brightness, then
// contrast, then saturation, as Ortho4XP's filters apply them.

/** ITU-R BT.601 grey, the one the engine uses. */
export const LUMA = [0.299, 0.587, 0.114];

/** The looks the Settings question offers, and the numbers behind them (`config/overrides.py`). */
export const PHOTO_LOOKS = {
  as_delivered: { brightness: 0, contrast: 0, saturation: 0 },
  softer: { brightness: -0.03, contrast: 0, saturation: -0.15 },
  much_softer: { brightness: -0.06, contrast: -0.03, saturation: -0.3 },
};

/** Whether these three leave every pixel as it is. */
export function photoUnchanged({ brightness = 0, contrast = 0, saturation = 0 } = {}) {
  return brightness === 0 && contrast === 0 && saturation === 0;
}

/** The three values of an answer: a named look, or the draft's own numbers on "custom". */
export function photoValues(look, own = {}) {
  if (look === "custom") {
    return {
      brightness: Number(own.brightness) || 0,
      contrast: Number(own.contrast) || 0,
      saturation: Number(own.saturation) || 0,
    };
  }
  return PHOTO_LOOKS[look] || PHOTO_LOOKS.as_delivered;
}

/** Apply the look to an ImageData in place (RGBA; alpha untouched) and give it back. */
export function adjustImageData(image, look) {
  if (photoUnchanged(look)) return image;
  const { brightness = 0, contrast = 0, saturation = 0 } = look;
  const whole = (v) => Math.min(255, Math.max(0, Math.round(v)));
  const d = image.data;
  for (let i = 0; i < d.length; i += 4) {
    let r = d[i];
    let g = d[i + 1];
    let b = d[i + 2];
    if (brightness) {
      r *= 1 + brightness;
      g *= 1 + brightness;
      b *= 1 + brightness;
    }
    if (contrast) {
      r = (r - 127.5) * (1 + contrast) + 127.5;
      g = (g - 127.5) * (1 + contrast) + 127.5;
      b = (b - 127.5) * (1 + contrast) + 127.5;
    }
    if (saturation) {
      const grey = r * LUMA[0] + g * LUMA[1] + b * LUMA[2];
      r = grey + (r - grey) * (1 + saturation);
      g = grey + (g - grey) * (1 + saturation);
      b = grey + (b - grey) * (1 + saturation);
    }
    d[i] = whole(r);
    d[i + 1] = whole(g);
    d[i + 2] = whole(b);
  }
  return image;
}
