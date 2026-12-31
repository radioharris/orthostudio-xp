// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.

/**
 * The version beside the app's name (index.html .brand), a button that checks for a newer one, turns
 * blue when there is one, and grey while it installs. The app's frame draws it, and so does each
 * page when it is on its own.
 */

import { h } from "./dom.js";
import { language, t } from "./i18n.js";

/** Draw the button. `shown` is the running version as the bar writes it, `update` is what update.js
 * version() returns (null until the page has it), and `ready` is false while a click cannot be
 * handled. */
export function drawVersion(shown, update, ready = true) {
  const { state = "", current = "", latest = "", said = "" } = update || {};
  const button = document.getElementById("brand-version");
  const drawn = JSON.stringify([language(), shown, update, ready]);
  if (button.dataset.drawn === drawn) return; // redrawing during a press would lose the click
  button.dataset.drawn = drawn;
  const isNew = state === "new";
  const updating = state === "updating";
  const asking = state === "asking";
  button.classList.toggle("is-new", isNew);
  button.classList.toggle("is-updating", updating);
  button.classList.toggle("is-asking", asking);
  button.disabled = !state || !ready || updating;
  const newer = isNew || updating;
  const icon = state && !newer ? h("span", { class: "icon icon-refresh", "aria-hidden": "true" }) : null;
  button.replaceChildren(newer ? t("app.version_new", { version: latest }) : shown, ...(icon ? [icon] : []));
  let title = state ? t("app.version_check") : "";
  if (newer) title = t("app.version_have", { version: current });
  if (asking) title = t("app.version_asking");
  button.title = title;
  const answer = document.getElementById("brand-said");
  answer.textContent = said === "latest" ? t("app.version_latest", { version: current }) : t("app.version_silent");
  answer.hidden = !said;
}

/** Listen to the button. A click calls `check`. While the answer shows, a click on the button or
 * anywhere but on the answer calls `forget`. */
export function bindVersion(check, forget) {
  const button = document.getElementById("brand-version");
  const answer = document.getElementById("brand-said");
  button.addEventListener("click", () => (answer.hidden ? check() : forget()));
  const elsewhere = (event) => answer.hidden || button.parentElement.contains(event.target) || forget();
  document.addEventListener("pointerdown", elsewhere, true); // the map keeps its clicks to itself
}
