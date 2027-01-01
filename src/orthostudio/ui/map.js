// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The map of the Plan screen: the engine's base layer, the
// 1° tile grid, zones drawn from visible buttons (the Ortho4XP gestures are only shortcuts), the
// zone list saved with PUT /api/zones, and the approximate sizes shown before any estimate.
// Leaflet 1.9.4 is vendored and loaded as a classic script before app.js (decision M1); without
// it the inputs of the Plan keep working and the list still edits the saved zones.
//
// Saves are conditional: each PUT carries the revision the page last received (If-Match), so two
// windows, or a window and a hand edit of zones.json, never overwrite each other unseen (409).
//
// State: the tile selection belongs to app.js (the chips), read through ctx.tiles() and toggled
// with ctx.toggleTile(). The zones, their order (index 0 wins, M4), the selected zone and the
// shape being drawn live here.

import { adjustImageData, photoValues } from "./colour.js";
import { h } from "./dom.js";
import { fmtGround, fmtInt, fmtMB, fmtNum, t } from "./i18n.js";
import { pageKeep, pageKept } from "./kept.js";
import { drawLegend, groupHead, legendList, legendOpen, legendRow, legendToggle } from "./legend.js";
import { mockPhoto } from "./preview.js";
import { sourceCovers, sourceGroups, sourceGroupTitle, sourceLabel } from "./sources.js";
import {
  LIST_PAGE,
  MAX_NAME,
  MAX_VERTICES,
  TEXTURE_MB,
  ZONE_ZL_MAX,
  ZONE_ZL_MIN,
  ZONES_FORMAT,
  clampLat,
  cleanPolygon,
  colouredRegions,
  decodeBorders,
  insertIndexForZl,
  listedZones,
  metersPerPixel,
  movedInList,
  newZoneId,
  normalizePhoto,
  normalizeZone,
  outlineGroups,
  pageRows,
  photoKey,
  parseTile,
  pointInPolygon,
  tilesInBounds,
  polygonBounds,
  polygonIsSimple,
  round9,
  samePolygon,
  routeLength,
  snapToTextureCorner,
  textureCoords,
  textureCorner,
  textureSquare,
  tileName,
  tileTextureCount,
  tilesTouched,
  wrapLon,
  zoneProblem,
  zoneTextureKeys,
} from "./geo.js";
import { lateRenderer, polygonsPath } from "./polygons.js";
import { bindWheelZoom } from "./wheelzoom.js";

export const GRID_MIN_ZOOM = 5;
export const LABEL_MIN_ZOOM = 7;
export const ZONE_MIN_ZOOM = 9;
export const DEFAULT_ZONE_ZL = 18;
const SAVE_DELAY_MS = 500;
/** How long the zones must stay as they are before the squares they take are asked again. */
const AREAS_DELAY_MS = 400;
const PAINT_MS = 3; // the most each frame spends painting the colours on the map
const MAX_LABELS = 400;
const EUROPE = [[36, -10], [60, 25]];
const WORLD = [[-85.06, -180], [85.06, 180]];
/** Highest detail level the page offers: the default mesh (ZL19). The engine refuses a zone
 * above the mesh (`ZONE_INVALID`); the document format still allows 20. */
const ZONE_ZL_OFFERED = Math.min(ZONE_ZL_MAX, 19);
const HINT_KEY = "osxp.mapHintDone";
/** Country borders (Natural Earth, public domain: vendor/borders/README.md), fetched the first
 * time they are shown. They are accurate to a few hundred metres: zoomed in closer than
 * BORDERS_MAX_ZOOM they would visibly miss the borders on the imagery, so they are hidden. */
const BORDERS_URL = "static/vendor/borders/borders.json";
export const BORDERS_MAX_ZOOM = 10;

/** Deepest zoom of the map, and the deepest level anything is built at: the level lists stop
 * there (app.js), zones too, and the engine serves no imagery past it (``map_api.py``). The map
 * went one step further, to 20, where every source was only enlarged (a user, 2026-09-25). */
const MAX_NATIVE_ZOOM = 19;
const BORDERS_KEY = "osxp.mapBorders";

/** Airports on the map (`GET /api/airports/in`), from the index the app ships: no request leaves
 * the machine, and they show over the aerial imagery, where a runway is not always obvious. A
 * user of the X-Plane.Org page asked for an OSM background to tell whether a square holds the
 * airport he wanted (2026-09-19); this answers the question itself.
 *
 * Below AIRPORTS_MIN_ZOOM there would be thousands of them: the legend says to zoom in. */
const AIRPORTS_KEY = "osxp.mapAirports";

/** The street map: OpenStreetMap rendered by OpenFreeMap, served by the engine
 * (`api/basemap.py`). A user asked for it beside the aerial imagery, as Ortho4XP offers in its
 * preview window, to tell what a square holds before building it (2026-09-19).
 *
 * It is vector, so it needs MapLibre GL, which weighs a megabyte: the renderer is loaded the
 * first time the map is asked for, never on a page that stays on the photo. */
const STREET_KEY = "osxp.mapStreet";

/** How far inside its square a tile's frame is drawn, in pixels: half the 3 px line and a pixel
 * more, so that two neighbours' frames leave the grid line between them. */
const FRAME_INSET = 2.5;

/** The tiles built and not in X-Plane on the map: shown unless the user unticked them. */
const BUILT_KEY = "osxp.mapBuilt";

/** The tiles in X-Plane on the map, OrthoStudio XP's: shown unless unticked (a user, 2026-09-26). */
const INSTALLED_KEY = "osxp.mapInstalled";

/** The same for the tiles in X-Plane Ortho4XP built. */
const INSTALLED_ORTHO4XP_KEY = "osxp.mapInstalledOrtho4xp";

/** The same for the tiles Ortho4XP built, a line of the legend of their own (2026-09-26). */
const BUILT_ORTHO4XP_KEY = "osxp.mapBuiltOrtho4xp";

/** The tiles X-Plane takes from another scenery on the map: shown unless unticked. */
const OTHER_KEY = "osxp.mapOther";

/** The legend folded away, to see the map under it (a user, 2026-09-25): open unless folded. */
const LEGEND_KEY = "osxp.mapLegend";

/** The zones' levels folded away under their title (a user, 2026-09-26): open unless folded. */
const LEGEND_ZONES_KEY = "osxp.mapLegendZones";

/** The legend's display boxes folded away under "Show" (a user, 2026-09-26): open unless folded. */
const LEGEND_SHOW_KEY = "osxp.mapLegendShow";
const MAPLIBRE_CSS = "static/vendor/maplibre/maplibre-gl.css";
const MAPLIBRE_JS = "static/vendor/maplibre/maplibre-gl.js";
const MAPLIBRE_BRIDGE = "static/vendor/maplibre/leaflet-maplibre-gl.js";
const BASEMAP_STYLE = "api/basemap/style";
const BASEMAP_ATTRIBUTION = "© OpenFreeMap © OpenMapTiles, data © OpenStreetMap contributors";
export const AIRPORTS_MIN_ZOOM = 8;
export const AIRPORTS_LABEL_ZOOM = 9;
export const AIRPORTS_LIMIT = 200;
/** Where the code sits beside its ring, in pixels: the anchor of the icon and the box the
 * decluttering works with read the same two numbers, so they cannot drift apart. */
const LABEL_DX = 11;
const LABEL_DY = 5;
const LABEL_HEIGHT = 13;
const BORDERS_RETRY_MS = [5000, 15000, 60000, 300000];

/** The delay before reading the borders again after `tries` failed readings in a row: soon at
 * first (the likely cause is OrthoStudio XP being restarted), then every five minutes. */
export function bordersRetryDelay(tries) {
  const i = Math.min(Math.max(Math.trunc(tries) || 1, 1), BORDERS_RETRY_MS.length) - 1;
  return BORDERS_RETRY_MS[i];
}

/** Plain names of the detail levels; literal keys for the i18n test. */
const DETAIL_NAMES = {
  11: () => t("detail.11"),
  12: () => t("detail.12"),
  13: () => t("detail.13"),
  14: () => t("detail.14"),
  15: () => t("detail.15"),
  16: () => t("detail.16"),
  17: () => t("detail.17"),
  18: () => t("detail.18"),
  19: () => t("detail.19"),
  20: () => t("detail.20"),
};

export function detailName(zl) {
  return DETAIL_NAMES[zl] ? DETAIL_NAMES[zl]() : `ZL${zl}`;
}

/** "Very sharp, about 40 cm per pixel · ZL18": the name first, the zoom level as secondary text. */
export function detailLabel(zl, lat) {
  return t("detail.option", { name: detailName(zl), size: fmtGround(metersPerPixel(zl, lat)), zl });
}

/** Deepest level the base layer downloads for a provider: past it Leaflet enlarges what it has.
 *
 * One expression, read by the layer (``maxNativeZoom``) and by the legend, so the line can never
 * say "enlarged" on a different zoom from the one the imagery stops improving at. A provider the
 * page does not know, or one without a level, is trusted to the map's own deepest. */
export function nativeCeiling(p) {
  return Number.isInteger(p?.max_zl) ? Math.min(MAX_NATIVE_ZOOM, p.max_zl) : MAX_NATIVE_ZOOM;
}

/** Whether the engine's answer for a map tile says that the source refuses this computer: its
 * server answered 403, which the engine passes on as a 502 carrying `NET_FORBIDDEN`
 * (`api/map_api.py`). Esri's network answers so, "Access Denied", to an address it has blocked. */
export function tileRefused(status, body) {
  return status === 502 && body?.error?.code === "NET_FORBIDDEN";
}

/** What the view on screen is worth in a build's terms, for the legend.
 *
 * The map's zoom **is** the web-mercator level, so what a pilot sees while panning is what that
 * level would put on the ground. They asked for it in those words: it "helps to get an impression
 * of just how a given provider's imagery will look at the desired ortho ZL" (a user, 2026-09-24).
 * Below the levels a build offers, the name would only repeat the number, so the ground size
 * alone is said.
 *
 * Past ``ceiling``, the deepest level the provider has, the map stops downloading and enlarges
 * the last tiles it got (``maxNativeZoom``): the pixels grow, the detail does not. The line must
 * not then promise a sharpness no build can deliver, so it says what the provider really gives.
 * A view that is not the provider's imagery (the street map, the mock) passes no ceiling.
 */
export function viewLabel(zoom, lat, ceiling = null, provider = "") {
  if (Number.isInteger(ceiling) && zoom > ceiling) {
    return t("map.view_over", {
      zl: zoom,
      provider,
      best: ceiling,
      size: fmtGround(metersPerPixel(ceiling, lat)),
    });
  }
  return DETAIL_NAMES[zoom]
    ? detailLabel(zoom, lat)
    : t("map.view_coarse", { size: fmtGround(metersPerPixel(zoom, lat)), zl: zoom });
}

function isMac() {
  if (typeof navigator === "undefined") return false;
  const platform = navigator.userAgentData?.platform || navigator.platform || navigator.userAgent || "";
  return /mac|iphone|ipad|ipod/i.test(platform);
}

