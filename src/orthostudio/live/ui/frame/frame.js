// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
//
// The app's frame (frame.html, orthostudio/live/frame.py): OrthoStudio XP and OrthoStudio XP Live
// in one window, one top bar and one foot for both. Build | Live shows one part or the other, the
// other's state in a word; the part shown gives its screens as the bar's tabs; the language, the
// theme, the text size and the zoom are chosen here once for both, kept by the app and given to
// each page (static/embed.js on its side). Each part's page is in a frame of its own, loaded the
// first time the part is shown and kept alive after: a build or a stream goes on while the other
// part is shown.

import { applyStatic, detectLanguage, language, setLanguage } from "../static/i18n.js";
import { TEXT_SIZES, applyTextSize, bindTextSize, savedTextSize } from "../static/textsize.js";
import { applyTheme, storedTheme, themeAsked } from "../static/theme.js";
import { NORMAL, bindZoom, isMac, savedZoom } from "../static/zoom.js";
import { isReloadKey } from "../static/embed.js";
import { bindCredits } from "../static/credits.js";
import { bindVersion, drawVersion } from "../static/version.js";

export const PARTS = ["build", "live"];
const LOOPBACK = /^http:\/\/127\.0\.0\.1:\d+$/;
const ZOOM_KEY = "osxp.zoom"; // zoom.js's own, read by it as it binds

/** The frame's own words; the rest are OrthoStudio XP's (static/i18n.js). */
export const WORDS = {
  en: {
    build: "Build", live: "Live", parts: "OrthoStudio XP or OrthoStudio XP Live",
    building: "build under way", starting: "starting", streaming: "in flight", stopping: "stopping",
    leaving: "waiting for X-Plane", deleting: "deleting",
    messages: "Messages", bell: "Messages from OrthoStudio XP",
    unread_one: "1 new", unread: "{n} new",
    no_messages: "No message for now.", close: "Close", more: "Read more",
    reload: "Reload the page", reload_title: "Reload the page?", reload_go: "Reload",
    reload_text: "The settings you changed are not saved. Reloading the page loses them.",
  },
  fr: {
    build: "Construire", live: "Live", parts: "OrthoStudio XP ou OrthoStudio XP Live",
    building: "build en cours", starting: "démarre", streaming: "en vol", stopping: "s'arrête",
    leaving: "attend X-Plane", deleting: "efface",
    messages: "Messages", bell: "Messages d'OrthoStudio XP",
    unread_one: "1 nouveau", unread: "{n} nouveaux",
    no_messages: "Aucun message pour l'instant.", close: "Fermer", more: "En savoir plus",
    reload: "Recharger la page", reload_title: "Recharger la page ?", reload_go: "Recharger",
    reload_text: "Les réglages que vous avez changés ne sont pas enregistrés. Recharger la page les perd.",
  },
};

/** A message's date (YYYY-MM-DD) in its reader's language, the month in words. */
export function messageDate(day, lang = "en") {
  const [y, m, d] = String(day).split("-").map(Number);
  if (!y || !m || !d) return String(day);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString(lang === "fr" ? "fr-FR" : "en-GB", {
    day: "numeric", month: "long", year: "numeric", timeZone: "UTC",
  });
}

/** What the frame says beside a part's name: what its page said it is doing (embed.js `busy`), in
 * a word, or "" when nothing worth saying. */
export function stateWord(part, busy, lang = "en") {
  const words = WORDS[lang] || WORDS.en;
  if (part === "build") return busy === "building" ? words.building : "";
  return ["starting", "streaming", "stopping", "leaving", "deleting"].includes(busy) ? words[busy] : "";
}

/** The step of the zoom a page asked for (embed.js page:zoom), as the key that asks it here. */
export function zoomKey(step) {
  return step > 0 ? "=" : step < 0 ? "-" : "0";
}

const MESSAGES_ASK_MS = 60_000; // how often the bell asks the app for its state
const $ = (id) => document.getElementById(id);
const word = (key) => (WORDS[language()] || WORDS.en)[key] || key;

/** What the frame starts from, which frame.py writes into the page as it serves it. */
function readGiven() {
  try {
    return JSON.parse($("frame-given")?.textContent || "{}") || {};
  } catch (_e) {
    return {};
  }
}

