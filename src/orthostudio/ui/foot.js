// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
/**
 * Place and close what the status bar opens over both pages: the checks (app.js renderStatus,
 * live/live.js drawChecks) and Live's log.
 */

const OPEN = "#statusbar details[open]";
const EDGE = 8; // pixels left between a list and the window's edges

/** Close it, with no keyboard frame left on the name clicked; a page's change of screen does too. */
export function closeFoot() {
  for (const details of document.querySelectorAll(OPEN)) {
    details.open = false;
    details.querySelector("summary").blur();
  }
}

/** Keep it inside the window at every zoom: it scrolls when too tall, and moves left when too far
 * to the right. */
function fitFoot() {
  const list = document.querySelector(`${OPEN} .popover`);
  if (!list) return;
  list.style.translate = "";
  const { right, bottom } = list.getBoundingClientRect();
  list.style.maxHeight = `${bottom - EDGE}px`;
  list.style.translate = `${Math.min(0, window.innerWidth - EDGE - right)}px`;
}

/** Close it on Escape and on a press elsewhere; a dialog over the page comes first. */
export function bindFoot() {
  document.addEventListener("toggle", fitFoot, true); // "toggle" does not bubble
  window.addEventListener("resize", fitFoot);
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || ev.defaultPrevented || document.querySelector("dialog[open]")) return;
    closeFoot();
  });
  // the press, not the release: the log's words are selected by a drag that may end outside
  document.addEventListener("pointerdown", (ev) => {
    if (!ev.target.closest(`${OPEN}, dialog`)) closeFoot();
  }, true);
}
