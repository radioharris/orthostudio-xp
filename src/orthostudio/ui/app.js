// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// OrthoStudio XP web page. Native ES module: state, API client (real or mock),
// rendering functions, SSE handling. No framework, no dependency, no external URL.

import {
  applyStatic,
  codeText,
  detectLanguage,
  fmtBytes,
  fmtKB,
  fmtDate,
  fmtDuration,
  fmtEstimate,
  fmtGB,
  fmtInt,
  fmtMB,
  fmtMbps,
  fmtNum,
  fmtRange,
  homely,
  shortPath,
  language,
  reliefName,
  setLanguage,
  setUserHome,
  t,
  tOpt,
} from "./i18n.js";
import { PHOTO_LOOKS, photoValues } from "./colour.js";
import { TEXTURE_MB, ZONES_FORMAT, ZONE_ZL_MIN, normalizeZone, parseTile, tileName, validateZonesDocument, zoneTextureKeys } from "./geo.js";
import { PLAN_KEY, defaultLevels, excluding, groupsOf, levelOf, newFlightPlan, readSaved, restoredPlan, squaresOf, toSaved, withPlan, withoutPlan } from "./flightplan.js";
import { createPlanMap, detailLabel, detailName } from "./map.js";
import { createCloudMode, progressWords, taskWords } from "./clouds.js";
import { colourPreview } from "./preview.js";
import { renderSubjects } from "./subjects.js";
import { defaultsKeepingFolders, profileDiffers, profileDiffersText, profileNameProblem, refusedValueText, renderSettingsView, sameValue, settingsSummary } from "./settings.js";
import { bindFind, bindFindKeys, findForget } from "./find.js";
import { bindFoot, closeFoot } from "./foot.js";
import { bindZoom } from "./zoom.js";
import { bindCredits } from "./credits.js";
import { applyTheme as keepTheme, storedTheme, themeAsked } from "./theme.js";
import { applyTextSize, bindTextSize, savedTextSize } from "./textsize.js";
import { bindFrame, inFrame } from "./embed.js";
import { keepForThisVisit, keepPlace, pageKeep, pageKept, showPlace } from "./kept.js";
import { bindUpdate } from "./update.js";
import { bindVersion, drawVersion } from "./version.js";
import { applySmallMap, bindMapSize, drawMapSize } from "./mapsize.js";
import { bindHelp, h } from "./dom.js";
import { countryName, sourceAddressProblem, sourceGroups, sourceGroupTitle, sourceLabel, tilesNotCovered } from "./sources.js";

// ------------------------------------------------------------------ constants

// `location` is read only in a browser: node imports this module in the tests.
const PARAMS = pageParams(typeof location === "undefined" ? "" : location.href);
const MOCK = isOn(PARAMS.get("mock"));
if (MOCK) keepForThisVisit(); // the demo never touches the pilot's own choices (kept.js)
/** Options written after the route (`#plan?mock=1`), kept as the route changes: read once, since
 * moving to another screen rewrites the hash and would otherwise drop them on the next load. */
const HASH_OPTIONS =
  typeof location === "undefined" || !location.hash.includes("?")
    ? ""
    : `?${location.hash.split("?").slice(1).join("?")}`;

/** The page's options, from the address: the query, plus one written after the `#` route.
 *
 * `?mock=1` is the switch, and `#plan?mock=1` a natural way to write it that silently showed the
 * real engine instead (a user, 2026-09-18): both are read, the query first. */
export function pageParams(href) {
  const text = String(href || "");
  const route = text.indexOf("#");
  const query = (part) => {
    const mark = part.indexOf("?");
    return new URLSearchParams(mark >= 0 ? part.slice(mark + 1) : "");
  };
  const params = query(route >= 0 ? text.slice(0, route) : text);
  if (route >= 0) {
    for (const [name, value] of query(text.slice(route))) {
      if (!params.has(name)) params.append(name, value);
    }
  }
  return params;
}

/** Whether an option written in the address is on: `1`, `true`, `yes`, `on`, or the bare name. */
export function isOn(value) {
  return value !== null && ["", "1", "true", "yes", "on"].includes(String(value).toLowerCase());
}
/**
 * `?mock=1&fail=...` shows an error path of the mock: `zones` refuses every PUT /api/zones;
 * `zone-conflict` changes the zones behind the page's back before its first save (409);
 * `zone-problem` answers GET /api/zones with a zone the engine flags and an entry it cannot
 * read; `disk` gives an estimate with less than twice the space needed free; `xplane` says that
 * X-Plane is running (the Library refuses to add, remove or delete a tile); `busy` refuses a
 * delete as if a build were running; `clean` deletes a tile but cannot free its cache space (the
 * delete's `warning`); `no-xplane` knows no X-Plane 12 folder until one is saved in Settings
 * (Estimate and Build are refused with `XP_DIR_NOT_FOUND`, as on a computer without X-Plane);
 * `no-data-disk` keeps the data on a disk that is not plugged in until Settings save another
 * folder (Estimate and Build are refused with `CFG_DATA_DIR_MISSING`). Saving a data folder whose
 * name says exFAT or FAT32 is refused, as on such a disk.
 */
const MOCK_FAIL = PARAMS.get("fail");
/** `?mock=1&profiles=2` starts the demo with two settings profiles; none otherwise, as on a
 * computer where no second set of settings was ever kept. */
const MOCK_PROFILES = Number(PARAMS.get("profiles")) || 0;
/** What every profile shares (orthostudio.config.profiles.COMPUTER_SETTINGS; a test keeps the two
 * equal). */
export const COMPUTER_SETTINGS = [
  "essential.xplane_dir",
  "essential.data_dir",
  "essential.simbrief_user",
  "essential.relief.private_sources",
  "expert.osm_folder",
  "expert.osm_library",
  "expert.osm_library_token",
  "expert.patches_dir",
  "expert.check_updates",
  "expert.build_memory",
  "expert.clouds_half_processor",
];
/** `?mock=1&speed=10` runs the mock builds ten times faster (the tests use it); 1 by default. */
const MOCK_SPEED = Math.min(100, Math.max(0.1, Number(PARAMS.get("speed")) || 1));
const STATIC = "static/";
/** Browsers refuse a keepalive request whose body passes 64 KiB: below this, a save may use it. */
export const KEEPALIVE_MAX_BYTES = 60000;

/** Where the page keeps the Library's sort (`{key, dir}`, kept.js). */
const LIBRARY_SORT_KEY = "osxp.librarySort";

export const STEPS = ["osm", "relief", "terrain", "coast", "imagery", "assembly", "install"];

/** Node role → user step: the engine's `ROLE_STAGE` (orthostudio.api.stages; a test keeps the two equal).
 * The journal gives each node event its `role` and `stage`; the report's nodes carry `role`. */
export const ROLE_STEP = {
  osm: "osm",
  coastline: "osm",
  dem: "relief",
  vectors: "terrain",
  mesh: "terrain",
  masks: "coast",
  textures: "imagery",
  night: "assembly",
  xp12: "assembly",
  dsf: "assembly",
  overlay: "assembly",
  pack: "assembly",
  install: "install",
  put_back: "install",
};

/** Rule name → user step, for the node ids of the P2b contract (`+43+005/tile.dsf#2`) that older
 * mock files and journals still carry. */
export const NODE_STEP = {
  "tile.textures": "imagery",
  "xp12.rasters": "assembly",
  "tile.dsf": "assembly",
  "tile.overlay": "assembly",
  "tile.pack": "assembly",
  "tile.install": "install",
};

const TILE_RE = /^[+-]\d{2}[+-]\d{3}$/;
const STEP_KEYS = {
  osm: () => t("step.osm"),
  relief: () => t("step.relief"),
  terrain: () => t("step.terrain"),
  coast: () => t("step.coast"),
  imagery: () => t("step.imagery"),
  assembly: () => t("step.assembly"),
  install: () => t("step.install"),
};
const STATE_KEYS = {
  queued: () => t("state.pending"),
  pending: () => t("state.pending"),
  running: () => t("state.running"),
  done: () => t("state.done"),
  built: () => t("state.done"),
  hit: () => t("state.hit"),
  failed: () => t("state.failed"),
  skipped: () => t("state.skipped"),
  cancelled: () => t("state.cancelled"),
  waiting: () => t("state.waiting"),
  stopped: () => t("state.stopped"),
  not_started: () => t("state.not_started"),
  finished: () => t("state.finished"),
};
const SEV_KEYS = {
  blocking: () => t("sev.blocking"),
  degraded: () => t("sev.degraded"),
  info: () => t("sev.info"),
};
// What the engine actually reports today, in the order the panel shows it. The vector-stage
// decisions (lakes treated as sea, runways rejected, airports dropped) come back when the
// vectors are OrthoStudio XP's own in P4; showing them as permanent zeros would be a lie.
const DECISION_KEYS = {
  textures_total: () => t("works.dec_textures"),
  textures_built: () => t("works.dec_built"),
  textures_hits: () => t("works.dec_cached"),
  IMG_TILE_PARENT_FALLBACK: () => t("works.dec_parent_fallback"),
  IMG_TILE_PLACEHOLDER: () => t("works.dec_placeholder"),
  TEX_MISSING: () => t("works.dec_tex_missing"),
};
/** Codes the report lists only when they happened, in plain words (the code in the tooltip). */
const EXTRA_DECISION_KEYS = {
  SYS_UPSTREAM_FAILED: () => t("works.dec_upstream"),
  DEM_OVERLAY_UNAVAILABLE: () => t("works.dec_no_overlay"),
  textures_second_pass: () => t("works.dec_second_pass"),
  textures_recovered: () => t("works.dec_recovered"),
};

// ------------------------------------------------------------------ state

const state = {
  screen: "plan",
  status: null,
  /** GET /api/sizes: the store's and the downloaded images' bytes, which the status bar shows when
   * they come (measured apart from the status: no screen waits for them). */
  sizes: null,
  /** GET /api/clouds: the Library's Clouds cells by row path; ``null`` until first read, its
   * column's heading turning meanwhile. */
  clouds: null,
  /** GET /api/cloud-searches: the cloud searches under way and waiting, in their order, read every
   * second while there are some: the Library's line and its rows say them. */
  searches: [],
  /** The tiles whose clouds are being forgotten now (`forgetClouds`): their cell turns. */
  forgetting: new Set(),
  /** A run of the bar over the tiles picked (Forget… of the clouds one after the other, the
   * Night's Add and Remove two at a time), ``{say, i, n, stop}``: ``i`` tiles of ``n`` begun, said
   * by its line in ``say(i, n)``'s words, and whether Stop was asked (the run ends once the tiles
   * under way are done). */
  libraryRun: null,
  providers: [],
  settings: null,
  schema: null,
  settingsDraft: null,
  tiles: [],
  /** The chosen squares the pilot chose by hand (a click, a sweep, a name, an airport, a zone),
   * as opposed to those the flight plan chose: they take step 1's level (flightplan.js). */
  byHand: new Set(),
  /** The level of step 1's list: the level of the squares chosen by hand. */
  planZl: null,
  airport: null,
  /** The flight plan of step 1 (flightplan.js): the engine's answer, its two levels and the
   * squares the pilot took out of it; `cut` and `lastKept` say where a build's cap stopped it. */
  flightPlan: null,
  plan: null,
  /** Step 3's error: `{message}` (the page's own sentence) or `{err}` (an engine answer). */
  planError: null,
  jobs: [],
  jobId: null,
  job: null,
  log: [],
  source: null,
  library: [],
  /** GET /api/library answered at boot, or failed: the map waits for it, to open on the tiles
   * installed rather than on Europe and then jump (app.js boot). */
  libraryKnown: false,
  /** The folder the Library shows the tiles of (`tileFolder`'s key), or "" for every folder. */
  libraryFolder: "",
  libraryShow: "",
  /** The tiles picked to be filed elsewhere, by their row's key (the atelier, step 3). */
  libraryPicked: new Set(),
  /** The filing under way: `{n, i, tile, folder, stop, progress}`, or null. */
  filing: null,
  /** Tiles picked being built again: estimated, asked, then sent (the Library's Build again…). */
  rebuilding: false,
  /** Build again is working out the cost of the tiles picked: the bar shows a spinner. */
  rebuildEstimating: false,
  bulk: null,
  /** GET /api/patches: the tiles the saved folder of patches has something for (the Plan). */
  patches: null,
  /** The same for the folder Settings shows, saved or not. */
  settingsPatches: null,
  /** GET /api/profiles: `{current, profiles, computer}`, or null (an engine before them). */
  profiles: null,
  /** Why the profiles could not be read, said at the top of Settings. */
  profilesError: null,
  /** A rename or a deletion asked at the top of Settings: `{mode, value}`, or null. */
  profileEdit: null,
  /** What refused the last rename or deletion, said under the profile's line. */
  profileError: null,
  /** A profile is being made current, renamed, deleted or created: its buttons wait. */
  profileBusy: false,
  /** Save as a new profile asks for its name in Save's bar. */
  newProfile: false,
  busy: false,
  jobsClearing: false,
};

/** The map, the zones and the drawing tools of the Plan (map.js); created by boot() so that the
 * zones load with the rest. The tile selection stays in `state.tiles`. */
let planMap = null;
/** The Plan's cloud mode (``clouds.js``), opened on a built tile from the Library. */
let cloudMode = null;

// ------------------------------------------------------------------ DOM helpers

const $ = (id) => document.getElementById(id);

function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

/**
 * Make the children of `live` show what those of `fresh` show, changing only what differs: a text,
 * an attribute, a field's value. A screen drawn anew at each change flashed in the Mac's window,
 * whose engine painted every node again, and a number field was replaced under its own arrows (a
 * user, 2026-09-21): what has not changed is not touched now, whatever the change. Children are
 * matched by `id`, else by `data-focus-key`, else by their place among those of the same kind.
 */
export function morphChildren(live, fresh) {
  const keyOf = (n) => (n.nodeType === 1 ? n.id || n.dataset?.focusKey || null : null);
  const kindOf = (n) => (n.nodeType === 1 ? n.tagName : `#${n.nodeType}`);
  const keyed = new Map();
  const unkeyed = new Map();
  for (const n of live.childNodes) {
    const key = keyOf(n);
    if (key) keyed.set(key, n);
    else unkeyed.set(kindOf(n), [...(unkeyed.get(kindOf(n)) || []), n]);
  }
  const wanted = [...fresh.childNodes].map((n) => {
    const key = keyOf(n);
    const match = key ? keyed.get(key) : unkeyed.get(kindOf(n))?.shift();
    if (key) keyed.delete(key);
    return match ? morphNode(match, n) : n;
  });
  // in order, moving only what is out of place; what is left over goes
  let at = live.firstChild;
  for (const n of wanted) {
    if (n === at) at = at.nextSibling;
    else live.insertBefore(n, at);
  }
  while (at) {
    const next = at.nextSibling;
    live.removeChild(at);
    at = next;
  }
}

/** Elements whose handlers act on what they were drawn with: one of them whose attributes change
 * is replaced, and comes in with handlers of its own. */
const MORPH_WHOLE = new Set(["INPUT", "SELECT", "TEXTAREA", "BUTTON", "CANVAS"]);

function sameAttributes(a, b) {
  if (a.attributes.length !== b.attributes.length) return false;
  for (const { name, value } of a.attributes) if (b.getAttribute(name) !== value) return false;
  return true;
}

/**
 * `live` made to show what `fresh` shows, when it can be kept, else `fresh` to put in its place.
 * A control's state lives in its properties (value, ticked), set where it differs, except the value
 * of the field being typed in, which is the user's. An element whose content is drawn later (a
 * canvas) says what it shows in `data-version`, and is kept or replaced whole by it.
 */
function morphNode(live, fresh) {
  if (live.nodeType !== fresh.nodeType) return fresh;
  if (live.nodeType !== 1) {
    if (live.nodeValue !== fresh.nodeValue) live.nodeValue = fresh.nodeValue;
    return live;
  }
  if (live.tagName !== fresh.tagName) return fresh;
  const versioned = live.dataset.version != null || fresh.dataset.version != null;
  if (versioned || MORPH_WHOLE.has(live.tagName)) {
    if (!sameAttributes(live, fresh)) return fresh;
  } else {
    for (const { name } of [...live.attributes]) if (!fresh.hasAttribute(name)) live.removeAttribute(name);
    for (const { name, value } of fresh.attributes) if (live.getAttribute(name) !== value) live.setAttribute(name, value);
  }
  if (!versioned) morphChildren(live, fresh);
  const typing = typeof document !== "undefined" && live === document.activeElement;
  if ("value" in fresh && live.tagName !== "LI" && !typing && live.value !== fresh.value) live.value = fresh.value;
  if ("checked" in fresh && live.checked !== fresh.checked) live.checked = fresh.checked;
  return live;
}

function pill(text, kind) {
  return h("span", { class: `pill pill-${kind}` }, text);
}

let toastTimer = 0;
function toast(message, kind = "info") {
  const el = $("toast");
  el.textContent = message;
  el.className = `toast${kind === "fail" ? " toast-fail" : ""}`;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 4000);
}

// ------------------------------------------------------------------ API client

class ApiError extends Error {
  constructor(status, detail) {
    super(`HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

/** The error object of a failed call: the engine wraps it as {"error": {code, message, remedy,
 * context, ...}} (api/app.py), the mock and FastAPI's own errors do not. */
function errorDetail(err) {
  if (!(err instanceof ApiError)) return null;
  const d = err.detail;
  if (d && typeof d === "object" && d.error && typeof d.error === "object") return d.error;
  return d && typeof d === "object" ? d : null;
}

/**
 * [message, remedy] of an engine error: the page's words for the codes it knows, except for
 * ZONE_INVALID, whose message names the zone and says what is wrong with it (the page's generic
 * line would point at a zone the list may not show). Unknown codes keep the engine's words.
 */
export function codeWords(err) {
  const e = err && typeof err === "object" ? err : {};
  const own = [e.message || "", e.remedy || ""];
  if (e.code === "ZONE_INVALID" && e.message) return own;
  return codeText(e.code, e.context) || own;
}

/** An error in one line: its code, what happened, and what to do. The engine sends both halves,
 * and the line kept only the first: every toast and every note under a
 * button said what went wrong and never what to do about it (found in review, 2026-09-24). */
export function errorMessage(err) {
  if (err instanceof ApiError) {
    const d = errorDetail(err);
    if (d) {
      if (d.code) return `${d.code}: ${codeWords(d).filter(Boolean).join(" ")}`;
      if (typeof d.detail === "string") return d.detail;
      if (Array.isArray(d.detail)) {
        return d.detail.map((x) => `${(x.loc || []).join(".")}: ${x.msg}`).join("; ");
      }
    }
    if (err.status === 409) return t("err.conflict");
    return t("app.error_network", { status: err.status });
  }
  return err && err.message ? err.message : t("err.unknown");
}

/** True when a body of UTF-8 text stays under KEEPALIVE_MAX_BYTES (checked cheaply first). */
export function keepaliveAllowed(text) {
  if (typeof text !== "string" || text.length >= KEEPALIVE_MAX_BYTES) return false;
  return text.length * 3 < KEEPALIVE_MAX_BYTES || new TextEncoder().encode(text).byteLength < KEEPALIVE_MAX_BYTES;
}

/** options: `headers` (added to the request), `keepalive` (asked for; granted to small bodies only,
 * since a larger one would make the browser refuse the request outright). */
async function api(method, path, body, options = {}) {
  if (MOCK) return mockApi(method, path, body, options);
  const init = { method, headers: { Accept: "application/json", ...(options.headers || {}) } };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
    if (options.keepalive && keepaliveAllowed(init.body)) init.keepalive = true;
  }
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = null;
    try {
      detail = await res.json();
    } catch (_e) {
      detail = null;
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return null;
  const text = await res.text();
  return text ? JSON.parse(text) : null;
}

// ------------------------------------------------------------------ mock API (?mock=1)

const mock = { cache: new Map(), jobs: new Map(), nextId: 1, library: null, zones: null, revisions: 0, conflicted: false, pastCleared: false, settingsSaved: false };

/** `fail=no-xplane`: the X-Plane 12 folder the mock knows, none until Settings saved one. */
function mockXplaneDir() {
  return mock.settingsSaved ? mock.cache.get("settings")?.essential?.xplane_dir || null : null;
}

/** `fail=no-data-disk`: the data folder saved before, on a disk that is not plugged in. */
const MOCK_AWAY_DISK = "/Volumes/SSD/OrthoStudio";

/** The data folder the mock's settings hold: null for OrthoStudio XP's own folder. */
function mockDataDir() {
  if (mock.settingsSaved) return mock.cache.get("settings")?.essential?.data_dir || null;
  return MOCK_FAIL === "no-data-disk" ? MOCK_AWAY_DISK : null;
}

/** The mock's tiles OrthoStudio XP built and filed outside the atelier (its `tiles` folder). */
function mockFiledTiles() {
  const atelier = `${mockDataDir() || "/Users/pilot/.orthostudio"}/tiles`;
  return libraryTiles(mock.library || []).filter((e) => e.built_by === "osxp" && String(e.path).replace(/[\\/][^\\/]*$/, "") !== atelier);
}

/** Disk space's figures in the mock: a cache keeping the relief and the mesh in two forms. */
function mockDisk() {
  return { store_bytes: 14.8e9, shared_bytes: 6.2e9, finder_extra_bytes: 9.3e9, unused_bytes: 2.4e9, doubles_bytes: 0.6e9, apart_tiles: 3, apart_bytes: 1.1e9, twice_bytes: 0.8e9, compacted: false, images_bytes: 3.1e9, mapcache_bytes: 12e6, relief_bytes: 1.4e9 };
}

/** `GET /api/disk`'s figures of their cache, as the engine gives them: some 2.1 GB of tile data
 * and 0.7 GB of image pieces a tile, nothing for one whose cache was freed (`POST /api/clean`). */
function mockFiledCache() {
  const filed = mockFiledTiles();
  const kept = filed.filter((e) => !mock.filedFreed?.has(e.path)).length;
  // their relief and mesh's second forms are theirs too, gone with a compaction or with them
  const twice = mock.disk?.compacted ? 0 : kept * 0.1e9;
  return { filed_tiles: filed.length, filed_bytes: kept * 2.1e9, filed_apart_bytes: kept * 2.1e9, filed_images_bytes: kept * 0.7e9, twice_filed_bytes: twice };
}

/** Like the engine: nothing is estimated or built while the data folder's disk is unplugged. */
function mockCheckDataDisk() {
  const dir = mockDataDir();
  if (MOCK_FAIL !== "no-data-disk" || dir !== MOCK_AWAY_DISK) return;
  throw new ApiError(422, { error: { code: "CFG_DATA_DIR_MISSING", severity: "blocking", action: "stop", message: `The data folder ${dir} was not found.`, remedy: "Plug in the disk it is on, or choose another folder in Settings.", context: { path: dir } } });
}

/** Like the engine (api/specs.py make_specs): nothing is estimated or built without X-Plane 12. */
function mockCheckXplane() {
  if (MOCK_FAIL !== "no-xplane" || mockXplaneDir()) return;
  throw new ApiError(422, { error: { code: "XP_DIR_NOT_FOUND", severity: "blocking", action: "settings", message: "X-Plane 12 was not found on this computer. OrthoStudio XP takes the relief, roads, forests and buildings from it, and adds the tiles to it.", remedy: "Choose the X-Plane 12 folder in Settings.", context: { path: "<not detected>" } } });
}

/** Textures the zones add to the selected tiles, counted like the page's sizes (map.js), each
 * zone at the level it is built at: at most its source's finest (`builtZl`). */
function mockZoneTextures(zones, tiles, provider, zl, providers) {
  const finest = (code) => providers.find((p) => p.code === code)?.max_zl ?? Infinity;
  let n = 0;
  for (const tile of tiles) {
    const keys = new Set();
    for (const z of zones || []) {
      const source = z.provider || provider;
      const built = Math.min(z.zl, finest(source));
      if (built === zl && source === provider) continue;
      for (const k of zoneTextureKeys(z.polygon, built, tile)) keys.add(`${source}|${built}|${k}`);
    }
    n += keys.size;
  }
  return n;
}

async function mockFile(name) {
  if (!mock.cache.has(name)) {
    const res = await fetch(`${STATIC}mock/${name}.json`);
    if (!res.ok) throw new ApiError(res.status, null);
    mock.cache.set(name, await res.json());
  }
  return structuredClone(mock.cache.get(name));
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** A new revision of the mock's zones document (opaque to the page, 64 hex digits like a sha256). */
function mockRevision() {
  mock.revisions += 1;
  return mock.revisions.toString(16).padStart(64, "0");
}

function headerValue(headers, name) {
  const wanted = name.toLowerCase();
  for (const [key, value] of Object.entries(headers || {})) if (key.toLowerCase() === wanted) return value;
  return null;
}

/** The engine's ZONE_INVALID answer (422) for a problem of geo.js validateZonesDocument. */
function mockZoneInvalid(problem) {
  return new ApiError(422, { error: { code: "ZONE_INVALID", severity: "blocking", message: `Zone ${problem.zone} is invalid: ${problem.reason}.`, remedy: "Fix or delete the zone on the map (or in the zones file); the whole zones document is refused until every zone is valid.", context: { zone: problem.zone, reason: problem.reason } } });
}

/** The zones of a plan or job request, refused like the engine refuses them (422 ZONE_INVALID). */
async function mockCheckZones(zones) {
  if (zones == null) return;
  const problem = validateZonesDocument({ format: ZONES_FORMAT, zones }, await mockFile("providers"));
  if (problem) throw mockZoneInvalid(problem);
}

/** GET /api/zones of the mock: mock/zones.json; with `fail=zone-problem`, plus a zone the engine
 * flags (it stays in the list) and an entry it could not read (left out, `zone: null`). */
async function mockZonesDocument() {
  const doc = await mockFile("zones");
  if (MOCK_FAIL !== "zone-problem") return doc;
  const zone = { id: "berre-19", name: "Étang de Berre", zl: 19, provider: "Gone", polygon: [[5.05, 43.45], [5.2, 43.45], [5.2, 43.55], [5.05, 43.55]] };
  const { reason } = validateZonesDocument({ format: ZONES_FORMAT, zones: [zone] }, await mockFile("providers")) || { reason: "provider Gone is not in the registry" };
  doc.zones.push(zone);
  const unreadable = doc.zones.length;
  doc.problems = [
    { zone: zone.id, index: unreadable - 1, code: "ZONE_INVALID", reason, message: `Zone ${zone.id} is invalid: ${reason}.` },
    { zone: null, index: unreadable, code: "ZONE_INVALID", reason: `entry ${unreadable} is not a JSON object`, message: `Zone entry ${unreadable} of zones.json could not be read: it is not a JSON object.` },
  ];
  return doc;
}

/** The engine's error envelope ({"error": {...}}), as the mock answers it. */
/** The engine's refusal of an address that cannot be a source (`CFG_VALUE_INVALID`). */
function mockCheckSourceAddress(url) {
  const problem = sourceAddressProblem(url);
  if (problem) throw mockError(422, "CFG_VALUE_INVALID", problem === "scheme" ? "The address of the source does not start with https or http." : "The address of the source does not say where the tile's numbers go.", "Give the address of one tile with {x}, {y} and {zoom} (or {quadkey}) in place of its numbers.");
}

/** The engine's refusal of a source that does not cover every tile (`CFG_PROVIDER_OUT_OF_COVERAGE`). */
async function mockCheckCoverage(body) {
  const code = body?.provider;
  const p = [...(await mockFile("providers")), ...(mock.sources || [])].find((x) => x.code === code);
  const missing = tilesNotCovered(p, body?.tiles || []);
  if (!missing.length) return;
  throw new ApiError(422, { error: { code: "CFG_PROVIDER_OUT_OF_COVERAGE", severity: "blocking", action: "stop", message: `Imagery source ${code} covers ${p.extent} only, not tile(s) ${missing.join(" ")}.`, remedy: "Choose a source that covers these tiles: Bing Maps and Esri cover the whole world.", context: { provider: code, extent: p.extent, tiles: missing.join(" ") } } });
}

/** The mock's settings profiles: `{current, list: [{name, settings}]}` (`?profiles=2`: two). */
async function mockProfiles() {
  if (!mock.profiles) {
    mock.profiles = { current: null, list: [] };
    if (MOCK_PROFILES >= 2) {
      const main = await mockFile("settings");
      const alps = structuredClone(main);
      Object.assign(alps.essential, { provider: "Arc", zoom_level: 17 });
      alps.essential.airports.mode = "on";
      mock.profiles = { current: t("profiles.first_name"), list: [{ name: t("profiles.first_name"), settings: main }, { name: "VFR Alpes", settings: alps }] };
    }
  }
  return mock.profiles;
}

/** `settings` holding a profile's settings, what belongs to the computer kept (the engine's
 * `with_build_part`). */
function mockWithProfile(settings, profile) {
  const out = structuredClone(profile);
  for (const path of COMPUTER_SETTINGS) {
    const keys = path.split(".");
    const from = keys.slice(0, -1).reduce((o, k) => o?.[k], settings);
    const to = keys.slice(0, -1).reduce((o, k) => (o[k] = o[k] || {}), out);
    to[keys[keys.length - 1]] = from?.[keys[keys.length - 1]] ?? null;
  }
  return out;
}

function mockProfileError(status, code, name, message) {
  return new ApiError(status, { error: { code, severity: "blocking", action: "stop", message, remedy: "Give the profile another name.", context: { name } } });
}

/** The profile to name, as the engine's `Profiles.named`: from the second one on. */
function mockNamed() {
  return mock.profiles?.list.length > 1 ? mock.profiles.current : null;
}

/** `/api/profiles` and its four actions, as the engine answers them. */
async function mockProfilesRoute(p, method, body) {
  const kept = await mockProfiles();
  const answer = (settings) => ({ ...(settings ? { settings: structuredClone(settings) } : {}), current: kept.current, named: mockNamed(), profiles: kept.list.map((x) => x.name), computer: [...COMPUTER_SETTINGS] });
  const saved = await mockFile("settings");
  const at = (name) => kept.list.findIndex((x) => x.name.toLowerCase() === String(name || "").trim().toLowerCase());
  const named = (name, others) => {
    const text = String(name || "").trim();
    if (!text || text.length > 40) throw mockProfileError(422, "CFG_PROFILE_NAME", text, "A profile's name is 1 to 40 characters, without a line break.");
    const held = others.find((n) => n.toLowerCase() === text.toLowerCase());
    if (held !== undefined) throw mockProfileError(409, "CFG_PROFILE_TAKEN", held, `A profile is already called '${held}'.`);
    return text;
  };
  const known = (name) => {
    const i = at(name);
    if (i < 0) throw mockProfileError(404, "CFG_PROFILE_UNKNOWN", String(name), `There is no profile called '${name}'.`);
    return i;
  };
  const take = (settings) => {
    mock.cache.set("settings", structuredClone(settings));
    mock.settingsSaved = true;
  };
  const leave = () => {
    const here = kept.list.find((x) => x.name === kept.current);
    if (here) here.settings = structuredClone(saved);
  };
  if (p === "/api/profiles" && method === "GET") return answer(null);
  if (p === "/api/profiles" && method === "POST") {
    const first = kept.list.length ? null : named(body.first_name || "Main", []);
    const name = named(body.name, first ? [first] : kept.list.map((x) => x.name));
    if (first) kept.list.push({ name: first, settings: structuredClone(saved) });
    else leave();
    kept.list.push({ name, settings: structuredClone(body.settings) });
    kept.current = name;
    take(body.settings);
    return answer(body.settings);
  }
  if (p === "/api/profiles/current" && method === "POST") {
    const i = known(body.name);
    leave();
    const next = mockWithProfile(saved, kept.list[i].settings);
    kept.current = kept.list[i].name;
    take(next);
    return { ...answer(next), problems: [] };
  }
  if (p === "/api/profiles/rename" && method === "POST") {
    const i = known(body.name);
    const old = kept.list[i].name;
    const name = named(body.new_name, kept.list.filter((_, j) => j !== i).map((x) => x.name));
    kept.list[i].name = name;
    if (kept.current === old) kept.current = name;
    return answer(null);
  }
  if (p === "/api/profiles/delete" && method === "POST") {
    const i = known(body.name);
    if (kept.list.length <= 1) throw mockProfileError(409, "CFG_PROFILE_LAST", kept.list[i].name, "The last profile cannot be deleted: the settings are always those of a profile.");
    const [gone] = kept.list.splice(i, 1);
    let shown = saved;
    if (gone.name === kept.current) {
      shown = mockWithProfile(saved, kept.list[0].settings);
      kept.current = kept.list[0].name;
      take(shown);
    }
    return { ...answer(shown), problems: [] };
  }
  throw mockError(404, "SYS_NOT_FOUND", `No route ${method} ${p}.`, "");
}

/** Install and relaunch in the mock: the version being installed, and since when. */
const mockUpdate = { version: null, started: 0, later: null };

function mockError(status, code, message, remedy) {
  return new ApiError(status, { error: { code, severity: "blocking", action: "stop", message, remedy, context: {} } });
}

/** X-Plane runs in the mock when mock/status.json says so, or with `fail=xplane`. */
function mockXplaneRunning() {
  return MOCK_FAIL === "xplane" || Boolean(mock.cache.get("status")?.xplane?.running);
}

/** The mock's library in the engine's order: latitude, longitude, kind, path. */
function mockSortLibrary() {
  const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  const key = (e) => {
    const m = String(e.tile).match(/^([+-]\d{2})([+-]\d{3})$/);
    return m ? [Number(m[1]), Number(m[2])] : [0, 0];
  };
  mock.library.sort((a, b) => {
    const [la, oa] = key(a);
    const [lb, ob] = key(b);
    return la - lb || oa - ob || cmp(String(a.kind), String(b.kind)) || cmp(String(a.path), String(b.path));
  });
}

/** The tile pack a library route acts on, found like the engine's `_find_pack` (a tile, or a pack
 * name: `zOrthoStudio_`, or `zOrtho4XP_` for an imported tile; the newest row first), narrowed by
 * `path` when the request gives one. */
const PACK_NAME_RE = /^(zOrthoStudio_|zOrtho4XP_)/;
function mockLibraryRow(name, path) {
  const tile = name.replace(PACK_NAME_RE, "");
  if (!TILE_RE.test(tile)) {
    throw mockError(422, "CFG_LATLON_INVALID", `'${name}' is neither a tile nor a tile pack name.`, "Use +43+005 or zOrthoStudio_+43+005.");
  }
  const rows = libraryTiles(mock.library)
    .filter((e) => e.tile === tile && (!PACK_NAME_RE.test(name) || e.name === name) && (path == null || e.path === path))
    .sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
  if (!rows.length) {
    throw mockError(422, "SYS_WORKING_DIR_INVALID", `No pack of ${tile} in the library.`, "Build the tile first, or import an Ortho4XP folder.");
  }
  return rows[0];
}

/** The shared overlays pack stays in X-Plane while one OrthoStudio XP tile is: its rows follow. */
function mockSyncOverlays() {
  const inXplane = mock.library.some((e) => (e.kind == null || e.kind === "ortho") && e.built_by === "osxp" && e.installed);
  for (const e of mock.library) if (e.kind === "overlay" && e.built_by === "osxp") e.installed = inXplane;
}

// ------------------------------------------------------------------ mock jobs (?mock=1)
//
// A mock job runs like the engine's: from POST /api/jobs, whether a page listens or not. Its
// journal gets the entries of mock/job_events.json (the engine's flat shape, `seq` and `ts` added
// when written) and a `stats` entry every second; GET /api/jobs/{id} answers the engine's state
// (`tiles[].stages[stage].nodes`); the event stream replays the journal, then follows it.

function round(x, digits) {
  const k = 10 ** digits;
  return Math.round(x * k) / k;
}

function mockJobId(n) {
  const d = new Date();
  const two = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}${two(d.getMonth() + 1)}${two(d.getDate())}-${two(d.getHours())}${two(d.getMinutes())}${two(d.getSeconds())}-${(0xa000 + n).toString(16)}`;
}

/** The nodes of a tile: those of the one tile of mock/job.json, their ids renamed, each weighing
 * what its entries of mock/job_events.json give it (the time it takes in the demo, at its speed). */
function mockTileNodes(template, name, level, install, script) {
  const src = template.tiles[0];
  const srcLevel = `/${template.provider}${template.zl}/`;
  const took = {};
  for (const e of [...(script?.osm || []), ...(script?.tile || [])]) {
    if (e.event === "started" && typeof e.weight_s === "number" && !Object.hasOwn(took, e.role)) took[e.role] = e.weight_s;
  }
  const nodes = [];
  for (const stage of STEPS) {
    for (const n of src.stages[stage]?.nodes || []) {
      if (n.role === "install" && !install) continue;
      const weight = round((took[n.role] ?? n.weight_s ?? 1) / MOCK_SPEED, 3);
      nodes.push({ node: n.node.replace(src.tile, name).replace(srcLevel, `/${level}/`), role: n.role, stage, status: "pending", key: null, hit: null, wall_s: 0, fraction: 0, error: null, cause: null, weight_s: weight, started: false });
    }
  }
  return nodes;
}

/** The engine's `Job._handle` for one journal entry: the node's status, key, time and fraction. */
function mockEngineApply(doc, entry) {
  if (entry.event === "stats") {
    doc.stats = entry.stats;
    return;
  }
  if (!["started", "progress", "done", "failed"].includes(entry.event) || !entry.node) return;
  const tile = doc.tiles.find((x) => x.tile === entry.tile);
  if (!tile) return;
  let n = tile.nodes.find((x) => x.node === entry.node);
  if (!n) {
    n = { node: entry.node, role: entry.role, stage: entry.stage, status: "pending", key: null, hit: null, wall_s: 0, fraction: 0, error: null, cause: null, weight_s: entry.weight_s ?? 1, started: false };
    tile.nodes.push(n);
  }
  // each entry carries the node's weight as the engine gives it then (the time it takes here)
  if (typeof entry.weight_s === "number" && entry.event !== "done" && entry.event !== "failed") n.weight_s = entry.weight_s;
  if (entry.event === "started") {
    n.status = "running";
    n.key = entry.key;
    n.started = true;
    n.startedAt = Date.now();
  } else if (entry.event === "progress") {
    n.fraction = entry.fraction;
  } else if (entry.event === "done") {
    Object.assign(n, { status: entry.hit ? "hit" : "done", key: entry.key, hit: entry.hit, wall_s: entry.wall_s, fraction: 1 });
  } else {
    const cancelled = entry.error?.code === "SYS_CANCELLED";
    n.status = entry.skipped ? "skipped" : cancelled ? "cancelled" : "failed";
    n.error = cancelled && !entry.skipped ? null : entry.error;
    n.cause = entry.cause;
  }
}

function mockTileStatus(tile, jobStatus) {
  if (tile.nodes.some((n) => n.status === "failed")) return "failed";
  const target = tile.nodes.filter((n) => n.role === (tile.install ? "install" : "pack"));
  if (target.length && target.every((n) => n.status === "done" || n.status === "hit")) return "done";
  if (jobStatus === "cancelled") return "cancelled";
  if (jobStatus === "done" || jobStatus === "failed") return tile.nodes.some((n) => n.status === "skipped") ? "failed" : jobStatus;
  return tile.nodes.some((n) => n.status !== "pending") ? "running" : "pending";
}

/** A mock node's weight in progress, as the engine's `progress.weight_of`: nothing for a hit,
 * which is work there was none of. Work planned that will not happen still counts. */
function mockWeight(n) {
  if (n.status === "hit") return 0;
  return Math.max(0, n.weight_s);
}

/** The node as the engine's journal and state show it (`weight_s` included, and `running_s` while
 * it runs). */
function mockNodeView(n) {
  const view = { node: n.node, role: n.role, status: n.status, key: n.key, hit: n.hit, wall_s: n.wall_s, fraction: n.fraction, weight_s: round(mockWeight(n), 3) };
  if (n.status === "running" && n.startedAt != null) view.running_s = round((Date.now() - n.startedAt) / 1000, 3);
  return view;
}

/** GET /api/jobs/{id} of a mock job: the engine's `Job.state()`. */
function mockJobState(run) {
  const doc = run.doc;
  const tiles = doc.tiles.map((tile) => {
    const stages = {};
    for (const stage of STEPS) {
      const nodes = tile.nodes.filter((n) => n.stage === stage);
      if (!nodes.length) {
        stages[stage] = { status: stage === "install" && !tile.install ? "skipped" : "pending", fraction: 0, wall_s: 0, nodes: [] };
        continue;
      }
      const views = nodes.map(mockNodeView);
      // The page's own rules stand for the engine's here (they are tested against the engine).
      const totals = stepTotals({ nodes: Object.fromEntries(views.map((n) => [n.node, { ...n, weight: n.weight_s }])) });
      let status = totals.status;
      // Once the job is over nothing runs or waits (the engine's `stage_status` with the job's).
      if (!jobActive(doc) && (status === "running" || status === "waiting")) status = doc.status === "cancelled" ? "cancelled" : "skipped";
      stages[stage] = { status, fraction: round(totals.fraction, 4), wall_s: round(totals.wall_s, 3), nodes: views };
    }
    const errors = tile.nodes.filter((n) => n.error && !n.cause).map((n) => ({ ...n.error, node: n.node, stage: n.stage, tile: tile.tile }));
    return { tile: tile.tile, provider: tile.provider, zl: tile.zl, status: mockTileStatus(tile, doc.status), stages, errors };
  });
  const active = jobActive(doc);
  return structuredClone({
    ...mockJobSummary(run),
    request: doc.request,
    tiles,
    errors: tiles.flatMap((x) => x.errors),
    stats: doc.stats,
    eta: active && doc.stats ? { low_s: doc.stats.eta_low_s, high_s: doc.stats.eta_high_s } : null,
    last_seq: doc.last_seq,
    report: doc.report,
    decisions: doc.decisions,
  });
}

/** A build's detail level as Works writes it: its tiles' most common level, then how many tiles are
 * at each other one, "ZL16 (2 tuiles en ZL13)" (the engine's `levels`). Build again of 25 tiles,
 * 2 of them at ZL13, read ZL16 alone (a user, 2026-10-25). An engine without `levels` gives its
 * level alone. Exported for the tests. */
export function jobLevel(job) {
  const counts = Object.entries(job?.levels || {})
    .map(([zl, n]) => [Number(zl), Number(n)])
    .filter(([zl, n]) => zl > 0 && n > 0)
    .sort((a, b) => b[1] - a[1] || b[0] - a[0]);
  if (!counts.length) return `ZL${job?.zoom_level ?? job?.zl ?? ""}`;
  const [[main], ...others] = counts;
  const rest = others
    .sort((a, b) => a[0] - b[0])
    .map(([zl, n]) => (n === 1 ? t("works.zl_other_one", { zl }) : t("works.zl_other", { n: fmtInt(n), zl })));
  return rest.length ? `ZL${main} (${rest.join(", ")})` : `ZL${main}`;
}

/** GET /api/jobs of a mock job: the engine's `Job.summary()`. */
function mockJobSummary(run) {
  const d = run.doc;
  return { id: d.id, status: d.status, created_at: d.created_at, started_at: d.started_at, finished_at: d.finished_at, install: d.install, tiles: d.tiles.map((x) => x.tile), provider: d.provider, zl: d.zl, levels: mockLevels(d.tiles), profile: d.profile ?? null, ok: d.status === "done" };
}

/** The engine's `levels` of a mock job: how many of its tiles at each level. */
function mockLevels(tiles) {
  const levels = {};
  for (const x of tiles) levels[x.zl] = (levels[x.zl] || 0) + 1;
  return levels;
}

/** The job's stats: counts, the whole job's elapsed time and progress (never decreasing), a range
 * of the time left once there is something to go by, and the phase (map data first). */
function mockStats(run) {
  const nodes = run.doc.tiles.flatMap((x) => x.nodes);
  const count = (...statuses) => nodes.filter((n) => statuses.includes(n.status)).length;
  let weights = 0;
  let sum = 0;
  const now = Date.now();
  for (const n of nodes) {
    const w = mockWeight(n);
    weights += w;
    sum += w * nodeFraction({ ...n, weight: n.weight_s, startedMs: n.startedAt }, now);
  }
  run.peak = Math.max(run.peak, weights ? sum / weights : 0);
  const elapsed = mockElapsed(run);
  const p = run.peak;
  let low = null;
  if (p >= 1 || !jobActive(run.doc)) low = 0;
  else if (p > 0.04 && elapsed > 2) low = round((elapsed * (1 - p)) / p, 1);
  return {
    running: count("running"),
    pending: count("pending"),
    done: count("done", "hit"),
    failed: count("failed", "skipped", "cancelled"),
    hits: count("hit"),
    elapsed_s: round(elapsed, 3),
    progress: round(p, 4),
    eta_low_s: low,
    eta_high_s: low == null ? null : round(low * 1.5, 1),
    overdue: [], // the mock's steps never run late
    // The engine downloads the map data inside the build (a tile goes on once its own is in):
    // its `data` phase belonged to the engines that downloaded every tile's first.
    phase: "build",
  };
}

/** Seconds of the mock job's own clock since it started (`MOCK_SPEED` times the real ones); 0 while
 * it waits in the queue. */
function mockElapsed(run) {
  return run.t0 == null ? 0 : ((Date.now() - run.t0) * MOCK_SPEED) / 1000;
}

/** Write one entry in the mock job's journal, like `Job._append`, and tell the listeners. */
function mockAppend(run, fields) {
  const entry = { seq: run.doc.last_seq + 1, ts: round(mockElapsed(run), 3), ...fields };
  run.doc.last_seq = entry.seq;
  mockEngineApply(run.doc, entry);
  mockRecordBuilt(run, entry);
  run.journal.push(entry);
  for (const listener of run.listeners) listener(entry);
  return entry;
}

/** Like the engine's pack and install nodes: a tile a mock build packs joins the library (once it
 * was read), and is in X-Plane once its install is done, with its overlay row. */
function mockRecordBuilt(run, entry) {
  if (!mock.library || entry.event !== "done" || (entry.role !== "pack" && entry.role !== "install")) return;
  const now = Date.now() / 1000;
  const name = `zOrthoStudio_${entry.tile}`;
  let row = mock.library.find((e) => e.kind === "ortho" && e.built_by === "osxp" && e.name === name);
  let overlay = mock.library.find((e) => e.kind === "overlay" && e.built_by === "osxp" && e.tile === entry.tile);
  if (!row) {
    row = { tile: entry.tile, kind: "ortho", provider: run.doc.provider, zl: run.doc.zl, path: `/Users/pilot/.orthostudio/tiles/${name}`, name, built_by: "osxp", installed: false, keys: null, registered_at: now, updated_at: now, size_bytes: 1400000000, present: true, overlay: null };
    mock.library.push(row);
  }
  if (!overlay) {
    overlay = { tile: entry.tile, kind: "overlay", provider: "", zl: null, path: "/Users/pilot/.orthostudio/tiles/yOrthoStudio_Overlays", name: "yOrthoStudio_Overlays", built_by: "osxp", installed: false, keys: null, registered_at: now, updated_at: now, size_bytes: null, present: true, overlay: null };
    mock.library.push(overlay);
  }
  Object.assign(row, { provider: run.doc.provider, zl: run.doc.zl, updated_at: now, present: true });
  if (entry.role === "install") row.installed = overlay.installed = true;
  mockSortLibrary();
}

/**
 * When each entry of mock/job_events.json happens, in ms from the job's start. Map data first,
 * one tile after the other: the first tile of a job of several already has it (its `osm` row turns
 * into a hit), the others download it. Then the tiles build side by side, a little apart; the last
 * tile of a job of several misses a texture (`only: "failing"` entries), so its pack and install
 * are skipped. A retry (`reuse`: the nodes the job before it built) gets those nodes as hits.
 */
export function mockTimeline(doc, script, reuse = new Set()) {
  const out = [];
  const level = `${doc.provider}${doc.zl}`;
  const fill = (e, name) => {
    const { delay_ms: _delay, only: _only, ...entry } = JSON.parse(JSON.stringify(e).replaceAll("{tile}", name).replaceAll("{level}", level));
    // a node weighs the time it takes, and a demo run slower or faster takes that much more or less
    if (typeof entry.weight_s === "number") entry.weight_s = round(entry.weight_s / MOCK_SPEED, 3);
    return entry;
  };
  const names = doc.tiles.map((x) => x.tile);
  const failing = reuse.size === 0 && names.length > 1 ? names[names.length - 1] : null;
  const declared = (i, node) => doc.tiles[i].nodes.some((n) => n.node === node);
  // Like the engine: the downloads run one after the other on their lane, and a tile's build goes
  // on once its own map data is in, without waiting for the other tiles' downloads.
  let lane = 300;
  const ready = names.map((name, i) => {
    if (!declared(i, `${name}/osm`)) return 300;
    if ((i === 0 && names.length > 1) || reuse.has(`${name}/osm`)) {
      for (const e of script.osm_hit) out.push({ at: 300, entry: fill(e, name) });
      return 300;
    }
    for (const e of script.osm) {
      lane += e.delay_ms;
      out.push({ at: lane, entry: fill(e, name) });
    }
    return lane;
  });
  names.forEach((name, i) => {
    let t = Math.max(ready[i] + 100, 700 + i * 900);
    for (const e of script.tile) {
      t += e.delay_ms;
      if ((e.only === "ok" && name === failing) || (e.only === "failing" && name !== failing)) continue;
      const entry = fill(e, name);
      if (entry.node && !declared(i, entry.node)) continue;
      if (entry.node && reuse.has(entry.node)) {
        // Already built by the job before: the scheduler finds it in the store (started, then a hit).
        if (entry.event === "started") {
          out.push({ at: t, entry }, { at: t, entry: { event: "done", tile: entry.tile, stage: entry.stage, node: entry.node, role: entry.role, key: entry.key, hit: true, wall_s: 0, weight_s: 0 } });
        }
        continue;
      }
      out.push({ at: t, entry });
    }
  });
  return out.sort((a, b) => a.at - b.at);
}

/** The report and decisions of a finished mock job, in the engine's shapes. */
function mockOutcome(run) {
  const doc = run.doc;
  const reportStatus = { done: "built", hit: "hit", failed: "failed", skipped: "skipped", cancelled: "failed" };
  const decisions = [];
  const tiles = doc.tiles.map((tile, i) => {
    const target = tile.nodes.filter((n) => n.role === (tile.install ? "install" : "pack"));
    const ok = target.length > 0 && target.every((n) => n.status === "done" || n.status === "hit");
    const packDir = ok ? `/Users/pilot/.orthostudio/tiles/zOrthoStudio_${tile.tile}` : null;
    // what a step wrote and received, as the engine measures them (a plausible size per role)
    const mockBytes = { osm: [9e6, 7e6], dem: [1.2e8, 9e7], vectors: [3e6, 0], mesh: [2.4e8, 0], masks: [6e7, 0], dsf: [6e7, 0], textures: [2.1e9, 3.4e8] };
    const nodes = tile.nodes.filter((n) => n.status !== "pending").map((n) => {
      const [written, downloaded] = n.status === "done" ? mockBytes[n.role] || [0, 0] : [0, 0];
      return { id: n.node, role: n.role, rule: n.role, key: n.key, status: reportStatus[n.status] || n.status, wall_s: n.wall_s, error: n.error, cause: n.cause, written, downloaded };
    });
    const counts = { hit: 0, built: 0, failed: 0, skipped: 0 };
    const seconds = Object.fromEntries(STEPS.map((s) => [s, 0]));
    for (const n of tile.nodes) {
      if (n.status === "hit") counts.hit += 1;
      else if (n.status === "done") counts.built += 1;
      else if (n.status === "failed" || n.status === "skipped") counts[n.status] += 1;
      seconds[n.stage] = round(seconds[n.stage] + (n.wall_s || 0), 2);
    }
    decisions.push({ tile: tile.tile, kind: "nodes", ...counts }, { tile: tile.tile, kind: "stage_time", seconds });
    const skipped = tile.nodes.filter((n) => n.status === "skipped");
    if (skipped.length) decisions.push({ tile: tile.tile, kind: "degraded", code: "SYS_UPSTREAM_FAILED", count: skipped.length, message: skipped[0].error?.message || "" });
    const textures = tile.nodes.find((n) => n.role === "textures");
    if (textures && textures.status !== "pending") {
      const total = 213 + 7 * i;
      const missing = textures.status === "failed" ? textures.error?.context?.count ?? 1 : 0;
      const hits = textures.status === "hit" ? total : 18;
      decisions.push({ tile: tile.tile, kind: "textures", total, built: total - hits - missing, hits, missing, parent_fallback: i === 0 ? 3 : 0, placeholders: 0 });
    }
    // The first tile is built with hand-made patches, so that both halves of the report
    // line can be seen in the mock: which tiles had patches, and which files.
    const patches = i === 0 ? [`${tile.tile}-airport.patch.osm`, "lake-shore.patch.osm"] : [];
    return { tile: tile.tile, provider: tile.provider, zl: tile.zl, ok, pack_dir: packDir, overlay_dsf: null, installed: ok && tile.install, repaired: [], stages: {}, osm: {}, patches, nodes };
  });
  for (const tile of tiles) {
    if (tile.pack_dir) decisions.push({ tile: tile.tile, kind: "pack", path: tile.pack_dir, bytes: 2656881226 + 110000000 * tiles.indexOf(tile), installed: tile.installed });
  }
  // A relief laid over another reaches part of the country only: the first square of such a
  // build gets none, so the line that says what was read can be seen in the mock as well.
  if (doc.relief === "canada" || doc.relief === "south_america") {
    decisions.push({ tile: tiles[0]?.tile, kind: "degraded", code: "DEM_OVERLAY_UNAVAILABLE", count: 1, message: "No elevation data over that cell: the relief laid under it is used alone there." });
  }
  const all = tiles.flatMap((x) => x.nodes);
  const report = {
    schema: 1,
    ok: tiles.every((x) => x.ok),
    elapsed_s: round(mockElapsed(run), 3),
    built: all.filter((n) => n.status === "built").length,
    hits: all.filter((n) => n.status === "hit").length,
    failed: all.filter((n) => n.status === "failed" || n.status === "skipped").length,
    cancelled: false,
    store_root: "/Users/pilot/.orthostudio/store",
    out_dir: "/Users/pilot/.orthostudio/tiles",
    tiles,
  };
  return { report, decisions };
}

function mockFinish(run, status = null) {
  for (const timer of run.timers) clearTimeout(timer);
  clearInterval(run.ticker);
  run.timers = [];
  const doc = run.doc;
  const nodes = doc.tiles.flatMap((x) => x.nodes);
  doc.status = status || (nodes.some((n) => n.status === "failed" || n.status === "skipped") ? "failed" : "done");
  doc.finished_at = doc.started_at == null ? Date.now() / 1000 : round(doc.started_at + mockElapsed(run), 3);
  mockAppend(run, { event: "stats", stats: mockStats(run) });
  const { report, decisions } = mockOutcome(run);
  // Like the engine: a cancelled build has no report, hence no pack decisions.
  doc.report = doc.status === "cancelled" ? null : report;
  doc.decisions = doc.report ? decisions : decisions.filter((d) => d.kind !== "pack");
  mockAppend(run, { event: "finished", status: doc.status, report: doc.report, decisions: doc.decisions, error: null });
  mockLaunchNext();
}

/** Like the engine's queue: once nothing runs, the job queued first starts. */
function mockLaunchNext() {
  const runs = [...mock.jobs.values()];
  if (runs.some((run) => run.doc.status === "running")) return;
  const next = runs.find((run) => run.doc.status === "queued");
  if (next) mockLaunch(next);
}

/** 1 for the queued mock job that starts next, 2 for the one after it; 0 for a job not waiting. */
function mockQueuePosition(run) {
  return [...mock.jobs.values()].filter((x) => x.doc.status === "queued").indexOf(run) + 1;
}

/** The engine's refusal of a tile already in a build, running or queued (`SYS_TILE_IN_BUILD`). */
function mockCheckTilesFree(tiles, why = "a tile is in one build at a time.") {
  const taken = new Map();
  for (const run of mock.jobs.values()) {
    if (!jobActive(run.doc)) continue;
    for (const x of run.doc.tiles) {
      // Like the engine: a tile the running build has finished is free again.
      if (mockTileStatus(x, run.doc.status) === "done" || taken.has(x.tile)) continue;
      taken.set(x.tile, run.doc.id);
    }
  }
  const busy = [...new Set(tiles || [])].filter((name) => taken.has(name)).sort();
  if (!busy.length) return;
  const jobs = [...new Set(busy.map((name) => taken.get(name)))].sort();
  const message = `${busy.join(" ")} ${busy.length === 1 ? "is" : "are"} in a build already, running or queued (${jobs.join(" ")}): ${why}`;
  throw new ApiError(409, { error: { schema: 1, code: "SYS_TILE_IN_BUILD", domain: "SYS", severity: "blocking", action: "stop", message, remedy: "Wait for that build to end (see Works), or cancel it, then try again.", context: { tiles: busy, jobs }, cause: null } });
}

/** Start a mock job for a POST /api/jobs body, or queue it (`queued`: a build runs); `reuse` holds
 * the nodes a retried job built. */
async function mockStartJob(body, reuse = new Set(), queued = false) {
  const template = await mockFile("job");
  const script = await mockFile("job_events");
  const provider = body.provider || template.provider;
  const zl = Number(body.zoom_level ?? template.zl);
  const install = Boolean(body.install);
  // like the engine: the profile to name when the build is asked, kept by a build again
  const profile = body.profile ?? mockNamed();
  const now = Date.now();
  const doc = {
    id: mockJobId(mock.nextId++),
    status: "queued",
    created_at: now / 1000,
    started_at: null,
    finished_at: null,
    install,
    provider,
    zl,
    request: { ...template.request, tiles: [...(body.tiles || [])], provider, zoom_level: zl, zones: body.zones || [], install, ...(profile ? { profile } : {}) },
    profile,
    tiles: (body.tiles || []).map((name) => ({ tile: name, provider, zl, install, nodes: mockTileNodes(template, name, `${provider}${zl}`, install, script) })),
    stats: null,
    last_seq: 0,
    report: null,
    decisions: [],
  };
  const run = { doc, journal: [], listeners: new Set(), timers: [], ticker: 0, t0: null, peak: 0, script, reuse };
  mock.jobs.set(doc.id, run);
  if (!queued) mockLaunch(run);
  return run;
}

/** A mock job starts, like the engine's job thread: its clock, its first entries, its timeline. */
function mockLaunch(run) {
  const doc = run.doc;
  run.t0 = Date.now();
  doc.status = "running";
  doc.started_at = run.t0 / 1000;
  mockAppend(run, { event: "log", message: `job ${doc.id} started`, tile: null, stage: null });
  mockAppend(run, { event: "stats", stats: mockStats(run) });
  const timeline = mockTimeline(doc, run.script, run.reuse);
  for (const { at, entry } of timeline) run.timers.push(setTimeout(() => mockAppend(run, entry), at / MOCK_SPEED));
  run.ticker = setInterval(() => mockAppend(run, { event: "stats", stats: mockStats(run) }), 1000 / MOCK_SPEED);
  run.timers.push(setTimeout(() => mockFinish(run), ((timeline.length ? timeline[timeline.length - 1].at : 0) + 600) / MOCK_SPEED));
}

/** The mock job running, else the one queued first: the engine's `JobManager.active()`. */
function mockActiveRun() {
  const runs = [...mock.jobs.values()];
  return runs.find((run) => run.doc.status === "running") || runs.find((run) => jobActive(run.doc)) || null;
}

/** Stop a mock job like the engine: its running nodes end with SYS_CANCELLED, then `finished`. */
function mockCancel(run) {
  for (const timer of run.timers) clearTimeout(timer);
  run.timers = [];
  for (const tile of run.doc.tiles) {
    for (const n of tile.nodes) {
      if (n.status !== "running") continue;
      mockAppend(run, { event: "failed", tile: tile.tile, stage: n.stage, node: n.node, role: n.role, error: { schema: 1, code: "SYS_CANCELLED", domain: "SYS", severity: "info", action: "none", message: `Node ${n.node} cancelled.`, remedy: "Run the build again: finished nodes are reused.", context: {}, cause: null }, skipped: false, cause: null, weight_s: round(mockWeight(n), 3) });
    }
  }
  mockFinish(run, "cancelled");
}

/** Exported for the tests, which run it under node. */
export async function mockApi(method, path, body, options = {}) {
  const url = new URL(path, location.href);
  const p = url.pathname.replace(/^.*\/api\//, "/api/");
  await delay(60);
  if (p === "/api/quit" && method === "POST") {
    const running = mockActiveRun();
    if (running && !body?.force) throw mockError(409, "SYS_BUSY", `A build is running (${running.doc.id}): quitting OrthoStudio XP stops it.`, "Wait for the build to finish, or confirm that it may stop.");
    // Like the engine: the queued builds first, so that none starts when the running one stops.
    const queued = [...mock.jobs.values()].filter((run) => run.doc.status === "queued" && run !== running);
    for (const run of queued) mockCancel(run);
    if (running) mockCancel(running);
    return { stopping: true, cancelled: running ? running.doc.id : null, queued_cancelled: queued.map((run) => run.doc.id) };
  }
  if (p === "/api/choose-folder" && method === "POST") {
    // The mock opens no dialog: a folder as the engine would answer (fail=no-dialog: none on this system).
    if (MOCK_FAIL === "no-dialog") throw mockError(501, "SYS_NO_FOLDER_DIALOG", "No folder dialog could be opened on this computer.", "Type the folder's path in the field.");
    // fail=slow-dialog: the File Explorer's took seconds to show on a user's Windows
    if (MOCK_FAIL === "slow-dialog") await new Promise((resolve) => setTimeout(resolve, 2500));
    return { path: /ortho4xp/i.test(body?.prompt || "") ? "/Users/pilot/Ortho4XP" : "/Users/pilot/X-Plane 12" };
  }
  if (p === "/api/patches" && method === "GET") {
    // Like the engine: the saved folder, or the one Settings shows (`dir`, empty for the default).
    // The default holds patches for a square of the mock's library and for SBCF's, whose Ortho4XP
    // tree a user sent; a folder named "empty" holds none, "missing" is not there.
    const typed = url.searchParams.get("dir");
    const saved = typed == null ? (await mockFile("settings")).expert?.patches_dir || "" : typed;
    const dir = saved.trim() || "/Users/pilot/.orthostudio/patches";
    if (/missing/i.test(dir)) return { dir, exists: false, tiles: {} };
    if (/empty/i.test(dir)) return { dir, exists: true, tiles: {} };
    return { dir, exists: true, tiles: { "-20-044": ["SBCF.patch.osm"], "+43+005": ["LFML.patch.osm", "harbour.patch.osm"] } };
  }
  if (p === "/api/reveal" && method === "POST") {
    if (!String(body?.path || "").startsWith("/")) throw mockError(403, "SYS_FORBIDDEN_PATH", `${body?.path} is not a folder of OrthoStudio XP, of X-Plane or of a tile of the library.`, "The page only shows the folders OrthoStudio XP works with.");
    return { revealed: body.path };
  }
  if (p === "/api/engine") {
    // Like the engine: who serves, answered at once, even when the status is slow (fail=slow-status).
    const status = await mockFile("status");
    return { version: status.version, api_level: status.api_level, can_quit: status.can_quit, active_job: mockActiveRun()?.doc.id ?? null, engine: { root: "/mock", pid: 0 } };
  }
  if (p === "/api/update") {
    // `?mock=1&update=0.1.10`: that version is out, so the banner can be seen without a release.
    // The link stays on the page: its files carry no address outside it (test_no_external_url),
    // and the engine is the one that knows GitHub's. `update_failed=<reason>`: its last try did
    // not install it, for that reason (orthostudio/self_update.py REASONS).
    const current = (await mockFile("status")).version;
    const latest = PARAMS.get("update") || null;
    const available = Boolean(latest) && latest !== current;
    const failed = PARAMS.get("update_failed");
    return {
      current, latest, url: available ? `#release-${latest}` : null, available,
      installable: available,
      last_try: available && failed && !mockUpdate.version ? { version: latest, reason: failed } : null,
      later: Boolean(latest) && mockUpdate.later === latest,
      ask: true,
    };
  }
  if (p === "/api/update/check") return { answered: true };
  if (p === "/api/update/later") {
    mockUpdate.later = body?.version || null;
    return { later: mockUpdate.later };
  }
  if (p === "/api/update/install") {
    // Install and relaunch, in the mock: 4 s of preparing, 2 s of starting, then the app "quits".
    // `fail=update-busy` asks first, as for a build and Live flying, until the page confirms.
    const total = 74949673;
    if (method === "POST") {
      if (MOCK_FAIL === "update-busy" && !body?.force) {
        return { state: "ask", version: PARAMS.get("update"), running: { build: true, live: true, flying: true } };
      }
      mockUpdate.version = PARAMS.get("update");
      mockUpdate.started = Date.now();
    }
    if (method === "DELETE") {
      const cancelled = Boolean(mockUpdate.version);
      mockUpdate.version = null;
      return { cancelled };
    }
    if (!mockUpdate.version) return { state: "idle" };
    const done = Math.min(total, Math.round(((Date.now() - mockUpdate.started) / 4000) * total));
    if (Date.now() - mockUpdate.started > 6000) return { state: "installing", version: mockUpdate.version };
    if (done >= total) return { state: "starting", version: mockUpdate.version };
    return { state: "preparing", version: mockUpdate.version, done, total };
  }
  if (p === "/api/flightplan/simbrief") {
    // A plan as the engine answers it (mock/flightplan.json, computed by orthostudio.flightplan on
    // a real X-Plane, two squares of open sea left out), so the flight plan can be tried without
    // a SimBrief account; fail=simbrief answers as for a name SimBrief does not know.
    if (MOCK_FAIL === "simbrief") throw mockError(404, "CFG_SIMBRIEF_USER_UNKNOWN", "SimBrief does not know pilot.", "Check the name in Settings: it is your SimBrief name, or your pilot ID.");
    return mockFile("flightplan");
  }
  if (p === "/api/zones/cells" && method === "POST") {
    // The squares the zones take, as the engine answers: here each zone's own outline stands in
    // for its squares, and a zone wholly inside one above it takes none.
    const zones = Array.isArray(body?.zones) ? body.zones : [];
    const box = (poly) => {
      const lons = poly.map((p) => p[0]);
      const lats = poly.map((p) => p[1]);
      return [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)];
    };
    const within = (a, b) => a[0] >= b[0] && a[1] >= b[1] && a[2] <= b[2] && a[3] <= b[3];
    return {
      mesh_zl: 19,
      zones: zones.map((z, i) => {
        const b = box(z.polygon);
        const hidden = zones.slice(0, i).some((above) => within(b, box(above.polygon)));
        return { id: z.id, count: hidden ? 0 : Math.max(1, Math.round((b[2] - b[0]) * (b[3] - b[1]) * 12000)), area: hidden ? [] : [[z.polygon]] };
      }),
    };
  }
  if (p === "/api/flightplan/file" && method === "POST") {
    // A plan file as the engine answers it once the dialog is answered: the demo's one plan.
    return { ...(await mockFile("flightplan")), chosen: true, file: "LFMN-LSGG.lnmpln", folder: "/demo" };
  }
  if (p === "/api/flightplan" && method === "POST") {
    // A kept route computed again: the demo has one plan, the one it kept.
    return { ...(await mockFile("flightplan")), radius_km: body.radius_km };
  }
  if (p === "/api/status") {
    // fail=slow-status: the status took long on users' Windows, and the page waited for it with
    // the menu alone (2026-09-22)
    if (MOCK_FAIL === "slow-status") await delay(6000);
    const status = await mockFile("status");
    if (MOCK_FAIL === "xplane") status.xplane.running = true;
    if (MOCK_FAIL === "no-xplane") {
      const dir = mockXplaneDir();
      status.xplane = { path: dir, detected: Boolean(dir), running: false };
      const check = status.doctor.find((c) => c.name === "xplane");
      if (check && !dir) Object.assign(check, { status: "warn", summary: "X-Plane 12 not found: choose its folder in Settings, or give --xplane (OrthoStudio XP takes the relief, roads, forests and buildings from it, and adds the tiles to it)" });
    }
    const dataDir = mockDataDir();
    status.data_dir = dataDir
      ? { path: dataDir, chosen: true, present: !(MOCK_FAIL === "no-data-disk" && dataDir === MOCK_AWAY_DISK) }
      : { path: status.home, chosen: false, present: true };
    // Like the engine: tiles, not rows (a tile's overlay row is not a tile of its own).
    if (mock.library) status.library_count = new Set(libraryTiles(mock.library).map((e) => e.tile)).size;
    status.active_job = mockActiveRun()?.doc.id ?? null;
    return status;
  }
  if (p === "/api/sizes") return { store_bytes: 1830000000, shared_bytes: 1120000000, chunks_bytes: 412000000 };
  if (p === "/api/providers") return [...(await mockFile("providers")), ...structuredClone(mock.sources || [])];
  if (p === "/api/sources/test" && method === "POST") {
    mockCheckSourceAddress(body?.url_template);
    const works = !String(body.url_template).includes("fail");
    return { ok: works, status: 200, image: works ? "jpeg" : null, bytes: works ? 23456 : 120, url: String(body.url_template).replace("{zoom}", "15").replace("{x}", "16988").replace("{y}", "11589"), error: null };
  }
  if (p === "/api/sources" && method === "POST") {
    mockCheckSourceAddress(body?.url_template);
    mock.sources = mock.sources || [];
    const taken = new Set([...(await mockFile("providers")).map((x) => x.code), ...mock.sources.map((x) => x.code)]);
    const base = String(body.name || "").replace(/[^A-Za-z0-9]/g, "").slice(0, 24) || "Source";
    let code = base;
    for (let n = 2; taken.has(code); n += 1) code = `${base}_${n}`;
    const name = String(body.name).trim();
    const source = { code, name, max_zl: Number(body.max_zl) || 19, attribution: name, terms_url: "", licence: "", alive: null, extent: null, extent_bounds: null, same_as: null, custom: true, url_template: String(body.url_template).trim() };
    mock.sources.push(source);
    return structuredClone(source);
  }
  const source = p.match(/^\/api\/sources\/([^/]+)$/);
  if (source && method === "DELETE") {
    const code = decodeURIComponent(source[1]);
    if (!(mock.sources || []).some((x) => x.code === code)) throw mockError(404, "CFG_PROVIDER_UNKNOWN", `${code} is not a source you added.`, "Only the sources you added can be removed.");
    const zones = (mock.zones?.zones || []).filter((z) => z.provider === code).map((z) => z.name || z.id);
    if (zones.length) throw new ApiError(409, { error: { code: "SYS_SOURCE_IN_USE", severity: "blocking", action: "stop", message: `The source ${code} is the imagery of zone(s) ${zones.join(", ")}.`, remedy: "Give those zones another source (the Plan, step 2), then remove it again.", context: { zones } } });
    mock.sources = mock.sources.filter((x) => x.code !== code);
    const settings = mock.cache.get("settings");
    const reset = settings?.essential?.provider === code ? "BI" : null;
    if (reset) settings.essential.provider = reset;
    return { removed: code, settings_provider: reset };
  }
  if (p === "/api/profiles" || p.startsWith("/api/profiles/")) return mockProfilesRoute(p, method, body);
  if (p === "/api/settings/schema") return mockFile("settings_schema");
  if (p === "/api/settings") {
    if (method === "PUT") {
      const named = url.searchParams.get("profile");
      const now = mock.profiles?.current || "";
      if (named !== null && mock.profiles?.list.length && named !== now) throw mockProfileError(409, "CFG_PROFILE_CHANGED", now, `The profiles were changed in another window: the one in use is now '${now}'.`);
      const wanted = String(body?.essential?.data_dir || "").trim() || null;
      if (wanted && wanted !== mockDataDir()) {
        if (mockActiveRun()) throw mockError(409, "SYS_BUSY", "A build is running or waiting, and the data folder changes between builds.", "Wait for the builds to finish, or cancel them, then save again.");
        if (/exfat|fat32/i.test(wanted)) {
          const reason = "its disk cannot hard-link files (a folder shared over a network or with a virtual machine, or a disk formatted exFAT or FAT32): each texture would be written three times";
          throw new ApiError(422, { error: { code: "CFG_DATA_DIR_INVALID", severity: "blocking", action: "stop", message: `The data folder ${wanted} cannot be used: ${reason}.`, remedy: "Choose a folder on a disk of this computer formatted APFS or Mac OS Extended (Mac), NTFS (Windows) or ext4 (Linux); a folder shared over a network or with a virtual machine will not do, whatever its disk's format.", context: { path: wanted, reason, why: "links" } } });
        }
      }
      const saved = structuredClone(body);
      if (saved.essential) saved.essential.data_dir = wanted;
      mock.cache.set("settings", saved);
      mock.settingsSaved = true;
      // like the engine: what is saved is the current profile's
      const kept = mock.profiles?.list.find((x) => x.name === mock.profiles.current);
      if (kept) kept.settings = structuredClone(saved);
      return structuredClone(saved);
    }
    const settings = await mockFile("settings");
    if (MOCK_FAIL === "no-xplane" && !mock.settingsSaved) settings.essential.xplane_dir = null;
    if (MOCK_FAIL === "no-data-disk" && !mock.settingsSaved) settings.essential.data_dir = MOCK_AWAY_DISK;
    return settings;
  }
  if (p === "/api/airports") {
    const q = (url.searchParams.get("q") || "").trim().toUpperCase();
    const all = await mockFile("airports");
    if (!q) return [];
    return all
      .filter((a) => a.icao.startsWith(q) || a.name.toUpperCase().includes(q))
      .slice(0, 10);
  }
  let m = p.match(/^\/api\/airports\/([A-Za-z0-9]+)$/);
  if (m) {
    const all = await mockFile("airports");
    const a = all.find((x) => x.icao === m[1].toUpperCase());
    if (!a) throw new ApiError(404, { code: "CFG_LATLON_INVALID", message: "unknown ICAO" });
    return a;
  }
  if (p === "/api/plan") {
    await delay(700);
    mockCheckDataDisk();
    await mockCheckZones(body.zones);
    mockCheckXplane();
    await mockCheckCoverage(body);
    const plan = await mockFile("plan");
    const tiles = body.tiles || [];
    const template = plan.tiles[0];
    const zlOf = (name) => body.tiles_zl?.[name] ?? body.zoom_level;
    plan.tiles = tiles.map((name) => ({ ...structuredClone(template), tile: name, zl: zlOf(name), provider: body.provider }));
    const k = Math.max(1, tiles.length);
    for (const key of ["requests", "mb", "seconds_low", "seconds_high"]) plan.network[key] *= k;
    for (const key of ["seconds", "textures", "cached"]) plan.compute[key] *= k;
    plan.disk.dds_gb *= k;
    const extra = mockZoneTextures(body.zones, tiles, body.provider, body.zoom_level, await mockFile("providers"));
    plan.compute.textures += extra;
    plan.compute.seconds += extra * 0.2;
    plan.network.requests += extra * 256;
    plan.network.mb += extra * 4;
    plan.disk.dds_gb += (extra * TEXTURE_MB) / 1000;
    // The engine's verdict (orthostudio.estimate): images and downloads needed, ok when more than twice free.
    plan.disk.needed_gb = Math.round((plan.disk.dds_gb + plan.network.mb / 1000) * 100) / 100;
    if (MOCK_FAIL === "disk") plan.disk.free_gb = Math.round(plan.disk.needed_gb * 15) / 10;
    plan.disk.ok = plan.disk.free_gb > 2 * plan.disk.needed_gb;
    if (!plan.disk.ok) plan.warnings.push("SYS_DISK_FULL");
    return plan;
  }
  if (p === "/api/zones") {
    if (!mock.zones) mock.zones = await mockZonesDocument();
    if (method === "PUT") {
      if (MOCK_FAIL === "zone-conflict" && !mock.conflicted) {
        // Another window saves first, once: the page's revision is stale now.
        mock.conflicted = true;
        const first = mock.zones.zones[0];
        if (first) first.name = `${first.name} (edited elsewhere)`.slice(0, 80);
        mock.zones.revision = mockRevision();
      }
      // Like the engine: a save must name the revision it replaces; nothing is written otherwise.
      if (headerValue(options.headers, "If-Match") !== `"${mock.zones.revision}"`) {
        throw new ApiError(409, { error: { code: "ZONE_CONFLICT", severity: "blocking", message: "The zones were changed since this page read them (another window or an edit of the file): nothing was written.", remedy: "Load the zones again, then make the change again.", context: { revision: mock.zones.revision } } });
      }
      const problem = MOCK_FAIL === "zones"
        ? { zone: body?.zones?.[0]?.id ?? "", reason: "refused on purpose by the mock (?fail=zones)" }
        : validateZonesDocument(body, await mockFile("providers"));
      if (problem) throw mockZoneInvalid(problem);
      mock.zones = { format: ZONES_FORMAT, revision: mockRevision(), zones: body.zones.map(normalizeZone), problems: [] };
    }
    return structuredClone(mock.zones);
  }
  if (p === "/api/jobs" && method === "GET") {
    const past = mock.pastCleared ? [] : await mockFile("jobs");
    const live = [...mock.jobs.values()].map(mockJobSummary).reverse();
    return [...live, ...past];
  }
  if (p === "/api/jobs" && method === "POST") {
    mockCheckDataDisk();
    await mockCheckZones(body.zones);
    mockCheckXplane();
    await mockCheckCoverage(body);
    const busy = Boolean(mockActiveRun());
    if (busy && !body.queue) {
      throw mockError(409, "SYS_BUSY", "A build is already running.", "Wait for it to finish, or cancel it.");
    }
    mockCheckTilesFree(body.tiles);
    const run = await mockStartJob(body, new Set(), busy);
    return { job_id: run.doc.id, status: run.doc.status, queue_position: mockQueuePosition(run) };
  }
  if (p === "/api/jobs/clear" && method === "POST") {
    // Like the engine: the finished jobs leave the list for good, a running one stays.
    const removed = [];
    for (const [id, run] of mock.jobs) {
      if (jobActive(run.doc)) continue;
      mock.jobs.delete(id);
      removed.unshift(id);
    }
    if (!mock.pastCleared) removed.push(...(await mockFile("jobs")).map((j) => j.id));
    mock.pastCleared = true;
    return { removed };
  }
  m = p.match(/^\/api\/jobs\/([^/]+)$/);
  if (m && method === "DELETE") {
    // Like the engine: a finished build leaves the list for good, one still under way is refused.
    const run = mock.jobs.get(m[1]);
    const past = run ? null : await mockFile("job_done");
    if (!run && (mock.pastCleared || past.id !== m[1])) throw mockError(404, "SYS_WORKING_DIR_INVALID", `No job ${m[1]}.`, "List the jobs with GET /api/jobs.");
    if (run && jobActive(run.doc)) throw mockError(409, "SYS_BUSY", `Job ${m[1]} is ${run.doc.status}.`, "Only a build that has finished can leave the list; cancel it first.");
    if (run) mock.jobs.delete(m[1]);
    else mock.pastCleared = true;
    return { job_id: m[1], removed: true };
  }
  if (m) {
    if (mock.jobs.has(m[1])) return mockJobState(mock.jobs.get(m[1]));
    const done = await mockFile("job_done");
    if (!mock.pastCleared && done.id === m[1]) return done;
    throw mockError(404, "SYS_WORKING_DIR_INVALID", `No job ${m[1]}.`, "List the jobs with GET /api/jobs.");
  }
  m = p.match(/^\/api\/jobs\/([^/]+)\/(cancel|retry)$/);
  if (m) {
    const run = mock.jobs.get(m[1]);
    const done = run ? null : await mockFile("job_done");
    if (!run && (mock.pastCleared || done.id !== m[1])) throw mockError(404, "SYS_WORKING_DIR_INVALID", `No job ${m[1]}.`, "List the jobs with GET /api/jobs.");
    const status = run ? run.doc.status : done.status;
    if (m[2] === "cancel") {
      if (!run || !jobActive(run.doc)) throw mockError(409, "SYS_BUSY", `Job ${m[1]} is already ${status}.`, "Nothing to cancel.");
      mockCancel(run);
      return { job_id: run.doc.id, status: run.doc.status, cancel_requested: true };
    }
    const busy = Boolean(mockActiveRun());
    if (busy && !body?.queue) {
      throw mockError(409, "SYS_BUSY", "A build is already running.", "Wait for it to finish, or cancel it.");
    }
    // A retry is a new job with the same tiles: what the job before built comes back as hits.
    const source = run ? mockJobState(run) : done;
    const reuse = new Set();
    for (const tile of source.tiles) {
      for (const stage of Object.values(tile.stages || {})) {
        for (const n of stage.nodes || []) if (n.status === "done" || n.status === "hit") reuse.add(n.node);
      }
    }
    const request = { tiles: source.tiles.map((x) => x.tile), provider: source.provider, zoom_level: source.zl ?? source.zoom_level, install: source.install, zones: source.request?.zones || [] };
    mockCheckTilesFree(request.tiles);
    const next = await mockStartJob(request, reuse, busy);
    return { job_id: next.doc.id, status: next.doc.status, retry_of: m[1], queue_position: mockQueuePosition(next) };
  }
  if (p === "/api/library/overlays" && method === "POST") {
    if (!mock.library) mock.library = await mockFile("library");
    if (mockXplaneRunning()) throw mockError(409, "XP_RUNNING", "X-Plane is running.", "Quit X-Plane, then try again.");
    mockCheckTilesFree(body?.tiles || [], "the end of that build decides what X-Plane shows of it: its pack stays as it is.");
    const changed = [];
    const states = {};
    for (const row of mock.library) {
      if (row.kind !== "ortho" || !row.overlay || !(body.tiles || []).includes(row.tile)) continue;
      const before = row.overlay.state;
      if (body.use === "others" && (before === "double" || before === "own")) row.overlay.state = row.overlay.others.length ? "left" : "missing";
      if (body.use === "own" && (before === "left" || before === "missing")) row.overlay.state = row.overlay.others.length ? "double" : "own";
      if (row.overlay.state !== before) changed.push(row.tile);
      states[row.tile] = structuredClone(row.overlay);
    }
    return { changed, states };
  }
  if (p === "/api/library" && method === "GET") {
    if (!mock.library) mock.library = await mockFile("library");
    return structuredClone(mock.library);
  }
  if (p === "/api/xplane/ground") {
    return ["+44+004", "+45+004", "+45+005"].map((tile) => ({ tile, pack: "Photo Lyon", kind: "other" }));
  }
  if (p === "/api/disk" && method === "GET") {
    // a cache a newer version made, as the engine refuses it (fail=store_newer)
    if (MOCK_FAIL === "store_newer") {
      const context = { path: "~/OrthoStudio XP/store", found: 3, expected: 2 };
      throw new ApiError(409, { error: { code: "SYS_STORE_NEWER", severity: "blocking", action: "stop", message: "", remedy: "", context } });
    }
    if (!mock.disk) mock.disk = mockDisk();
    if (!mock.library) mock.library = await mockFile("library");
    const cache = mockFiledCache();
    // like the engine: the second forms of the tiles filed outside counted too, and its own tiles alone
    const own = libraryTiles(mock.library).filter((e) => e.built_by === "osxp");
    const filedPaths = new Set(mockFiledTiles().map((e) => e.path));
    return { ...mock.disk, ...cache, twice_bytes: (mock.disk.twice_bytes || 0) + cache.twice_filed_bytes, tiles: own.length, atelier_tiles: own.filter((e) => !filedPaths.has(e.path)).length, building: MOCK_FAIL === "busy" || Boolean(mockActiveRun()) };
  }
  if (p === "/api/clean" && method === "POST") {
    if (MOCK_FAIL === "busy" || mockActiveRun()) {
      throw mockError(409, "SYS_BUSY", "A build is running in OrthoStudio XP, and OrthoStudio XP frees space only between builds.", "Wait for the build to finish, or stop it, then try again.");
    }
    if (!mock.disk) mock.disk = mockDisk();
    if (!mock.library) mock.library = await mockFile("library");
    const images = Boolean(body?.images);
    const relief = Boolean(body?.relief);
    const filed = Boolean(body?.filed);
    const apart = Boolean(body?.apart);
    const compacted = Boolean(body?.compact) || Boolean(mock.disk.compacted);
    const cache = mockFiledCache();
    const freed = mock.disk.unused_bytes;
    const doublesFreed = mock.disk.doubles_bytes || 0;
    const apartFreed = apart ? mock.disk.apart_bytes || 0 : 0;
    const twiceFreed = compacted ? (mock.disk.twice_bytes || 0) + (filed ? 0 : cache.twice_filed_bytes) : 0;
    const imagesFreed = images ? mock.disk.images_bytes + mock.disk.mapcache_bytes : 0;
    const reliefFreed = relief ? mock.disk.relief_bytes : 0;
    const filedFreed = filed ? cache.filed_bytes + cache.filed_images_bytes : 0;
    if (filed) mock.filedFreed = new Set(mockFiledTiles().map((e) => e.path));
    // the filed tiles' data is the store's too: it leaves the store with them
    const storeFreed = freed + apartFreed + twiceFreed + (filed ? cache.filed_bytes : 0);
    mock.disk = { ...mock.disk, store_bytes: mock.disk.store_bytes - storeFreed, unused_bytes: 0, doubles_bytes: 0, compacted, ...(compacted ? { twice_bytes: 0 } : {}), ...(apart ? { apart_tiles: 0, apart_bytes: 0 } : {}), ...(images ? { images_bytes: 0, mapcache_bytes: 0 } : {}), ...(relief ? { relief_bytes: 0 } : {}) };
    return { format: "osxp-clean-1", freed_bytes: freed, doubles_freed_bytes: doublesFreed, apart_freed_bytes: apartFreed, twice_freed_bytes: twiceFreed, compacted, images_freed_bytes: imagesFreed, relief_freed_bytes: reliefFreed, filed_freed_bytes: filedFreed, removed: freed ? 12 : 0 };
  }
  if (p === "/api/library/find-in-workshop") {
    // like the engine on a workshop whose tiles are all in the list
    return { format: "osxp-find-tiles-1", folder: "~/.orthostudio/tiles", added: [], found: [], listed: 0, duplicates: [], in_xplane: [], incomplete: [], waiting: [], no_roads: [], failed: [] };
  }
  if (p === "/api/library/import-ortho4xp") {
    if (!mock.library) mock.library = await mockFile("library");
    // like the engine: what was found, and where it looked. A folder named "empty" finds nothing,
    // so that the other answer can be seen too.
    const searched = [`${body.folder}/Tiles`];
    const own = { format: "osxp-find-tiles-1", folder: body.folder, added: [], found: [], listed: 0, duplicates: [], in_xplane: [], incomplete: [], waiting: [], no_roads: [], failed: [] };
    if (/empty/i.test(body.folder)) return { entries: [], searched, own };
    const now = Date.now() / 1000;
    const row = { tile: "+42+009", kind: "ortho", provider: "BI", zl: 16, path: `${body.folder}/Tiles/zOrtho4XP_+42+009`, name: "zOrtho4XP_+42+009", built_by: "ortho4xp", installed: false, keys: null, registered_at: now, updated_at: now, size_bytes: 1650000000, present: true, photo: null, built: null, overlay: null };
    if (!mock.library.some((e) => e.path === row.path)) {
      mock.library.push(row);
      mockSortLibrary();
    }
    const { tile, kind, provider, zl, path: packPath, name, built_by: builtBy } = row;
    return { entries: [{ tile, kind, provider, zl, path: packPath, name, built_by: builtBy }], searched, own };
  }
  m = p.match(/^\/api\/library\/([^/]+)\/forget$/);
  if (m) {
    // Like the engine: the Library forgets an imported tile, and nothing on the disk changes.
    if (!mock.library) mock.library = await mockFile("library");
    const entry = mockLibraryRow(decodeURIComponent(m[1]), body?.path ?? null);
    if (entry.built_by === "osxp") {
      throw mockError(409, "SYS_PACK_NOT_IMPORTED", `${entry.tile} was built by OrthoStudio XP: Delete takes it away, and the list with it.`, "Use Delete for a tile OrthoStudio XP built.");
    }
    if (entry.installed) {
      throw mockError(409, "SYS_PACK_IN_XPLANE", `${entry.tile} is in X-Plane: taken off the list now, the Library could no longer take it out.`, "Remove it from X-Plane first, then remove it from the list.");
    }
    const before = mock.library.length;
    mock.library = mock.library.filter((e) => e !== entry);
    // its overlay row goes with the tile's last imported pack
    const imported = (e) => e.tile === entry.tile && e.built_by === "ortho4xp";
    if (!libraryTiles(mock.library).some(imported)) mock.library = mock.library.filter((e) => !(imported(e) && e.kind === "overlay"));
    return { tile: entry.tile, forgotten: before - mock.library.length, path: entry.path };
  }
  if (p === "/api/library/file-plan" && method === "POST") {
    // Like the engine, reading only: the mock has no disks, so every tile it may file is copied.
    if (!mock.library) mock.library = await mockFile("library");
    const folder = String(body?.folder || "").replace(/[\\/]+$/, "");
    const tiles = (body?.tiles || []).map((x) => {
      const entry = mockLibraryRow(x.name, x.path ?? null);
      const row = { tile: entry.tile, path: entry.path };
      if (entry.built_by !== "osxp") return { ...row, how: "imported" };
      if (entry.present === false) return { ...row, how: "missing" };
      if (entry.path.replace(/[\\/][^\\/]*$/, "") === folder) return { ...row, how: "there", bytes: 0 };
      return { ...row, how: "copy", bytes: Number(entry.size_bytes) || 0 };
    });
    const copyBytes = tiles.filter((r) => r.how === "copy").reduce((sum, r) => sum + r.bytes, 0);
    return { folder, tiles, copy_bytes: copyBytes, free_bytes: 480e9, room: true };
  }
  if (p === "/api/library/filing" && method === "GET") return { progress: null };
  if (p === "/api/library/filing/stop" && method === "POST") return { stopping: false };
  m = p.match(/^\/api\/library\/([^/]+)\/file$/);
  if (m) {
    // Like the engine: the tile goes to the folder chosen, and its row with it.
    if (!mock.library) mock.library = await mockFile("library");
    const entry = mockLibraryRow(decodeURIComponent(m[1]), body?.path ?? null);
    if (mockXplaneRunning()) {
      throw mockError(409, "XP_RUNNING", "X-Plane is running, and its links never change while it runs: nothing was changed.", "Quit X-Plane, then file the tile again.");
    }
    const was = entry.path;
    entry.path = `${String(body?.folder || "").replace(/[\\/]+$/, "")}/${entryName(entry)}`;
    return { format: "osxp-file-1", tile: entry.tile, from: was, to: entry.path, xplanes: [], moved: false, left: null, overlay_lost: false };
  }
  m = p.match(/^\/api\/library\/([^/]+)\/night$/);
  if (m && method === "POST") {
    // Like the engine: a tile OrthoStudio XP built gets its night textures, or loses them, and
    // its row says so; nothing on the disk in the mock.
    if (!mock.library) mock.library = await mockFile("library");
    const entry = mockLibraryRow(decodeURIComponent(m[1]), body?.path ?? null);
    if (entry.built_by !== "osxp") {
      throw mockError(409, "SYS_PACK_IMPORTED", `${entry.tile} was imported from Ortho4XP: night textures go on the tiles OrthoStudio XP built.`, "Build the tile with OrthoStudio XP to give it night textures.");
    }
    if (mockActiveRun()) throw mockError(409, "SYS_BUSY", "A build is running, and night textures change only between builds.", "Wait for the build to finish, or cancel it, then try again.");
    await delay(1200);
    const on = body?.on !== false;
    const facts = { ...entry.built?.facts };
    if (on) facts.night_textures = true;
    else delete facts.night_textures;
    entry.built = { ...entry.built, facts };
    return { tile: entry.tile, night: on ? 42 : 0 };
  }
  m = p.match(/^\/api\/library\/([^/]+)\/find$/);
  if (m) {
    // Like the engine: a tile OrthoStudio XP built, whose folder moved, is found where the user
    // shows it, and its row follows; nothing on the disk changes in the mock.
    if (!mock.library) mock.library = await mockFile("library");
    const entry = mockLibraryRow(decodeURIComponent(m[1]), body?.path ?? null);
    if (entry.built_by !== "osxp") {
      throw mockError(409, "SYS_PACK_IMPORTED", `${entry.tile} was imported from Ortho4XP: importing the folder it was moved to lists it there.`, "Import the folder you moved it to, then remove the missing one from the list.");
    }
    if (entry.present !== false) {
      throw mockError(409, "SYS_TILE_NOT_MISSING", `${entry.tile} is where the Library says, ${entry.path}: nothing to find.`, "Nothing to do.");
    }
    mockCheckTilesFree([entry.tile], "the end of that build decides what X-Plane shows of it.");
    if (mockXplaneRunning()) {
      throw mockError(409, "XP_RUNNING", "X-Plane is running, and its links never change while it runs: nothing was changed.", "Quit X-Plane, then find the tile again.");
    }
    const name = entryName(entry);
    const folder = String(body?.folder || "").replace(/[\\/]+$/, "");
    const was = entry.path;
    entry.path = folder.split(/[\\/]/).pop() === name ? folder : `${folder}/${name}`;
    Object.assign(entry, { present: true, disk_absent: false });
    return { format: "osxp-find-1", tile: entry.tile, from: was, to: entry.path, xplanes: [], overlay_lost: false };
  }
  m = p.match(/^\/api\/library\/([^/]+)\/(install|uninstall|delete)$/);
  if (m) {
    if (!mock.library) mock.library = await mockFile("library");
    const action = m[2];
    const customScenery = `${(await mockFile("status")).xplane?.path || "X-Plane 12"}/Custom Scenery`;
    if (action === "delete" && (MOCK_FAIL === "busy" || mockActiveRun())) {
      throw mockError(409, "SYS_BUSY", "A build is running: the library cannot be changed now.", "Wait for it to finish, or cancel it.");
    }
    // Like the engine: the row's path picks one pack when two builds of a tile, in two output folders, share a name.
    const entry = mockLibraryRow(decodeURIComponent(m[1]), body?.path ?? null);
    if (action !== "delete" && entry.built_by === "osxp") {
      mockCheckTilesFree([entry.tile], "the end of that build decides what X-Plane shows of it: its pack stays as it is.");
    }
    if (action === "delete" && entry.built_by !== "osxp") {
      throw mockError(409, "SYS_PACK_NOT_OSXP", `${entry.tile} in ${entry.path} was built by Ortho4XP: OrthoStudio XP deletes only the tiles it built.`, "Nothing was deleted. Uninstall takes the tile out of X-Plane without deleting anything; to delete the tile for good, delete its folder by hand.");
    }
    // Refused while X-Plane runs, a delete too, even of a tile X-Plane does not show.
    if (mockXplaneRunning()) {
      throw mockError(409, "XP_RUNNING", "X-Plane is running; the scenery cannot be installed now.", "Quit X-Plane, then run Install again.");
    }
    const overlaysBefore = mock.library.some((e) => e.kind === "overlay" && e.built_by === "osxp" && e.installed);
    if (action === "delete") {
      // The tile's pack goes, and its row of the shared overlays pack with it.
      mock.library = mock.library.filter((e) => e !== entry && !(e.kind === "overlay" && e.tile === entry.tile && e.built_by === entry.built_by));
    } else entry.installed = action === "install";
    mockSyncOverlays();
    if (action === "delete") {
      // `fail=clean`: the tile is gone, but the store could not give its space back (yet).
      const warning = MOCK_FAIL === "clean" ? "The tile is deleted, but OrthoStudio XP could not free the space its cache holds (mock: fail=clean). Run osxp clean later, when no build is running." : null;
      const freed = entry.present === false || warning ? 0 : Math.round((entry.size_bytes || 0) * 0.93);
      return { format: "osxp-delete-1", name: entry.name, tile: entry.tile, removed_from_xplane: Boolean(entry.installed), pack_deleted: entry.present !== false, freed_bytes: freed, custom_scenery: entry.installed ? customScenery : null, warning };
    }
    if (action === "install") {
      const overlay = entry.built_by === "osxp" ? `${customScenery}/yOrthoStudio_Overlays` : null;
      return { format: "osxp-install-1", tile: entry.tile, pack: entry.path, target: `${customScenery}/${entry.name}`, overlay_target: overlay, custom_scenery: customScenery, link: true };
    }
    const overlaysAfter = mock.library.some((e) => e.kind === "overlay" && e.built_by === "osxp" && e.installed);
    return { format: "osxp-uninstall-1", name: entry.name, removed: true, pack: entry.path, overlay_parked: null, overlay_pack_removed: overlaysBefore && !overlaysAfter, pack_deleted: false, custom_scenery: customScenery };
  }
  throw new ApiError(404, { detail: `mock: no route for ${method} ${p}` });
}

/** The event stream of a mock job, like the engine's: its journal so far, then each new entry
 * (a moment later, as over the network), until closed. Exported for the tests. */
export async function mockSubscribe(jobId, handlers) {
  const run = mock.jobs.get(jobId);
  if (!run) return { close() {} };
  let closed = false;
  const deliver = (entry) => {
    if (!closed) handlers[entry.event]?.(structuredClone(entry));
  };
  const past = run.journal.slice();
  setTimeout(() => {
    for (const entry of past) deliver(entry);
  }, 0);
  const listener = (entry) => setTimeout(() => deliver(entry), 0);
  run.listeners.add(listener);
  return {
    close() {
      closed = true;
      run.listeners.delete(listener);
    },
  };
}

// ------------------------------------------------------------------ job state helpers

/** Node statuses that end a node: the engine counts such a node whole in its stage's fraction. */
const NODE_ENDED = new Set(["done", "hit", "failed", "skipped", "cancelled"]);
/** Ended *and* done (the engine's `progress.FINISHED`): what the bar counts as built. */
const NODE_FINISHED = new Set(["done", "hit"]);
/** Job statuses of a build still to come or under way: Stop, Remaining and the ticking clock. */
const JOB_ACTIVE = new Set(["queued", "pending", "running"]);
/** The log keeps its last lines only. */
const LOG_MAX = 500;
const LOG_LEVELS = new Set(["info", "warning", "error"]);

export function jobActive(job) {
  return Boolean(job) && JOB_ACTIVE.has(job.status);
}

/**
 * The tiles of a running build as the Plan's map shows them (a user asked to see there what is
 * being done): `working` while one of its steps runs now, `queued` while nothing of it runs and it
 * is not finished (its turn has not come, or it waits between two steps), `failed` once a step
 * failed. A finished tile leaves the map's build layer: installed, it is green. Empty when the
 * build is over.
 */
export function buildingTiles(job) {
  const out = new Map();
  if (!jobActive(job)) return out;
  for (const tile of Array.isArray(job.tiles) ? job.tiles : []) {
    if (!tile || typeof tile.tile !== "string" || !TILE_RE.test(tile.tile)) continue;
    // a step without rows (the install of a build that does not install) says nothing
    const steps = Object.values(tile.steps || {}).filter((st) => Object.keys(st?.nodes || {}).length);
    if (tile.status === "failed" || steps.some((st) => st.status === "failed")) out.set(tile.tile, "failed");
    else if (steps.some((st) => st.status === "running")) out.set(tile.tile, "working");
    else if (tile.status !== "done" && !(steps.length && steps.every((st) => NODE_ENDED.has(st.status)))) out.set(tile.tile, "queued");
  }
  return out;
}

/**
 * The tiles in a build among `jobs` (summaries of GET /api/jobs, or a job's state), each with its
 * build's id. A tile is in one build at a time: the page does not choose it again (a user asked),
 * and the engine refuses a second build of it (SYS_TILE_IN_BUILD). A tile the build has finished
 * is free again (a user was refused one, installed while the rest of its build ran): a job's
 * state says which (`buildingTiles` leaves them out, a failed one stays), a summary does not.
 */
export function tilesInBuilds(jobs) {
  const out = new Map();
  for (const job of jobs || []) {
    if (!jobActive(job)) continue;
    const tiles = Array.isArray(job.tiles) ? job.tiles : [];
    const unfinished = tiles.some((x) => x && typeof x === "object") ? buildingTiles(job) : null;
    for (const x of tiles) {
      const name = typeof x === "string" ? x : x?.tile;
      if (typeof name !== "string" || out.has(name) || (unfinished && !unfinished.has(name))) continue;
      out.set(name, job.id);
    }
  }
  return out;
}

function clamp01(x) {
  return typeof x === "number" && Number.isFinite(x) ? Math.min(1, Math.max(0, x)) : 0;
}

function finite(x) {
  return typeof x === "number" && Number.isFinite(x) ? x : null;
}

function nodeName(nodeId) {
  return String(nodeId || "").split("/").pop().replace(/#\d+$/, "");
}

function tileOfNode(nodeId) {
  const m = String(nodeId || "").match(/^[+-]\d{2}[+-]\d{3}(?=\/)/);
  return m ? m[0] : null;
}

/** The user step of a node: its `role` when the engine gives it, else the last segment of its id,
 * a role (`+46+006/BI16/dsf#2` → dsf) or a rule name of the P2b contract (`+43+005/tile.dsf`). */
export function stepOfNode(nodeId, role) {
  if (typeof role === "string" && Object.hasOwn(ROLE_STEP, role)) return ROLE_STEP[role];
  if (!nodeId) return null;
  const last = nodeName(nodeId);
  if (Object.hasOwn(NODE_STEP, last)) return NODE_STEP[last];
  return Object.hasOwn(ROLE_STEP, last) ? ROLE_STEP[last] : null;
}

function emptyStep() {
  return { status: "pending", fraction: 0, message: "", wall_s: 0, nodes: {} };
}

/** The engine's `sched.costs.OVERRUN_SHARE`. */
const OVERRUN_SHARE = 0.15;

/** The engine's `sched.costs.timed_fraction`: how far a node that reports nothing has got, the time
 * it has run over that time plus the time it has left. The share of its usual time up to 85 % of
 * it, slower and slower past it, never 100 % before it ends. The mesh, the masks and the DSF report
 * nothing, and Terrain sat at 56 % for forty seconds, then jumped (a user, 2026-09-29). */
export function timedFraction(elapsedS, expectedS) {
  if (!(expectedS > 0) || !(elapsedS > 0)) return 0;
  const left = Math.max(expectedS - elapsedS, expectedS * OVERRUN_SHARE);
  return elapsedS / (elapsedS + left);
}

/** A node's share of its step's work: 1 once it is done, else how far it got (the engine's
 * `progress._fraction`). One that failed, was skipped or was cancelled ended without finishing. A
 * running node that has said how far it is is measured; one that has not is timed: its time since
 * it started (`startedMs`) against its weight, the seconds its rule takes on this computer. */
function nodeFraction(n, nowMs = Date.now()) {
  if (NODE_FINISHED.has(n.status)) return 1;
  if (n.status === "running") {
    const reported = clamp01(n.fraction);
    const started = finite(n.startedMs);
    if (reported > 0 || started == null) return reported;
    return timedFraction((nowMs - started) / 1000, finite(n.weight) ?? 0);
  }
  return NODE_ENDED.has(n.status) ? clamp01(n.fraction) : 0;
}

/**
 * Status, fraction and time of a step from its nodes, by the engine's rules (`osxp.api.jobs`
 * `stage_status` and `osxp.api.progress` `weighted_progress`): failed,
 * cancelled, skipped; done once every node ended (hit when all were hits); pending while none runs
 * and none did real work (hits alone do not start a step); running while one runs; waiting when
 * some did real work and the others have not started. The fraction weighs each node by the
 * `weight_s` the engine sends with it (0 for a hit, or a node skipped or cancelled before it
 * started), by count when nothing weighs. An older engine sends no weights: every node the same,
 * as it computed then.
 */
export function stepTotals(step, nowMs = Date.now()) {
  const nodes = Object.values(step?.nodes || {});
  const statuses = nodes.map((n) => n.status);
  let status = "pending";
  if (statuses.includes("failed")) status = "failed";
  else if (statuses.includes("cancelled")) status = "cancelled";
  else if (statuses.includes("skipped")) status = "skipped";
  else if (nodes.length && statuses.every((x) => x === "done" || x === "hit")) status = statuses.every((x) => x === "hit") ? "hit" : "done";
  else if (statuses.includes("running")) status = "running";
  else if (statuses.includes("done")) status = "waiting";
  const weighted = nodes.length > 0 && nodes.every((n) => finite(n.weight) != null);
  let total = 0;
  let sum = 0;
  let count = 0;
  let wall = 0;
  for (const n of nodes) {
    const f = nodeFraction(n, nowMs);
    const w = weighted && n.status !== "hit" ? Math.max(0, n.weight) : 0;
    total += w;
    sum += w * f;
    count += f;
    wall += finite(n.wall_s) || 0;
  }
  const fraction = !nodes.length ? 0 : total > 0 ? sum / total : count / nodes.length;
  return { status, fraction, wall_s: wall };
}

/** A stage of GET /api/jobs/{id} as the page keeps it: the engine's status and fraction, and its
 * nodes by id so that the events can move them. An older engine sends no weights and named the
 * statuses by older rules (a step with rows done and rows waiting was "pending"): the status then
 * follows the current rules from its nodes, as the page's own recompute does, so that a read and
 * the next event agree. */
function stepFromStage(stage, nowMs = Date.now()) {
  const st = stage && typeof stage === "object" ? stage : {};
  const step = emptyStep();
  for (const n of Array.isArray(st.nodes) ? st.nodes : []) {
    if (!n || typeof n !== "object" || typeof n.node !== "string" || !tileOfNode(n.node)) continue;
    const status = typeof n.status === "string" ? n.status : "pending";
    const running = finite(n.running_s);
    step.nodes[n.node] = {
      role: typeof n.role === "string" ? n.role : nodeName(n.node),
      status,
      fraction: clamp01(n.fraction),
      hit: typeof n.hit === "boolean" ? n.hit : null,
      wall_s: finite(n.wall_s) || 0,
      weight: finite(n.weight_s) ?? finite(n.weight),
      // when it started, from how long it has run: the bar of a node that reports nothing moves by it
      startedMs: status === "running" && running != null ? nowMs - running * 1000 : null,
    };
  }
  const totals = stepTotals(step, nowMs);
  const rows = Object.values(step.nodes);
  const known = rows.length > 0;
  const weighted = known && rows.every((n) => n.weight != null);
  step.status = typeof st.status === "string" && (weighted || !known) ? st.status : known ? totals.status : "pending";
  step.fraction = typeof st.fraction === "number" ? clamp01(st.fraction) : known ? totals.fraction : Number(step.status === "done" || step.status === "hit");
  step.wall_s = finite(st.wall_s) ?? totals.wall_s;
  step.message = typeof st.message === "string" ? st.message : "";
  return step;
}

/** Step statuses whose bar shows a share of the step (the others show it full, or how far its
 * rows got). */
const PARTIAL_STEPS = new Set(["pending", "waiting", "running"]);

/** A step moved by an event: its status, fraction and time follow its nodes. What the page
 * recomputes between two reads of the engine never moves a bar back (without weights it cannot
 * weigh the rows as the engine does, and the rows no event touched keep the weights of the last
 * read); the next read may. */
function refreshStep(step, nowMs = Date.now()) {
  const totals = stepTotals(step, nowMs);
  const before = clamp01(step.fraction);
  step.status = totals.status;
  step.wall_s = totals.wall_s;
  step.fraction = PARTIAL_STEPS.has(totals.status) ? Math.max(before, totals.fraction) : totals.fraction;
  if (totals.status !== "running") step.message = "";
}

/**
 * The page's copy of a job from GET /api/jobs/{id}: the API speaks `stages` and `zl`, the page keeps
 * `steps` (with their nodes, so that events move them) and `zoom_level`. The engine's stages always
 * replace the steps: its state wins at every read. `seq` is the last journal entry the state
 * reflects (`last_seq`), `statsAt` when its stats arrived.
 */
export function normalizeJob(job, nowMs = Date.now()) {
  if (!job || typeof job !== "object") return job;
  if (job.zoom_level == null && job.zl != null) job.zoom_level = job.zl;
  job.tiles = (Array.isArray(job.tiles) ? job.tiles : []).map((tile) => {
    if (typeof tile === "string") return { tile, status: "pending", steps: Object.fromEntries(STEPS.map((s) => [s, emptyStep()])) };
    const out = tile && typeof tile === "object" ? tile : { tile: "?", status: "pending" };
    const source = out.stages && typeof out.stages === "object" ? out.stages : null;
    const steps = {};
    for (const s of STEPS) {
      if (source) steps[s] = stepFromStage(source[s], nowMs);
      else {
        // An answer of the P2b contract: steps without nodes.
        const old = out.steps?.[s];
        steps[s] = old && typeof old === "object" ? { ...emptyStep(), ...old, nodes: old.nodes && typeof old.nodes === "object" ? old.nodes : {} } : emptyStep();
      }
    }
    out.steps = steps;
    return out;
  });
  job.seq = finite(job.last_seq);
  job.statsAt = job.stats && typeof job.stats === "object" ? nowMs : null;
  job.errors = (Array.isArray(job.errors) ? job.errors : []).filter((e) => e && typeof e === "object");
  for (const e of job.errors) {
    if (e.step == null && STEPS.includes(e.stage)) e.step = e.stage;
  }
  return job;
}

/** The step an event moves (created when the job does not list it), and its node. */
function findStep(job, data) {
  const rawNode = data.node ?? data.node_id ?? null;
  const nodeId = typeof rawNode === "string" && tileOfNode(rawNode) ? rawNode : null;
  const tileName = typeof data.tile === "string" && TILE_RE.test(data.tile) ? data.tile : tileOfNode(nodeId);
  const stepName = STEPS.includes(data.stage) ? data.stage : STEPS.includes(data.step) ? data.step : stepOfNode(nodeId, data.role);
  if (!tileName || !stepName) return null;
  if (!Array.isArray(job.tiles)) job.tiles = [];
  let tile = job.tiles.find((x) => x.tile === tileName);
  if (!tile) {
    tile = { tile: tileName, status: "pending", steps: Object.fromEntries(STEPS.map((s) => [s, emptyStep()])) };
    job.tiles.push(tile);
  }
  if (!tile.steps) tile.steps = {};
  const step = tile.steps[stepName] || (tile.steps[stepName] = emptyStep());
  if (!step.nodes) step.nodes = {};
  // An event without a node (the P2b contract allowed it) moves one node standing for its step.
  const id = nodeId || `${tileName}/${stepName}`;
  if (!Object.hasOwn(step.nodes, id)) {
    step.nodes[id] = { role: typeof data.role === "string" ? data.role : nodeName(id), status: "pending", fraction: 0, hit: null, wall_s: 0, weight: finite(data.weight_s) };
  }
  return { tile, step, stepName, node: step.nodes[id], nodeId: id };
}

function uiAction(err) {
  const a = err.action;
  if (a === "retry" || a === "settings" || a === "none") return a;
  const code = err.code || "";
  if (/^(TEX_MISSING|IMG_TILE_MISSING|NET_|OSM_MIRROR|DEM_DOWNLOAD)/.test(code)) return "retry";
  if (/^(CFG_|XP_|DSF_GLOBAL_SCENERY)/.test(code)) return "settings";
  return "none";
}

/** One error card per failure: an entry replayed or read again does not add a second. */
function addJobError(job, err, where) {
  if (!err || typeof err !== "object" || !err.code) return false;
  if (!Array.isArray(job.errors)) job.errors = [];
  const tile = where.tile ?? err.context?.tile ?? null;
  const step = where.step ?? null;
  const node = where.node ?? null;
  const same = (e) => e.code === err.code && (e.tile ?? null) === tile && (e.step ?? e.stage ?? null) === step && (!node || !e.node || e.node === node);
  if (job.errors.some(same)) return false;
  job.errors.push({ ...err, severity: err.severity || "blocking", action: uiAction(err), tile, step, node });
  return true;
}

/** A line of the log: when it was written (epoch seconds; the engine's `ts` counts from the job's
 * creation), its level, its tile and its text. */
export function logEntry(job, data) {
  const ts = finite(data?.ts);
  const created = finite(job?.created_at) ?? finite(job?.started_at);
  const at = ts == null ? null : ts > 1e9 ? ts : created == null ? null : created + ts;
  return {
    at,
    ts,
    level: LOG_LEVELS.has(data?.level) ? data.level : "info",
    tile: typeof data?.tile === "string" ? data.tile : null,
    message: typeof data?.message === "string" ? data.message : "",
  };
}

/**
 * Apply one journal entry (the data of an SSE message) to the page's copy of a job; true when the
 * job changed. The fields are the engine's (`tile`, `stage`, `node`, `role`, ...), those of the P2b
 * contract (`step`, `node_id`) are read too. An entry the job already reflects (its `seq` is not
 * above the job's `seq`, the `last_seq` of the state read last) changes nothing, except a log line,
 * which that state does not carry.
 */
export function applyEvent(job, event, data, nowMs = Date.now()) {
  if (!job || !data || typeof data !== "object") return false;
  const seq = finite(data.seq);
  if (event === "log") {
    if (seq != null && finite(job.logSeq) != null && seq <= job.logSeq) return false;
    if (seq != null) job.logSeq = seq;
    if (!Array.isArray(job.log)) job.log = [];
    job.log.push(logEntry(job, data));
    if (job.log.length > LOG_MAX) job.log.splice(0, job.log.length - LOG_MAX);
    return true;
  }
  if (seq != null && finite(job.seq) != null && seq <= job.seq) return false;
  if (seq != null) job.seq = seq;
  switch (event) {
    case "started":
    case "progress":
    case "done":
    case "failed": {
      const f = findStep(job, data);
      if (!f) return event === "failed" ? addJobError(job, data.error, {}) : false;
      const { tile, step, node } = f;
      // Each node entry carries the weight the engine gives the node now (0 once it does not run).
      if (finite(data.weight_s) != null) node.weight = data.weight_s;
      // As the engine's Job._handle: a started node runs unless it ended with a result; a progress
      // moves its fraction; a done keeps what a first pass built when a second one finds it.
      if (event === "started") {
        if (node.status === "done" || node.status === "hit") return false;
        node.status = "running";
        node.fraction = 0;
        node.startedMs = nowMs;
        if (tile.status === "pending" || tile.status == null) tile.status = "running";
        if (job.status === "pending" || job.status === "queued") job.status = "running";
      } else if (event === "progress") {
        if (typeof data.fraction === "number") node.fraction = clamp01(data.fraction);
        if (typeof data.message === "string" && data.message && node.status === "running") {
          step.message = data.message;
          step.messageNode = f.nodeId;
        }
      } else if (event === "done") {
        if (!(data.hit && node.status === "done")) {
          node.status = data.hit ? "hit" : "done";
          node.hit = Boolean(data.hit);
          if (typeof data.wall_s === "number") node.wall_s = data.wall_s;
        }
        node.fraction = 1;
      } else {
        const err = data.error && typeof data.error === "object" ? data.error : {};
        const skipped = data.skipped === true || Boolean(data.cause || err.cause);
        node.status = skipped ? "skipped" : err.code === "SYS_CANCELLED" ? "cancelled" : "failed";
        if (typeof data.wall_s === "number") node.wall_s = data.wall_s;
        if (node.status === "failed") {
          tile.status = "failed";
          addJobError(job, err, { tile: tile.tile, step: f.stepName, node: f.nodeId });
        }
      }
      // The line of a node that ended says nothing of the step any more (no download rate of an OSM
      // download that is over while the elevation of the same step runs).
      if (event !== "started" && event !== "progress" && step.messageNode === f.nodeId) {
        step.message = "";
        step.messageNode = null;
      }
      refreshStep(step, nowMs);
      return true;
    }
    case "stats": {
      // The engine sends {"event": "stats", "stats": {...}}; the P2b mock sent the numbers flat.
      const stats = { ...(data.stats && typeof data.stats === "object" ? data.stats : data) };
      delete stats.seq;
      delete stats.ts;
      delete stats.event;
      job.stats = stats;
      job.statsAt = nowMs;
      // The engine sends stats once a job runs: a job that waited in the queue has started.
      if (job.status === "queued" && finite(stats.elapsed_s) > 0) job.status = "running";
      return true;
    }
    case "finished":
      if (typeof data.status === "string") job.status = data.status;
      if (data.report && typeof data.report === "object") job.report = data.report;
      if (Array.isArray(data.decisions)) job.decisions = data.decisions;
      if (data.error && typeof data.error === "object") addJobError(job, data.error, {});
      for (const tile of job.tiles || []) {
        if (tile.status === "running") tile.status = job.status === "done" ? "done" : job.status;
      }
      return true;
    default:
      return false;
  }
}

/**
 * Whole-job progress, 0 to 1: the engine's `stats.progress` (every tile and step, weighted, never
 * decreasing). An older engine sends none: then the steps' fractions, each weighing its node count
 * (a step without nodes one; the install step of a build that does not install nothing).
 */
export function jobProgress(job) {
  if (!job) return 0;
  const p = finite(job.stats?.progress);
  if (p != null) return clamp01(p);
  if (job.status === "done") return 1;
  let weights = 0;
  let sum = 0;
  for (const tile of job.tiles || []) {
    for (const s of STEPS) {
      const step = tile.steps?.[s];
      if (!step) continue;
      const n = Object.keys(step.nodes || {}).length;
      if (!n && step.status === "skipped") continue;
      const w = Math.max(1, n);
      weights += w;
      sum += w * (NODE_FINISHED.has(step.status) ? 1 : clamp01(step.fraction));
    }
  }
  return weights ? sum / weights : 0;
}

/**
 * Seconds since the job started. While it runs: the engine's `stats.elapsed_s` plus the time since
 * those stats arrived. It counts the whole job when the stats carry `progress` or `phase`; an older
 * engine restarted it at each phase, so the clock since `started_at` is used instead. Once the job
 * ended: `finished_at - started_at`, else the report's or the stats' figure.
 */
export function jobElapsed(job, nowMs = Date.now()) {
  if (!job) return null;
  const st = job.stats && typeof job.stats === "object" ? job.stats : {};
  const wholeJob = "progress" in st || "phase" in st;
  const started = finite(job.started_at);
  if (!jobActive(job)) {
    const finished = finite(job.finished_at);
    if (started != null && finished != null) return Math.max(0, finished - started);
    return finite(job.report?.elapsed_s) ?? finite(st.elapsed_s);
  }
  const elapsed = finite(st.elapsed_s);
  if (wholeJob && elapsed != null) {
    const since = finite(job.statsAt) != null ? Math.max(0, (nowMs - job.statsAt) / 1000) : 0;
    return elapsed + since;
  }
  if (started != null) return Math.max(0, nowMs / 1000 - started);
  return elapsed;
}

/** [low, high] seconds left for the whole job, or [null, null] while the engine does not know. */
/** The running nodes the engine says are past their time (`stats.overdue`, api/progress.py
 * `overdue`): well beyond their expected seconds and not advancing. */
export function overdueNodes(stats) {
  return new Set(stats && Array.isArray(stats.overdue) ? stats.overdue.filter((x) => typeof x === "string") : []);
}

/** What the header says is left: "longer than expected" while a step is past its time, rather
 * than a range already gone by (a tile's terrain step sat at 3 % for twelve minutes under
 * "1 min 30 s left", a user, 2026-10-18); else the range, or that it is not known yet. */
export function etaWords(stats) {
  if (overdueNodes(stats).size) return t("works.eta_longer");
  const [lo, hi] = etaRange(stats);
  return lo == null ? t("works.eta_unknown") : fmtRange(lo, hi);
}

export function etaRange(stats) {
  if (!stats || typeof stats !== "object") return [null, null];
  const lo = finite(stats.eta_low_s);
  const hi = finite(stats.eta_high_s);
  if (lo != null || hi != null) return [lo ?? hi, hi ?? lo];
  const eta = finite(stats.eta_s);
  return eta == null ? [null, null] : [eta * 0.8, eta * 1.5];
}

/** Tiles whose map data (their `osm` node) is downloaded before the build: every tile with such a
 * node that is not a hit. */
export function dataPhaseTiles(job) {
  let n = 0;
  for (const tile of job?.tiles || []) {
    const nodes = Object.values(tile.steps || {}).flatMap((step) => Object.values(step?.nodes || {}));
    if (nodes.some((node) => node.role === "osm" && node.status !== "hit")) n += 1;
  }
  return n;
}

/** What the log view does to show `log` when it shows `shown` (the same line objects): drop `drop`
 * lines at the top (the log keeps its last lines only), then append `add`. */
export function logDelta(shown, log) {
  const last = shown.length ? shown[shown.length - 1] : null;
  const i = last == null ? -1 : log.lastIndexOf(last);
  if (i === -1) return { drop: shown.length, add: log.slice() };
  return { drop: Math.max(0, shown.length - (i + 1)), add: log.slice(i + 1) };
}

/**
 * The size and the X-Plane count of a finished job's report, each tile once: the report's tile
 * when it says (`pack_bytes`, `installed`), else the job's `pack` decision for that tile. The engine
 * gives both for the same tiles, and adding them counted every installed tile twice.
 */
export function reportTotals(job) {
  const rep = job?.report && typeof job.report === "object" ? job.report : {};
  const reportTiles = Array.isArray(rep.tiles) ? rep.tiles.filter((x) => x && typeof x === "object") : [];
  const packs = new Map();
  const pack = (name) => {
    if (!packs.has(name)) packs.set(name, { bytes: null, installed: null });
    return packs.get(name);
  };
  for (const tile of reportTiles) {
    const p = pack(String(tile.tile ?? tile.pack_dir ?? ""));
    if (finite(tile.pack_bytes) != null) p.bytes = tile.pack_bytes;
    if (typeof tile.installed === "boolean") p.installed = tile.installed;
  }
  for (const d of Array.isArray(job?.decisions) ? job.decisions : []) {
    if (!d || d.kind !== "pack") continue;
    const p = pack(String(d.tile ?? d.path ?? ""));
    if (p.bytes == null && finite(d.bytes) != null) p.bytes = d.bytes;
    if (p.installed == null && typeof d.installed === "boolean") p.installed = d.installed;
  }
  let bytes = null;
  let installed = 0;
  for (const p of packs.values()) {
    if (p.bytes != null) bytes = (bytes || 0) + p.bytes;
    if (p.installed) installed += 1;
  }
  return { tiles: reportTiles.length || (job?.tiles || []).length, installed, bytes };
}

/**
 * Counts of the report's Decisions list by code. A tile's textures decision gives its texture
 * counts, missing ones included; a decision with a code (`degraded`) counts that code for its tile.
 * An error adds its code only for a tile no decision counted it for (the textures decision already
 * counts the textures a TEX_MISSING error is about: both made "Missing textures" count twice).
 */
export function decisionCounts(job) {
  const counts = new Map();
  const add = (code, n) => {
    if (finite(n) != null) counts.set(code, (counts.get(code) || 0) + n);
  };
  const counted = new Set();
  const key = (tile, code) => `${tile ?? ""}|${code}`;
  for (const d of Array.isArray(job?.decisions) ? job.decisions : []) {
    if (!d || typeof d !== "object") continue;
    if (d.kind === "textures") {
      add("textures_total", d.total);
      add("textures_built", d.built);
      add("textures_hits", d.hits);
      add("IMG_TILE_PARENT_FALLBACK", d.parent_fallback);
      add("IMG_TILE_PLACEHOLDER", d.placeholders);
      add("TEX_MISSING", d.missing);
      // Listed only when a transient failure sent chunks to the second pass (textures.py).
      if (finite(d.second_pass) && d.second_pass > 0) {
        add("textures_second_pass", d.second_pass);
        add("textures_recovered", d.recovered ?? 0);
      }
      for (const code of ["IMG_TILE_PARENT_FALLBACK", "IMG_TILE_PLACEHOLDER", "TEX_MISSING"]) counted.add(key(d.tile, code));
    } else if (d.code && d.kind !== "pack") {
      add(d.code, d.count ?? 1);
      counted.add(key(d.tile, d.code));
    }
  }
  for (const e of Array.isArray(job?.errors) ? job.errors : []) {
    if (!e || !e.code || counted.has(key(e.tile, e.code))) continue;
    add(e.code, e.code === "TEX_MISSING" ? finite(e.context?.count) ?? e.count ?? 1 : e.count ?? 1);
  }
  return counts;
}

// ------------------------------------------------------------------ SSE

/** The journal entries the page applies, by SSE event name. */
const JOB_EVENTS = ["started", "progress", "done", "failed", "stats", "log", "finished"];

function subscribe(jobId, handlers) {
  if (MOCK) return mockSubscribe(jobId, handlers);
  const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
  for (const [name, fn] of Object.entries(handlers)) {
    es.addEventListener(name, (ev) => {
      let data = null;
      try {
        data = ev.data ? JSON.parse(ev.data) : {};
      } catch (_e) {
        data = { message: ev.data };
      }
      fn(data);
    });
  }
  return Promise.resolve(es);
}

/** Replay the journal of a finished job to show its log (the stream ends by itself then). */
async function loadJournalLog(jobId) {
  if (MOCK) return;
  try {
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/events`, {
      headers: { Accept: "text/event-stream" },
    });
    if (!res.ok) return;
    const text = await res.text();
    const job = state.job;
    if (state.jobId !== jobId || !job) return;
    const lines = [];
    let logSeq = null;
    for (const block of text.split("\n\n")) {
      let name = null;
      let payload = null;
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) name = line.slice(6).trim();
        else if (line.startsWith("data:")) payload = line.slice(5).trim();
      }
      if (name !== "log" || !payload) continue;
      try {
        const d = JSON.parse(payload);
        lines.push(logEntry(job, d));
        if (typeof d.seq === "number") logSeq = d.seq;
      } catch (_e) {
        // a truncated journal line: skip it
      }
    }
    if (lines.length) {
      job.log = lines.slice(-LOG_MAX);
      job.logSeq = logSeq;
      scheduleRenderJob();
    }
  } catch (_e) {
    // the journal may have been swept; the rest of the job still shows
  }
}

/** The watch under way: a later watchJob() replaces it, and the answers of the former are dropped. */
let watchToken = null;

async function watchJob(jobId) {
  if (state.source) {
    state.source.close();
    state.source = null;
  }
  const token = {};
  watchToken = token;
  state.jobId = jobId;
  state.job = null;
  renderJobList(); // the list marks the job shown: it was drawn before state.jobId changed
  let job;
  try {
    job = normalizeJob(await api("GET", `/api/jobs/${encodeURIComponent(jobId)}`));
  } catch (err) {
    if (watchToken === token) {
      toast(errorMessage(err), "fail");
      renderJob();
    }
    return;
  }
  if (watchToken !== token) return;
  state.job = job;
  renderJob();
  if (!jobActive(job)) {
    await loadJournalLog(jobId);
    return;
  }

  // The engine's state wins: read again after a node ends. One read at a time; the entries that
  // arrive meanwhile are applied again to its answer (those it already reflects change nothing).
  let pending = null;
  let again = false;
  const refresh = async () => {
    if (pending) {
      again = true;
      return;
    }
    pending = [];
    try {
      const fresh = normalizeJob(await api("GET", `/api/jobs/${encodeURIComponent(jobId)}`));
      if (watchToken === token && state.job) {
        fresh.log = state.job.log;
        fresh.logSeq = state.job.logSeq;
        for (const entry of pending) if (entry.event !== "log") applyEvent(fresh, entry.event, entry.data);
        keepLive(fresh, state.job);
        const statusChanged = fresh.status !== state.job.status;
        state.job = fresh;
        scheduleRenderJob();
        if (statusChanged) refreshJobList();
      }
    } catch (_e) {
      // keep the local state
    }
    pending = null;
    if (again && watchToken === token) {
      again = false;
      refresh();
    }
  };
  const handler = (event) => (data) => {
    if (watchToken !== token || !state.job) return;
    if (pending) pending.push({ event, data });
    const before = state.job.status;
    const changed = applyEvent(state.job, event, data);
    if (changed) scheduleRenderJob();
    // A job that waited in the queue started: the list, the build's bar and the map follow.
    if (event !== "finished" && state.job.status !== before) refreshJobList();
    if (event === "finished") {
      // Closed even when a read of the job already had it: the stream ends after `finished`, and an
      // EventSource left open would reconnect every two seconds.
      if (state.source) {
        state.source.close();
        state.source = null;
      }
      refresh();
      refreshJobList();
      loadLibrary(); // the tiles built are in the Library, and green on the map once installed
      loadStatus(); // and the status bar's sizes of the store and of the downloaded images
    } else if (changed && (event === "done" || event === "failed")) {
      refresh();
      // a tile just went into X-Plane: the map's green follows the build, tile by tile
      if (event === "done" && data?.role === "install") loadLibrarySoon();
    }
  };
  const source = await subscribe(jobId, Object.fromEntries(JOB_EVENTS.map((name) => [name, handler(name)])));
  if (watchToken !== token || !jobActive(state.job)) {
    source.close();
    return;
  }
  state.source = source;
}

// ------------------------------------------------------------------ navigation

const SCREENS = ["plan", "works", "library", "disk", "settings"];

/**
 * A table wider than its box scrolls sideways (`.table-wrap`). Where the scrollbar takes room (a
 * mouse, macOS set to always show it, Windows), WebKit added it after placing what follows the
 * table, which then overlapped the table until the page moved (a user, 2026-09-22). A table that
 * is wider keeps its scrollbar from the start (`.table-wrap.is-wide`), and what follows is placed
 * again under it. Asked when a screen, the Plan's estimate or the Library is drawn, and when the
 * window's size changes; a hidden table measures nothing and loses the mark.
 */
function markWideTables() {
  for (const wrap of document.querySelectorAll(".table-wrap")) {
    wrap.classList.toggle("is-wide", wrap.scrollWidth > wrap.clientWidth + 1);
  }
}

/**
 * Where each screen was left. The window scrolls, not the screens, so a screen opened where the
 * last one was left, which showed only once a screen had been scrolled two or three times (a user,
 * 2026-10-07): each screen keeps its own place, as tabs do, written down as it is left and given
 * back as it shows again.
 */
const screenScroll = new Map();

function showScreen(name, arg) {
  if (!SCREENS.includes(name)) name = "plan";
  // read while the screen left still shows: hidden, a shorter page would have scrolled it up
  const left = state.screen;
  if (left !== name) screenScroll.set(left, window.scrollY);
  state.screen = name;
  hideStepTip(); // the steps' tooltip belongs to Works
  closeFoot();
  for (const s of SCREENS) $(`screen-${s}`).hidden = s !== name;
  measureMapTop(); // the map can only be measured once its screen is shown
  findForget(); // an open Find looks in the screen now shown, not the one left behind
  for (const btn of $("nav").querySelectorAll(".nav-btn")) {
    if (btn.dataset.screen === name) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  }
  const hash = (arg ? `#${name}/${arg}` : `#${name}`) + HASH_OPTIONS;
  if (location.hash !== hash) history.replaceState(null, "", hash);
  tellFrame?.(); // the app's frame shows this page's screens as its tabs (embed.js)
  if (name === "works") loadWorks(arg);
  else followBuildUnderWay();
  if (name === "library") {
    loadLibrary();
    findInWorkshop().then((changed) => changed && loadLibrary());
    refreshJobList(); // its buttons wait for the builds under way or waiting
  }
  if (name === "disk") loadDisk();
  if (name === "settings") {
    renderSettings();
    followLive().catch(() => {}); // a save says what is wrong
  }
  if (name === "plan") {
    loadPatches();
    renderPlanSettings();
    if (state.tiles.length) planChanged(); // the free disk space may have changed meanwhile
    if (state.libraryKnown) planMap?.show(); // else boot shows it when the library answers
  }
  markWideTables(); // the screen's tables measured now that it shows
  // Opened on the build just started, Works shows it from its top: at Works' old place its head
  // was above the window (the fourth campaign, 2026-10-06).
  if (left !== name) window.scrollTo(0, arg ? 0 : screenScroll.get(name) || 0);
}

function routeFromHash() {
  // options may be written after the route (`#plan?mock=1`): they are read elsewhere, not here
  const route = location.hash.split("?")[0];
  const m = route.match(/^#(\w+)(?:\/(.+))?$/);
  showScreen(m ? m[1] : "plan", m ? m[2] : undefined);
}

// ------------------------------------------------------------------ status bar

/** The engine API this page needs (orthostudio.api.app.API_LEVEL); a test keeps the two equal. */
const PAGE_API_LEVEL = 61;

async function loadStatus() {
  try {
    state.status = await api("GET", "/api/status");
    state.engineError = null;
  } catch (err) {
    // The engine answered, but not with a status: every screen then stays as empty as it was
    // drawn, and the only sign used to be a line at the foot of the page. A user on Windows saw
    // greyed fields and nothing else, and could not know what to look at (flusi.info, 2026-09-20).
    $("status-xplane").textContent = errorMessage(err);
    state.engineError = errorMessage(err);
    renderEngineBanner();
    return;
  }
  // Paths are shown with "~" for what lies under it (i18n.js homely).
  setUserHome(state.status?.user_home);
  state.engineOutdated = (Number(state.status?.api_level) || 1) < PAGE_API_LEVEL;
  renderEngineBanner();
  renderStatus();
  loadSizes(); // not awaited: measuring the disk must hold nothing back
}

/** GET /api/engine at boot: the top bar's version and Quit, and whether the engine is older than
 * the page, before the status comes (the status says it all again). */
function renderEngine(e) {
  if (!e || state.status) return; // the status came first: it has said it
  renderVersion(e.version);
  $("quit-btn").hidden = !e.can_quit;
  state.engineOutdated = (Number(e.api_level) || 1) < PAGE_API_LEVEL;
  renderEngineBanner();
}

/** The sizes of the status bar, asked whenever the status is: after a build or a library action
 * they change too. Measured apart, since on Windows it can take long (a user, 2026-09-22). */
async function loadSizes() {
  if (state.engineOutdated) return; // an engine before API level 20 has no /api/sizes
  try {
    state.sizes = await api("GET", "/api/sizes");
  } catch (_err) {
    return; // the status bar keeps what it showed: the sizes are a hint, never an error
  }
  renderDiskSizes(); // that line alone: the rest of the bar, the checks' open fold, stays
}

/** The status bar's sizes of the store and of the downloaded images: "…" until measured. */
function renderDiskSizes() {
  const sizes = state.sizes;
  $("status-store").textContent = `${t("status.store")}: ${sizes ? fmtBytes(cacheBytes(sizes)) : "…"} · ${t("status.chunks")}: ${sizes ? fmtBytes(sizes.chunks_bytes) : "…"}`;
}

/**
 * The store's bytes the tiles do not count already: its files that are a tile's own too, one file
 * under two names, count once, in the tiles' sizes (`shared_bytes`). The store's size counted them
 * again, and so does a file manager: a user saw the store folder about twice the size of his tiles
 * and asked whether its images could be deleted (2026-10-22), and the owner's figures read 91 GB
 * for a store adding 40 GB to 62 GB of tiles. An engine older than the page sends no
 * `shared_bytes`: the store's size, as before.
 */
export function cacheBytes(d) {
  return Math.max(0, (Number(d?.store_bytes) || 0) - (Number(d?.shared_bytes) || 0));
}

/** An engine older than the page (started before an update) cannot answer the new routes, and an
 * engine that answers with an error leaves every screen empty: say which it is and what to do,
 * instead of letting "Not Found" and greyed fields speak. */
const WINDOW_NOTE_KEY = "osxp.windowNoteDone";

/** A system that could hold a window of its own, and lacks what draws one, opens the browser
 * instead. The doctor's `window` check says so at the foot of the page, behind a fold nobody
 * opens (a user asked, 2026-09-20): this says it once, at the top, in the reader's own words,
 * with the one line to run or to read beside it. Put away, it stays away. */
function renderWindowNote() {
  const checks = Array.isArray(state.status?.doctor) ? state.status.doctor : [];
  const check = checks.find((c) => c && c.name === "window");
  const install = check?.details?.browser_only ? check.details.install || "" : "";
  // a WebView2 too old to start the window is not a missing one: the page says which it is, since
  // Microsoft's installer then answers "already installed" unless run as administrator
  const old = check?.details?.webview2_found || "";
  const done = pageKept(WINDOW_NOTE_KEY) === "1";
  if (!install || done) {
    $("window-note")?.remove();
    return;
  }
  if ($("window-note")) return;
  const note = h("p", { id: "window-note", class: "window-note" });
  const away = () => {
    pageKeep(WINDOW_NOTE_KEY, "1");
    note.remove();
  };
  note.append(
    old
      ? t("app.window_webview2_old", { found: old, needed: check.details.webview2_needed || "" })
      : t("app.window_browser_only"),
    " ",
    h("code", null, install),
    " ",
    // put away, it must still be findable: the doctor's window check keeps the whole sentence,
    // and nothing said where (a user asked, 2026-09-20)
    t("app.window_browser_only_again"),
    " ",
    h("button", { class: "btn", onclick: away }, t("app.window_browser_only_ok")),
  );
  $("main").prepend(note);
}

let updateBanner = null; // the new version's banner (update.js)

/**
 * A newer version, said once at the top of the page (update.js, the same on Live's page). The
 * engine decides when to ask GitHub, and never asks by itself when Settings turn it off
 * (orthostudio/update.py).
 */
function loadUpdate() {
  updateBanner ??= bindUpdate({
    request: api,
    place: $("main"),
    resized: measureMapTop, // it sits above the map and pushes it down
    failed: (err) => toast(errorMessage(err), "fail"),
    gone: () => !$("stopped").hidden,
    changed: () => {
      renderVersion();
      tellFrame?.(); // the app's frame shows the version instead of this page's bar
    },
  });
  return updateBanner.load();
}

let ownVersion = ""; // the running version, as the top bar shows it

/** Draw the version beside the app's name (version.js). */
function renderVersion(version) {
  if (version !== undefined) ownVersion = version ? `v${version}` : "";
  drawVersion(ownVersion, updateBanner?.version());
}

/** The checks the doctor failed, by name. Something OrthoStudio XP needs is not working, and a
 * red pill at the foot of the page was the only sign: Triangle4XP missing makes every build
 * impossible, and nothing said so where the user was looking (a user asked, 2026-09-20). */
function failedChecks() {
  const checks = Array.isArray(state.status?.doctor) ? state.status.doctor : [];
  return checks.filter((c) => c && c.status === "fail");
}

/** What a failed check means, in the page's language, for the yellow banner: the checks' names
 * are the program's own, in English, and the banner said "… is not working: disk." on a French
 * page whose data folder's disk was unplugged (a campaign, 2026-10-25). A check this page does
 * not know keeps its name in the sentence it had. */
function checkSentence(check) {
  const d = check.details || {};
  switch (check.name) {
    case "disk":
      return d.exists === false
        ? t("check.disk_missing")
        : t("check.disk_full", { free: fmtFreeBytes((Number(d.free_gb) || 0) * 1e9) });
    case "store":
      return t("check.store");
    case "triangle4xp":
      return t("check.triangle4xp");
    case "levels":
      return t("check.levels");
    case "encoder":
      return t("check.encoder");
    case "http_client":
      return t("check.http_client");
    case "python":
      return t("check.python");
    case "junctions":
      return t("check.junctions");
    case "bing":
      return t("check.bing");
    case "map_data":
      return t("check.map_data");
    case "map_library":
      return t("check.map_library");
    default:
      return t("app.checks_failed", { list: check.name });
  }
}

/** Open the checks at the foot and bring them into view: what failed says there what it is. */
function showChecks() {
  const details = $("status-doctor")?.querySelector("details");
  if (!details) return;
  details.open = true;
  details.scrollIntoView({ block: "nearest" });
}

function renderEngineBanner() {
  const unread = state.status?.settings_problems || [];
  const failed = failedChecks();
  const words = state.engineOutdated
    ? t("app.engine_outdated")
    : state.engineError
      ? t("app.engine_error", { reason: state.engineError })
      : unread.length
        ? t("app.settings_unread", { list: unread.join(" · ") })
        : failed.length
          ? failed.map(checkSentence).join(" ")
          : null;
  let banner = $("engine-outdated");
  if (!words) {
    banner?.remove();
    renderWindowNote();
    measureMapTop();
    return;
  }
  if (!banner) {
    banner = h("p", { id: "engine-outdated", class: "engine-outdated", role: "alert" });
    $("main").prepend(banner);
  }
  clear(banner).append(words);
  if (!state.engineOutdated && !state.engineError && unread.length) {
    banner.append(
      " ",
      h("button", { class: "btn", onclick: () => showScreen("settings") }, t("app.settings_unread_open")),
    );
  }
  if (state.engineError && !state.engineOutdated) {
    banner.append(
      " ",
      h("button", { class: "btn", onclick: () => location.reload() }, t("app.engine_error_reload")),
    );
  }
  if (!state.engineOutdated && !state.engineError && !unread.length && failed.length) {
    banner.append(
      " ",
      h("button", { class: "btn", onclick: showChecks }, t("app.checks_failed_show")),
    );
  }
  measureMapTop(); // the banner sits above the map and pushes it down
}

function renderStatus() {
  const s = state.status;
  if (!s) return;
  renderVersion(s.version);
  const xp = clear($("status-xplane"));
  const x = s.xplane || {};
  xp.append(`${t("status.xplane")}: `);
  if (x.detected && x.path) {
    xp.append(h("span", { class: "mono", title: homely(x.path) }, shortPath(x.path)));
    if (x.running) xp.append(" ", pill(t("status.xplane_running"), "warn"));
  } else xp.append(pill(t("status.xplane_missing"), "fail"));
  renderPlanXplane();

  const opened = $("status-doctor").querySelector("details")?.open; // keep the list open when the page refreshes
  const doc = clear($("status-doctor"));
  const checks = Array.isArray(s.doctor) ? s.doctor : s.doctor?.checks || [];
  const n = { ok: 0, warn: 0, fail: 0 };
  for (const c of checks) if (c.status in n) n[c.status] += 1;
  const summary = h("summary", null, `${t("status.doctor")}: `, pill(t("status.doctor_ok", { ok: n.ok }), "ok"));
  if (n.warn) summary.append(" ", pill(t("status.doctor_warn", { warn: n.warn }), "warn"));
  if (n.fail) summary.append(" ", pill(t("status.doctor_fail", { fail: n.fail }), "fail"));
  const list = h("ul", null, checks.map((c) => h("li", null, pill(c.status, c.status === "ok" ? "ok" : c.status === "fail" ? "fail" : c.status === "warn" ? "warn" : "cancelled"), h("span", { class: "name" }, c.name), h("span", null, c.summary || ""))));
  doc.append(h("details", { open: opened }, summary, h("div", { class: "popover" }, list)));

  $("quit-btn").hidden = !s.can_quit;
  renderDiskSizes();
  $("status-library").textContent = t("status.library", { n: fmtInt(s.library_count ?? 0) });
  // Where the tiles and the downloads go: OrthoStudio XP's folder, or the data folder chosen in
  // Settings, whose disk may not be plugged in.
  const place = clear($("status-home"));
  const data = s.data_dir;
  const where = homely(data?.chosen && data.path ? data.path : s.home || "");
  place.append(where);
  place.title = data?.chosen ? t("status.data_dir", { path: where }) : "";
  if (data?.present === false) place.append(" ", pill(t("status.data_missing"), "fail"));
  // And a button that shows it in the Finder: `.orthostudio` starts with a dot, which hides it
  // there, and a user looked for his tiles in vain (2026-09-22).
  const shown = dataFolderShown(s);
  if (shown) {
    const label = revealLabel(s.platform);
    place.append(h("button", { type: "button", class: "btn btn-icon reveal-btn status-reveal", title: label, "aria-label": label, onclick: () => revealPath(shown) }, icon("folder")));
  }
}

// ------------------------------------------------------------------ the file manager, quitting

/** "Show in Finder", "Show in File Explorer", "Open the folder": the platform the engine runs on. */
export function revealLabel(platform) {
  if (platform === "mac") return t("reveal.mac");
  if (platform === "win") return t("reveal.win");
  return t("reveal.lin");
}

/** Show a folder (or a file) of OrthoStudio XP, of X-Plane or of a tile in the file manager. */
async function revealPath(path) {
  if (!path) return;
  try {
    await api("POST", "/api/reveal", { path });
  } catch (err) {
    toast(errorMessage(err), "fail");
  }
}

function confirmQuit(active, queued = 0) {
  const dialog = $("quit-confirm");
  if (dialog.open) return Promise.resolve(false);
  const lines = [t("quit.text")];
  if (active) lines.push(t("quit.running"));
  if (queued > 0) lines.push(t("quit.queued", { n: queued }));
  clear($("quit-confirm-text")).append(...lines.map((line) => h("p", null, line)));
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "quit"), { once: true });
    dialog.showModal();
  });
}

/**
 * What another part of the app asks before a build starts (`window.osxpBeforeBuild`: functions
 * that answer the words of a question in the page's language, or nothing), each in turn in the
 * page's modal <dialog>, the build going on only on yes. A question, never a refusal: the pilot
 * may build all the same.
 */
async function askedBeforeBuild() {
  const asks = (typeof window !== "undefined" && window.osxpBeforeBuild) || [];
  for (const ask of asks) {
    let text = null;
    try {
      text = await ask(language());
    } catch (_e) {
      text = null; // a question that cannot be put is not asked
    }
    if (text && !(await confirmBeforeBuild(text))) return false;
  }
  return true;
}

function confirmBeforeBuild(text) {
  const dialog = $("build-question");
  if (dialog.open) return Promise.resolve(false);
  clear($("build-question-text")).append(h("p", null, text));
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "build"), { once: true });
    dialog.showModal();
  });
}

/** "Quit": asks (saying that a running build stops), then stops the engine and says so. */
async function quitOsxp() {
  let active = state.status?.active_job || null;
  let queued = 0;
  try {
    active = (await api("GET", "/api/status"))?.active_job || null;
    state.jobs = await api("GET", "/api/jobs");
    queued = state.jobs.filter((j) => j.status === "queued").length;
  } catch (_e) {
    // the engine may already be gone: the question stays the same
  }
  if (!(await confirmQuit(active, queued))) return;
  try {
    await api("POST", "/api/quit", { force: Boolean(active) });
  } catch (err) {
    toast(errorMessage(err), "fail");
    return;
  }
  clearInterval(jobsTimer);
  $("stopped").hidden = false;
}

// ------------------------------------------------------------------ presence

/** The app started from its icon stops a while after its last page closed, unless a build runs or
 * waits (orthostudio/api/presence.py): nothing shows it once the page is gone, and a user on
 * Windows had to end it in the Task Manager (2026-09-17). An open page says so every 30 s, and at
 * once when it shows again; a background tab's timers slow down to about once a minute, which the
 * engine allows for. */
const PRESENCE_MS = 30000;
const PRESENCE_RETRY_MS = 3000;
let presenceTimer = 0;

async function sayPresent(retry = true) {
  if (MOCK || !$("stopped").hidden) return;
  try {
    await api("POST", "/api/presence", {});
  } catch (err) {
    if (err instanceof ApiError) return; // it answered: an older engine's 404 is the banner's business
    // no answer: the engine may have stopped while the page could not speak (a tab put to sleep
    // in the background); asked once more before saying so
    if (retry) setTimeout(() => sayPresent(false), PRESENCE_RETRY_MS);
    else showEngineGone();
  }
}

/** The engine no longer answers: the page says it stopped, as after "Quit", and how to start it. */
function showEngineGone() {
  clearInterval(jobsTimer);
  clearInterval(presenceTimer);
  const text = $("stopped").querySelector("p");
  // gone to install a new version, which comes back by itself (orthostudio/self_update.py): the
  // last state the page saw may be "starting", because Windows' installer closes the app itself
  const installing = Boolean(updateBanner?.installing());
  text.dataset.i18n = installing ? "app.update_reopens" : "quit.gone_text";
  text.textContent = installing ? t("app.update_reopens") : t("quit.gone_text");
  $("stopped").hidden = false;
}

function startPresence() {
  if (MOCK) return;
  sayPresent();
  clearInterval(presenceTimer);
  presenceTimer = setInterval(() => sayPresent(), PRESENCE_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") sayPresent();
  });
}

// ------------------------------------------------------------------ Plan: tiles

function tileLat(name) {
  const m = name.match(/^([+-]\d{2})([+-]\d{3})$/);
  return m ? Number(m[1]) : 0;
}

/** Add tiles to the selection; returns those left out because they are in a build, under way or
 * waiting (a user asked that such a tile cannot be chosen again: it would be built twice). */
/**
 * Run `fn` and leave `el` where it was on the screen.
 *
 * The squares chosen sit at the top of step 1, so choosing more pushes everything under them down.
 * Chrome puts the scroll back by itself (scroll anchoring); WebKit, which the app's own window
 * uses, does not, and the page looked as if it had scrolled up under the button just pressed (a
 * user, 2026-09-22).
 */
function keepInPlace(el, fn) {
  const top = el?.getBoundingClientRect?.().top;
  const result = fn();
  if (!el || !Number.isFinite(top)) return result;
  const moved = el.getBoundingClientRect().top - top;
  if (Math.abs(moved) > 1) window.scrollBy(0, moved);
  return result;
}

let sweepBefore = null;
let sweepHand = null;
let sweepPlan = null;
let sweepRemoves = false;

/** A sweep on the map (`map.js`): the squares chosen before it, then those of its rectangle, in
 * one render. Started on a square already chosen, it takes the rectangle's out instead (a user,
 * 2026-09-22); the rectangle followed back takes back what it did, either way. What the pilot's
 * hand chose and what it took out of the flight plan are kept as they were at its start, since
 * each of its steps is measured from there. */
function sweepStart(remove = false) {
  sweepBefore = [...state.tiles];
  sweepHand = new Set(state.byHand);
  sweepPlan = state.flightPlan;
  sweepRemoves = Boolean(remove);
}

/** The squares of the rectangle now; `true` when it holds more than one build takes. */
function sweepTo(names) {
  if (sweepBefore === null) return false;
  const inside = new Set(names);
  let capped = false;
  let wanted;
  if (sweepRemoves) {
    wanted = sweepBefore.filter((name) => !inside.has(name));
  } else {
    const building = tilesInBuilds(activeJobs());
    wanted = [...sweepBefore];
    const seen = new Set(wanted);
    for (const name of names) {
      if (seen.has(name) || building.has(name)) continue;
      if (wanted.length >= MAX_BUILD_TILES) {
        capped = true;
        break;
      }
      seen.add(name);
      wanted.push(name);
    }
  }
  const same = wanted.length === state.tiles.length && wanted.every((n, i) => n === state.tiles[i]);
  if (!same) {
    state.tiles = wanted;
    // from the sweep's start, not from its last step: measured step by step, a square of the
    // route the rectangle took out then left again came back as the pilot's own, at step 1's
    // level and out of the plan (review of 2026-09-26)
    state.byHand.clear();
    for (const name of sweepHand) state.byHand.add(name);
    const fp = state.flightPlan;
    if (fp && fp.plan === sweepPlan?.plan && fp.excluded !== sweepPlan.excluded) {
      setFlightPlanState({ ...fp, excluded: sweepPlan.excluded });
    }
    handChanged(sweepBefore, wanted);
    selectionChanged();
  }
  return capped;
}

/** How many squares the sweep took in, or took out. */
function sweepEnd() {
  const n = sweepBefore === null ? 0 : Math.abs(state.tiles.length - sweepBefore.length);
  sweepBefore = null;
  sweepHand = null;
  sweepPlan = null;
  return n;
}

/**
 * Add squares to the selection, up to what one build takes.
 *
 * The cap lived in the mouse sweep alone: a flight plan across a continent added its nine
 * hundred squares here, and the estimate then refused the whole selection, leaving the user to
 * take four hundred out by hand (found in review, 2026-09-23). Every way of adding squares goes
 * through this function, so the cap belongs here.
 */
function addTiles(names) {
  const building = tilesInBuilds(activeJobs());
  const skipped = [];
  let capped = 0;
  for (const n of names) {
    if (skipped.includes(n)) continue;
    // chosen again by hand, a square of the flight plan becomes the pilot's too: it keeps the
    // finer of the two levels, and deleting the plan leaves it chosen
    if (state.tiles.includes(n)) {
      state.byHand.add(n);
      continue;
    }
    if (building.has(n)) skipped.push(n);
    else if (state.tiles.length >= MAX_BUILD_TILES) capped += 1;
    else {
      state.tiles.push(n);
      state.byHand.add(n);
    }
  }
  selectionChanged();
  return { skipped, capped };
}

/** The selection changed: its chips, the levels, the flight plan's counts and the estimate. */
function selectionChanged() {
  renderTiles();
  renderZlOptions();
  planChanged();
}

/** What the pilot's own hand changed: the squares it added are the pilot's, and those it took out
 * leave the flight plan too, which would otherwise bring them back at the next visit. */
function handChanged(before, after) {
  const was = new Set(before);
  const now = new Set(after);
  for (const name of after) if (!was.has(name)) state.byHand.add(name);
  const gone = before.filter((name) => !now.has(name));
  for (const name of gone) state.byHand.delete(name);
  if (gone.length && state.flightPlan) setFlightPlanState(excluding(state.flightPlan, gone));
}

/** What `addTiles` left out, said under the estimate: squares already building, and the ones a
 * build has no room for. */
function sayTilesInBuild(left) {
  const skipped = left?.skipped || [];
  const capped = left?.capped || 0;
  if (capped) {
    showPlanError(t("plan.tiles_capped", { max: MAX_BUILD_TILES, n: capped }));
  } else if (skipped.length) {
    showPlanError(t("plan.tiles_in_build", { tiles: skipped.join(" ") }));
  }
}

function removeTile(name) {
  const before = state.tiles;
  state.tiles = state.tiles.filter((x) => x !== name);
  handChanged(before, state.tiles);
  selectionChanged();
}

/** Step 1's trash (user request, 2026-09-14): the whole selection at once, without asking, unlike
 * the zones' and the jobs' trash. Nothing on the disk changes: the tiles are only unselected, the
 * built ones stay installed, and the selection was not saved anyway. */
function clearTiles() {
  const n = state.tiles.length;
  if (!n) return;
  state.tiles = [];
  state.byHand.clear();
  forgetFlightPlan(); // nothing left of it to build: its line goes with its squares
  selectionChanged();
  $("tiles-panel").focus({ preventScroll: true }); // the trash is hidden now
  toast(t("plan.tiles_cleared", { n }));
}

/** A click on the map: the chips and the map show one selection. A tile in a build, under way or
 * waiting, is not chosen: a toast says why. */
function toggleTile(name) {
  if (state.tiles.includes(name)) removeTile(name);
  else if (tilesInBuilds(activeJobs()).has(name)) toast(t("plan.tile_in_build", { tile: name }));
  else if (addTiles([name]).capped) toast(t("plan.tiles_capped", { max: MAX_BUILD_TILES, n: 1 }));
}

function renderTiles() {
  const box = clear($("tile-chips"));
  // A chip says its level only while the squares differ: one flight plan, two levels (2026-09-22).
  const mixed = chosenLevels().length > 1;
  for (const name of state.tiles) {
    const label = mixed ? `${name} · ZL${tileZl(name)}` : name;
    box.append(
      h("span", { class: "chip", dataset: { tile: name } }, label, h("button", { type: "button", "aria-label": t("plan.remove_tile", { tile: name }), onclick: () => removeTile(name) }, "×")),
    );
  }
  $("tile-count").textContent = state.tiles.length ? t("plan.tile_count", { n: state.tiles.length }) : t("plan.tile_none");
  renderSourceOptions(); // the countries' sources that cover the tiles come first
  $("tiles-clear").hidden = !state.tiles.length;
  planMap?.tilesChanged();
  renderTilesBuilt();
  renderTilesPatched();
}

/** Tiles of the chosen squares whose details are unfolded, kept across the redraws. */
const tilesBuiltOpen = new Set();

/**
 * Under the chosen squares, those already built, and what a build now would change (a user asked
 * to see it where he decides to build again, 2026-09-21). Short by default, since several squares
 * are often chosen: one line per tile, and what it was built with folded under it. What a build
 * would change is never folded: it is the one part that asks something of the user, and it has to
 * be read before Build is pressed. Compared: the Plan's own two choices, the imagery source and the
 * detail level, and the square's colours; a build here never touches a tile Ortho4XP built, which
 * gets a tile of OrthoStudio XP's beside it.
 */
function renderTilesBuilt() {
  const box = $("tiles-built");
  if (!box) return;
  clear(box);
  const provider = $("provider-select")?.value;
  const named = (code) => {
    const p = state.providers.find((x) => x.code === code);
    return p ? sourceLabel(p) : code;
  };
  const warned = new Map(); // tile -> what a build would change, for its chip
  for (const name of state.tiles) {
    const rows = state.library.filter((r) => r.tile === name && (r.kind == null || r.kind === "ortho"));
    const e = rows.find((r) => r.installed) || rows[0];
    if (!e) continue;
    if (e.built_by !== "osxp") {
      box.append(h("p", { class: "help tiles-built-line" }, t("plan.built_tile_o4x", { tile: name })));
      continue;
    }
    const open = tilesBuiltOpen.has(name);
    // the very block the Library unfolds: the two places say the same thing, zones and colours
    // included (a user asked for them here too, 2026-09-21)
    const detail = h("div", { class: "tiles-built-detail", hidden: !open }, builtBlock(e));
    const chevron = h("span", { class: "built-chevron", "aria-hidden": "true" }, open ? "▾" : "▸");
    const toggle = h("button", { type: "button", class: "built-toggle", title: t("plan.built_details"), "aria-expanded": open ? "true" : "false" }, t("plan.built_tile", { tile: name }), " ", chevron);
    toggle.addEventListener("click", () => {
      const now = !tilesBuiltOpen.has(name);
      if (now) tilesBuiltOpen.add(name);
      else tilesBuiltOpen.delete(name);
      detail.hidden = !now;
      toggle.setAttribute("aria-expanded", now ? "true" : "false");
      chevron.textContent = now ? "▾" : "▸";
    });
    const changes = [];
    if (provider && e.provider && provider !== e.provider) changes.push(t("plan.built_instead", { now: named(provider), was: named(e.provider) }));
    const zl = tileZl(name);  // its own level, which a flight plan may have given it
    if (zl && e.zl && zl !== Number(e.zl)) changes.push(t("plan.built_instead", { now: `ZL${zl}`, was: `ZL${e.zl}` }));
    // the square's colours, against those the tile was built with: the Library's own test, so the
    // two say the same (a user moved a slider and was told nothing here, 2026-09-21)
    if (photoDiffers(e)) changes.push(t("plan.built_colours"));
    // a tile of another folder is built again there, outside this data folder: said, since a
    // test atelier's build replaced two tiles of another folder at other settings (a campaign,
    // 2026-10-24)
    const atelier = atelierFolders(state.status);  // null while the status is not known: not said then
    const folder = atelier ? tileFolder(e, atelier, state.status?.platform) : null;
    const elsewhere = Boolean(folder?.key) && folder.key !== "atelier";
    const changed = changes.join(t("plan.built_and"));
    const change = !changes.length ? null : elsewhere ? t("plan.built_change_where", { folder: folder.label, changes: changed }) : t("plan.built_change", { changes: changed });
    if (change) warned.set(name, change);
    box.append(
      h("div", { class: "tiles-built-item" },
        h("p", { class: "tiles-built-line" }, toggle),
        detail,
        change ? h("p", { class: "tiles-built-warn" }, h("span", null, change)) : null),
    );
  }
  // Its chip in the warning's colour, what it says on hover: the square a build would change is
  // found at a glance among the chosen ones (a user asked, 2026-09-22).
  for (const chip of $("tile-chips").querySelectorAll(".chip")) {
    const change = warned.get(chip.dataset.tile);
    chip.classList.toggle("is-warn", Boolean(change));
    if (change) chip.title = change;
    else chip.removeAttribute("title");
  }
}

/**
 * Under the chosen squares, those a build will read hand-made patches for, and which files (a
 * user took "Patches: none" in a report for his patch not being found, when it was for another
 * square, 2026-09-21). From GET /api/patches: read when the page opens, when the Plan shows (a
 * patch may have been dropped into the folder meanwhile) and after Settings are saved.
 */
function renderTilesPatched() {
  const box = $("tiles-patched");
  if (!box) return;
  clear(box);
  const found = state.patches?.tiles || {};
  for (const name of state.tiles) {
    const files = found[name];
    if (files?.length) box.append(h("p", { class: "help tiles-patched-line" }, t("plan.patched", { tile: name, files: files.join(", ") })));
  }
}

/** The patches of the saved folder, for the Plan. An engine older than the route says nothing. */
async function loadPatches() {
  try {
    state.patches = await api("GET", "/api/patches");
  } catch (_err) {
    state.patches = null;
  }
  renderTilesPatched();
}

/** The folder Settings last asked about (`null`: none yet), so a redraw asks only when it changes. */
let settingsPatchesDir = null;

/** The patches of the folder Settings shows, saved or not: listed again when the field changes. */
function loadSettingsPatches() {
  const dir = String(state.settingsDraft?.expert?.patches_dir ?? "").trim();
  if (dir === settingsPatchesDir) return;
  settingsPatchesDir = dir;
  api("GET", `/api/patches?dir=${encodeURIComponent(dir)}`).then(
    (found) => {
      if (settingsPatchesDir !== dir) return; // the field changed again meanwhile
      state.settingsPatches = found;
      if (state.screen === "settings") renderSettings();
    },
    () => {},
  );
}

/**
 * Read step 1's *Airport or tile* field. Return `names` for tile names, `at` for a latitude and a
 * longitude (with a decimal point or a comma), or `error` for a point off the globe or a tile name
 * mistyped. Return null for anything else, which may be an airport.
 */
export function placeTyped(text) {
  const point = /^\s*([+-]?\d+(?:[.,]\d+)?)\s*[\s,;]\s*([+-]?\d+(?:[.,]\d+)?)\s*$/.exec(text);
  if (point) {
    const [lat, lon] = point.slice(1).map((x) => Number(x.replace(",", ".")));
    if (Math.abs(lat) > 90 || Math.abs(lon) > 180) return { error: t("plan.latlon_invalid") };
    return { at: { lat, lon } };
  }
  const words = text.split(/[\s,;]+/).filter(Boolean);
  const others = words.filter((x) => !TILE_RE.test(x));
  if (words.length && !others.length) return { names: words };
  const mistyped = others.filter((x) => /^[+-]\d/.test(x)); // no airport code starts with a sign
  return mistyped.length ? { error: t("plan.place_unknown", { value: mistyped.join(" ") }) } : null;
}

/** Return the radius typed in a field, in kilometres, or `otherwise` if it holds no number. */
function radiusTyped(id, otherwise) {
  return Math.max(1, Math.min(300, Number($(id).value) || otherwise));
}

/** Every 1° cell intersecting the bounding box of the circle. */
export function tilesAround(lat, lon, radiusKm) {
  const dlat = radiusKm / 111.2;
  const dlon = radiusKm / (111.2 * Math.max(0.05, Math.cos((lat * Math.PI) / 180)));
  const out = [];
  for (let la = Math.floor(lat - dlat); la <= Math.floor(lat + dlat); la += 1) {
    for (let lo = Math.floor(lon - dlon); lo <= Math.floor(lon + dlon); lo += 1) {
      if (la < -90 || la > 89) continue;
      const wrapped = ((((lo + 180) % 360) + 360) % 360) - 180;
      out.push(tileName(la, wrapped));
    }
  }
  return out;
}

/** Step 3's error: `message`, a sentence of the page's own, or `err`, what the engine answered. */
/** Step 3's message line: `from` "estimate" for a refusal of the live estimate, which the next
 * estimate that succeeds takes away (the others stay until the user acts again). */
function showPlanError(message, err, from = null) {
  state.planError = message ? { message, from } : err ? { err, from } : null;
  renderPlanError();
}

/**
 * An engine error is a card, as in Works: the page's words for its code, the remedy, and a button
 * to Settings when the fix is there (a user on a computer without X-Plane read "Global Scenery is
 * not installed in <not detected>" and nothing on what to do). Anything else is a line.
 */
function renderPlanError() {
  const box = clear($("plan-error"));
  const shown = state.planError;
  box.hidden = !shown;
  if (!shown) return;
  const d = shown.err ? errorDetail(shown.err) : null;
  if (d && d.code) box.append(errorCard({ ...d, severity: d.severity || "blocking", action: uiAction(d) }));
  else box.append(h("p", { class: "error-inline" }, shown.message || errorMessage(shown.err)));
}

/** Codes whose fix is the X-Plane 12 folder: their Settings button goes straight to its field. */
const XPLANE_FOLDER_CODES = new Set(["XP_DIR_NOT_FOUND", "XP_GLOBAL_SCENERY_NOT_FOUND", "DSF_GLOBAL_SCENERY_MISSING"]);

/** Codes whose fix is the data folder: their Settings button goes straight to its field. */
const DATA_FOLDER_CODES = new Set(["CFG_DATA_DIR_MISSING", "CFG_DATA_DIR_INVALID"]);

function openSettingsFor(err) {
  if (XPLANE_FOLDER_CODES.has(err?.code)) chooseXplaneFolder();
  else if (DATA_FOLDER_CODES.has(err?.code)) focusSettingsField("q-data-dir");
  else showScreen("settings");
}

/** Settings, the focus in the X-Plane 12 folder field (its first question). */
function chooseXplaneFolder() {
  focusSettingsField("q-xplane-dir");
}

function focusSettingsField(id) {
  if (settingsBySubject()) {
    focusSubjectField(id);
    return;
  }
  showScreen("settings");
  const field = $(id);
  if (!field) return;
  field.focus();
  field.scrollIntoView?.({ block: "center" });
}

/**
 * What step 3 says before any estimate when OrthoStudio XP knows no X-Plane 12 folder (the
 * status has none): the folder saved in Settings is not found, or none is on this computer.
 * Null when X-Plane is known, or while the status is not read.
 */
export function xplaneNotice(status, settings) {
  const x = status?.xplane;
  if (!x || (x.detected && x.path)) return null;
  const saved = settings?.essential?.xplane_dir;
  return saved ? t("plan.xplane_saved_missing", { path: homely(saved) }) : t("plan.xplane_missing");
}

function renderPlanXplane() {
  const text = xplaneNotice(state.status, state.settings);
  $("plan-xplane").hidden = !text;
  $("plan-xplane-text").textContent = text || "";
}

// -- the airports listed under step 1's field

let icaoTimer = 0;
let icaoResults = [];
let icaoActive = -1;

function renderIcaoList() {
  const list = clear($("icao-list"));
  const input = $("icao-input");
  list.hidden = icaoResults.length === 0;
  input.setAttribute("aria-expanded", String(!list.hidden));
  icaoResults.forEach((a, i) => {
    const li = h("li", { role: "option", id: `icao-opt-${i}`, "aria-selected": String(i === icaoActive), onmousedown: (ev) => { ev.preventDefault(); pickAirport(a); } },
      h("span", { class: "icao" }, a.icao), h("span", { class: "name" }, a.name || ""));
    list.append(li);
  });
  // open the list above the field when the build's bar leaves no room under it
  const bottom = Math.min(window.innerHeight, document.querySelector(".plan-build").getBoundingClientRect().top);
  list.classList.toggle("is-above", bottom - input.getBoundingClientRect().bottom < list.offsetHeight);
  if (icaoActive >= 0) input.setAttribute("aria-activedescendant", `icao-opt-${icaoActive}`);
  else input.removeAttribute("aria-activedescendant");
}

/** Close the list, and drop the search that would open it again. */
function closeIcaoList() {
  clearTimeout(icaoTimer);
  icaoTimer = 0;
  icaoResults = [];
  icaoActive = -1;
  renderIcaoList();
}

/** Keep the airport of step 1's field, null when the text changes, and pin it on the map. */
function setAirport(a) {
  state.airport = a;
  planMap?.airportChanged();
}

function pickAirport(a) {
  setAirport(a);
  $("icao-input").value = a.icao;
  closeIcaoList();
  planMap?.goTo(a.lat, a.lon);
}

function onIcaoInput() {
  const q = $("icao-input").value.trim();
  setAirport(null);
  showWayError(null);
  if (q.length < 2 || placeTyped(q)) {
    closeIcaoList();
    return;
  }
  clearTimeout(icaoTimer);
  const timer = setTimeout(async () => {
    let found = [];
    try {
      found = await api("GET", `/api/airports?q=${encodeURIComponent(q)}`);
    } catch (_e) {
      /* no list, but a code typed in full can still be added */
    }
    if (timer !== icaoTimer) return; // the text changed, or the list was closed, while waiting
    icaoResults = found;
    icaoActive = icaoResults.length ? 0 : -1;
    renderIcaoList();
  }, 200);
  icaoTimer = timer;
}

function onIcaoKey(ev) {
  if (ev.key === "ArrowDown" && icaoResults.length) {
    icaoActive = (icaoActive + 1) % icaoResults.length;
    renderIcaoList();
    ev.preventDefault();
  } else if (ev.key === "ArrowUp" && icaoResults.length) {
    icaoActive = (icaoActive - 1 + icaoResults.length) % icaoResults.length;
    renderIcaoList();
    ev.preventDefault();
  } else if (ev.key === "Enter") {
    ev.preventDefault();
    if (icaoActive >= 0 && icaoResults[icaoActive]) pickAirport(icaoResults[icaoActive]);
    else addTilesFromPlace();
  } else if (ev.key === "Escape") {
    closeIcaoList();
  }
}

/** Show what went wrong with an airport, a point or a flight plan right under its line. */
function showWayError(message, id = "way-error") {
  const box = $(id);
  box.textContent = message || "";
  box.hidden = !message;
}

/** Return the `airport` whose code was typed, or `error`. */
async function airportTyped(text) {
  const code = text.toUpperCase();
  if (state.airport?.icao === code) return { airport: state.airport };
  try {
    return { airport: await api("GET", `/api/airports/${encodeURIComponent(code)}`) };
  } catch (err) {
    return { error: airportTrouble(err, text) };
  }
}

/** Choose the tiles the field asks for and bring the map there. For an airport or a point, choose
 * the tiles within the radius typed beside it. */
async function addTilesFromPlace() {
  const text = $("icao-input").value.trim();
  if (!text) return;
  closeIcaoList();
  const { names, at, airport, error } = placeTyped(text) || (await airportTyped(text));
  if ($("icao-input").value.trim() !== text) return; // the text changed while waiting
  showWayError(error);
  if (error) return;
  showPlanError(null);
  if (airport) setAirport(airport);
  const first = names && parseTile(names[0]);
  const { lat, lon } = airport || at || { lat: first.lat + 0.5, lon: first.lon + 0.5 };
  planMap?.goTo(lat, lon);
  const r = radiusTyped("radius-input", 15);
  const tiles = names || tilesAround(lat, lon, r);
  keepInPlace($("icao-add"), () => sayTilesInBuild(addTiles(tiles)));
  if (names) return;
  const place = airport ? `${airport.icao} ${airport.name || ""}`.trim() : text;
  toast(t("plan.place_added", { place, n: tiles.length, r }));
}

/** Say why an airport was not found. The engine answers 404 for a code it does not know, and
 * another error when it has no airport list, for example without X-Plane's folder. */
function airportTrouble(err, text) {
  return err.status === 404 ? t("plan.place_unknown", { value: text }) : errorWords(err);
}

// ------------------------------------------------------------------ Plan: the flight plan

/** What reads a plan now: "simbrief", "file" (the dialog and the file) or "kept" (the plan kept
 * between two visits), `null` when nothing does. One at a time; each button names its own wait. */
let flightPlanLoading = null;

/** The plan kept between two visits, or taken away. */
function setFlightPlanState(fp) {
  state.flightPlan = fp;
  pageKeep(PLAN_KEY, fp ? toSaved(fp) : null);
}

/** No flight plan any more, its line taken off the map; the selection is the caller's. The kept
 * plan goes even before it is back on the page, so one still being restored is not brought back. */
function forgetFlightPlan() {
  const had = Boolean(state.flightPlan);
  setFlightPlanState(null);
  if (!had) return;
  showWayError(null, "flightplan-error");
  planMap?.routeChanged();
}

/** Show the engine's error under the flight plan's buttons, in the page's own words. */
function showFlightPlanError(err) {
  showWayError(errorWords(err), "flightplan-error");
}

/**
 * Step 1's button: the pilot's last SimBrief plan, its squares chosen, the map brought to it.
 *
 * One at a time: a second click started a second request and the slower one won (review of
 * 2026-09-23). A new plan replaces the one before, whose squares go unless chosen by hand.
 */
async function loadFlightPlan() {
  if (flightPlanLoading) return;
  flightPlanLoading = "simbrief";
  showWayError(null, "flightplan-error");
  renderFlightPlan();
  try {
    replaceFlightPlan(await api("GET", "/api/flightplan/simbrief"));
  } catch (err) {
    showFlightPlanError(err);
  } finally {
    flightPlanLoading = null;
    renderFlightPlan();
  }
}

/** The folder the plan file dialog opened last, so the next one opens there. */
const PLAN_FOLDER_KEY = "osxp.planFolder";

/**
 * Step 1's other button: a flight plan file the pilot chooses in the system's own dialog, saved by
 * Little Navmap (.lnmpln) or exported for X-Plane (.fms) (idea 11, 2026-10-11). The engine opens
 * the dialog and reads the file; its route then goes the way of a SimBrief plan.
 */
async function openFlightPlanFile() {
  if (flightPlanLoading) return;
  flightPlanLoading = "file";
  showWayError(null, "flightplan-error");
  renderFlightPlan();
  try {
    const start = pageKept(PLAN_FOLDER_KEY); // none yet: the engine chooses the folder
    const plan = await api("POST", "/api/flightplan/file", { prompt: t("flightplan.open_prompt"), start });
    if (!plan?.chosen) return;
    pageKeep(PLAN_FOLDER_KEY, plan.folder);
    replaceFlightPlan(plan);
  } catch (err) {
    showFlightPlanError(err);
  } finally {
    flightPlanLoading = null;
    renderFlightPlan();
  }
}

/** Choose the tiles of `fp` and drop those of the plan before, except the ones chosen by hand. */
function chooseFlightPlan(fp) {
  const before = state.flightPlan ? withoutPlan(state.tiles, state.flightPlan, state.byHand) : state.tiles;
  const added = withPlan(before, fp, { cap: MAX_BUILD_TILES, building: tilesInBuilds(activeJobs()) });
  state.tiles = added.tiles;
  setFlightPlanState({ ...fp, cut: added.cut, lastKept: added.lastKept });
  selectionChanged();
  return added;
}

/** Replace the flight plan with one just read, with its levels and its radius at their defaults. */
function replaceFlightPlan(plan) {
  const fp = newFlightPlan(plan, defaultLevels(planZl(), sourceMaxZl()));
  const added = keepInPlace($("flightplan-load"), () => chooseFlightPlan(fp));
  planMap?.routeChanged(true);
  sayTilesInBuild(added);
  toast(t("flightplan.loaded", { from: plan.from, to: plan.to, n: planGroups().size - added.cut - added.skipped.length }));
}

/** The radius just typed for the flight plan, `{ km, answer }`, until the engine has answered.
 * `answer` is a promise, false when the engine refused the radius. */
let newRadius = null;

/** Choose the tiles of the same route again with the radius typed in the plan's box. Keep the
 * levels, the tiles taken out and the tick beside the route. */
function setFlightPlanRadius() {
  if (!state.flightPlan) return; // the box closed while its field had the focus
  const { plan } = state.flightPlan;
  const asked = { km: radiusTyped("flightplan-radius", plan.radius_km) };
  // the plan was deleted or replaced, or another radius typed, while waiting
  const late = () => newRadius !== asked || state.flightPlan?.plan !== plan;
  const choose = async () => {
    try {
      const { from, to, points } = plan;
      const wanted = await api("POST", "/api/flightplan", { from, to, points, radius_km: asked.km });
      if (late()) return true;
      const fp = restoredPlan(wanted, state.flightPlan);
      const added = keepInPlace($("flightplan-radius"), () => chooseFlightPlan(fp));
      planMap?.routeChanged();
      sayTilesInBuild(added);
      return true;
    } catch (err) {
      if (late()) return true;
      showFlightPlanError(err);
      return false;
    } finally {
      if (newRadius === asked) newRadius = null;
      renderFlightPlan();
    }
  };
  showWayError(null, "flightplan-error");
  newRadius = asked;
  asked.answer = choose();
}

/** Wait for the tiles of the radius just typed. Return false when the engine refused it. */
async function radiusSettled() {
  while (newRadius) if (!(await newRadius.answer)) return false;
  return true;
}

/** The flight plan's own button: the plan and its squares go, those chosen by hand stay. */
function deleteFlightPlan() {
  if (!state.flightPlan) return;
  const n = state.tiles.length;
  state.tiles = withoutPlan(state.tiles, state.flightPlan, state.byHand);
  forgetFlightPlan();
  selectionChanged();
  toast(t("flightplan.deleted", { n: n - state.tiles.length }));
}

/** One of the plan's two lists: the level of its squares, and of theirs alone. */
function setFlightPlanLevel(group, value) {
  const zl = Number(value);
  if (!state.flightPlan || !Number.isInteger(zl)) return;
  setFlightPlanState({ ...state.flightPlan, levels: { ...state.flightPlan.levels, [group]: zl } });
  selectionChanged();
  renderTilesBuilt();
  planMap?.planChanged();
}

/** The box's tick beside the route: its squares chosen, or the departure and the arrival alone
 * (a user, 2026-09-25). Untick, and the route's squares go, those chosen by hand excepted; tick
 * again, and they come back as far as one build takes. */
function setFlightPlanAlong(on) {
  const fp = state.flightPlan;
  if (!fp || (fp.along !== false) === on) return;
  sayTilesInBuild(chooseFlightPlan({ ...fp, along: on }));
  planMap?.planChanged();
}

/**
 * The plan kept at the last visit: its route goes back to the engine, which computes its squares
 * again by the rules of its version (SimBrief is not asked), and they are chosen with the levels,
 * the squares taken out and the tick the pilot left. A plan kept whole came back with the squares
 * of the version it was read under (2026-09-25).
 *
 * It holds the button like any reading of the plan. A selection emptied or built meanwhile forgets
 * the kept plan, and the answer is then dropped; an engine that cannot answer (one older than the
 * page, before a restart) leaves the plan kept for the next visit.
 */
async function restoreFlightPlan() {
  const text = pageKept(PLAN_KEY);
  const saved = text ? readSaved(text) : null;
  if (!saved) {
    if (text) setFlightPlanState(null); // not one this page wrote
    return;
  }
  if (flightPlanLoading) return;
  flightPlanLoading = "kept";
  renderFlightPlan();
  try {
    const plan = await api("POST", "/api/flightplan", saved.route);
    if (pageKept(PLAN_KEY) !== text) return; // forgotten, or replaced, meanwhile
    chooseFlightPlan(restoredPlan(plan, saved));
    planMap?.routeChanged();
  } catch {
    /* kept as it is: the next visit asks again */
  } finally {
    flightPlanLoading = null;
    renderFlightPlan();
  }
}

/** The flight plan's box: its button, then, with a plan, its route, its two groups and their
 * levels, and what did not fit. */
function renderFlightPlan() {
  const load = $("flightplan-load");
  if (!load) return;
  // Both buttons wait while either reads a plan, and only the one pressed says it is reading: the
  // SimBrief button said "Reading the plan…" while a file was being chosen (2026-10-11).
  load.disabled = Boolean(flightPlanLoading);
  load.textContent = flightPlanLoading === "simbrief" ? t("flightplan.loading") : t("flightplan.load");
  const open = $("flightplan-open");
  open.disabled = Boolean(flightPlanLoading);
  open.textContent = flightPlanLoading === "file" ? t("flightplan.opening") : t("flightplan.open");
  const fp = state.flightPlan;
  $("flightplan-found").hidden = !fp;
  if (!fp) return;
  const groups = planGroups();
  const chosen = new Set(state.tiles);
  const alongOn = fp.along !== false;
  // what is chosen of each group; the route's squares all, while they are not wanted
  const count = (group) =>
    group === "along" && !alongOn ? squaresOf(fp, "along").length : [...groups].filter(([name, g]) => g === group && chosen.has(name)).length;
  $("flightplan-what").textContent = t("flightplan.what", {
    from: fp.plan.from,
    to: fp.plan.to,
    km: fmtInt(Math.round(fp.plan.length_km)),
  });
  const top = sourceMaxZl();
  const lat = fp.plan.points[0].lat;
  for (const group of ["ends", "along"]) {
    const sel = clear($(`flightplan-${group}-zl`));
    sel.append(...zlOptions(top, lat, { short: true }));
    sel.value = String(Math.min(fp.levels[group], top));
    const words = group === "ends" ? t("flightplan.ends", { n: count(group) }) : t("flightplan.along", { n: count(group) });
    $(`flightplan-${group}-n`).textContent = words;
  }
  $("flightplan-along-on").checked = alongOn;
  $("flightplan-along-zl").disabled = !alongOn;
  $("flightplan-radius").value = String(newRadius?.km ?? fp.plan.radius_km);
  const notes = [];
  if (fp.cut) notes.push(t("flightplan.cut", { tile: fp.lastKept || fp.plan.from, n: fp.cut, max: MAX_BUILD_TILES }));
  if (fp.plan.left_out) notes.push(t("flightplan.left_out", { n: fp.plan.left_out }));
  $("flightplan-note").textContent = notes.join(" ");
  $("flightplan-note").hidden = !notes.length;
}

// ------------------------------------------------------------------ Plan: provider, zoom

function currentProvider() {
  return state.providers.find((p) => p.code === $("provider-select").value) || null;
}

/** Step 1's source list, its source selected: `wanted` (the saved one), else the one selected
 * stays, else the saved one. */
function renderProviders(wanted = null) {
  renderSourceOptions(wanted);
  renderProviderAttribution();
  renderZlOptions();
  planMap?.planChanged();
}

/**
 * The options of step 1's list, grouped since a user found the countries' sources mixed with the
 * others (2026-09-14): the whole world first (Bing Maps, then Esri), then the countries' sources
 * that cover every tile chosen, the user's own, and the other countries' ("Netherlands · PDOK
 * 2020"). Drawn again when the tiles change.
 */
function renderSourceOptions(wanted = null) {
  const sel = $("provider-select");
  const current = wanted || sel.value || state.settings?.essential?.provider || "BI";
  const groups = sourceGroups(state.providers, state.tiles, current);
  clear(sel);
  for (const key of ["world", "tiles", "mine", "other"]) {
    if (!groups[key].length) continue;
    const options = groups[key].map((p) => {
      const dead = p.alive === false;
      return h("option", { value: p.code, disabled: dead && p.code !== current }, dead ? `${sourceLabel(p)} · ${t("plan.provider_dead")}` : sourceLabel(p));
    });
    sel.append(h("optgroup", { label: sourceGroupTitle(key, state.tiles.length > 0) }, ...options));
  }
  if (state.providers.some((p) => p.code === current)) sel.value = current;
  renderSourceCoverage();
}

/** Under step 1's list: the tiles its source does not cover, before the estimate refuses them. */
function renderSourceCoverage() {
  const p = currentProvider();
  const missing = tilesNotCovered(p, state.tiles);
  const note = $("provider-coverage");
  note.hidden = !missing.length;
  setText(note, missing.length ? t("plan.source_coverage", { source: sourceLabel(p), country: countryName(p.extent), tiles: missing.join(" ") }) : "");
}

function renderProviderAttribution() {
  const p = currentProvider();
  // the licence beside the credit: EOX's Sentinel-2 is non-commercial and the page said nothing
  // of it, while the tiles it builds are folders people pass around (found in review, 2026-09-23)
  const credit = p ? p.attribution || "" : "";
  const licence = p ? p.licence || "" : "";
  $("provider-attribution").textContent = credit && licence ? `${credit} ${licence}.` : credit;
}

// ------------------------------------------------------------------ Plan: the user's own sources

/** "My sources…" under step 1's list (user request, 2026-09-14): sources OrthoStudio XP does not
 * ship, which the user adds at their own risk and tries on one tile first. */
function openSources() {
  const dialog = $("sources-dialog");
  if (dialog.open) return;
  renderSourcesList();
  setSourceResult("");
  dialog.showModal();
}

function setSourceResult(text, fail = false) {
  const el = $("source-result");
  setText(el, text);
  el.classList.toggle("is-fail", fail);
}

function renderSourcesList() {
  const mine = state.providers.filter((p) => p.custom);
  const ul = clear($("sources-list"));
  if (!mine.length) {
    ul.append(h("li", { class: "placeholder" }, t("sources.none")));
    return;
  }
  for (const p of mine) {
    ul.append(h("li", { class: "source-row" },
      h("div", { class: "source-text" }, h("b", null, p.name || p.code), " ", h("code", null, p.code), h("div", { class: "source-url" }, p.url_template || "")),
      h("button", { type: "button", class: "btn btn-danger", onclick: () => removeSource(p) }, t("sources.remove"))));
  }
}

/** Where a source is tried: the middle of the first tile chosen, else of the map, else Geneva. */
function sourceTryPoint() {
  const m = /^([+-]\d{2})([+-]\d{3})$/.exec(state.tiles[0] || "");
  if (m) return { lat: Number(m[1]) + 0.5, lon: Number(m[2]) + 0.5 };
  const c = planMap?.mapCenter();
  if (!c) return { lat: 46.2, lon: 6.1 };
  return { lat: Math.max(-85, Math.min(85, c.lat)), lon: ((((c.lon + 180) % 360) + 360) % 360) - 180 };
}

/** The dialog's fields; null, and the reason said, when the address cannot be one. */
function sourceForm(needName) {
  const form = { name: $("source-name").value.trim(), url_template: $("source-url").value.trim(), max_zl: Math.min(22, Math.max(1, Math.round(Number($("source-zl").value)) || 19)) };
  const problem = sourceAddressProblem(form.url_template);
  if (needName && !form.name) setSourceResult(t("sources.fill"), true);
  else if (problem === "scheme") setSourceResult(t("sources.bad_scheme"), true);
  else if (problem === "place") setSourceResult(t("sources.bad_place"), true);
  else return form;
  return null;
}

async function trySource() {
  const form = sourceForm(false);
  if (!form) return;
  setSourceResult(t("sources.trying"));
  try {
    const r = await api("POST", "/api/sources/test", { url_template: form.url_template, max_zl: form.max_zl, ...sourceTryPoint() });
    if (r.ok) setSourceResult(t("sources.try_ok", { kind: String(r.image).toUpperCase(), size: fmtKB(r.bytes) }));
    else setSourceResult(t("sources.try_failed", { status: r.status || r.error || "—" }), true);
  } catch (err) {
    setSourceResult(errorMessage(err), true);
  }
}

async function addSource(ev) {
  ev.preventDefault();
  const form = sourceForm(true);
  if (!form) return;
  try {
    const added = await api("POST", "/api/sources", form);
    $("sources-form").reset();
    await reloadProviders(added.code);
    renderSourcesList();
    setSourceResult(t("sources.added", { name: added.name }));
  } catch (err) {
    setSourceResult(errorMessage(err), true);
  }
}

async function removeSource(p) {
  try {
    const r = await api("DELETE", `/api/sources/${encodeURIComponent(p.code)}`);
    if (r.settings_provider) {
      state.settings = await api("GET", "/api/settings");
      setDraft(structuredClone(state.settings));
    }
    await reloadProviders(r.settings_provider);
    renderSourcesList();
    setSourceResult(t("sources.removed", { name: p.name || p.code }));
  } catch (err) {
    const d = errorDetail(err);
    if (d?.code === "SYS_SOURCE_IN_USE") setSourceResult(t("sources.in_use", { zones: (d.context?.zones || []).join(", ") }), true);
    else setSourceResult(errorMessage(err), true);
  }
}

/** The sources read again after one was added or removed: every list follows, `select` chosen in
 * step 1 when given. */
async function reloadProviders(select = null) {
  const rows = await api("GET", "/api/providers");
  state.providers = Array.isArray(rows) ? rows : rows.providers || [];
  renderProviders(select);
  if (state.screen === "settings") renderSettings();
  planChanged();
}

/** The level of step 1's list: what a square takes unless it carries one of its own. */
function planZl() {
  return Number(state.planZl) || 16;
}

/** The highest level the chosen imagery source offers. */
function sourceMaxZl() {
  const p = currentProvider();
  return Math.min(19, p ? p.max_zl : 19);
}

let planGroupsCache = { fp: undefined, groups: new Map() };

/** The flight plan's squares and their group, computed once per plan (flightplan.js groupsOf). */
function planGroups() {
  if (planGroupsCache.fp !== state.flightPlan) {
    planGroupsCache = { fp: state.flightPlan, groups: groupsOf(state.flightPlan) };
  }
  return planGroupsCache.groups;
}

/** The level a square will be built at (flightplan.js levelOf): the finest its reasons for being
 * chosen ask for, step 1's for a square chosen by hand, its group's for one of the flight plan. */
function tileZl(name) {
  return levelOf(name, {
    byHand: state.byHand,
    groups: planGroups(),
    levels: state.flightPlan?.levels ?? {},
    stepZl: planZl(),
    maxZl: sourceMaxZl(),
  });
}

/** The levels of the chosen squares, without repeats. */
function chosenLevels() {
  return [...new Set(state.tiles.map(tileZl))];
}

/** Every level the source gives, in plain words, sized at a latitude.
 *
 * `short` leaves the ground size out ("Standard · ZL16"): beside a button of the flight plan the
 * whole sentence sent the list to a line of its own (a user, 2026-09-22). */
function zlOptions(maxZl, lat, { short = false } = {}) {
  const out = [];
  for (let zl = ZONE_ZL_MIN; zl <= Math.min(19, maxZl); zl += 1) {
    const label = short ? t("detail.short", { name: detailName(zl), zl }) : detailLabel(zl, lat);
    out.push(h("option", { value: zl }, label));
  }
  return out;
}

/** Detail levels in plain words, sized at the first tile's latitude (else the map centre's).
 *
 * The list is the level of the squares chosen by hand; the flight plan's squares have their own
 * two lists, and each chip says its level whenever the chosen squares differ. */
function renderZlOptions() {
  const sel = $("zl-select");
  const top = sourceMaxZl();
  const lat = state.tiles.length ? tileLat(state.tiles[0]) + 0.5 : planMap?.mapLatitude() ?? 45;
  const wanted = Number(state.planZl) || Number(sel.value) || state.settings?.essential?.zoom_level || 16;
  state.planZl = Math.min(Number(wanted), top);
  clear(sel);
  sel.append(...zlOptions(top, lat));
  sel.value = String(planZl());
  $("zl-help").textContent = t("plan.zl_help", { lat: fmtNum(lat, 1) });
  renderFlightPlan();
  renderPlanProfile(); // the source or the level may no longer be the profile's
}

// ------------------------------------------------------------------ Plan: estimate + build

/** The page sends what it shows: the tiles, and the zones of the list that reach them.
 * Null, with the reason shown, when the zones could not be loaded even on a second try. */
async function planRequest() {
  const zones = planMap ? await planMap.zonesForRequest([...state.tiles]) : [];
  if (!zones) {
    showPlanError(t("plan.zones_unavailable"));
    return null;
  }
  const stepZl = planZl();
  const own = Object.fromEntries(state.tiles.map((n) => [n, tileZl(n)]).filter(([, zl]) => zl !== stepZl));
  return {
    tiles: [...state.tiles],
    provider: $("provider-select").value,
    zoom_level: planZl(),
    // the squares whose level is not step 1's: the flight plan's, by their group
    ...(Object.keys(own).length ? { tiles_zl: own } : {}),
    zones,
    // The squares' own colours travel with the zones: a request that carried its zones alone
    // built them without their colours (a user, 2026-09-18).
    tiles_settings: planMap ? planMap.tilesSettings([...state.tiles]) : {},
    overrides: { night_textures: $("night-check").checked },
  };
}

/** The most tiles one build takes (orthostudio.api.models.MAX_TILES); a test keeps the two equal.
 * Beyond it the Plan says so in plain words and asks nothing: the engine's answer was a list
 * error that a user took for a limit of the program (64 then, 2026-09-22). */
const MAX_BUILD_TILES = 500;

/** How long the Plan waits after a change before working out the cost: a few clicks on the map
 * make one estimate (one takes 0.1 to 0.5 s for one to six tiles on an M4 Pro). */
const ESTIMATE_DELAY_MS = 400;
let estimateTimer = 0;
let estimateSeq = 0;
let estimateRun = null;

const CHOSEN_KEY = "osxp.plan-chosen";
let chosenBack = false; // true once the page has taken back what it kept

/** Keep the tiles chosen by hand, the source and the level for a page loaded again. The next start
 * of the app does not find them. */
function keepChosen() {
  if (!chosenBack) return; // or a page still filling in would replace what it is about to take back
  const tiles = state.tiles.filter((name) => state.byHand.has(name));
  const provider = $("provider-select").value || chosenKept()?.provider; // the list may be missing
  const chosen = { tiles, provider, zl: planZl() };
  try {
    sessionStorage.setItem(CHOSEN_KEY, JSON.stringify(chosen));
  } catch (_e) {
    // a page loaded again starts with no tile
  }
}

/** What `keepChosen` kept, or null. */
function chosenKept() {
  try {
    return JSON.parse(sessionStorage.getItem(CHOSEN_KEY));
  } catch (_e) {
    return null;
  }
}

/**
 * The Plan changed (its tiles, source, level, zones or settings): its cost is worked out again by
 * itself a moment later, since a user found pressing Estimate before Build tedious (2026-09-14).
 * The figures of before stay, dimmed, until the new ones arrive.
 */
function planChanged() {
  keepChosen();
  clearTimeout(estimateTimer);
  estimateTimer = 0;
  estimateSeq += 1; // an estimate under way for the Plan of before is dropped when it answers
  if (!state.tiles.length) {
    state.plan = null;
    state.planStale = false;
    estimateRun = null;
    if (state.planError?.from === "estimate") showPlanError(null);
    renderPlanPanel();
    return;
  }
  state.planStale = true;
  renderPlanPanel();
  estimateTimer = setTimeout(estimate, ESTIMATE_DELAY_MS);
}

/** Work out the cost of the Plan as it is now; resolves once it is known or refused. An answer
 * that arrives after a newer change is dropped. */
function estimate() {
  clearTimeout(estimateTimer);
  estimateTimer = 0;
  const seq = ++estimateSeq;
  estimateRun = (async () => {
    if (!state.tiles.length) return;
    if (state.tiles.length > MAX_BUILD_TILES) {
      state.plan = null;
      state.planStale = false;
      showPlanError(t("plan.too_many_tiles", { max: MAX_BUILD_TILES, n: state.tiles.length }), null, "estimate");
      renderPlanPanel();
      return;
    }
    state.planStale = true;
    renderPlanPanel();
    const req = await planRequest(); // null: the zones could not be loaded, and step 3 says so
    let plan = null;
    let refusal = null;
    if (req) {
      try {
        plan = await api("POST", "/api/plan", req);
      } catch (err) {
        refusal = err;
      }
    }
    if (seq !== estimateSeq) return;
    state.plan = plan;
    state.planStale = false;
    if (plan) {
      planMap?.zonesAccepted();
      if (state.planError?.from === "estimate") showPlanError(null);
    } else if (refusal) {
      planMap?.noteError(refusal);
      showPlanError(null, refusal, "estimate");
      xplaneRefused(refusal);
    }
    renderPlanPanel();
  })();
  return estimateRun;
}

/** Refused for want of X-Plane: the status is read again, so that step 3's notice and the status
 * bar say what the engine found now (a drive plugged in or out since the page loaded). */
function xplaneRefused(err) {
  if (XPLANE_FOLDER_CODES.has(errorDetail(err)?.code)) loadStatus();
}

async function build(install) {
  if (!state.tiles.length || state.buildStarting) return;
  // Both buttons wait until the engine answered, the estimate being worked out meanwhile included:
  // a second click never asks for the same build twice.
  state.buildStarting = true;
  if (state.planError?.from !== "estimate") showPlanError(null);
  renderBuildActions();
  try {
    if (!(await radiusSettled())) {
      $("flightplan-error").scrollIntoView({ block: "center" }); // step 1 may be out of sight
      return;
    }
    // The cost of the last change first: a build refused by the estimate does not start (the
    // note over the buttons says why). A disk that may run short is said, not a reason to refuse:
    // the figure is an estimate, and a disk that fills up stops a build cleanly.
    if (state.planStale || estimateTimer) await (estimateTimer || !estimateRun ? estimate() : estimateRun);
    if (!state.plan) return;
    const req = await planRequest();
    if (!req) return;
    if (!(await askedBeforeBuild())) return;
    // Asked while another build runs, it waits for its turn (a user asked for a queue).
    const res = await api("POST", "/api/jobs", { ...req, install, queue: true });
    planMap?.zonesAccepted();
    // The job has its tiles now: the next selection starts empty. Kept, "add three tiles" built
    // the six of the last job again with them (they stay green on the map once installed).
    state.tiles = [];
    state.byHand.clear();
    forgetFlightPlan(); // built, or waiting to be: restored at the next visit it chose them again
    selectionChanged();
    if (res.queue_position > 0) {
      // It waits: the Plan stays, where more can be chosen; the map shows its tiles as waiting.
      toast(t("plan.queued", { n: res.queue_position }));
      await refreshJobList();
    } else {
      toast(t("plan.started"));
      showScreen("works", res.job_id);
    }
  } catch (err) {
    planMap?.noteError(err);
    const d = errorDetail(err);
    if (d?.code === "SYS_TILE_IN_BUILD") {
      // Another window queued them: the map learns it, and the user takes them out of the selection.
      showPlanError(t("plan.tiles_in_build_refused", { tiles: (d.context?.tiles || []).join(" ") }));
      refreshJobList();
    } else if (d?.code === "SYS_BUSY" && !state.engineOutdated) {
      showPlanError(t("plan.busy_deleting")); // a build asked for with queue waits: a delete refuses it
    } else if (err instanceof ApiError && err.status === 409) {
      showPlanError(t("plan.job_running"));
    } else {
      showPlanError(null, err);
      xplaneRefused(err);
    }
  } finally {
    state.buildStarting = false;
    renderBuildActions();
    // the buttons are always in view, but the error may not be
    if (state.planError) $("plan-error").scrollIntoView({ block: "center" });
  }
}

/**
 * Build is there as soon as tiles are chosen, without pressing anything first. It waits only when
 * the estimate was refused, and the line above the buttons says why; otherwise that line sums the
 * estimate up, as it follows the Plan.
 */
function renderBuildActions() {
  const tiles = state.tiles.length > 0;
  const plan = state.planStale ? null : state.plan;
  const disk = plan ? diskVerdict(plan.disk) : null;
  const refused = tiles && !state.planStale && !state.plan;
  // squares of open sea alone: nothing to build, which is no refusal (a user's +33+012, 2026-10-23)
  const onlySea = refused && errorDetail(state.planError?.err)?.code === "SYS_TILES_OPEN_SEA";
  const short = disk?.ok === false;
  const blocked = !tiles || refused || Boolean(state.buildStarting);
  $("build-install-btn").disabled = blocked;
  $("build-only-btn").disabled = blocked;
  let note = t("plan.estimating");
  if (!tiles) note = t("step4.need_tiles");
  else if (onlySea) note = t("step4.only_sea");
  else if (refused) note = t("step4.refused");
  else if (short) note = t("step4.disk_short", { need: fmtGB(disk.needed), free: fmtGB(disk.free) });
  else if (plan) note = t("step4.summary", { download: fmtMB(plan.network?.mb), time: fmtRange(plan.network?.seconds_low, plan.network?.seconds_high), disk: fmtGB(disk.needed) });
  setText($("build-note"), note);
  $("build-note").classList.toggle("is-fail", refused && !onlySea);
  $("build-note").classList.toggle("is-warn", short && !refused);
  // With a build under way or waiting, this one waits for its turn.
  const queue = $("build-queue");
  queue.hidden = !tiles || !activeJobs().length;
  setText(queue, queue.hidden ? "" : t("step4.queue_note"));
}

/** Draw one figure of the cost and its details. `lines`: texts, or [text, class]. */
function costPart(kind, title, figure, lines) {
  return h("section", { class: "cost" },
    h("h3", null, icon(`cost-${kind}`), title),
    h("p", { class: "cost-figure" }, figure),
    lines.map((line) => (Array.isArray(line) ? h("p", { class: line[1] }, line[0]) : h("p", null, line))));
}

/** Keep `details` open or closed from one visit to the next. */
function keepFold(details, key) {
  details.open = pageKept(key) === "1";
  details.addEventListener("toggle", () => pageKeep(key, details.open ? "1" : null));
}

function kv(rows) {
  const dl = h("dl", { class: "kv" });
  for (const [k, v, cls, title] of rows) dl.append(h("dt", null, k), h("dd", { class: cls || null, title: title || null }, v));
  return dl;
}

function warningEntries(plan) {
  const out = [];
  for (const w of plan.warnings || []) {
    if (typeof w === "string") out.push({ code: w });
    else if (w && typeof w === "object") out.push(w);
  }
  return out;
}

/** A failure, or a warning, in a card: its code and severity above its words, what a report
 * quotes. `advice`: the Plan's warnings, said before a build, have nothing to report: their words
 * alone ("CLOUD_PUT_BACK", "INFO" before them read as a failure, a campaign, 2026-11-08), the
 * code kept for one the page has no words for. */
function errorCard(err, { onRetry, tile, advice = false } = {}) {
  const tpl = $("tpl-error-card").content.firstElementChild.cloneNode(true);
  const sev = err.severity || "info";
  tpl.classList.add(`sev-card-${sev}`);
  tpl.querySelector(".error-code").textContent = err.code || "";
  const sevEl = tpl.querySelector(".sev");
  sevEl.className = `sev sev-${sev}`;
  sevEl.textContent = SEV_KEYS[sev] ? SEV_KEYS[sev]() : sev;
  const where = [err.tile || tile, err.step ? STEP_KEYS[err.step]?.() : null].filter(Boolean).join(" · ");
  tpl.querySelector(".error-where").textContent = where;
  const [message, remedy] = codeWords(err);
  if (advice && codeText(err.code, err.context)) tpl.querySelector(".error-head").remove();
  tpl.querySelector(".error-msg").textContent = message;
  tpl.querySelector(".error-remedy").textContent = remedy;
  const actions = tpl.querySelector(".error-actions");
  const action = uiAction(err);
  if (action === "retry" && onRetry) actions.append(h("button", { type: "button", class: "btn", onclick: onRetry }, t("works.retry")));
  else if (action === "settings") actions.append(h("button", { type: "button", class: "btn", onclick: () => openSettingsFor(err) }, t("works.settings")));
  else actions.remove();
  return tpl;
}

/**
 * The disk verdict of an estimate, the engine's own: `needed` is `needed_gb` (the images and the
 * downloads), `ok` is `disk.ok`, true when more than twice the need is free (orthostudio.estimate
 * `Estimate.disk_ok`). An answer without them gets the same rule from `dds_gb`; `ok` is null when
 * nothing is known.
 */
export function diskVerdict(disk) {
  const d = disk && typeof disk === "object" ? disk : {};
  const num = (x) => (typeof x === "number" && Number.isFinite(x) ? x : null);
  const free = num(d.free_gb);
  const needed = num(d.needed_gb) ?? num(d.dds_gb);
  let ok = typeof d.ok === "boolean" ? d.ok : null;
  if (ok === null && free !== null && needed !== null) ok = free > 2 * needed;
  return { free, needed, ok };
}

function renderPlanPanel() {
  renderTileColours();
  const panel = clear($("plan-panel"));
  const plan = state.plan;
  renderBuildActions();
  const working = state.planStale && state.tiles.length > 0;
  $("estimate-spinner").hidden = !working;
  setText($("estimate-status"), working ? t("plan.estimating") : "");
  // after a refusal (the engine unreachable a moment, say): the same estimate, again, on demand
  $("estimate-btn").hidden = working || !state.tiles.length || Boolean(plan);
  panel.classList.toggle("is-stale", Boolean(plan) && working);
  if (!plan) {
    if (!state.tiles.length) panel.append(h("p", { class: "placeholder" }, t("plan.empty")));
    return;
  }
  const net = plan.network || {};
  const cpu = plan.compute || {};
  const disk = diskVerdict(plan.disk);
  if (disk.ok === false) {
    panel.append(h("p", { class: "disk-alert", role: "status" }, t("plan.disk_short", { need: fmtGB(disk.needed), free: fmtGB(disk.free) })));
  }

  panel.append(
    h("div", { class: "costs" },
      costPart("network", t("plan.network"), fmtMB(net.mb), [
        fmtRange(net.seconds_low, net.seconds_high),
        t("plan.cost_downloads", { n: fmtInt(net.requests) }),
        t("plan.cost_speed", { speed: fmtMbps(net.mbps_measured) }),
      ]),
      costPart("compute", t("plan.compute"), fmtEstimate(cpu.seconds), [
        t("plan.cost_images", { n: fmtInt(cpu.textures) }),
        t("plan.cost_ready", { n: fmtInt(cpu.cached) }),
      ]),
      costPart("disk", t("plan.disk"), fmtGB(disk.needed), [
        t("plan.cost_free", { free: fmtGB(disk.free) }),
        ...(disk.ok === null ? [] : [disk.ok ? [t("plan.disk_ok"), "ok"] : [t("plan.disk_full"), "fail"]]),
      ]),
    ),
  );

  // The red line above says more than the engine's SYS_DISK_FULL warning: no second card for it.
  const warnings = warningEntries(plan).filter((w) => !(disk.ok === false && w.code === "SYS_DISK_FULL"));
  if (warnings.length) {
    panel.append(h("h3", { class: "section-title" }, t("plan.warnings")));
    panel.append(h("div", { class: "error-list" }, warnings.map((w) => errorCard({ severity: "degraded", ...w }, { advice: true }))));
  }

  const tiles = plan.tiles || [];
  if (tiles.length) {
    const table = h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", { scope: "col" }, t("library.tile")),
        h("th", { scope: "col", class: "num" }, t("plan.hits")),
        h("th", { scope: "col", class: "num" }, t("plan.builds")),
        h("th", { scope: "col", class: "num" }, t("plan.textures")),
        h("th", { scope: "col", class: "num" }, t("plan.requests")),
        h("th", { scope: "col", class: "num" }, t("plan.download")))),
      h("tbody", null, tiles.map((te) => h("tr", null,
        h("td", { class: "tile-name" }, te.tile),
        h("td", { class: "num" }, fmtInt(te.hits)),
        h("td", { class: "num" }, fmtInt(te.builds)),
        h("td", { class: "num" }, fmtInt(te.textures?.prepare ?? te.textures?.total ?? te.textures)),
        h("td", { class: "num" }, fmtInt(te.requests)),
        h("td", { class: "num" }, fmtMB(te.download_mb))))));
    const each = h("details", { class: "more" }, h("summary", null, t("plan.per_tile")), h("div", { class: "table-wrap plan-tiles" }, table));
    keepFold(each, "osxp.plan-tiles");
    each.addEventListener("toggle", markWideTables); // folded, the table has no width
    panel.append(each);
  }
  markWideTables();
}

// ------------------------------------------------------------------ Works

let jobsTimer = 0;

async function loadWorks(jobId) {
  await refreshJobList();
  const wanted = jobId || state.jobId || state.jobs.find((j) => jobActive(j))?.id || state.jobs[0]?.id;
  if (wanted && wanted !== state.jobId) await watchJob(wanted);
  else if (wanted && !state.job) await watchJob(wanted);
  else renderJob();
  clearInterval(jobsTimer);
  jobsTimer = setInterval(() => {
    if (state.screen === "works") refreshJobList();
  }, 10000);
}

async function refreshJobList() {
  try {
    state.jobs = await api("GET", "/api/jobs");
  } catch (err) {
    toast(errorMessage(err), "fail");
    state.jobs = [];
  }
  renderJobList();
  jobsChanged();
}

/** The builds under way or waiting, as the page knows them: the job shown in Works in its own
 * state, which is fresher, and the others of the list. */
function activeJobs() {
  const shown = state.job;
  const others = (state.jobs || []).filter((j) => jobActive(j) && j.id !== shown?.id);
  return jobActive(shown) ? [shown, ...others] : others;
}

/** The Plan map's build layer: what each tile of the build shown is doing, then the tiles of the
 * other builds under way or waiting, which wait. */
function buildingOnMap() {
  const out = buildingTiles(state.job);
  for (const job of activeJobs()) {
    if (job === state.job) continue;
    for (const name of tilesInBuilds([job]).keys()) if (!out.has(name)) out.set(name, "queued");
  }
  return out;
}

/** The builds under way or waiting changed: the note over the buttons, the map's build layer and
 * the Library's buttons follow, and so does the job the page watches off Works. */
function jobsChanged() {
  tellFrame?.(); // what the page is doing, which the app's frame says beside its name (embed.js)
  renderBuildActions();
  planMap?.jobChanged();
  cloudMode?.jobsChanged();
  if (state.screen === "library" && state.library) renderLibrary();
  if (state.screen === "disk") renderDisk(); // Free space waits for a build, from the last measure
  followBuildUnderWay();
}

/** Off Works, the page watches the build under way, so that the Plan's map shows what is being
 * built: when the build it watched ends, the next one of the queue starts. The list read just
 * after that end may still call the next one queued (its thread starts a moment later): the page
 * then watches the oldest queued job, whose events say when it runs. On Works the job the user
 * looks at stays. */
function followBuildUnderWay() {
  if (state.screen === "works" || state.job?.status === "running") return;
  const jobs = state.jobs || [];
  const queued = jobs.filter((j) => j.status === "queued").sort((a, b) => a.created_at - b.created_at);
  const next = jobs.find((j) => j.status === "running") || queued[0];
  if (next && next.id !== state.jobId) watchJob(next.id);
}

function jobStatusPill(status) {
  const kind = { queued: "running", running: "running", pending: "running", done: "done", failed: "failed", cancelled: "cancelled" }[status] || "cancelled";
  return pill(STATE_KEYS[status] ? STATE_KEYS[status]() : status, kind);
}

/** Whether a tile's name holds what the Works search asks for, case aside: "+49" finds +49+011 and
 * +49+012, "49+011" the one. An empty search keeps everything. A user asked to find a tile among
 * many jobs, or among the 33 of a flight plan (2026-09-26). */
export function tileMatches(name, query) {
  const q = String(query || "").trim().toLowerCase();
  return !q || String(name || "").toLowerCase().includes(q);
}

/** A job's tile names, from the list's summary (strings) or a job's state (objects). */
function jobTileNames(j) {
  return (j.tiles || []).map((x) => (typeof x === "string" ? x : x.tile));
}

/** The jobs the list shows: every one, or those holding a tile the Works search names. The list
 * and the removal of one job both count on it, so the keyboard lands on the row it should. */
function listedJobs() {
  const query = (state.worksSearch || "").trim();
  if (!query) return state.jobs;
  return state.jobs.filter((j) => jobTileNames(j).some((name) => tileMatches(name, query)));
}

function renderJobList() {
  const trash = $("jobs-clear");
  trash.hidden = Boolean(state.engineOutdated) || !state.jobs.some((j) => !jobActive(j));
  trash.disabled = state.jobsClearing;
  const ul = clear($("job-list"));
  const query = (state.worksSearch || "").trim();
  const listed = listedJobs();
  for (const j of listed) {
    const all = jobTileNames(j);
    // the tiles the search found come first, so the row says why it is there
    const found = all.filter((name) => tileMatches(name, query));
    const tiles = query ? [...found, ...all.filter((name) => !found.includes(name))] : all;
    const btn = h("button", { type: "button", class: "job-item", "aria-current": String(j.id === state.jobId), onclick: () => { history.replaceState(null, "", `#works/${j.id}`); watchJob(j.id); renderJobList(); } },
      h("span", { class: "job-tiles" }, tiles.length > 3 ? `${tiles.slice(0, 3).join(" ")} +${tiles.length - 3}` : tiles.join(" ")),
      jobStatusPill(j.status),
      h("span", { class: "job-meta num" }, `${j.provider || ""} ${jobLevel(j)} · ${fmtDate(j.started_at || j.created_at)} · ${j.install ? t("works.install") : t("works.no_install")}`));
    const row = h("li", null, btn);
    if (!jobActive(j)) row.append(forgetButton(j, all));
    ul.append(row);
  }
  const note = $("works-search-note");
  note.hidden = !query;
  note.classList.toggle("is-warn", Boolean(query) && !listed.length);
  if (query) setText(note, listed.length ? t("works.search_found", { n: fmtInt(listed.length), total: fmtInt(state.jobs.length) }) : t("works.search_none"));
}

/** The cross in a finished row's corner: that build alone leaves the list, its progress and its
 * journal with it, and the tiles it built stay. A build running or waiting has none: it is cancelled
 * first, which is what the engine answers too (409). A cross, not a bin beside the row: the bin
 * took the row's width and made the list dense (a user, 2026-09-25); the cross is the Plan's, the
 * one that takes a square off its list. */
function forgetButton(j, tiles) {
  return h("button", {
    type: "button",
    class: "job-forget",
    title: t("works.forget"),
    disabled: state.jobsClearing || Boolean(state.engineOutdated),
    onclick: () => forgetJob(j),
  }, h("span", { "aria-hidden": "true" }, "\u00d7"), h("span", { class: "sr-only" }, t("works.forget_one", { tiles: tiles.join(" ") || j.id })));
}

/** One finished build leaves the list (DELETE /api/jobs/{id}).
 *
 * The row that takes the gone one's place, the next one down or else the one above, is where
 * everything goes: the job shown, when the gone one was the one shown (a user expected the next
 * job, not an empty screen, 2026-09-25), and the keyboard, on its bin or else on the row itself. */
async function forgetJob(j) {
  if (state.jobsClearing) return;
  const was = listedJobs().findIndex((x) => x.id === j.id);
  state.jobsClearing = true;
  renderJobList();
  try {
    await api("DELETE", `/api/jobs/${encodeURIComponent(j.id)}`);
  } catch (err) {
    toast(errorMessage(err), "fail");
  } finally {
    state.jobsClearing = false;
  }
  await refreshJobList();
  const gone = !state.jobs.some((x) => x.id === j.id); // refused, it is still there, and so is the hand
  const listed = listedJobs(); // the rows the list shows, a search on or not
  const at = Math.min(was, listed.length - 1);
  const next = at >= 0 ? listed[at] : null;
  if (gone && state.jobId === j.id) {
    if (next) {
      history.replaceState(null, "", `#works/${next.id}`);
      await watchJob(next.id);
    } else {
      forgetShownJob();
    }
  }
  const row = at >= 0 ? $("job-list").children[at] : null;
  (row?.querySelector(".job-forget") || row?.querySelector(".job-item") || $("jobs-title")).focus({ preventScroll: true });
}

/** The trash of the whole list emptied it of the job the page was watching: it follows a build
 * still under way, or lets go. */
async function followJobGone() {
  if (!state.jobId || state.jobs.some((j) => j.id === state.jobId)) return;
  const next = state.jobs.find((j) => jobActive(j));
  if (!next) {
    forgetShownJob();
    return;
  }
  history.replaceState(null, "", `#works/${next.id}`);
  await watchJob(next.id);
}

/** The trash above the job list: the finished jobs leave it and their journals are deleted
 * (POST /api/jobs/clear); a build running or queued stays, and so do the tiles they built. */
async function clearJobs() {
  const finished = state.jobs.filter((j) => !jobActive(j)).length;
  if (!finished || state.jobsClearing) return;
  if (!(await confirmClearJobs(finished, state.jobs.length - finished))) return;
  state.jobsClearing = true;
  renderJobList();
  let removed = null;
  try {
    removed = (await api("POST", "/api/jobs/clear"))?.removed || [];
  } catch (err) {
    toast(errorMessage(err), "fail");
  } finally {
    state.jobsClearing = false;
  }
  await refreshJobList();
  await followJobGone();
  if (document.activeElement === document.body || $("jobs-clear").hidden) {
    ($("job-list").querySelector("button") || $("jobs-title")).focus({ preventScroll: true });
  }
  if (removed) toast(t("works.cleared", { n: removed.length }));
}

function confirmClearJobs(finished, running) {
  const dialog = $("jobs-clear-confirm");
  if (dialog.open) return Promise.resolve(false);
  const lines = [t("works.clear_count", { n: finished }), t("works.clear_kept")];
  if (running > 0) lines.push(t("works.clear_running"));
  clear($("jobs-clear-text")).append(...lines.map((line) => h("p", null, line)));
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "clear"), { once: true });
    dialog.showModal();
  });
}

/** The job shown left the list: stop following it and show none. */
function forgetShownJob() {
  if (state.source) {
    state.source.close();
    state.source = null;
  }
  watchToken = {};
  state.jobId = null;
  state.job = null;
  history.replaceState(null, "", "#works");
  renderJob();
  renderJobList();
}

const percentFormats = new Map();
const clockFormats = new Map();

/** The download rate in the engine message of a step that downloads, in MB/s: Imagery's
 * "… (1392 req/s, 21.6 MB/s)" (build.py textures_progress_message), the OSM layers of Data
 * "+46+006: 2 of 4 back: airports, roads (1.4 MB/s)" (sources/osm.py osm_progress_message);
 * null without, which is what a tile still waiting for the server has. */
export function downloadRate(message) {
  const m = /\b(\d+(?:\.\d+)?) MB\/s\)/.exec(String(message || ""));
  return m ? Number(m[1]) : null;
}

/** What the relief step does where its line gives no rate: a file about to arrive, or the relief
 * being read (build.py dem_downloading_message, dem_reading_message). The page kept the last
 * download's rate over the 45 s a USGS file of 430 MB took to read, and a user took the relief
 * for stuck (2026-09-29). */
export function reliefPhase(message) {
  const m = /: elevation, (?:.*, )?(downloading|reading)\b/.exec(String(message || ""));
  if (!m) return null;
  return m[1] === "reading" ? t("works.relief_reading") : t("works.relief_downloading");
}

/** "42 %" in French, "42%" in English; rounded down, so that 100 % means finished. */
function fmtPercent(fraction) {
  const lang = language();
  if (!percentFormats.has(lang)) percentFormats.set(lang, new Intl.NumberFormat(lang === "fr" ? "fr-FR" : "en-US", { style: "percent", maximumFractionDigits: 0 }));
  return percentFormats.get(lang).format(Math.floor(clamp01(fraction) * 100) / 100);
}

/** The time of day of a log line (every line of a job is from the same build). */
function fmtClock(epochSeconds) {
  const lang = language();
  if (!clockFormats.has(lang)) clockFormats.set(lang, new Intl.DateTimeFormat(lang === "fr" ? "fr-FR" : "en-US", { timeStyle: "medium" }));
  return clockFormats.get(lang).format(new Date(epochSeconds * 1000));
}

function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

function setAttr(el, name, value) {
  const v = String(value);
  if (el.getAttribute(name) !== v) el.setAttribute(name, v);
}

/** The job panel, built once per job (and language) and then updated in place: rebuilt on every
 * event, it closed the log, lost its scroll, dropped tooltips and the focus of Stop. */
let jobView = null;
let renderTimer = 0;
let lastRender = 0;
let clockTimer = 0;
const RENDER_EVERY_MS = 250;

/** Draw the job panel at most four times a second; it draws the state as it is then. */
function scheduleRenderJob() {
  if (renderTimer) return;
  renderTimer = setTimeout(renderJob, Math.max(0, lastRender + RENDER_EVERY_MS - Date.now()));
}

function renderJob() {
  clearTimeout(renderTimer);
  renderTimer = 0;
  lastRender = Date.now();
  planMap?.jobChanged(); // the tiles being built, on the Plan's map
  const box = $("job-detail");
  const job = state.job;
  if (!job) {
    clear(box).append(h("p", { class: "placeholder" }, t("works.empty")));
    return;
  }
  if (!jobView || jobView.id !== job.id || jobView.lang !== language() || !box.contains(jobView.root)) {
    jobView = buildJobView(box, job, jobView);
  }
  updateJobView(jobView, job);
  if (!clockTimer) {
    clockTimer = setInterval(() => {
      if (state.screen === "works" && state.job && jobView?.id === state.job.id && jobView.root.isConnected && jobActive(state.job)) {
        updateClock(jobView, state.job);
        advanceSteps(state.job);
        updateTileRows(jobView, state.job);
      }
    }, 1000);
  }
}

function logAtBottom(pre) {
  return pre.scrollHeight - pre.scrollTop - pre.clientHeight <= 4;
}

function buildJobView(box, job, previous) {
  // The same job drawn again (another language, the job clicked again): the log stays as it was.
  const same = previous && previous.id === job.id;
  const carry = same ? { open: previous.logDetails.open, follow: previous.logFollow, top: previous.logPre.scrollTop } : null;
  const v = { id: job.id, lang: language(), status: null, cells: new Map(), tileRows: new Map(), activity: new Map(), tileNames: null, errorsKey: null, report: undefined, logLines: [], logFollow: carry ? carry.follow : true, logTop: carry && !carry.follow ? carry.top : null, elapsedShown: null };

  v.pill = h("span", { class: "job-pill" });
  v.meta = h("span", { class: "help num" });
  v.stop = h("button", { type: "button", class: "btn btn-danger", onclick: cancelJob }, t("works.stop"));
  // A build that failed or was stopped offered nothing but a Retry buried in an error card, and
  // only for the handful of codes that carry action "retry" (a user, 2026-09-20).
  v.again = h("button", { type: "button", class: "btn", title: t("works.again_help"), onclick: retryJob }, t("works.again"));
  const head = h("div", { class: "job-head" }, h("h2", null, t("works.job", { id: job.id })), v.pill, v.meta, h("span", { class: "spacer" }), v.again, v.stop);

  v.progress = h("b");
  v.elapsed = h("b");
  v.eta = h("b");
  v.rate = h("b");
  v.rateItem = h("span", null, `${t("works.rate")} `, v.rate);
  // The numbers of the header are the whole job's: their labels say so in a tooltip.
  const helped = (label, help, value) => h("span", { title: help }, h("span", { class: "has-help" }, label), " ", value);
  v.etaItem = helped(t("works.eta"), t("works.eta_help"), v.eta);
  const stats = h("div", { class: "job-stats" },
    helped(t("works.progress"), t("works.progress_help"), v.progress),
    helped(t("works.elapsed"), t("works.elapsed_help"), v.elapsed),
    v.etaItem,
    v.rateItem);
  v.barFill = h("span");
  v.bar = h("div", { class: "progress progress-total", role: "progressbar", "aria-label": t("works.progress_help"), "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": 0 }, v.barFill);
  v.phase = h("p", { class: "job-phase", hidden: true });
  v.rows = h("div", { class: "tile-rows" });
  v.rowsNote = h("p", { class: "help works-rows-note", hidden: true }, t("works.search_rows_none"));
  v.errors = h("div", { class: "job-errors" });

  v.logSummary = h("summary");
  v.logPre = h("pre", { tabindex: 0 });
  v.logDetails = h("details", { class: "log" }, v.logSummary, v.logPre);
  v.logPre.addEventListener("scroll", () => {
    if (v.logDetails.open) v.logFollow = logAtBottom(v.logPre);
  });
  v.logDetails.addEventListener("toggle", () => {
    if (v.logDetails.open && v.logFollow) v.logPre.scrollTop = v.logPre.scrollHeight;
  });
  v.reportBox = h("div", { class: "job-report" });

  v.root = h("div", { class: "job-view" }, head, stats, v.bar, v.phase, v.rowsNote, v.rows, v.errors, v.logDetails, v.reportBox);
  clear(box).append(v.root);
  if (carry?.open) v.logDetails.open = true;
  return v;
}

/** What the build takes its heights from, for the line under a job's title. */
function reliefWords(relief) {
  if (relief === "copernicus") return t("works.relief_cop30");
  if (relief === "usgs") return t("works.relief_usgs");
  if (relief === "usgs1") return t("works.relief_usgs1");
  if (relief === "canada") return t("works.relief_canada");
  if (relief === "south_america") return t("works.relief_anadem");
  if (relief === "vf30") return t("works.relief_vf30");
  if (relief === "vf90") return t("works.relief_vf90");
  if (relief === "file") return t("works.relief_file");
  if (relief === "xplane") return t("works.relief_xplane");
  return "";  // an older engine says nothing, and the line keeps its other parts
}

function updateJobView(v, job) {
  const active = jobActive(job);
  // a cell drawn anew (another job, another language) never says the pointer left the old one
  if (stepTip.cell && !stepTip.cell.root.isConnected) hideStepTip();
  if (v.status !== job.status) {
    clear(v.pill).append(jobStatusPill(job.status));
    v.status = job.status;
  }
  // What was read, not only what was chosen. A user built Banff with "Canada's lidar relief",
  // watched it through without an error, and got Copernicus: the lidar has not flown there, the
  // composite quietly falls back, and this line named his choice back at him (2026-09-20).
  const missing = decisionCounts(job).get("DEM_OVERLAY_UNAVAILABLE") || 0;
  const gap = !missing
    ? ""
    : missing === 1
      ? t("works.relief_gap_one")
      : t("works.relief_gap", { n: fmtInt(missing) });
  const chosen = reliefWords(job.relief);
  const relief = [
    chosen && gap ? `${chosen} (${gap})` : chosen,
    job.relief_own ? t("works.relief_own") : "",
  ].filter(Boolean).join(" + ");
  const profile = job.profile ? t("works.profile", { name: job.profile }) : "";
  const parts = [`${job.provider || ""} ${jobLevel(job)}`, profile, relief, job.install ? t("works.install") : t("works.no_install")];
  setText(v.meta, parts.filter(Boolean).join(" · "));
  const waiting = job.status === "queued";
  v.stop.hidden = !active;
  setText(v.stop, waiting ? t("works.unqueue") : t("works.stop"));
  // Nothing to redo in a build that finished with everything built.
  v.again.hidden = active || (job.status === "done" && !(job.errors || []).length);

  const progress = jobProgress(job);
  setText(v.progress, fmtPercent(progress));
  updateClock(v, job);
  v.etaItem.hidden = !active || waiting;
  if (active && !waiting) {
    setText(v.eta, etaWords(job.stats));
  }
  const st = job.stats || {};
  const rate = [];
  if (active && st.req_per_s) rate.push(`${fmtInt(st.req_per_s)} req/s`);
  if (active && st.mb_per_s) rate.push(fmtMbps(st.mb_per_s));
  v.rateItem.hidden = !rate.length;
  setText(v.rate, rate.join(" · "));
  const pct = Math.floor(progress * 100);
  setAttr(v.bar, "aria-valuenow", pct);
  setAttr(v.bar, "class", `progress progress-total progress-${active ? "running" : job.status === "done" ? "done" : job.status === "failed" ? "failed" : "cancelled"}`);
  v.barFill.style.width = `${pct}%`;

  const dataPhase = active && st.phase === "data";
  // a build cut short left files the next one reads again before reusing them: minutes on a hard
  // disk, which stood at 0 % without a word (review of 0.1.19)
  const check = active && st.phase === "check" && st.check && st.check.done < st.check.total ? st.check : null;
  v.phase.hidden = !dataPhase && !check && !waiting;
  if (waiting) {
    setText(v.phase, t("works.queued_note"));
  } else if (check) {
    setText(v.phase, t("works.phase_check", { done: fmtInt(check.done), total: fmtInt(check.total) }));
  } else if (dataPhase) {
    const n = dataPhaseTiles(job);
    setText(v.phase, n ? t("works.phase_data", { n: fmtInt(n) }) : t("works.phase_data_any"));
  }

  updateTileRows(v, job);
  updateErrors(v, job, active);
  updateLog(v, job, active);
  if (v.report !== job.report) {
    clear(v.reportBox);
    if (job.report) v.reportBox.append(renderReport(job));
    v.report = job.report;
  }
}

/** Elapsed, ticking every second while the job runs; a figure from the engine that arrives a
 * little late never sets the clock back. */
function updateClock(v, job) {
  let seconds = jobElapsed(job);
  if (jobActive(job) && seconds != null) {
    if (v.elapsedShown != null && seconds < v.elapsedShown) seconds = v.elapsedShown;
    v.elapsedShown = seconds;
  }
  setText(v.elapsed, fmtDuration(seconds));
}

function updateTileRows(v, job) {
  const tiles = job.tiles || [];
  const names = tiles.map((x) => x.tile).join(" ");
  if (names !== v.tileNames) {
    clear(v.rows);
    v.cells.clear();
    v.tileRows = new Map();
    v.activity = new Map();
    v.tileNames = names;
    for (const tile of tiles) {
      const steps = h("div", { class: "steps" });
      for (const s of STEPS) {
        const cell = buildStepCell(tile.tile, s);
        v.cells.set(`${tile.tile}|${s}`, cell);
        steps.append(cell.root);
      }
      // The line of what the tile is doing, under its steps (updateActivity, tileActivity), is set
      // aside: too much to read on every tile (a user, 2026-10-02). To bring it back, take the two
      // commented lines below instead of the row without it, and the commented updateActivity
      // further down. It kept its place in every row, a no-break space while nothing of the tile
      // ran: shown only while a step ran, it had made each row grow and shrink (2026-10-02).
      // const activity = h("div", { class: "tile-activity" }, "\u00a0");
      // const row = h("div", { class: "tile-row" }, h("span", { class: "tile-name" }, tile.tile), steps, activity);
      const row = h("div", { class: "tile-row" }, h("span", { class: "tile-name" }, tile.tile), steps);
      v.tileRows.set(tile.tile, row);
      // v.activity.set(tile.tile, activity);
      v.rows.append(row);
    }
  }
  // the Works search keeps the rows of the tiles it names; the job's own numbers stay whole
  const query = state.worksSearch || "";
  let kept = 0;
  for (const [name, row] of v.tileRows) {
    const keep = tileMatches(name, query);
    if (row.hidden === keep) row.hidden = !keep;
    if (keep) kept += 1;
  }
  v.rowsNote.hidden = !(query.trim() && tiles.length && !kept);
  for (const tile of tiles) {
    for (const s of STEPS) updateStepCell(v.cells.get(`${tile.tile}|${s}`), job, tile, s);
    // updateActivity(v.activity.get(tile.tile), job, tile); (set aside, 2026-10-02: see above)
  }
}

/** The line under a tile's steps: "Terrain: meshing the terrain, about 10 s to go". */
function updateActivity(line, job, tile) {
  if (!line) return;
  const parts = tileActivity(job, tile);
  const key = parts.map((p) => `${p.step}|${p.words}`).join("\n");
  if (line.dataset.key === key) return;
  line.dataset.key = key;
  clear(line);
  parts.forEach((p, i) => {
    if (i) line.append(" · ");
    line.append(h("span", { class: "activity-step" }, STEP_KEYS[p.step]()), t("works.activity_sep"), p.words);
  });
  // empty, it keeps its height; on one line, cut by an ellipsis in a narrow window, whole in the
  // tooltip
  if (!parts.length) line.append("\u00a0");
  line.title = parts.length ? line.textContent : "";
}

/**
 * The steps' own tooltip, one for the page. The system's cannot change its words without hiding
 * and showing again, and a running step's words, a percentage and a rate, change at nearly every
 * redraw: it blinked and could not be read, then, kept still under the pointer, it showed words
 * gone stale (a user, 2026-10-02). This one changes its words in place (updateStepCell). It shows
 * once the pointer has rested on a cell for TIP_DELAY_MS, as the system's does, and follows it
 * like the map's (map.js showTip). The step then what it does (stepTipLines), in two lines of a
 * fixed size while the step is at work, its words changing; fitted to its words before the step
 * starts and once it ends (fillStepTip, the same user).
 */
const stepTip = { el: null, lines: [], cell: null, timer: 0, x: 0, y: 0 };
const TIP_DELAY_MS = 500;

function placeStepTip() {
  const el = stepTip.el;
  // under and right of the pointer, kept inside the window: above it near the bottom edge
  const room = 8;
  const x = Math.max(room, Math.min(stepTip.x + 14, innerWidth - el.offsetWidth - room));
  const below = stepTip.y + 18;
  const y = below + el.offsetHeight + room > innerHeight ? Math.max(room, stepTip.y - el.offsetHeight - 10) : below;
  el.style.left = `${x}px`;
  el.style.top = `${y}px`;
}

function fillStepTip(c) {
  setText(stepTip.lines[0], c.tip[0]);
  setText(stepTip.lines[1], c.tip[1]);
  // The fixed size is for a step at work, whose words change; the words of a step not started or
  // ended stay put, and its bubble fits them (a user, 2026-10-02: it was as big then as while the
  // step ran).
  const atWork = c.status === "running" || c.status === "waiting";
  if (stepTip.el.classList.contains("is-at-work") !== atWork) {
    stepTip.el.classList.toggle("is-at-work", atWork);
    if (!stepTip.el.hidden) placeStepTip();
  }
}

function showStepTip(c) {
  if (!stepTip.el) {
    stepTip.lines = [h("div", { class: "step-tip-line" }), h("div", { class: "step-tip-line" })];
    stepTip.el = h("div", { class: "step-tip", role: "tooltip", hidden: true }, stepTip.lines);
    document.body.append(stepTip.el);
  }
  fillStepTip(c);
  stepTip.el.hidden = false;
  placeStepTip();
}

function hideStepTip() {
  clearTimeout(stepTip.timer);
  stepTip.cell = null;
  if (stepTip.el) stepTip.el.hidden = true;
}

export function buildStepCell(tileName, s) {
  const c = { status: null, tip: ["", ""] };
  c.dot = h("span", { class: "dot dot-pending" });
  c.fill = h("span");
  c.bar = h("div", { class: "progress step-bar progress-pending", role: "progressbar", "aria-label": `${tileName} ${STEP_KEYS[s]()}`, "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": 0 }, c.fill);
  c.state = h("span", { class: "step-state" });
  c.detail = h("span", { class: "step-detail" });
  const follow = (ev) => {
    stepTip.x = ev.clientX;
    stepTip.y = ev.clientY;
  };
  const enter = (ev) => {
    follow(ev);
    clearTimeout(stepTip.timer);
    stepTip.cell = c;
    stepTip.timer = setTimeout(() => {
      if (stepTip.cell === c) showStepTip(c);
    }, TIP_DELAY_MS);
  };
  const move = (ev) => {
    follow(ev);
    if (stepTip.cell === c && stepTip.el && !stepTip.el.hidden) placeStepTip();
  };
  const leave = () => {
    if (stepTip.cell === c) hideStepTip();
  };
  c.root = h("div", { class: "step step-pending", onpointerenter: enter, onpointermove: move, onpointerleave: leave }, h("div", { class: "step-label" }, c.dot, h("span", { class: "step-name" }, STEP_KEYS[s]())), c.bar, h("div", { class: "step-text" }, c.state, c.detail));
  return c;
}

/**
 * What the cell of step `s` of a tile shows: its status for the eye (`status`, the class of its dot
 * and bar), the bar's width in whole percent (`pct`), a few plain words (`text`, `detail`) and a
 * tooltip line (`help`). Exported for the tests.
 *
 * - pending: empty; `not_started` once the job ended;
 * - running: the step's fraction, "42 %" (or "running" at 0); what it does is in the tooltip, the
 *   engine's message (the tile's line that said it, `tileActivity`, is set aside since 2026-10-02);
 * - waiting: the step's fraction in the bar, "waiting" (its share in the tooltip): some of its rows
 *   did their work, the others wait for their turn (the dot does not pulse);
 * - done, hit, failed: full;
 * - skipped, cancelled: how far its rows got (by count: 1 for a row that ended with a result, its
 *   fraction for one stopped while running), dashed;
 * - stopped: a step an older engine still calls running or waiting after the job ended (the
 *   current engine says skipped or cancelled then), shown like cancelled.
 */
export function stepView(job, tile, s) {
  const step = tile?.steps?.[s] || emptyStep();
  const nodes = Object.values(step.nodes || {});
  const active = jobActive(job);
  let status = step.status || "pending";
  if ((status === "running" || status === "waiting") && !active) status = "stopped";
  if (status === "pending" && !active) status = "not_started";
  const word = () => (STATE_KEYS[status] ? STATE_KEYS[status]() : status);
  let width = 0;
  let text = null;
  let detail = "";
  let help = "";
  if (s === "install" && job && !job.install && !nodes.length && ["skipped", "pending", "not_started"].includes(status)) {
    status = "skipped";
    text = t("works.no_install");
  } else if (status === "running") {
    width = clamp01(step.fraction);
    text = width > 0 ? fmtPercent(width) : word();
    // A step that downloads shows its rate beside it, as in 0.1.19: a user missed it once the
    // tile's line that said it (tileActivity) was set aside (2026-10-02). The rest of what it is
    // doing is in the tooltip, the engine's whole line: a cell holds a word and a rate, and a
    // phrase was cut in it (a user, 2026-09-30).
    const rate = downloadRate(step.message);
    if (rate) detail = fmtMbps(rate);
    help = step.message || "";
  } else if (status === "pending" && s === "imagery") {
    // why it waits is said in the tooltip
    help = imageryWait(job, tile) || "";
  } else if (status === "waiting") {
    // the word alone, its share in the bar and the tooltip: "waiting · 36 %" was cut in the
    // narrowest window (2026-09-30)
    width = clamp01(step.fraction);
    help = width > 0 ? `${fmtPercent(width)} · ${t("works.waiting_help")}` : t("works.waiting_help");
  } else if (status === "done") {
    width = 1;
    if (step.wall_s >= 1) detail = fmtDuration(step.wall_s);
  } else if (status === "hit") {
    width = 1;
    help = t("works.hit_help");
  } else if (status === "failed") {
    width = 1;
    const err = (job?.errors || []).find((e) => e.tile === tile.tile && (e.step ?? e.stage) === s);
    if (err) help = `${err.code}: ${codeWords(err)[0]}`;
  } else if (status === "skipped" || status === "cancelled" || status === "stopped") {
    width = nodes.length ? nodes.reduce((sum, n) => sum + (n.status === "done" || n.status === "hit" ? 1 : n.status === "running" || n.status === "cancelled" ? clamp01(n.fraction) : 0), 0) / nodes.length : 0;
    if (status === "skipped") help = t("works.skipped_help");
  }
  // The engine rounds what it sends to four decimals: that noise never shows as a percent less.
  const pct = Math.min(100, Math.floor(width * 100 + 0.01));
  return { status, pct, text: text ?? word(), detail, help };
}

/** Why a tile's Imagery waits once its Coast is done: for the tile's DSF, which lists its images
 * (Assembly), or for the images of another tile (one tile downloads at a time). "pending" alone
 * said nothing for a long while (a user on Windows, 2026-09-15). Null when it does not wait. */
function imageryWait(job, tile) {
  if (tile?.steps?.imagery?.status !== "pending") return null;
  const dsf = Object.values(tile?.steps?.assembly?.nodes || {}).find((n) => n?.role === "dsf");
  const other = (job?.tiles || []).find((x) => x && x.tile !== tile?.tile && x.steps?.imagery?.status === "running");
  if (dsf && (dsf.status === "running" || dsf.status === "waiting")) return t("works.waits_dsf");
  if (other) return t("works.waits_images", { tile: other.tile });
  return null;
}

/** The words of a running node: what it does, from its role, and from the engine's line where it
 * counts something (OSM layers, relief bytes, images). The lines are the engine's
 * (`osm_progress_message`, `dem_downloading_message`, `textures_progress_message`). */
function nodeWords(n, message) {
  const line = String(message || "");
  // whatever the step, its tile's replaced clouds laid again before it ends (build.py
  // `_clouds_before_done`): its role's words said "putting the tile together" for the 12 s they
  // took (a user, 2026-11-07)
  const clouds = /laying its clouds again: (\d+) of (\d+) textures/.exec(line);
  if (clouds) return t("works.act_clouds", { done: fmtInt(Number(clouds[1])), total: fmtInt(Number(clouds[2])) });
  switch (n.role) {
    case "osm": {
      const back = /: (\d+) of (\d+) back\b/.exec(line);
      if (back) return t("works.act_osm_layers", { n: back[1], total: back[2] });
      if (/waiting for the map data server/.test(line)) return t("works.act_osm_waiting");
      return t("works.act_osm");
    }
    case "dem": {
      const got = /downloading file \d+, (\d+)(?: of (\d+))? MB/.exec(line);
      if (got && got[2]) return t("works.act_relief_downloading_of", { got: fmtInt(Number(got[1])), size: fmtInt(Number(got[2])) });
      if (got) return t("works.act_relief_downloading_got", { got: fmtInt(Number(got[1])) });
      return reliefPhase(line) || t("works.relief_reading");
    }
    case "textures": {
      const count = /textures (\d+)\/(\d+)/.exec(line);
      if (!count) return t("works.act_images");
      const words = t("works.act_images_count", { done: fmtInt(Number(count[1])), total: fmtInt(Number(count[2])) });
      return /nothing to download/.test(line) ? `${words}, ${t("works.act_images_cache")}` : words;
    }
    case "put_back": {
      // a tile filed elsewhere put back in its folder (the atelier, step 4): `putBackWords`
      return putBackWords(line);
    }
    default:
      return Object.hasOwn(ROLE_WORDS, n.role) ? ROLE_WORDS[n.role]() : "";
  }
}

/** The words of a tile filed elsewhere put back in its folder, from the engine's line
 * (`putting back: copy 1200000000 of 4100000000 bytes`, build.py `_put_back_tile`): in the
 * Installation cell's tooltip and the tile's line, not a bar of its own (2026-10-05). */
export function putBackWords(line) {
  const got = /putting back: (copy|check) (\d+) of (\d+) bytes/.exec(String(line || ""));
  if (!got) return t("works.act_put_back");
  const done = fmtBytes(Number(got[2]));
  const total = fmtBytes(Number(got[3]));
  return got[1] === "check" ? t("works.act_put_back_check", { done, total }) : t("works.act_put_back_copy", { done, total });
}

/** The words of the nodes that report nothing but their end (their bar moves by their time). */
const ROLE_WORDS = {
  coastline: () => t("works.act_coastline"),
  vectors: () => t("works.act_vectors"),
  mesh: () => t("works.act_mesh"),
  masks: () => t("works.act_masks"),
  xp12: () => t("works.act_xp12"),
  night: () => t("works.act_night"),
  dsf: () => t("works.act_dsf"),
  overlay: () => t("works.act_overlay"),
  pack: () => t("works.act_pack"),
  install: () => t("works.act_install"),
};

/**
 * What a tile is doing now, in words, for the line under its steps: `[{ step, words }]`, one per
 * step that runs, what it does and how far (the rate of a download, the time left of a step that
 * reports nothing). The cells hold a word each: a phrase was cut in them (a user, 2026-09-30).
 * Nothing runs: why its images wait, when they do. Empty once the job is over. Exported for the
 * tests.
 */
export function tileActivity(job, tile, nowMs = Date.now()) {
  if (!jobActive(job) || !tile?.steps) return [];
  const out = [];
  for (const s of STEPS) {
    const step = tile.steps[s];
    if (!step || step.status !== "running") continue;
    const words = stepActivity(step, nowMs);
    if (words) out.push({ step: s, words });
  }
  if (!out.length) {
    const wait = imageryWait(job, tile);
    if (wait) out.push({ step: "imagery", words: wait });
  }
  return out;
}

/** What a running step is doing, in words: the words of its running rows, with the rate of a
 * download when `rate` is asked and the time left of a row that reports nothing; "" when no row
 * runs. The tile's line (tileActivity) and the step's tooltip (stepTipLines) say it. */
function stepActivity(step, nowMs, rate = true, late = overdueNodes(state.job?.stats)) {
  const parts = [];
  for (const [id, n] of Object.entries(step?.nodes || {})) {
    if (n.status !== "running") continue;
    const line = step.messageNode === id || !step.messageNode ? step.message : "";
    let words = nodeWords(n, line);
    const mbps = rate && (n.role === "osm" || n.role === "dem" || n.role === "textures") ? downloadRate(line) : null;
    if (mbps) words += `, ${fmtMbps(mbps)}`;
    const started = finite(n.startedMs);
    const weight = finite(n.weight) ?? 0;
    // past its time whatever it reported: the "longer than usual" of a step that never moved
    // also for one that said 3 % and then nothing (2026-10-18)
    if (late.has(id)) words += `, ${t("works.act_longer")}`;
    else if (clamp01(n.fraction) === 0 && started != null && weight > 0) {
      const elapsed = (nowMs - started) / 1000;
      if (weight - elapsed >= 3) words += `, ${t("works.act_left", { time: fmtEstimate(weight - elapsed) })}`;
      else if (elapsed > 1.5 * weight && elapsed >= 5) words += `, ${t("works.act_longer")}`;
    }
    if (words) parts.push(words);
  }
  return parts.join(" · ");
}

/**
 * The two lines of a step's tooltip (stepTip): the step and how far it is, as its cell says it,
 * then what it is doing in words, or why it waits, what went wrong, what the step holds. A small
 * bubble of two lines, of a fixed size (a user, 2026-10-02): the engine's own line, in English and
 * up to some eighty characters, did not fit it, and stays in serve.log. Exported for the tests.
 */
export function stepTipLines(job, tile, s, nowMs = Date.now()) {
  const { status, text, detail, help } = stepView(job, tile, s);
  const first = `${STEP_KEYS[s]()} · ${text}${detail ? ` · ${detail}` : ""}`;
  // the rate is on the first line already
  const second = (status === "running" ? stepActivity(tile?.steps?.[s], nowMs, false) : help) || STEP_HELP[s]?.() || "";
  return [first, second];
}

/** The running steps move on the clock between two events: a step that reports nothing moves by
 * its time, and the words say the time it has left. Exported for the tests. */
export function advanceSteps(job, nowMs = Date.now()) {
  for (const tile of job?.tiles || []) {
    for (const s of STEPS) {
      const step = tile?.steps?.[s];
      if (step && step.status === "running") refreshStep(step, nowMs);
    }
  }
}

/** What a read does not carry, kept from the page's copy: a node that runs keeps the start the page
 * saw first (its `started` entry, or an earlier read), and a step keeps the last line of its node
 * that still runs, which the state does not hold; then the running steps move on to now. An answer
 * that came late moved their bars back by the time it took (the tests' replay, 2026-09-30), and a
 * read left "Imagery: images" until the next line. Exported for the tests. */
export function keepLive(fresh, previous, nowMs = Date.now()) {
  const known = new Map();
  const lines = new Map();
  for (const tile of previous?.tiles || []) {
    for (const s of STEPS) {
      const step = tile?.steps?.[s];
      for (const [id, n] of Object.entries(step?.nodes || {})) {
        if (n.status === "running" && finite(n.startedMs) != null) known.set(id, n.startedMs);
      }
      if (step?.message && step.messageNode) lines.set(`${tile.tile}|${s}`, [step.messageNode, step.message]);
    }
  }
  for (const tile of fresh?.tiles || []) {
    for (const s of STEPS) {
      const step = tile?.steps?.[s];
      for (const [id, n] of Object.entries(step?.nodes || {})) {
        const before = known.get(id);
        if (n.status !== "running" || before == null) continue;
        n.startedMs = finite(n.startedMs) == null ? before : Math.min(n.startedMs, before);
      }
      const line = lines.get(`${tile.tile}|${s}`);
      if (step && !step.message && line && step.nodes?.[line[0]]?.status === "running") [step.messageNode, step.message] = line;
    }
  }
  advanceSteps(fresh, nowMs);
}

/** What a step holds, where its name says less than it does. Data held the map data, the relief and
 * the tracing, and a user took its minutes for downloading (2026-09-25); split on 2026-09-26 so that
 * OSM, two seconds from the library, is no longer hidden behind twenty of relief, the tracing
 * joining Terrain, which it feeds. */
export const STEP_HELP = { osm: () => t("step.osm_help"), terrain: () => t("step.terrain_help") };

/** One step of a tile: a thin bar for every status, then what it is doing in plain words.
 * Exported, with buildStepCell, for the tests. */
export function updateStepCell(c, job, tile, s) {
  if (!c) return;
  const { status, pct, text, detail } = stepView(job, tile, s);
  const changed = c.status !== status;
  if (changed) {
    c.root.className = `step step-${status}`;
    c.dot.className = `dot dot-${status}`;
    c.bar.className = `progress step-bar progress-${status}`;
    c.status = status;
  }
  c.fill.style.width = `${pct}%`;
  setAttr(c.bar, "aria-valuenow", pct);
  setAttr(c.bar, "aria-valuetext", detail ? `${text}, ${detail}` : text);
  setText(c.state, text);
  setText(c.detail, detail);
  c.tip = stepTipLines(job, tile, s);
  // The page's own tooltip (stepTip), not the system's `title`, which blinked: its words change in
  // place while it shows.
  if (stepTip.cell === c && stepTip.el && !stepTip.el.hidden) fillStepTip(c);
}

function updateErrors(v, job, active) {
  const errors = job.errors || [];
  const key = `${active}|${errors.map((e) => `${e.code}|${e.tile}|${e.step ?? e.stage}|${e.message}`).join("\n")}`;
  if (key === v.errorsKey) return;
  v.errorsKey = key;
  clear(v.errors);
  if (!errors.length) return;
  v.errors.append(
    h("h3", { class: "section-title" }, `${t("works.errors")} (${errors.length})`),
    h("div", { class: "error-list" }, errors.map((e) => errorCard(e, { onRetry: active ? null : retryJob }))),
  );
}

/** The log is never rebuilt: new lines are appended, lines past the last 500 leave the top, it
 * stays open or closed as the user left it, and it follows new lines only when scrolled to the end. */
function updateLog(v, job, active) {
  const log = Array.isArray(job.log) ? job.log : [];
  v.logDetails.hidden = !(log.length || active);
  setText(v.logSummary, t("works.log", { n: fmtInt(log.length) }));
  const { drop, add } = logDelta(v.logLines, log);
  if (!drop && !add.length) return;
  const pre = v.logPre;
  if (drop) {
    const before = pre.scrollHeight;
    for (let i = 0; i < drop && pre.firstChild; i += 1) pre.firstChild.remove();
    v.logLines.splice(0, drop);
    if (!v.logFollow) pre.scrollTop -= before - pre.scrollHeight;
  }
  if (add.length) {
    const lines = document.createDocumentFragment();
    for (const line of add) {
      const time = line.at != null ? fmtClock(line.at) : line.ts != null ? `+${fmtDuration(line.ts)}` : "";
      lines.append(h("span", { class: `lvl-${line.level}` }, `${[time, line.tile, line.message].filter(Boolean).join(" ")}\n`));
    }
    pre.append(lines);
    v.logLines.push(...add);
  }
  if (v.logTop != null) {
    pre.scrollTop = v.logTop;
    v.logTop = null;
  } else if (v.logFollow) pre.scrollTop = pre.scrollHeight;
}

function renderReport(job) {
  const rep = job.report;
  const per = Object.fromEntries(STEPS.map((s) => [s, { hits: 0, built: 0, failed: 0, seconds: 0, written: 0, downloaded: 0 }]));
  // What each step really wrote on the disk and received from the network, measured as the build
  // ran, not worked out before (a user, 2026-10-16); a report of an earlier version has neither.
  const measured = (rep.tiles || []).some((tile) => (tile.nodes || []).some((node) => node.written !== undefined));
  for (const tile of rep.tiles || []) {
    for (const node of tile.nodes || []) {
      const s = stepOfNode(node.id, node.role);
      if (!s) continue;
      if (node.status === "hit") per[s].hits += 1;
      else if (node.status === "built") per[s].built += 1;
      else if (node.status === "failed") per[s].failed += 1;
      per[s].seconds += node.wall_s || 0;
      per[s].written += node.written || 0;
      per[s].downloaded += node.downloaded || 0;
    }
  }
  const bytes = (n) => (!measured ? "—" : n ? fmtBytes(n) : "0");
  const table = h("table", null,
    h("thead", null, h("tr", null, h("th", null, t("works.report_step")), h("th", null, t("works.report_hits")), h("th", null, t("works.report_built")), h("th", null, t("works.report_failed")), h("th", null, t("works.report_time")), h("th", null, t("works.report_written")), h("th", null, t("works.report_downloaded")))),
    h("tbody", null, STEPS.map((s) => h("tr", null, h("td", null, STEP_KEYS[s]()), h("td", null, fmtInt(per[s].hits)), h("td", null, fmtInt(per[s].built)), h("td", null, fmtInt(per[s].failed)), h("td", null, fmtDuration(per[s].seconds)), h("td", null, bytes(per[s].written)), h("td", null, bytes(per[s].downloaded))))));
  const sum = (field) => STEPS.reduce((total, s) => total + per[s][field], 0);

  const counts = decisionCounts(job);
  const decisions = h("ul", { class: "decisions" });
  for (const [code, fn] of Object.entries(DECISION_KEYS)) {
    decisions.append(h("li", null, h("span", null, fn()), h("b", null, fmtInt(counts.get(code) || 0))));
  }
  for (const [code, n] of counts) {
    if (code in DECISION_KEYS) continue;
    const words = Object.hasOwn(EXTRA_DECISION_KEYS, code) ? h("span", { title: code }, EXTRA_DECISION_KEYS[code]()) : h("code", null, code);
    decisions.append(h("li", null, words, h("b", null, fmtInt(n))));
  }
  const totals = reportTotals(job);
  // Whether the hand-made patches were read, and which: a build said nothing about them, so a
  // tile built with its patches looked exactly like one built without (a user, 2026-09-20).
  const patched = (rep.tiles || []).filter((tile) => (tile.patches || []).length);
  const patchWords = patched.length
    ? h("span", { title: patched.map((tile) => `${tile.tile}\n  ${tile.patches.join("\n  ")}`).join("\n") },
        patched.map((tile) => `${tile.tile} (${fmtInt(tile.patches.length)})`).join(", "))
    : t("works.patches_none");
  const summary = kv([
    [t("works.patches"), patchWords, patched.length ? null : "help"],
    [t("works.report_hits"), fmtInt(rep.hits)],
    [t("works.report_built"), fmtInt(rep.built)],
    [t("works.report_failed"), fmtInt(rep.failed), rep.failed ? "fail" : null],
    [t("works.elapsed"), fmtDuration(rep.elapsed_s)],
    [t("works.size"), totals.bytes != null ? fmtBytes(totals.bytes) : "—"],
    [t("works.written_total"), bytes(sum("written"))],
    [t("works.downloaded_total"), bytes(sum("downloaded"))],
    [t("step.install"), job.install ? `${fmtInt(totals.installed)} / ${fmtInt(totals.tiles)}` : t("works.no_install")],
  ]);
  // Built only: the tiles are on the disk, not in X-Plane. A user looked for a way to "import"
  // them, and found the Ortho4XP import instead (2026-09-17). A tile X-Plane shows stays in it when
  // it is built again (its folder is the one X-Plane reads), and the line said "not in X-Plane yet"
  // of tiles it showed (a user, 2026-10-16): it speaks only of the folders the Library does not show
  // in X-Plane.
  const platform = state.status?.platform || "";
  const shown = new Set(libraryTiles(state.library).filter((e) => e.installed).map((e) => folderKey(e.path || "", platform)));
  const outside = (rep.tiles || []).filter((tile) => tile.pack_dir && !shown.has(folderKey(tile.pack_dir, platform)));
  const notInstalled = !job.install && rep.failed === 0 && outside.length
    ? h("p", { class: "report-note" },
        t("works.not_installed_yet"),
        " ",
        h("button", { type: "button", class: "btn", onclick: () => showScreen("library") }, t("works.open_library")))
    : null;
  return h("section", { class: "report" },
    h("div", { class: "report-grid" },
      h("h3", { class: "report-title" }, t("works.report")),
      h("h3", { class: "report-title-decisions" }, t("works.decisions")),
      h("div", { class: "report-summary" }, summary),
      h("div", { class: "report-steps" }, table),
      h("div", { class: "report-decisions" }, decisions)),
    notInstalled);
}

async function cancelJob() {
  if (!state.jobId) return;
  const waiting = state.job?.status === "queued";
  try {
    await api("POST", `/api/jobs/${encodeURIComponent(state.jobId)}/cancel`);
    toast(waiting ? t("works.unqueued") : t("works.cancelled"));
  } catch (err) {
    toast(errorMessage(err), "fail");
  }
}

async function retryJob() {
  if (!state.jobId) return;
  if (!(await askedBeforeBuild())) return;
  try {
    const res = await api("POST", `/api/jobs/${encodeURIComponent(state.jobId)}/retry`, { queue: true });
    if (res?.queue_position > 0) {
      // It waits for the build under way: the job shown stays, the list shows the new one.
      toast(t("works.retry_queued"));
      await refreshJobList();
      return;
    }
    toast(t("works.retried"));
    const id = res && res.job_id ? res.job_id : state.jobId;
    history.replaceState(null, "", `#works/${id}`);
    await refreshJobList();
    await watchJob(id);
  } catch (err) {
    const d = errorDetail(err);
    if (d?.code === "SYS_TILE_IN_BUILD") toast(t("works.retry_in_build", { tiles: (d.context?.tiles || []).join(" ") }), "fail");
    else if (d?.code === "SYS_BUSY" && !state.engineOutdated) toast(t("plan.busy_deleting"), "fail");
    else if (err instanceof ApiError && err.status === 409) toast(t("plan.job_running"), "fail");
    else toast(errorMessage(err), "fail");
  }
}

// ------------------------------------------------------------------ Library

/** Rows (`libraryKey`) with a change under way: their buttons stay disabled, across re-renders
 * too, until the engine answers, so a double click never sends a request twice. */
const libraryBusy = new Set();

let libraryTimer = 0;
let sizesTimer = 0;

/** How long the page waits before it asks again for the sizes the engine is measuring. */
export const SIZES_RETRY_MS = 5000;

/** Whether the engine is still measuring the size of a tile of `rows` (`size_pending`): on a hard
 * disk it answers the list at once and measures in the background (a user's Plan and Library
 * waited minutes for these figures, 2026-09-28). */
export function sizesPending(rows) {
  return Array.isArray(rows) && rows.some((r) => r && r.size_pending === true);
}

/** The Library read again in a moment: a build installs its tiles one after the other. */
function loadLibrarySoon() {
  clearTimeout(libraryTimer);
  libraryTimer = setTimeout(loadLibrary, 800);
}

/** The sizes still being measured, asked again in a moment. */
function askSizesAgain() {
  clearTimeout(sizesTimer);
  if (sizesPending(state.library)) sizesTimer = setTimeout(loadLibrarySizes, SIZES_RETRY_MS);
}

/** The list read again for its sizes alone: nothing else changes while the engine measures them.
 * It ran the whole of loadLibrary every five seconds, "Free space"'s measure included, which a hard
 * disk takes minutes over: the measures piled up until nothing answered, and the Plan's colour
 * sliders were rebuilt under the hand (review of 0.1.19, 2026-09-29). */
async function loadLibrarySizes() {
  try {
    const rows = await api("GET", "/api/library");
    state.library = Array.isArray(rows) ? rows : [];
    renderLibrary();
  } catch (_err) {
    // the rows shown stay, and their sizes are asked again in a moment
  }
  askSizesAgain();
}

/** The Library's Clouds cells, by row path, the engine's (``GET /api/clouds``): none when the
 * list does not come. */
async function loadClouds(tiles = null) {
  try {
    if (!tiles) {
      const res = await api("GET", "/api/clouds");
      state.clouds = res?.rows || {};
    } else {
      // the cells of these tiles alone, read again as their work moves on (``GET /api/cloud-searches``)
      const res = await api("GET", `/api/clouds?tiles=${encodeURIComponent(tiles.join(","))}`);
      state.clouds = { ...(state.clouds || {}), ...(res?.rows || {}) };
    }
  } catch (_err) {
    if (!tiles) state.clouds = {};
  }
  renderLibrary();
}

/** What the Library's column says of a tile's clouds: those it holds replaced, those waiting for
 * Apply and those a search found that wait for a look, in this order, or that a search found none;
 * then its search, under way or waiting (``search``, its entry in ``GET /api/cloud-searches``),
 * else the tile's last failure, whatever failed (its search, its clouds' images, an Apply). */
export function cloudsWords(c, search = null) {
  const out = [];
  if (c?.replaced > 0) out.push(t("library.clouds_replaced", { n: fmtInt(c.replaced) }));
  if (c?.to_apply > 0) out.push(t("library.clouds_to_apply", { n: fmtInt(c.to_apply) }));
  if (c?.found > 0) out.push(t("library.clouds_found", { n: fmtInt(c.found) }));
  else if (searchedNone(c)) out.push(t("library.clouds_none_found"));
  if (search) out.push(searchWords(search));
  else if (c?.failed) {
    const [message] = codeText(c.failed.code, c.failed.context) || [c.failed.message || ""];
    out.push(t("library.clouds_failed", { why: message }));
  }
  return out;
}

/** Whether a tile's cell says a search found none: searched, nothing found, replaced or waiting
 * for Apply. Its cell then shows 0 where it shows the clouds found, or it was the cell of a tile
 * never searched (a user, 2026-11-15). */
export function searchedNone(c) {
  return Boolean(c?.searched) && !(c.found > 0) && !(c.replaced > 0) && !(c.to_apply > 0);
}

/** Where a tile Find or Find and apply took is (its entry in ``GET /api/cloud-searches``), as its
 * cell's tooltip says it: its search or its Apply with its phase and share, or its clouds' images
 * being got and how many. */
export function searchWords(entry) {
  if (entry.step === "images") return t("library.applying_images", { n: fmtInt(entry.images || 0) });
  if (entry.step === "apply") return `${t("clouds.task.apply")} ${taskWords(entry)}`;
  return `${t("clouds.task.find")} ${taskWords(entry)}`;
}

/** A tile's step in a word, as the searches line says it beside its name: its search and how far
 * the whole of it is (``share``, the engine's), its clouds' images and how many, or laying and its
 * share (a user's choice, 2026-11-15: in full, four tiles made the line too long; "search" alone
 * said nothing of how far it was). The phase is its cell's tooltip's. */
export function stepWords(entry) {
  if (entry.step === "images") return t("library.step_images", { n: fmtInt(entry.images || 0) });
  if (entry.step === "apply") return `${t("library.step_apply")}${progressWords(entry)}`;
  return `${t("library.step_find")}${progressWords({ progress: entry.share })}`;
}

/** Whether a tile's entry waits for its search's turn, nothing of it running yet. */
export function searchWaits(entry) {
  return entry.step === "find" && entry.phase === "waiting";
}

/** The searches line (``GET /api/cloud-searches``): each tile at work and its step, then how many
 * wait for their turn; "" when none runs or waits. "4 tiles at work" said nothing of what each did
 * (a user, 2026-11-15). */
export function searchesLine(searches) {
  if (!searches?.length) return "";
  const running = searches.filter((s) => !searchWaits(s));
  const waiting = searches.length - running.length;
  const out = running.map((s) => t("library.searches_one", { tile: s.tile, doing: stepWords(s) }));
  if (waiting) out.push(t("library.searches_waiting", { n: fmtInt(waiting) }));
  return `${t("library.searches_head")} ${out.join(" · ")}`;
}

async function loadLibrary() {
  loadClouds();
  watchSearches();
  try {
    const rows = await api("GET", "/api/library");
    state.library = Array.isArray(rows) ? rows : [];
    askSizesAgain();
    renderTilesBuilt(); // the chosen squares a build has just made, or a delete has just taken
    // The status bar counts the same tiles: a build that ends or installs a tile, a tile deleted,
    // show at once there too (a user saw "0 tile(s) in the library" stay after builds, 2026-09-15).
    if (state.status) {
      state.status.library_count = new Set(libraryTiles(state.library).map((e) => e.tile)).size;
      renderStatus();
    }
  } catch (err) {
    // The rows shown stay: "No tile" would be wrong while the engine does not answer.
    toast(errorMessage(err), "fail");
  }
  renderLibrary();
  planMap?.libraryChanged();
  // The Plan offers to go back to the colours of a tile on the disk: a build that just ended, or
  // a tile deleted, changes what it may offer.
  renderTileColours();
  loadDisk(); // a delete or a removal changes what can be freed
}

// ------------------------------------------------------------------ Disk space

/** The folder Disk space is measured in: the data folder, when its disk is there. */
export function dataFolderShown(status) {
  const data = status?.data_dir;
  if (data && data.path) return data.present === false ? null : data.path;
  return status?.home || null;
}

/** GET /api/disk: what "Free space" would give back, measured without deleting anything. */
async function loadDisk() {
  // What "Free space" would give back is measured over the whole store, the downloaded pieces and
  // the relief: only for Disk space, while it shows. Every list of the Library asked for it, from
  // the Plan at the start too, and a user's hard disk measured it for minutes (2026-09-28).
  if (!$("disk-list") || state.screen !== "disk") return;
  state.diskMeasuring = true;
  renderDisk(); // the last figures at once, the builds and filings as they are now
  // the status too: the data folder's disk may have gone or come back since it was read; a disk
  // unplugged with the tab open went unsaid until the page was loaded again (a campaign, 2026-10-24)
  const status = loadStatus();
  try {
    state.disk = await api("GET", "/api/disk");
    state.diskError = null;
  } catch (err) {
    state.disk = null; // an older engine has no such route: the banner asks for a restart
    const found = errorDetail(err);
    state.diskError = found?.code ? found : null; // a cache a newer version made, say
  } finally {
    state.diskMeasuring = false;
  }
  await status;
  renderDisk();
}

/** The sizes a confirmation and the panel show: the unused tile data, with `images` the
 * downloaded image pieces and the map background, with `filed` the cache of the tiles filed
 * outside the atelier, with `apart` the cache's copy of the images of the tiles on another disk
 * or partition, and with `compact` the relief and the mesh kept in a second form. Each choice
 * frees its own line: the image pieces of the filed tiles are theirs, not counted in the images',
 * and a tile filed on another disk has its images counted once. Exported for the tests. */
export function freeSpacePlan(disk, images, relief, filed = false, apart = false, compact = false) {
  const n = (v) => Math.max(0, Number(v) || 0);
  const unused = n(disk?.unused_bytes);
  // the atelier's tiles' copies of the store's own files, made one file whatever the choices: a
  // tile brought back from another disk held its photos twice, 358 GB for a user (2026-10-25)
  const doubles = n(disk?.doubles_bytes);
  // the relief and the mesh in Ortho4XP's form beside the engine's, which older versions read:
  // 90 GB and 272 GB of a user's cache (2026-10-23). They go once the cache is compacted, which
  // only the user decides: a compaction cut short left some, which go whatever the choices. The
  // tiles filed outside have theirs too, which go whole with their own choice (a review, 2026-10-24).
  const twice = compact || disk?.compacted ? Math.max(0, n(disk?.twice_bytes) - (filed ? n(disk?.twice_filed_bytes) : 0)) : 0;
  // the cache's copy of the images of the tiles on another disk, which hold their own: 358 GB
  // twice for the same user, whose tiles were on another partition
  const copies = apart ? n(disk?.apart_bytes) : 0;
  const pictures = images ? n(disk?.images_bytes) + n(disk?.mapcache_bytes) : 0;
  // The relief is its own choice: a square of it weighs 40 MB to 400 MB and costs far less to
  // fetch again than its imagery (a user found 1.4 GB of it left after emptying, 2026-09-18).
  const heights = relief ? n(disk?.relief_bytes) : 0;
  const away = filed ? (apart ? n(disk?.filed_apart_bytes) + n(disk?.filed_images_bytes) : filedCacheBytes(disk)) : 0;
  return { unused, doubles, apart: copies, twice, pictures, heights, filed: away, total: unused + doubles + copies + twice + pictures + heights + away };
}

/** A size of Free space: a few kilobytes in kilobytes, which one decimal of a megabyte rounded to
 * "0 MB" in the confirmation, as if there were nothing to free (2026-10-23). Exported for the tests. */
export function fmtFreeBytes(b) {
  const n = Math.max(0, Number(b) || 0);
  return n > 0 && n < 50_000 ? fmtKB(n) : fmtBytes(n);
}

/** Whether the panel offers to compact the cache: while it keeps the relief and the mesh in two
 * forms, and there is some to compact. Exported for the tests. */
export function compactOffered(disk) {
  return !disk?.compacted && (Number(disk?.twice_bytes) || 0) > 0;
}

/** Whether the panel offers to delete the cache's copy of the images of the tiles on another disk
 * or partition: only while there is some. Exported for the tests. */
export function apartOffered(disk) {
  return (Number(disk?.apart_bytes) || 0) > 0;
}

/** The cache of the tiles filed outside the atelier (the atelier, step 5): the tile data only they
 * need and the image pieces only they use. */
function filedCacheBytes(disk) {
  return Math.max(0, Number(disk?.filed_bytes) || 0) + Math.max(0, Number(disk?.filed_images_bytes) || 0);
}

/** Whether the panel offers to free that cache: only while tiles filed outside have some here. A
 * tile of a data folder chosen before has its cache there, not here: a line of 0 bytes, and a box
 * freeing nothing, would stay for ever. Exported for the tests. */
export function filedOffered(disk) {
  return (Number(disk?.filed_tiles) || 0) > 0 && filedCacheBytes(disk) > 0;
}

/** A text for a count of tiles: its `_one` form for one tile and its `_zero` form for none, when
 * the language has them ("vos 1 tuiles" read wrong). */
function tCount(key, n, params = {}) {
  const form = n === 1 ? tOpt(`${key}_one`, params) : n === 0 ? tOpt(`${key}_zero`, params) : null;
  return form ?? tOpt(key, { n, ...params }) ?? key;
}

/** The file manager by its name, for the note on the folder's size: the Finder, File Explorer. */
function fileManager(platform) {
  const os = platform === "mac" || platform === "win" ? platform : "lin";
  return { in_app: tOpt(`disk.fm_in_${os}`) ?? "", app: tOpt(`disk.fm_${os}`) ?? "" };
}

/** The panel, in words the owner chose one by one (2026-10-24): where all of it is, said once under
 * the title; the two lines without a box, each saying what becomes of it; then each box with its
 * size on its right and what it changes under it, what was downloaded first, since the boxes
 * after speak of the images; no "cache", which nobody reading it could place. */
function renderDisk() {
  const list = $("disk-list");
  if (!list) return;
  const d = state.disk;
  clear(list);
  const button = $("disk-free");
  const note = $("disk-note");
  const data = state.status?.data_dir;
  // every box deletes in this folder alone
  const where = dataFolderShown(state.status);
  setText($("disk-where"), where ? `· ${homely(where)}` : "");
  const reveal = $("disk-reveal");
  reveal.hidden = !where;
  const action = revealLabel(state.status?.platform);
  setText(reveal, data?.chosen ? t("disk.reveal_data", { action }) : t("disk.reveal", { action }));
  // what the measure could not do, said in its own words: a cache a newer version made left the
  // tab blank (a campaign, 2026-10-24)
  const failed = clear($("disk-measure-error"));
  if (!d && state.diskError) failed.append(errorCard(state.diskError));
  // the data folder's disk away: nothing can be measured or freed, and that alone is said; its
  // lines read "vos 24 tuiles 0 Mo" while it was unplugged (a campaign, 2026-10-24)
  const away = data?.present === false;
  $("disk-where-note").hidden = away;  // "this folder" names none then: the note below does
  const choices = $("disk-space").querySelector(".disk-choices");
  list.hidden = away || !d;
  choices.hidden = away || !d;
  if (away || !d) {
    $("disk-shared").hidden = true;
    button.disabled = true;
    setText(button, t("disk.free"));
    setText(note, away ? t("disk.data_missing", { path: homely(data.path) }) : "");
    // the first measure, in the middle with a spinner: the tab stayed empty, without a word, while
    // a cache of 300 tiles took 2.5 s to measure, 9 s on a Windows disk not read yet (a campaign,
    // 2026-10-25)
    $("disk-measuring").hidden = away || !state.diskMeasuring;
    return;
  }
  $("disk-measuring").hidden = true;
  const offered = filedOffered(d);
  const copies = apartOffered(d) ? Number(d.apart_bytes) || 0 : 0;
  const twice = Number(d.twice_bytes) || 0;
  // a tile filed on another disk has its images in both choices: taken off once
  const filedShare = copies > 0 ? Number(d.filed_apart_bytes) || 0 : Number(d.filed_bytes) || 0;
  // the filed tiles' second forms are in both twice and their share: taken off once
  const twiceHere = Math.max(0, twice - (Number(d.twice_filed_bytes) || 0));
  const doubles = Number(d.doubles_bytes) || 0;
  const inUse = Math.max(0, cacheBytes(d) - (Number(d.unused_bytes) || 0) - doubles - filedShare - copies - twiceHere);
  const row = (label, value, fate) => [h("dt", null, label), h("dd", { class: "num" }, value, h("span", { class: "disk-fate" }, ` · ${fate}`))];
  list.append(
    // the atelier's tiles alone: those filed elsewhere have their own box below
    ...row(tCount("disk.in_use", Number(d.atelier_tiles ?? d.tiles) || 0), fmtFreeBytes(inUse), t("disk.kept")),
    ...row(t("disk.unused"), fmtFreeBytes(d.unused_bytes), t("disk.always")),
    ...(doubles > 0 ? row(t("disk.doubles"), fmtFreeBytes(doubles), t("disk.always_freed")) : []),
  );
  // what a file manager shows more for the folder, folded under its question: it matters only to
  // whoever compares (the owner, 2026-10-24). The whole folder's figure, which counts the cache's
  // own links too: the store's alone was said (a campaign, 2026-10-24)
  const extra = Number(d.finder_extra_bytes ?? d.shared_bytes) || 0;
  const manager = fileManager(state.status?.platform);
  $("disk-shared").hidden = extra <= 0;
  setText($("disk-shared-why"), t("disk.shared_why", manager));
  setText($("disk-shared-text"), extra > 0 ? t("disk.shared_note", { size: fmtBytes(extra), ...manager }) : "");
  // a box is offered while it has something to free: two boxes of 0 MB stood on an empty folder
  const pictures = (Number(d.images_bytes) || 0) + (Number(d.mapcache_bytes) || 0);
  const heights = Number(d.relief_bytes) || 0;
  $("disk-images-choice").hidden = pictures <= 0;
  if (pictures <= 0) $("disk-images").checked = false;
  setText($("disk-images-size"), fmtFreeBytes(pictures));
  $("disk-relief-choice").hidden = heights <= 0;
  if (heights <= 0) $("disk-relief").checked = false;
  setText($("disk-relief-size"), fmtFreeBytes(heights));
  $("disk-apart-choice").hidden = copies <= 0;
  // unticked as it hides: ticked once, it came back ticked with the next tile (a review)
  if (copies <= 0) $("disk-apart").checked = false;
  const apartTiles = Number(d.apart_tiles) || 0;
  setText($("disk-apart-text"), tCount("disk.also_apart", apartTiles));
  // its points in the singular for one tile: "these tiles" read wrong for one (a campaign, 2026-10-24)
  setText($("disk-apart-ok"), apartTiles === 1 ? t("disk.apart_ok_one") : t("disk.apart_ok"));
  setText($("disk-apart-same"), apartTiles === 1 ? t("disk.apart_same_one") : t("disk.apart_same"));
  setText($("disk-apart-size"), fmtFreeBytes(copies));
  // a compacted cache shows its box ticked, for good: there is no going back but emptying it. Its
  // tick goes with it: another data folder, not compacted, found it ticked (a review, 2026-10-24).
  // Not disabled but refusing any change (its click, `bindDisk`): disabled, the browser paled its
  // tick until it read unticked in the light theme (a campaign, 2026-10-24)
  const compact = compactOffered(d);
  const box = $("disk-compact");
  const shownDone = box.getAttribute("aria-disabled") === "true";
  $("disk-compact-choice").hidden = !compact && !d.compacted;
  box.disabled = !compact && !d.compacted;
  box.setAttribute("aria-disabled", d.compacted ? "true" : "false");
  if (d.compacted) box.checked = true;
  else if (!compact || shownDone) box.checked = false;
  for (const point of $("disk-compact-choice").querySelectorAll(".disk-compact-before")) point.hidden = Boolean(d.compacted);
  setText($("disk-compact-note"), d.compacted ? t("disk.compacted_note") : t("disk.compact_warn"));
  const apart = copies > 0 && $("disk-apart").checked;
  $("disk-filed-choice").hidden = !offered;
  if (!offered) $("disk-filed").checked = false;
  // with the filed tiles' box ticked, their second forms go with it, not with this one
  const filedTicked = offered && $("disk-filed").checked;
  const twiceShown = Math.max(0, twice - (filedTicked ? Number(d.twice_filed_bytes) || 0 : 0));
  setText($("disk-compact-size"), twiceShown > 0 ? fmtFreeBytes(twiceShown) : "");
  const filedTiles = Number(d.filed_tiles) || 0;
  setText($("disk-filed-text"), tCount("disk.also_filed", filedTiles));
  setText($("disk-filed-ok"), filedTiles === 1 ? t("disk.filed_ok_one") : t("disk.filed_ok"));
  setText($("disk-filed-dl"), filedTiles === 1 ? t("disk.filed_dl_one") : t("disk.filed_dl"));
  setText($("disk-filed-size"), fmtFreeBytes(freeSpacePlan(d, false, false, true, apart).filed));
  const plan = freeSpacePlan(d, $("disk-images").checked, $("disk-relief").checked, filedTicked, apart, compact && box.checked);
  setText(button, plan.total > 0 ? t("disk.free_size", { size: fmtFreeBytes(plan.total) }) : t("disk.free"));
  // a build this page started or follows is known before the next measure says so: the note
  // said "Nothing to free" from the last one right after a build started (2026-10-23)
  const building = Boolean(d.building) || activeJobs().length > 0;
  // a filing moves a tile out of the atelier: the engine refuses meanwhile, the button waits;
  // the figures of the last measure wait for the new one: after a filing or deletes in the
  // Library they were minutes old on a hard disk, the button free to act on them (a review)
  button.disabled = building || Boolean(state.filing) || plan.total <= 0 || state.diskBusy || state.diskMeasuring;
  setText(note, building ? t("disk.busy_note") : state.filing ? t("disk.filing_note") : state.diskMeasuring ? t("disk.measuring") : plan.total <= 0 ? t("disk.nothing") : "");
}

/** The question before deleting, in the page's modal <dialog>; resolves true for "Delete": what
 * goes, in the panel's words and order, with its size. With `compact`, what deleting the data kept
 * for older versions costs is said apart, in the warning's colour: within a sentence it read as a
 * detail (the owner, 2026-10-24). */
function confirmFreeSpace(plan, compact = false, disk = null) {
  const dialog = $("disk-confirm");
  if (dialog.open) return Promise.resolve(false);
  $("disk-confirm-title").textContent = t("disk.confirm_title", { size: fmtFreeBytes(plan.total) });
  const lines = [];
  const line = (what, size) => lines.push(t("disk.confirm_line", { what, size: fmtFreeBytes(size) }));
  if (plan.unused > 0) line(t("disk.unused"), plan.unused);
  if (plan.doubles > 0) line(t("disk.doubles"), plan.doubles);
  if (plan.pictures > 0) line(t("disk.confirm_images"), plan.pictures);
  if (plan.heights > 0) line(t("disk.confirm_relief"), plan.heights);
  if (plan.apart > 0) line(tCount("disk.confirm_apart", Number(disk?.apart_tiles) || 0), plan.apart);
  if (plan.twice > 0) line(t("disk.confirm_twice"), plan.twice);
  if (plan.filed > 0) line(tCount("disk.confirm_filed", Number(disk?.filed_tiles) || 0), plan.filed);
  const text = clear($("disk-confirm-text"));
  text.append(h("ul", { class: "disk-confirm-list" }, ...lines.map((l) => h("li", null, l))));
  if (compact) text.append(h("p", { class: "is-warn" }, t("disk.confirm_compact_warn")));
  text.append(h("p", null, t("disk.confirm_kept")));
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "free"), { once: true });
    dialog.showModal();
  });
}

/** "Free space…": asks, then POST /api/clean, then says how much came back. */
async function freeSpace() {
  if (state.diskBusy || !state.disk) return;
  const images = $("disk-images").checked;
  const relief = $("disk-relief").checked;
  const filed = filedOffered(state.disk) && $("disk-filed").checked;
  const apart = apartOffered(state.disk) && $("disk-apart").checked;
  const compact = compactOffered(state.disk) && $("disk-compact").checked;
  const plan = freeSpacePlan(state.disk, images, relief, filed, apart, compact);
  if (plan.total <= 0 || !(await confirmFreeSpace(plan, compact, state.disk))) return;
  const errors = clear($("disk-errors"));
  state.diskBusy = true;
  renderDisk();
  try {
    const res = await api("POST", "/api/clean", { images, relief, filed, apart, compact });
    const freed = (Number(res?.freed_bytes) || 0) + (Number(res?.doubles_freed_bytes) || 0) + (Number(res?.apart_freed_bytes) || 0) + (Number(res?.twice_freed_bytes) || 0) + (Number(res?.images_freed_bytes) || 0) + (Number(res?.relief_freed_bytes) || 0) + (Number(res?.filed_freed_bytes) || 0);
    toast(freed > 0 ? t("disk.freed", { size: fmtFreeBytes(freed) }) : t("disk.nothing"));
  } catch (err) {
    const found = errorDetail(err);
    const d = found && found.code ? found : { code: "SYS_INTERNAL_ERROR", message: errorMessage(err), severity: "blocking" };
    const card = errorCard(d.code === "SYS_BUSY" ? { ...d, action: "none", severity: "blocking" } : d);
    if (d.code === "SYS_BUSY") {
      card.querySelector(".error-msg").textContent = t("disk.err_busy");
      card.querySelector(".error-remedy").textContent = t("disk.err_busy_remedy");
    }
    errors.append(card);
  } finally {
    state.diskBusy = false;
    await loadDisk();
    loadStatus();
  }
}

function entryName(e) {
  return e.name || String(e.path || "").split(/[\\/]/).pop();
}

/** One key per row, even when two builds of the same tile, in two output folders, share the pack name. */
function libraryKey(e) {
  return `${e.tile}|${e.path || entryName(e)}`;
}

/**
 * The rows the Library shows: one per tile pack. The overlay rows (the `yOrthoStudio_Overlays` pack
 * the tiles share) go with their tile in the engine, so they are not rows of their own; a row
 * without `kind` is a tile pack.
 */
export function libraryTiles(rows) {
  return (Array.isArray(rows) ? rows : []).filter((e) => e && (e.kind == null || e.kind === "ortho"));
}

/** A folder as the Library compares it, by its text: either separator, none at the end, and its
 * letters' case aside but on Linux. */
function folderKey(folder, platform) {
  const plain = String(folder).replace(/\\/g, "/").replace(/\/+$/, "");
  return platform === "lin" ? plain : plain.toLowerCase();
}

/** The atelier's tiles folders, from the status: the data folder's `tiles` as Settings name it,
 * and with its links followed (`data_dir.tiles_real`), under which a tile built without being
 * installed is listed: a data folder reached through a link showed that tile elsewhere (a
 * review, 2026-10-05). Null while the status is not known, and no folder is told then: a page
 * opened on the Library drew it before the status came, and for that moment the atelier's own
 * tiles read as their full path, the user's name in it (a review, 2026-10-05). */
export function atelierFolders(status) {
  const data = status?.data_dir;
  if (!data?.path) return null;
  return [`${String(data.path).replace(/[\\/]+$/, "")}/tiles`, data.tiles_real].filter(Boolean);
}

/** The folder a tile's pack is in, as the Library shows it under the tile and filters by it:
 * ``{key, label}``, the atelier (one of ``atelier``, `atelierFolders`) or the folder written as
 * its owner knows it (`homely`; a drive's root with its separator, "E:\\"). Reads nothing on the
 * disk: hundreds of tiles are sorted by folder from the list alone. */
export function tileFolder(e, atelier, platform) {
  const path = String(e?.path || "");
  const cut = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
  if (cut <= 0) return { key: "", label: "" };
  const folder = path.slice(0, cut);
  const key = folderKey(folder, platform);
  if ((atelier || []).some((a) => folderKey(a, platform) === key)) {
    return { key: "atelier", label: t("library.folder_atelier") };
  }
  return { key, label: homely(/^[A-Za-z]:$/.test(folder) ? `${folder}\\` : folder) };
}

/** The folders of the Library's tiles, for its filter: ``[{key, label, n}]``, the atelier first,
 * then the others by name; none when every tile is in one folder, there being nothing to
 * filter (a user files hundreds of tiles by area, on several disks, TinkerNZ 2026-10-04), and
 * none while the atelier is not known (``atelier`` null, `atelierFolders`). */
export function libraryFolders(rows, atelier, platform) {
  if (!atelier) return [];
  const seen = new Map();
  for (const e of libraryTiles(rows)) {
    const folder = tileFolder(e, atelier, platform);
    if (!folder.key) continue;
    const had = seen.get(folder.key);
    if (had) had.n += 1;
    else seen.set(folder.key, { ...folder, n: 1 });
  }
  const first = (f) => (f.key === "atelier" ? 0 : 1);
  const folders = [...seen.values()].sort((a, b) => first(a) - first(b) || a.label.localeCompare(b.label));
  return folders.length > 1 ? folders : [];
}

/** What the Library shows of its tiles (``tiles``, overlay rows left out), given the search and
 * the folder chosen, ``atelier`` being `atelierFolders`: ``{folders, folder, rows, note}``, the
 * folders of its filter, the folder kept (none once it is gone), the rows both keep, and the
 * note under the search (``{text, warn}``, or null). A search that finds tiles in other folders
 * only says so, where it said no tile matched (a review, 2026-10-05). */
export function libraryView(tiles, { query = "", folder = "", show = "" } = {}, atelier = null, platform = "") {
  const folders = libraryFolders(tiles, atelier, platform);
  const kept = folders.some((f) => f.key === folder) ? folder : "";
  const inFolder = (e) => !kept || tileFolder(e, atelier, platform).key === kept;
  const q = String(query || "").trim();
  const shows = libraryShows(tiles);
  const shown = shows.find((c) => c.key === show) || null;
  const rows = tiles.filter((e) => inFolder(e) && tileMatches(e.tile, q) && (!shown || shown.test(e)));
  let note = null;
  if ((q || kept || shown) && tiles.length) {
    if (rows.length) {
      note = { text: t("library.search_found", { n: fmtInt(rows.length), total: fmtInt(tiles.length) }), warn: false };
    } else {
      const elsewhere = kept && q ? tiles.filter((e) => !inFolder(e) && tileMatches(e.tile, q)).length : 0;
      note = { text: elsewhere ? t("library.search_none_folder", { n: fmtInt(elsewhere) }) : t("library.search_none"), warn: true };
    }
  }
  return { folders, folder: kept, shows: shows.map(({ key, n }) => ({ key, n })), show: shown ? shown.key : "", rows, note };
}

/** The Library's "Show" choices beside "All tiles" (a user, 2026-10-16, keeping track of the
 * Ortho4XP tiles replaced by OrthoStudio XP ones): ``missing``, the tiles whose folder is no longer
 * found (a disk not plugged in comes back by itself: not one of them), and ``twice``, every tile of
 * a square the list holds more than once, an Ortho4XP tile and an OrthoStudio XP one, or one built
 * into two folders. ``[{key, n, test}]``, ``n`` over all the tiles. */
export function libraryShows(tiles) {
  const per = new Map();
  for (const e of tiles) per.set(e.tile, (per.get(e.tile) || 0) + 1);
  const choices = [
    { key: "missing", test: (e) => e.present === false && !e.disk_absent },
    { key: "twice", test: (e) => (per.get(e.tile) || 0) > 1 },
  ];
  return choices.map((c) => ({ ...c, n: tiles.filter(c.test).length }));
}

/** Which way round each Library column sorts at its first click: its most useful order. The
 * tiles south to north then west to east, the imagery by the code its column shows then level;
 * the tiles X-Plane shows, the largest, and OrthoStudio XP's own first. */
export const LIBRARY_SORT_FIRST = { tile: 1, imagery: 1, xplane: -1, size: -1, built: -1 };

/** The Library's rows in the order a column's header asks for (a user, 2026-09-26): ``sort`` is
 * ``{key, dir}``, ``dir`` 1 for the column's first-click order and -1 for its reverse. Ties, and
 * an unknown key, keep the tile order the engine lists them in. The imagery sorts by the code
 * its column shows: sorted by the sources' full names, which the column does not show, "BI"
 * came before "Arc" under an A to Z arrow (review of 2026-09-26). */
export function sortLibrary(rows, sort) {
  const at = (e) => {
    const m = /^([+-]\d{2})([+-]\d{3})$/.exec(e.tile || "");
    return m ? [Number(m[1]), Number(m[2])] : [999, 999];
  };
  const byTile = (a, b) => {
    const [la, oa] = at(a);
    const [lb, ob] = at(b);
    return la - lb || oa - ob;
  };
  const size = (e) => (typeof e.size_bytes === "number" ? e.size_bytes : -1);
  const values = {
    tile: byTile,
    imagery: (a, b) => String(a.provider ?? "").localeCompare(String(b.provider ?? "")) || (Number(a.zl) || 0) - (Number(b.zl) || 0),
    xplane: (a, b) => Number(Boolean(a.installed)) - Number(Boolean(b.installed)),
    size: (a, b) => size(a) - size(b),
    built: (a, b) => Number(a.built_by === "osxp") - Number(b.built_by === "osxp"),
  };
  const compare = values[sort?.key];
  if (!compare) return [...rows].sort(byTile);
  const way = LIBRARY_SORT_FIRST[sort.key] * (sort.dir === -1 ? -1 : 1);
  return [...rows].sort((a, b) => way * compare(a, b) || byTile(a, b));
}

/** The request of a change of a row (`install`, `uninstall`, `delete`): the pack's name, and its
 * path, since two builds of the same tile, in two output folders, share the name. */
export function libraryRequest(e, action) {
  return { path: `/api/library/${encodeURIComponent(entryName(e))}/${action}`, body: { path: e.path ?? null } };
}

/** Title and paragraphs of the delete confirmation: X-Plane is named only when the tile is in
 * it, the size only when the engine knows it. */
export function deleteQuestion(e) {
  const title = t("library.delete_title", { tile: e.tile });
  if (e.present === false && e.disk_absent) {
    // its files are on a disk away, where they stay: plugged in again, it does not come back
    return { title, body: [e.installed ? t("library.delete_absent_xplane") : t("library.delete_absent")] };
  }
  if (e.present === false) {
    return { title, body: [e.installed ? t("library.delete_missing_xplane") : t("library.delete_missing")] };
  }
  const size = typeof e.size_bytes === "number" && e.size_bytes > 0 ? fmtBytes(e.size_bytes) : null;
  let first;
  if (e.installed) first = size ? t("library.delete_xplane_size", { size }) : t("library.delete_xplane");
  else first = size ? t("library.delete_files_size", { size }) : t("library.delete_files");
  return { title, body: [first, t("library.delete_cache")] };
}

/** The toast after a delete: the space freed, from 1 MB. A tile built a few minutes ago frees
 * next to nothing at once (its cache stays for a build that may still use it, and goes at the
 * next delete or osxp clean): "830 B freed" would only puzzle. With the engine's `warning` (the
 * tile is gone, its cache space could not be freed), no size: that space comes back later. */
export function deletedMessage(tile, freedBytes, warning = null) {
  if (typeof warning === "string") return t("library.deleted_cache_later", { tile });
  return freedBytes >= 1e6 ? t("library.deleted_freed", { tile, size: fmtBytes(freedBytes) }) : t("library.deleted", { tile });
}

/** "BI · Standard" then "ZL16" as secondary text (plain words first); the source's full name
 * and the detail level at the tile's latitude in the tooltip. */
function imageryCell(e) {
  const zl = Number(e.zl) || 0;
  const level = zl ? tOpt(`detail.${zl}`) : null;
  const text = [e.provider, level || (zl ? `ZL${zl}` : "")].filter(Boolean).join(" · ");
  if (!text) return h("td", null, t("library.no_zl"));
  const source = state.providers.find((p) => p.code === e.provider);
  const tip = [source?.name, zl ? detailLabel(zl, tileLat(e.tile) + 0.5) : null].filter(Boolean).join(" — ");
  return h("td", { title: tip || null }, text, level ? [" ", h("span", { class: "library-zl" }, `ZL${zl}`)] : null);
}

/** Whether a relief code is a file or a folder of one's own rather than a source. */
function ownRelief(code) {
  return /[\\/]/.test(String(code || "")) && code !== "NED1/3";
}

/** "your file N50E011.hgt": a file of one's own, by its name. */
function ownFileWords(path) {
  return t("relief.name.own_file", { file: String(path || "").split(/[\\/]/).pop() });
}

/** The relief a tile stands on, in words: the base, what was laid over it, and what was asked for
 * and not laid -- Canada's lidar chosen where it never flew (a user at Banff, 2026-09-20). A file of
 * one's own is named, and one not used says why: a user saw two reliefs come out of one folder of
 * lidar files, and nothing said his file had been left aside (2026-10-05). A relief made before
 * says nothing of them (no `relief_own`): its files asked and not laid were not used, and no more
 * is said. */
export function reliefSentence(facts) {
  const laidCodes = facts?.relief_laid || [];
  const own = Array.isArray(facts?.relief_own) ? facts.relief_own.filter(Boolean) : null;
  let base = "—";
  if (ownRelief(facts?.relief)) {
    const words = ownFileWords(facts.relief);
    base = words.charAt(0).toUpperCase() + words.slice(1);
  } else if (facts?.relief === "View" && [1, 3].includes(facts.relief_arcsec)) {
    // viewfinderpanoramas at 30 m, and the grid its square was really read at (2026-10-30)
    base = facts.relief_arcsec === 1 ? t("library.built_relief_view30") : t("library.built_relief_view90");
  } else if (facts?.relief) {
    base = reliefName(facts.relief);
  }
  const used = (own || []).filter((o) => o.used).map((o) => ownFileWords(o.file));
  const laid = [...laidCodes.filter((c) => !(used.length && ownRelief(c))).map(reliefName), ...used];
  const asked = (facts?.relief_asked || []).filter((a) => !laidCodes.includes(a));
  // a source asked and not laid had nothing on the square: Canada's lidar where it never flew
  const missing = asked.filter((a) => !ownRelief(a)).map(reliefName);
  const over = laid.length ? t("library.built_relief_laid", { base, over: laid.join(", ") }) : base;
  const said = missing.length ? t("library.built_relief_missing", { base: over, asked: missing.join(", ") }) : over;
  if (!own) {
    // a relief made before says nothing of his files: they were not used, whatever the reason. It
    // said "none on this square" of a file left aside for being coarser (2026-10-05).
    return asked.some(ownRelief) ? t("library.built_relief_own_unused", { base: said }) : said;
  }
  const notes = own.filter((o) => !o.used).map((o) => ownFileNote(o, base));
  if (!own.length && asked.some(ownRelief)) notes.push(t("library.built_relief_no_file"));
  return notes.length ? `${said}. ${notes.join(" ")}` : said;
}

/** Why a file of one's own was not used (`Dem.own` in the engine), in one sentence. */
function ownFileNote(o, base) {
  const file = String(o.file || "").split(/[\\/]/).pop();
  if (o.why === "coarser") return t("library.built_relief_coarser", { file, own_m: fmtInt(o.own_m), base_m: fmtInt(o.base_m), base });
  if (o.why === "unreadable") return t("library.built_relief_unreadable", { file });
  if (o.why === "empty") return t("library.built_relief_empty", { file });
  return t("library.built_relief_unused", { file });
}

/** The full paths of the files of one's own a tile's relief names, one a line: the tooltip of its
 * Relief line, where the sentence gives the names alone. */
export function reliefFiles(facts) {
  const own = Array.isArray(facts?.relief_own) ? facts.relief_own.map((o) => o?.file) : [];
  const files = [ownRelief(facts?.relief) ? facts.relief : null, ...own].filter(Boolean).map(String);
  return [...new Set(files)].join("\n");
}

function coloursWords(photo) {
  const values = ["brightness", "contrast", "saturation"].map((k) => Number(photo?.[k]) || 0);
  if (!values.some(Boolean)) return t("library.built_colours_plain");
  const signed = (v) => `${v > 0 ? "+" : ""}${fmtNum(v, 2)}`;
  return t("library.built_colours_set", { brightness: signed(values[0]), contrast: signed(values[1]), saturation: signed(values[2]) });
}

function zonesWords(zones) {
  if (!zones?.length) return t("library.built_none");
  const byLevel = new Map();
  for (const z of zones) byLevel.set(z.zl, (byLevel.get(z.zl) || 0) + 1);
  const parts = [...byLevel].sort((a, b) => a[0] - b[0]).map(([zl, n]) => t("library.built_zone_at", { n: fmtInt(n), zl }));
  return `${fmtInt(zones.length)}: ${parts.join(", ")}`;
}

/**
 * What a tile of the Library was built with: `{head, lines}`, lines as [label, value] (a user asked
 * where to see it, 2026-09-21). `e.built` is `{facts, at}` from the engine; the facts are empty for a
 * pack written before 0.1.10, which kept only its imagery, detail and colours, and that is said
 * rather than guessed. The date is the manifest's own time: the manifest carries none, so that two
 * identical builds stay identical.
 */
export function builtLines(e, providers = []) {
  if (!e?.built) return { head: t("library.built_unknown"), lines: [] };
  const facts = e.built.facts || {};
  const old = !facts.version;
  const date = fmtDate(e.built.at);
  const head = old ? t("library.built_when_old", { date }) : t("library.built_when", { date, version: facts.version });
  const source = providers.find((p) => p.code === e.provider);
  const zl = Number(e.zl) || 0;
  const level = zl ? tOpt(`detail.${zl}`) : null;
  const lines = [
    [t("library.built_imagery"), source ? sourceLabel(source) : String(e.provider || "—")],
    [t("library.built_detail"), zl ? [level, `ZL${zl}`].filter(Boolean).join(" · ") : "—"],
  ];
  if (!old) {
    const files = reliefFiles(facts);
    lines.push(files ? [t("library.built_relief"), reliefSentence(facts), null, files] : [t("library.built_relief"), reliefSentence(facts)]);
  }
  lines.push([t("library.built_colours"), coloursWords(e.photo)]);
  if (!old) {
    lines.push([t("library.built_zones"), zonesWords(facts.zones)]);
    lines.push([t("library.built_patches"), (facts.patches || []).length ? facts.patches.join(", ") : t("library.built_none")]);
  }
  // given by its build or by the Library's Night: a tile built before 0.1.10 says it once given them
  if (!old || facts.night_textures) {
    lines.push([t("library.built_night"), facts.night_textures ? t("library.built_night_yes") : t("library.built_night_no")]);
  }
  return { head, lines };
}

/** One line for the map's tooltip over a built tile: what it was built with, the tile's own name
 * first. The row X-Plane shows wins when a tile was built into two folders. */
export function builtSummary(name, library = state.library, providers = state.providers, withName = true) {
  const rows = library.filter((r) => r.tile === name && (r.kind == null || r.kind === "ortho"));
  const e = rows.find((r) => r.installed) || rows[0];
  if (!e) return null;
  if (e.built_by !== "osxp") return withName ? `${name} · ${t("library.by_ortho4xp")}` : t("library.by_ortho4xp");
  const source = providers.find((p) => p.code === e.provider);
  const facts = e.built?.facts || {};
  const parts = [withName ? name : null, source ? sourceLabel(source) : e.provider, e.zl ? `ZL${e.zl}` : null, facts.relief ? reliefSentence(facts) : null];
  return parts.filter(Boolean).join(" · ");
}

/** The unfolded part of a Library row: the head line, then the facts. */
function builtBlock(e) {
  const { head, lines } = builtLines(e, state.providers);
  return h("div", { class: "library-built-body" }, h("p", { class: "library-built-head" }, head), lines.length ? kv(lines) : null);
}

/** Rows whose "built with" part is open, kept across the redraws of the table, which come every
 * few seconds while a build installs its tiles. */
const libraryOpen = new Set();

/** One of the page's icons, drawn by styles.css (`.icon-folder`, `.icon-cloud`...). */
export function icon(name) {
  return h("span", { class: `icon icon-${name}`, "aria-hidden": "true" });
}

export function libraryRow(e, showFolder = false) {
  const key = libraryKey(e);
  // a filing under way: one at a time, and nothing else changes the tiles meanwhile
  const busy = libraryBusy.has(key) || Boolean(state.filing) || Boolean(state.bulk);
  const present = e.present !== false;
  const byOsxp = e.built_by === "osxp";
  const jobs = activeJobs();
  // A tile OrthoStudio XP built, in a build under way or waiting: the end of the build decides what
  // X-Plane shows of it (the engine refuses meanwhile). Tiles are deleted only between builds.
  const inBuild = byOsxp && tilesInBuilds(jobs).has(e.tile);
  const building = jobs.length > 0;
  // Two action columns, so that the buttons line up from row to row. A tile whose files are gone
  // can only be deleted (the engine then forgets it); only OrthoStudio XP deletes the tiles it built.
  let xplaneButton = null;
  // An imported tile still in X-Plane whose files are gone keeps its way out of X-Plane: it has no
  // Delete, and is taken off the list only once out of X-Plane.
  if (e.installed && (present || !byOsxp)) {
    xplaneButton = h("button", { type: "button", class: "btn", title: inBuild ? t("library.in_build_help") : t("library.remove_help"), disabled: busy || inBuild, onclick: () => libraryAction(e, "uninstall") }, t("library.remove"));
  } else if (present) {
    xplaneButton = h("button", { type: "button", class: "btn btn-primary", title: inBuild ? t("library.in_build_help") : t("library.add_help"), disabled: busy || inBuild, onclick: () => libraryAction(e, "install") }, t("library.add"));
  } else if (byOsxp) {
    // its folder moved by hand: shown where it went, it is found again (the atelier, step 2,
    // 2026-10-05). A disk away comes back by itself once plugged in; a disk renamed or left for
    // another, its tiles copied there, has only this way back (a review, 2026-10-05)
    xplaneButton = h("button", { type: "button", class: "btn btn-primary", title: inBuild ? t("library.in_build_help") : t("library.find_help"), disabled: busy || inBuild, onclick: () => findLibraryTile(e) }, t("library.find"));
  }
  // A tile OrthoStudio XP did not build has no Delete, and had nothing in its place: the reason
  // is said in the lead and in the "Built by" column, and a user still looked for the button
  // (2026-09-20). It is now said where the button would be.
  const deleteButton = byOsxp
    ? h("button", { type: "button", class: "btn btn-danger", title: building ? t("library.delete_wait") : t("library.delete_help"), disabled: busy || building, onclick: () => deleteLibraryTile(e) }, t("library.delete"))
    // the way back from an import: off the list, and nothing on the disk touched (a user asked
    // for it, 2026-09-21), in place of a "not deletable here" that offered nothing. Not while
    // X-Plane shows the tile: the Library could no longer take it out.
    : h("button", { type: "button", class: "btn", title: e.installed ? t("library.forget_installed") : t("library.forget_help"), disabled: busy || Boolean(e.installed), onclick: () => forgetLibraryTile(e) }, t("library.forget"));
  let missing = null;
  if (!present) {
    const away = Boolean(e.disk_absent);
    missing = pill(away ? t("library.disk_absent") : t("library.not_found"), "warn");
    if (away) missing.title = t("library.disk_absent_help");
    else missing.title = byOsxp ? t("library.not_found_help") : t("library.not_found_help_o4xp");
  }
  let inBuildPill = null;
  if (inBuild) {
    inBuildPill = pill(t("library.in_build"), "running");
    inBuildPill.title = t("library.in_build_help");
  }
  // The tile on the disk was built with other colours than the square asks for now: the map
  // shows what you would get, this says what you have (a user, 2026-09-18).
  let colourMark = null;
  if (byOsxp && present && photoDiffers(e)) {
    colourMark = pill(t("library.colours_old"), "warn");
    colourMark.title = t("library.colours_old_help");
  }
  const overlayMark = overlayPill(e, busy || inBuild);
  const label = revealLabel(state.status?.platform);
  const revealButton = present && e.path
    ? h("button", { type: "button", class: "btn btn-icon reveal-btn", title: label, "aria-label": `${label}: ${e.tile}`, onclick: () => revealPath(e.path) }, icon("folder"))
    : null;
  // What the tile was built with, one click away and only for a tile OrthoStudio XP built: an
  // imported one's settings are Ortho4XP's, which nothing here can read.
  const open = libraryOpen.has(key);
  const detail = byOsxp ? h("tr", { class: "library-built", hidden: !open }, h("td", { colspan: 11 }, builtBlock(e))) : null;
  let builtCell = t("library.by_ortho4xp");
  if (byOsxp) {
    const chevron = h("span", { class: "built-chevron", "aria-hidden": "true" }, open ? "▾" : "▸");
    const toggle = h("button", { type: "button", class: "built-toggle", title: t("library.built_toggle"), "aria-expanded": open ? "true" : "false" }, t("library.by_osxp"), " ", chevron);
    toggle.addEventListener("click", () => {
      const now = !libraryOpen.has(key);
      if (now) libraryOpen.add(key);
      else libraryOpen.delete(key);
      detail.hidden = !now;
      toggle.setAttribute("aria-expanded", now ? "true" : "false");
      chevron.textContent = now ? "▾" : "▸";
    });
    builtCell = toggle;
  }
  // the folder the tile is in, under its name (TinkerNZ files his tiles by area, 2026-10-04)
  const where = showFolder ? tileFolder(e, atelierFolders(state.status), state.status?.platform || "") : null;
  // the box in a narrow column of its own, so that the names line up with or without one (a user,
  // 2026-10-07); on the name's line when the folder under the name makes the row two lines high
  // a click on the name ticks the box too (a user, 2026-10-16). Not a label, which the page leaves
  // to its text (isTitleClick): a double-click ticks and unticks, so the box stays as it was and
  // the name is selected to copy; a drag that selects part of the name ticks nothing. A tile a
  // build holds has no box, and its name stays plain text.
  const box = pickBox(e, key, inBuild);
  const tileName = h("span", { class: box ? "tile-name is-pick" : "tile-name", onclick: box ? (ev) => pickByName(ev, box) : null }, e.tile);
  const row = h("tr", { dataset: { key }, "aria-busy": busy ? "true" : null },
    h("td", { class: where?.label ? "library-pick-cell is-top" : "library-pick-cell" }, box),
    h("td", { class: "library-tile", title: e.path || null }, tileName, missing ? [" ", missing] : null, inBuildPill ? [" ", inBuildPill] : null, colourMark ? [" ", colourMark] : null, overlayMark ? [" ", overlayMark] : null, where?.label ? h("span", { class: "tile-where" }, where.label) : null),
    imageryCell(e),
    h("td", null, e.installed ? pill(t("app.yes"), "ok") : pill(t("app.no"), "cancelled")),
    h("td", { class: "num" }, fmtBytes(e.size_bytes)),
    h("td", null, builtCell),
    cloudsCell(e),
    nightCell(e),
    h("td", { class: "library-action" }, revealButton),
    h("td", { class: "library-action" }, xplaneButton),
    h("td", { class: "library-action" }, deleteButton));
  return detail ? [row, detail] : [row];
}

/** A row's Night cell: a moon when the tile has its night textures, from its build or the Night
 * menu (``built.facts.night_textures``), said in its tooltip; nothing otherwise, an imported tile
 * included. */
function nightCell(e) {
  if (!e.built?.facts?.night_textures) return h("td", { class: "library-night" });
  return h("td", { class: "library-night", title: t("library.night_has") }, icon("moon"));
}

/** A row's Clouds cell, on the rows the engine offers it on (a tile OrthoStudio XP built, the
 * row its own folder). */
function cloudsCell(e) {
  const cell = state.clouds?.[e.path];
  if (!cell) return h("td", { class: "library-clouds" });
  // one line at the smallest window, the tile's name whole (a user, 2026-11-07): two icons, as the
  // folder's; its counts on the cloud, what the tile holds replaced above, what waits for Apply
  // below, said in words in its tooltip. Its words in the cell sized the column by what it held,
  // and every other column moved as the Library opened (a user, 2026-11-07).
  // its search, under way or waiting its turn (Find clouds): a spinner where the cloud is, or the
  // cloud dimmed, its step said without its share (the table is drawn again at each step, not at
  // each percent); a search that failed, the cloud in the danger's colour; what a search found and
  // waits for a look, at the cloud's other corner, 0 there when a search found none
  const search = state.searches?.find((x) => x.tile === e.tile) || null;
  const forgetting = state.forgetting.has(e.tile);
  const said = forgetting ? t("library.clouds_forgetting") : cloudsWords(cell, search && { ...search, progress: null }).join(" · ");
  const badge = (n, kind) => (n > 0 ? h("span", { class: `clouds-badge is-${kind}`, "aria-hidden": "true" }, fmtInt(n)) : null);
  const running = forgetting || (search && !searchWaits(search));
  const look = ["btn btn-icon clouds-open", search && !running ? "is-waiting" : "", !search && cell.failed ? "is-failed" : ""].filter(Boolean).join(" ");
  return h("td", { class: "library-clouds" }, h("div", null,
    h("button", { type: "button", class: look, title: [said, t("library.clouds_help")].filter(Boolean).join("\n"), "aria-label": [`${t("library.clouds_open")} ${e.tile}`, said].filter(Boolean).join(": "), onclick: () => cloudMode?.open(e.tile) },
      running ? h("span", { class: "spinner", "aria-hidden": "true" }) : icon("cloud"),
      badge(cell.replaced, "replaced"), badge(cell.to_apply, "waiting"), badge(cell.found, "found"),
      searchedNone(cell) ? h("span", { class: "clouds-badge is-found", "aria-hidden": "true" }, fmtInt(0)) : null),
    // its clouds forgotten from here, the question asked here
    cell.forget ? h("button", { type: "button", class: "btn btn-icon btn-danger btn-trash", title: t("library.clouds_forget_help"), "aria-label": `${t("library.clouds_forget")}: ${e.tile}`, onclick: () => forgetLibraryClouds(e) }, icon("bin")) : null));
}

/** The names of the overlay packs of other tools, as a user knows them. */
export function overlayPackLabel(name) {
  if (/^yAutoOrtho_Overlays$/i.test(name)) return "AutoOrtho";
  if (/^XPME_Overlays$/i.test(name)) return "XPME";
  if (/^yOrtho4XP_Overlays$/i.test(name)) return "Ortho4XP";
  return String(name);
}

function overlayPacks(e) {
  return [...new Set((e.overlay?.others || []).map(overlayPackLabel))].join(", ");
}

/** A tile's roads, forests and buildings when another pack draws them too, or instead (engine's
 * `overlay_states`): a warning when they come twice or not at all, a button to take them back
 * when they were left to another pack. */
function overlayPill(e, disabled) {
  const state = e.overlay?.state;
  const packs = overlayPacks(e);
  if (state === "double") {
    const mark = pill(t("library.overlay_double"), "warn");
    mark.title = t("library.overlay_double_help", { packs });
    return mark;
  }
  if (state === "missing") {
    const mark = pill(t("library.overlay_missing"), "fail");
    mark.title = t("library.overlay_missing_help");
    return mark;
  }
  if (state === "left") {
    return h("button", { type: "button", class: "pill pill-hit overlay-back", title: t("library.overlay_left_help", { packs }), disabled, onclick: () => setOverlays([e.tile], "own") }, t("library.overlay_left", { packs }));
  }
  return null;
}

/** Above the table: the squares whose roads come twice, or not at all, and the one click that
 * mends each (user request, 2026-09-14). */
function renderOverlayNotices(rows) {
  const box = clear($("library-overlays"));
  const busy = tilesInBuilds(activeJobs());
  const tiles = (state) => rows.filter((e) => e.overlay?.state === state && !busy.has(e.tile));
  const doubles = tiles("double");
  const missing = tiles("missing");
  box.hidden = !doubles.length && !missing.length;
  if (doubles.length) {
    const packs = [...new Set(doubles.flatMap((e) => (e.overlay.others || []).map(overlayPackLabel)))].join(", ");
    box.append(h("div", { class: "overlay-notice" },
      h("p", null, t("library.overlays_double", { n: doubles.length, tiles: doubles.map((e) => e.tile).join(" "), packs })),
      h("button", { type: "button", class: "btn", onclick: () => setOverlays(doubles.map((e) => e.tile), "others") }, t("library.overlays_leave", { packs }))));
  }
  if (missing.length) {
    box.append(h("div", { class: "overlay-notice overlay-notice-fail" },
      h("p", null, t("library.overlays_missing", { n: missing.length, tiles: missing.map((e) => e.tile).join(" ") })),
      h("button", { type: "button", class: "btn", onclick: () => setOverlays(missing.map((e) => e.tile), "own") }, t("library.overlays_take_back"))));
  }
}

/** Leave the roads of `tiles` to the other packs (`others`) or take OrthoStudio XP's back (`own`),
 * then read the Library again; a refusal (X-Plane running, a tile in a build) is a card. */
async function setOverlays(tiles, use) {
  const errors = clear($("library-errors"));
  try {
    const res = await api("POST", "/api/library/overlays", { use, tiles });
    const n = (res?.changed || []).length;
    toast(use === "others" ? t("library.overlays_left", { n }) : t("library.overlays_taken_back", { n }));
  } catch (err) {
    errors.append(libraryErrorCard(err, { tile: tiles.join(" ") }));
  }
  await loadLibrary();
  showLibraryErrors();
}

function renderLibrary() {
  const body = $("library-body");
  // Which X-Plane the "In X-Plane" column speaks of: a user found nothing in the Custom Scenery of
  // the X-Plane he flies, since OrthoStudio XP used another one of his Mac (2026-09-17).
  const xplane = $("library-xplane");
  const path = state.status?.xplane?.path;
  xplane.hidden = !path;
  if (path) xplane.textContent = t("library.xplane", { path: homely(path) });
  // New buttons replace the old ones: a focused button's successor, same row and column, keeps it
  // (a row's box too).
  const cell = body.contains(document.activeElement) ? document.activeElement.closest("td") : null;
  const kept = cell ? { key: cell.parentElement.dataset.key, column: cell.cellIndex } : null;
  clear(body);
  $("library-building").hidden = !activeJobs().length;
  // the Clouds column being read for the first time: its heading turns, its cells come at once (a
  // user, 2026-11-07: nothing, then the buttons came out of nowhere 1.6 s later); read again, the
  // cells read before stay meanwhile
  $("library-clouds-reading").hidden = state.clouds != null;
  const rows = libraryTiles(state.library);
  renderOverlayNotices(rows);
  const sort = state.librarySort || { key: "tile", dir: 1 };
  for (const th of document.querySelectorAll("#library-table th[data-sort]")) {
    const way = LIBRARY_SORT_FIRST[th.dataset.sort] * (sort.dir === -1 ? -1 : 1);
    setAttr(th, "aria-sort", th.dataset.sort !== sort.key ? "none" : way === 1 ? "ascending" : "descending");
  }
  // the tiles of one folder, or all, and of one "Show" choice: they come from the list itself
  const atelier = atelierFolders(state.status);
  const platform = state.status?.platform || "";
  const view = libraryView(rows, { query: state.librarySearch, folder: state.libraryFolder, show: state.libraryShow }, atelier, platform);
  state.libraryFolder = view.folder;
  state.libraryShow = view.show;
  renderLibraryFolders(view.folders, view.folder);
  renderLibraryShows(view.shows, view.show, rows.length > 0);
  renderLibraryPick(rows, view.rows);
  const shown = sortLibrary(view.rows, sort);
  const note = $("library-search-note");
  note.hidden = !view.note;
  note.classList.toggle("is-warn", Boolean(view.note?.warn));
  if (view.note) setText(note, view.note.text);
  if (!rows.length) {
    body.append(h("tr", null, h("td", { colspan: 11, class: "placeholder" }, t("library.empty"))));
    markWideTables();
    return;
  }
  // the folder under each tile only when the tiles are in more than one (a review, 2026-10-05)
  for (const e of shown) body.append(...libraryRow(e, view.folders.length > 0));
  if (kept) libraryRowByKey(kept.key)?.cells[kept.column]?.querySelector("button:not(:disabled), input:not(:disabled)")?.focus();
  markWideTables();
}

/** The folder filter above the Library: one choice per folder its tiles are in (``folders``,
 * `libraryFolders`), with how many, shown only when they are in more than one; ``chosen`` the
 * one shown. */
export function renderLibraryFolders(folders, chosen) {
  $("library-folder-wrap").hidden = !folders.length;
  const select = $("library-folder");
  // its choices are made again only when they change: the Library is drawn again every 5 s
  // while sizes are measured, and an open list lost its items under the hand (a review,
  // 2026-10-05)
  const all = t("library.folder_all");
  const choices = folders.map((f) => [f.key, `${f.label} (${fmtInt(f.n)})`]);
  const signature = JSON.stringify([all, choices]);
  if (select.dataset.choices !== signature) {
    clear(select);
    select.append(h("option", { value: "" }, all));
    for (const [key, label] of choices) select.append(h("option", { value: key }, label));
    select.dataset.choices = signature;
  }
  if (select.value !== chosen) select.value = chosen;
}

/** The "Show" menu above the Library: all its tiles, or those of one of `libraryShows`, each with
 * how many; shown once there is a tile. */
export function renderLibraryShows(shows, chosen, any) {
  $("library-show-wrap").hidden = !any;
  const select = $("library-show");
  const names = { missing: t("library.show_missing"), twice: t("library.show_twice") };
  const choices = [["", t("library.show_all")], ...shows.map((c) => [c.key, `${names[c.key]} (${fmtInt(c.n)})`])];
  const signature = JSON.stringify(choices);
  if (select.dataset.choices !== signature) {
    clear(select);
    for (const [key, label] of choices) select.append(h("option", { value: key }, label));
    select.dataset.choices = signature;
  }
  if (select.value !== chosen) select.value = chosen;
}

/** Whether the pack on the disk was built with other colours than its square asks for now.
 *
 * ``row.photo`` is what the pack recorded (absent for one built before the colours, or with the
 * plain ones); the square's answer comes from the map's document. Both are rounded the same way,
 * so a 0 on one side and a missing section on the other agree. */
function photoDiffers(row) {
  return valuesKey(row.photo) !== valuesKey(wantedPhoto(row.tile));
}

/** The three colour values, rounded, as one string: what tells two answers apart. */
function valuesKey(values) {
  const n = (v) => Number(v || 0).toFixed(3);
  const p = values || {};
  return `${n(p.brightness)}:${n(p.contrast)}:${n(p.saturation)}`;
}

/** The colours a square asks for now: its own answer, or the one Settings gives. */
function wantedPhoto(tile) {
  const own = planMap && planMap.tilePhoto ? planMap.tilePhoto(tile) : null;
  return own?.look ? photoValues(own.look, own) : settingsPhoto();
}

/** The colours the pack of ``tile`` on the disk was built with, or ``null`` when there is none.
 *
 * The installed pack answers first: it is the one X-Plane shows. A pack that recorded nothing
 * answers the plain colours, which is what the Library's mark reads into it too. */
function builtPhoto(tile) {
  const rows = libraryTiles(state.library).filter((e) => e.tile === tile && e.present && e.built_by === "osxp");
  const row = rows.find((e) => e.installed) || rows[0];
  if (!row) return null;
  return { brightness: 0, contrast: 0, saturation: 0, ...(row.photo || {}) };
}

/** The choice that gives these values: a look of the menu when one matches, else "my own". */
function photoChoiceOf(values) {
  for (const [look, preset] of Object.entries(PHOTO_LOOKS)) {
    if (valuesKey(preset) === valuesKey(values)) return { ...values, look };
  }
  return { ...values, look: "custom" };
}

/** The chosen squares whose tile on the disk was built with other colours than they ask for now:
 * `[{tile, choice}]`, so the Plan can offer to take those colours back (a user, 2026-09-18). */
function tilesBuiltOtherwise(names) {
  const out = [];
  for (const tile of names) {
    const built = builtPhoto(tile);
    if (built && valuesKey(built) !== valuesKey(wantedPhoto(tile))) {
      out.push({ tile, choice: photoChoiceOf(built) });
    }
  }
  return out;
}

/** The rows of tiles, not the "built with" parts unfolded under them: focus comes back to a row by
 * its place among the tiles. */
function libraryRows() {
  return [...$("library-body").rows].filter((r) => !r.classList.contains("library-built"));
}

function libraryRowByKey(key) {
  return libraryRows().find((r) => r.dataset.key === key) || null;
}

/** Focus went away with a disabled or re-rendered button: back to the same row (the button of the
 * same column when it is still there), else to the row now in its place (after a delete), else to
 * the title. Never taken from where the user moved it. */
function focusLibraryRow(key, index, column = -1) {
  if (state.screen !== "library") return;
  const active = document.activeElement;
  if (active && active !== document.body) return;
  const rows = libraryRows();
  const row = libraryRowByKey(key) || rows[Math.min(index, rows.length - 1)];
  const enabled = "button:not(:disabled)";
  const button = row?.cells[column]?.querySelector(enabled) || row?.querySelector(enabled);
  if (button) button.focus();
  else $("library-title").focus({ preventScroll: true });
}

/** The Library's words for the refusals it knows: the engine's own speak of installing, paths,
 * orthostudio.toml or osxp clean. */
const LIBRARY_REFUSALS = {
  XP_RUNNING: () => [t("library.err_xp_running"), t("library.err_xp_running_remedy")],
  SYS_BUSY: () => [t("library.err_busy"), t("library.err_busy_remedy")],
  SYS_TILE_IN_BUILD: () => [t("library.err_in_build"), t("library.err_in_build_remedy")],
  SYS_PACK_NOT_OSXP: () => [t("library.err_not_osxp"), t("library.err_not_osxp_remedy")],
  SYS_PACK_IN_XPLANE: () => [t("library.err_in_xplane"), t("library.forget_installed")],
  SYS_PACK_NOT_IMPORTED: () => [t("library.err_not_imported"), t("library.err_not_imported_remedy")],
  SYS_WRITE_FAILED: () => [t("library.err_write_failed"), t("library.err_write_failed_remedy")],
  SYS_WORKING_DIR_INVALID: () => [t("library.err_gone"), t("library.err_gone_remedy")],
  XP_PACK_CONFLICT: () => [t("library.err_conflict"), t("library.err_conflict_remedy")],
  // a tile found again (the atelier, step 2): the folder shown is not it, not that build, not whole
  SYS_TILE_NOT_IN_FOLDER: (d) => [t("library.err_not_in_folder"), t("library.err_not_in_folder_remedy", { name: d?.context?.name || "" })],
  SYS_TILE_OTHER_BUILD: () => [t("library.err_other_build"), t("library.err_other_build_remedy")],
  SYS_TILE_INCOMPLETE: () => [t("library.err_incomplete"), t("library.err_incomplete_remedy")],
  SYS_TILE_IN_CUSTOM_SCENERY: () => [t("library.err_in_custom_scenery"), t("library.err_in_custom_scenery_remedy")],
  // a tile filed elsewhere (the atelier, step 3): a folder no tile goes into, or a copy gone wrong
  SYS_FOLDER_GONE: () => [t("library.err_folder_gone"), t("library.err_folder_other")],
  SYS_FOLDER_IN_CUSTOM_SCENERY: () => [t("library.err_in_custom_scenery"), t("library.err_folder_outside_xplane")],
  SYS_FOLDER_IN_TILE: () => [t("library.err_folder_in_tile"), t("library.err_folder_other")],
  SYS_FOLDER_IS_ATELIER: () => [t("library.err_folder_atelier"), t("library.err_folder_atelier_other")],
  SYS_TILE_NAME_TAKEN: () => [t("library.err_name_taken"), t("library.err_name_taken_remedy")],
  SYS_TILE_NOT_WHOLE: () => [t("library.err_not_whole"), t("library.err_not_whole_remedy")],
  SYS_TILE_COPY_DIFFERS: () => [t("library.err_copy_differs"), t("library.err_copy_differs_remedy")],
  SYS_TILE_MISSING: () => [t("library.err_tile_missing"), t("library.err_tile_missing_remedy")],
  SYS_TILE_NOT_MISSING: () => [t("library.err_not_missing"), t("library.err_gone_remedy")],
};

/**
 * What the error card of a failed change shows: for a refusal the Library knows, its own words, a
 * blocking card (the change did not happen) and no action button (the remedy is not in Settings);
 * any other error as the engine sent it.
 */
export function libraryCardContent(detail) {
  const words = LIBRARY_REFUSALS[detail?.code]?.(detail) ?? null;
  return { error: words ? { ...detail, severity: "blocking", action: "none" } : detail, words };
}

function libraryErrorCard(err, e) {
  const found = errorDetail(err);
  const d = found && found.code ? found : { code: "SYS_INTERNAL_ERROR", message: errorMessage(err), severity: "blocking" };
  const { error, words } = libraryCardContent(d);
  const card = errorCard(error, { tile: e.tile });
  if (words) {
    const message = card.querySelector(".error-msg");
    message.textContent = words[0];
    card.querySelector(".error-remedy").textContent = words[1];
    // The card has no details area: the engine's own text (paths, reason) stays in the tooltip.
    message.title = [d.message, d.remedy].filter(Boolean).join(" ");
  }
  return card;
}

/** The Library's error cards stand under its buttons, above the table, and one just added is brought
 * into view wherever the page was scrolled (a row's button far down a long list). A refusal of File
 * elsewhere showed under the last row of 16, out of sight, and the pilot could believe nothing had
 * happened (2026-10-06). */
function showLibraryErrors() {
  const list = $("library-errors");
  if (list.childElementCount) list.scrollIntoView?.({ block: "nearest" });
}

/**
 * One change of a library row: its buttons are disabled until the engine answers; a success runs
 * `onSuccess`. Either way the library (and with it the map) and the status bar are read again,
 * since a refusal may come after the engine changed something (a deletion stopped halfway, a
 * tile deleted meanwhile); then a refusal (or a network failure) becomes an error card in
 * #library-errors.
 */
async function runLibraryChange(e, request, onSuccess) {
  const key = libraryKey(e);
  if (libraryBusy.has(key)) return;
  const errors = clear($("library-errors"));
  const rows = libraryRows();
  const index = Math.max(0, rows.findIndex((r) => r.dataset.key === key));
  libraryBusy.add(key);
  const row = rows[index]?.dataset.key === key ? rows[index] : null;
  // The button used (after the dialog, the browser gave it the focus back): focus returns to it.
  const used = row?.contains(document.activeElement) ? document.activeElement.closest("td")?.cellIndex ?? -1 : -1;
  if (row) {
    row.setAttribute("aria-busy", "true");
    for (const b of row.querySelectorAll("button")) b.disabled = true;
  }
  let failure = null;
  try {
    const result = await request();
    onSuccess?.(result);
  } catch (err) {
    failure = err;
  }
  libraryBusy.delete(key);
  await loadLibrary();
  loadStatus();
  const card = failure ? libraryErrorCard(failure, e) : null;
  if (card) errors.append(card);
  focusLibraryRow(key, index, used);
  showLibraryErrors();
}

/** "Add to X-Plane" / "Remove from X-Plane": `POST /api/library/{name}/install|uninstall`. */
function libraryAction(e, action) {
  const req = libraryRequest(e, action);
  return runLibraryChange(e, () => api("POST", req.path, req.body));
}

/** The delete question in the page's modal <dialog>; resolves true for "Delete". Focus starts on
 * "Keep it" (autofocus), Escape keeps the tile, and the browser gives focus back on closing. */
function confirmDelete(e) {
  const dialog = $("library-delete");
  if (dialog.open) return Promise.resolve(false);
  const { title, body } = deleteQuestion(e);
  $("library-delete-title").textContent = title;
  clear($("library-delete-text")).append(...body.map((line) => h("p", null, line)));
  dialog.returnValue = "";
  // Browsers close a modal dialog on Escape by themselves, but may skip it (no key code, repeated
  // presses): closing here keeps the promise that Escape always keeps the tile.
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "delete"), { once: true });
    dialog.showModal();
  });
}

/** "Delete…" (tiles built by OrthoStudio XP): asks first, then deletes and says how much space was freed. */
async function deleteLibraryTile(e) {
  if (libraryBusy.has(libraryKey(e)) || !(await confirmDelete(e))) return;
  const req = libraryRequest(e, "delete");
  await runLibraryChange(e, () => api("POST", req.path, req.body), (res) => toast(deletedMessage(res?.tile || e.tile, res?.freed_bytes, res?.warning)));
}

/** The trash of a row's Clouds cell: asks first, then its clouds forgotten (`forgetClouds`). A
 * failure is said on the row's card. */
async function forgetLibraryClouds(e) {
  const question = { title: t("clouds.forget_title", { tile: e.tile }), body: [t("clouds.forget_text")], go: "delete", words: t("clouds.forget_go") };
  if (libraryBusy.has(libraryKey(e)) || !(await confirmBulk(question))) return;
  await runLibraryChange(e, () => forgetClouds(e.tile));
}

/** The cloud mode's Forget of the tile, its own task (`POST /api/clouds/{tile}/apply {action:
 * "forget"}`), waited for: the original photos back in the tile, its list of clouds erased with
 * their images; how it failed thrown. The one way the Library forgets a tile's clouds, from a
 * row's bin or the Clouds group's Forget…. */
async function forgetClouds(tile) {
  const path = `/api/clouds/${encodeURIComponent(tile)}`;
  // its cell turns meanwhile: the original photos put back take seconds a tile (a user, 2026-11-15)
  state.forgetting.add(tile);
  renderLibrary();
  try {
    await api("POST", `${path}/apply`, { action: "forget" });
    // what runs of the tile, nothing of it read: the mode's answer drew its picture (R3)
    let runs = await api("GET", `${path}/tasks`);
    for (; runs.busy; runs = await api("GET", `${path}/tasks`)) await new Promise((go) => setTimeout(go, 300));
    const failed = runs.failed;
    if (failed?.kind === "forget") throw new ApiError(409, { error: failed.error });
  } finally {
    state.forgetting.delete(tile);
  }
}

/** "Remove from the list" (tiles imported from Ortho4XP): the Library forgets the tile, and its
 * files stay where Ortho4XP put them. */
function forgetLibraryTile(e) {
  const req = libraryRequest(e, "forget");
  return runLibraryChange(e, () => api("POST", req.path, req.body), () => toast(t("library.forgotten", { tile: e.tile })));
}

/** What "Remove from the list…" asks of the tiles it takes off the list (`forgettable`, among
 * those picked): ``{title, body}``, how many, and how many X-Plane shows, taken out of it first.
 * ``left`` the tiles picked it leaves aside. */
export function forgetQuestion(go, left = 0) {
  const shown = go.filter((e) => e.installed).length;
  const body = [t("library.forget_body")];
  if (shown) body.push(t("library.forget_body_xplane", { n: fmtInt(shown) }));
  if (left) body.push(t("library.bulk_left", { n: fmtInt(left) }));
  return { title: t("library.forget_title", { n: fmtInt(go.length) }), body, go: "forget" };
}

/** What "Delete…" asks of the tiles OrthoStudio XP built among those picked: ``{title, body}``,
 * how many, the space their files take when the engine knows it, how many have no files left here
 * (they only leave the list), how many X-Plane shows, and that the cache keeps their imagery. ``left`` the tiles picked it leaves aside. */
export function deleteManyQuestion(go, left = 0) {
  const here = go.filter((e) => e.present !== false);
  const bytes = here.reduce((sum, e) => sum + (Number(e.size_bytes) || 0), 0);
  const shown = go.filter((e) => e.installed).length;
  const body = [];
  if (here.length) body.push(bytes ? t("library.delete_n_size", { size: fmtBytes(bytes) }) : t("library.delete_n"));
  // a tile whose files are gone only leaves the list, as a row's Delete… says (`deleteQuestion`)
  if (here.length < go.length) body.push(t("library.delete_n_missing", { n: fmtInt(go.length - here.length) }));
  if (shown) body.push(t("library.delete_n_xplane", { n: fmtInt(shown) }));
  body.push(t("library.delete_cache"));
  if (left) body.push(t("library.bulk_left", { n: fmtInt(left) }));
  return { title: t("library.delete_n_title", { n: fmtInt(go.length) }), body, go: "delete" };
}

/** A question of the bar in the page's modal <dialog>; resolves true for its action. Focus starts
 * on the way back (autofocus), and Escape keeps the tiles. */
function confirmBulk(question) {
  const dialog = $("library-bulk-dialog");
  if (dialog.open) return Promise.resolve(false);
  $("library-bulk-title").textContent = question.title;
  clear($("library-bulk-text")).append(...question.body.map((line) => h("p", null, line)));
  const go = $("library-bulk-go");
  go.textContent = question.words || (question.go === "delete" ? t("library.delete_confirm") : t("library.forget_go"));
  // "Keep them" when tiles or clouds would go; the detector's question says Cancel (``keep``)
  $("library-bulk-keep").textContent = question.keep || t("library.bulk_keep");
  go.classList.toggle("btn-danger", question.go === "delete");
  go.classList.toggle("btn-primary", question.go !== "delete");
  dialog.returnValue = "";
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "go"), { once: true });
    dialog.showModal();
  });
}

/** One of the bar's actions on the tiles picked and shown it takes (`bulkTargets`), one tile after the other
 * with the row's own requests (`POST /api/library/{name}/install|uninstall|delete|forget`); "Remove
 * from the list…" takes a tile X-Plane shows out of it first, and "Delete…" and "Remove from the
 * list…" ask first. A tile that fails is said, the others go on; the toast says what was done. */
async function bulkLibraryAction(action) {
  if (state.filing || state.bulk) return;
  const picked = pickedShown(shownLibraryRows(libraryTiles(state.library)));
  const go = bulkTargets(picked, tilesInBuilds(activeJobs()), activeJobs().length)[action];
  if (!go.length) return;
  const left = picked.length - go.length;
  if (action === "delete" && !(await confirmBulk(deleteManyQuestion(go, left)))) return;
  if (action === "forget" && !(await confirmBulk(forgetQuestion(go, left)))) return;
  const errors = clear($("library-errors"));
  state.bulk = action;
  renderLibrary();
  let done = 0;
  let freed = 0;
  try {
    for (const e of go) {
      try {
        if (action === "forget" && e.installed) {
          const out = libraryRequest(e, "uninstall");
          await api("POST", out.path, out.body);
        }
        const req = libraryRequest(e, action);
        const res = await api("POST", req.path, req.body);
        freed += Number(res?.freed_bytes) || 0;
        if (action === "delete" || action === "forget") state.libraryPicked.delete(libraryKey(e));
        done += 1;
      } catch (err) {
        errors.append(libraryErrorCard(err, e));
      }
    }
  } finally {
    state.bulk = null;
    await loadLibrary();
    loadStatus();
    showLibraryErrors();
  }
  if (!done) return;
  const n = fmtInt(done);
  if (action === "install") toast(t("library.bulk_added", { n }));
  else if (action === "uninstall") toast(t("library.bulk_removed", { n }));
  else if (action === "delete") toast(freed ? t("library.bulk_deleted_size", { n, size: fmtBytes(freed) }) : t("library.bulk_deleted", { n }));
  else toast(t("library.forgotten_n", { n }));
}

/** "Find" and "Find and apply…" of the Clouds group (a user's ask, discussion 23, 2026-11-12;
 * applying at once, 2026-11-15): a quick search of the clouds of each tile picked and shown that
 * the engine offers it on (`bulkTargets`' ``clouds``, ``cloudsApply``), several at once
 * (``POST /api/cloud-searches``); with ``apply``, asked first, the clouds a clear source was found
 * under then replaced without a look, a tile searched before too. The detector is asked for first,
 * as a tile's own search does. The searches go on whether or not the Library stays open; Quit
 * forgets those waiting. */
async function findLibraryClouds(apply = false) {
  if (state.filing || state.bulk) return;
  const picked = pickedShown(shownLibraryRows(libraryTiles(state.library)));
  const take = bulkTargets(picked, tilesInBuilds(activeJobs()), activeJobs().length, state.clouds || {});
  const go = apply ? take.cloudsApply : take.clouds;
  if (!go.length) return;
  const tiles = [...new Set(go.map((e) => e.tile))];
  if (apply) {
    const question = { title: t("library.apply_title", { n: fmtInt(tiles.length) }), body: [t("library.apply_text")], go: "apply", words: t("library.apply_go"), keep: t("clouds.cancel") };
    if (!(await confirmBulk(question))) return;
  }
  let res;
  try {
    res = await askSearches(tiles, apply, false);
  } catch (err) {
    const e = err?.detail?.error;
    if (e?.code !== "CLOUD_DETECTOR_ASK") return toast(errorMessage(err), "fail");
    const question = { title: t("clouds.tool_title"), body: [t("clouds.tool_text", { mb: e.context?.mb })], go: "download", words: t("clouds.tool_go"), keep: t("clouds.cancel") };
    if (!(await confirmBulk(question))) return;
    try {
      res = await askSearches(tiles, apply, true);
    } catch (again) {
      return toast(errorMessage(again), "fail");
    }
  }
  toast(startedWords(res, apply));
  await loadClouds();
  watchSearches();
}

/** What Find or Find and apply's toast says of the engine's answer (``POST /api/cloud-searches``):
 * how many tiles were taken, and how many were left aside. */
export function startedWords(res, apply) {
  const n = fmtInt(res?.started?.length || 0);
  const left = fmtInt(res?.left?.length || 0);
  if (!res?.started?.length) return apply ? t("library.apply_none") : t("library.clouds_find_none");
  const said = apply ? t("library.apply_started", { n }) : t("library.clouds_find_started", { n });
  if (!res?.left?.length) return said;
  return `${said} ${apply ? t("library.apply_left", { n: left }) : t("library.clouds_find_left", { n: left })}`;
}

/** ``POST /api/cloud-searches`` for ``tiles``, the bar's buttons waiting meanwhile. */
async function askSearches(tiles, apply, download) {
  state.bulk = "clouds";
  renderLibrary();
  try {
    return await api("POST", "/api/cloud-searches", { tiles, ...(apply ? { apply: true } : {}), ...(download ? { download: true } : {}) });
  } finally {
    state.bulk = null;
    renderLibrary();
  }
}

/** "Forget…" of the Clouds group: the clouds of the tiles picked and shown that have some
 * (`bulkTargets`' ``cloudsForget``) forgotten, asked first in one question, one tile after the
 * other (`forgetClouds`): the original photos back, the list erased. */
async function forgetPickedClouds() {
  if (state.filing || state.bulk) return;
  const picked = pickedShown(shownLibraryRows(libraryTiles(state.library)));
  const go = bulkTargets(picked, tilesInBuilds(activeJobs()), activeJobs().length, state.clouds || {}).cloudsForget;
  if (!go.length) return;
  const question = { title: t("library.clouds_forget_n_title", { n: fmtInt(go.length) }), body: [t("clouds.forget_text")], go: "delete", words: t("clouds.forget_go") };
  if (!(await confirmBulk(question))) return;
  state.bulk = "forget-clouds";
  const say = (i, n) => t("library.forgetting_n", { i, n });
  const done = await runOverTiles(go, say, (e) => forgetClouds(e.tile));
  if (done) toast(t("library.clouds_forgotten_n", { n: fmtInt(done) }));
}

/** Tiles whose night the Night group's buttons change at once: the engine's ``night.TILES_AT_ONCE``,
 * which lets in no more. */
const NIGHT_AT_ONCE = 2;

/** "Add" and "Remove" of the Night group: the night textures of the tiles picked and
 * shown that it takes (`bulkTargets`' ``night``, ``nightOff``) drawn in their folders as a build
 * draws them, or taken out, two tiles at a time (``POST /api/library/{name}/night``), between
 * builds. Nothing else of a tile changes. */
async function nightLibraryTiles(on) {
  if (state.filing || state.bulk) return;
  const picked = pickedShown(shownLibraryRows(libraryTiles(state.library)));
  const go = bulkTargets(picked, tilesInBuilds(activeJobs()), activeJobs().length)[on ? "night" : "nightOff"];
  if (!go.length) return;
  state.bulk = on ? "night" : "night-off";
  const say = (i, n) => (on ? t("library.night_adding_n", { i, n }) : t("library.night_removing_n", { i, n }));
  const night = (e) => {
    const req = libraryRequest(e, "night");
    return api("POST", req.path, { ...req.body, on });
  };
  const done = await runOverTiles(go, say, night, NIGHT_AT_ONCE);
  const n = fmtInt(done);
  if (done) toast(on ? t("library.night_added_n", { n }) : t("library.night_removed_n", { n }));
}

/** ``work(e)`` for each tile of ``go``, ``atOnce`` tiles at a time, the bar's run (``state.bulk``,
 * set by the caller) said by its line in ``say(i, n)``'s words (``i`` the tiles begun) with Stop,
 * which ends it once the tiles under way are done; a tile that fails is said, the others go on, and
 * the Library is read again at the end. Returns how many were done. */
async function runOverTiles(go, say, work, atOnce = 1) {
  const errors = clear($("library-errors"));
  state.libraryRun = { say, i: 0, n: go.length, stop: false };
  renderLibrary();
  let done = 0;
  const next = async () => {
    while (state.libraryRun.i < go.length && !state.libraryRun.stop) {
      const e = go[state.libraryRun.i];
      state.libraryRun.i += 1;
      renderLibraryRun();
      try {
        await work(e);
        done += 1;
      } catch (err) {
        errors.append(libraryErrorCard(err, e));
      }
    }
  };
  try {
    await Promise.all(Array.from({ length: atOnce }, next));
  } finally {
    state.bulk = null;
    state.libraryRun = null;
    renderLibraryRun();
    await loadLibrary();
    showLibraryErrors();
  }
  return done;
}

/** The searches under way and waiting, read every second while there are some, one reading at a
 * time (a reading asked during one follows it): the line is said again at each; the table is drawn
 * again only when a tile's step or phase changes (its cell's words), and a tile's cell read again
 * (`moved`), alone, when its work moves on, its search ended, a cloud's images in, its Apply
 * ended, or it left the line: its counts follow the work (a user, 2026-11-15). Drawn every second,
 * a tooltip under the pointer went away each time. */
let searchesNext = null;
let searchesReading = false;
let searchesAgain = false;
function watchSearches() {
  if (searchesReading) {
    searchesAgain = true;
    return;
  }
  clearTimeout(searchesNext);
  readSearches();
}

async function readSearches() {
  searchesReading = true;
  let list = state.searches;
  try {
    list = (await api("GET", "/api/cloud-searches"))?.searches || [];
  } catch (_err) {
    list = []; // an engine without them (mock, older), or gone: nothing said
  }
  const before = state.searches || [];
  const shape = (all) => all.map((x) => `${x.tile}:${x.phase}`).join(",");
  const counted = moved(before, list);
  const redraw = shape(before) !== shape(list);
  state.searches = list;
  renderSearches();
  if (counted.length) loadClouds(counted);
  else if (redraw) renderLibrary();
  searchesReading = false;
  if (searchesAgain) {
    searchesAgain = false;
    readSearches();
  } else if (list.length) searchesNext = setTimeout(readSearches, 1000);
}

/** The tiles whose work moved on between two readings of the searches (``before``, ``now``): their
 * step or their clouds' images left changed, or they left the line; their cells say it. */
export function moved(before, now) {
  const step = (x) => `${x.step}:${x.images || 0}`;
  const was = new Map((before || []).map((x) => [x.tile, step(x)]));
  const out = (before || []).filter((x) => !(now || []).some((y) => y.tile === x.tile)).map((x) => x.tile);
  for (const x of now || []) if (was.has(x.tile) && was.get(x.tile) !== step(x)) out.push(x.tile);
  return out;
}

/** The line of the bar's run (Forget… of the clouds, the Night's Add and Remove): how many tiles of
 * how many it has begun, and its Stop. */
function renderLibraryRun() {
  const run = state.libraryRun;
  $("library-run").hidden = !run;
  setText($("library-run-text"), run ? run.say(fmtInt(run.i), fmtInt(run.n)) : "");
  $("library-run-stop").disabled = Boolean(run?.stop);
}

/** The run's Stop: the tiles under way are finished, the next ones are left as they are. */
function stopLibraryRun() {
  if (!state.libraryRun) return;
  state.libraryRun.stop = true;
  renderLibraryRun();
}

function renderSearches() {
  const list = state.searches || [];
  $("library-searches").hidden = !list.length;
  $("library-searches-note").hidden = !list.length;
  setText($("library-searches-text"), searchesLine(list));
}

/** "Stop": every search, those waiting too; a tile already searched keeps its clouds. */
async function stopSearches() {
  const stop = $("library-searches-stop");
  stop.disabled = true;
  try {
    await api("POST", "/api/cloud-searches/stop");
  } catch (err) {
    toast(errorMessage(err), "fail");
  } finally {
    stop.disabled = false;
  }
  watchSearches();
}

/** "Find again…" (a tile OrthoStudio XP built whose folder was moved by hand, its disk here): the
 * user shows the tile's folder or the one holding it, and the Library and every X-Plane that showed
 * the tile follow (`POST /api/library/{name}/find`, the atelier's step 2, 2026-10-05). The dialog
 * opens where the tile was, when that folder is still there. */
async function findLibraryTile(e) {
  if (libraryBusy.has(libraryKey(e))) return;
  const was = String(e.path || "").replace(/[\\/][^\\/]*$/, "");
  const folder = await chooseFolder(t("library.find_prompt", { tile: e.tile }), was || null);
  if (!folder) return;
  const req = libraryRequest(e, "find");
  await runLibraryChange(e, () => api("POST", req.path, { ...req.body, folder }), (res) => toast(foundMessage(res, e.tile)));
}

/** What the page says of a tile found again: where, and, when its roads, forests and buildings were
 * found nowhere, that a build gives them back. */
export function foundMessage(res, tile) {
  const where = String(res?.to || "").replace(/[\\/][^\\/]*$/, "");
  const found = t("library.found", { tile: res?.tile || tile, folder: homely(where) });
  return res?.overlay_lost ? `${found} ${t("library.found_no_roads")}` : found;
}

// -- tiles filed elsewhere (the atelier, step 3, 2026-10-05) ------------------------------------

/** Whether a picked row may be filed elsewhere or built again: a tile OrthoStudio XP built, where
 * the Library says, and not in a build (whose end decides where it is). */
function fileable(e, building) {
  return e.built_by === "osxp" && e.present !== false && !building.has(e.tile);
}

/** Whether a picked row may be taken off the list ("Remove from the list…"): a tile OrthoStudio XP
 * did not build, its files here or gone. A user replacing their Ortho4XP tiles with OrthoStudio XP
 * ones took them off one by one (2026-10-16). */
export function forgettable(e) {
  return e.built_by !== "osxp";
}

/** Whether a row has a box: one of the bar's buttons can take it. A tile OrthoStudio XP built that
 * a build under way or waiting holds has none: the end of the build decides what it is. */
function pickable(e, building) {
  return !(e.built_by === "osxp" && building.has(e.tile));
}

/** What each of the bar's buttons takes among the rows ``picked`` (a user asked for every action
 * of a row on the tiles picked, 2026-10-16), by the rules of the row's own buttons: ``install``
 * the tiles here that X-Plane does not show, ``uninstall`` those it shows (an imported tile whose
 * files are gone keeps that way out), ``delete`` the tiles OrthoStudio XP built, only between
 * builds (``jobs``, how many run or wait), ``forget`` the others, ``file`` those that may be
 * filed elsewhere or built again, and those the Clouds group's buttons take, as the engine says
 * in their Clouds cell (``cells``, by row path): ``clouds`` Find's (``find``: never searched,
 * nothing of it at work), ``cloudsApply`` Find and apply's (``apply``: those, and those searched
 * whose found clouds wait), ``cloudsForget`` Forget's (``forget``), and those of the Night group,
 * between builds: ``night`` the tiles OrthoStudio XP built here without night textures, ``nightOff``
 * those with (what their build says, ``built.facts.night_textures``). ``building`` the tiles a build
 * holds (`tilesInBuilds`). */
export function bulkTargets(picked, building, jobs = 0, cells = {}) {
  const held = (e) => e.built_by === "osxp" && building.has(e.tile);
  const cell = (e, key) => cells?.[e.path]?.[key] === true && !held(e);
  const file = picked.filter((e) => fileable(e, building));
  const ours = jobs ? [] : file;
  const lit = (e) => Boolean(e.built?.facts?.night_textures);
  return {
    night: ours.filter((e) => !lit(e)),
    nightOff: ours.filter(lit),
    clouds: picked.filter((e) => cell(e, "find")),
    cloudsApply: picked.filter((e) => cell(e, "apply")),
    cloudsForget: picked.filter((e) => cell(e, "forget")),
    install: picked.filter((e) => e.present !== false && !e.installed && !held(e)),
    uninstall: picked.filter((e) => e.installed && (e.present !== false || e.built_by !== "osxp") && !held(e)),
    delete: jobs ? [] : picked.filter((e) => e.built_by === "osxp" && !held(e)),
    forget: picked.filter(forgettable),
    file,
  };
}

/** The box that picks a row, in the row's first column. */
function pickBox(e, key, inBuild) {
  if (inBuild) return null;
  return h("input", { type: "checkbox", class: "tile-pick", checked: state.libraryPicked.has(key), disabled: Boolean(state.filing) || Boolean(state.bulk), "aria-label": t("library.pick", { tile: e.tile }), onchange: (ev) => pickLibraryTile(key, ev.target.checked) });
}

/** A click on a tile's name: its box's click, but for a third click or a drag selecting text. */
function pickByName(ev, box) {
  if (box.disabled || ev.detail > 2) return;
  if (ev.detail === 1 && String(window.getSelection?.() || "")) return;
  box.click();
}

/** The rows the search, the folder and the "Show" choice leave, as the table shows them. */
function shownLibraryRows(rows) {
  return libraryView(rows, { query: state.librarySearch, folder: state.libraryFolder, show: state.libraryShow }, atelierFolders(state.status), state.status?.platform || "").rows;
}

function pickLibraryTile(key, on) {
  if (on) state.libraryPicked.add(key);
  else state.libraryPicked.delete(key);
  // the box shows its own state: only the bar is drawn again, and the focus stays on the box
  const rows = libraryTiles(state.library);
  renderLibraryPick(rows, shownLibraryRows(rows));
}

/** The bar over the table: "Pick all shown", how many are picked and their size, "File
 * elsewhere…" and "Build again…" for the tiles OrthoStudio XP built, "Remove from the list…" for
 * the others; the picks a row can no longer take (deleted, in a build) are let go. */
function renderLibraryPick(rows, shown) {
  const building = tilesInBuilds(activeJobs());
  const can = new Set(rows.filter((e) => pickable(e, building)).map(libraryKey));
  for (const key of [...state.libraryPicked]) if (!can.has(key)) state.libraryPicked.delete(key);
  const shownKeys = shown.map(libraryKey).filter((key) => can.has(key));
  const picked = rows.filter((e) => state.libraryPicked.has(libraryKey(e)));
  // the bar acts on the tiles picked that are shown: one picked, then hidden by the search, the
  // folder or Show, stays picked and is not touched (Delete… on "Files missing" counted the
  // tiles picked before, out of sight; a review, 2026-10-16)
  const acted = pickedShown(shown);
  $("library-pick").hidden = !can.size;
  const all = $("library-pick-all");
  const on = shownKeys.filter((key) => state.libraryPicked.has(key)).length;
  all.checked = shownKeys.length > 0 && on === shownKeys.length;
  all.indeterminate = on > 0 && on < shownKeys.length;
  all.disabled = !shownKeys.length || Boolean(state.filing) || Boolean(state.bulk);
  const bytes = acted.reduce((sum, e) => sum + (Number(e.size_bytes) || 0), 0);
  let count = "";
  if (picked.length === acted.length && picked.length) count = t("library.pick_count", { n: fmtInt(picked.length), size: fmtBytes(bytes) });
  else if (picked.length) count = t("library.pick_count_shown", { n: fmtInt(picked.length), shown: fmtInt(acted.length), size: fmtBytes(bytes) });
  setText($("library-pick-count"), count);
  // tiles are filed between builds: the button says why it waits (a review, 2026-10-05)
  const file = $("library-file");
  const waits = activeJobs().length > 0;
  const take = bulkTargets(acted, building, activeJobs().length, state.clouds || {});
  const ours = rows.some((e) => e.built_by === "osxp");
  const busy = Boolean(state.filing) || Boolean(state.bulk);
  file.hidden = !ours;
  file.disabled = !take.file.length || busy || waits;
  setAttr(file, "title", waits ? t("library.file_wait_build") : t("library.file_help"));
  // a build asked for while another runs waits for its turn: Build again does not wait
  const rebuild = $("library-rebuild");
  rebuild.hidden = !ours;
  rebuild.disabled = !take.file.length || busy || state.rebuilding;
  $("library-busy").hidden = !state.rebuildEstimating;
  $("library-act-clouds").hidden = !ours;
  $("library-clouds-find").disabled = !take.clouds.length || busy;
  $("library-clouds-apply").disabled = !take.cloudsApply.length || busy;
  $("library-clouds-forget").disabled = !take.cloudsForget.length || busy;
  // the night changes between builds, as a tile is filed: its buttons say why they wait
  $("library-act-night").hidden = !ours;
  const nightWait = waits ? t("library.night_wait_build") : null;
  $("library-night-add").disabled = !take.night.length || busy;
  setAttr($("library-night-add"), "title", nightWait || t("library.night_add_help"));
  $("library-night-remove").disabled = !take.nightOff.length || busy;
  setAttr($("library-night-remove"), "title", nightWait || t("library.night_remove_help"));
  $("library-add").disabled = !take.install.length || busy;
  $("library-remove").disabled = !take.uninstall.length || busy;
  const del = $("library-delete-picked");
  del.hidden = !ours;
  del.disabled = !take.delete.length || busy;
  setAttr(del, "title", waits ? t("library.delete_wait") : t("library.delete_picked_help"));
  const forget = $("library-forget");
  forget.hidden = !rows.some(forgettable);
  forget.disabled = !take.forget.length || busy;
  // each button says how many tiles it takes, nothing when it takes none; a group whose buttons
  // are all hidden goes with them
  const takes = { "library-add": take.install, "library-remove": take.uninstall, "library-rebuild": take.file,
    "library-file": take.file, "library-clouds-find": take.clouds, "library-clouds-apply": take.cloudsApply,
    "library-clouds-forget": take.cloudsForget, "library-night-add": take.night, "library-night-remove": take.nightOff,
    "library-forget": take.forget, "library-delete-picked": take.delete };
  for (const [id, tiles] of Object.entries(takes)) {
    setText($(`${id}-n`), $(id).disabled ? "" : `(${fmtInt(tiles.length)})`);
  }
  $("library-act-tiles").hidden = !ours;
  $("library-act-end").hidden = forget.hidden && del.hidden;
}

/** The tiles picked among ``shown``, the rows the table shows: what the bar's actions take. */
function pickedShown(shown) {
  return shown.filter((e) => state.libraryPicked.has(libraryKey(e)));
}

/** "Pick all shown": every row the search, the folder and the "Show" choice leave, or none of them. */
function pickAllShown(on) {
  const building = tilesInBuilds(activeJobs());
  for (const e of shownLibraryRows(libraryTiles(state.library))) {
    if (!pickable(e, building)) continue;
    if (on) state.libraryPicked.add(libraryKey(e));
    else state.libraryPicked.delete(libraryKey(e));
  }
  renderLibrary();
}

/** What the confirmation says of a filing's plan (`POST /api/library/file-plan`): `{title, body,
 * go}`, `go` the rows filed (moved, copied, or a whole copy reused), none when the disk lacks
 * room. */
export function filingQuestion(plan) {
  const rows = plan?.tiles || [];
  const go = rows.filter((r) => ["move", "copy", "reuse"].includes(r.how));
  const count = (how) => rows.filter((r) => r.how === how).length;
  const names = (how) => rows.filter((r) => r.how === how).map((r) => r.tile).join(", ");
  const folder = homely(plan?.folder || "");
  const body = [];
  if (count("move")) body.push(t("library.file_move", { n: fmtInt(count("move")) }));
  if (count("copy")) body.push(t("library.file_copy", { n: fmtInt(count("copy")), size: fmtBytes(plan.copy_bytes), free: fmtBytes(plan.free_bytes) }));
  if (count("reuse")) body.push(t("library.file_reuse", { n: fmtInt(count("reuse")) }));
  if (count("there")) body.push(t("library.file_skip_there", { tiles: names("there") }));
  if (count("not_whole")) body.push(t("library.file_skip_not_whole", { tiles: names("not_whole") }));
  if (count("taken")) body.push(t("library.file_skip_taken", { tiles: names("taken") }));
  if (count("imported")) body.push(t("library.file_skip_imported", { tiles: names("imported") }));
  if (count("missing")) body.push(t("library.file_skip_missing", { tiles: names("missing") }));
  if (count("in_build")) body.push(t("library.file_skip_in_build", { tiles: names("in_build") }));
  const room = plan?.room !== false;
  if (!room) body.push(t("library.file_no_room", { size: fmtBytes(plan.copy_bytes), free: fmtBytes(plan.free_bytes) }));
  else if (go.length) body.push(t("library.file_kept"));
  return { title: t("library.file_title", { n: fmtInt(go.length), folder }), body, go: room ? go : [] };
}

/** The filing question in the page's modal <dialog>; resolves true for "File". */
function confirmFiling(question) {
  const dialog = $("library-file-dialog");
  if (dialog.open) return Promise.resolve(false);
  $("library-file-title").textContent = question.title;
  clear($("library-file-text")).append(...question.body.map((line) => h("p", null, line)));
  $("library-file-go").hidden = !question.go.length;
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "file"), { once: true });
    dialog.showModal();
  });
}

/** "File elsewhere…": the folder, the plan, the question, then the tiles one at a time. */
async function fileLibraryTiles() {
  if (state.filing) return;
  const building = tilesInBuilds(activeJobs());
  const picked = pickedShown(shownLibraryRows(libraryTiles(state.library))).filter((e) => fileable(e, building));
  if (!picked.length) return;
  const folder = await chooseFolder(t("library.file_prompt", { n: fmtInt(picked.length) }));
  if (!folder) return;
  const errors = clear($("library-errors"));
  let plan;
  try {
    plan = await api("POST", "/api/library/file-plan", { tiles: picked.map((e) => ({ name: entryName(e), path: e.path })), folder });
  } catch (err) {
    errors.append(libraryErrorCard(err, picked[0]));
    showLibraryErrors();
    return;
  }
  const question = filingQuestion(plan);
  if (!(await confirmFiling(question)) || !question.go.length) return;
  await runFiling(question.go, plan.folder);
}

/** The tiles of a plan filed one at a time (`POST /api/library/{name}/file`, a request that lasts
 * as long as its copy), how far the one under way is read every second; "Stop" lets the one under
 * way stop before its next file, and the next ones wait. */
async function runFiling(go, folder) {
  state.filing = { n: go.length, i: 0, tile: null, folder, stop: false, progress: null };
  const errors = clear($("library-errors"));
  renderLibrary();
  renderFiling();
  renderDisk(); // "Free space" waits for the filing
  const timer = setInterval(pollFiling, 1000);
  let filed = 0;
  let failure = null;
  let failed = null;
  const lefts = [];
  try {
    for (const r of go) {
      if (state.filing.stop) break;
      Object.assign(state.filing, { i: state.filing.i + 1, tile: r.tile, progress: null });
      renderFiling();
      const name = String(r.path).split(/[\\/]/).pop();
      try {
        const res = await api("POST", `/api/library/${encodeURIComponent(name)}/file`, { path: r.path, folder });
        filed += 1;
        if (res?.left) lefts.push(filedLeftText(r.tile, res.left));
      } catch (err) {
        if (errorDetail(err)?.code !== "SYS_FILING_STOPPED") {
          failure = err;
          failed = r;
        }
        break;
      }
    }
  } finally {
    clearInterval(timer);
    const stopped = state.filing.stop;
    state.filing = null;
    state.libraryPicked.clear();
    renderFiling();
    await loadLibrary();
    loadStatus();
    toast(filedMessage(filed, go.length, folder, stopped));
    // an old folder a file held there stays until the user deletes it: said where, not a toast
    for (const text of lefts) errors.append(h("div", { class: "overlay-notice overlay-notice-fail" }, h("p", null, text)));
    if (failure) errors.append(libraryErrorCard(failure, failed));
    showLibraryErrors();
  }
}

/** A tile filed whose old folder could not be taken away (a file another program holds there):
 * where that folder is, for the user to delete it, since nothing lists it any more. */
export function filedLeftText(tile, path) {
  return t("library.filed_left", { tile, path: homely(path) });
}

/** What the page says once a filing is over: how many of how many, where. */
export function filedMessage(filed, n, folder, stopped) {
  const where = homely(folder);
  if (filed === n) return t("library.filed", { n: fmtInt(filed), folder: where });
  return stopped ? t("library.filed_stopped", { n: fmtInt(filed), total: fmtInt(n), folder: where }) : t("library.filed_some", { n: fmtInt(filed), total: fmtInt(n), folder: where });
}

async function pollFiling() {
  if (!state.filing) return;
  try {
    const res = await api("GET", "/api/library/filing");
    if (state.filing) state.filing.progress = res?.progress || null;
  } catch (_err) {
    return; // the line keeps what it said: the next second asks again
  }
  renderFiling();
}

/** The line under the search while tiles are filed: which one of how many, and how far. */
export function filingLine(filing) {
  if (!filing) return "";
  const head = t("library.filing", { tile: filing.tile || "", i: fmtInt(filing.i), n: fmtInt(filing.n) });
  const p = filing.progress;
  if (!p || !p.total) return head;
  const done = fmtBytes(p.done);
  const total = fmtBytes(p.total);
  return p.phase === "check" ? t("library.filing_check", { head, done, total }) : t("library.filing_copy", { head, done, total });
}

function renderFiling() {
  const line = $("library-filing");
  line.hidden = !state.filing;
  setText($("library-filing-text"), filingLine(state.filing));
  $("library-filing-stop").disabled = Boolean(state.filing?.stop);
}

/** "Stop": the tile under way stops before its next file, and stays where it was. */
async function stopFiling() {
  if (!state.filing) return;
  state.filing.stop = true;
  renderFiling();
  try {
    await api("POST", "/api/library/filing/stop", {});
  } catch (_err) {
    // the next tile is not sent: the stop holds at the end of this one
  }
}

// -- tiles built again from the Library (2026-10-15) ---------------------------------------------

/** The builds that make the tiles picked again, as the Plan's *Build* would ask for them: one per
 * imagery source (a build has one) and per night choice (a tile built with night textures keeps
 * them), each tile at its own level (the most common one is the build's, the others go in
 * `tiles_zl`), none installed: a tile X-Plane shows is built again in its own
 * folder, which X-Plane keeps showing, and one it does not show stays out. Zones, colours and
 * settings are left to the engine, which takes today's as for a Plan. A tile picked twice (two
 * folders) is built once. */
export function rebuildRequests(rows) {
  const groups = new Map();
  const seen = new Set();
  for (const e of rows) {
    if (seen.has(e.tile)) continue;
    seen.add(e.tile);
    const night = Boolean(e.built?.facts?.night_textures);
    const key = `${e.provider} ${night}`;
    if (!groups.has(key)) groups.set(key, { provider: e.provider, night, install: false, tiles: [] });
    groups.get(key).tiles.push({ tile: e.tile, zl: Number(e.zl) });
  }
  return [...groups.values()].map(({ provider, night, install, tiles }) => {
    tiles.sort((a, b) => a.tile.localeCompare(b.tile));
    const counts = new Map();
    for (const { zl } of tiles) counts.set(zl, (counts.get(zl) || 0) + 1);
    const zoom = [...counts].sort((a, b) => b[1] - a[1] || b[0] - a[0])[0][0];
    const own = Object.fromEntries(tiles.filter((x) => x.zl !== zoom).map((x) => [x.tile, x.zl]));
    return { tiles: tiles.map((x) => x.tile), provider, zoom_level: zoom, ...(Object.keys(own).length ? { tiles_zl: own } : {}), ...(night ? { overrides: { night_textures: true } } : {}), install };
  });
}

/** What the question says before tiles are built again: how many, what each keeps and what is
 * today's, the download and the disk from the engine's estimates of the builds (`POST /api/plan`),
 * what the data folder holds counted as reused, and how many X-Plane shows, which stay in it,
 * updated (`inXplane`). A disk that may run short by the Plan's rule (twice the room the builds
 * need) is said, never a reason to refuse: the figures are estimates, and a disk that fills up
 * stops a build cleanly (a user, 2026-10-16: "we block a user on an uncertainty?"). */
export function rebuildQuestion(requests, plans, inXplane = 0, unsaved = false) {
  const n = requests.reduce((sum, r) => sum + r.tiles.length, 0);
  const mb = plans.reduce((sum, p) => sum + (Number(p?.network?.mb) || 0), 0);
  const verdicts = plans.map((p) => diskVerdict(p?.disk));
  const need = verdicts.reduce((sum, v) => sum + (v.needed || 0), 0);
  const free = verdicts.find((v) => v.free !== null)?.free ?? null;
  const short = verdicts.some((v) => v.ok === false) || (free !== null && free <= 2 * need);
  const figures = { mb: fmtMB(mb), need: fmtGB(need), free: fmtGB(free) };
  const body = [t("library.rebuild_kept"), t("library.rebuild_costs", figures)];
  // what the Plan warns of, as the Plan says it (replaced clouds put back, CLOUD_PUT_BACK): the
  // disk said below in the question's own words
  for (const p of plans) for (const w of warningEntries(p || {})) if (w.code !== "SYS_DISK_FULL") body.push(codeWords(w)[0]);
  if (inXplane) body.push(t("library.rebuild_back", { n: fmtInt(inXplane) }));
  if (short) body.push(t("plan.disk_short", { need: fmtGB(need), free: fmtGB(free) }));
  if (unsaved) body.push(t("settings.unsaved_build"));
  return { title: t("library.rebuild_title", { n: fmtInt(n) }), body, go: true };
}

/** The question in the page's modal <dialog>, like the filing one; resolves true for "Build
 * again". */
function confirmRebuild(question) {
  const dialog = $("library-rebuild-dialog");
  if (dialog.open) return Promise.resolve(false);
  $("library-rebuild-title").textContent = question.title;
  clear($("library-rebuild-text")).append(...question.body.map((line) => h("p", null, line)));
  $("library-rebuild-go").hidden = !question.go;
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "rebuild"), { once: true });
    dialog.showModal();
  });
}

/** "Build again…": the builds worked out, estimated, asked, then sent like the Plan's (each one
 * waits for its turn behind a build under way); the Works screen opens on the first that starts. */
async function rebuildLibraryTiles() {
  if (state.filing || state.rebuilding) return;
  const building = tilesInBuilds(activeJobs());
  const picked = pickedShown(shownLibraryRows(libraryTiles(state.library))).filter((e) => fileable(e, building));
  if (!picked.length) return;
  const errors = clear($("library-errors"));
  state.rebuilding = true;
  state.rebuildEstimating = true;
  renderLibrary();
  try {
    const requests = rebuildRequests(picked);
    const plans = [];
    for (const { install: _install, ...req } of requests) plans.push(await api("POST", "/api/plan", req));
    state.rebuildEstimating = false;
    renderLibrary();
    const shown = new Set(picked.filter((e) => e.installed).map((e) => e.tile));
    const question = rebuildQuestion(requests, plans, shown.size, settingsUnsaved());
    if (!(await confirmRebuild(question)) || !question.go) return;
    let started = null;
    let waits = 0;
    for (const req of requests) {
      const res = await api("POST", "/api/jobs", { ...req, queue: true });
      if (res.queue_position > 0) waits = waits || res.queue_position;
      else started = started || res.job_id;
    }
    state.libraryPicked.clear();
    if (started) {
      toast(t("plan.started"));
      showScreen("works", started);
    } else {
      toast(t("plan.queued", { n: waits }));
      await refreshJobList();
    }
  } catch (err) {
    errors.append(libraryErrorCard(err, picked[0]));
    showLibraryErrors();
    refreshJobList();
  } finally {
    state.rebuilding = false;
    state.rebuildEstimating = false;
    renderLibrary();
  }
}

/** How long the folder dialog may take to show before the page says it is on its way (the File
 * Explorer's took seconds on a user's Windows). */
const FOLDER_OPENING_TOAST_MS = 800;

/** A folder dialog is being asked for or shown: a click on another Choose… button waits for it. */
let folderAsked = false;

/** A folder chosen in the platform's own dialog, opened by the engine (POST /api/choose-folder):
 * its path, or null when the user cancelled or no dialog could open (a toast says why, and
 * `onMissing` runs: the field to type the path in can then be shown).
 *
 * While the dialog opens, a second click says so instead of asking the engine again: nothing
 * showed for seconds on Windows, and the click after it answered "SYS_BUSY: A folder dialog is
 * already open" (a user, 2026-09-15). */
/** Where the Settings screen takes its colour sample: the map's centre, and the chosen source.
 *
 * ``null`` while the map has not drawn yet. In the mock mode the page draws its own image, so
 * that the preview works with no network. */
function photoSampleUrl(provider, at = null) {
  const centre = at || (planMap && planMap.mapCenter ? planMap.mapCenter() : null);
  if (!centre) return null;
  const where = { lat: centre.lat, lon: centre.lon, tile: tileName(centre.lat, centre.lon) };
  if (MOCK) return { ...where, url: `mock-photo:${centre.lat.toFixed(3)},${centre.lon.toFixed(3)}` };
  const q = new URLSearchParams({
    provider: provider || "BI",
    lat: centre.lat.toFixed(5),
    lon: centre.lon.toFixed(5),
  });
  return { ...where, url: `/api/photo-sample?${q}` };
}

async function chooseFolder(prompt, start = null, onMissing = null) {
  if (folderAsked) {
    toast(t("folder.already_open"));
    return null;
  }
  folderAsked = true;
  const slow = setTimeout(() => toast(t("folder.opening")), FOLDER_OPENING_TOAST_MS);
  try {
    const res = await api("POST", "/api/choose-folder", { prompt, start: start || null });
    return res?.path || null;
  } catch (err) {
    toast(errorMessage(err), "fail");
    if (errorDetail(err)?.code === "SYS_NO_FOLDER_DIALOG") onMissing?.();
    return null;
  } finally {
    clearTimeout(slow);
    folderAsked = false;
  }
}

/** The Ortho4XP folder imported last in this session. */
let ortho4xpFolder = null;

/** Where the import's folder dialog opens: the folder imported last, else the Ortho4XP folder of
 * the newest imported tile (…/Ortho4XP/Tiles/zOrtho4XP_…), else wherever the dialog likes. */
export function ortho4xpStart(library = state.library) {
  if (ortho4xpFolder) return ortho4xpFolder;
  const rows = libraryTiles(library).filter((e) => e.built_by === "ortho4xp").sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
  for (const e of rows) {
    const m = String(e.path || "").match(/^(.+)[\\/]Tiles[\\/][^\\/]+$/);
    if (m) return m[1];
  }
  return null;
}

/** The field to type the folder in: only where no folder dialog can open (a Linux without zenity
 * or kdialog, an engine older than the page). */
function showImportPath() {
  $("import-path-field").hidden = false;
  $("import-path").focus();
}

/** At most six tiles of a list, then "…": a line under a button, not the list itself. */
function someTiles(tiles) {
  return tiles.length > 6 ? `${tiles.slice(0, 6).join(", ")} …` : tiles.join(", ");
}

/**
 * What a look for the tiles OrthoStudio XP built said (`own`, the engine's find_tiles_receipt):
 * one sentence for each thing that happened, none when nothing did. `workshop` for the look the
 * page takes at the workshop by itself, where tiles left aside are as they should be (a tile built
 * again while X-Plane ran waits in it, listed in its own folder) and nothing is to search again.
 */
export function ownLines(own, where, { workshop = false } = {}) {
  if (!own || typeof own !== "object") return [];
  const list = (key) => (Array.isArray(own[key]) ? own[key] : []);
  const lines = [];
  const added = list("added");
  const found = list("found");
  if (added.length) lines.push(t("library.own_added", { n: fmtInt(added.length), where }));
  if (found.length) lines.push(t("library.own_found", { n: fmtInt(found.length), where }));
  const noRoads = list("no_roads");
  if (noRoads.length) lines.push(t("library.own_no_roads", { n: fmtInt(noRoads.length), tiles: someTiles(noRoads) }));
  const waiting = list("waiting");
  const n = fmtInt(waiting.length);
  if (waiting.length) lines.push(workshop ? t("library.own_waiting_workshop", { n }) : t("library.own_waiting", { n }));
  const failed = list("failed");
  if (failed.length) lines.push(t("library.own_failed", { n: fmtInt(failed.length), error: failed[0]?.error || "" }));
  if (workshop) return lines;
  const listed = Number(own.listed) || 0;
  if (listed) lines.push(t("library.own_listed", { n: fmtInt(listed) }));
  const duplicates = list("duplicates").map((d) => d?.tile).filter(Boolean);
  if (duplicates.length) lines.push(t("library.own_duplicates", { n: fmtInt(duplicates.length), tiles: someTiles(duplicates) }));
  const inXplane = list("in_xplane");
  if (inXplane.length) lines.push(t("library.own_in_xplane", { n: fmtInt(inXplane.length), tiles: someTiles(inXplane) }));
  const incomplete = list("incomplete");
  if (incomplete.length) lines.push(t("library.own_incomplete", { n: fmtInt(incomplete.length), tiles: someTiles(incomplete) }));
  return lines;
}

/**
 * The tiles OrthoStudio XP built that are in the workshop's tiles folder and not in the list,
 * taken back: asked at the page's start and whenever the Library is opened. A user moved his
 * tiles by hand, deleted from the list those he had not found again one by one, and his map
 * stayed empty while they sat in the workshop (2026-10-22). The list is read again only when
 * something changed, and the line under *Find tiles in a folder…* says what. Returns whether
 * anything changed; an engine that does not answer changes nothing.
 */
async function findInWorkshop() {
  let res = null;
  try {
    res = await api("POST", "/api/library/find-in-workshop");
  } catch (_err) {
    return false;
  }
  const lines = ownLines(res, t("library.the_workshop"), { workshop: true });
  if (lines.length) $("import-result").textContent = lines.join(" ");
  return Boolean(res?.added?.length || res?.found?.length);
}

/**
 * "Find tiles in a folder…", one button: first "Import my Ortho4XP tiles…". A user pressed
 * Import with the field still empty and nothing happened at all, and could not tell which folder
 * was meant (2026-09-21); the button then opened the folder dialog when no folder was typed, and
 * "Choose…" beside it did the same: two buttons for one thing (the same user). It now asks for the
 * folder, then imports its Ortho4XP tiles and takes back the tiles OrthoStudio XP built in it
 * (2026-10-22); the answer counts the tiles, not the overlays pack beside them, names the folder,
 * and says where it looked when it found none. A cancel changes nothing.
 */
async function importOrtho4xp(ev) {
  ev.preventDefault();
  const out = $("import-result");
  let dir = null;
  if (!$("import-path-field").hidden) {
    dir = $("import-path").value.trim();
    if (!dir) {
      out.textContent = t("library.import_type_first");
      $("import-path").focus();
      return;
    }
  } else if (state.engineOutdated) {
    showImportPath();
    out.textContent = t("library.import_type_first");
    return;
  } else {
    dir = await chooseFolder(t("library.import_prompt"), ortho4xpStart(), showImportPath);
    if (!dir) return;
  }
  out.textContent = t("app.loading");
  try {
    const res = await api("POST", "/api/library/import-ortho4xp", { folder: dir });
    ortho4xpFolder = dir;
    const entries = Array.isArray(res) ? res : res?.entries || []; // an older engine sent the list
    const tiles = entries.filter((e) => e.kind == null || e.kind === "ortho").length;
    const where = (Array.isArray(res?.searched) && res.searched.length ? res.searched : [dir]).map(homely).join(", ");
    const lines = ownLines(res?.own, homely(dir));
    if (tiles) lines.unshift(t("library.imported", { n: fmtInt(tiles), where: homely(dir) }));
    out.textContent = lines.length ? lines.join(" ") : t("library.import_none", { where });
    await loadLibrary();
    loadStatus();
  } catch (err) {
    out.textContent = errorMessage(err);
  }
}

// ------------------------------------------------------------------ Settings: questions in plain words

/** The Settings screen (settings.js): questions, presets, For experts; the draft is saved by Save. */
/** Put `next` in the draft of Settings, keeping the draft itself: the parts of the screen that stay
 * drawn keep their handlers, which write into that object (morphChildren). */
function setDraft(next) {
  const draft = state.settingsDraft;
  if (!draft || typeof draft !== "object" || !next || typeof next !== "object") {
    state.settingsDraft = next;
    return;
  }
  for (const key of Object.keys(draft)) delete draft[key];
  Object.assign(draft, next);
}

/** Whether Settings show the layout by subject, or the old one. */
const settingsBySubject = () => pageKept("osxp.settings-layout") !== "old";

function showSettingsLayout() {
  const bySubject = settingsBySubject();
  $("settings-subjects").hidden = !bySubject;
  $("settings-old").hidden = bySubject;
  const button = $("settings-layout");
  button.dataset.i18n = bySubject ? "settings.layout_old" : "settings.layout_new";
  setText(button, bySubject ? t("settings.layout_old") : t("settings.layout_new"));
}

/** Draw the settings by subject (subjects.js), on the same draft as the old layout. */
function renderSettingsBySubject() {
  if (!settingsBySubject()) return;
  const status = state.status;
  // This computer comes first when X-Plane is not found, because it asks for the folder. It is
  // chosen once, so that saving the folder does not change the subject
  if (!state.settingsSubject && status?.xplane) state.settingsSubject = status.xplane.detected ? "photos" : "computer";
  renderSubjects(
    { root: $("settings-subjects"), presets: $("subject-presets"), list: $("subject-list"), pane: $("subject-pane"), note: $("subject-search-note") },
    {
      dom: { h, morph: morphChildren },
      draft: state.settingsDraft,
      search: state.subjectSearch,
      subject: state.settingsSubject,
      chooseSubject: (id) => chooseSubject(id, true),
      isOpen: (id) => pageKept(`osxp.settings-open.${id}`) === "1",
      keepOpen: (id, open) => pageKeep(`osxp.settings-open.${id}`, open ? "1" : null),
      schema: state.schema,
      providers: state.providers,
      xplane: status?.xplane || null,
      dataDir: status?.data_dir || null,
      home: status?.home || null,
      platform: status?.platform || null,
      notHere: status?.settings_not_here,
      reveal: status?.platform ? { label: revealLabel(status.platform), open: revealPath } : null,
      chooseFolder: state.engineOutdated ? null : chooseFolder,
      photoSample: photoSampleUrl,
      patches: state.settingsPatches || null,
      changed: (text, level) => renderSettings(text, level),
    },
  );
}

/** Show another subject and end a search. From the list (``inList``), go back to where the subject
 * was left. Otherwise, after a search or on the subject already shown, start from its top. */
function chooseSubject(id, inList = false) {
  const pane = $("subject-pane");
  const shown = state.settingsSubject || "photos";
  const back = inList && !state.subjectSearch && id !== shown;
  if (back) keepPlace(pane, shown);
  state.settingsSubject = id;
  state.subjectSearch = "";
  $("subject-search").value = "";
  renderSettings();
  showPlace(pane, back ? id : null);
}

/** Open Settings by subject on the field that has the id ``id`` in the old layout. */
function focusSubjectField(id) {
  showScreen("settings");
  chooseSubject("computer"); // it holds the folder fields
  const field = $(id.replace(/^q-/, "s-"));
  field?.focus();
  field?.scrollIntoView?.({ block: "center" });
}

function renderSettings(message, kind) {
  showSettingsLayout();
  renderProfiles();
  if (!state.schema || !state.settingsDraft) return;
  loadSettingsPatches();
  renderSettingsBySubject();
  renderSettingsView(
    { root: $("settings-form"), presets: $("settings-presets"), questions: $("settings-questions"), experts: $("settings-expert-fields"), note: $("settings-search-note") },
    {
      dom: { h, clear, morph: morphChildren },
      draft: state.settingsDraft,
      search: state.settingsSearch,
      schema: state.schema,
      providers: state.providers,
      xplane: state.status?.xplane || null,
      dataDir: state.status?.data_dir || null,
      home: state.status?.home || null,
      platform: state.status?.platform || null,
      notHere: state.status?.settings_not_here,
      reveal: state.status?.platform ? { label: revealLabel(state.status.platform), open: revealPath } : null,
      chooseFolder: state.engineOutdated ? null : chooseFolder,
      photoSample: photoSampleUrl,
      patches: state.settingsPatches || null,
      changed: (text, level) => renderSettings(text, level),
    },
  );
  renderSettingsStatus(message, kind);
}

/** "Changes not saved yet", or the message of the last change: the line beside Save. */
function renderSettingsStatus(message, kind) {
  const dirty = settingsUnsaved();
  const line = $("settings-status");
  const text = message || (dirty ? t("settings.unsaved") : "");
  if (line.textContent !== text) line.textContent = text;
  if (line.classList.contains("is-fail") !== (kind === "fail")) line.classList.toggle("is-fail");
  renderUnsaved();
}

/** Answers changed in Settings and not yet saved: a build would not use them. */
function settingsUnsaved() {
  return Boolean(state.settingsDraft && state.settings) && !sameValue(state.settingsDraft, state.settings);
}

/** For as long as Settings hold answers not saved, the Settings tab carries a dot and the Plan says a
 * build uses the settings saved before. A message on leaving Settings went by in three seconds, and
 * a user built his tile with Copernicus alone, the folder of his lidar never saved (2026-10-15). */
function renderUnsaved() {
  const dirty = settingsUnsaved();
  const tab = document.querySelector('.nav-btn[data-screen="settings"]');
  if (tab) {
    tab.classList.toggle("is-unsaved", dirty);
    if (dirty) tab.title = t("settings.unsaved");
    else tab.removeAttribute("title");
  }
  tellFrame?.();
  $("plan-unsaved").hidden = !dirty;
  // a profile cannot be left with changes not saved: its lists wait, and say why
  renderProfiles();
}

/** The Plan says in a few words what the build will use, and where to change it. */
function renderPlanSettings() {
  const parts = settingsSummary(state.settings);
  const profile = state.profiles?.named || null;
  const list = parts.join(" · ");
  $("plan-settings-summary").textContent = !parts.length ? "" : profile ? t("plan.settings_summary_profile", { name: profile, list }) : t("plan.settings_summary", { list });
  renderPlanXplane();
  renderUnsaved();
}

/** Step 1: the colours of the squares chosen, with the three sliders and the preview.
 *
 * The three levels are Settings, the square, then the zones. This control
 * writes the **squares'**: one square selected changes that one, six change the six -- which is
 * also "one colour for this build" (a user, 2026-09-18). */
function renderTileColours() {
  // a colour moved changes what a build of a tile already built would make: said with the rest
  renderTilesBuilt();
  const box = clear($("tile-colours"));
  const select = $("tile-colours-select");
  const help = $("tile-colours-help");
  const names = state.tiles;
  const ready = Boolean(planMap && planMap.zonesLoaded && planMap.zonesLoaded());
  select.disabled = !names.length || !ready;
  const shared = names.length && ready ? planMap.tilesPhoto(names) : { mixed: false, photo: null };
  const options = [
    ["", t("plan.colours_settings")],
    ["as_delivered", t("settings.q.colours_as_delivered")],
    ["softer", t("settings.q.colours_softer")],
    ["much_softer", t("settings.q.colours_much_softer")],
    ["custom", t("settings.q.colours_custom")],
  ];
  clear(select);
  if (shared.mixed) select.append(h("option", { value: "~" }, t("plan.colours_mixed")));
  for (const [value, text] of options) select.append(h("option", { value }, text));
  const photo = shared.photo;
  select.value = shared.mixed ? "~" : photo?.look || "";
  select.onchange = () => {
    if (select.value === "~") return;
    const look = select.value || null;
    planMap.setTilesPhoto(names, look ? { ...(photo || zeroPhoto()), look } : null);
    renderTileColours();
    renderPlanSettings();
  };
  setText(help, names.length ? t("plan.colours_help", { n: names.length }) : t("plan.colours_none"));
  // What carries its own colours, said even when nothing is chosen: a map repainted from an old
  // visit must never be a mystery, and the button is always within reach (a user, 2026-09-18).
  const own = ready ? planMap.ownColours() : { squares: 0, zones: 0, free: 0 };
  if (own.squares || own.zones) {
    let line;
    if (own.squares && own.zones) line = t("plan.colours_own_both", { squares: own.squares, zones: own.zones });
    else if (own.squares) line = t("plan.colours_own_squares", { n: own.squares });
    else line = t("plan.colours_own_zones", { n: own.zones });
    box.append(h("div", { class: "colours-own" },
      h("p", { class: "help" }, line),
      own.free
        ? h("button", { type: "button", class: "btn btn-accent", onclick: () => {
            const given = planMap.resetColours();
            renderTileColours();
            renderPlanSettings();
            if (given) toast(t("plan.colours_reset_done", { n: given }));
          } }, t("plan.colours_reset"))
        : null));
  }
  // Going back to what a tile already holds: the Library marks the difference, this undoes it
  // without hunting for the numbers again (a user, 2026-09-18).
  const otherwise = ready ? tilesBuiltOtherwise(names) : [];
  if (otherwise.length) {
    box.append(h("div", { class: "colours-own" },
      h("p", { class: "help" }, otherwise.length === 1
        ? t("plan.colours_built_one", { tile: otherwise[0].tile })
        : t("plan.colours_built_many", { n: otherwise.length })),
      h("button", { type: "button", class: "btn btn-accent", onclick: () => {
          planMap.setEachTilePhoto(Object.fromEntries(otherwise.map((e) => [e.tile, e.choice])));
          renderTileColours();
          renderPlanSettings();
          toast(t("plan.colours_built_done", { n: otherwise.length }));
        } }, t("plan.colours_built_take"))));
  }
  if (!names.length || !ready || shared.mixed) return;
  if (photo?.look === "custom") box.append(photoSliders(photo, (next) => {
    planMap.setTilesPhoto(names, next);
    renderTileColours();
  }));
  // no thumbnail here: the map itself is repainted with these colours
}

/** A colour choice with nothing set: what a square starts from when it takes its own. */
function zeroPhoto() {
  return { look: null, brightness: 0, contrast: 0, saturation: 0 };
}

/** The colours Settings answers, for a square that names none. */
function settingsPhoto() {
  const essential = state.settings?.essential || {};
  const expert = state.settings?.expert || {};
  return photoValues(essential.photo_look, {
    brightness: expert.photo_brightness,
    contrast: expert.photo_contrast,
    saturation: expert.photo_saturation,
  });
}

/** The three sliders of "my own values", for a square or a zone; ``onchange`` gets the choice. */
function photoSliders(photo, onchange) {
  const box = h("div", { class: "colour-values" });
  for (const [key, label] of [
    ["brightness", t("settings.x.photo_brightness")],
    ["contrast", t("settings.x.photo_contrast")],
    ["saturation", t("settings.x.photo_saturation")],
  ]) {
    const id = `photo-${key}-${Math.random().toString(36).slice(2, 8)}`;
    const shown = h("output", { class: "colour-value", for: id });
    const min = key === "saturation" ? "-1" : "-0.5";
    const slider = h("input", { type: "range", id, min, max: "0.5", step: "0.05" });
    slider.value = String(photo[key] ?? 0);
    shown.textContent = fmtNum(Number(slider.value), 2);
    slider.addEventListener("input", () => {
      shown.textContent = fmtNum(Number(slider.value), 2);
    });
    slider.addEventListener("change", () => {
      onchange({ ...photo, look: "custom", [key]: Number(slider.value) });
    });
    box.append(h("div", { class: "colour-row" },
      h("label", { class: "sub-question-title", for: id }, label), slider, shown));
  }
  return box;
}

/** The settings shared with Live: the X-Plane folder and the check for new versions. */
const LIVE_ASKS_TOO = [["essential", "xplane_dir"], ["expert", "check_updates"]];

/** Take the values that Live saved since this page read its settings, so that Save does not write
 * the old ones back. A value being changed here stays. */
async function followLive() {
  const saved = await api("GET", "/api/settings");
  let moved = false;
  for (const [group, name] of LIVE_ASKS_TOO) {
    const now = saved[group]?.[name] ?? null;
    const known = state.settings?.[group];
    const before = known?.[name] ?? null;
    if (!known || before === now) continue;
    const draft = state.settingsDraft?.[group];
    if (draft && (draft[name] ?? null) === before) draft[name] = now;
    known[name] = now;
    moved = true;
  }
  if (!moved) return;
  await loadStatus(); // the Settings' line and the status bar
  if (state.screen === "settings") renderSettings();
}

async function saveSettings(ev) {
  ev.preventDefault();
  const err = $("settings-error");
  err.hidden = true;
  try {
    await followLive();
    // Settings are where the *next* plan starts, and nothing more: the Plan on screen is this
    // build's and is never written over. Saving used to put the settings' source and detail
    // level back into it, so a user who chose Bing there, changed only the relief here and
    // saved, built with the source of the settings and was never told; and narrowing that to
    // the settings a save had really changed still moved the plan he had set up under him
    // (a user, 2026-09-20 and the day after).
    // The profile this page believes current goes with the answers: another page of the same
    // engine (starting the app again opens one in the browser) may have made another current, and
    // Save then wrote these answers into it, its own settings lost without a word (a campaign,
    // 2026-11-04). The engine refuses with CFG_PROFILE_CHANGED.
    const profile = state.profiles ? `?profile=${encodeURIComponent(state.profiles.current || "")}` : "";
    state.settings = await api("PUT", `/api/settings${profile}`, state.settingsDraft);
    setDraft(structuredClone(state.settings));
    planChanged();  // the cost again: it was worked out with the settings of before
    await settingsSaved(t("settings.saved"));
    renderProviders();  // the list of sources, never the one the Plan shows
  } catch (e) {
    if (errorDetail(e)?.code === "CFG_PROFILE_CHANGED") {
      // the list and the saved settings as they are now: Save names the profile it would write
      // into, and Undo my changes goes back to that profile's answers; the answers on screen stay
      await loadProfiles();
      state.settings = await api("GET", "/api/settings");
      renderSettings();
    }
    showSettingsError(e);
  }
}

/** What follows any save of the settings, Save's or a new profile's. */
async function settingsSaved(message) {
  // The X-Plane folder may have changed: the Settings line, step 3 and the status bar follow it,
  // and step 3 no longer shows a refusal made with the settings of before.
  await loadStatus();
  showPlanError(null);
  renderSettings(message);
  setTimeout(() => {
    if (state.screen === "settings" && sameValue(state.settingsDraft, state.settings)) $("settings-status").textContent = "";
  }, 3000);
  renderPlanSettings();
  loadPatches(); // the folder of patches may be another one now
  loadLibrary(); // the map shows the tiles of the X-Plane folder, which may be another one now
  updateBanner?.load(); // the version button follows the setting
}

/** A save refused, in the bar of Save. */
function showSettingsError(e) {
  const err = $("settings-error");
  err.hidden = false;
  // the page's words for the code and its remedy: which folder, and what to do (a user on a
  // computer without X-Plane read only "XP_DIR_NOT_FOUND: The X-Plane 12 folder was not found")
  const d = errorDetail(e);
  // a number out of its range: the field's name and the values it takes, not the setting's key
  const refused = d?.code === "CFG_VALUE_INVALID" ? refusedValueText(d.context, state.schema) : null;
  const detail = refused || errorWords(e);
  err.textContent = t("settings.invalid", { detail });
}

function resetSettings() {
  setDraft(structuredClone(state.settings));
  $("settings-error").hidden = true;
  renderSettings();
}

/** The default value of every setting, to save or not. */
function defaultSettings() {
  if (!state.schema) return;
  setDraft(defaultsKeepingFolders(state.schema, state.settingsDraft));
  renderSettings();
}

// ------------------------------------------------------------------ Settings: the profiles

/** The names of the settings profiles. A computer has none until a second set of settings is kept,
 * and the page then shows no list: nothing changes for those who never make one (a user asked to
 * keep settings by name and choose them for each build, 2026-11-02). */
function profileNames() {
  return Array.isArray(state.profiles?.profiles) ? state.profiles.profiles : [];
}

/** The lists of profiles show while the engine names one, from the second on (`named`). */
function profilesShown() {
  return Boolean(state.profiles?.named);
}

async function loadProfiles() {
  try {
    state.profiles = await api("GET", "/api/profiles");
    state.profilesError = null;
  } catch (e) {
    state.profiles = null;
    // an engine from before the profiles has no route, which its banner says; a file it cannot
    // read is said at the top of Settings
    state.profilesError = e instanceof ApiError && e.status === 404 ? null : errorWords(e);
  }
}

/** Say an error in the page's words, without its code. */
function errorWords(e) {
  const d = errorDetail(e);
  return d?.code ? codeWords(d).filter(Boolean).join(" ") : errorMessage(e);
}

/** What a change of the profiles gives back: the list, and the settings saved, which the draft
 * then shows. */
function profilesAnswered(answer) {
  state.profiles = { current: answer.current, named: answer.named, profiles: answer.profiles, computer: answer.computer };
  state.profilesError = null;
  if (answer.settings) {
    state.settings = answer.settings;
    setDraft(structuredClone(answer.settings));
  }
}

/** Another profile chosen: step 1's source and detail level are its own, since its list stands
 * above them there and says so. A plain Save leaves them as the pilot set them (saveSettings). */
function planTakesProfile() {
  const essential = state.settings?.essential || {};
  if (essential.zoom_level) state.planZl = Number(essential.zoom_level);
  renderProviders(essential.provider || "BI");
  planChanged();
}

function renderProfiles() {
  renderSettingsProfile();
  renderSaveButtons();
  renderPlanProfile();
}

/** The top of Settings, from the second profile on: the profile Save writes into, with Rename and
 * Delete beside it; a rename or a deletion is asked on that same line. With changes not saved, the
 * list waits: changing profile then would lose them without a word. */
function renderSettingsProfile() {
  const box = $("settings-profile");
  const names = profileNames();
  const current = state.profiles?.current || "";
  const edit = state.profileEdit;
  const dirty = settingsUnsaved();
  const busy = state.profileBusy;
  const shown = profilesShown() || Boolean(state.profilesError);
  const drawn = JSON.stringify([shown, names, current, edit?.mode || "", dirty, busy, state.profileError, state.profilesError, language()]);
  if (box.dataset.drawn === drawn) return;
  box.dataset.drawn = drawn;
  box.hidden = !shown;
  const focused = box.contains(document.activeElement) ? document.activeElement.id : null;
  clear(box);
  if (!shown) return;
  if (state.profilesError) {
    box.append(h("p", { class: "error-inline" }, t("settings.profile_unread", { detail: state.profilesError })));
    return;
  }
  let row;
  if (edit?.mode === "rename") {
    const input = h("input", { type: "text", id: "settings-profile-name", maxlength: "40", autocomplete: "off", spellcheck: "false", "aria-invalid": state.profileError ? "true" : null });
    input.value = edit.value ?? current;
    input.addEventListener("input", () => {
      edit.value = input.value;
    });
    input.addEventListener("keydown", (ev) => {
      // Enter in a field of the form would save the settings: here it renames
      if (ev.key === "Enter") {
        ev.preventDefault();
        renameProfile(input.value);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closeProfileEdit();
      }
    });
    row = h("div", { class: "settings-profile-row" },
      h("label", { class: "settings-profile-label", for: "settings-profile-name" }, t("settings.profile_new_name")),
      input,
      h("button", { type: "button", class: "btn btn-primary", id: "settings-profile-rename-ok", disabled: busy, onclick: () => renameProfile(input.value) }, t("settings.profile_rename")),
      h("button", { type: "button", class: "btn", onclick: closeProfileEdit }, t("settings.profile_cancel")));
    queueMicrotask(() => {
      if (focused !== "settings-profile-name") input.select();
      input.focus();
    });
  } else if (edit?.mode === "delete") {
    row = h("div", { class: "settings-profile-row" },
      h("p", { class: "settings-profile-ask", role: "alert" }, t("settings.profile_delete_ask", { name: current })),
      h("button", { type: "button", class: "btn btn-danger", id: "settings-profile-delete-ok", disabled: busy, onclick: deleteProfile }, t("settings.profile_delete")),
      h("button", { type: "button", class: "btn", id: "settings-profile-keep", onclick: closeProfileEdit }, t("settings.profile_keep")));
    queueMicrotask(() => $("settings-profile-keep")?.focus());
  } else {
    const select = h("select", { id: "settings-profile-select", disabled: dirty || busy, "aria-describedby": "settings-profile-help" },
      names.map((name) => h("option", { value: name }, name)));
    select.value = current;
    select.addEventListener("change", () => switchProfile(select.value));
    row = h("div", { class: "settings-profile-row" },
      h("label", { class: "settings-profile-label", for: "settings-profile-select" }, t("settings.profile")),
      select,
      h("button", { type: "button", class: "btn", id: "settings-profile-rename", disabled: busy, onclick: () => openProfileEdit("rename") }, t("settings.profile_rename")),
      h("button", { type: "button", class: "btn", id: "settings-profile-delete", disabled: dirty || busy, onclick: () => openProfileEdit("delete") }, t("settings.profile_delete")));
    if (focused) queueMicrotask(() => $(focused)?.focus());
  }
  box.append(row);
  if (!edit) {
    box.append(h("p", { class: `help${dirty ? " is-warn" : ""}`, id: "settings-profile-help" }, dirty ? t("settings.profile_unsaved") : t("settings.profile_help")));
  }
  if (state.profileError) box.append(h("p", { class: "error-inline", role: "alert" }, state.profileError));
}

function openProfileEdit(mode) {
  state.profileEdit = { mode, value: null };
  state.profileError = null;
  renderSettingsProfile();
}

function closeProfileEdit() {
  state.profileEdit = null;
  state.profileError = null;
  renderSettingsProfile();
  $("settings-profile-select")?.focus();
}

/** Save names the profile it writes into once there are two; Save as a new profile asks for the
 * name in the same bar. */
function renderSaveButtons() {
  const name = state.profiles?.named || null;
  setText($("settings-save"), name ? t("settings.save_in", { name }) : t("settings.save"));
  const open = state.newProfile;
  for (const el of document.querySelectorAll("#settings-form .settings-main")) el.hidden = open;
  $("settings-new").hidden = !open;
  if (!open) return;
  // the profile left: its own name, or the one it takes now when it had none
  const left = state.profiles?.current || t("profiles.first_name");
  setText($("settings-new-help"), profileNames().length ? t("settings.new_help", { name: left }) : t("settings.new_help_first", { name: left }));
  $("settings-new-create").disabled = state.profileBusy;
}

function openNewProfile() {
  state.newProfile = true;
  $("settings-error").hidden = true;
  const input = $("settings-new-name");
  input.value = "";
  input.removeAttribute("aria-invalid");
  renderSaveButtons();
  input.focus();
}

function closeNewProfile() {
  state.newProfile = false;
  $("settings-error").hidden = true;
  renderSaveButtons();
  $("settings-save-new").focus();
}

/** Save as a new profile: the answers on screen, checked as Save checks them, saved under a name
 * of their own, which becomes current; the profile left keeps what it held. */
async function createProfile() {
  const input = $("settings-new-name");
  const err = $("settings-error");
  const first = t("profiles.first_name");
  const problem = profileNameProblem(input.value, profileNames().length ? profileNames() : [first]);
  if (problem) {
    err.textContent = problem;
    err.hidden = false;
    input.setAttribute("aria-invalid", "true");
    input.focus();
    return;
  }
  err.hidden = true;
  input.removeAttribute("aria-invalid");
  state.profileBusy = true;
  renderSaveButtons();
  try {
    const name = input.value.trim();
    profilesAnswered(await api("POST", "/api/profiles", { name, settings: state.settingsDraft, first_name: first }));
    state.newProfile = false;
    state.profileEdit = null;
    planTakesProfile();
    await settingsSaved(t("settings.new_done", { name: state.profiles.current }));
    toast(t("settings.new_done", { name: state.profiles.current }));
  } catch (e) {
    if (["CFG_PROFILE_NAME", "CFG_PROFILE_TAKEN"].includes(errorDetail(e)?.code)) input.setAttribute("aria-invalid", "true");
    showSettingsError(e);
  } finally {
    state.profileBusy = false;
    renderProfiles();
  }
}

/** Another profile made current, from Settings or from the Plan: its settings are saved as the
 * settings, and step 1 takes its source and detail level. */
async function switchProfile(name) {
  if (!name || name === state.profiles?.current || settingsUnsaved()) {
    renderProfiles(); // the list back on the profile in use
    return;
  }
  state.profileBusy = true;
  state.profileError = null;
  renderProfiles();
  try {
    profilesAnswered(await api("POST", "/api/profiles/current", { name }));
    planTakesProfile();
    renderSettings(t("settings.profile_switched", { name: state.profiles.current }));
    renderPlanSettings();
  } catch (e) {
    toast(errorWords(e), "fail");
    await loadProfiles();
  } finally {
    state.profileBusy = false;
    renderProfiles();
  }
}

async function renameProfile(value) {
  const current = state.profiles?.current;
  const problem = profileNameProblem(value, profileNames().filter((n) => n !== current));
  if (problem) {
    state.profileError = problem;
    renderSettingsProfile();
    return;
  }
  if (value.trim() === current) {
    closeProfileEdit();
    return;
  }
  state.profileBusy = true;
  state.profileError = null;
  renderProfiles();
  try {
    profilesAnswered(await api("POST", "/api/profiles/rename", { name: current, new_name: value.trim() }));
    state.profileEdit = null;
    renderSettings(t("settings.profile_renamed", { name: state.profiles.current }));
    renderPlanSettings();
    queueMicrotask(() => $("settings-profile-select")?.focus());
  } catch (e) {
    state.profileError = errorWords(e);
  } finally {
    state.profileBusy = false;
    renderProfiles();
  }
}

/** The current profile deleted: the first of the others becomes current, its settings with it.
 * Tiles already built are not touched. */
async function deleteProfile() {
  const name = state.profiles?.current;
  state.profileBusy = true;
  state.profileError = null;
  renderProfiles();
  try {
    profilesAnswered(await api("POST", "/api/profiles/delete", { name }));
    state.profileEdit = null;
    planTakesProfile();
    const message = t("settings.profile_deleted_now", { name, current: state.profiles.current });
    renderSettings(message);
    renderPlanSettings();
    toast(message);
  } catch (e) {
    state.profileError = errorWords(e);
  } finally {
    state.profileBusy = false;
    renderProfiles();
  }
}

/** Step 1, from the second profile on: the profile the build takes, above the source and the
 * detail level, which come with it. */
function renderPlanProfile() {
  const field = $("plan-profile");
  const shown = profilesShown();
  field.hidden = !shown;
  if (!shown) return;
  const select = $("plan-profile-select");
  const names = profileNames();
  const listed = JSON.stringify(names);
  if (select.dataset.names !== listed) {
    clear(select).append(...names.map((name) => h("option", { value: name }, name)));
    select.dataset.names = listed;
  }
  select.value = state.profiles.current;
  const dirty = settingsUnsaved();
  select.disabled = dirty || state.profileBusy;
  const help = $("plan-profile-help");
  setText(help, dirty ? t("plan.profile_unsaved") : t("plan.profile_help"));
  help.classList.toggle("is-warn", dirty);
  // step 1's source or level no longer the profile's: said, with the button that takes them
  const differs = profileDiffers(state.settings?.essential, { provider: $("provider-select").value, zl: planZl() }, state.providers);
  $("plan-profile-differs").hidden = !differs;
  if (differs) setText($("plan-profile-differs-text"), profileDiffersText(state.profiles.current, differs, sourceLabel(differs.source)));
}

// ------------------------------------------------------------------ theme + language

/** Apply a theme to the page and to the Plan's map. */
function applyTheme(theme) {
  keepTheme(theme);
  planMap?.themeChanged();
}

// ------------------------------------------------------------------ text size

// textsize.js, which OrthoStudio XP Live's page loads too; its names also here, where the tests
// of the page look for them
export { TEXT_SIZES, TEXT_TOKENS, applyTextSize, bindTextSize, savedTextSize } from "./textsize.js";

function rerenderAll() {
  applyStatic(document);
  zoomRefresh?.();
  textSizeRefresh?.();
  drawMapSize();
  renderStatus();
  // the yellow banner too: it stayed in the other language until the next status (a campaign,
  // 2026-10-25)
  renderEngineBanner();
  updateBanner?.render();
  renderProviders();
  renderTiles();
  renderPlanPanel();
  renderPlanSettings();
  renderPlanError();
  renderJobList();
  renderJob();
  renderLibrary();
  renderDisk(); // from the last measure: measuring again takes minutes on a hard disk
  renderSettings();
  planMap?.rerender();
  cloudMode?.rerender();
}

// ------------------------------------------------------------------ boot

/** Writes the zoom's level again in the page's language (zoom.js bindZoom), once the window
 * has bound it; nothing in a browser. */
let zoomRefresh = null;

/** Writes the text size's choices again in the page's language (bindTextSize). */
let textSizeRefresh = null;

/** Gives the app's frame this page's screens again, when the page is shown in one (embed.js). */
let tellFrame = null;

/**
 * What the pilot chose in the app's frame, applied as if chosen here: the frame shows the
 * language, the theme and the text size once for the app's pages (embed.js).
 */
function framePrefs({ language: wanted, theme, textSize, smallMap }) {
  if (wanted && wanted !== language()) {
    setLanguage(wanted, true);
    $("lang-select").value = language();
    rerenderAll();
    tellFrame?.();
  }
  if (theme !== undefined && theme !== null) applyTheme(theme || null);
  if (textSize) applyTextSize(textSize);
  if (smallMap !== undefined) applySmallMap(smallMap);
}

/** No tab to close where the page is a window, of its own or in the app's frame. */
function stoppedInAWindow() {
  const stopped = $("stopped").querySelector("p");
  stopped.dataset.i18n = "quit.stopped_text_window";
  stopped.textContent = t("quit.stopped_text_window");
}

/**
 * Whether this page is OrthoStudio XP's own window rather than a tab in a browser.
 *
 * pywebview writes `window.pywebview` into the page it opens (`webview/js/api.js`), and it is
 * not there yet when the page boots: it announces itself with `pywebviewready`. Asked once at
 * boot, this answered no in the window itself, and neither Cmd+F nor the zoom was ever bound
 * (measured in a real WKWebView, 2026-09-20).
 */
export function inOwnWindow() {
  return typeof window !== "undefined" && Boolean(window.pywebview);
}

/** Run `then` if this is the window, as soon as the window says so. Never in a browser. */
export function whenInOwnWindow(then) {
  if (inOwnWindow()) then();
  else window.addEventListener("pywebviewready", then, { once: true });
}

/**
 * Whether a click lands on a field's title: a label naming a field outside it. A label hands its
 * clicks to its field, the web's way of making the target bigger: a user who double-clicked a
 * setting's name to copy it saw the caret jump into the field, or a check box tick (2026-09-21).
 * A title is text, as in the Mac's and Windows' own windows, and such a click is left to the text.
 * A label around its own box ("On", a question's choice, "Also delete the downloaded images") is
 * that box's target, and keeps it.
 */
export function isTitleClick(target) {
  const label = target?.closest?.("label");
  const control = label?.control;
  return Boolean(control) && !label.contains(control);
}

async function boot() {
  trackStatusbarHeight();
  // before any other listener: the click is the text's, not the field's
  document.addEventListener("click", (ev) => {
    if (isTitleClick(ev.target)) ev.preventDefault();
  }, true);
  window.addEventListener("resize", measureMapTop);
  window.addEventListener("resize", markWideTables);
  setLanguage(detectLanguage());
  $("lang-select").value = language();
  applyTextSize(savedTextSize());
  bindMapSize();
  applyTheme(storedTheme());
  applyStatic(document);
  bindFind(); // the bar's own field and buttons: the same page runs in a browser
  bindFoot();
  textSizeRefresh = bindTextSize($("text-size"));
  bindCredits($("status-credits"));
  whenInOwnWindow(() => {
    stoppedInAWindow();
    bindFindKeys();
    zoomRefresh = bindZoom((text) => toast(text), $("status-zoom"));
  });
  // in the app's frame: Cmd+F here, the zoom the frame's (embed.js)
  tellFrame = bindFrame({
    // the screens' names as the page's own bar says them, in its language
    tabs: () => SCREENS.map((id) => ({ id, label: $("nav").querySelector(`[data-screen="${id}"]`)?.textContent || id })),
    current: () => state.screen || "plan",
    show: (id) => showScreen(id),
    shown: () => {
      followLive().catch(() => {});
      updateBanner?.load(); // Not now may have been said on Live's page
    },
    prefs: framePrefs,
    ownPrefs: () => ({ language: language(), theme: storedTheme(), textSize: savedTextSize() }),
    busy: () => (activeJobs().length ? "building" : ""),
    unsaved: () => (settingsUnsaved() ? t("settings.unsaved") : ""),
    update: () => updateBanner?.version() || null,
    checkUpdate: () => updateBanner?.check(),
    forgetUpdate: () => updateBanner?.forget(),
  });
  if (inFrame()) {
    stoppedInAWindow();
    bindFindKeys();
  }
  $("mock-badge").hidden = !MOCK;
  bindVersion(() => updateBanner?.check(), () => updateBanner?.forget());

  $("nav").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".nav-btn");
    if (btn) showScreen(btn.dataset.screen);
  });
  window.addEventListener("hashchange", routeFromHash);
  $("lang-select").addEventListener("change", (ev) => {
    setLanguage(ev.target.value, true);
    rerenderAll();
  });
  $("theme-btn").addEventListener("click", () => applyTheme(themeAsked()));

  $("tiles-clear").addEventListener("click", clearTiles);
  $("icao-input").addEventListener("input", onIcaoInput);
  $("icao-input").addEventListener("keydown", onIcaoKey);
  $("icao-input").addEventListener("blur", closeIcaoList);
  $("icao-add").addEventListener("click", addTilesFromPlace);
  $("sources-open").addEventListener("click", openSources);
  $("sources-close").addEventListener("click", () => $("sources-dialog").close());
  $("source-try").addEventListener("click", trySource);
  $("sources-form").addEventListener("submit", addSource);
  $("provider-select").addEventListener("change", () => {
    renderTilesBuilt();
    renderProviderAttribution();
    renderSourceCoverage();
    renderZlOptions();
    planChanged();
    planMap?.planChanged();
  });
  $("zl-select").addEventListener("change", () => {
    // the level of the squares chosen by hand; the flight plan's keep their own two
    state.planZl = Number($("zl-select").value) || planZl();
    renderPlanProfile();
    selectionChanged();
    renderTilesBuilt();
    planMap?.planChanged();
  });
  $("flightplan-load").addEventListener("click", loadFlightPlan);
  $("flightplan-open").addEventListener("click", openFlightPlanFile);
  $("flightplan-delete").addEventListener("click", deleteFlightPlan);
  $("flightplan-recenter").addEventListener("click", () => planMap?.fitRoute());
  for (const group of ["ends", "along"]) {
    $(`flightplan-${group}-zl`).addEventListener("change", (ev) => setFlightPlanLevel(group, ev.target.value));
  }
  $("flightplan-along-on").addEventListener("change", (ev) => setFlightPlanAlong(ev.target.checked));
  $("flightplan-radius").addEventListener("change", setFlightPlanRadius);
  // the night textures: the Plan's own choice, kept from one visit to the next
  const night = $("night-check");
  night.checked = pageKept("osxp.night") === "on";
  night.addEventListener("change", () => {
    pageKeep("osxp.night", night.checked ? "on" : "off");
    planChanged();
  });
  for (const button of document.querySelectorAll(".help-toggle")) bindHelp(button);
  keepFold($("zones-shortcuts"), "osxp.plan-zones-shortcuts");
  $("estimate-btn").addEventListener("click", estimate);
  $("build-install-btn").addEventListener("click", () => build(true));
  $("build-only-btn").addEventListener("click", () => build(false));
  $("import-form").addEventListener("submit", importOrtho4xp);
  $("disk-free").addEventListener("click", freeSpace);
  $("jobs-clear").addEventListener("click", clearJobs);
  $("disk-images").addEventListener("change", renderDisk);
  $("disk-relief").addEventListener("change", renderDisk);
  $("disk-filed").addEventListener("change", renderDisk);
  $("disk-apart").addEventListener("change", renderDisk);
  $("disk-compact").addEventListener("change", renderDisk);
  // a compacted cache's box keeps its tick: it refuses the click rather than being disabled
  $("disk-compact").addEventListener("click", (ev) => {
    if (ev.currentTarget.getAttribute("aria-disabled") === "true") ev.preventDefault();
  });
  // back to the window with Disk space showing: the data folder's disk may have gone or come
  // back meanwhile, which the tab told only at its next measure, a minute and more after it was
  // unplugged (a campaign, 2026-10-24). The status alone is read, and the tab measured again only
  // when the disk came or went: a measure takes minutes on a hard disk. With the yellow banner
  // showing, on any screen, the status is read again too: what it names may have been put right
  // meanwhile, a disk plugged back, and it stayed until something else read the status (a
  // campaign, 2026-10-25).
  const recheckStatus = async () => {
    const disk = state.screen === "disk" && !state.diskMeasuring;
    if (!disk && !failedChecks().length) return;
    const was = state.status?.data_dir?.present;
    await loadStatus();
    if (disk && state.status?.data_dir?.present !== was) loadDisk();
  };
  window.addEventListener("focus", recheckStatus);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") recheckStatus();
  });
  $("settings-search").addEventListener("input", (e) => {
    state.settingsSearch = e.target.value;
    renderSettings();
  });
  $("subject-search").addEventListener("input", (e) => {
    state.subjectSearch = e.target.value;
    renderSettings();
  });
  // keep the reader's subject when the first status comes late
  for (const type of ["pointerdown", "focusin"]) {
    $("subject-pane").addEventListener(type, () => { state.settingsSubject ||= "photos"; });
  }
  $("settings-layout").addEventListener("click", () => {
    pageKeep("osxp.settings-layout", settingsBySubject() ? "old" : null);
    renderSettings();
  });
  $("works-search").addEventListener("input", (e) => {
    state.worksSearch = e.target.value;
    renderJobList();
    if (state.job) renderJob();
  });
  $("library-search").addEventListener("input", (e) => {
    state.librarySearch = e.target.value;
    renderLibrary();
  });
  $("library-folder").addEventListener("change", (e) => {
    state.libraryFolder = e.target.value;
    renderLibrary();
  });
  $("library-show").addEventListener("change", (e) => {
    state.libraryShow = e.target.value;
    renderLibrary();
  });
  $("library-pick-all").addEventListener("change", (e) => pickAllShown(e.target.checked));
  $("library-file").addEventListener("click", fileLibraryTiles);
  $("library-rebuild").addEventListener("click", rebuildLibraryTiles);
  $("library-add").addEventListener("click", () => bulkLibraryAction("install"));
  $("library-remove").addEventListener("click", () => bulkLibraryAction("uninstall"));
  $("library-delete-picked").addEventListener("click", () => bulkLibraryAction("delete"));
  $("library-forget").addEventListener("click", () => bulkLibraryAction("forget"));
  $("library-filing-stop").addEventListener("click", stopFiling);
  $("library-run-stop").addEventListener("click", stopLibraryRun);
  // the Clouds and Night menus: closed as one of their actions starts, by a click elsewhere, or by
  // Escape
  const menus = [$("library-clouds-menu"), $("library-night-menu")];
  const fromMenu = (work) => () => {
    for (const menu of menus) menu.open = false;
    work();
  };
  $("library-clouds-find").addEventListener("click", fromMenu(() => findLibraryClouds(false)));
  $("library-clouds-apply").addEventListener("click", fromMenu(() => findLibraryClouds(true)));
  $("library-clouds-forget").addEventListener("click", fromMenu(forgetPickedClouds));
  $("library-night-add").addEventListener("click", fromMenu(() => nightLibraryTiles(true)));
  $("library-night-remove").addEventListener("click", fromMenu(() => nightLibraryTiles(false)));
  document.addEventListener("click", (ev) => {
    for (const menu of menus) if (menu.open && !menu.contains(ev.target)) menu.open = false;
  });
  for (const menu of menus) {
    menu.addEventListener("keydown", (ev) => {
      if (ev.key !== "Escape" || !menu.open) return;
      menu.open = false;
      menu.querySelector("summary").focus();
    });
  }
  $("library-searches-stop").addEventListener("click", stopSearches);
  // The Library's sort stays from one visit to the next.
  try {
    const kept = JSON.parse(pageKept(LIBRARY_SORT_KEY) || "null");
    if (kept && LIBRARY_SORT_FIRST[kept.key] && (kept.dir === 1 || kept.dir === -1)) state.librarySort = kept;
  } catch {
    // not one this page wrote: the tile order
  }
  for (const th of document.querySelectorAll("#library-table th[data-sort]")) {
    th.querySelector(".th-sort").addEventListener("click", () => {
      const key = th.dataset.sort;
      const now = state.librarySort || { key: "tile", dir: 1 };
      state.librarySort = now.key === key ? { key, dir: -now.dir } : { key, dir: 1 };
      pageKeep(LIBRARY_SORT_KEY, JSON.stringify(state.librarySort));
      renderLibrary();
    });
  }
  $("settings-form").addEventListener("submit", saveSettings);
  $("settings-save-new").addEventListener("click", openNewProfile);
  $("settings-new-create").addEventListener("click", createProfile);
  $("settings-new-cancel").addEventListener("click", closeNewProfile);
  $("settings-new-name").addEventListener("keydown", (ev) => {
    // Enter in a field of the form would save the settings: here it creates the profile
    if (ev.key === "Enter") {
      ev.preventDefault();
      createProfile();
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      closeNewProfile();
    }
  });
  $("plan-profile-select").addEventListener("change", (ev) => switchProfile(ev.target.value));
  $("plan-profile-take").addEventListener("click", () => {
    planTakesProfile();
    $("plan-profile-select").focus();
  });
  $("settings-reset").addEventListener("click", resetSettings);
  $("settings-defaults").addEventListener("click", defaultSettings);
  $("plan-settings-change").addEventListener("click", () => showScreen("settings"));
  $("plan-xplane-choose").addEventListener("click", chooseXplaneFolder);
  $("quit-btn").addEventListener("click", quitOsxp);
  $("disk-reveal").addEventListener("click", () => revealPath(dataFolderShown(state.status)));

  // The expert band remembers whether it was open: a user who works in there should not have to
  // reopen it at every visit, and one who never opens it keeps a short page (2026-09-18).
  const experts = $("settings-experts");
  if (pageKept("osxp.experts") === "open") experts.open = true;
  experts.addEventListener("toggle", () => pageKeep("osxp.experts", experts.open ? "open" : "closed"));

  planMap = createPlanMap({
    mock: MOCK,
    api,
    toast,
    errorMessage,
    errorDetail,
    clear,
    tiles: () => state.tiles,
    route: () => state.flightPlan?.plan ?? null,
    airport: () => state.airport,
    toggleTile,
    // a zone drawn outside the chosen tiles offers to add its own (a user, 2026-09-18)
    chooseTiles: (names) => sayTilesInBuild(addTiles(names)),
    providers: () => state.providers,
    planProvider: () => $("provider-select").value,
    planZl,
    tileZl,
    sweep: { start: sweepStart, to: sweepTo, end: sweepEnd },
    /** The flight plan's departure and arrival squares, which the map draws in its colour. */
    routeEnds: () => new Set([...planGroups()].filter(([, g]) => g === "ends").map(([name]) => name)),
    library: () => state.library,
    builtSummary,
    building: () => buildingOnMap(),
    engineOutdated: () => Boolean(state.engineOutdated),
    photoSliders,
    onZonesChanged: () => {
      planChanged();
      // The Library marks a tile whose square now asks for other colours: it must be drawn again
      // when the squares change, and when the document arrives after it (a user saw a tile that
      // had lost its mark, 2026-09-18).
      renderLibrary();
    },
  });
  cloudMode = createCloudMode({
    api,
    icon,
    clear,
    morph: morphChildren,
    toast,
    errorMessage,
    planMap,
    providers: () => state.providers,
    showPlan: () => showScreen("plan"),
  });
  renderTiles();
  renderPlanPanel();
  restoreFlightPlan();
  startPresence();
  // The screen shows at once and fills in as the engine answers. It used to wait for every
  // answer, and where one was slow (Windows, a big cache behind an antivirus) users saw the menu
  // alone until they clicked it (2026-09-22).
  routeFromHash();
  // Who serves, answered at once: the version, Quit, and the banner of an engine older than the
  // page do not wait for the status. An engine without the route (before API level 14) says
  // nothing here, and the status says it.
  api("GET", "/api/engine").then(renderEngine, () => {});
  const providers = api("GET", "/api/providers").then((p) => {
    state.providers = Array.isArray(p) ? p : p.providers || [];
  });
  const settings = api("GET", "/api/settings").then((s) => {
    state.settings = s;
    setDraft(structuredClone(s));
  });
  const schema = api("GET", "/api/settings/schema").then((s) => {
    state.schema = s;
  });
  const profiles = loadProfiles();
  // The Plan's source and detail level, and Settings, as soon as what they show is known,
  // whatever the rest takes.
  const early = Promise.allSettled([providers, settings, schema, profiles]).then(() => {
    const kept = chosenKept();
    if (kept) state.planZl = kept.zl;
    renderProviders(kept?.provider || state.settings?.essential?.provider || "BI");
    chosenBack = true;
    addTiles(kept?.tiles || []);
    renderPlanSettings();
    if (state.screen === "settings") renderSettings();
  });
  const results = await Promise.allSettled([
    loadStatus(),
    planMap.load(),
    api("GET", "/api/library")
      .then((l) => {
        state.library = Array.isArray(l) ? l : [];
        renderTilesBuilt(); // the squares chosen before the library arrived
      })
      .finally(() => {
        // The map opens on the tiles installed, as it always did, rather than on Europe first.
        state.libraryKnown = true;
        if (state.screen === "plan") planMap.show();
      }),
    providers,
    settings,
    schema,
    api("GET", "/api/jobs").then((j) => {
      state.jobs = Array.isArray(j) ? j : [];
    }),
    early,
  ]);
  for (const r of results) if (r.status === "rejected") toast(errorMessage(r.reason), "fail");
  routeFromHash(); // the screen shown before the answers, drawn again with them
  // A build started before the page was opened (or reloaded) shows on the map too, and the tiles
  // of those waiting cannot be chosen again.
  if (!state.jobId && state.status?.active_job) watchJob(state.status.active_job);
  jobsChanged();
  // The workshop's tiles the list lost, at the start too, for the map to show them; the Library
  // looks each time it is opened, so it did just now if it is the screen shown.
  if (state.screen !== "library") findInWorkshop().then((changed) => changed && loadLibrary());
  loadUpdate(); // not awaited: a slow GitHub must never hold the page back
  loadPatches();
}

/** The status bar is pinned at the bottom (a user asked): its height, which grows when its items
 * wrap, keeps Settings' sticky Save, the toast and scrolling to a field clear of it. */
/**
 * Measure how far down the page the map starts, as --map-top, so that the map can end above the
 * status bar, and the height of the title over it, as --map-head. Measured because the title wraps
 * in some languages and a banner can appear above.
 *
 * .plan-flow is measured rather than the map, because .map-col sticks to the top as the page
 * scrolls. Called wherever the page changes above the map: a ResizeObserver does not report a hidden
 * screen being shown.
 */
function measureMapTop() {
  const flow = document.querySelector(".plan-flow");
  if (!flow || flow.offsetParent === null) return; // hidden: the stylesheet's fallback stands
  const y = (selector) => flow.querySelector(selector).getBoundingClientRect().top;
  const head = y(".map-wrap") - y(".map-col");
  let top = head;
  for (let el = flow; el; el = el.offsetParent) top += el.offsetTop;
  const root = document.documentElement;
  for (const [name, now] of [["--map-top", `${Math.round(top)}px`], ["--map-head", `${head}px`]]) {
    if (root.style.getPropertyValue(name) !== now) root.style.setProperty(name, now);
  }
}

function trackStatusbarHeight() {
  const bar = $("statusbar");
  const set = () => document.documentElement.style.setProperty("--statusbar-h", `${bar.offsetHeight}px`);
  set();
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(set).observe(bar);
}

if (typeof document !== "undefined" && document.getElementById("main")) boot();