const given = typeof document !== "undefined" ? readGiven() : {};
const frames = {};
const loaded = { build: false, live: false };
const tabsOf = { build: [], live: [] };
const currentOf = { build: "", live: "" };
// each page's own foot (embed.js page:foot): its height, and the room its scroll bar takes on its right
const footOf = { build: null, live: null };
const busyOf = { build: "", live: "" }; // what each page said it is doing (embed.js page:tabs)
const unsavedOf = { build: "", live: "" }; // each page's text about unsaved settings (embed.js page:tabs)
const updateOf = { build: null, live: null }; // what each page knows of a new version (embed.js page:tabs)
const backTo = { build: "", live: "" }; // the screen a page loaded again goes back to
const askWelcome = { live: Boolean(given.welcome) }; // until the app's question is answered
// what nothing kept yet, taken once from the first page that has it (its own choices of before)
const pending = new Set(given.kept ? [] : ["language", "theme", "textSize"]);
let shownPart = null;
let smallMap = false; // whether the pages' maps are made smaller (static/mapsize.js), chosen on either
let zoomRefresh = null;
let textSizeRefresh = null;
let keptAs = null;

/** The app's side of the frame (frame.py FrameTools), once pywebview has written it in. */
function tools() {
  if (window.pywebview?.api?.ensure) return Promise.resolve(window.pywebview.api);
  return new Promise((resolve) => {
    window.addEventListener("pywebviewready", () => resolve(window.pywebview.api), { once: true });
  });
}

/** The kept choices, written where the shared modules read theirs: the zoom's before it binds. */
function seed(prefs) {
  try {
    if (prefs.zoom && prefs.zoom !== NORMAL) localStorage.setItem(ZOOM_KEY, String(prefs.zoom));
    else localStorage.removeItem(ZOOM_KEY);
  } catch (_e) {
    // the window says the zoom at its own size: nothing worse
  }
}

/** What the pilot chose here, as the app keeps it (frame.py clean_prefs). */
function choices() {
  return {
    language: language(),
    theme: document.documentElement.dataset.theme || "",
    textSize: savedTextSize(),
    zoom: savedZoom(),
    smallMap,
  };
}

/** Keep what the pilot chose with the app, which gives it back at the next start. */
async function keep() {
  const now = choices();
  const said = JSON.stringify(now);
  if (said === keptAs) return;
  keptAs = said;
  try {
    await (await tools()).keep(now);
  } catch (_e) {
    keptAs = null; // asked again at the next change
  }
}

// ------------------------------------------------------------------ the parts' pages

function post(part, message) {
  if (!loaded[part]) return;
  frames[part]?.contentWindow?.postMessage(message, "*");
}

/** The room the foot takes over the right end of a page's own (styles.css html.in-frame): its
 * width and its gap to the page's foot's end, whatever room a page's scroll bar takes (placeFoot;
 * counted from the window's edge, that room counted twice on Windows). */
function footRoom() {
  const gap = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--pad")) || 12;
  return Math.max(0, Math.ceil($("frame-foot").getBoundingClientRect().width + gap + 12));
}

/** Give `part`'s page what the pilot chose here, and the room the foot takes. */
function tellPage(part) {
  const { language: lang, theme, textSize } = choices();
  post(part, { type: "frame:prefs", prefs: { language: lang, theme, textSize, smallMap } });
  post(part, { type: "frame:foot", width: footRoom() });
}

const tellPages = () => PARTS.forEach(tellPage);

/** Show `part`: its page loaded the first time, and what it takes started (frame.py ensure). */
async function show(part) {
  if (!PARTS.includes(part)) return;
  const before = shownPart === part ? null : shownPart;
  shownPart = part;
  for (const p of PARTS) {
    frames[p].toggleAttribute("inert", p !== part);
    document.querySelector(`.frame-part[data-part='${p}']`)?.setAttribute("aria-pressed", String(p === part));
  }
  drawTabs();
  drawStates();
  drawUpdate();
  placeFoot();
  if (before) post(before, { type: "frame:hidden" });
  if (!loaded[part]) {
    loaded[part] = true;
    try {
      const url = await (await tools()).ensure(part, Boolean(askWelcome[part]));
      if (url) frames[part].src = url;
      else loaded[part] = false;
    } catch (_e) {
      loaded[part] = false; // asked again at the next click
    }
  } else if (before) {
    post(part, { type: "frame:shown" });
  }
  frames[part].focus();
}

/** Forget `part`'s page, loaded again the next time it is shown. */
function forget(part) {
  loaded[part] = false;
  tabsOf[part] = [];
  currentOf[part] = "";
  footOf[part] = null;
  busyOf[part] = "";
  unsavedOf[part] = "";
  updateOf[part] = null;
}

/** Load the page of the part shown again, back on the same screen. A build or Live goes on: the
 * page only shows them. The new page replaces the old one directly: emptied first, the frame could
 * stay empty. */
