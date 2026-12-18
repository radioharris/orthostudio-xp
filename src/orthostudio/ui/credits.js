// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The credits of OrthoStudio XP and Live, in a dialog opened from the foot of a page or of the
// app's window.

import { h } from "./dom.js";
import { t } from "./i18n.js";

/** Draw the dialog's text in the page's language. */
function fill(dialog) {
  dialog.replaceChildren(
    h("div", { class: "dialog-head" },
      h("h2", { id: "credits-title", text: t("credits.title") }),
      h("button", { type: "button", class: "btn", text: t("credits.close"), onclick: () => dialog.close() })),
    h("div", { class: "dialog-text" },
      h("p", { text: t("credits.app") }),
      h("p", { text: t("credits.data") }),
      h("p", { text: t("credits.live") }),
      h("p", { text: t("credits.tools") }),
      h("p", { text: t("credits.maps") }),
      h("p", { text: t("credits.terms") })),
  );
}

/** Open the credits when ``button`` is pressed. */
export function bindCredits(button) {
  if (!button) return;
  button.addEventListener("click", () => {
    let dialog = document.getElementById("credits");
    if (!dialog) {
      dialog = h("dialog", { id: "credits", class: "dialog dialog-wide", "aria-labelledby": "credits-title" });
      // Escape closes the dialog only, never a zone being drawn or the find bar behind it
      dialog.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        e.preventDefault();
        e.stopPropagation();
        dialog.close();
      });
      document.body.append(dialog);
    }
    fill(dialog);
    dialog.showModal();
  });
}