/** Leaflet writes attributions with innerHTML: the provider's text must stay text (no link). */
function escapeHtml(text) {
  const table = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  return String(text).replace(/[&<>"']/g, (c) => table[c]);
}

const latLngs = (polygon) => polygon.map(([lon, lat]) => [lat, lon]);

/** The If-Match header of a save: the revision the page last received, as an entity tag (quoted,
 * `""` when no file was saved yet). No header when the engine sent no revision at all. */
export function ifMatch(revision) {
  return typeof revision === "string" ? { "If-Match": `"${revision}"` } : {};
}

/**
 * GET /api/zones as the page keeps it. `zones`: every zone the engine could read, valid or not
 * (a zone with a problem stays in the list, to be fixed or deleted); a missing or repeated id is
 * replaced, since two rows sharing an id would select, edit and delete each other. `revision`:
 * the string to send back in If-Match, or null. `marks`: zone id → the engine's reason, for the
 * problems naming a zone of the list. `fileProblems`: the messages of the other problems (an
 * unreadable entry, a file that is not JSON), which the next save replaces.
 */
export function readZonesDocument(doc) {
  const zones = [];
  const taken = new Set();
  for (const raw of doc && Array.isArray(doc.zones) ? doc.zones : []) {
    if (!raw || typeof raw !== "object") continue;
    const zone = normalizeZone(raw);
    if (typeof raw.id !== "string" || !raw.id || taken.has(zone.id)) zone.id = newZoneId(zones);
    taken.add(zone.id);
    zones.push(zone);
  }
  const tiles = {};
  const raw = doc && doc.tiles && typeof doc.tiles === "object" ? doc.tiles : {};
  for (const [name, value] of Object.entries(raw)) {
    const photo = normalizePhoto(value && value.photo);
    if (photo.look) tiles[name] = { photo };
  }
  const marks = new Map();
  const fileProblems = [];
  for (const p of doc && Array.isArray(doc.problems) ? doc.problems : []) {
    if (!p || typeof p !== "object") continue;
    if (typeof p.zone === "string" && taken.has(p.zone)) {
      const reason = String(p.reason || p.message || p.code || "");
      marks.set(p.zone, marks.has(p.zone) ? `${marks.get(p.zone)}; ${reason}` : reason);
    } else {
      const text = String(p.message || p.reason || p.code || "");
      if (text) fileProblems.push(text);
    }
  }
  return { zones, tiles, revision: doc && typeof doc.revision === "string" ? doc.revision : null, marks, fileProblems };
}

/**
 * ctx: {mock, api(method, path, body, {headers, keepalive}), toast, errorMessage, errorDetail,
 * clear, tiles(), toggleTile(name), providers(), planProvider(), planZl(), tileZl(name),
 * route() (the flight plan as the engine gave it, or null), routeEnds(),
 * airport() (the one picked in step 1, or null),
 * library(),
 * onZonesChanged()}. api() rejects with an error carrying the HTTP `status` when the engine
 * answered, without one when it could not be reached.
 */
export function createPlanMap(ctx) {
  const { clear } = ctx;
  const L = globalThis.L;
  const $ = (id) => document.getElementById(id);
  const mac = isMac();
  const keyMod = mac ? "⌘" : "Ctrl";
  const keyShift = () => (mac ? "⇧" : t("zones.key_shift"));
  const keyBack = () => (mac ? "⌫" : t("zones.key_backspace"));
  const keyDelete = () => (mac ? "⌫" : t("zones.key_delete"));

  const zs = {
    zones: [],
    tiles: {},  // tile name → {photo}: the colours a square carries of its own
    fileUnreadable: false,  // the saved file holds something this version could not read
    loaded: false, // GET /api/zones answered: the list may be edited and saved
    loading: null, // the GET in flight, shared by every caller
    loadError: null, // the engine could not be reached (network, 5xx): nothing is editable
    revision: null, // sent back as If-Match; null when the engine gave none
    fileProblems: [], // messages of the saved file's problems that name no zone of the list
    saveError: null,
    notice: null, // () => text: a plain line after a conflict
    selected: null,
    showAll: false, // step 2 lists every zone, not only those of the chosen tiles
    page: 0, // the page of the list shown (geo.js pageRows)
    scrollTo: null, // the zone the list scrolls to once drawn (turnTo)
    draft: null, // {kind: "rect" | "shape", vertices: [[lon, lat], ...]}
    nextZl: DEFAULT_ZONE_ZL,
    nextProvider: "", // "" = the tiles' imagery source
    pending: false,
    saving: false,
    saveTimer: 0,
    unloadGuard: false, // the beforeunload listener is installed
    // zone id → {reason, source}: "document" for the file's problems and the refusals of a save
    // (a successful save clears them), "build" for the refusals of a plan or a job.
    marks: new Map(),
    // zone id → {count, area}: the squares of about 1 km each zone will take, as the engine's build
    // takes them (POST /api/zones/cells), asked again once the zones change (idea 7, 2026-10-11)
    areas: new Map(),
    areasKey: "", // the zones and source the areas were asked for
    areasTimer: 0,
    areasSeq: 0, // only the answer to the last question is drawn
    hintDone: pageKept(HINT_KEY) === "1",
    installedWanted: pageKept(INSTALLED_KEY) !== "0",
    installedOrtho4xpWanted: pageKept(INSTALLED_ORTHO4XP_KEY) !== "0",
    builtWanted: pageKept(BUILT_KEY) !== "0",
    builtOrtho4xpWanted: pageKept(BUILT_ORTHO4XP_KEY) !== "0",
    ground: new Map(), // tile name → {pack, kind}: what X-Plane shows there (GET /api/xplane/ground)
    groundSeq: 0, // draw only the answer to the last request
    otherWanted: pageKept(OTHER_KEY) !== "0",
    street: {
      wanted: pageKept(STREET_KEY) === "1", // off: the imagery is what a build will use
      loading: false,
      failed: false,
    },
    airports: {
      wanted: pageKept(AIRPORTS_KEY) === "1", // off unless the user asked: markers over a photo
      rows: [],
      key: "", // the view the rows were read for
      loading: false,
      missing: false, // this machine has no airport index: the legend says so
    },
  };
  const borders = {
    wanted: pageKept(BORDERS_KEY) !== "0", // shown unless the user unticked them
    ready: false, // the lines are in layers.borders
    loading: false,
    failed: false, // the last reading failed: the legend says so, and the file is read again
    tries: 0, // failed readings in a row (bordersRetryDelay)
    timer: 0, // the next reading after a failure
  };
  let map = null;
  let base = null;
  let baseKey = null;
  let zoomControl = null;
  let band = null;
  let bandFrame = 0;
  let lastShortcut = { time: 0, x: 0, y: 0, kind: "" };
  const renderers = {}; // the zones' own, drawn a little after the rest
  const layers = {};
  // Polygons are never modified in place (an edit replaces the array): cache by identity.
  const touchedCache = new WeakMap();
  const keysCache = new WeakMap();

  // ---------------------------------------------------------------- providers and sizes

  function providerByCode(code) {
    return ctx.providers().find((p) => p.code === code) || null;
  }

  function providerLabel(code) {
    const p = providerByCode(code);
    return p ? p.name || p.code : code;
  }

  /** The source a zone of ``provider`` is built from: its own, else the tiles' (step 1). */
  function zoneSource(provider) {
    const code = provider || ctx.planProvider?.() || null;
    return code ? providerByCode(code) : null;
  }

  /** The highest level a zone of ``provider`` may take, no finer than its source's finest; a zone
   * "as the tiles" takes the tiles' source's. */
  function maxZlFor(provider) {
    const p = zoneSource(provider);
    return p && Number.isInteger(p.max_zl) ? Math.min(ZONE_ZL_OFFERED, p.max_zl) : ZONE_ZL_OFFERED;
  }

  function zoneLat(z) {
    const b = polygonBounds(z.polygon);
    const lat = (b.south + b.north) / 2;
    return Number.isFinite(lat) ? lat : centerLat(); // a zone without vertices, read from a broken file
  }

  /** Latitude of the sizes in the detail labels of new zones: the map centre, else the first tile. */
  function centerLat() {
    if (map) return map.getCenter().lat;
    const first = parseTile(ctx.tiles()[0]);
    return first ? first.lat + 0.5 : 45;
  }

  /** A detail level a zone may hold: the saved file may carry anything else. */
  function usableZl(zl) {
    return Number.isInteger(zl) && zl >= ZONE_ZL_MIN && zl <= ZONE_ZL_MAX;
  }

  /** The levels offered, plus the zone's own when the page does not offer it (a hand-edited file):
   * a select must show the level the zone really has, never the first option instead. */
  function detailOptions(provider, current, lat) {
    const max = maxZlFor(provider);
    const out = [];
    if (!usableZl(current)) out.push(h("option", { value: "", disabled: true }, t("zones.zl_unusable")));
    for (let zl = ZONE_ZL_MIN; zl <= ZONE_ZL_OFFERED; zl += 1) {
      out.push(h("option", { value: String(zl), disabled: zl > max && zl !== current }, detailLabel(zl, lat)));
    }
    if (usableZl(current) && current > ZONE_ZL_OFFERED) out.push(h("option", { value: String(current) }, detailLabel(current, lat)));
    return out;
  }

  /** A zone's source list: the tiles' own first, then grouped as step 1's (sources.js). */
  function sourceOptions(current) {
    const list = ctx.providers();
    const out = [h("option", { value: "" }, t("zones.tile_provider"))];
    const groups = sourceGroups(list, [], current);
    for (const key of ["world", "mine", "other"]) {
      if (!groups[key].length) continue;
      const options = groups[key].map((p) => h("option", { value: p.code, disabled: p.alive === false && p.code !== current }, sourceLabel(p)));
      out.push(h("optgroup", { label: sourceGroupTitle(key, false) }, ...options));
    }
    if (current && !list.some((p) => p.code === current)) out.push(h("option", { value: current }, current));
    return out;
  }

  function zoneTiles(z) {
    let tiles = touchedCache.get(z.polygon);
    if (!tiles) {
      tiles = tilesTouched(z.polygon);
      touchedCache.set(z.polygon, tiles);
    }
    return tiles;
  }

  /** The level a zone is built at: its own, or its source's finest when it asks for more, as the
   * engine builds it (zones.py `_level`): USGS stops at ZL16, and a zone saved at ZL18 builds. */
  function builtZl(z) {
    const p = zoneSource(z.provider);
    return p && Number.isInteger(p.max_zl) && usableZl(z.zl) ? Math.min(z.zl, p.max_zl) : z.zl;
  }

  function zoneKeys(z, tile) {
    let byLevel = keysCache.get(z.polygon);
    if (!byLevel) {
      byLevel = new Map();
      keysCache.set(z.polygon, byLevel);
    }
    const zl = builtZl(z);
    const k = `${zl}|${tile}`;
    if (!byLevel.has(k)) byLevel.set(k, zoneTextureKeys(z.polygon, zl, tile));
    return byLevel.get(k);
  }

  /** A zone at a tile's own level and source adds nothing there: its textures are the tile's.
   * Asked per tile since a flight plan may give its ends and its route two levels (2026-09-22). */
  function addsNothingOn(z, tile) {
    const source = ctx.planProvider();
    return builtZl(z) === ctx.tileZl(tile) && (z.provider || source) === source;
  }

  /** A zone the zones above it in the list cover whole, by the engine's answer (``zone_cells``):
   * it takes no square, so it adds nothing to download (a user saw "about 45 MB" beside "This zone
   * takes no square", and counted in the total, 2026-10-16). */
  function takesNone(z, selectedTiles = new Set(ctx.tiles())) {
    const area = sharpens(z, selectedTiles) ? zs.areas.get(z.id) : null;
    return Boolean(area) && area.count === 0;
  }

  /** Approximate extra megabytes of one zone, over every tile it covers. */
  function zoneMB(z) {
    let n = 0;
    for (const tile of zoneTiles(z)) {
      if (addsNothingOn(z, tile)) continue;
      n += zoneKeys(z, tile).length;
    }
    return n * TEXTURE_MB;
  }

  /** Megabytes of the selected tiles at their level, and of the zones inside them (shared textures once). */
  function selectionMB() {
    const source = ctx.planProvider();
    let own = 0;
    const selectedTiles = new Set(ctx.tiles());
    for (const tile of selectedTiles) own += tileTextureCount(tile, ctx.tileZl(tile));
    const keys = new Set();
    for (const z of zs.zones) {
      const tiles = zoneTiles(z).filter((tile) => selectedTiles.has(tile) && !addsNothingOn(z, tile));
      if (!tiles.length || !usableZl(z.zl) || takesNone(z, selectedTiles)) continue;
      for (const tile of tiles) {
        for (const k of zoneKeys(z, tile)) keys.add(`${tile}|${z.provider || source}|${builtZl(z)}|${k}`);
      }
    }
    return { own: own * TEXTURE_MB, extra: keys.size * TEXTURE_MB };
  }

  // ---------------------------------------------------------------- load and save

  /** GET /api/zones, one request at a time, shared by every caller (boot, Retry, a plan or job
   * request, a conflict). Never rejects. */
  function load() {
    if (!zs.loading) {
      zs.loading = fetchZones().finally(() => {
        zs.loading = null;
      });
    }
    return zs.loading;
  }

  async function fetchZones() {
    zs.loadError = null;
    zs.notice = null;
    renderStatus();
    let doc = null;
    try {
      doc = await ctx.api("GET", "/api/zones");
    } catch (err) {
      if (err?.status === 404 && !err?.detail?.error) {
        // Not an OrthoStudio XP error but the framework's "Not Found": an engine older than this page.
        zs.loaded = false;
        zs.loadError = t("app.engine_outdated");
      } else if (typeof err?.status !== "number" || err.status >= 500) {
        // Network or engine failure: editing waits until the saved zones are known, since a
        // save would overwrite them unseen.
        zs.loaded = false;
        zs.loadError = ctx.errorMessage(err);
      } else {
        // A refusal instead of the 200 of the contract: nothing to show, which the next save
        // replaces, as for a file that is not JSON.
        doc = { zones: [], revision: null, problems: [{ zone: null, message: ctx.errorMessage(err) }] };
      }
    }
    if (doc) {
      const read = readZonesDocument(doc);
      zs.zones = read.zones;
      zs.tiles = read.tiles;
      zs.revision = read.revision;
      zs.fileProblems = read.fileProblems;
      zs.marks = new Map([...read.marks].map(([id, reason]) => [id, { reason, source: "document" }]));
      zs.saveError = null;
      // Nothing could be read from a file that holds something: saving now would replace it
      // unseen, which is how a user lost his zones the day an older engine met a newer file
      // (2026-09-18). Editing waits until he says to start over.
      zs.fileUnreadable = read.zones.length === 0 && read.fileProblems.length > 0;
      zs.loaded = !zs.fileUnreadable;
    }
    // Every caller replaces the list (or finds it unavailable): an edit waiting to be saved is gone.
    clearTimeout(zs.saveTimer);
    setPending(false);
    if (zs.selected && !zoneById(zs.selected)) zs.selected = null;
    renderAll();
    ctx.onZonesChanged();
  }

  function zoneForApi(z) {
    return { id: z.id, name: z.name, zl: z.zl, provider: z.provider, photo: z.photo, polygon: z.polygon.map((p) => [p[0], p[1]]) };
  }

  /** The colours the chosen squares share, or null when they disagree (the Plan's control). */
  function tilesPhoto(names) {
    const keys = new Set();
    let photo = null;
    for (const name of names) {
      const own = zs.tiles[name]?.photo || null;
      keys.add(photoKey(own));
      if (own?.look) photo = own;
    }
    if (keys.size !== 1) return { mixed: true, photo: null };
    return { mixed: false, photo: keys.has("") ? null : photo };
  }

  /** Give every square and zone its colours back to Settings; answers how many.
   *
   * Installed tiles included: their pack records the colours it was built with, and the Library
   * says when it no longer matches, so the setting has nothing to keep for them. Sparing them
   * only made the button vanish while a pilot was working on an installed tile (a user,
   * 2026-09-18). */
  function resetColours() {
    let given = Object.keys(zs.tiles).length;
    zs.tiles = {};
    for (const z of zs.zones) {
      if (!z.photo?.look) continue;
      z.photo = { ...z.photo, look: null };
      given += 1;
    }
    if (given) changed();
    return given;
  }

  /** How many squares and zones carry colours of their own: the Plan says it even when nothing
   * is chosen, so a map repainted from an old visit is never a mystery (a user, 2026-09-18). */
  function ownColours() {
    const squares = Object.keys(zs.tiles).length;
    const zones = zs.zones.filter((z) => z.photo?.look).length;
    return { squares, zones, free: squares + zones };
  }

  /** Give each named square its own colours in one call (``null`` gives them back to Settings).
   *
   * Unlike ``setTilesPhoto`` the squares differ here: taking the colours back from the tiles
   * already built gives each square what its own pack holds (a user, 2026-09-18). */
  function setEachTilePhoto(byName) {
    for (const [name, photo] of Object.entries(byName)) {
      if (photo && photo.look) zs.tiles[name] = { photo: { ...photo } };
      else delete zs.tiles[name];
    }
    changed();
  }

  /** Give every square of ``names`` these colours (``null`` gives them back to Settings). */
  function setTilesPhoto(names, photo) {
    for (const name of names) {
      if (photo && photo.look) zs.tiles[name] = { photo: { ...photo } };
      else delete zs.tiles[name];
    }
    changed();
  }

  function documentBody() {
    // The squares' own colours travel with the zones: one file, one revision.
    const tiles = {};
    for (const [name, choice] of Object.entries(zs.tiles || {})) {
      if (choice && choice.photo && choice.photo.look) tiles[name] = { photo: choice.photo };
    }
    return { format: ZONES_FORMAT, zones: zs.zones.map(zoneForApi), tiles };
  }

  function scheduleSave() {
    if (!zs.loaded) return;
    setPending(true);
    clearTimeout(zs.saveTimer);
    zs.saveTimer = setTimeout(saveNow, SAVE_DELAY_MS);
  }

  /** PUT the whole list, on condition that the file is still the revision the page read. */
  async function saveNow() {
    clearTimeout(zs.saveTimer);
    if (!zs.loaded || !zs.pending || zs.saving) return;
    setPending(false);
    setSaving(true);
    try {
      // keepalive (small bodies only, see api() in app.js): a save under way when the page
      // closes still reaches the engine.
      const saved = await ctx.api("PUT", "/api/zones", documentBody(), { headers: ifMatch(zs.revision), keepalive: true });
      if (saved && typeof saved.revision === "string") zs.revision = saved.revision;
      const dropped = dropMarks("document"); // the engine accepted every zone of the document
      const news = dropped || Boolean(zs.saveError || zs.notice || zs.fileProblems.length);
      zs.saveError = null;
      zs.notice = null;
      zs.fileProblems = []; // the file is the list now
      if (news) {
        renderList();
        renderZones();
        renderStatus();
      }
    } catch (err) {
      if (isConflict(err)) await reloadAfterConflict();
      else noteError(err, "save");
    } finally {
      setSaving(false);
      if (zs.pending) {
        // A hidden page may be closing: no delay then.
        if (document.visibilityState === "hidden") saveNow();
        else scheduleSave();
      }
    }
  }

  function isConflict(err) {
    const d = ctx.errorDetail(err) || {};
    return d.code === "ZONE_CONFLICT" || (!d.code && (err?.status === 409 || err?.status === 412));
  }

  /** Another window or a hand edit changed the file, and nothing was written: the saved zones
   * replace the list, and the user is told that their last change was not saved. */
  async function reloadAfterConflict() {
    await load();
    if (zs.loaded) {
      zs.notice = () => t("zones.conflict");
      renderStatus();
      ctx.toast(t("zones.conflict"), "fail");
    } else {
      ctx.toast(t("zones.conflict_unloaded"), "fail");
    }
  }

  /** Save at once instead of after the delay: the page is being hidden or closed. */
  function flushSave() {
    if (zs.pending && !zs.saving) saveNow();
  }

  function setPending(value) {
    zs.pending = value;
    guardUnload();
  }

  function setSaving(value) {
    zs.saving = value;
    guardUnload();
  }

  /** Closing the page while a save waits or runs asks first. The listener only exists then: it
   * keeps some browsers from caching the page for the back button. */
  function guardUnload() {
    const busy = zs.pending || zs.saving;
    if (busy === zs.unloadGuard) return;
    zs.unloadGuard = busy;
    if (busy) window.addEventListener("beforeunload", onBeforeUnload);
    else window.removeEventListener("beforeunload", onBeforeUnload);
  }

  function onBeforeUnload(ev) {
    flushSave(); // on the wire before the browser asks, so leaving loses as little as possible
    if (!zs.pending && !zs.saving) return;
    ev.preventDefault();
    ev.returnValue = true; // browsers before Chrome 119 ask only with a return value
  }

  /** Remove the marks of one source; true when there was one. */
  function dropMarks(source) {
    let dropped = false;
    for (const [id, mark] of zs.marks) {
      if (mark.source !== source) continue;
      zs.marks.delete(id);
      dropped = true;
    }
    return dropped;
  }

  /** An engine error of a save (`"save"`) or of a plan or a job (`"build"`): a ZONE_* error marks
   * the zone it names (context.zone) with the engine's reason. True for a ZONE_* error. */
  function noteError(err, source) {
    const d = ctx.errorDetail(err) || {};
    const context = d.context && typeof d.context === "object" ? d.context : {};
    const zoneError = typeof d.code === "string" && d.code.startsWith("ZONE_");
    if (source === "save") {
      zs.saveError = ctx.errorMessage(err);
      ctx.toast(t("zones.save_failed", { detail: zs.saveError }), "fail");
    }
    const id = context.zone == null ? null : String(context.zone);
    if (zoneError && id !== null && zoneById(id)) {
      const known = zs.marks.has(id);
      zs.marks.set(id, { reason: String(context.reason || d.message || d.code), source: source === "save" ? "document" : "build" });
      if (!known) turnTo(id); // only once, as each later save brings the same refusal again
    }
    if (source === "save" || zoneError) {
      renderList();
      renderZones();
      renderStatus();
    }
    return zoneError;
  }

  /** After an edit of its level or source, a marked zone is checked again with the page's copy of
   * the format rules (geo.js): the mark goes when they find nothing, the engine having the last
   * word at the next save or estimate, or shows what they find. */
  function recheck(z) {
    if (!zs.marks.has(z.id)) return;
    const providers = ctx.providers();
    const reason = zoneProblem(z, null, providers.length ? providers : null);
    if (reason) zs.marks.set(z.id, { reason, source: "document" });
    else zs.marks.delete(z.id);
  }

  // ---------------------------------------------------------------- zone edits

  function zoneById(id) {
    return zs.zones.find((z) => z.id === id) || null;
  }

  function changed({ plan = true } = {}) {
    renderList();
    renderZones();
    renderGrid();  // a square that takes its own colours loses its fill at once
    refreshColours();  // the colours of the map follow the squares and the zones
    renderStatus();
    renderLegend();
    renderSizes();
    scheduleSave();
    if (plan) ctx.onZonesChanged();
  }

  function defaultName() {
    const names = new Set(zs.zones.map((z) => z.name));
    let n = zs.zones.length + 1;
    while (names.has(t("zones.default_name", { n }))) n += 1;
    return t("zones.default_name", { n });
  }

  function addZone(polygon) {
    const zone = { id: newZoneId(zs.zones), name: defaultName(), zl: zs.nextZl,
      provider: zs.nextProvider || null, photo: normalizePhoto(null), polygon };  // fmt: skip
    zs.zones.splice(insertIndexForZl(zs.zones, zone.zl), 0, zone);
    zs.selected = zone.id;
    turnTo(zone.id);
    changed();
  }

  function createTextureZone(lon, lat) {
    const polygon = textureSquare(lon, lat, zs.nextZl);
    const provider = zs.nextProvider || null;
    const same = zs.zones.find((z) => z.zl === zs.nextZl && z.provider === provider && samePolygon(z.polygon, polygon));
    if (same) {
      select(same.id, "map");
      ctx.toast(t("zones.exists", { name: same.name || t("zones.unnamed") }));
      return;
    }
    addZone(polygon);
  }

  /** A zone whose detail level changed goes where a new zone of that level would (sharpest first,
   * insertIndexForZl): a user who set a zone to ZL15 above a ZL18 one hid the ZL18 one entirely.
   * The arrows still reorder by hand afterwards. */
  function placeByZl(z) {
    const from = zs.zones.indexOf(z);
    if (from < 0) return;
    zs.zones.splice(from, 1);
    zs.zones.splice(insertIndexForZl(zs.zones, z.zl), 0, z);
    turnTo(z.id);
  }

  /** One row up or down in the list as shown, over the zones it leaves out (geo.js movedInList). */
  function moveZone(id, delta) {
    const next = movedInList(zs.zones, listed(), id, delta);
    if (!next) return;
    zs.zones = next;
    turnTo(id);
    changed();
  }

  function removeZone(id) {
    const i = zs.zones.findIndex((z) => z.id === id);
    if (i < 0) return;
    const list = $("zone-list");
    const hadFocus = list.contains(document.activeElement);
    const [gone] = zs.zones.splice(i, 1);
    zs.marks.delete(id);
    if (zs.selected === id) zs.selected = null;
    changed();
    if (hadFocus) {
      const next = zs.zones[i] || zs.zones[i - 1];
      const target = next ? list.querySelector(`[data-focus-key="${CSS.escape(`${next.id}:delete`)}"]`) : null;
      (target || $("zones-panel")).focus();
    }
    ctx.toast(t("zones.deleted", { name: gone.name || t("zones.unnamed") }));
  }

  /** The trash above the list: delete the zones of all its pages, after asking. Those of other
   * tiles, when the list leaves them out, stay. Tiles already built keep their sharper areas until they
   * are built again. */
  async function removeAllZones() {
    const shown = listed().length;
    if (!zs.loaded || !shown || !(await confirmRemoveAll(shown, zs.zones.length - shown))) return;
    const gone = new Set(listed().map((z) => z.id));
    if (!zs.loaded || !gone.size) return; // reloaded or unreachable while the dialog was open
    zs.zones = zs.zones.filter((z) => !gone.has(z.id));
    for (const id of gone) zs.marks.delete(id);
    if (gone.has(zs.selected)) zs.selected = null;
    changed();
    $("zones-panel").focus({ preventScroll: true }); // the trash is hidden now
    ctx.toast(t("zones.cleared", { n: fmtInt(gone.size) }));
  }

  function confirmRemoveAll(n, others) {
    const dialog = $("zones-clear-confirm");
    if (dialog.open) return Promise.resolve(false);
    const lines = [t("zones.clear_count", { n: fmtInt(n) }), ...(others ? [t("zones.clear_others", { n: fmtInt(others) })] : []), t("zones.clear_kept")];
    clear($("zones-clear-text")).append(...lines.map((line) => h("p", null, line)));
    dialog.returnValue = "";
    dialog.onkeydown = (ev) => {
      if (ev.key !== "Escape") return;
      ev.preventDefault(); // the map's Escape (cancel a drawing, deselect) ignores it
      dialog.close();
    };
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue === "clear"), { once: true });
      dialog.showModal();
    });
  }

  /** Lower a detail level to what the imagery source provides, and say so (never silent). */
  function clampZl(zl, provider) {
    const max = maxZlFor(provider);
    if (!usableZl(zl) || zl <= max) return zl; // an unusable level waits for the user's choice
    const source = provider || ctx.planProvider?.() || "";
    ctx.toast(t("zones.zl_clamped", { provider: providerLabel(source), level: detailName(max) }));
    return max;
  }

  function select(id, source) {
    const next = id && zoneById(id) ? id : null;
    const before = zs.selected;
    const moved = next !== before;
    zs.selected = next;
    if (moved || (next && source === "map")) {
      const list = $("zone-list");
      // A zone of another tile, clicked on the map, joins the list, which turns to its page;
      // deselected (Esc, a click on the map), it leaves it. Not when another row is chosen: the
      // rows would move under the pointer.
      const rows = new Set(listed().map((z) => z.id));
      const shown = [...list.querySelectorAll(".zone-item")].map((li) => li.dataset.zone);
      const away = Boolean(next) && !shown.includes(next);
      if (away) turnTo(next);
      if (away || (!next && [before, ...shown].some((id) => !rows.has(id)))) renderList();
      for (const li of list.querySelectorAll(".zone-item")) {
        li.setAttribute("aria-current", String(li.dataset.zone === next));
      }
      if (moved) renderZones();
    }
    if (!next) return;
    if (source === "map") scrollItemIntoView(next);
    if (source === "list") revealZone(zoneById(next));
  }

  /** Scroll the list itself, never the page (which would move the map away from the pointer). */
  function scrollItemIntoView(id) {
    const list = $("zone-list");
    const li = list.querySelector(`[data-zone="${CSS.escape(id)}"]`);
    if (!li) return;
    const lr = list.getBoundingClientRect();
    const ir = li.getBoundingClientRect();
    if (ir.top < lr.top) list.scrollTop -= lr.top - ir.top;
    else if (ir.bottom > lr.bottom) list.scrollTop += ir.bottom - lr.bottom;
  }

  function revealZone(zone) {
    if (!map || !zone) return;
    const bounds = L.latLngBounds(latLngs(zone.polygon));
    if (!bounds.isValid() || map.getBounds().intersects(bounds)) return;
    const zoom = Math.min(Math.max(map.getZoom(), ZONE_MIN_ZOOM), map.getBoundsZoom(bounds));
    map.setView(bounds.getCenter(), zoom);
  }

  // ---------------------------------------------------------------- drawing

  /** A shape drawn on the map, one way for every shape: a zone's (``kind`` ``rect`` or
   * ``shape``), or, given ``onShape``, a free shape for another (a cloud's outline): its
   * polygon goes to ``onShape`` and ``onEnd`` is told when the drawing ends, done or not. */
  function startDraw(kind, onShape = null, onEnd = null) {
    if (!onShape && !zs.loaded) {  // a zone goes into the zones: they must be there
      ctx.toast(zs.loadError ? t("zones.load_failed", { detail: zs.loadError }) : t("app.loading"), "fail");
      return;
    }
    zs.draft = { kind, vertices: [], onShape, onEnd };
    select(null, "draw");
    renderDraft();
  }

  /** The shape being drawn ended, done or given up: whoever drew it told (``onEnd``). */
  function cancelDraft() {
    const onEnd = zs.draft?.onEnd;
    zs.draft = null;
    renderDraft();
    onEnd?.();
  }

  function undoPoint() {
    if (!zs.draft) return;
    zs.draft.vertices.pop();
    renderDraft();
  }

  function flashBanner() {
    const box = $("map-banner");
    if (!box) return;
    box.classList.remove("flash");
    void box.offsetWidth; // restart the animation
    box.classList.add("flash");
  }

  /** A point of the shape being drawn (a rectangle corner or a free-shape point). */
  function draftPoint(lon, lat, snapped = false) {
    const d = zs.draft;
    if (!d) return;
    if (!map || viewLevel() < ZONE_MIN_ZOOM) {
      flashBanner();
      return;
    }
    const here = [round9(wrapLon(lon)), round9(clampLat(lat))];
    const point = snapped ? snapToTextureCorner(wrapLon(lon), clampLat(lat), zs.nextZl) : here;
    // A texture is about seven kilometres a side at ZL16, so a point put on its grid can land
    // kilometres from the click, and nothing said so: a user clicked in the middle of his
    // village and watched two points appear at the far corners of the map (2026-09-24). The
    // shortcut list has always said it; the moment it happens did not.
    if (snapped) {
      const km = routeLength([
        { lat: here[1], lon: here[0] },
        { lat: point[1], lon: point[0] },
      ]);
      if (km >= 0.05) {
        ctx.toast(
          t("draw.snapped", { mod: keyMod, shift: keyShift(), km: fmtNum(km, 1) }),
        );
      }
    }
    const last = d.vertices[d.vertices.length - 1];
    if (last && last[0] === point[0] && last[1] === point[1]) return;
    if (d.vertices.length >= MAX_VERTICES) {
      ctx.toast(t("draw.max_points", { max: MAX_VERTICES }), "fail");
      return;
    }
    d.vertices.push(point);
    if (d.kind === "rect" && d.vertices.length === 2) finishRect();
    else renderDraft();
  }

  function finishRect() {
    const [a, b] = zs.draft.vertices;
    const west = Math.min(a[0], b[0]);
    const east = Math.max(a[0], b[0]);
    const south = Math.min(a[1], b[1]);
    const north = Math.max(a[1], b[1]);
    if (east - west < 1e-6 || north - south < 1e-6) {
      zs.draft.vertices.pop();
      ctx.toast(t("draw.flat"), "fail");
      renderDraft();
      return;
    }
    zs.draft = null;
    renderDraft();
    addZone([[west, south], [east, south], [east, north], [west, north]]);
  }

  function finishShape() {
    const d = zs.draft;
    if (!d || d.kind !== "shape") return;
    const polygon = cleanPolygon(d.vertices);
    if (polygon.length < 3) {
      ctx.toast(t("draw.too_few"), "fail");
      flashBanner();
      return;
    }
    if (!polygonIsSimple(polygon)) {
      ctx.toast(t("draw.crossing", { back: keyBack() }), "fail");
      flashBanner();
      return;
    }
    const onShape = d.onShape || addZone;
    cancelDraft();
    onShape(polygon);
  }

  // ---------------------------------------------------------------- pointer and keys

  /** The Ortho4XP gestures, kept as shortcuts; never needed. */
  function shortcut(latlng, ev, mod, shift) {
    // macOS may deliver one Ctrl+click as a contextmenu and a click: act once.
    const kind = `${mod}${shift}`;
    const now = Date.now();
    if (now - lastShortcut.time < 500 && lastShortcut.kind === kind && Math.abs(ev.clientX - lastShortcut.x) < 4 && Math.abs(ev.clientY - lastShortcut.y) < 4) return;
    lastShortcut = { time: now, x: ev.clientX, y: ev.clientY, kind };
    if (!zs.loaded) {
      ctx.toast(zs.loadError ? t("zones.load_failed", { detail: zs.loadError }) : t("app.loading"), "fail");
      return;
    }
    if (!zs.draft) {
      const zoom = viewLevel();
      if (zoom < ZONE_MIN_ZOOM) {
        // a rectangle of tiles asked from too far ends here as a Shift click
        ctx.toast(zoom < GRID_MIN_ZOOM && !mod ? t("map.zoom_for_tiles") : t("draw.zoom_in"));
        return;
      }
      if (mod && !shift) {
        createTextureZone(wrapLon(latlng.lng), clampLat(latlng.lat));
        return;
      }
      startDraw("shape");
    }
    draftPoint(latlng.lng, latlng.lat, mod && shift); // on the grid with both keys held
  }

  function plainClick(latlng) {
    if (zs.draft) {
      draftPoint(latlng.lng, latlng.lat);
      return;
    }
    const zoom = viewLevel();
    if (zoom >= ZONE_MIN_ZOOM) {
      // Zones are picked when zoomed in only: further out a click reaches the tiles under a
      // region. The first zone of the list is the one on top, as in the build.
      const hit = zs.zones.find((z) => pointInPolygon([latlng.lng, latlng.lat], z.polygon));
      if (hit) {
        select(hit.id, "map");
        return;
      }
      if (zs.selected) {
        select(null, "map");
        return;
      }
    }
    if (zoom < GRID_MIN_ZOOM) {
      ctx.toast(t("map.zoom_for_tiles"));
      return;
    }
    const lat = Math.floor(latlng.lat);
    const lon = Math.floor(wrapLon(latlng.lng));
    if (lat < -90 || lat > 89 || lon < -180 || lon > 179) return;
    ctx.toggleTile(tileName(lat, lon));
  }

  function onMapClick(ev) {
    if (skipClick) {  // the end of a sweep, not a click on the square under the pointer
      skipClick = false;
      return;
    }
    if (othersMap()) return; // a shape being drawn takes the clicks, the map taken too
    const oe = ev.originalEvent || {};
    if (oe.detail > 1) return; // the second click of a double-click
    if (othersShape()) {  // a point, no zone gesture
      draftPoint(ev.latlng.lng, ev.latlng.lat);
      return;
    }
    const mod = Boolean(oe.ctrlKey || oe.metaKey);
    if (mod || oe.shiftKey) shortcut(ev.latlng, oe, mod, Boolean(oe.shiftKey));
    else plainClick(ev.latlng);
  }

  /** Ctrl+click on macOS opens the context menu instead of clicking (M7). */
  function onContextMenu(ev) {
    if (!map || !ev.ctrlKey || taken) return;
    ev.preventDefault();
    shortcut(map.mouseEventToLatLng(ev), ev, true, ev.shiftKey);
  }

  function onMapDblClick(ev) {
    if (!zs.draft) return;
    if (ev.originalEvent) ev.originalEvent.preventDefault();
    if (zs.draft.kind === "shape") finishShape();
  }

  // What a built tile was built with, while the pointer rests on its green outline (a user asked,
  // 2026-09-21). An element of our own rather than a Leaflet tooltip: those need the outline to be
  // interactive, and an interactive outline would take the clicks that choose the squares. It also
  // names the pack X-Plane shows there, when the Library does not list it.
  let tip = null;

  function hideTip() {
    if (tip) tip.hidden = true;
  }

  function showTip(ev) {
    const lat = Math.floor(clampLat(ev.latlng.lat));
    const lon = Math.floor(wrapLon(ev.latlng.lng));
    const name = tileName(lat, lon);
    const inXPlane = installedShown().includes(name);
    const byHand = inXPlane && putByHand().get(name); // the Library has no summary of it
    const built = !byHand && (inXPlane || builtShown().includes(name)) ? ctx.builtSummary?.(name) : null;
    const pack = byHand || otherShown().get(name);
    const lines = [built, pack && t("map.other_tip", { pack })].filter(Boolean);
    if (!lines.length) return hideTip();
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "map-tip";
      tip.setAttribute("role", "tooltip");
      map.getContainer().append(tip);
    }
    tip.replaceChildren(...lines.map((line) => h("div", null, line)));
    tip.hidden = false;
    const p = ev.containerPoint;
    tip.style.left = `${p.x + 14}px`;
    tip.style.top = `${p.y + 14}px`;
  }

  /**
   * The rectangle drawn with Shift and the mouse held down, which chooses the tiles inside it as it
   * grows. It starts once the pointer has moved a few pixels, because a Shift+click without moving
   * starts a free shape.
   */
  let sweep = null;
  let skipClick = false;
  const SWEEP_MOVE_PX = 4;
  /** Whether a mode of its own has the map (the clouds, ``clouds.js``): while it has, the clicks,
   * double-clicks, keys and the pointer's moves choose no square and pick no zone. */
  let taken = false;
  /** The map another mode's and no shape drawn: nothing of the squares and zones under it. */
  const othersMap = () => taken && !zs.draft;
  /** The shape drawn is another's (a cloud's outline, :func:`startDraw`), not a zone. */
  const othersShape = () => Boolean(zs.draft?.onShape);

  function sweepPress(ev, latlng) {
    if (taken || zs.draft || !map || viewLevel() < GRID_MIN_ZOOM) return;
    // Started on a square already chosen, the rectangle takes squares out rather than in: sweeping
    // back over them is how a user asked to drop them (2026-09-22).
    const under = tileName(Math.floor(latlng.lat), Math.floor(wrapLon(latlng.lng)));
    const removing = ctx.tiles().includes(under);
    sweep = { x: ev.clientX, y: ev.clientY, from: latlng, started: false, capped: false, removing };
    map.dragging.disable(); // the map would follow the pointer; taken back when the button is up
  }

  function sweepTo(latlng, ev) {
    if (!sweep || !map) return;
    if (!sweep.started) {
      const moved = Math.abs(ev.clientX - sweep.x) + Math.abs(ev.clientY - sweep.y);
      if (moved < SWEEP_MOVE_PX) return;
      sweep.started = true;
      ctx.sweep.start(sweep.removing);
      hideTip();
    }
    const box = [
      [wrapLon(sweep.from.lng), clampLat(sweep.from.lat)],
      [wrapLon(latlng.lng), clampLat(latlng.lat)],
    ];
    sweep.capped = ctx.sweep.to(tilesInBounds(box));
    drawSweepBox(sweep.from, latlng, sweep.removing);
  }

  /** The whole squares the rectangle takes, or takes out, drawn while the pointer moves. */
  function drawSweepBox(from, to, removing) {
    layers.draft.clearLayers();
    const south = Math.floor(Math.min(from.lat, to.lat));
    const north = Math.ceil(Math.max(from.lat, to.lat));
    const west = Math.floor(Math.min(from.lng, to.lng));
    const east = Math.ceil(Math.max(from.lng, to.lng));
    layers.draft.addLayer(
      L.rectangle([[south, west], [north, east]], { pane: "osxpDraft", className: `osxp-sweep-box${removing ? " is-removing" : ""}`, interactive: false, weight: 2 }),
    );
  }

  function sweepEnd() {
    if (!sweep) return;
    const { started, capped, removing } = sweep;
    sweep = null;
    map?.dragging.enable();
    if (!started) return; // nothing was drawn, and the draft layer is not ours to clear
    layers.draft.clearLayers();
    skipClick = true; // the click that follows the drag would toggle the square under the pointer
    const n = ctx.sweep.end();
    if (!n) return;
    if (removing) ctx.toast(t("map.swept_out", { n }));
    else if (capped) ctx.toast(t("map.swept_max", { n }));
    else ctx.toast(t("map.swept", { n }));
  }

  function onMapMouseMove(ev) {
    onGridKey(ev.originalEvent || {}); // the page does not see a key released while a menu is open
    if (othersMap()) {
      hideTip(); // the mode draws its own things over the squares
      return;
    }
    if (sweep) {
      sweepTo(ev.latlng, ev.originalEvent || {});
      if (sweep?.started) return;
    }
    if (!zs.draft || !band) {
      showTip(ev);
      return;
    }
    hideTip(); // drawing a zone: the tip would sit in the way
    const oe = ev.originalEvent || {};
    let cursor = ev.latlng;
    if (!othersShape() && (oe.ctrlKey || oe.metaKey) && oe.shiftKey) {
      const [lon, lat] = snapToTextureCorner(wrapLon(cursor.lng), clampLat(cursor.lat), zs.nextZl);
      cursor = L.latLng(lat, lon);
    }
    cancelAnimationFrame(bandFrame);
    bandFrame = requestAnimationFrame(() => renderBand(cursor));
  }

  function planVisible() {
    const screen = $("screen-plan");
    return Boolean(screen) && !screen.hidden;
  }

  /** Whether the event comes from a field, where the keys are the field's own. */
  const inField = (ev) => Boolean(ev.target?.closest?.("input, textarea, select, [contenteditable]"));

  function onKeyDown(ev) {
    if (ev.defaultPrevented || ev.altKey || !planVisible() || othersMap()) return;
    if (inField(ev)) return;
    const target = ev.target instanceof Element ? ev.target : null;
    const onMapOrZones = !target || target === document.body || Boolean(target.closest("#map-wrap, #zones-panel"));
    if (ev.key === "Escape") {
      if (zs.draft) {
        cancelDraft();
        ev.preventDefault();
      } else if (zs.selected && onMapOrZones) {
        select(null, "key");
      }
    } else if (ev.key === "Enter") {
      if (zs.draft && zs.draft.kind === "shape" && !(target && target.closest("button, a, summary"))) {
        finishShape();
        ev.preventDefault();
      }
    } else if (ev.key === "Backspace" || ev.key === "Delete") {
      if (!onMapOrZones) return;
      if (zs.draft) {
        undoPoint();
        ev.preventDefault();
      } else if (zs.selected) {
        removeZone(zs.selected);
        ev.preventDefault();
      }
    }
  }

  // ---------------------------------------------------------------- the map

  function show() {
    if (!L || typeof L.map !== "function") {
      setUnavailable();
      return;
    }
    if (map) {
      map.invalidateSize();
      return;
    }
    try {
      createMap();
      readGround();
    } catch (err) {
      console.error(err);
      map = null;
      setUnavailable();
    }
  }

  function setUnavailable() {
    const el = $("plan-map");
    if (!el) return;
    el.dataset.unavailable = "1";
    el.classList.add("is-unavailable");
    clear(el).append(h("p", { class: "placeholder" }, t("map.unavailable")));
  }

  function createMap() {
    const el = $("plan-map");
    const m = L.map(el, {
      zoomControl: false,
      boxZoom: false, // Shift+drag would zoom instead of adding a point
      doubleClickZoom: false, // a double-click finishes a free shape
      minZoom: 3,
      maxZoom: MAX_NATIVE_ZOOM, // the deepest level anything is built at
      maxBounds: WORLD,
      maxBoundsViscosity: 1,
    });
    map = m;
    bindWheelZoom(m);
    setInitialView();
    m.attributionControl.setPrefix(false);
    addZoomControl();
    const bordersPane = m.createPane("osxpBorders");
    bordersPane.style.zIndex = "340"; // under the grid and the tiles
    bordersPane.style.pointerEvents = "none";
    m.createPane("osxpColours").style.zIndex = "250"; // over the imagery, under the grid
    m.createPane("osxpGrid").style.zIndex = "350"; // under the zones (overlayPane, 400)
    const labels = m.createPane("osxpLabels");
    labels.style.zIndex = "360";
    labels.style.pointerEvents = "none";
    const areasPane = m.createPane("osxpZoneAreas");
    areasPane.style.zIndex = "390"; // under the zones' outlines (overlayPane, 400)
    areasPane.style.pointerEvents = "none";
    m.createPane("osxpTextureGrid").style.zIndex = "440"; // under the shape being drawn
    m.createPane("osxpDraft").style.zIndex = "450";
    const airportsPane = m.createPane("osxpAirports");
    airportsPane.style.zIndex = "365"; // over the labels, under the zones
    airportsPane.style.pointerEvents = "none";
    const routePane = m.createPane("osxpRoute");
    routePane.style.zIndex = "362"; // over the grid, under the airports it leads to
    routePane.style.pointerEvents = "none";
    layers.borders = L.layerGroup();
    layers.airports = L.layerGroup();
    layers.route = L.layerGroup().addTo(m);
    layers.pickedAirport = L.layerGroup().addTo(m);
    layers.grid = L.layerGroup().addTo(m);
    layers.tiles = L.layerGroup().addTo(m);
    layers.labels = L.layerGroup().addTo(m);
    layers.zoneAreas = L.layerGroup().addTo(m);
    layers.zones = L.layerGroup().addTo(m);
    renderers.zoneAreas = lateRenderer("osxpZoneAreas", 1);
    renderers.zones = lateRenderer("overlayPane", 2);
    layers.textureGrid = L.layerGroup().addTo(m);
    layers.draft = L.layerGroup().addTo(m);
    el.classList.toggle("is-mock", Boolean(ctx.mock));
    el.setAttribute("aria-label", t("map.label"));
    renderWhichShape();
    document.addEventListener("keydown", onGridKey);
    document.addEventListener("keyup", onGridKey);
    window.addEventListener("blur", onGridKey); // a key released elsewhere is not seen
    m.on("moveend", () => {
      renderGrid();
      renderTextureGrid();  // the view moved: the squares to aim at moved with it
      renderBanner();
      renderToolOptions(true);
      refreshAirports();
      renderLegend(); // a pan north or south changes what a pixel covers, so the view line moves too
    });
    m.on("zoomend", () => {
      renderBorders();
      drawAirports(); // the codes appear one zoom before they would be unreadable
      renderLegend();
    });
    m.on("click", onMapClick);
    m.on("dblclick", onMapDblClick);
    m.on("mousemove", onMapMouseMove);
    m.on("mouseout", hideTip);
    m.on("mouseout", () => renderBand(null));
    el.addEventListener("contextmenu", onContextMenu);
    el.addEventListener("mousedown", (ev) => {
      if (!ev.shiftKey || ev.button !== 0) return;
      // Ctrl (or Cmd) with Shift is the shortcut that puts a point on the texture grid, not a
      // sweep. Taken for one, the first point of a shape was lost whenever the pointer moved
      // four pixels while the two keys were held, which is most of the time, and squares were
      // swept instead. Only the first: from the second point on there is a zone under way, and
      // ``sweepPress`` steps aside for it (a user, 2026-09-24).
      if (ev.ctrlKey || ev.metaKey) return;
      ev.preventDefault(); // no text selection on Shift+click
      sweepPress(ev, m.mouseEventToLatLng(ev));
    });
    document.addEventListener("mouseup", sweepEnd);
    // Leaflet works out where a click landed from the size it last measured, and it measures
    // only when told. Nothing told it: the window resized, a panel opened, the browser's own
    // zoom changed, and every click after that fell somewhere else than where the pointer was
    // (a user drawing a shape, 2026-09-24). Watched, it is told.
    //
    // Not a box of nothing: while another screen is shown the map is hidden and measures 0 by 0.
    // Told so, Leaflet kept that size, and on coming back to the Plan `show` measured again from
    // it and moved the map by half its width and height: every build, which shows Works, left
    // the map elsewhere than where the user had it (2026-09-25).
    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver(([entry]) => {
        if (entry.contentRect.width && entry.contentRect.height) m.invalidateSize({ animate: false, pan: false });
      }).observe(el);
    }
    setBaseLayer(true);
    renderBorders();
    refreshAirports();
    renderAll();
  }

  // ---------------------------------------------------------------- airports

  /** Read the airports of the view when they are wanted and the zoom is close enough.
   *
   * The engine answers from the index shipped with the app, so this costs no network; the view is
   * rounded into a key so that panning a little does not ask again. */
  function refreshAirports() {
    if (!map) return;
    const state = zs.airports;
    if (!state.wanted || viewLevel() < AIRPORTS_MIN_ZOOM) {
      if (state.rows.length) {
        state.rows = [];
        state.key = "";
        drawAirports();
      }
      return;
    }
    const b = map.getBounds().pad(0.25);
    const key = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]
      .map((v) => v.toFixed(1))
      .join(",");
    if (key === state.key || state.loading) return;
    state.loading = true;
    const query = `west=${b.getWest()}&south=${b.getSouth()}&east=${b.getEast()}&north=${b.getNorth()}`;
    ctx
      // Only the airports carrying a real ICAO code: the others are identifiers of X-Plane's own
      // (`XED0051`), which a pilot cannot read on a map (a user, 2026-09-19).
      .api("GET", `/api/airports/in?${query}&limit=${AIRPORTS_LIMIT}&icao_only=true`)
      .then((rows) => {
        state.rows = Array.isArray(rows) ? rows : [];
        state.key = key;
        state.missing = false; // an X-Plane folder was chosen since, or the index was built
        drawAirports();
        renderLegend();
      })
      .catch(() => {
        // The index is absent on this machine when X-Plane's apt.dat is not there (503). The box
        // was ticked and nothing came, and a user had to ask why (2026-09-20): the legend says it
        // now. Asking again costs one small request on the next move, so a folder chosen in the
        // meantime shows its airports without a reload.
        state.rows = [];
        state.key = "";
        state.missing = true;
        drawAirports();
        renderLegend();
      })
      .finally(() => {
        state.loading = false;
      });
  }

  /**
   * The flight plan of step 1: the engine's line through its points, a ring at each end and a
   * smaller one at the points between. It is an aid to choosing squares, so it is drawn over the
   * grid and takes no pointer event; nothing of it is built or saved with the tiles.
   */
  function drawRoute() {
    if (!map || !layers.route) return;
    layers.route.clearLayers();
    const plan = ctx.route?.();
    if (!plan?.path?.length) return;
    // the engine's own line: great circles, cut at the meridian, the one the squares were counted
    // on (orthostudio.flightplan), so what is drawn is what is chosen
    const points = plan.points || [];
    for (const piece of plan.path) {
      L.polyline(piece, { pane: "osxpRoute", color: "#ffffff", weight: 4, opacity: 0.55 }).addTo(layers.route);
      L.polyline(piece, { pane: "osxpRoute", color: "#e0572f", weight: 2, opacity: 0.95 }).addTo(layers.route);
    }
    points.forEach((p, i) => {
      const end = i === 0 || i === points.length - 1;
      L.circleMarker([p.lat, p.lon], {
        pane: "osxpRoute",
        radius: end ? 5 : 3,
        weight: 2,
        color: "#e0572f",
        fillColor: end ? "#ffffff" : "#e0572f",
        fillOpacity: 1,
      })
        .bindTooltip(p.name ? `${p.ident} ${p.name}` : p.ident, { direction: "top", opacity: 0.9 })
        .addTo(layers.route);
    });
  }

  /** Pin the airport picked in step 1, so that the pilot sees where it is before adding its tiles. */
  function drawPickedAirport() {
    if (!map || !layers.pickedAirport) return;
    layers.pickedAirport.clearLayers();
    const a = ctx.airport?.();
    if (!a) return;
    L.marker([a.lat, a.lon], {
      interactive: false,
      keyboard: false,
      icon: L.divIcon({
        className: "osxp-pin",
        html: '<svg viewBox="0 0 24 32"><path d="M12 1a11 11 0 0 0-11 11c0 8 11 19 11 19s11-11 11-19A11 11 0 0 0 12 1z"/><circle cx="12" cy="12" r="4"/></svg>',
        iconSize: [24, 32],
        iconAnchor: [12, 31],
        tooltipAnchor: [0, -30],
      }),
    })
      .bindTooltip(escapeHtml(`${a.icao} ${a.name || ""}`.trim()), { permanent: true, direction: "top" })
      .addTo(layers.pickedAirport);
  }

  /** The markers: a small circle and the code, in the airports pane. */
  function drawAirports() {
    if (!map || !layers.airports) return;
    layers.airports.clearLayers();
    const rows = zs.airports.wanted ? zs.airports.rows : [];
    // The rings say where the airports are; the codes come one zoom later, or a view of half a
    // continent is a wall of text (a user, 2026-09-19).
    const withCode = viewLevel() >= AIRPORTS_LABEL_ZOOM;
    // Where every ring will be, so a code is never written over a neighbour's: the codes are
    // placed in the order the engine gave them (the ones a pilot names first), and one that
    // would land on a ring or on a code already placed is left out. Its ring stays, and the
    // name is in the tooltip (a user, 2026-09-19).
    const points = rows.map((a) => map.latLngToContainerPoint([Number(a.lat), Number(a.lon)]));
    const ringBoxes = points.map((p) => ({ l: p.x - 6, t: p.y - 6, r: p.x + 6, b: p.y + 6 }));
    const placed = [];
    const clashes = (box, boxes) =>
      boxes.some((o) => !(box.r < o.l || o.r < box.l || box.b < o.t || o.b < box.t));
    for (const [index, a] of rows.entries()) {
      const lat = Number(a.lat);
      const lon = Number(a.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
      const name = String(a.name || "");
      const code = String(a.icao || "");
      L.circleMarker([lat, lon], {
        pane: "osxpAirports",
        radius: 4,
        weight: 2,
        color: "#ffd166",
        fillColor: "#ffd166",
        fillOpacity: 0.35,
        interactive: false,
      })
        .bindTooltip(name ? `${code} · ${name}` : code, { pane: "osxpAirports" })
        .addTo(layers.airports);
      if (!withCode) continue;
      // 6.7 px a character at 11 px in the monospace face, measured; 13 px of offset, 13 tall
      const p = points[index];
      const box = {
        l: p.x + LABEL_DX,
        t: p.y - LABEL_DY,
        r: p.x + LABEL_DX + code.length * 6.7 + 2,
        b: p.y - LABEL_DY + LABEL_HEIGHT,
      };
      if (clashes(box, placed) || clashes(box, ringBoxes.filter((_, i) => i !== index))) continue;
      placed.push(box);
      L.marker([lat, lon], {
        pane: "osxpAirports",
        interactive: false,
        // The offset is the icon's anchor, not a style: Leaflet writes its own transform on the
        // element to place it, and a transform in the stylesheet is thrown away by it (a user saw
        // "GG" for LSGG, then saw the ring still on the letters, 2026-09-19).
        icon: L.divIcon({
          className: "osxp-airport-label",
          html: escapeHtml(code),
          iconSize: [0, 0],
          iconAnchor: [-LABEL_DX, LABEL_DY],
        }),
      }).addTo(layers.airports);
    }
    if (rows.length && !map.hasLayer(layers.airports)) layers.airports.addTo(map);
    if (!rows.length && map.hasLayer(layers.airports)) map.removeLayer(layers.airports);
  }

  function setAirportsWanted(wanted) {
    zs.airports.wanted = wanted;
    pageKeep(AIRPORTS_KEY, wanted ? "1" : "0");
    if (!wanted) {
      zs.airports.rows = [];
      zs.airports.key = "";
      drawAirports();
    } else {
      refreshAirports();
    }
    renderLegend();
  }

  /** The legend's airports line: a checkbox, and why nothing shows, be it the zoom or a machine
   * with no airport index at all. */
  function airportsToggle() {
    const close = viewLevel() >= AIRPORTS_MIN_ZOOM;
    const missing = zs.airports.wanted && zs.airports.missing;
    let text = t("map.airports");
    if (missing) text = t("map.airports_missing");
    // Too far to show them: said on hover and by a dimmed label, no longer in brackets after the
    // name (the same user, 2026-09-26).
    const far = !missing && zs.airports.wanted && !close;
    let hint = t("map.airports_hint");
    if (missing) hint = t("map.airports_missing_hint");
    else if (far) hint = `${t("map.airports_zoomed")} ${t("map.airports_hint")}`;
    return legendToggle({ swatch: "legend-airport", text, hint, checked: zs.airports.wanted, keep: "airports", idle: far, onChange: setAirportsWanted });
  }

  // ---------------------------------------------------------------- country borders

  /** On the map when wanted and not zoomed in past BORDERS_MAX_ZOOM; the file is read once it
   * works. After a failure the timer reads it again (a zoom does not hurry it). */
  function renderBorders() {
    if (!map) return;
    const show = borders.wanted && viewLevel() <= BORDERS_MAX_ZOOM;
    if (show && !borders.ready) {
      if (!borders.timer) loadBorders();
      return;
    }
    if (show && !map.hasLayer(layers.borders)) layers.borders.addTo(map);
    if (!show && map.hasLayer(layers.borders)) map.removeLayer(layers.borders);
  }

  async function loadBorders() {
    if (borders.loading || borders.ready) return;
    clearTimeout(borders.timer);
    borders.timer = 0;
    borders.loading = true;
    try {
      const res = await fetch(BORDERS_URL);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const classes = decodeBorders(await res.json());
      const attribution = escapeHtml(t("map.borders_attribution"));
      for (const [name, lines] of Object.entries(classes)) {
        if (!lines.length) continue;
        const style = { pane: "osxpBorders", className: `osxp-border is-${name}`, interactive: false, attribution };
        layers.borders.addLayer(L.polyline(lines, style));
      }
      borders.ready = true;
      borders.failed = false;
      borders.tries = 0;
    } catch (_e) {
      // The rest of the map does not need them. A reading fails while OrthoStudio XP restarts, for instance:
      // it is tried again after a delay, at once when the box is ticked again or the browser is
      // back online.
      layers.borders.clearLayers();
      borders.failed = true;
      borders.tries += 1;
      borders.timer = setTimeout(() => {
        borders.timer = 0;
        renderBorders();
      }, bordersRetryDelay(borders.tries));
    } finally {
      borders.loading = false;
    }
    renderBorders();
    renderLegend();
  }

  function setBordersWanted(wanted) {
    borders.wanted = wanted;
    pageKeep(BORDERS_KEY, wanted ? "1" : "0");
    if (wanted) retryBordersNow();
    renderBorders();
    renderLegend();
  }

  /** A failed reading waits for its delay, unless the user asks again or the network is back. */
  function retryBordersNow() {
    if (!borders.failed || !borders.timer) return;
    clearTimeout(borders.timer);
    borders.timer = 0;
  }

  /** The selected tiles, else the installed ones, else Europe. */
  function setInitialView() {
    const selected = ctx.tiles();
    const names = selected.length ? selected : installedTiles();
    const cells = names.map(parseTile).filter(Boolean);
    if (!cells.length) {
      map.fitBounds(EUROPE);
      return;
    }
    const bounds = L.latLngBounds([cells[0].lat, cells[0].lon], [cells[0].lat + 1, cells[0].lon + 1]);
    for (const c of cells) bounds.extend([c.lat, c.lon]).extend([c.lat + 1, c.lon + 1]);
    map.fitBounds(bounds, { maxZoom: ZONE_MIN_ZOOM, padding: [16, 16] });
  }

  function addZoomControl() {
    if (zoomControl) zoomControl.remove();
    zoomControl = L.control.zoom({ zoomInTitle: t("map.zoom_in"), zoomOutTitle: t("map.zoom_out") }).addTo(map);
  }

  /** What the map says about its imagery once a view is drawn, or "" when there is nothing to say.
   *
   * Asked when Leaflet has every tile of the view back, arrived or failed (`load`), and nowhere
   * else, so it is the same at every zoom and in every window. In this order:
   * 1. the source is of one country and the square in the middle of the screen is not in it: it
   *    has nothing here, whether it answers white (the Netherlands), black (Luxembourg) or 404
   *    (Japan). The question is the one the engine asks before refusing a build there,
   *    `Provider.covers` (`sourceCovers`);
   * 2. otherwise, not one tile brought an image: the source has nothing this deep here (Esri
   *    Clarity past ZL18 over France), or it is not answering.
   *
   * The rule used to count failed tiles and speak at six. At the deepest zoom a view holds four,
   * so it never spoke: a user switched from Bing to Clarity there and the map went blank without
   * a word (2026-09-25). Asking the coverage second made Japan over Paris say one thing at ZL4
   * and another from ZL5, for the same fact. */
  function imageryNotice(code, came) {
    const p = providerByCode(code);
    const c = map.getCenter();
    if (p && !sourceCovers(p, tileName(c.lat, wrapLon(c.lng)))) return t("map.base_outside", { provider: sourceLabel(p) });
    if (came) return "";
    return ctx.engineOutdated?.() ? t("app.engine_outdated") : t("map.base_failed", { provider: providerLabel(code) });
  }

  function setNotice(text) {
    const el = $("map-notice");
    if (!el) return;
    el.hidden = !text;
    el.textContent = text || "";
  }

  function setBaseLayer(force = false) {
    if (!map) return;
    const code = ctx.planProvider() || "";
    const key = ctx.mock ? "mock" : code;
    if (!force && base && key === baseKey) return;
    if (base) map.removeLayer(base);
    base = null;
    baseKey = key;
    setNotice("");
    if (ctx.mock) base = neutralLayer();
    else if (zs.street.wanted && !zs.street.failed) base = streetLayer();
    else if (code) base = providerLayer(code);
    if (base) base.addTo(map);
    // What is under the map changed, so what the view is worth changed with it: a source chosen
    // in step 1 has its own ceiling, and the street map has none (a user switched to EOX at ZL18
    // and the line went on promising 40 cm, 2026-09-25).
    renderLegend();
  }

  /** The street map, drawn by MapLibre GL inside the Leaflet map.
   *
   * The renderer is fetched the first time it is wanted; until it is there the imagery stays, so
   * nothing blinks and a failure leaves the map as it was. */
  function streetLayer() {
    if (typeof L.maplibreGL !== "function") {
      loadMaplibre();
      return providerLayer(ctx.planProvider() || "");
    }
    const layer = L.maplibreGL({ style: BASEMAP_STYLE, attribution: BASEMAP_ATTRIBUTION });
    const gl = layer.getMaplibreMap?.();
    gl?.on("error", () => {
      // The style or a tile did not come: say it once, and go back to the imagery.
      if (zs.street.failed) return;
      zs.street.failed = true;
      setNotice(t("map.street_failed"));
      setBaseLayer(true);
      renderLegend();
    });
    return layer;
  }

  /** Load MapLibre GL and its Leaflet bridge, once, then draw the street map. */
  function loadMaplibre() {
    if (zs.street.loading || typeof L.maplibreGL === "function") return;
    zs.street.loading = true;
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = MAPLIBRE_CSS;
    document.head.append(css);
    const add = (src) =>
      new Promise((resolve, reject) => {
        const tag = document.createElement("script");
        tag.src = src;
        tag.onload = resolve;
        tag.onerror = () => reject(new Error(src));
        document.head.append(tag);
      });
    add(MAPLIBRE_JS)
      .then(() => add(MAPLIBRE_BRIDGE))
      .then(() => {
        zs.street.loading = false;
        if (zs.street.wanted) setBaseLayer(true);
        renderLegend();
      })
      .catch(() => {
        zs.street.loading = false;
        zs.street.failed = true;
        setNotice(t("map.street_failed"));
        renderLegend();
      });
  }

  function setStreetWanted(wanted) {
    zs.street.wanted = wanted;
    zs.street.failed = false;
    pageKeep(STREET_KEY, wanted ? "1" : "0");
    setNotice("");
    setBaseLayer(true);
    refreshColours();
    renderLegend();
  }

  /** The legend's street-map line: a checkbox, and a word while the renderer is coming. */
  function streetToggle() {
    let text = t("map.street");
    if (zs.street.failed) text = t("map.street_failed");
    else if (zs.street.wanted && zs.street.loading) text = t("map.street_loading");
    return legendToggle({ swatch: "legend-street", text, hint: t("map.street_hint"), checked: zs.street.wanted, keep: "street", onChange: setStreetWanted });
  }

  /** What the URL of a source's map tile ends with: nothing for a shipped source, and for a
   * source of the user's the folder its images are kept in (`cache`, the engine's `cache_name`,
   * which carries its address). A browser keeps a map tile a day under its URL, and the URL
   * named only the source's code: after its address was changed, the map went on showing the old
   * address's images for tiles already seen. The base layer and the colours ask the same URL, so
   * the colours still find the tile the map has. */
  function tileVersion(code) {
    const p = providerByCode(code);
    return p && p.cache && p.cache !== p.code ? `?v=${encodeURIComponent(p.cache)}` : "";
  }

  function providerLayer(code) {
    const p = providerByCode(code);
    const layer = L.tileLayer(`api/map/${encodeURIComponent(code)}/{z}/{x}/{y}${tileVersion(code)}`, {
      attribution: escapeHtml(p?.attribution || p?.name || code),
      maxZoom: MAX_NATIVE_ZOOM,
      maxNativeZoom: nativeCeiling(p),
      noWrap: true,
      // Leaflet 1.9's _isValidTile ignores noWrap on a wrapping CRS: without bounds, a view at
      // the edge of the world requests x = -1 or 2^z, which the engine rightly refuses (422).
      bounds: WORLD,
    });
    let came = 0; // tiles of the view being drawn that brought an image
    let failed = null; // a tile of that view that brought none, asked again to learn why
    layer.on("loading", () => {
      came = 0;
      failed = null;
      if (layer === base) setNotice(""); // a new view: nothing to say until it is drawn
    });
    layer.on("tileload", () => {
      came += 1;
    });
    layer.on("tileerror", (ev) => {
      failed = ev.coords;
    });
    // A 204 (no image there) is an error for an <img>: it counts as nothing that came.
    layer.on("load", () => {
      if (layer !== base) return;
      setNotice(imageryNotice(code, came));
      // Not one image came: the engine knows why, which an <img> cannot read. Esri's network
      // answered "Access Denied" to a user's address for two days, and the map said only that no
      // imagery came (2026-10-07): a source that refuses this computer now says so.
      const tile = failed;
      if (came || !tile) return;
      tileRefusal(layer.getTileUrl(tile)).then((refused) => {
        // a new view or another source since then: its own notice stands
        if (refused && layer === base && failed === tile) setNotice(t("map.base_refused", { provider: providerLabel(code) }));
      });
    });
    return layer;
  }

  /** Whether the engine's answer for a map tile says that the source refuses this computer
   * (`tileRefused`). The tile is asked again through `api()`, which reads the answer an <img>
   * cannot; the engine keeps no failure, so it asks the source once more. An image or nothing
   * this time, or no engine, leaves the notice as it is. */
  async function tileRefusal(url) {
    try {
      await ctx.api("GET", url);
      return false;
    } catch (err) {
      return tileRefused(err?.status, err?.detail);
    }
  }


  // -- the colours, live on the map ----------------------------------------------------------

  /** A layer that repaints the map with the colours a build would encode.
   *
   * Each map tile is drawn again through ``colour.js`` -- the arithmetic a test holds equal to
   * the engine's -- and clipped to the region's polygon, so only what carries its own colours is
   * repainted and everything else stays the imagery underneath. */
  function colourLayer(code, regions) {
    const bounded = regions.map((region) => ({ region, bounds: polygonBounds(region.ring) }));
    const Coloured = L.GridLayer.extend({
      createTile(coords, done) {
        const size = this.getTileSize();
        const canvas = document.createElement("canvas");
        const here = regionsOn(bounded, coords, size);
        const g = here.length ? canvas.getContext("2d", { willReadFrequently: true }) : null;
        if (!g) {
          setTimeout(() => done(null, canvas), 0);
          return canvas;
        }
        [canvas.width, canvas.height] = [size.x, size.y];
        const paint = (image) => {
          const origin = { x: coords.x * size.x, y: coords.y * size.y };
          const filtered = new Map();
          for (const region of here) {
            const path = ringPath(region.ring, coords.z, origin);
            const key = JSON.stringify(photoValues(region.photo.look, region.photo));
            let painted = filtered.get(key);
            if (!painted) {
              painted = document.createElement("canvas");
              painted.width = size.x;
              painted.height = size.y;
              const pg = painted.getContext("2d", { willReadFrequently: true });
              pg.drawImage(image, 0, 0, size.x, size.y);
              pg.putImageData(
                adjustImageData(pg.getImageData(0, 0, size.x, size.y), photoValues(region.photo.look, region.photo)),
                0,
                0,
              );
              filtered.set(key, painted);
            }
            g.save();
            g.beginPath();
            path.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
            g.closePath();
            g.clip();
            g.drawImage(painted, 0, 0);
            g.restore();
          }
          done(null, canvas);
        };
        if (ctx.mock) {
          const image = new Image();
          image.onload = () => paintSoon(() => paint(image));
          image.src = mockPhoto(size.x, `${coords.z}/${coords.x}/${coords.y}`);
          return canvas;
        }
        // No crossOrigin: with it, the browser refuses the copy the map layer cached without it.
        const image = new Image();
        image.onload = () => paintSoon(() => paint(image));
        image.onerror = () => done(null, canvas);  // no imagery there: nothing to repaint
        image.src = `api/map/${encodeURIComponent(code)}/${coords.z}/${coords.x}/${coords.y}${tileVersion(code)}`;
        return canvas;
      },
    });
    return new Coloured({ pane: "osxpColours", maxZoom: MAX_NATIVE_ZOOM, noWrap: true, bounds: WORLD });
  }

  /** The coloured regions that reach one map tile, in painting order. */
  function regionsOn(bounded, coords, size) {
    const nw = map.unproject([coords.x * size.x, coords.y * size.y], coords.z);
    const se = map.unproject([(coords.x + 1) * size.x, (coords.y + 1) * size.y], coords.z);
    return bounded
      .filter(({ bounds: b }) => b.west <= se.lng && b.east >= nw.lng && b.south <= nw.lat && b.north >= se.lat)
      .map(({ region }) => region);
  }

  /** A ring of [lon, lat] in the pixels of one map tile. */
  function ringPath(ring, z, origin) {
    return ring.map((p) => {
      const pt = map.project(L.latLng(p[1], p[0]), z);
      return [pt.x - origin.x, pt.y - origin.y];
    });
  }

  /** Paint a picture when its turn comes: a whole view of them at once would freeze the map. */
  function paintSoon(paint) {
    paints.push(paint);
    paintFrame ||= requestAnimationFrame(paintSome);
  }

  function paintSome() {
    const end = performance.now() + PAINT_MS;
    try {
      while (paints.length && performance.now() < end) paints.shift()();
    } finally {
      paintFrame = paints.length ? requestAnimationFrame(paintSome) : 0;
    }
  }

  /** Draw the colours again: the regions or their looks changed. */
  function refreshColours() {
    if (!map) return;
    paints.length = 0; // drop those of the old layer
    if (colours) {
      map.removeLayer(colours);
      colours = null;
    }
    const code = ctx.planProvider ? ctx.planProvider() : null;
    // Over the street map there is no photo to recolour: the repaint would tint roads and
    // houses, which says nothing about a build.
    if (zs.street.wanted && !zs.street.failed) return;
    const regions = colouredRegions(zs.zones, zs.tiles);
    if (!regions.length) return;
    colours = colourLayer(code || "BI", regions);
    colours.addTo(map);
  }

  /** Mock mode: a neutral canvas grid drawn in the browser, no request. */
  function neutralLayer() {
    const Neutral = L.GridLayer.extend({
      createTile(coords) {
        const size = this.getTileSize();
        const canvas = document.createElement("canvas");
        canvas.width = size.x;
        canvas.height = size.y;
        const g = canvas.getContext("2d");
        if (!g) return canvas;
        const css = getComputedStyle(document.documentElement);
        const token = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
        g.fillStyle = token("--bg-3", "#ecebe6");
        g.fillRect(0, 0, size.x, size.y);
        g.strokeStyle = token("--line", "#d8d6cf");
        g.lineWidth = 1;
        g.strokeRect(0.5, 0.5, size.x - 1, size.y - 1);
        g.fillStyle = token("--fg-3", "#8a8780");
        g.font = "10px ui-monospace, Menlo, monospace";
        g.fillText(`${coords.z}/${coords.x}/${coords.y}`, 6, 14);
        return canvas;
      },
    });
    return new Neutral({ attribution: escapeHtml(t("map.mock_attribution")), maxZoom: MAX_NATIVE_ZOOM, noWrap: true, bounds: WORLD });
  }

  /** The tiles of the running build and what it does with each (``working``, ``queued``,
   * ``failed``); empty without a build. */
  function buildingNow() {
    const building = ctx.building ? ctx.building() : null;
    return building instanceof Map ? building : new Map();
  }

  let colours = null;  // the live colour layer, when something carries its own
  const paints = []; // the pictures of that layer waiting to be painted
  let paintFrame = 0; // the frame that paints the next ones, 0 when none waits
  let buildingKey = "";

  /** Tiles whose own pack is in X-Plane. A tile's overlay row says whether the shared
   * yOrthoStudio_Overlays pack is, which stays while any OrthoStudio XP tile is: it would keep a removed tile
   * green. A row without `kind` is a tile pack. */
  function listedInstalled() {
    return ctx
      .library()
      .filter((e) => e && (e.kind == null || e.kind === "ortho") && e.installed && parseTile(e.tile))
      .map((e) => e.tile);
  }

  /** Return the Ortho4XP tiles put in X-Plane by hand, each with its pack. The Library does not
   * list them as installed. */
  function putByHand() {
    const listed = new Set(listedInstalled());
    const theirs = [...zs.ground].filter(([tile, { kind }]) => kind === "ortho4xp" && !listed.has(tile));
    return new Map(theirs.map(([tile, { pack }]) => [tile, pack]));
  }

  /** Return the tiles in X-Plane: those of the Library and those put in by hand. */
  function installedTiles() {
    return [...listedInstalled(), ...putByHand().keys()];
  }

  /** Tiles built and kept in the Library but not in X-Plane: *Build only*, or taken out of X-Plane
   * with their files kept. The map drew only the installed ones, so these were nowhere to be seen
   * (a user asked to see the tiles built, 2026-09-24). A pack gone from the disk is not one. */
  function builtTiles() {
    const installed = new Set(installedTiles());
    return ctx
      .library()
      .filter((e) => e && (e.kind == null || e.kind === "ortho") && !e.installed && e.present !== false && parseTile(e.tile))
      .map((e) => e.tile)
      .filter((name) => !installed.has(name)); // another pack of the tile is in X-Plane: it is green
  }

  /** Tiles whose frame stands for a pack Ortho4XP built, drawn in violet (a user, 2026-09-26: the
   * colour says who built a tile, the line whether X-Plane has it). The frame is the pack's in
   * X-Plane, or, none being there, the one kept on the disk; a tile with a pack of OrthoStudio
   * XP's there keeps OrthoStudio XP's green. */
  function ortho4xpTiles() {
    const shown = new Map(); // tile: [2 in X-Plane, 1 on the disk only; every pack Ortho4XP's]
    for (const e of ctx.library()) {
      if (!e || !(e.kind == null || e.kind === "ortho") || !parseTile(e.tile)) continue;
      if (!e.installed && e.present === false) continue; // gone from the disk: not drawn
      const rank = e.installed ? 2 : 1;
      const theirs = e.built_by === "ortho4xp";
      const was = shown.get(e.tile);
      if (!was || rank > was[0]) shown.set(e.tile, [rank, theirs]);
      else if (rank === was[0]) was[1] = was[1] && theirs;
    }
    for (const tile of putByHand().keys()) shown.set(tile, [2, true]);
    return new Set([...shown].filter(([, [, theirs]]) => theirs).map(([tile]) => tile));
  }

  /** The tiles in X-Plane the map shows: OrthoStudio XP's and Ortho4XP's, each unless the user
   * unticked its own line of the legend (2026-09-26). Hidden, they stay in X-Plane. */
  function installedShown() {
    const ortho4xp = ortho4xpTiles();
    return installedTiles().filter((name) => (ortho4xp.has(name) ? zs.installedOrtho4xpWanted : zs.installedWanted));
  }

  /** The tiles built and not in X-Plane the map shows: OrthoStudio XP's and Ortho4XP's, each
   * unless the user unticked their own line of the legend. */
  function builtShown() {
    const ortho4xp = ortho4xpTiles();
    return builtTiles().filter((name) => (ortho4xp.has(name) ? zs.builtOrtho4xpWanted : zs.builtWanted));
  }

  /** Ask what X-Plane shows of the user's own scenery, and draw it when it changed. */
  async function readGround() {
    if (!map) return;
    const seq = (zs.groundSeq += 1);
    let rows;
    try {
      rows = await ctx.api("GET", "/api/xplane/ground");
    } catch (_err) {
      return; // the map keeps what it shows
    }
    if (seq !== zs.groundSeq) return;
    const got = new Map(rows.map(({ tile, pack, kind }) => [tile, { pack, kind }]));
    if (JSON.stringify([...got]) === JSON.stringify([...zs.ground])) return;
    zs.ground = got;
    renderGrid();
    renderLegend();
  }

  /** Return the tiles X-Plane takes from another scenery, each with its pack. Leave out the packs
   * of the Library, because they already have their own frame. */
  function otherTiles() {
    const listed = new Set(ctx.library().map((e) => e?.name));
    const other = [...zs.ground].filter(([, { pack, kind }]) => kind === "other" && !listed.has(pack));
    return new Map(other.map(([tile, { pack }]) => [tile, pack]));
  }

  /** Return the ones the map shows: none when their box in the legend is unticked. */
  function otherShown() {
    return zs.otherWanted ? otherTiles() : new Map();
  }

  /** `box` ([[south, west], [north, east]]) drawn `px` pixels inside itself at the map's zoom, or
   * null when the tile is too small on the screen for it. */
  function insetBox(box, px) {
    const nw = map.latLngToLayerPoint([box[1][0], box[0][1]]);
    const se = map.latLngToLayerPoint([box[0][0], box[1][1]]);
    if (se.x - nw.x < 4 * px || se.y - nw.y < 4 * px) return null;
    const inNw = map.layerPointToLatLng(L.point(nw.x + px, nw.y + px));
    const inSe = map.layerPointToLatLng(L.point(se.x - px, se.y - px));
    return [[inSe.lat, inNw.lng], [inNw.lat, inSe.lng]];
  }

  /** 1° grid and tile labels for the viewport only; selected and installed tiles at every zoom. */
  function renderGrid() {
    if (!map) return;
    const routeEnds = ctx.routeEnds?.() ?? new Set();
    layers.grid.clearLayers();
    layers.tiles.clearLayers();
    layers.labels.clearLayers();
    const zoom = viewLevel();
    const view = map.getBounds();
    const south = Math.max(-85, Math.floor(view.getSouth()));
    const north = Math.min(85, Math.ceil(view.getNorth()));
    const west = Math.max(-180, Math.floor(view.getWest()));
    const east = Math.min(180, Math.ceil(view.getEast()));
    if (zoom >= GRID_MIN_ZOOM) {
      const line = { pane: "osxpGrid", className: "osxp-grid-line", interactive: false, weight: 1 };
      for (let lon = west; lon <= east; lon += 1) layers.grid.addLayer(L.polyline([[south, lon], [north, lon]], line));
      for (let lat = south; lat <= north; lat += 1) layers.grid.addLayer(L.polyline([[lat, west], [lat, east]], line));
    }
    const selected = new Set(ctx.tiles());
    const installed = new Set(installedShown());
    const built = new Set(builtShown());
    const ortho4xp = ortho4xpTiles();
    const building = buildingNow();
    const other = otherShown();
    const hidden = (c) => !c || c.lat + 1 < south || c.lat > north || c.lon + 1 < west || c.lon > east;
    const alone = []; // the frames of the tiles another scenery has, not built nor chosen
    for (const name of other.keys()) {
      const c = parseTile(name);
      if (hidden(c) || installed.has(name) || built.has(name) || selected.has(name)) continue;
      const box = [[c.lat, c.lon], [c.lat + 1, c.lon + 1]];
      const [[s, w], [n, e]] = insetBox(box, FRAME_INSET) || box;
      alone.push([[[s, w], [n, w], [n, e], [s, e]]]);
    }
    if (alone.length) {
      // draw them as one path, because thousands of paths slow the map down
      for (const [className, weight] of [["osxp-tile-casing", 5], ["osxp-tile-other", 3]]) {
        layers.tiles.addLayer(L.polygon(alone, { pane: "osxpGrid", className, interactive: false, fill: false, weight }));
      }
    }
    const busy = []; // what the running build does, drawn over everything else
    for (const name of new Set([...installed, ...built, ...selected, ...building.keys()])) {
      const c = parseTile(name);
      if (hidden(c)) continue;
      const box = [[c.lat, c.lon], [c.lat + 1, c.lon + 1]];
      // Every square is framed inside itself, so two neighbours never share a line. On the grid
      // line itself only one colour could win: a square in X-Plane beside one only built and one
      // chosen read as a patchwork, green on one side, pink and blue on the others (a user,
      // 2026-09-25). Far out, too small for it, the frame goes back onto the square's own edge.
      const frame = insetBox(box, FRAME_INSET) || box;
      // Installed and chosen: the green outline, the blue one inside it, and a line between and
      // around them (--map-casing, dark on the dark theme), so that they stand out from each other
      // and from the photo. On the same line the green hid the blue, and a thin blue beside the
      // green hardly showed (a user, 2026-09-22). Too small to hold both, the tile shows the green:
      // from far away the map is there to show which tiles are installed (the same user). The grey
      // of another scenery gives way to the blue there.
      const kept = installed.has(name) || built.has(name); // a pack of the tile is on the disk
      const inner = (kept || other.has(name)) && selected.has(name) ? insetBox(box, FRAME_INSET + 4) : null;
      if (inner) {
        for (const b of [frame, inner]) {
          layers.tiles.addLayer(L.rectangle(b, { pane: "osxpGrid", className: "osxp-tile-casing", interactive: false, fill: false, weight: 5 }));
        }
      }
      const both = inner ? " is-both" : "";
      if (kept || inner) {
        // In X-Plane, a solid line; built and kept but not in X-Plane, dashed: green for OrthoStudio
        // XP's, violet for Ortho4XP's. The dashes were pink while two built neighbours laid them
        // over one edge, out of step, as a solid line; framed inside, they no longer do.
        const kind = installed.has(name) ? "installed" : built.has(name) ? "built" : "other";
        const by = ortho4xp.has(name) ? " is-ortho4xp" : "";
        layers.tiles.addLayer(L.rectangle(frame, { pane: "osxpGrid", className: `osxp-tile-${kind}${both}${by}`, interactive: false, fill: false, weight: 3 }));
      }
      if (selected.has(name) && (inner || !kept)) {
        // The route's departure and arrival in the route's own colour: on a plan across Europe
        // every square was the same blue and the two ends were lost in it (a user, 2026-09-22).
        const end = routeEnds.has(name) ? " is-route-end" : "";
        layers.tiles.addLayer(L.rectangle(inner || frame, { pane: "osxpGrid", className: `osxp-tile-selected${both}${end}`, interactive: false, fill: false, weight: 3 }));
      }
      if (building.has(name)) busy.push([frame, building.get(name)]);
    }
    // Over the others: a tile the running build works on pulses, one waiting for its turn is
    // dashed, a failed one dashed red (buildingTiles in app.js).
    for (const [frame, state] of busy) {
      layers.tiles.addLayer(L.rectangle(frame, { pane: "osxpGrid", className: `osxp-tile-${state}`, interactive: false, weight: 3 }));
    }
    if (zoom < LABEL_MIN_ZOOM || (north - south) * (east - west) > MAX_LABELS) return;
    // Each label sits in the north-west corner of the visible part of its tile, when that part
    // can hold it (a sliver of tile at the edge of the view gets none).
    const top = view.getNorth();
    const left = view.getWest();
    for (let lat = south; lat < north && lat <= 89; lat += 1) {
      for (let lon = west; lon < east && lon <= 179; lon += 1) {
        const nw = map.latLngToContainerPoint([Math.min(lat + 1, top), Math.max(lon, left)]);
        const se = map.latLngToContainerPoint([Math.max(lat, view.getSouth()), Math.min(lon + 1, view.getEast())]);
        if (se.x - nw.x < 64 || se.y - nw.y < 22) continue;
        const name = tileName(lat, lon);
        const icon = L.divIcon({
          className: `osxp-tile-label${selected.has(name) ? " is-selected" : ""}`,
          html: h("span", null, name),
          iconSize: null,
          iconAnchor: [-4, -4],
        });
        layers.labels.addLayer(L.marker([Math.min(lat + 1, top), Math.max(lon, left)], { icon, pane: "osxpLabels", interactive: false, keyboard: false }));
      }
    }
  }

  /** What the areas depend on: the zones in their order, their levels, sources and shapes, and
   * the tiles' source (a zone without its own takes it). */
  function areasKeyOf() {
    return JSON.stringify([ctx.planProvider(), zs.zones.map((z) => [z.id, z.zl, z.provider || "", z.polygon])]);
  }

  /** Ask the engine again for the squares the zones take, once they have stopped changing. */
  function scheduleAreas() {
    if (!zs.loaded) return;
    const key = areasKeyOf();
    if (key === zs.areasKey) return;
    clearTimeout(zs.areasTimer);
    zs.areasTimer = setTimeout(() => fetchAreas(key), AREAS_DELAY_MS);
  }

  async function fetchAreas(key) {
    zs.areasSeq += 1;
    const mine = zs.areasSeq;
    const zones = zs.zones.filter((z) => z.polygon.length >= 3).map(zoneForApi);
    if (!zones.length) {
      zs.areas = new Map();
      zs.areasKey = key;
      renderZoneAreas();
      return;
    }
    try {
      const answer = await ctx.api("POST", "/api/zones/cells", { zones, provider: ctx.planProvider() });
      if (mine !== zs.areasSeq) return;
      zs.areas = new Map((answer?.zones || []).map((z) => [z.id, z]));
    } catch {
      // a zone the engine refuses (its level, its shape) is already marked in the list: the
      // areas are left out rather than shown for a document the build would not take
      if (mine !== zs.areasSeq) return;
      zs.areas = new Map();
    }
    zs.areasKey = key;
    renderZoneAreas();
    renderList();
    renderSizes();  // a zone that takes no square leaves the total
  }

  /** The level of the chosen squares a zone falls in (a flight plan may vary it), else step 1's:
   * what the zone is compared with, by the list's warning and by its area alike. */
  function tilesZlOf(z, selectedTiles = new Set(ctx.tiles())) {
    const inside = zoneTiles(z).filter((n) => selectedTiles.has(n));
    return inside.length ? Math.max(...inside.map(ctx.tileZl)) : Number(ctx.planZl());
  }

  /** A zone sharper than the tiles it falls in: its squares change what X-Plane shows. A zone at
   * their level or below only recolours, and its colours follow the outline itself, not the
   * squares: an area drawn around it said the colours would spread (2026-10-11). */
  function sharpens(z, selectedTiles) {
    const level = tilesZlOf(z, selectedTiles);
    return !Number.isInteger(level) || builtZl(z) > level;
  }

  /** The squares each zone takes, under its outline: the sharp area as it will be built, which
   * runs in straight lines up to a square beyond what was drawn. One path a level, as thousands
   * slow the map down, the sharpest last so that its edge shows where two areas touch. */
  function renderZoneAreas() {
    if (!map) return;
    layers.zoneAreas.clearLayers();
    const selectedTiles = new Set(ctx.tiles());
    const byLevel = new Map();
    for (const z of zs.zones) {
      const a = zs.areas.get(z.id);
      if (!a || !sharpens(z, selectedTiles)) continue;
      if (!byLevel.has(z.zl)) byLevel.set(z.zl, []);
      byLevel.get(z.zl).push(...(a.area || []));
    }
    for (const [zl, shapes] of [...byLevel].sort(([a], [b]) => a - b)) {
      layers.zoneAreas.addLayer(polygonsPath(shapes, { renderer: renderers.zoneAreas, className: `osxp-zone-area zl-${zl}`, interactive: false, weight: 1.5 }));
    }
  }

  function renderZones() {
    if (!map) return;
    scheduleAreas();
    renderZoneAreas(); // the tiles' level may have moved: which zones sharpen moves with it
    layers.zones.clearLayers();
    const drawn = zs.zones.filter((z) => z.polygon.length >= 3); // a broken file's are only listed
    const lookOf = (z) => ["osxp-zone", `zl-${z.zl}`, z.id === zs.selected && "is-selected", zs.marks.has(z.id) && "is-invalid"]
      .filter(Boolean).join(" ");
    for (const { look, polygons } of outlineGroups(drawn, lookOf)) {
      const shapes = polygons.map((polygon) => [polygon]);
      layers.zones.addLayer(polygonsPath(shapes, { renderer: renderers.zones, className: look, interactive: false, fill: false, weight: 3 }));
    }
    const sel = zoneById(zs.selected);
    if (sel && sel.polygon.length >= 3) {
      layers.zones.addLayer(L.polygon(latLngs(sel.polygon), { renderer: renderers.zones, className: `osxp-zone-outline zl-${sel.zl}`, interactive: false, fill: false, weight: 2 }));
    }
  }

  function renderDraft() {
    renderBanner();
    if (!map) return;
    renderTextureGrid();
    layers.draft.clearLayers();
    band = null;
    map.getContainer().classList.toggle("is-drawing", Boolean(zs.draft));
    $("map-wrap")?.classList.toggle("is-drawing", Boolean(zs.draft));
    if (!zs.draft) return;
    const cls = `zl-${zs.nextZl}`;
    const pts = latLngs(zs.draft.vertices);
    if (zs.draft.kind === "shape" && pts.length >= 2) {
      layers.draft.addLayer(L.polyline(pts, { pane: "osxpDraft", className: `osxp-draft ${cls}`, interactive: false, weight: 2 }));
    }
    band = zs.draft.kind === "rect"
      ? L.polygon([], { pane: "osxpDraft", className: `osxp-draft-band is-rect ${cls}`, interactive: false, weight: 2 })
      : L.polyline([], { pane: "osxpDraft", className: `osxp-draft-band ${cls}`, interactive: false, weight: 1 });
    layers.draft.addLayer(band);
    for (const p of pts) {
      layers.draft.addLayer(L.circleMarker(p, { pane: "osxpDraft", className: `osxp-draft-vertex ${cls}`, interactive: false, radius: 4 }));
    }
  }

  const TEXTURE_PX = 4096; // the width of a texture at its own level
  const TEXTURE_GRID_MIN_PX = 28; // a texture narrower than this on screen is too small to aim at

  /** Which shape each of a zone's two halves wants; it names two keys, so it is filled here. */
  function renderWhichShape() {
    const box = $("draw-which");
    if (box) box.textContent = t("draw.which", { mod: keyMod, shift: keyShift() });
  }

  let gridTooFine = false;
  let gridKeyHeld = false;

  /** Show the grid while Ctrl or Cmd is held too, since a click then takes one of its squares. A key
   * typed in a field does not show it, nor hide it when the key repeats. */
  function onGridKey(ev) {
    const held = Boolean((ev.ctrlKey || ev.metaKey) && !taken && (gridKeyHeld || !inField(ev)));
    if (held === gridKeyHeld) return;
    gridKeyHeld = held;
    renderTextureGrid();
  }

  /** Return the level the page shows and goes by, since the map can rest between two. */
  const viewLevel = () => Math.round(map.getZoom());

  /**
   * Draw the texture grid over the view while a zone is drawn or Ctrl or Cmd is held.
   *
   * A zone takes every texture it touches, whole: with its corners on the grid it takes no more
   * than it needs.
   */
  function renderTextureGrid() {
    if (!map || !layers.textureGrid) return;
    layers.textureGrid.clearLayers();
    gridTooFine = false;
    if ((!zs.draft || othersShape()) && !gridKeyHeld) return; // a zone's grid, for a zone
    const zl = zs.nextZl;
    const view = map.getBounds();
    if (TEXTURE_PX * 2 ** (viewLevel() - zl) < TEXTURE_GRID_MIN_PX) {
      gridTooFine = true; // and the banner says so, rather than showing nothing at all
      return;
    }
    const [u0, v0] = textureCoords(view.getWest(), view.getNorth(), zl);
    const [u1, v1] = textureCoords(view.getEast(), view.getSouth(), zl);
    const line = { pane: "osxpTextureGrid", className: "osxp-texture-grid", interactive: false, weight: 1 };
    for (let u = Math.floor(u0); u <= Math.ceil(u1); u += 1) {
      const [lon] = textureCorner(u, Math.floor(v0), zl);
      layers.textureGrid.addLayer(L.polyline([[view.getSouth(), lon], [view.getNorth(), lon]], line));
    }
    for (let v = Math.floor(v0); v <= Math.ceil(v1); v += 1) {
      const [, lat] = textureCorner(Math.floor(u0), v, zl);
      layers.textureGrid.addLayer(L.polyline([[lat, view.getWest()], [lat, view.getEast()]], line));
    }
  }

  function renderBand(cursor) {
    if (!band || !zs.draft) return;
    const v = zs.draft.vertices;
    if (!cursor || !v.length) {
      band.setLatLngs([]);
      return;
    }
    const first = L.latLng(v[0][1], v[0][0]);
    if (zs.draft.kind === "rect") {
      band.setLatLngs([first, L.latLng(first.lat, cursor.lng), cursor, L.latLng(cursor.lat, first.lng)]);
      return;
    }
    const last = L.latLng(v[v.length - 1][1], v[v.length - 1][0]);
    band.setLatLngs(v.length >= 2 ? [last, cursor, first] : [last, cursor]);
  }

  // ---------------------------------------------------------------- the panel and overlays

  function renderAll() {
    refreshColours();
    renderToolOptions();
    renderHelp();
    renderStatus();
    renderList();
    renderDraft();
    renderZones();
    renderGrid();
    renderLegend();
    renderSizes();
    renderHint();
    drawRoute();
    drawPickedAirport();
  }

  /** The banner over the map says what to do next while drawing. */
  function renderBanner() {
    const box = $("map-banner");
    if (!box) return;
    const d = zs.draft;
    box.hidden = !d;
    for (const kind of ["rect", "shape"]) {
      $(`draw-${kind}`)?.setAttribute("aria-pressed", String(Boolean(d) && d.kind === kind));
    }
    renderHint();
    if (!d) return;
    let text;
    if (!map || viewLevel() < ZONE_MIN_ZOOM) text = t("draw.zoom_in");
    else if (d.kind === "rect") text = d.vertices.length ? t("draw.rect_second") : t("draw.rect_first");
    else text = `${t("draw.shape_hint")} ${t("draw.points", { n: d.vertices.length })}`;
    if (gridTooFine) text += ` ${t("draw.grid_too_fine")}`;
    $("map-banner-text").textContent = text;
    $("draw-finish").hidden = d.kind !== "shape";
    $("draw-finish").disabled = d.vertices.length < 3;
    $("draw-undo").disabled = d.vertices.length === 0;
    $("draw-center").disabled = !map || viewLevel() < ZONE_MIN_ZOOM;
  }

  /** The first visit's tip, on how to choose tiles: not while a zone is drawn, nor while a mode
   * of its own has the map (the clouds' banner stood over it on a new install, 2026-11-03). */
  function renderHint() {
    const hint = $("map-hint");
    if (!hint) return;
    hint.hidden = !map || taken || Boolean(zs.draft) || zs.hintDone || ctx.tiles().length > 0;
  }

  function dismissHint() {
    zs.hintDone = true;
    pageKeep(HINT_KEY, "1");
    renderHint();
  }

  /** Installed tiles, selected tiles, and the detail levels in use. */
  /** The level of the images shown, the view's latitude, and the ceiling to measure it against.
   *
   * The ceiling is ``nativeCeiling``, the very one the base layer stops downloading at. The
   * street map and the mock are not the provider's imagery: no ceiling, nothing to enlarge. */
  function viewNow() {
    const shown = ctx.mock || (zs.street.wanted && !zs.street.failed) ? null : providerByCode(ctx.planProvider() || "");
    const ceiling = shown ? nativeCeiling(shown) : null;
    return [
      map ? viewLevel() : GRID_MIN_ZOOM,
      map ? map.getCenter().lat : 45,
      ceiling,
      shown ? shown.name || shown.code : "",
    ];
  }

  function renderLegend() {
    const box = $("map-legend");
    if (!box) return;
    // Rebuilt on zoom and on a toggle, folded away or open, the focus kept (legend.js, Live's
    // map's too).
    drawLegend(box, {
      key: LEGEND_KEY,
      words: { show: t("map.legend_show"), hide: t("map.legend_hide") },
      head: legendView,
      body: legendBody,
    });
  }

  /** The legend's head, the chevron at its end: the level alone on the line, the whole sentence
   * on hover; past the source's ceiling it still says the view is enlarged. */
  function legendView() {
    const [zoomNow, , ceilingNow] = viewNow();
    const short = Number.isInteger(ceilingNow) && zoomNow > ceilingNow ? t("map.view_over_short", { zl: zoomNow }) : t("map.view_zl", { zl: zoomNow });
    return h("p", { class: "legend-view", title: t("map.view", { label: viewLabel(...viewNow()) }) }, t("map.view", { label: short }));
  }

  function legendBody() {
    // A line for each mark, its sign first and its words after, "OrthoStudio, in XP" and the three
    // others each read by itself (the same user, 2026-09-26, where a table's columns had to be
    // decoded), each only when the map has such tiles. Each carries the box that hides its tiles on
    // the map (the same user: the tiles in X-Plane too, "on généralise"); the lines without one,
    // the chosen tiles and the build's, keep its room, so that the signs line up and the words too.
    const ortho4xp = ortho4xpTiles();
    const installed = installedTiles();
    const built = builtTiles();
    const has = {
      installed: installed.some((name) => !ortho4xp.has(name)),
      built: built.some((name) => !ortho4xp.has(name)),
      "installed-ortho4xp": installed.some((name) => ortho4xp.has(name)),
      "built-ortho4xp": built.some((name) => ortho4xp.has(name)),
      other: otherTiles().size > 0,
    };
    const items = ["installed", "built", "installed-ortho4xp", "built-ortho4xp", "other"].filter((kind) => has[kind]).map(tileToggle);
    items.push(legendRow("legend-selected", t("map.legend_selected")));
    if (ctx.route?.()?.path?.length) items.push(legendRow("legend-route-end", t("map.legend_route_ends")));
    const states = new Set(buildingNow().values());
    if (states.has("working")) items.push(legendRow("legend-working", t("map.legend_working")));
    if (states.has("queued")) items.push(legendRow("legend-queued", t("map.legend_queued")));
    if (states.has("failed")) items.push(legendRow("legend-failed", t("map.legend_failed")));
    const lists = [legendList(items, true)];
    if (map) {
      // The map's own options under "Show", which folds away (the same user, 2026-09-26)
      lists.push(groupHead(t("map.legend_show_group"), LEGEND_SHOW_KEY, "show-fold", { hide: t("map.legend_show_group_hide"), show: t("map.legend_show_group_show") }, renderLegend));
      if (legendOpen(LEGEND_SHOW_KEY)) lists.push(legendList([bordersToggle(), airportsToggle(), streetToggle()]));
    }
    const levels = [...new Set([...zs.zones.map((z) => z.zl).filter(usableZl), ...(zs.draft ? [zs.nextZl] : [])])].sort((a, b) => b - a);
    if (levels.length) {
      lists.push(groupHead(t("map.legend_zones"), LEGEND_ZONES_KEY, "zones-fold", { hide: t("map.legend_zones_hide"), show: t("map.legend_zones_show") }, renderLegend));
      if (legendOpen(LEGEND_ZONES_KEY)) lists.push(legendList(levels.map((zl) => legendRow("legend-zone", detailName(zl), `zl-${zl}`))));
    }
    return lists;
  }

  /** A legend line for one kind of tile, by program and by X-Plane having them or not (`kind`:
   * installed, built, installed-ortho4xp, built-ortho4xp, other): its sign, its words, and the box that
   * hides those tiles on the map, remembered, as the airports' is (a user asked to hide the tiles
   * built, 2026-09-25, then for a box on each line, the tiles in X-Plane too, 2026-09-26). */
  function tileToggle(kind) {
    const own = {
      installed: { swatch: "legend-installed", label: t("map.legend_installed"), hint: t("map.installed_hint"), checked: zs.installedWanted },
      built: { swatch: "legend-built", label: t("map.legend_built"), hint: t("map.built_hint"), checked: zs.builtWanted },
      "installed-ortho4xp": { swatch: "legend-ortho4xp", label: t("map.legend_ortho4xp"), hint: t("map.installed_ortho4xp_hint"), checked: zs.installedOrtho4xpWanted },
      "built-ortho4xp": { swatch: "legend-built-ortho4xp", label: t("map.legend_ortho4xp_built"), hint: t("map.built_ortho4xp_hint"), checked: zs.builtOrtho4xpWanted },
      other: { swatch: "legend-other", label: t("map.legend_other"), hint: t("map.other_hint"), checked: zs.otherWanted },
    }[kind];
    return legendToggle({ swatch: own.swatch, text: own.label, hint: own.hint, checked: own.checked, keep: kind, onChange: (on) => setTileWanted(kind, on) });
  }

  function setTileWanted(kind, wanted) {
    const stored = {
      installed: ["installedWanted", INSTALLED_KEY],
      built: ["builtWanted", BUILT_KEY],
      "installed-ortho4xp": ["installedOrtho4xpWanted", INSTALLED_ORTHO4XP_KEY],
      "built-ortho4xp": ["builtOrtho4xpWanted", BUILT_ORTHO4XP_KEY],
      other: ["otherWanted", OTHER_KEY],
    }[kind];
    zs[stored[0]] = wanted;
    pageKeep(stored[1], wanted ? "1" : "0");
    renderGrid();
    renderLegend();
  }

  /** The legend's borders line: a checkbox, and why nothing shows when zoomed in close. */
  function bordersToggle() {
    let text = t("map.borders");
    // Too close to show them: said on hover and by a dimmed label, no longer in brackets after
    // the name (the same user, 2026-09-26).
    const far = borders.wanted && viewLevel() > BORDERS_MAX_ZOOM;
    if (!far && borders.wanted && borders.failed) text = t("map.borders_failed");
    const hint = far ? `${t("map.borders_zoomed")} ${t("map.borders_hint")}` : t("map.borders_hint");
    return legendToggle({ swatch: "legend-border", text, hint, checked: borders.wanted, keep: "borders", idle: far, onChange: setBordersWanted });
  }

  function renderSizes() {
    const own = $("selection-size");
    const total = $("zones-total");
    const { own: ownMB, extra } = selectionMB();
    if (own) {
      own.textContent = !ctx.tiles().length ? "" : extra > 0
        ? t("step1.size_extra", { total: fmtMB(ownMB + extra), extra: fmtMB(extra) })
        : t("step1.size", { total: fmtMB(ownMB) });
    }
    if (total) total.textContent = zs.zones.length && ctx.tiles().length ? t("zones.total", { size: fmtMB(extra) }) : "";
  }

  function renderToolOptions(onMove = false) {
    const zlSel = $("zone-zl-select");
    const srcSel = $("zone-provider-select");
    if (!zlSel || !srcSel) return;
    // Rebuilt on every map move for the latitude of the sizes, unless the user is in the select.
    if (onMove && document.activeElement === zlSel) return;
    if (zs.nextProvider && ctx.providers().length && !providerByCode(zs.nextProvider)) zs.nextProvider = "";
    zs.nextZl = Math.min(zs.nextZl, maxZlFor(zs.nextProvider || null));
    clear(zlSel).append(...detailOptions(zs.nextProvider || null, zs.nextZl, centerLat()));
    zlSel.value = String(zs.nextZl);
    if (onMove) return;
    clear(srcSel).append(...sourceOptions(zs.nextProvider || null));
    srcSel.value = zs.nextProvider;
  }

  function renderHelp() {
    const box = $("zones-help");
    if (!box) return;
    const shift = keyShift();
    $("step1-lead").textContent = t("step1.lead", { shift });
    const list = (...lines) => h("ul", null, lines.map((line) => h("li", null, line)));
    clear(box).append(
      h("p", null, t("zones.sc_alone")),
      list(
        t("zones.sc_square", { mod: keyMod }),
        t("zones.sc_shape", { shift }),
        t("zones.sc_select", { del: keyDelete() }),
      ),
      h("p", null, t("zones.sc_drawing")),
      list(
        t("zones.sc_point"),
        t("zones.sc_snap", { mod: keyMod, shift }),
        t("zones.sc_finish", { back: keyBack() }),
      ),
    );
  }

  function renderStatus() {
    const box = $("zones-status");
    if (!box) return;
    let message = "";
    let kind = "";
    if (!zs.loaded) {
      message = zs.loadError ? t("zones.load_failed", { detail: zs.loadError }) : t("app.loading");
      kind = zs.loadError ? "error" : "";
    } else if (zs.saveError) {
      message = t("zones.save_failed", { detail: zs.saveError });
      kind = "error";
    } else if (zs.notice) {
      message = zs.notice();
      kind = "warn";
    }
    box.hidden = !message;
    box.classList.toggle("is-error", kind === "error");
    box.classList.toggle("is-warn", kind === "warn");
    $("zones-status-text").textContent = message;
    $("zones-retry").hidden = kind !== "error";
    for (const kind of ["rect", "shape"]) {
      const btn = $(`draw-${kind}`);
      if (btn) btn.disabled = !zs.loaded;
    }
    renderListHead();
    renderProblems();
  }

  /** The zones the list shows (geo.js listedZones): the selected one and those with a problem to
   * fix always, so that a zone just drawn or clicked on the map is never out of sight. */
  function listed({ all = zs.showAll } = {}) {
    return listedZones(zs.zones, ctx.tiles(), {
      all,
      keep: (z) => z.id === zs.selected || zs.marks.has(z.id) || z.polygon.length < 3,
      tilesOf: zoneTiles,
    });
  }

  /** Turn the list to the page that holds zone `id`, or else to the first; the caller draws it,
   * and renderList scrolls to the zone. */
  function turnTo(id) {
    const at = listed().findIndex((z) => z.id === id);
    zs.page = Math.max(0, Math.floor(at / LIST_PAGE));
    zs.scrollTo = id;
  }

  function turnPage(delta) {
    zs.page += delta;
    renderList();
    $("zone-list").scrollTop = 0;
    const [pressed, other] = delta < 0 ? ["prev", "next"] : ["next", "prev"];
    if ($(`zones-pages-${pressed}`).disabled) $(`zones-pages-${other}`).focus(); // no page beyond
  }

  /** Around the list: the priority sentence and the trash when it has rows, and under it its pages
   * when it has several, then the zones of other tiles it leaves out, with the button that shows
   * them or hides them again. */
  function renderListHead() {
    const shown = listed().length;
    const { page, last, from, to } = pageRows(shown, zs.page);
    $("zones-pages").hidden = !zs.loaded || last === 0;
    $("zones-pages-text").textContent = t("zones.pages", { from: fmtInt(from + 1), to: fmtInt(to), n: fmtInt(shown) });
    $("zones-pages-prev").disabled = page === 0;
    $("zones-pages-next").disabled = page === last;
    const outside = zs.zones.length - listed({ all: false }).length;
    $("zones-empty").hidden = !zs.loaded || zs.zones.length > 0;
    $("zones-priority").hidden = shown < 2;
    $("zone-list-head").hidden = !zs.loaded || shown === 0;
    $("zones-others").hidden = !zs.loaded || outside === 0;
    const text = $("zones-others-text");
    text.hidden = zs.showAll;
    text.textContent = t("zones.others", { n: fmtInt(outside) });
    $("zones-others-toggle").textContent = zs.showAll ? t("zones.others_hide") : t("zones.others_show");
  }

  /** Above the list: the saved file's problems that name no zone of the list (the next save
   * replaces them), and how many zones of the list are marked. */
  function renderProblems() {
    const box = $("zones-problems");
    if (!box) return;
    const marked = zs.zones.filter((z) => zs.marks.has(z.id)).length;
    clear(box);
    box.hidden = !zs.loaded && !zs.fileUnreadable ? true : !zs.fileProblems.length && !marked;
    if (box.hidden) return;
    if (zs.fileUnreadable) {
      box.append(
        h("p", null, t("zones.file_unreadable")),
        h("ul", null, zs.fileProblems.map((text) => h("li", null, text))),
        h("button", { type: "button", class: "btn", onclick: () => {
          zs.fileUnreadable = false;
          zs.loaded = true;
          renderAll();
        } }, t("zones.file_start_over")),
      );
      return;
    }
    if (zs.fileProblems.length) {
      box.append(h("p", null, t("zones.file_problems")), h("ul", null, zs.fileProblems.map((text) => h("li", null, text))));
    }
    if (marked) box.append(h("p", null, t("zones.marked", { n: fmtInt(marked) })));
  }

  /** Focus survives a re-render of the list: controls carry data-focus-key = "<zone id>:<part>". */
  function captureFocus(container) {
    const el = document.activeElement;
    if (!el || !container.contains(el) || !el.dataset || !el.dataset.focusKey) return null;
    let start = null;
    let end = null;
    try {
      start = el.selectionStart ?? null;
      end = el.selectionEnd ?? null;
    } catch (_e) {
      // not a text control
    }
    return { key: el.dataset.focusKey, start, end };
  }

  function restoreFocus(container, saved) {
    if (!saved) return;
    let el = container.querySelector(`[data-focus-key="${CSS.escape(saved.key)}"]`);
    if (!el || el.disabled) {
      const item = container.querySelector(`[data-zone="${CSS.escape(saved.key.split(":")[0])}"]`);
      el = item ? [...item.querySelectorAll("[data-focus-key]")].find((x) => !x.disabled) : null;
    }
    if (!el) return;
    el.focus({ preventScroll: true });
    if (saved.start != null && typeof el.setSelectionRange === "function") {
      try {
        el.setSelectionRange(saved.start, saved.end);
      } catch (_e) {
        // not a text control
      }
    }
  }

  let listRendering = false;

  function renderList() {
    const list = $("zone-list");
    // Removing a focused name field fires its change event, whose handler renders the list: that
    // inner call is skipped (this one reads the zones after it anyway), or the outer removal
    // would fail on a node already gone and the rows would be appended twice.
    if (!list || listRendering) return;
    listRendering = true;
    try {
      const saved = captureFocus(list);
      const top = list.scrollTop; // some browsers go back to the top once the list is emptied
      clear(list);
      const selectedTiles = new Set(ctx.tiles());
      const rows = listed();
      const { page, from, to } = pageRows(rows.length, zs.page);
      zs.page = page;
      rows.slice(from, to).forEach((z, i) => list.append(zoneItem(z, from + i, rows.length, selectedTiles)));
      restoreFocus(list, saved);
      list.scrollTop = top;
    } finally {
      listRendering = false;
    }
    if (zs.scrollTo) scrollItemIntoView(zs.scrollTo);
    zs.scrollTo = null;
    renderListHead();
  }

  function zoneItem(z, index, count, selectedTiles) {
    const label = z.name || t("zones.unnamed");
    const key = (part) => ({ focusKey: `${z.id}:${part}` });
    const disabled = !zs.loaded;

    const name = h("input", { type: "text", class: "zone-name", maxlength: MAX_NAME, spellcheck: "false", autocomplete: "off", "aria-label": t("zones.name"), placeholder: t("zones.unnamed"), disabled, dataset: key("name") });
    name.value = z.name;
    name.addEventListener("input", () => {
      z.name = name.value.slice(0, MAX_NAME);
      scheduleSave();
    });
    name.addEventListener("change", () => renderList()); // refresh the accessible names of the buttons

    const detail = h("select", { class: "zone-zl", "aria-label": t("zones.detail_of", { name: label }), disabled, dataset: key("zl") }, detailOptions(z.provider, z.zl, zoneLat(z)));
    detail.value = usableZl(z.zl) ? String(z.zl) : "";
    detail.addEventListener("change", () => {
      z.zl = Number(detail.value);
      placeByZl(z);
      recheck(z);
      changed();
    });

    const imagery = h("select", { class: "zone-provider", "aria-label": t("zones.source_of", { name: label }), disabled, dataset: key("provider") }, sourceOptions(z.provider));
    imagery.value = z.provider || "";
    imagery.addEventListener("change", () => {
      z.provider = imagery.value || null;
      const zl = z.zl;
      z.zl = clampZl(z.zl, z.provider);
      if (z.zl !== zl) placeByZl(z);
      recheck(z);
      changed();
    });

    // Colours of this zone's photos, or the tile's answer (a user asked for colours per zone,
    // 2026-09-18). The names are the ones of the Settings question.
    const colours = h("select", { class: "zone-colours", "aria-label": t("zones.colours_of", { name: label }), disabled, dataset: key("colours") },
      [["", t("zones.colours_tile")],
       ["as_delivered", t("settings.q.colours_as_delivered")],
       ["softer", t("settings.q.colours_softer")],
       ["much_softer", t("settings.q.colours_much_softer")],
       ["custom", t("settings.q.colours_custom")]].map(([value, text]) => h("option", { value }, text)));
    colours.value = z.photo?.look || "";
    colours.addEventListener("change", () => {
      z.photo = { ...normalizePhoto(z.photo), look: colours.value || null };
      changed();
      renderList();  // the sliders of "my own values" appear or go
    });
    // The three numbers, right under the choice, as in Settings and in step 1 (a user, 2026-09-18)
    const sliders = z.photo?.look === "custom" ? ctx.photoSliders(z.photo, (next) => {
      z.photo = next;
      changed();
    }) : null;

    const button = (part, text, title, onclick, off) =>
      h("button", { type: "button", class: "btn btn-icon", "aria-label": title, title, disabled: disabled || off, dataset: key(part), onclick }, text);
    const up = button("up", "↑", t("zones.move_up", { name: label }), () => moveZone(z.id, -1), index === 0);
    const down = button("down", "↓", t("zones.move_down", { name: label }), () => moveZone(z.id, 1), index === count - 1);
    const del = button("delete", "×", t("zones.delete", { name: label }), () => removeZone(z.id), false);

    const notes = h("div", { class: "zone-notes" });
    let add = null;
    if (usableZl(z.zl) && !takesNone(z, selectedTiles)) {
      const mb = zoneMB(z);
      notes.append(h("span", { class: "zone-size num" }, mb > 0 ? t("zones.size", { size: fmtMB(mb) }) : t("zones.size_none")));
    }
    const touched = zoneTiles(z);
    if (touched.length > 1) notes.append(h("span", { class: "pill pill-region", title: touched.join(" ") }, t("zones.region", { n: touched.length })));
    if (!touched.some((n) => selectedTiles.has(n))) {
      // A zone builds nothing on its own: a build makes whole tiles. Rather than only saying so,
      // the row adds the tiles the zone falls in, in one click (a user asked what happens to a
      // zone drawn without tiles, 2026-09-18). Never on its own: a region can hold many tiles,
      // and each one is a download.
      notes.append(h("span", { class: "zone-hint" }, t("zones.outside")));
      add = h("button", {
        type: "button", class: "btn btn-accent", disabled, title: touched.join(" "),
        onclick: () => {
          select(z.id, "list"); // keep it in view, even in a browser where a click gives no focus
          ctx.chooseTiles(touched);
        },
      }, t("zones.outside_add", { n: touched.length }));
    }
    // the level of the chosen squares this zone falls in, which a flight plan may vary
    const tilesZl = tilesZlOf(z, selectedTiles);
    if (usableZl(z.zl) && Number.isInteger(tilesZl) && builtZl(z) < tilesZl) {
      // Less sharp than the tiles: the area comes out blurrier than the rest of the tile.
      notes.append(h("span", { class: "zone-hint zone-hint-warn" }, t("zones.below_tiles", { level: detailName(tilesZl) })));
    }
    // sharper than its source holds: built at the source's finest (zones.py `_level`)
    if (builtZl(z) < z.zl) {
      const own = zoneSource(z.provider);
      notes.append(h("span", { class: "zone-hint zone-hint-warn" }, t("zones.above_source", { provider: own.name || own.code, level: detailName(builtZl(z)) })));
    }
    const area = sharpens(z, selectedTiles) ? zs.areas.get(z.id) : null;
    if (area && area.count === 0) {
      // under the zones above it in the list, which take every square it covers (idea 7)
      notes.append(h("span", { class: "zone-hint zone-hint-warn" }, t("zones.takes_none")));
    } else if (area) {
      notes.append(h("span", { class: "zone-hint num", title: t("zones.cells_title") }, t("zones.cells", { n: fmtInt(area.count) })));
    }
    const mark = zs.marks.get(z.id);
    if (mark) notes.append(h("span", { class: "zone-hint zone-hint-fail" }, t("zones.invalid", { reason: mark.reason })));

    // hidden from screen readers: each list already has a label that names its zone
    const line = (text, control) => h("div", { class: "zone-line" }, h("span", { "aria-hidden": "true" }, text), control);
    const li = h("li", { class: `zone-item${mark ? " is-invalid" : ""}`, "aria-current": String(z.id === zs.selected), dataset: { zone: z.id } },
      h("span", { class: `zl-swatch zl-${z.zl}`, "aria-hidden": "true" }),
      h("div", { class: "zone-main" },
        h("div", { class: "zone-row" }, name, up, down, del),
        line(t("plan.provider"), imagery),
        line(t("plan.quality"), detail),
        line(t("plan.colours"), colours),
        sliders,
        h("div", { class: "zone-row" }, notes, add)));
    li.addEventListener("focusin", () => select(z.id, "list"));
    li.addEventListener("click", (ev) => {
      if (!(ev.target instanceof Element) || !ev.target.closest("button, input, select")) select(z.id, "list");
    });
    return li;
  }

  // ---------------------------------------------------------------- wiring

  function bindPanel() {
    $("zone-zl-select")?.addEventListener("change", (ev) => {
      zs.nextZl = Number(ev.target.value);
      renderDraft();
      renderLegend();
    });
    $("zone-provider-select")?.addEventListener("change", (ev) => {
      zs.nextProvider = ev.target.value;
      zs.nextZl = clampZl(zs.nextZl, zs.nextProvider || null);
      renderToolOptions();
      renderDraft();
    });
    $("draw-rect")?.addEventListener("click", () => (zs.draft?.kind === "rect" ? cancelDraft() : startDraw("rect")));
    $("draw-shape")?.addEventListener("click", () => (zs.draft?.kind === "shape" ? cancelDraft() : startDraw("shape")));
    $("draw-center")?.addEventListener("click", () => {
      if (!map) return;
      const c = map.getCenter();
      draftPoint(c.lng, c.lat);
    });
    $("draw-undo")?.addEventListener("click", undoPoint);
    $("draw-finish")?.addEventListener("click", finishShape);
    $("draw-cancel")?.addEventListener("click", cancelDraft);
    $("zones-clear")?.addEventListener("click", removeAllZones);
    $("zones-others-toggle")?.addEventListener("click", () => {
      zs.showAll = !zs.showAll;
      turnTo(zs.selected);
      renderList();
    });
    $("zones-pages-prev")?.addEventListener("click", () => turnPage(-1));
    $("zones-pages-next")?.addEventListener("click", () => turnPage(1));
    $("map-hint-close")?.addEventListener("click", dismissHint);
    $("zones-retry")?.addEventListener("click", () => {
      if (!zs.loaded) {
        load();
        return;
      }
      setPending(true);
      saveNow();
    });
    document.addEventListener("keydown", onKeyDown);
    // A page being closed or left is hidden first (a tab switch too): an edit waiting for its
    // delay is saved at once. pagehide covers browsers that skip visibilitychange on unload.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flushSave();
    });
    window.addEventListener("pagehide", flushSave);
    window.addEventListener("online", () => {
      retryBordersNow();
      renderBorders();
    });
    try {
      matchMedia("(prefers-color-scheme: dark)").addEventListener("change", themeChanged);
    } catch (_e) {
      // old browsers: the theme button still redraws
    }
  }

  function themeChanged() {
    if (map && ctx.mock && base && typeof base.redraw === "function") base.redraw();
  }

  function rerender() {
    const el = $("plan-map");
    if (el && el.dataset.unavailable) setUnavailable();
    if (map) {
      el.setAttribute("aria-label", t("map.label"));
      // written once at the map's start, the help under the zone buttons stayed in the language
      // the page opened in after a switch (a campaign, 2026-10-25)
      renderWhichShape();
      addZoomControl();
      if (ctx.mock) setBaseLayer(true);
      if (borders.ready) {
        // Leaflet counts attributions as the layers come and go: the new text goes in off the map.
        map.removeLayer(layers.borders);
        const attribution = escapeHtml(t("map.borders_attribution"));
        layers.borders.eachLayer((line) => {
          line.options.attribution = attribution;
        });
        renderBorders();
      }
    }
    renderAll();
  }

  bindPanel();
  renderAll();

  return {
    load,
    show,
    rerender,
    themeChanged,
    /** The Leaflet map, null before it exists: a mode of its own draws on it (``clouds.js``). */
    leaflet: () => map,
    /**
     * Take the map's clicks, double-clicks and keys away from the squares and zones (``true``), or
     * give them back: choosing squares or picking zones under the clouds' outlines would change
     * the plan of a build while the user only meant to tick a cloud. A shape being drawn
     * (:func:`drawShape`) takes them all the same.
     */
    takeInput(on) {
      taken = Boolean(on);
      renderHint();
    },
    /** Draw a free shape on the map the way a zone is drawn, its polygon (``[[lon, lat], ...]``)
     * given to ``onShape``; ``onEnd`` told when the drawing ends, done or given up. */
    drawShape(onShape, onEnd) {
      startDraw("shape", onShape, onEnd);
    },
    /** Give up the shape being drawn, if any. */
    cancelDraw() {
      if (zs.draft) cancelDraft();
    },
    /** Whether a shape is being drawn. */
    drafting: () => Boolean(zs.draft),
    /** Bring a whole tile into view (``+46+006``). */
    fitTile(name) {
      const cell = parseTile(name);
      if (!map || !cell) return;
      map.fitBounds([[cell.lat, cell.lon], [cell.lat + 1, cell.lon + 1]], { padding: [16, 16] });
    },
    /** Latitude of the map centre, or null before the map exists. */
    mapLatitude: () => (map ? map.getCenter().lat : null),
    /** The map centre `{lat, lon}`, or null before the map exists. */
    mapCenter: () => (map ? { lat: map.getCenter().lat, lon: map.getCenter().lng } : null),
    /**
     * Bring the map over what step 1's field named: an airport, a point or a tile.
     *
     * The zoom is kept, so someone looking closely at one airfield stays that close over the
     * next, but never so far out that neither the airport nor the squares around it are drawn.
     */
    goTo(lat, lon) {
      if (!map || !Number.isFinite(lat) || !Number.isFinite(lon)) return;
      map.setView([lat, lon], Math.max(map.getZoom(), AIRPORTS_MIN_ZOOM));
    },
    /** The airport picked in step 1 changed, or went. */
    airportChanged: drawPickedAirport,
    /** The colours the squares given share: `{mixed, photo}` (the Plan's colour control). */
    tilesPhoto,
    /** Set the colours of the squares given; `null` gives them back to Settings. */
    setTilesPhoto,
    /** Set the colours of several squares at once, each one its own; `null` gives them back. */
    setEachTilePhoto,
    /** Whether the saved document is loaded: nothing may be set before it is. */
    zonesLoaded: () => zs.loaded,
    /** Give back to Settings the colours of what is not installed; answers how many. */
    resetColours,
    /** How many squares and zones carry their own colours, and how many can be given back. */
    ownColours,
    /** The colours a square carries of its own, or null (the Library compares them). */
    tilePhoto: (name) => zs.tiles[name]?.photo || null,
    /** What the squares of a build carry of their own, for the request. */
    tilesSettings(names) {
      const out = {};
      for (const name of names) {
        const photo = zs.tiles[name]?.photo;
        if (photo?.look) out[name] = { photo };
      }
      return out;
    },
    /**
     * The flight plan of step 1 changed: draw it again, or take it away. ``fit`` brings the map to
     * it, which is what a route drawn by hand or read from SimBrief asks for; the one restored
     * when the page opens leaves the map where the user left it.
     */
    routeChanged(fit = false) {
      drawRoute();
      // the grid paints a route's two ends differently, and the legend has a row for them: both
      // are drawn again, or clearing a route left them until the map next moved (review of
      // 2026-09-23)
      renderGrid();
      renderLegend();
      if (fit) this.fitRoute();
    },
    /** The map brought to the flight plan's route: when the plan is read, and by the box's
     * *Recenter* once the map has moved away (a user, 2026-09-25). */
    fitRoute() {
      const plan = ctx.route?.();
      if (!map || !plan?.bounds) return;
      // The engine's bounds keep a Pacific crossing in one frame (east may pass 180), which the
      // points' own longitudes cannot: fitted on them, San Francisco to Tokyo was framed round the
      // other side of the world (review of 2026-09-23). setView rather than fitBounds: the latter
      // moved the centre and kept the zoom on this map (measured 2026-09-19).
      const { south, north, west, east } = plan.bounds;
      const zoom = Math.min(9, map.getBoundsZoom(L.latLngBounds([south, west], [north, east]), false, L.point(60, 60)));
      const lon = ((((west + east) / 2 + 180) % 360) + 360) % 360 - 180;
      map.setView([(south + north) / 2, lon], zoom);
    },
    /** The selection changed (chips, text, airport or a click on the map). */
    tilesChanged() {
      if (ctx.tiles().length && !zs.hintDone) dismissHint();
      renderGrid();
      renderZoneAreas(); // a zone sharpens or not against the tiles it falls in
      turnTo(zs.selected);
      renderList();
      renderSizes();
      renderHint();
    },
    /** The provider list, the Plan's imagery source or its detail level changed. */
    planChanged() {
      setBaseLayer();
      renderToolOptions();
      renderZoneAreas();
      renderList();
      renderSizes();
    },
    libraryChanged() {
      renderGrid();
      renderLegend(); // it names the tiles built and not in X-Plane only when there are some
      readGround(); // a tile put in X-Plane or taken out may hide another scenery, or show it again
    },
    /** The running build moved on: its tiles are drawn again when what it does with them changed
     * (a progress report alone changes nothing on the map). */
    jobChanged() {
      const key = JSON.stringify([...buildingNow().entries()]);
      if (key === buildingKey) return;
      buildingKey = key;
      renderGrid();
      renderLegend();
    },
    /**
     * `zones` for POST /api/plan and /api/jobs: always the list shown. Zones that
     * could not be loaded are asked for again first; null when that fails too, and then nothing
     * may be sent: an empty list would build without the saved zones, unseen.
     */
    /** The zones a plan or a job sends: those whose bounding box reaches one of `tiles`, in list
     * order. A zone elsewhere changes nothing in that build, so a problem on it (a red zone) must
     * not refuse the build; the engine applies the same rule to the saved zones. */
    async zonesForRequest(tiles) {
      if (!zs.loaded) await load();
      if (!zs.loaded) return null;
      const wanted = new Set(tiles || []);
      return zs.zones
        .filter((z) => tilesInBounds(z.polygon).some((name) => wanted.has(name)))
        .map(zoneForApi);
    },
    /** An error of /api/plan or /api/jobs: mark the zone it names. True for a ZONE_* error. */
    noteError(err) {
      return noteError(err, "build");
    },
    /** /api/plan or /api/jobs accepted the zones: their earlier refusals are gone. */
    zonesAccepted() {
      if (!dropMarks("build")) return;
      renderList();
      renderZones();
      renderStatus();
    },
  };
}