function reload() {
  const part = shownPart;
  backTo[part] = currentOf[part] || backTo[part]; // the page loading may not have said it yet
  forget(part);
  show(part);
}

/** True while a new version is being installed. */
const updating = () => PARTS.some((part) => updateOf[part]?.state === "updating");

/** Reload, asked of the button or of its keys: a question first while settings are not saved. */
function askReload() {
  if (updating() || document.querySelector("dialog[open]")) return;
  if (!unsavedOf[shownPart]) {
    reload();
    return;
  }
  askIn($("reload-confirm"), "reload", reload);
}

/** Show `dialog`, whose button `yes` does `act`; its other button and Escape only close it. */
function askIn(dialog, yes, act) {
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  dialog.addEventListener("close", () => {
    if (dialog.returnValue === yes) act();
  }, { once: true });
  dialog.showModal();
}

/** Take, once, what a page had kept of its own, where the app kept nothing yet. */
function adopt(own) {
  if (!pending.size || !own) return;
  if (pending.has("language") && (own.language === "en" || own.language === "fr")) {
    pending.delete("language");
    if (own.language !== language()) {
      setLanguage(own.language, true);
      languageChanged();
    }
  }
  if (pending.has("theme") && typeof own.theme === "string") {
    pending.delete("theme");
    applyTheme(own.theme);
  }
  if (pending.has("textSize") && TEXT_SIZES.includes(Number(own.textSize))) {
    pending.delete("textSize");
    applyTextSize(Number(own.textSize));
    textSizeRefresh?.();
  }
  keep();
  tellPages();
}

function heard(event) {
  const part = PARTS.find((p) => frames[p]?.contentWindow === event.source);
  if (!part || !LOOPBACK.test(event.origin)) return;
  const data = event.data || {};
  if (data.type === "page:ready") {
    adopt(data.prefs);
    tellPage(part);
    if (part !== shownPart) post(part, { type: "frame:hidden" }); // left before it was ready
    if (backTo[part]) post(part, { type: "frame:show", screen: backTo[part] });
    backTo[part] = "";
  } else if (data.type === "page:tabs") {
    // told at each of its statuses (Live's every second): drawn again only when it changed, so
    // that the tabs under the pointer stay as they are
    const tabs = Array.isArray(data.tabs) ? data.tabs : [];
    const current = data.current || "";
    const busy = typeof data.busy === "string" ? data.busy : "";
    const unsaved = typeof data.unsaved === "string" ? data.unsaved : "";
    const moved = JSON.stringify([tabs, current]) !== JSON.stringify([tabsOf[part], currentOf[part]]);
    const changed = busy !== busyOf[part];
    tabsOf[part] = tabs;
    currentOf[part] = current;
    busyOf[part] = busy;
    unsavedOf[part] = unsaved;
    updateOf[part] = data.update && typeof data.update === "object" ? data.update : null;
    if (moved && part === shownPart) drawTabs();
    else if (part === shownPart) markUnsaved();
    if (changed) drawStates();
    drawUpdate();
  } else if (data.type === "page:zoom") {
    // the zoom's keys typed in a page: the window's zoom, which is the frame's (zoom.js)
    const key = zoomKey(Number(data.step) || 0);
    document.dispatchEvent(new KeyboardEvent("keydown", { key, metaKey: true, ctrlKey: true, cancelable: true }));
  } else if (data.type === "page:small-map") {
    smallMap = data.small === true;
    PARTS.filter((p) => p !== part).forEach(tellPage);
    keep();
  } else if (data.type === "page:reload") {
    askReload();
  } else if (data.type === "page:choose") {
    askWelcome[part] = false;
    if (part === "live" && data.part === "build") {
      forget("live");
      frames.live.src = "about:blank";
    }
    show(data.part);
  } else if (data.type === "page:foot") {
    const height = Number(data.height);
    footOf[part] = height > 0 ? { height, right: Math.max(0, Number(data.right) || 0) } : null;
    if (part === shownPart) placeFoot();
  }
}

// ------------------------------------------------------------------ the bar and the foot

function drawParts() {
  for (const p of PARTS) {
    const name = document.querySelector(`.frame-part[data-part='${p}'] .frame-part-name`);
    if (name) name.textContent = word(p);
  }
  $("frame-parts").setAttribute("aria-label", word("parts"));
  const button = $("frame-reload");
  button.setAttribute("aria-label", word("reload"));
  button.title = `${word("reload")} (${isMac() ? "⌘R" : "Ctrl+R"})`;
  for (const name of ["title", "text", "go"]) $(`reload-${name}`).textContent = word(`reload_${name}`);
}

