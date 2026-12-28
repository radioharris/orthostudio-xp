// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.

/**
 * The new version's banner, at the top of Build's page and of Live's: the version said, then
 * *Install and relaunch* where the app replaces itself (orthostudio/self_update.py), its notes,
 * and *Not now*, which hides it on both pages until a newer one is out, or until the pilot clicks
 * the version beside the app's name (version.js). While it installs: its one bar, then the words of
 * the hand-over. Each page gives its own way to ask its server, which
 * answers the same paths (Build's engine; Live's server relays to it, orthostudio/live/update_relay.py).
 */

import { h } from "./dom.js";
import { language, t, tOpt } from "./i18n.js";

const POLL_MS = 500;
/** How often an open page asks its server again, which decides when GitHub is asked. */
const LOOK_MS = 10 * 60_000;
/** The states of a try going on (orthostudio/self_update.py UNDER_WAY). */
const UNDER_WAY = ["preparing", "starting", "installing"];

/**
 * The banner of one page. `request(method, path, body)`: the page's server, its answer or a
 * thrown error; `place`: where the banner goes, first; `resized`: told when the banner comes or
 * goes; `failed(error)`: a refused request said; `gone()`: the page's server has stopped;
 * `changed()`: told when what `version()` returns may have changed.
 * Returns `load` (ask again), `render` (in a new language), `installing` (the app quits for it),
 * `version` (what the version beside the app's name shows), `check` (a click on it) and `forget`
 * (a click elsewhere, which closes its answer).
 */
