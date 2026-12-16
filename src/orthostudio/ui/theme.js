// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The theme, light, dark or the system's, and its button, shared by Build's page (app.js), Live's
// page (live.js) and the app's window (frame.js).

import { tOpt } from "./i18n.js";

const THEME_KEY = "osxp.theme";

const themeInUse = () => document.documentElement.dataset.theme || "";

/** Return the theme kept, "dark" or "light", or "" for the system's. */
export function storedTheme() {
  try {
    return localStorage.getItem(THEME_KEY) || "";
  } catch (_e) {
    return "";
  }
}

/** Show ``theme`` and keep it for the next start. */
export function applyTheme(theme) {
  const root = document.documentElement;
  if (theme === "dark" || theme === "light") root.dataset.theme = theme;
  else delete root.dataset.theme;
  try {
    if (theme) localStorage.setItem(THEME_KEY, theme);
    else localStorage.removeItem(THEME_KEY);
  } catch (_e) {
    // the browser refuses to keep it, so it lasts until the page closes
  }
  drawThemeButton();
}

/** Return the theme that comes after ``theme``: the system's, the opposite of what it shows, the
 * other one, then the system's again. */
export function nextTheme(theme, systemDark) {
  const opposite = systemDark ? "light" : "dark";
  if (theme === "") return opposite;
  if (theme === opposite) return systemDark ? "dark" : "light";
  return "";
}

/** Return the theme that a press on the button asks for. */
export function themeAsked() {
  return nextTheme(themeInUse(), matchMedia("(prefers-color-scheme: dark)").matches);
}

/** Name the theme in use in the button's tooltip, and keep its key for a change of language. */
function drawThemeButton() {
  const button = document.getElementById("theme-btn");
  if (!button) return;
  const key = `app.theme_${themeInUse() || "auto"}`;
  button.dataset.i18nTitle = key;
  button.title = tOpt(key) ?? key;
}
