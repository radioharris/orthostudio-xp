// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The button on the map of Build's page and of Live's. The map fills the window; on a very wide one,
// the button makes it smaller, with the page back in the middle, then large again. styles.css shows
// it only where that changes something. In the app's frame, one choice holds for both pages.

import { tellSmallMap } from "./embed.js";
import { t } from "./i18n.js";
import { pageKeep, pageKept } from "./kept.js";

const SMALL_KEY = "osxp.smallMap";
const root = () => document.documentElement;
const isSmall = () => root().classList.contains("is-small-map");

/** Say on the button what a click does, in the page's language. */
export function drawMapSize() {
  const button = document.getElementById("map-size");
  const words = isSmall() ? t("map.enlarge") : t("map.shrink");
  button.title = words;
  button.setAttribute("aria-label", words);
}

/** Make the map smaller, or let it fill the window, and keep the choice for the next start. */
export function applySmallMap(small) {
  pageKeep(SMALL_KEY, small ? "1" : null); // first: the frame may ask before the button is bound
  if (small === isSmall()) return;
  root().classList.toggle("is-small-map", small);
  drawMapSize();
  window.dispatchEvent(new Event("resize")); // the map measures itself again, around the same place
}

/** Show the map as it was left, and bind its button. */
export function bindMapSize() {
  applySmallMap(pageKept(SMALL_KEY) === "1");
  drawMapSize();
  document.getElementById("map-size").addEventListener("click", () => {
    applySmallMap(!isSmall());
    tellSmallMap(isSmall());
  });
}