export function bindUpdate({ request, place, resized = () => {}, failed = () => {}, gone = () => false, changed = () => {} }) {
  let offer = null; // GET /api/update
  let now = null; // the try's state, while one goes on
  let timer = 0;
  let note = null;
  let looking = 0;
  let wanted = false; // the pilot clicked the version, so show the banner even if it was hidden
  let asking = false; // GitHub is being asked, after a click on the version
  let told = ""; // the answer to that click: "latest", "silent" (no answer), or nothing

  const phase = () => (UNDER_WAY.includes(now?.state) ? now.state : "offer");

  async function load() {
    looking ||= setInterval(() => gone() || load(), LOOK_MS);
    const before = offer;
    try {
      offer = await request("GET", "/api/update");
    } catch (_err) {
      return false; // no answer, or a server older than the question: nothing to say
    }
    if (offer?.later && before && !before.later) wanted = false; // Not now was clicked on the other page
    render();
    changed();
    if (offer?.installable && !now) {
      // a try under way, started from the other page or before this one was loaded: followed here
      const state = await request("GET", "/api/update/install").catch(() => null);
      if (state && UNDER_WAY.includes(state.state)) await onState(state);
    }
    return true;
  }

  const isNew = () => Boolean(offer?.available && offer.url && (wanted || offer.ask));

  function hidden() {
    return !isNew() || (offer.later && !wanted);
  }

  /** What the version beside the app's name shows (version.js drawVersion). */
  function version() {
    let state = offer ? "known" : "";
    if (isNew()) state = "new";
    if (asking) state = "asking";
    if (phase() !== "offer") state = "updating";
    return { state, current: offer?.current || "", latest: offer?.latest || "", said: told };
  }

  function say(answer) {
    told = answer;
    changed();
  }

  /** The pilot has read the answer. */
  function forget() {
    if (told) say("");
  }

  /** A click on the version: show the banner of a newer one, or ask GitHub now whether there is one. */
  async function check() {
    if (asking) return;
    let answered = true;
    if (!isNew()) {
      asking = true;
      say("");
      answered = Boolean((await request("POST", "/api/update/check").catch(() => null))?.answered);
      if (!(await load())) answered = false;
      asking = false;
    }
    wanted = Boolean(offer?.available);
    render();
    if (note) {
      say("");
      note.scrollIntoView({ block: "center" });
      if (phase() === "offer") note.querySelector("button, a")?.focus(); // during an install it would be Cancel
    } else say(answered ? "latest" : "silent");
  }

  function render() {
    const shown = phase();
    if (shown === "offer" && hidden()) {
      if (note) {
        note.remove();
        note = null;
        resized();
      }
      return;
    }
    const tried = offer?.last_try;
    const said = shown === "offer" ? `${offer.latest} ${tried?.version || ""} ${tried?.reason || ""}` : "";
    const key = `${language()} ${shown} ${said}`;
    if (note?.dataset.phase === key) {
      if (shown === "preparing") progress();
      return; // the same buttons: a click under way is not lost to a new one
    }
    const fresh = !note;
    if (fresh) note = h("p", { id: "update-note", class: "window-note update-note", role: "status" });
    note.dataset.phase = key;
    note.replaceChildren(...parts(shown));
    if (fresh) place.prepend(note);
    if (shown === "preparing") progress();
    resized();
  }

  function parts(shown) {
    const version = now?.version || offer?.latest || "";
    if (shown === "preparing") {
      return [
        h("span", { class: "update-progress num" }),
        h("span", { class: "progress update-bar", "aria-hidden": "true" }, h("span", { class: "update-fill" })),
        h("button", { type: "button", class: "btn", onclick: cancel }, t("app.update_cancel")),
      ];
    }
    if (shown === "starting") return [t("app.update_starting")];
    if (shown === "installing") return [t("app.update_installing", { version })];
    let words = t("app.update_available", { version: offer.latest, current: offer.current });
    const tried = offer.last_try;
    if (tried && tried.version === offer.latest) {
      const why = tOpt(`app.update_why.${tried.reason}`) ?? t("app.update_why.unfinished");
      words += ` ${t("app.update_failed", { version: tried.version, why })}`;
    }
    const buttons = [];
    if (offer.installable) {
      buttons.push(h("button", { type: "button", class: "btn btn-primary", onclick: () => install(false) }, t("app.update_install")));
    }
    // A link, not a button calling window.open: the window hands a clicked target="_blank" link
    // to the system's browser (pywebview, OPEN_EXTERNAL_LINKS_IN_BROWSER), and only a link.
    const notes = offer.installable ? t("app.update_notes") : t("app.update_open");
    buttons.push(
      h("a", { class: offer.installable ? "btn" : "btn btn-primary", href: offer.url, target: "_blank", rel: "noopener" }, notes),
      h("button", { type: "button", class: "btn", onclick: later }, t("app.update_later")),
    );
    return [h("span", null, words), ...buttons];
  }

  /** The bar and its words: the bytes the engine counted, of all it does while the app is open. */
  function progress() {
    const percent = now?.total > 0 ? Math.floor((100 * (now.done || 0)) / now.total) : 0;
    const version = now?.version || offer?.latest || "";
    const room = "\u2007".repeat(3 - `${percent}`.length); // keep the width of 100%, so that Cancel does not move
    note.querySelector(".update-progress").textContent = t("app.update_preparing", { version, percent }) + room;
    note.querySelector(".update-fill").style.width = `${percent}%`;
  }

  async function later() {
    const version = offer.latest;
    offer = { ...offer, later: true };
    wanted = false;
    render();
    changed();
    await request("POST", "/api/update/later", { version }).catch(() => null);
  }

  /** *Install and relaunch*: the try's state is the answer, `ask` first while a build or Live runs
   * that the app's quitting stops, then the page follows it until the app quits. */
  async function install(force) {
    let state;
    try {
      state = await request("POST", "/api/update/install", { force });
    } catch (err) {
      failed(err);
      return;
    }
    await onState(state);
  }

  async function onState(state) {
    if (state.state === "ask") {
      // asked when the try starts, and again if a build or Live started while it prepared
      now = null;
      render();
      changed();
      if (await confirm(state.running)) await install(true);
      return;
    }
    if (state.state === "failed" || state.state === "idle") {
      now = null;
      if (!(await load())) { // the banner again, saying why when it failed
        render();
        changed();
      }
      return;
    }
    now = state;
    render();
    changed();
    if (state.state !== "installing") follow();
  }

  function follow() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      let state;
      try {
        state = await request("GET", "/api/update/install");
      } catch (_err) {
        // ask again after a lost request; once the install is handed over, the server stops and
        // the page keeps the install's words
        if (!gone() && now && now.state !== "installing") follow();
        return;
      }
      await onState(state);
    }, POLL_MS);
  }

  async function cancel() {
    try {
      await request("DELETE", "/api/update/install");
    } catch (err) {
      failed(err);
    }
  }

  /** The question before installing while something runs: what the app's quitting stops. */
  function confirm(running) {
    let dialog = document.getElementById("update-confirm");
    if (!dialog) {
      dialog = h(
        "dialog",
        { id: "update-confirm", class: "dialog", role: "alertdialog", "aria-labelledby": "update-confirm-title", "aria-describedby": "update-confirm-text" },
        h(
          "form",
          { method: "dialog" },
          h("h2", { class: "dialog-title", id: "update-confirm-title" }),
          h("div", { class: "dialog-text", id: "update-confirm-text" }),
          h(
            "div",
            { class: "dialog-actions" },
            h("button", { type: "submit", class: "btn", value: "stay", autofocus: "" }),
            h("button", { type: "submit", class: "btn btn-primary", value: "install" }),
          ),
        ),
      );
      document.body.append(dialog);
    }
    if (dialog.open) return Promise.resolve(false);
    dialog.querySelector(".dialog-title").textContent = t("update.title", { version: offer?.latest || "" });
    const lines = [t("update.text")];
    if (running?.build) lines.push(t("update.build"));
    if (running?.live) lines.push(running.flying ? t("update.flying") : t("update.live"));
    dialog.querySelector(".dialog-text").replaceChildren(...lines.map((line) => h("p", null, line)));
    const [stay, go] = dialog.querySelectorAll("button");
    stay.textContent = t("app.update_later");
    go.textContent = t("app.update_install");
    dialog.returnValue = "";
    dialog.onkeydown = (ev) => {
      if (ev.key !== "Escape") return;
      ev.preventDefault();
      dialog.close();
    };
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue === "install"), { once: true });
      dialog.showModal();
    });
  }

  return { load, render, version, check, forget, installing: () => ["starting", "installing"].includes(now?.state) };
}