/** The part shown's screens, as its page gave them: a click shows one there. */
function drawTabs() {
  const part = shownPart;
  $("nav").replaceChildren(...(part ? tabsOf[part] : []).map(({ id, label }) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "nav-btn";
    button.dataset.screen = id;
    button.textContent = label;
    if (id === currentOf[part]) button.setAttribute("aria-current", "page");
    button.addEventListener("click", () => post(part, { type: "frame:show", screen: id }));
    return button;
  }));
  markUnsaved();
}

/** Put a dot on the Settings tab while its page has unsaved settings. Keep the same button, because
 * a tab drawn again during a press loses the click. */
function markUnsaved() {
  const button = $("nav").querySelector("[data-screen='settings']");
  if (!button) return;
  button.classList.toggle("is-unsaved", Boolean(unsavedOf[shownPart]));
  button.title = unsavedOf[shownPart];
}

/** The other part's state beside its name; nothing beside the part shown, whose page says it. */
function drawStates() {
  for (const p of PARTS) {
    const text = p === shownPart ? "" : stateWord(p, busyOf[p], language());
    const el = $(`state-${p}`);
    el.textContent = text;
    el.hidden = !text;
  }
}

/** Draw the version beside the app's name from what the shown page knows. Until that page has
 * loaded, use what the other one knows and leave the button disabled. */
function drawUpdate() {
  const own = updateOf[shownPart];
  drawVersion(given.version || "", own || updateOf.build || updateOf.live, Boolean(own));
  $("frame-reload").disabled = updating(); // loading a page could start its server again as the app quits
}

/** The foot over the right end of the shown page's own, as tall as it and left of its scroll bar;
 * on its own where the page has none (the welcome). */
function placeFoot() {
  const own = shownPart ? footOf[shownPart] : null;
  const foot = $("frame-foot");
  foot.classList.toggle("frame-foot-alone", !own);
  foot.style.height = own ? `${own.height}px` : "";
  foot.style.right = own && own.right ? `calc(var(--pad) + ${own.right}px)` : "";
}

function languageChanged() {
  applyStatic(document);
  $("lang-select").value = language();
  zoomRefresh?.();
  textSizeRefresh?.();
  drawParts();
  drawStates();
  drawUpdate();
  drawBell(lastMessages);
  if ($("messages").open) drawMessages(lastMessages);
}

/**
 * The question before quitting while something runs, in OrthoStudio XP's own dialog (#quit-confirm,
 * put here from its page by frame.py): what runs said by the app (frame.py quit_words), Stay or
 * Quit; nothing runs, gone at once. The frame's Quit and the app's (Cmd+Q, its menu's, the
 * Dock's, the close button on Windows and Linux: frame.py may_quit) ask here alike, as OrthoStudio
 * XP's page asked before 1.1 (the user, 2026-10-09: not a box of the system's).
 */
async function askQuit() {
  const dialog = $("quit-confirm");
  if (dialog.open) return;
  const api = await tools();
  const { ask, lines } = await api.quit_words();
  if (!ask) {
    await api.quit_now();
    return;
  }
  $("quit-confirm-text").replaceChildren(...lines.map((line) => {
    const p = document.createElement("p");
    p.textContent = line;
    return p;
  }));
  askIn(dialog, "quit", () => api.quit_now());
}

/** The bell: its red dot with the count of messages not read, none when all are read. */
function drawBell(state) {
  const count = $("frame-bell-count");
  const unread = state?.unread || 0;
  count.textContent = unread > 9 ? "9+" : String(unread);
  count.hidden = unread === 0;
  const bell = $("frame-bell");
  const said = unread === 1 ? word("unread_one") : word("unread").replace("{n}", unread);
  bell.title = word("bell") + (unread ? ` (${said})` : "");
  bell.setAttribute("aria-label", bell.title);
}

let lastMessages = null;

/** The bell's state, asked of the app (frame.py FrameTools.messages), which reads the host. */
async function askMessages() {
  const api = await tools();
  if (!api.messages) return;
  lastMessages = await api.messages();
  drawBell(lastMessages);
}

/** The messages page: newest first, plain text, a link opened in the system's browser (a
 * target="_blank" link, as the update banner's); those shown are read once it opens. */
function drawMessages(state) {
  const lang = language();
  const items = (state?.messages || []).map((m) => {
    const li = document.createElement("li");
    li.className = m.read ? "frame-message" : "frame-message frame-message-new";
    const when = document.createElement("time");
    when.dateTime = m.date;
    when.textContent = messageDate(m.date, lang);
    const title = document.createElement("h3");
    title.textContent = m.title[lang] || m.title.en;
    const text = document.createElement("p");
    text.textContent = m.text[lang] || m.text.en;
    li.append(when, title, text);
    if (m.link) {
      const a = document.createElement("a");
      a.href = m.link;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = word("more");
      li.append(a);
    }
    return li;
  });
  $("messages-title").textContent = word("messages");
  $("messages-close").textContent = word("close");
  $("messages-none").textContent = word("no_messages");
  $("messages-none").hidden = items.length > 0;
  $("messages-list").replaceChildren(...items);
}

async function showMessages() {
  const api = await tools();
  if (!api.messages) return;
  const state = await api.messages();
  drawMessages(state);
  const dialog = $("messages");
  if (!dialog.open) dialog.showModal();
  const ids = (state.messages || []).filter((m) => !m.read).map((m) => m.id);
  lastMessages = ids.length ? await api.messages_read(ids) : state;
  drawBell(lastMessages);
}

function toast(text) {
  const box = $("toast");
  box.textContent = text;
  box.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { box.hidden = true; }, 2500);
}

function boot() {
  frames.build = $("part-build");
  frames.live = $("part-live");
  const prefs = given.prefs || {};
  if (given.kept) {
    seed(prefs);
    setLanguage(prefs.language || detectLanguage(), true);
    applyTheme(prefs.theme || "");
    applyTextSize(prefs.textSize || 100);
  } else {
    setLanguage(detectLanguage());
    applyTheme(storedTheme());
    applyTextSize(savedTextSize());
  }
  smallMap = prefs.smallMap === true;
  keptAs = given.kept ? JSON.stringify(choices()) : null;
  applyStatic(document);
  $("lang-select").value = language();
  drawParts();
  drawUpdate();

  const check = () => {
    frames[shownPart]?.focus(); // the banner's button takes the keyboard there
    post(shownPart, { type: "frame:update" });
  };
  bindVersion(check, () => post(shownPart, { type: "frame:update-read" }));
  $("lang-select").addEventListener("change", (event) => {
    pending.delete("language");
    setLanguage(event.target.value, true);
    languageChanged();
    tellPages();
    keep();
  });
  $("theme-btn").addEventListener("click", () => {
    pending.delete("theme");
    applyTheme(themeAsked());
    tellPages();
    keep();
  });
  // OrthoStudio XP's own Quit (frame.py frame_page), which its page shows once its engine may stop
  $("quit-btn").hidden = false;
  $("quit-btn").addEventListener("click", () => {
    askQuit().catch(() => {}); // the app's own Quit stays
  });
  // the app's Quit asks here (frame.py may_quit): true once the dialog can be shown, else the app
  // asks in the system's box
  window.askQuit = () => {
    if (!$("quit-confirm") || !window.pywebview?.api?.quit_words) return false;
    askQuit().catch(() => {});
    return true;
  };
  for (const button of document.querySelectorAll(".frame-part")) {
    button.addEventListener("click", () => show(button.dataset.part));
  }

  textSizeRefresh = bindTextSize($("text-size"));
  bindCredits($("status-credits"));
  $("text-size").addEventListener("change", () => {
    pending.delete("textSize");
    tellPages();
    keep();
  });
  zoomRefresh = bindZoom(toast, $("status-zoom"));
  // the zoom's level is written again whenever it changes: kept then (keep says nothing new else)
  const level = document.querySelector("#status-zoom [data-zoom='level']");
  if (level) new MutationObserver(() => keep()).observe(level, { childList: true, characterData: true, subtree: true });
  // the room the foot takes follows its width: the text size, the language, the zoom shown or not
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(() => PARTS.forEach((p) => post(p, { type: "frame:foot", width: footRoom() }))).observe($("frame-foot"));

  $("frame-reload").addEventListener("click", askReload);
  document.addEventListener("keydown", (ev) => {
    if (!isReloadKey(ev)) return;
    ev.preventDefault();
    if (!ev.repeat) askReload();
  });
  $("frame-bell").addEventListener("click", () => {
    showMessages().catch(() => {});
  });
  $("messages-close").addEventListener("click", () => $("messages").close());
  drawBell(null);
  // the app reads the host when due (frame.py read_messages); the page asks the app, a local call
  askMessages().catch(() => {});
  setInterval(() => askMessages().catch(() => {}), MESSAGES_ASK_MS);

  window.addEventListener("message", heard);
  window.showPart = (part) => show(part); // frame.py show_part
  show(PARTS.includes(given.first) ? given.first : "build");
}

if (typeof document !== "undefined" && document.getElementById("part-build")) boot();
