// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The Live window's page: it asks /api/live/status every second and shows the stream's state,
// what X-Plane is doing, what is being built, the checks and the settings. The streaming itself
// runs in the engine (orthostudio/live/control.py); this page only starts it, stops it and shows it.

import { DEFAULT_LOOKS, LOOK_VALUES, lookImageData } from "./look.js";
import { createSourceTest } from "./sourcetest.js";
import { applyStatic, countryName, detectLanguage, language, setLanguage, t } from "./strings.js";
import { STRINGS } from "./strings.js";

const POLL_MS = 1000;
const MAP_DETAILS_KEY = "osxp.live.mapDetails"; // the bar over the map, shown or hidden
const API_LEVEL = 3; // orthostudio/live/control.py API
const SHARP_ZOOM = 16; // a source stopping below it shows blurrier ortho up close

const $ = (id) => document.getElementById(id);

let last = null; // the last status
let refusal = null; // {text, when}: why the last button was refused, and the situation it was in
let logSeq = 0;
let providers = []; // GET /api/live/providers
let saved = null; // the settings as saved: what "Undo my changes" goes back to
let settingsSent = 0; // counts the settings' saves the page sent and their answers (putSettings)
let meshShown = null; // the mesh the form shows (showMesh)
let namedXplane = ""; // the X-Plane folder named, in OrthoStudio XP's settings: the same for Build
let otherXplanes = []; // the other X-Planes of this computer
let liveMap = null; // the map (livemap.js), when Leaflet has loaded
let sourceTest = null; // the test of the photo sources (sourcetest.js)

// --- talking to the engine ---------------------------------------------------------------------

async function api(path, options) {
  return fetchJson(`api/live/${path}`, options);
}

/** OrthoStudio XP's own paths that Live's server answers too (/api/update…, the new version's
 * banner: static/update.js), asked as Build's page asks them. */
function osxpRequest(method, path, body) {
  return fetchJson(path, { method, body });
}

async function fetchJson(url, { method = "GET", body } = {}) {
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetch(url, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.detail || data.error?.message || `HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return data;
}

// --- numbers -----------------------------------------------------------------------------------

function number(value, digits = 0) {
  return new Intl.NumberFormat(language(), {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

/** A texture's side at a level: 4096 px at level 0, 8192 px at -1, 256 px at 4. */
const side = (level) => (level >= 0 ? 4096 >> level : 4096 << -level);

/** "7 × 4096 px · 5 × 2048 px": counts by level, the first ``first`` (-1: 8192 px). */
function byLevel(counts, first) {
  const parts = counts.map((n, i) => (n ? `${number(n)} × ${side(first + i)} px` : null)).filter(Boolean);
  return parts.length ? parts.join(" · ") : null;
}

const sum = (counts) => counts.reduce((total, n) => total + n, 0);

const gb = (bytes) => number(bytes / 1e9, 1);

/** Bytes in megabytes under a gigabyte, in gigabytes from one: "553 MB", "1.55 GB"; "< 1 MB" for a
 * few kilobytes, never "0 MB" for something left to download. */
function amount(bytes) {
  if (bytes > 0 && bytes < 0.5e6) return `< 1 ${t("unit.mb")}`;
  if (bytes < 0.9995e9) return `${number(bytes / 1e6)} ${t("unit.mb")}`;
  return `${number(bytes / 1e9, 2)} ${t("unit.gb")}`;
}

// --- drawing -----------------------------------------------------------------------------------

/** Names and values (OrthoStudio XP's .kv), each name kept with its value. */
function kv(dl, rows) {
  dl.replaceChildren();
  for (const [label, value] of rows) {
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = value;
    const pair = document.createElement("div");
    pair.append(dt, dd);
    dl.append(pair);
  }
}

/** One of OrthoStudio XP's pills: its words, and its colour by its kind ("" for none). */
function drawPill(pill, [text, kind]) {
  pill.textContent = text;
  pill.className = kind ? `pill pill-${kind}` : "pill";
}

/** Figures in OrthoStudio XP's boxes (.cost, its estimate's): the value large, what it is under
 * it (its secondary text), or beside it in italics (`beside`, the user, 2026-10-09), then a detail
 * (its box's .sub), what failed first. `lines`: every box its three lines, its detail kept even
 * empty, no line wrapped, one too long cut short with its whole text in its hover (`hover`, the
 * detail's): boxes whose height never changes with what they say (the user, 2026-10-09). */
function drawFigures(box, figures, { lines = false } = {}) {
  box.hidden = !figures.length;
  box.classList.toggle("is-lines", lines);
  box.replaceChildren(...figures.map(({ value, label, beside, more, hover, problem }) => {
    const figure = document.createElement("div");
    figure.className = "live-figure";
    const big = document.createElement("b");
    big.textContent = value;
    const name = document.createElement(beside ? "i" : "span");
    name.className = "help";
    name.textContent = label;
    name.title = lines ? label : "";
    if (beside) {
      const line = document.createElement("span");
      line.append(big, " ", name);
      figure.append(line);
    } else {
      figure.append(big, name);
    }
    if (lines || more || problem) {
      const detail = document.createElement("span");
      detail.className = "sub num";
      if (problem) {
        const failed = document.createElement("span");
        failed.className = "is-fail";
        failed.textContent = problem;
        detail.append(failed, more ? ` · ${more}` : "");
      } else {
        detail.textContent = more || "\u00a0"; // empty, a line still
      }
      if (lines) detail.title = [problem, hover || more].filter(Boolean).join(" · ");
      figure.append(detail);
    }
    return figure;
  }));
}

/** The headline, its lead, and the dot's colour, from the state and what X-Plane does. */
export function headline(status) {
  const { state, stream, checks } = status;
  if (state === "starting") {
    // the pack set up, once, and why (status.start_work); on Windows the night textures made
    // before compressed (status.nights); the textures at the size of a new zoom
    // (status.relayout); else the pack and the plugin put in X-Plane
    if (status.start_work) return [t("state.starting"), workLead(status.start_work), "running"];
    let lead = "state.starting_install";
    if (status.nights) lead = "state.starting_nights";
    else if (status.relayout) lead = "state.starting_zoom";
    return [t("state.starting"), t(lead), "running"];
  }
  if (state === "stopping") return [t("state.stopping"), "", "waiting"];
  if (state === "deleting") return [t("state.deleting"), "", "running"];
  if (state === "leaving") return [t("state.leaving"), t("state.leaving_lead"), "waiting"];
  if (state === "streaming" && stream) {
    const start = stream.start;
    // a start X-Plane loads where there is no mesh: its lead says why, as the flight's notice
    const missing = start && stream.data !== "fresh" && stream.notice && !stream.notice.installed
      ? noticeText(stream.notice, checks) : "";
    // a jump in flight: X-Plane held still until the destination is built
    if (start && start.jump && !start.ready) {
      return [t("state.jump", { name: start.name }), missing || t("state.jump_lead"), "running"];
    }
    if (start && start.held) {
      return [t("state.held", { name: start.name }), missing || t("state.held_lead"), "running"];
    }
    if (start && !start.ready) {
      return [t("state.building_start", { name: start.name }), missing || t("state.building_start_lead"), "running"];
    }
    if (start && start.ready && stream.data !== "fresh") {
      return [t("state.start_ready", { name: start.name }), missing || t("state.start_ready_lead"), "done"];
    }
    // Live's pause (streamer.py begin_standby): what is left to finish first (no number before
    // the first count), then paused; waiting while X-Plane has no scenery of its own round the
    // aircraft, Live working as without a pause
    const standby = stream.streamer?.standby;
    if (stream.data === "fresh" && standby?.state === "finishing") {
      const n = standby.left || 0;
      const title = !n ? t("state.standby_pausing")
        : n === 1 ? t("state.standby_finishing_one") : t("state.standby_finishing", { n: number(n) });
      return [title, t("state.standby_finishing_lead"), "running"];
    }
    if (stream.data === "fresh" && standby?.state === "paused") {
      return [t("state.standby"), t("state.standby_lead"), "waiting"];
    }
    if (stream.data === "fresh" && standby?.state === "waiting") {
      return [t("state.standby_waiting"), t("state.standby_waiting_lead"), "running"];
    }
    if (stream.data === "fresh") return [t("state.following"), t("state.following_lead"), "done"];
    if (stream.data === "stale") {
      return checks.xplane_running
        ? [t("state.loading"), t("state.loading_lead"), "running"]
        : [t("state.xplane_gone"), t("state.xplane_gone_lead"), "waiting"];
    }
    return [t("state.waiting"), t("state.waiting_lead"), "waiting"];
  }
  if (state === "streaming") return [t("state.waiting"), t("state.waiting_lead"), "waiting"];
  const problem = blocking(checks);
  if (problem) return [t("state.blocked"), problem, "failed"];
  return [t("state.idle"), t("state.idle_lead"), ""];
}

/** Names one after the other: "Europe, North America and Asia". */
function listed(names) {
  return names.length < 2
    ? names.join("")
    : `${names.slice(0, -1).join(", ")} ${t("checks.and")} ${names[names.length - 1]}`;
}

/** A region's name from its id ("eur"), else the folder of another tool's mesh. */
function regionName(id) {
  return t(`region.${id}`) === `region.${id}` ? id : t(`region.${id}`);
}

/** Why the start sets the pack up, once, and for which regions (session.prepare): the regions
 * converted after the update, a region's newer mesh installed, regions installed or updated, the
 * meshes changed. */
export function workLead(work) {
  if (work.why === "meshes") return t("state.starting_meshes");
  const names = work.regions.map(regionName);
  return t(`state.starting_${work.why}_${names.length > 1 ? "some" : "one"}`, { names: listed(names) });
}

/** How far the start's step under way is: "Europe: 3,100 of 9,400 squares converted". */
export function workText(work) {
  return t(`work.${work.step}`, {
    region: regionName(work.region),
    done: number(work.done),
    total: number(work.total),
  });
}

/** The other programs streaming ortho that run (XPME, AutoOrtho, another one Live does not name:
 * scenery.ANOTHER_STREAMER), and that they must go. */
function streamersRunning(given) {
  const names = given.map((n) => (n === "another streamer" ? t("checks.another_streamer") : n));
  const text = names.length === 1
    ? t("checks.streamer_running", { name: names[0] })
    : t("checks.streamers_running", { names: listed(names) });
  return text[0].toUpperCase() + text.slice(1);
}

/** The key of the words saying there is no mesh: a folder of another tool's mesh gone when one
 *  is, as the start says it; another tool's mesh offered only when none is chosen nor listed. */
function noMesh(key, checks) {
  const other = checks?.other_meshes;
  if (other?.folders.some((f) => f.unused === "gone") && key === "checks.mesh_missing") return "checks.other_mesh_gone";
  return other || checks?.chosen_mesh ? key : `${key}_other`;
}

/** Another tool's mesh chosen in Settings that a start refuses (control._chosen_said's `unused`),
 *  in words with its folder, or null. */
function chosenRefused(checks) {
  const chosen = checks?.chosen_mesh;
  const key = { unnamed: "checks.chosen_unnamed", gone: "checks.chosen_gone", no_mesh: "checks.chosen_no_mesh" }[chosen?.unused];
  return key ? t(key, { path: chosen.folder }) : null;
}

/** What keeps a stream from starting, in words, or null. */
function blocking(checks) {
  if (!checks.supported) return t("checks.unsupported");
  if (!checks.xplane) return t("checks.xplane_missing", { problem: checks.xplane_problem || "" });
  if (checks.folder_problem) return t("checks.folder_problem", { problem: checks.folder_problem });
  if (checks.ortho_streamers?.length) return streamersRunning(checks.ortho_streamers);
  const chosen = chosenRefused(checks);
  if (chosen) return chosen;
  if (!checks.mesh_found && !checks.region_ready) return t(noMesh("checks.mesh_missing", checks), { path: checks.mesh });
  if (checks.xplane_running && !checks.installed) return t("checks.xplane_running_late");
  return null;
}

/** The line under a start's bar, as the plugin's loading window says it (live_gate.c's show(), from
 * the same count, streamer.start_count). */
export function holdText(start, mbs) {
  const seconds = number(start.seconds);
  // every texture built, the files of the squares round the start still being made (sq=)
  if (start.left === 0 && (start.squares || 0) > 0) {
    return t(start.squares === 1 ? "hold.ground_one" : "hold.ground", { n: number(start.squares), seconds });
  }
  // once every photo the start waits for is in, that instead of a rate of 0.0, which read as
  // stuck while the count went down (the user's Shadow, 2026-10-11)
  const photosIn = start.left > 0 && (start.building || 0) >= start.left;
  // the night textures alone left (streamer.Arrival.count)
  const nightsOnly = (start.night || 0) > 0 && start.night >= start.left;
  return t(nightsOnly ? "hold.night" : photosIn ? "hold.photos_in" : "hold.text", {
    left: number(start.left),
    seconds,
    mbs: number(mbs, 1),
  });
}

/** Live's pause (streamer.py begin_standby), null while Live does not stream or X-Plane is still to
 * start: the button's words, « Pause Live » while Live follows the aircraft (greyed at a start, in a
 * jump, X-Plane silent), « Resume Live » once asked, whatever its phase. */
export function standbyView(status) {
  const standby = status.state === "streaming" ? status.stream?.streamer?.standby : null;
  if (!standby) return null;
  const on = Boolean(standby.state);
  if (!on && !standby.can && !status.checks.xplane_running) return null;
  return {
    on,
    label: t(on ? "action.resume" : "action.standby"),
    disabled: !on && !standby.can,
  };
}

function drawState(status) {
  const [title, lead, dot] = headline(status);
  $("state-title").textContent = title;
  $("state-head").className = dot ? `live-state-head is-${dot}` : "live-state-head";
  $("state-dot").className = dot ? `dot dot-${dot}` : "dot";
  $("state-lead").textContent = lead;
  $("state-lead-row").hidden = !lead;
  const standby = standbyView(status);
  $("standby-btn").hidden = !standby;
  $("standby-btn").textContent = standby ? standby.label : t("action.standby");
  $("standby-btn").disabled = !standby || standby.disabled;

  // the departure held, else the start's long work counted (status.start_work)
  const start = status.state === "streaming" && status.stream ? status.stream.start : null;
  const holding = Boolean(start && !start.ready);
  const work = status.start_work;
  const counting = Boolean(work && work.total);
  $("hold").hidden = !holding && !counting;
  if (holding) {
    $("hold-bar").style.width = `${Math.round(start.progress * 1000) / 10}%`;
    $("hold-text").textContent = holdText(start, status.stream.mbs);
  } else if (counting) {
    $("hold-bar").style.width = `${Math.round((work.done / work.total) * 1000) / 10}%`;
    $("hold-text").textContent = workText(work);
  }

  const error = status.state === "idle" && status.error;
  $("state-error").hidden = !error;
  $("state-error").textContent = error ? t("state.error", { error: status.error }) : "";
  if (refusal && refusal.when !== situation(status)) refusal = null;
  $("refused").hidden = !refusal;
  // written when it changes only: an alert is read aloud again each time it is written
  if ($("refused").textContent !== (refusal?.text ?? "")) $("refused").textContent = refusal?.text ?? "";
  const source = sourceView(status);
  $("source-trouble").hidden = !source.text;
  // written when it changes only: an alert is read aloud again each time it is written
  if ($("source-trouble").textContent !== source.text) {
    $("source-trouble").className = source.note ? "question-help" : "error-inline";
    $("source-trouble").setAttribute("role", source.note ? "status" : "alert");
    $("source-trouble").textContent = source.text;
  }

  const { state, checks } = status;
  const idle = state === "idle";
  // the test of the 8192 px: said while it is on, the stream's own, else the next start's
  const running = status.stream?.streamer;
  const tint = running ? Boolean(running.tint_8192) : Boolean(status.settings?.tint_8192);
  $("tint-note").hidden = !tint;
  $("tint-note").textContent = tint ? t(running ? "state.tint_on" : "state.tint_next") : "";
  // the photos and their zooms: chosen before Start, and kept until Live stops
  $("set-provider").disabled = !idle;
  $("set-provider").title = idle ? "" : t("source.running");
  sourceTest.update(idle);
  drawZooms();
  $("start-btn").hidden = !idle;
  $("start-btn").disabled = Boolean(blocking(checks));
  $("delete-here").hidden = !idle;
  $("delete-here").disabled = false; // index.html disables it until Live answers
  $("stop-btn").hidden = !["starting", "streaming"].includes(state);
  // X-Plane sees the pack and loads the plugin only if they are there when it starts
  const canLaunch = state === "streaming" && !checks.xplane_running;
  $("xplane-btn").disabled = !canLaunch;
  $("xplane-btn").classList.toggle("btn-primary", canLaunch); // blue once it is the next step, as Start Live
  $("xplane-btn").hidden = checks.xplane_running || !["idle", "starting", "streaming"].includes(state);
  $("leave-btn").hidden = state !== "leaving";
  $("uninstall-btn").hidden = !(idle && checks.installed && !checks.xplane_running);
  // a departure prepared: Live started for it when idle, told of it while it streams
  $("departure-btn").disabled = !(state === "streaming" || (idle && !blocking(checks)));
}

/** While Live runs, what goes wrong with the photos' sources, and what to do (`text`): the sources
 * whose server refuses this computer (Downloader.refusing), in OrthoStudio XP's words for its map
 * (map.base_refused), or the chosen source answering nothing at all (Downloader.unanswered); the
 * photos coming from the backup meanwhile (Downloader.backing), a `note`, not an error; its text
 * empty when all goes well. */
export function sourceView(status) {
  const s = status.state === "streaming" ? status.stream?.streamer : null;
  const refused = s?.refused_by || [];
  // the chosen source down, the backup giving the photos: the chosen one's name, never the
  // backup's; it may be absent from the status, read a moment apart from `backing`; a note
  const chosen = refused.find((name) => name !== s?.backing) || s?.unanswered;
  if (s?.backing && chosen) {
    const key = refused.includes(chosen) ? "source.refused_backup" : "source.silent_backup";
    return { text: t(key, { provider: chosen, backup: s.backing }), note: true };
  }
  const said = refused.length ? [t("source.refused", { provider: refused.join(", ") })] : [];
  // the chosen source silent, the backup refusing too: both said
  if (s?.unanswered && !refused.includes(s.unanswered)) {
    said.push(t("source.silent", { provider: s.unanswered }));
  }
  return { text: said.join(" "), note: false };
}

let noticeDrawn = ""; // what the flight's notice says

/** A button to the settings: to the regions to download, or to another card about the mesh
 * (`card`). The old layout has them all in the regions' card. */
function goToMesh(card = "regions") {
  const question = oldLayout ? "regions" : card;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn live-go";
  button.textContent = t(question === "regions" ? "regions.go" : "mesh.go");
  button.addEventListener("click", () => showScreen("settings", question));
  return button;
}

/** What the flight's card shows: X-Plane's state as a pill, the aircraft's three figures, the
 * rest as names and values. */
export function flightView(status) {
  const stream = status.state === "streaming" ? status.stream : null;
  const season = [t("season.title"), seasonText(stream?.streamer, status.settings)];
  if (!stream) {
    const running = status.checks.xplane_running;
    return {
      state: [running ? t("flight.xplane_running") : t("flight.xplane_stopped"), ""],
      figures: [],
      rows: [season],
    };
  }
  let state = [t("flight.data_none"), ""];
  if (stream.data === "fresh") state = [t("flight.data_fresh"), "ok"];
  else if (stream.data === "stale") state = [t("flight.data_stale"), ""];
  const a = stream.aircraft;
  const figures = a
    ? [
      { value: `${number(a.alt_ft)}\u00a0ft`, label: t("flight.altitude") },
      { value: `${number(a.gs_kt)}\u00a0kt`, label: t("flight.speed") },
      // on two lines in a narrow box, the dot before the longitude
      { value: `${number(a.lat, 3)} ·\u00a0${number(a.lon, 3)}`, label: t("flight.position") },
    ]
    : [];
  const rows = [];
  const screen = stream.streamer?.screen;
  if (screen) {
    rows.push([t("flight.sharp"), t("flight.sharp_value", {
      km: number(screen.km_4096),
      width: number(screen.width),
      fov: number(screen.fov),
    })]);
  }
  // the SimBrief plan, only while the aircraft flies it: nothing says a pilot means to fly the
  // last one they made (a user, 2026-09-27)
  const plan = stream.streamer?.flight_plan;
  if (plan?.following) rows.push([t("flight.plan"), t("flight.plan_following", { name: plan.name })]);
  if (stream.camera_km != null && stream.camera_km > 0.5) {
    rows.push([t("flight.camera"), t("flight.camera_value", { km: number(stream.camera_km, 1) })]);
  }
  if (stream.start) rows.push([t(stream.start.jump ? "flight.jump" : "flight.start"), stream.start.name]);
  rows.push(season);
  return { state, figures, rows };
}

/** A place with no mesh (orthostudio/live/streamer.py notice_at) in words: its region installed
 * since Live started; on X-Plane's own mesh, X-Plane's scenery missing there and the two ways to
 * add a mesh; else the region to download. */
export function noticeText(notice, checks) {
  const region = t(`region.${notice.region}`);
  if (notice.installed) return t("flight.notice_installed", { region });
  if (notice.xplane) return t("flight.notice_xplane", { region });
  return t(noMesh("flight.notice", checks), { region });
}

function drawFlight(status) {
  const stream = status.state === "streaming" ? status.stream : null;
  // where the aircraft (or the start) has no mesh under it: the region to download
  // (orthostudio/live/streamer.py notice_at)
  const notice = stream?.notice;
  $("flight-notice").hidden = !notice;
  const said = notice ? noticeText(notice, status.checks) : "";
  if (said !== noticeDrawn) { // drawn again only when it changes: its button keeps the click
    noticeDrawn = said;
    const words = document.createElement("span");
    words.textContent = said;
    $("flight-notice").replaceChildren(words);
    if (notice && !notice.installed) $("flight-notice").append(" ", goToMesh());
  }
  const view = flightView(status);
  drawPill($("flight-state"), view.state);
  drawFigures($("flight-figures"), view.figures);
  kv($("flight"), view.rows);
}

// --- a jump in flight (orthostudio/live/jump.py) -------------------------------------------------

let jumpPointsDrawn = ""; // the plan's points the list shows: drawn again only when they change,
// their minutes changed in place

/** How the last jump goes, in words (the stream's report, ``jump``): once there, its DIRECT TO
 * to the plan's next point (``direct_to``), made by the plugin in the FMS (``fms``: "ok"), or
 * not (``stopped``, ``none``: an aircraft its direct_to.txt does not know), then the ground's. */
export function jumpSaid(jump) {
  if (jump.state === "asked") return t("jump.asked");
  if (jump.state === "holding") return t("jump.holding", { name: jump.to });
  if (jump.state === "done") {
    const point = jump.direct_to;
    const key = !point ? "jump.done" : jump.fms === "ok" ? "jump.done_fms"
      : jump.fms === "stopped" ? "jump.done_fms_stopped" : "jump.done_to";
    return `${t(key, { name: jump.to, point })} ${t("jump.sharpens")}`;
  }
  if (jump.state !== "refused") return "";
  if (jump.code === "ground") return t("jump.why.ground", { name: jump.to, ft: number(jump.ground_ft) });
  return t(`jump.why.${jump.code}`);
}

/** What the jump's block shows while Live runs, null when it does not: the jumps Live says can
 * be made now (``open``: "tod", "point", "minutes"; X-Plane's Plugins menu greys its own by it), why
 * not (the plugin's last ask: an older plugin says nothing), why not to the top of descent
 * (``tod_why``) nor a point (``plan_why``: no plan of this flight), the plan's points ahead with
 * TOC and TOD as markers, and how the last jump goes. */
export function jumpView(status) {
  const jump = status.state === "streaming" ? status.stream?.streamer?.jump : null;
  if (!jump) return null;
  return {
    open: jump.open || [],
    why: !jump.can ? t("jump.no_plugin") : jump.can.ok ? "" : t(`jump.why.${jump.can.why}`),
    todWhy: jump.tod_why ? t(`jump.why.${jump.tod_why}`) : "",
    planWhy: jump.plan_why ? t(`jump.why.${jump.plan_why}`) : "",
    points: jump.points || [],
    said: jumpSaid(jump),
    refused: jump.state === "refused",
  };
}

/** A point of the plan as the list shows it: its name and the minutes to it ("DDM · 4 min"); TOC
 * and TOD between dashes, markers of where they lie, which cannot be chosen. */
export function jumpPointLabel(point) {
  const text = point.min == null ? point.ident : `${point.ident} · ${point.min} min`;
  return point.marker ? `— ${text} —` : text;
}

function drawJump(status) {
  const view = jumpView(status);
  $("jump").hidden = !view;
  if (!view) return;
  const select = $("jump-point");
  const shape = JSON.stringify(view.points.map((p) => [p.index, p.marker]));
  if (shape !== jumpPointsDrawn) { // the pilot's choice kept while it is still ahead
    jumpPointsDrawn = shape;
    const chosen = select.value;
    select.replaceChildren(...view.points.map((p) => {
      const option = new Option(jumpPointLabel(p), String(p.index));
      option.disabled = Boolean(p.marker);
      return option;
    }));
    const kept = view.points.find((p) => !p.marker && String(p.index) === chosen);
    const first = view.points.find((p) => !p.marker);
    if (kept || first) select.value = String((kept || first).index);
  } else { // the minutes going down, the list left as it is (open, perhaps)
    view.points.forEach((p, i) => {
      const label = jumpPointLabel(p);
      if (select.options[i].text !== label) select.options[i].text = label;
    });
  }
  $("jump-tod").disabled = !view.open.includes("tod");
  $("jump-tod").title = view.todWhy;
  $("jump-point-btn").disabled = !view.open.includes("point");
  $("jump-point-btn").title = view.planWhy;
  $("jump-amount-btn").disabled = !view.open.includes("minutes");
  $("jump-why").hidden = !view.why;
  $("jump-why").textContent = view.why;
  $("jump-said").hidden = !view.said;
  if ($("jump-said").textContent !== view.said) $("jump-said").textContent = view.said; // read aloud once
  $("jump-said").classList.toggle("is-warn", view.refused);
}

async function askJump(kind, value) {
  $("jump-error").hidden = true;
  try {
    await api("jump", { method: "POST", body: { kind, value } });
  } catch (error) {
    $("jump-error").hidden = false;
    $("jump-error").textContent = error.status === 409 ? t("jump.busy") : error.message;
  }
  try {
    draw(await api("status"));
  } catch (_e) {
    // the loop says it
  }
}

/** Minutes along the route, straight ahead without a plan. */
function jumpAhead() {
  const amount = Number($("jump-amount").value.trim().replace(",", "."));
  if (amount > 0) {
    askJump("minutes", amount);
    return;
  }
  $("jump-error").hidden = false;
  $("jump-error").textContent = t("jump.why.amount");
}

/** What the textures' card shows while Live runs, null when it does not: their state as a pill,
 * the rate, four figures, the textures built by size, and the disk. */
export function buildView(status) {
  const stream = status.state === "streaming" ? status.stream : null;
  if (!stream) return null;
  const s = stream.streamer;
  const queued = sum(s.queued);
  const built = sum(s.built);
  // the urgent textures X-Plane may show while it flies, queued or being built; none while it is
  // closed, nor while a start is built (the state above says what is left, with its bar)
  const starting = Boolean(stream.start && !stream.start.ready);
  const urgent = !starting && status.checks?.xplane_running ? s.urgent || 0 : 0;
  let state = [t("build.state_nothing"), ""];
  // both said under the source (sourceView); nothing downloaded while Live is paused
  if (s.standby?.state === "paused") state = [t("build.state_paused"), ""];
  else if (s.backing) state = [t("build.state_backup", { backup: s.backing }), "warn"];
  else if (s.refused_by?.length) state = [t("build.state_refused"), "fail"];
  else if (s.failing) state = [t("build.state_failed"), "fail"];
  else if (urgent) state = [t("build.state_late", { n: number(urgent) }), "warn"];
  else if (queued || s.building) state = [t("build.state_building"), "running"];
  else if (built) state = [t("build.state_done"), "ok"];
  // Live's one disk space, as set: its textures and its downloaded imagery together
  const space = diskUsed(status);
  const budget = (Number(status.settings?.disk_gb) || 0) * 1e9;
  const share = budget ? Math.min(1, space.total / budget) : 0;
  const disk = t("build.disk_value", { used: gb(space.total), budget: number(budget / 1e9) });
  return {
    state,
    rate: [t("build.rate"), `${number(stream.mbs, 1)} ${t("unit.mb")}/s`],
    figures: [
      // a texture's steps: not begun, its photos coming, all in and
      // waiting for an encoder or being encoded, ready; what was downloaded under its photos
      {
        value: number(queued),
        label: t("build.queued"),
        more: byLevel(s.queued, s.first_level),
      },
      {
        value: number(Math.max(0, (s.building || 0) - (s.ready || 0) - (s.encoding || 0))),
        label: t("build.downloading"),
        more: t("build.awaited", { n: number(s.pieces_awaited), amount: amount(s.downloaded_bytes) }),
        hover: t("build.downloaded_pieces", { n: number(s.downloaded), cache: number(s.from_cache) }),
        problem: s.failed ? t("build.failed", { n: number(s.failed) }) : null,
      },
      {
        value: number(s.ready || 0),
        label: t("build.to_encode"),
        more: s.encoding ? t("build.encoding", { n: number(s.encoding) }) : null,
      },
      { value: number(built), label: t("build.built"), more: null },
    ],
    sizes: s.built.map((n, i) => (n ? `${side(s.first_level + i)} px · ${number(n)}` : null)).filter(Boolean),
    disk: {
      text: s.at_8192 ? `${disk} · ${t("build.at_8192", { n: number(s.at_8192) })}` : disk,
      share,
      warn: share > 0.9,
    },
  };
}

function drawBuild(status) {
  const view = buildView(status);
  $("build").hidden = !view;
  $("build-state").hidden = !view;
  $("build-rate").hidden = !view;
  $("build-idle").hidden = Boolean(view);
  $("build-head").classList.toggle("is-alone", !view);
  if (!view) return;
  drawPill($("build-state"), view.state);
  $("build-rate").textContent = `${view.rate[0]} ${view.rate[1]}`;
  drawFigures($("build-figures"), view.figures, { lines: true });
  const title = document.createElement("span");
  title.className = "help";
  title.textContent = t("build.sizes");
  $("build-sizes").hidden = !view.sizes.length;
  $("build-sizes").replaceChildren(title, ...view.sizes.map((text) => {
    const pill = document.createElement("span");
    pill.className = "pill";
    pill.textContent = text;
    return pill;
  }));
  $("disk-text").textContent = view.disk.text;
  $("disk-bar").style.width = `${Math.round(view.disk.share * 1000) / 10}%`;
  $("disk").classList.toggle("warn", view.disk.warn);
}

let checksDrawn = ""; // the checks as drawn

/** A square's name as OrthoStudio XP writes it: +46+006. */
export function tileName(lat, lon) {
  const sign = (v) => (v < 0 ? "-" : "+");
  return `${sign(lat)}${String(Math.abs(lat)).padStart(2, "0")}${sign(lon)}${String(Math.abs(lon)).padStart(3, "0")}`;
}

function drawChecks(status) {
  const c = status.checks;
  const items = [];
  const add = (kind, text, go = null) => items.push([kind, text, go]);
  if (!c.supported) add("failed", t("checks.unsupported"));
  const m = c.machine;
  if (m) {
    const s = status.settings || {};
    if (shortOfMemory(m, s.max_zoom, s.max_zoom_airports)) {
      add("warn", t("zoom.memory", { ram: m.ram_gb, need: m.sharp_ram_gb }));
    } else {
      add("done", t("checks.machine", { cores: m.cores, ram: m.ram_gb }));
    }
  }
  if (c.folder_problem) add("failed", t("checks.folder_problem", { problem: c.folder_problem }));
  else add("done", t("checks.folder", { path: c.folder }));
  if (c.xplane) add("done", t("checks.xplane", { path: c.xplane }));
  else add("failed", t("checks.xplane_missing", { problem: c.xplane_problem || "" }));
  if (c.xplane_running) {
    const fine = c.installed || status.state !== "idle";
    add(fine ? "done" : "failed", t(fine ? "checks.xplane_running" : "checks.xplane_running_late"));
  } else {
    add("done", t("checks.xplane_stopped"));
  }
  const refused = chosenRefused(c);
  if (refused) add("failed", refused, "mesh");
  else if (c.mesh) {
    const names = (c.mesh_regions || []).map(regionName).join(", ") || c.mesh;
    const key = c.mesh_found ? "checks.mesh" : noMesh("checks.mesh_missing", c);
    const go = key === "checks.other_mesh_gone" ? "others" : "regions";
    add(c.mesh_found || c.region_ready ? "done" : "failed", t(key, { path: names }), c.mesh_found ? null : go);
  }
  add(c.region_ready ? "done" : "info", t(c.region_ready ? "checks.region" : "checks.region_todo"));
  // the pilot's own tiles: X-Plane shows them, and Live leaves their squares alone; a mesh without
  // its photos apart, which X-Plane stops on
  const owned = c.own_tiles || [];
  const own = owned.filter((x) => x[3] !== "mesh").map(([lat, lon]) => tileName(lat, lon));
  if (own.length) {
    add("done", t("checks.own_tiles", {
      tiles: own.length <= 4 ? own.join(", ") : t("checks.own_squares", { n: number(own.length) }),
    }));
  }
  const meshes = [...new Set(owned.filter((x) => x[3] === "mesh").map((x) => x[2]))];
  if (meshes.length) add("warn", t("checks.own_mesh", { packs: meshes.join(", ") }));
  const others = c.ortho_streamers || [];
  add(others.length ? "failed" : "done", others.length ? streamersRunning(others) : t("checks.streamers"));
  if (c.plugin === "ready") add("done", t("checks.plugin"));
  else if (c.plugin === "to_build") add("info", t("checks.plugin_build"));
  else add("warn", t("checks.plugin_missing"));
  if (status.state === "idle" && c.installed && !c.xplane_running) add("warn", t("checks.left_installed"));

  const key = JSON.stringify([items, oldLayout]);
  if (key === checksDrawn) return; // drawn again only when they change: a button keeps its click
  checksDrawn = key;
  const ul = $("checks");
  ul.replaceChildren();
  for (const [kind, text, go] of items) {
    const li = document.createElement("li");
    const dot = document.createElement("span");
    dot.className = `dot dot-${kind}`;
    const words = document.createElement("span");
    words.textContent = text;
    if (go) words.append(" ", goToMesh(go));
    li.append(dot, words);
    ul.append(li);
  }
  // how many of each, on the foot; one that only tells something counts with those that pass
  const count = (...kinds) => ({ n: items.filter(([kind]) => kinds.includes(kind)).length });
  const [ok, warn, failed] = [count("done", "info"), count("warn"), count("failed")];
  const counts = [];
  if (ok.n) counts.push([t("checks.done", ok), "done"]);
  if (warn.n) counts.push([t("checks.warn", warn), "warn"]);
  if (failed.n) counts.push([t("checks.failed", failed), "failed"]);
  $("checks-count").replaceChildren(...counts.flatMap((said) => {
    const pill = document.createElement("span");
    drawPill(pill, said);
    return [pill, " "];
  }));
}

/** What Live takes on the disk now: its textures built and its downloaded imagery. */
function diskUsed(status) {
  const streaming = status.state === "streaming" && status.stream;
  const textures = streaming ? status.stream.streamer.disk_bytes : status.checks.textures_bytes;
  const imagery = status.checks.imagery_bytes || 0;
  return { textures, imagery, total: textures + imagery };
}

/** Disk space: what Live takes now, of the two, and whether they can be deleted. « Stop Live to
 * delete » only while Live runs (starting or streaming): while it deletes, stops or waits for
 * X-Plane to quit there is nothing to stop, and the state above says what it does. */
function drawDisk(status) {
  const used = diskUsed(status);
  $("disk-now").textContent = t("disk.now", {
    gb: gb(used.total), textures: gb(used.textures), imagery: gb(used.imagery),
  });
  const running = status.state === "starting" || status.state === "streaming";
  $("delete-btn").disabled = status.state !== "idle";
  $("delete-help").textContent = running ? t("disk.delete_streaming") : "";
}

/** The file manager's name for a Show button: Finder, File Explorer, or the Linux folder. */
export function revealLabel(platform) {
  if (platform === "mac") return t("reveal.mac");
  if (platform === "win") return t("reveal.win");
  return t("reveal.lin");
}

/** A line of text with a Show button that shows ``path`` in the file manager. */
function pathLine(line, text, path, platform) {
  if (line.dataset.path === `${language()}:${path}`) return; // drawn already: keep the button
  line.dataset.path = `${language()}:${path}`;
  const show = document.createElement("button");
  show.type = "button";
  show.className = "btn reveal-btn";
  show.textContent = revealLabel(platform);
  show.addEventListener("click", () => {
    api("reveal", { method: "POST", body: { path } }).catch((error) => toast(error.message));
  });
  line.replaceChildren(document.createTextNode(`${text} `), show);
}

/** Live's folder now, and the Finder's button beside it. */
function drawFolder(status) {
  const path = status.checks.folder;
  pathLine($("folder-now"), t("folder.now", { path }), path, status.platform);
  $("set-folder").placeholder = status.checks.folder_default;
  drawOtherMeshes(status.checks.other_meshes);
}

/** Why Live takes none of a folder's meshes (the engine's ``unused``), said under its path. */
const OTHER_UNUSED = { gone: "other_mesh.gone", no_mesh: "other_mesh.none", above: "other_mesh.above", behind: "other_mesh.behind" };
/** The packs left aside that the pilot may have meant, said under the path; the others (a region
 *  Live has already, ground with no photos to lay) only in the name's hover. */
const OTHER_ACT_ON = new Set(["photos", "no_terrain", "unreadable"]);
const refusedToSay = (f) => f.refused.filter((r) => OTHER_ACT_ON.has(r.why));
/** A folder Live cannot use, said as a warning: not there, or no mesh Live can use in it. */
const otherUnusable = (f) => f.unused === "gone" || f.unused === "no_mesh";

/** Packs left aside, a few by name and why, the rest counted: X-Plane's folder chosen lists every
 *  tile of Custom Scenery. Null: none. */
function leftAside(refused) {
  if (!refused.length) return null;
  const shown = refused.slice(0, 5);
  const names = shown.map((r) => `${r.name} (${t(`other_mesh.why_${r.why}`)})`).join(", ");
  const more = refused.length - shown.length;
  return more ? t("other_mesh.refused_more", { names, count: more }) : t("other_mesh.refused", { names });
}

/** What a folder of another tool's mesh gives Live, its box in the list, every fact the engine's
 *  (orthostudio.live.scenery.other_mesh_said), nothing guessed here. Beside its name (count), how
 *  many squares it gives and how many of them are in front of Live, nothing when it gives none.
 *  Under its path (note), only what the pilot acts on: why Live takes none of its meshes (not
 *  there, no mesh Live can use, folders higher in the list giving all its squares, or the squares
 *  it gives all behind Live's mesh, the normal case of a mesh put in front of Live square by
 *  square), and the packs left aside the pilot may have meant. In its name's hover (title), its
 *  name, the meshes and roads it gives, and every pack left aside. A warning only for a folder
 *  Live cannot use. {count, note, warn, title} */
export function otherMeshSaid(f) {
  const front = number(f.front.length);
  let count = "";
  if (f.squares === 1) count = t("other_mesh.squares_one", { front });
  else if (f.squares) count = t("other_mesh.squares", { n: number(f.squares), front });
  const hover = [f.name];
  if (f.meshes.length) {
    hover.push(t(f.next_start ? "other_mesh.meshes_next" : "other_mesh.meshes", { names: f.meshes.join(", ") }));
    hover.push(f.overlays.length ? t("other_mesh.overlays", { names: f.overlays.join(", ") }) : t("other_mesh.no_roads"));
  }
  hover.push(leftAside(f.refused));
  const unused = OTHER_UNUSED[f.unused];
  const note = [unused && t(unused), leftAside(refusedToSay(f))];
  return {
    count,
    note: note.filter(Boolean).join(" "),
    warn: otherUnusable(f),
    title: hover.filter(Boolean).join("\n"),
  };
}

/** What the title of other meshes says beside it, folded or open, and what needs the pilot there,
 *  a word each, which opens the list by itself (foldOpen): a folder not there or giving no mesh, a
 *  pack left aside the pilot may have meant (each folder's own notes, otherMeshSaid). A button
 *  refused is none: said under the field, the list open since it holds them. Every word known at
 *  each status (foldSection's `known`, by default). Its badge: how many folders, and how many of
 *  their squares are in front of Live, in the warning's colour where a folder cannot be used; none
 *  without a folder. {badges: [{text, kind}], needs} */
export function othersSummary(other) {
  const folders = other?.folders || [];
  const needs = [];
  for (const f of folders) {
    if (otherUnusable(f)) needs.push(`${f.unused}:${f.folder}`);
    if (refusedToSay(f).length) needs.push(`refused:${f.folder}`);
  }
  if (!folders.length) return { badges: [], needs };
  const front = number(folders.reduce((n, f) => n + f.front.length, 0));
  const text = folders.length === 1 ? t("other_mesh.badge_one", { front })
    : t("other_mesh.badge", { n: number(folders.length), front });
  return { badges: [{ text, kind: folders.some(otherUnusable) ? "warn" : null }], needs };
}

/** The folders of other tools' meshes, top first, the first that has a square giving it
 *  (orthostudio/live/control.py _other_meshes_said): a box each, its name, what it gives and its
 *  ↑ ↓ on a line, its path under them, what the pilot acts on, then its three buttons, each saved
 *  by the engine in one place (otherAct); under them, what holds for the whole list. Drawn again
 *  only when they change: a button keeps its click. */
function drawOtherMeshes(other) {
  const list = $("other-meshes");
  const folders = other?.folders || [];
  const key = JSON.stringify([language(), folders]);
  folds.others?.draw(othersSummary(other));
  drawOtherFront(other);
  if (!h || list.dataset.drawn === key) return; // h: static/dom.js, loaded on its own (bindDom)
  list.dataset.drawn = key;
  list.hidden = !folders.length;
  list.replaceChildren(...folders.map((f, i) => {
    const act = (name, body = {}) => () => otherAct(name, { folder: f.folder, ...body });
    const none = !f.squares; // the squares it gives, the engine's count: none to put in front or back
    const said = otherMeshSaid(f);
    return h("li", { class: "other-mesh" },
      h("div", { class: "other-mesh-head" },
        h("span", { class: "other-mesh-name", title: said.title }, f.name),
        said.count ? h("span", { class: "other-mesh-count" }, said.count) : null,
        h("span", { class: "other-mesh-order" },
          regionButton("↑", act("move", { up: true }), { disabled: i === 0, title: t("other_mesh.up") }),
          regionButton("↓", act("move", { up: false }), { disabled: i === folders.length - 1, title: t("other_mesh.down") }))),
      h("p", { class: "other-mesh-path", title: f.folder }, f.folder),
      said.note ? h("p", { class: said.warn ? "other-mesh-note is-warn" : "other-mesh-note" }, said.note) : null,
      h("div", { class: "other-mesh-actions" },
        regionButton(t("other_mesh.all_front"), act("all", { front: true }), { disabled: none }),
        regionButton(t("other_mesh.all_behind"), act("all", { front: false }), { disabled: none }),
        regionButton(t("other_mesh.remove"), act("remove"), { title: t("other_mesh.remove_help") })));
  }));
}

/** Under the list, a line each: with two folders or more, that the higher one gives a square
 *  both have; that a change waits for Live's next start; while a folder is not there and a square
 *  in front comes from no folder there (front_unseen, the engine's count), that its Remove leaves
 *  its squares in front of Live, Live not knowing which it gave (orthostudio/live/api.py
 *  other_remove). Empty: no folder. */
export function otherFrontSaid(other) {
  const folders = other?.folders || [];
  const said = [];
  if (folders.length > 1) said.push(t("other_mesh.higher_wins"));
  if (folders.length) said.push(t("other_mesh.next_start"));
  if (other?.front_unseen > 0 && folders.some((f) => f.unused === "gone")) said.push(t("other_mesh.gone_remove"));
  return said;
}

function drawOtherFront(other) {
  const line = $("other-mesh-front");
  line.textContent = otherFrontSaid(other).join("\n"); // a line each (live.css)
  line.hidden = !line.textContent;
}

/** A button of the folders of other tools' meshes, or a folder added: saved by the engine, in one
 *  place each (orthostudio/live/api.py other_changed), which answers the list and the squares in
 *  front as saved; the map and the list asked anew. False when refused, said under the field: a
 *  folder listed already in the page's words, said again in a new language (data-i18n,
 *  applyStatic), the engine's own words otherwise. */
async function otherAct(act, body) {
  const error = $("other-mesh-error");
  error.hidden = true;
  try {
    await api(`other/${act}`, { method: "POST", body });
  } catch (e) {
    const known = e.status === 409 && act === "add" ? "other_mesh.already" : null;
    if (known) error.dataset.i18n = known;
    else delete error.dataset.i18n;
    error.textContent = known ? t(known) : e.message;
    error.hidden = false;
    return false;
  }
  liveMap?.otherChanged();
  try {
    draw(await api("status"));
  } catch (_e) {
    // the loop says it
  }
  return true;
}

/** A folder typed (Enter) or chosen (Choose…): added at the bottom of the list, the field emptied
 *  unless something else was typed in it meanwhile. */
async function addOtherMesh(folder) {
  const field = $("set-other-mesh");
  if (folder.trim() && (await otherAct("add", { folder })) && field.value === folder) field.value = "";
}

/** A square of another tool's mesh clicked on the map: the page sends the square alone, and the
 *  engine puts it in front of Live where it is behind, back where it is in front, as saved now
 *  (orthostudio/live/settings.py flip_front), so that a second click before the first one's
 *  answer flips it back; the toast says where it is as saved, the map and the list draw it. */
async function toggleFront({ lat, lon }) {
  const tile = tileName(lat, lon);
  try {
    const got = await api("map/other", { method: "POST", body: { square: tile } });
    toast(t(got.other_mesh_front.includes(tile) ? "map.other_put_front" : "map.other_put_behind", { tile }));
  } catch (error) {
    toast(error.message);
  }
  liveMap?.otherChanged();
}

/** The X-Plane Live works with, the others found, and whether it can be changed now. */
function drawXplane(status) {
  const { xplane, xplane_running: running } = status.checks;
  const line = $("xplane-now");
  if (xplane) {
    pathLine(line, t("folder.now", { path: xplane }), xplane, status.platform);
  } else {
    delete line.dataset.path;
    line.textContent = t("xplane.not_found");
  }
  $("set-xplane").placeholder = xplane ? t("xplane.placeholder") : "";
  $("xplane-others").hidden = !otherXplanes.length;
  $("xplane-others").textContent = t("xplane.others", { paths: otherXplanes.join(", ") });
  const busy = status.state !== "idle" || running; // the pack is in use
  $("set-xplane").disabled = busy;
  $("xplane-choose").disabled = busy;
  $("xplane-busy").hidden = !busy;
}

/** X-Plane's folder in the foot, written as Build's page writes it (static/i18n.js). */
function drawFoot(status) {
  const path = status.checks.xplane || "";
  if (osxpWords) {
    osxpWords.setUserHome(status.user_home);
    $("foot-xplane").textContent = path && osxpWords.shortPath(path);
    $("foot-xplane").title = path && osxpWords.homely(path);
  }
  $("foot-no-xplane").hidden = Boolean(path);
}

/** The field follows the folder named unless something else is being typed in it. */
function fillXplaneFolder(got, { typed = false } = {}) {
  const field = $("set-xplane");
  const untouched = field.value.trim() === namedXplane;
  namedXplane = got.named || "";
  otherXplanes = got.others;
  if (typed || untouched) field.value = namedXplane;
  if (last) drawXplane(last);
}

/** Build's Settings ask the same question, and may have answered it since. */
async function readXplaneFolder() {
  try {
    fillXplaneFolder(await api("xplane-folder"));
  } catch (_e) {
    // the Settings go on without the list; a save says what is wrong
  }
}

/** Saved before Live's own settings: its folder is checked against this X-Plane. */
async function saveXplaneFolder() {
  const path = $("set-xplane").value.trim();
  if (path === namedXplane) return;
  const body = { path: path || null };
  fillXplaneFolder(await api("xplane-folder", { method: "PUT", body }), { typed: true });
}

let looksForUpdates = null; // the setting as saved, null until read

/** Whether the app looks for new versions, one setting with Build's (orthostudio/live/scenery.py). */
function fillCheckUpdates({ on }) {
  const box = $("set-check-updates");
  if (!checkUpdatesChanged()) box.checked = on;
  looksForUpdates = on;
  box.disabled = false;
}

async function readCheckUpdates() {
  try {
    fillCheckUpdates(await api("check-updates"));
  } catch (_e) {
    // read again the next time the Settings show
  }
}

const checkUpdatesChanged = () => looksForUpdates !== null && $("set-check-updates").checked !== looksForUpdates;

async function saveCheckUpdates() {
  if (!checkUpdatesChanged()) return;
  const body = { on: $("set-check-updates").checked };
  fillCheckUpdates(await api("check-updates", { method: "PUT", body }));
  updateBanner?.load(); // the version button follows the setting
}

/** Read the settings shared with Build again, since Build may have changed them. */
function readShared() {
  readXplaneFolder();
  readCheckUpdates();
}

/** The log's file, LogLive.txt beside X-Plane's Log.txt (orthostudio/live/logfile.py). */
function drawLogFile(status) {
  const line = $("log-file");
  $("log").dataset.empty = t("log.empty");
  line.hidden = !status.log_file;
  if (status.log_file) {
    pathLine(line, t("log.file", { path: status.log_file }), status.log_file, status.platform);
  }
}

/** OrthoStudio XP's SimBrief name, offered to take: never asked of SimBrief until it is. */
function drawSimbrief() {
  const name = last?.checks?.osxp_simbrief;
  const button = $("simbrief-osxp");
  button.hidden = !name || $("set-simbrief").value.trim() === name;
  if (name) button.textContent = t("plan.take", { name });
}

// --- the two long lists of the mesh's card, which fold away ------------------------------------

let keptTools = null; // what the page keeps from one visit to the next (static/kept.js), once loaded
let legendTools = null; // the legend's chevron (static/legend.js setChevron), once loaded
let mapSizeTools = null; // the button of the map's size (static/mapsize.js), once loaded
let sharedLoading = null;

/** OrthoStudio XP's way of keeping the page's choices for the viewer (static/kept.js), for the map
 * and the lists that fold, the legend's chevron they fold with (static/legend.js), and the button
 * of the map's size (static/mapsize.js), loaded once, each on its own; without kept.js, they keep
 * nothing beyond the visit. */
function loadShared() {
  sharedLoading ??= Promise.all([
    import("../static/kept.js").then((tools) => { keptTools = tools; }, () => {}),
    import("../static/legend.js").then((tools) => { legendTools = tools; }, () => {}),
    import("../static/mapsize.js").then((tools) => { mapSizeTools = tools; }, () => {}),
  ]);
  return sharedLoading;
}

/** The choice kept for a list that folds, {open, seen}: open or folded by the pilot, and what
 * needed the pilot then; null when never chosen, or for words of no such choice. */
export function foldKept(text) {
  try {
    const kept = JSON.parse(text);
    if (typeof kept?.open === "boolean" && Array.isArray(kept.seen)) return kept;
  } catch (_e) {
    // nothing kept
  }
  return null;
}

/** Whether a list that folds is open: folded by default, open by itself while something needs the
 * pilot (`needs`, a word each: a download that failed, a folder not there); once opened or
 * folded, as left (`kept`, foldKept), unless something needs the pilot that did not then. */
export function foldOpen(kept, needs) {
  if (!kept) return needs.length > 0;
  return kept.open || needs.some((need) => !kept.seen.includes(need));
}

/** The choice kept, what needed the pilot then cut to what still does (`needs`, every word known):
 * a need gone then back (a second failed download of the same region, a folder gone again) opens
 * the list again. The same choice when nothing went. */
export function foldSeen(kept, needs) {
  if (!kept || kept.seen.every((need) => needs.includes(need))) return kept;
  return { open: kept.open, seen: kept.seen.filter((need) => needs.includes(need)) };
}

const folds = {}; // the lists that fold, by name (foldSection), made at the page's start
const showFolds = () => Object.values(folds).forEach((fold) => fold.show());

/**
 * A list of the settings folded away under its title (index.html `<name>-head`, its badges
 * `<name>-badges`, its chevron `<name>-fold`, its body `<name>-body`), kept for the viewer under
 * `osxp.live.fold.<name>` as the legend keeps its groups (static/kept.js). A click on the title's
 * line or on its chevron, a real button, opens or folds it and keeps that with what needs the pilot
 * then (foldOpen); a double click or a drag on the title is left to its text, which can be
 * selected. Opened for the visit alone, not kept: pointed at (`open`, showQuestion), or while a
 * search is typed (`searched`, drawSearch), until a click or the search emptied. `words()`: the
 * chevron's hover, {show, hide}, in the page's language. `draw` at each status: its badges and what
 * needs the pilot now, every word known unless `known` is false (foldSeen). `choose`: opened or
 * folded and kept, what needs the pilot now seen at a click on the title, else what was seen before
 * (the regions' list as the mesh shown wants it, showMesh).
 */
function foldSection(name, words) {
  const key = `osxp.live.fold.${name}`;
  const button = $(`${name}-fold`);
  const badges = $(`${name}-badges`);
  let needs = [];
  // a click of this visit, or the choice kept as foldSeen cut it (draw), as kept: without
  // static/kept.js, kept for the visit
  let chosen = null;
  let lent = false; // opened for the visit alone, not kept
  let searchOn = false; // a search typed in the settings
  const kept = () => chosen ?? foldKept(keptTools?.pageKept(key));
  const isOpen = () => lent || foldOpen(kept(), needs);
  const keep = (choice) => {
    chosen = choice;
    keptTools?.pageKeep(key, JSON.stringify(choice));
  };
  const show = () => {
    const open = isOpen();
    $(`${name}-body`).classList.toggle("is-folded", !open);
    legendTools?.setChevron(button, open, words());
  };
  const choose = (open, clicked = true) => {
    lent = false;
    keep({ open, seen: clicked ? needs : (kept()?.seen ?? []) });
    show();
  };
  $(`${name}-head`).addEventListener("click", (ev) => {
    if (!button.contains(ev.target) && (ev.detail > 1 || String(window.getSelection?.() || ""))) return;
    choose(!isOpen());
  });
  show();
  return {
    show,
    choose,
    open() {
      lent = true;
      show();
    },
    searched(on) {
      if (on === searchOn) return;
      searchOn = on;
      lent = on;
      show();
    },
    draw({ badges: said, needs: now, known = true }) {
      needs = now;
      const was = kept();
      const seen = known ? foldSeen(was, now) : was;
      if (seen !== was) keep(seen);
      const drawn = JSON.stringify(said);
      if (badges.dataset.drawn !== drawn) { // the badges, OrthoStudio XP's pills (drawPill)
        badges.dataset.drawn = drawn;
        badges.replaceChildren(...said.map(({ text, kind }) => {
          const pill = document.createElement("span");
          drawPill(pill, [text, kind]);
          return pill;
        }));
      }
      show();
    },
  };
}

// --- the mesh: OrthoStudio XP's regions -------------------------------------------------------

const REGION_ORDER = ["eur", "na", "sa", "afr", "asi", "aus_pac"];
let regionsDrawn = ""; // what the list shows: drawn again only when it changes, keeping the focus
let removeArmed = null; // the region whose Delete was clicked once: a second click deletes it
let disarmTimer = null;
const ARM_S = 5; // the armed Delete goes back to « Delete » after this, or at a click elsewhere

/** A region's Delete clicked once: its button asks « Sure? » for ARM_S seconds, or until a click
 * anywhere else (it had no way back but a reload, 2026-11-19). */
function armRemove(id) {
  removeArmed = id;
  clearTimeout(disarmTimer);
  disarmTimer = setTimeout(disarmRemove, ARM_S * 1000);
  if (last) draw(last);
}

function disarmRemove() {
  clearTimeout(disarmTimer);
  if (removeArmed === null) return;
  removeArmed = null;
  if (last) draw(last);
}

function regionButton(label, onClick, { danger = false, disabled = false, title = null } = {}) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = danger ? "btn btn-danger" : "btn";
  button.textContent = label;
  button.disabled = disabled;
  if (title) { // a sign alone (↑, ↓), or a word that needs its why: said on hover and read out
    button.title = title;
    button.setAttribute("aria-label", title);
  }
  button.addEventListener("click", onClick);
  return button;
}

/** The line under the regions saying why a request was refused; none: cleared. */
function regionsError(error) {
  $("regions-error").hidden = !error;
  $("regions-error").textContent = error ? error.message : "";
}

/** A region's request, the list drawn again with the server's answer; refused, said under the
 * list. */
async function regionAct(path, method = "POST") {
  regionsError(null);
  try {
    const regions = await api(path, { method });
    if (last) draw({ ...last, regions });
    liveMap?.regionsChanged();
  } catch (error) {
    regionsError(error);
  }
}

/** A download its Stop stopped (meshstore.py Progress's phases): its row says so. A failure is
 * read from the region alone (r.failed: control.py _run_shown), never from the download. */
const downloadCancelled = (progress) => progress?.phase === "cancelled";

/** A download under way, its bar running: not done, waiting for Live's next start, failed nor
 * stopped. */
const downloadRunning = (progress) =>
  Boolean(progress) && !["done", "waiting", "failed", "cancelled"].includes(progress.phase);

/** Whether a region on the disk has every file of its list and some from a world before: its one
 * download is then an update (control.py _row: `update` all of `download`). */
export function regionUpdating(mine, r) {
  return Boolean(mine) && !r?.unread && r?.download > 0 && r.update === r.download;
}

/** Whether a region is neither queued nor downloading. */
const regionIdle = (r, progress) => !r.queued && !(downloadRunning(progress) && progress.region === r.id);

/** The regions on the disk whose Update is to click, in the regions' order: an update
 * (regionUpdating), neither queued nor downloading already. Settings' « Update all » and the
 * window's banner queue them (updateAll), which the banner offers (meshUpdateView). */
export function regionsDue(regions) {
  const ours = new Map((regions?.ours || []).map((r) => [r.id, r]));
  const rows = new Map((regions?.list || []).map((r) => [r.id, r]));
  const progress = regions?.progress;
  return REGION_ORDER.filter((id) => regionUpdating(ours.get(id), rows.get(id)) && regionIdle(rows.get(id), progress));
}

/** Whether a download puts its newer files in place, counted (meshstore.py Download.snapshot). */
const installing = (progress) => progress.phase === "installing" && progress.to_install > 0;

/** A download's progress in words: its bytes, its pace once it has one, its squares; once
 * downloaded, its newer files being put in place, square by square. */
function progressWords(progress) {
  if (installing(progress)) {
    return t("regions.installing", { done: number(progress.installed), total: number(progress.to_install) });
  }
  const pace = progress.mbs >= 0.05 ? progress.mbs : 0;
  return t(pace ? "regions.progress_pace" : "regions.progress", { done: amount(progress.done_bytes),
    total: amount(progress.total_bytes), mbs: number(pace, 1), squares_done: progress.squares_done, squares: progress.squares });
}

/** What the window's top says of a newer mesh for the regions on the disk: the regions due and how
 * much to download, with the Update that queues them (`ids`), greyed while Live runs (`off`, said
 * beside it), and why the last one stopped (r.failed); else the update downloading, its progress
 * once its size is known, then its newer files put in place, counted; else updates queued behind
 * another download; else the newer files waiting for Live's next start. Nothing where Live's
 * folder is unfit, which Settings say.
 * {text, ids, off} or null. */
export function meshUpdateView(status) {
  const regions = status.regions;
  if (!regions || status.checks?.folder_problem) return null;
  const rows = new Map((regions.list || []).map((r) => [r.id, r]));
  const ours = new Set((regions.ours || []).map((r) => r.id));
  const names = (ids) => listed(ids.map(regionName));
  const due = regionsDue(regions);
  if (due.length) {
    const size = due.reduce((sum, id) => sum + rows.get(id).update, 0);
    const ready = t("mesh_update.ready", { names: names(due), size: amount(size) });
    const failed = due.map((id) => rows.get(id).failed).find(Boolean);
    const why = failed ? ` ${t("regions.failed", { error: failed, button: t("regions.update") })}` : "";
    const off = status.state !== "idle";
    return { text: ready + why + (off ? ` ${t("mesh_update.in_flight")}` : ""), ids: due, off };
  }
  const progress = regions.progress;
  const id = downloadRunning(progress) ? progress.region : null;
  if (id && installing(progress)) { // downloaded, its newer files put in place
    const text = t("mesh_update.installing", { names: names([id]),
      done: number(progress.installed), total: number(progress.to_install) });
    return { text, ids: [], off: false };
  }
  if (id && regionUpdating(ours.has(id), rows.get(id))) {
    const text = progress.total_bytes
      ? t("mesh_update.running", { names: names([id]), progress: progressWords(progress) })
      : t("mesh_update.starting", { names: names([id]) });
    return { text, ids: [], off: false };
  }
  const queued = REGION_ORDER.filter((region) => regionUpdating(ours.has(region), rows.get(region))
    && rows.get(region).queued);
  if (queued.length) return { text: t("mesh_update.queued", { names: names(queued) }), ids: [], off: false };
  const waiting = REGION_ORDER.filter((region) => ours.has(region) && rows.get(region)?.waiting);
  return waiting.length ? { text: t("mesh_update.waiting", { names: names(waiting) }), ids: [], off: false } : null;
}

/**
 * What the regions' title says beside it, folded or open, and what needs the pilot there, a word
 * each, which opens the list by itself (foldOpen): a download running, stopped or failed
 * (r.failed), the list of regions not come or too new for this Live. Every word known once the
 * host's list came (`known`, foldSection: its regions say what they download). Its badge: how many
 * regions have squares on the disk; in the warning's colour where the list did not come or a
 * download failed.
 * {badges: [{text, kind}], needs, known}
 */
export function regionsSummary(regions) {
  const progress = regions?.progress;
  // what the pilot has to do: a list that did not come, a download, an update of the host's mesh
  const needs = [];
  if (regions?.error || regions?.too_old) needs.push("list");
  if (downloadRunning(progress)) needs.push(`download:${progress.region}`);
  else if (downloadCancelled(progress)) needs.push(`cancelled:${progress.region}`);
  const failed = (regions?.list || []).filter((r) => r.failed);
  needs.push(...failed.map((r) => `failed:${r.id}`));
  const n = (regions?.ours || []).length;
  const text = n === 0 ? t("regions.badge_none") : n === 1 ? t("regions.badge_one")
    : t("regions.badge_disk", { n: number(n) });
  const badges = [{ text, kind: regions?.error || regions?.too_old || failed.length ? "warn" : null }];
  const mine = new Set((regions?.ours || []).map((r) => r.id));
  const updates = (regions?.list || []).filter((r) => regionUpdating(mine.has(r.id), r));
  needs.push(...updates.map((r) => `update:${r.id}`));
  if (updates.length) {
    badges.push({ text: updates.length === 1 ? t("regions.badge_update")
      : t("regions.badge_updates", { n: number(updates.length) }), kind: "warn" });
  }
  const known = (regions?.list || []).some((r) => r.download !== undefined);
  return { badges, needs, known };
}

/** What a region's row shows: its name and its squares on the disk, its state, its buttons, and
 * the line under it (the download's progress, its place in the queue, or newer files waiting for
 * Live's next start, r.waiting). Plain data: the rows are drawn again only when it changes, so
 * that a button under the pointer is not replaced while it is clicked (the bytes of a download
 * change every second: they go to the line, never to the row's shape). Its download stays
 * offered while another download runs, and while Live streams (a download only adds files): the
 * click queues the region (orthostudio/live/control.py download_region). `anyQueued`: regions wait
 * in the queue, which the running download's Stop empties too. */
export function regionRow(id, mine, r, progress, running, idle, xplane, folder, anyQueued) {
  const busy = Boolean(progress) && progress.region === id;
  const name = t(`region.${id}`);
  const queued = r.queued || 0;
  let size = "";
  let state = "";
  if (mine && r.unread) { // a released Live's region, read by square at Live's next start
    size = mine.size ? amount(mine.size) : "";
    state = t("regions.unread");
  } else if (mine) {
    const sized = { n: number(mine.squares || 0), size: amount(mine.size || 0) };
    size = t(mine.squares === 1 ? "regions.on_disk_one" : "regions.on_disk", sized);
    if (r.download !== undefined && !(busy && running)) { // its line says it all then
      state = regionUpdating(mine, r) ? t("regions.update_size", { size: amount(r.update) })
        : r.download ? t(onlyBanks(r) ? "regions.to_download_banks" : "regions.to_download",
          { size: amount(r.download) })
          : r.waiting ? "" // its line says « Update ready » alone
            : t("regions.installed");
    }
  } else if (r.download) {
    size = amount(r.download);
  }
  // one download, named as the pilot sees it: Install a region not on the disk, Update one whose
  // files are all there but some older, Download what another one still lacks
  const verb = t(!mine ? "regions.install" : regionUpdating(mine, r) ? "regions.update" : "regions.download");
  const buttons = [];
  // its Delete armed: a short « Sure? » on the button, what it deletes on a line under the row
  const armed = Boolean(mine) && removeArmed === id;
  const sure = armed ? t("regions.confirm_remove", { name }) : null;
  // each Delete greyed by the rule of a deletion (Live stopped, no download running, X-Plane
  // closed: control.py _deleting), and while the region is queued, which its line's Cancel ends
  const deleteOff = !idle || running || xplane || Boolean(queued);
  const deleteWhy = queued ? t("regions.queued_delete") : null;
  // Stop: on the download under way's row, which empties the queue too; on the first queued row
  // where no download shows its own (the queue waits behind a deletion or the night grids)
  if (busy && running) {
    buttons.push({ act: "cancel", label: t("regions.cancel"), title: anyQueued ? t("regions.cancel_all") : null });
  } else {
    if (queued === 1 && !running) buttons.push({ act: "cancel", label: t("regions.cancel"), title: t("regions.cancel_queue") });
    if (r.download && !queued && !r.unread) buttons.push({ act: "download", label: verb, disabled: folder });
    if (mine) {
      buttons.push({ act: armed ? "remove" : "arm", danger: true, disabled: deleteOff, title: deleteWhy,
        label: armed ? t("regions.remove_sure") : t("regions.remove") });
    }
  }
  // the line: the download of this region while it runs, its place in the queue with the button
  // that takes it out, why its download ended short (stopped by its Stop; failed, the region's own
  // word, r.failed), or newer files waiting for Live's next start. None once it is done
  const again = verb;
  const line = busy && running ? { progress: true }
    : queued ? { text: queued === 1 ? t("regions.queued_next") : t("regions.queued", { n: number(queued) }),
      button: { act: "unqueue", label: t("regions.unqueue") } }
    : busy && downloadCancelled(progress) ? { text: t("regions.cancelled", { button: again }) }
    : r.failed ? { text: t("regions.failed", { error: r.failed, button: again }), warn: true }
    : r.waiting ? { text: t("regions.waiting") } : null;
  return { id, size, state, buttons, line, bar: busy && running, sure };
}

/** Whether soft banks are all that a region has to download. */
const onlyBanks = (r) => r.download === r.rivers_bytes;

/** Queue the downloads of these regions, in this order. */
async function downloadRegions(ids) {
  for (const id of ids) await regionAct(`regions/${id}/download`);
}

/** « Update all », and the window's banner's Update: every region due (regionsDue) queued, one
 * after the other, as its Update does. */
async function updateAll() {
  await downloadRegions(regionsDue(last?.regions));
}

function regionAction(id, act) {
  if (act === "cancel") return () => regionAct("regions/cancel");
  if (act === "unqueue") return () => regionAct(`regions/${id}/queued`, "DELETE");
  if (act === "download") return () => regionAct(`regions/${id}/download`);
  if (act === "remove") {
    return () => {
      disarmRemove();
      regionAct(`regions/${id}`, "DELETE");
    };
  }
  return () => armRemove(id); // "arm": a second click deletes
}

/** A line under a region's row with its own button, {text, button}: its place in the queue with
 * the button that takes it out. */
function regionSubLine(id, { text, button: b }) {
  const line = document.createElement("div");
  line.className = "region-sub";
  const words = document.createElement("span");
  words.textContent = text;
  const act = document.createElement("span");
  act.className = "region-actions";
  act.append(regionButton(b.label, regionAction(id, b.act), { disabled: b.disabled, title: b.title }));
  line.append(words, act);
  return line;
}

/** A newer mesh, at the top of the window (meshUpdateView): its Update shown while regions are due,
 * greyed while Live runs; the map's top measured again, as for the new version's banner, its
 * height changing with its words and its button. */
function drawMeshUpdate(status) {
  const view = meshUpdateView(status);
  $("mesh-update").hidden = !view;
  const text = view ? view.text : "";
  if ($("mesh-update-text").textContent !== text) $("mesh-update-text").textContent = text;
  $("mesh-update-btn").hidden = !view?.ids.length;
  $("mesh-update-btn").disabled = Boolean(view?.off);
  measureMapTop(); // written only when it changed
}

/** Draw the title of the regions' list and the words under it. With another mesh chosen in the form,
 * the title says that the regions serve only where it has no ground, except in the old layout. */
function drawRegionsTitle(regions) {
  const spare = !oldLayout && meshChosen() !== "live";
  folds.regions?.draw(regionsSummary(regions));
  $("regions-own").hidden = $("regions-help").hidden = spare;
  $("regions-spare").hidden = !spare;
}

/** OrthoStudio XP's regions: each with what it downloads and takes on the disk, its squares on the
 * disk, and the download under way with its bar. */
function drawRegions(status) {
  const regions = status.regions || { ours: [], list: [], progress: null };
  drawRegionsTitle(regions);
  const ours = new Map((regions.ours || []).map((r) => [r.id, r]));
  const listed = new Map((regions.list || []).map((r) => [r.id, r]));
  const ids = REGION_ORDER.filter((id) => ours.has(id) || listed.has(id));
  const progress = regions.progress;
  const running = downloadRunning(progress);
  const idle = status.state === "idle";
  $("regions-loading").hidden = listed.size > 0 || Boolean(regions.error) || Boolean(regions.too_old);
  $("regions-error").hidden = !regions.error && !regions.too_old;
  if (regions.too_old) $("regions-error").textContent = t("regions.too_old");
  else if (regions.error) $("regions-error").textContent = t("regions.error", { error: regions.error });
  const xplane = Boolean(status.checks?.xplane_running); // deleting waits for it to quit: it reads the region
  const folder = Boolean(status.checks?.folder_problem); // Live's folder unfit: nothing to download into
  const anyQueued = [...listed.values()].some((r) => r.queued);
  const rows = ids.map((id) => regionRow(id, ours.get(id), listed.get(id) || { id, installed: ours.has(id) },
    progress, running, idle, xplane, folder, anyQueued));
  // « Update all » where two regions or more are due (regionsDue): each queued as its own Update
  // would queue it (control.py download_region)
  $("regions-update-all").hidden = regionsDue(regions).length < 2 || folder;
  // where they are, folder by folder: one may sit on another disk, linked from Live's folder
  const byFolder = new Map();
  for (const r of ours.values()) {
    if (!r.folder) continue;
    if (!byFolder.has(r.folder)) byFolder.set(r.folder, []);
    byFolder.get(r.folder).push(t(`region.${r.id}`));
  }
  // the regions named only where they lie in more than one folder (one on another disk)
  const places = [...byFolder].map(([folder, names]) => (byFolder.size > 1 ? `${folder} (${names.join(", ")})` : folder));
  const shape = JSON.stringify([language(), rows, places]);
  if (shape !== regionsDrawn) {
    regionsDrawn = shape;
    $("regions-ours").replaceChildren(...rows.map((row) => {
      const li = document.createElement("li");
      li.className = "region";
      li.dataset.region = row.id;
      const head = document.createElement("div");
      head.className = "region-head";
      const label = document.createElement("span");
      label.className = "region-label"; // the name, under it its size, then its state
      const name = document.createElement("span");
      name.className = "region-name";
      name.textContent = t(`region.${row.id}`);
      const size = document.createElement("span");
      size.className = "region-size";
      size.textContent = row.size;
      const state = document.createElement("span");
      state.className = "region-state";
      state.textContent = row.state;
      label.append(name, size, state);
      const actions = document.createElement("span");
      actions.className = "region-actions";
      actions.append(...row.buttons.map((b) => {
        const button = regionButton(b.label, regionAction(row.id, b.act),
          { danger: b.danger, disabled: b.disabled, title: b.title });
        if (b.act === "remove") button.dataset.armed = ""; // its click deletes, never disarms
        return button;
      }));
      head.append(label, actions);
      li.append(head);
      if (row.sure) {
        const sure = document.createElement("p");
        sure.className = "question-help";
        sure.textContent = row.sure;
        li.append(sure);
      }
      if (row.line?.button) li.append(regionSubLine(row.id, row.line)); // its place in the queue
      else if (row.line) {
        const line = document.createElement("p");
        line.className = "question-help region-progress";
        if (row.line.progress) line.id = "region-progress";
        else line.textContent = row.line.text;
        line.classList.toggle("is-warn", Boolean(row.line.warn));
        li.append(line);
      }
      if (row.bar) {
        const bar = document.createElement("div");
        bar.className = "progress";
        const fill = document.createElement("span");
        fill.id = "region-bar";
        bar.append(fill);
        li.append(bar);
      }
      return li;
    }));
    $("regions-where").hidden = places.length === 0;
    $("regions-where").textContent = places.length ? t("regions.where", { places: places.join(" · ") }) : "";
  }
  // why the buttons are grey, by the rules of regionRow, download_region and _deleting
  const why = folder ? t("checks.folder_problem", { problem: status.checks.folder_problem })
    : ours.size && !idle ? t("regions.wait_live")
    : ours.size && xplane ? t("regions.wait_xplane") : "";
  if ($("regions-why").textContent !== why) $("regions-why").textContent = why;
  $("regions-why").hidden = !why;
  if (running && $("region-progress")) { // the download under way's progress, its end said by its row
    $("region-progress").textContent = progressWords(progress);
    if ($("region-bar")) {
      const share = installing(progress) ? progress.installed / progress.to_install
        : progress.total_bytes ? progress.done_bytes / progress.total_bytes : 0;
      $("region-bar").style.width = `${Math.round(share * 1000) / 10}%`;
    }
  }
}

/** Take a card out of the settings, or put it back. The search leaves an absent one out. */
function setAbsent(card, absent) {
  card.classList.toggle("is-absent", absent);
  card.hidden = absent;
}

/** What X-Plane's own scenery lacks on this computer (orthostudio/live/xpsquares.py
 * scenery_cover), on X-Plane's mesh alone (the map's, orthostudio/live/control.py mesh), the one
 * it matters to: some continents only, the map showing where no mesh is, or none, with what to do;
 * "" with every continent, before X-Plane is found and on another mesh. */
export function sceneryText({ cover, mesh }) {
  if (mesh !== "xplane" || !["part", "none"].includes(cover)) return "";
  return t(cover === "part" ? "mesh.scenery_part" : "mesh.scenery_none");
}

/** Under the mesh's choice, what X-Plane's scenery lacks here (sceneryText); on another tool's
 * mesh, what Live takes in its folder (drawMeshFolder). */
function drawMesh(status) {
  const text = sceneryText({ cover: status.checks?.xplane_scenery, mesh: status.mesh });
  if ($("mesh-scenery").textContent !== text) $("mesh-scenery").textContent = text;
  $("mesh-scenery").hidden = !text;
  drawMeshFolder();
}

/** The water's edge question in the words of the mesh chosen in the form, saved or not
 * (riversWords), its answers greyed where it would change nothing. */
function drawRivers(status) {
  const words = riversWords({ mesh: meshChosen(), regions: status?.regions?.list || [] });
  if (!oldLayout) Object.assign(words, words.short);
  for (const [id, text] of [["rivers-help", words.help], ["rivers-soft-note", words.soft]]) {
    if ($(id).textContent !== text) $(id).textContent = text;
  }
  $("rivers-new-mesh").hidden = !words.byRegion;
  for (const input of document.querySelectorAll('input[name="rivers_fade"]')) {
    input.disabled = !words.applies;
    input.closest(".choice").classList.toggle("is-disabled", !words.applies);
  }
}

/** The question's words on ``mesh`` (live, xplane, folder): ``help`` by the mesh; ``soft``, the Soft
 * banks note with what it downloads for the squares on the disk (each region's rivers_bytes,
 * orthostudio/live/control.py), never on X-Plane's mesh, whose help says its own; ``applies``,
 * false on another tool's mesh without a region of Live's installed; ``byRegion``, the note that
 * soft banks come with a region's download, never on X-Plane's mesh. */
export function riversWords({ mesh, regions }) {
  const own = mesh !== "xplane" && mesh !== "folder";
  const bytes = mesh === "xplane" ? 0 : regions.reduce((sum, r) => sum + (r.rivers_bytes || 0), 0);
  const applies = own || mesh === "xplane" || regions.some((r) => r.installed);
  return {
    help: t(own ? "rivers.help" : `rivers.help_${mesh}`),
    soft: bytes > 0 ? t("rivers.soft_note_download", { size: amount(bytes) }) : t("rivers.soft_note"),
    applies,
    byRegion: applies && mesh !== "xplane", // X-Plane's masks come as one flies, no region's
    short: { // for the settings by subject
      help: t(own ? "rivers.help" : `rivers.short_${mesh}`),
      soft: bytes > 0 ? t("rivers.short_soft_note_download", { size: amount(bytes) }) : t("rivers.short_soft_note"),
    },
  };
}

function draw(status) {
  last = status;
  tellFrame?.(); // its state, which the app's frame says beside Live's name (embed.js)
  drawSimbrief();
  drawState(status);
  drawFlight(status);
  drawJump(status);
  drawBuild(status);
  drawChecks(status);
  drawMemory();
  drawDisk(status);
  drawFolder(status);
  drawXplane(status);
  drawFoot(status);
  drawLogFile(status);
  drawRegions(status);
  drawMeshUpdate(status);
  drawMesh(status);
  drawRivers(status);
  liveMap?.update({ ...status, providers });
  if (status.decals) decalList = status.decals;
  if (status.roughness_steps) roughnessSteps = status.roughness_steps;
  chooseFirstSubject(status.checks.xplane);
  drawSubjects();
}

/** Settings saved outside the form (Live's screen, the mesh Live decided, another window): the
 * form shows them, its answers changed without Save kept over them. */
function follow(settings) {
  const edits = changedAnswers();
  saved = settings;
  fillSettings({ ...settings, ...edits });
}

/** The page's save of ``body`` into Live's settings: the settings as Live saved them. */
async function putSettings(body) {
  settingsSent += 1;
  try {
    return await api("settings", { method: "PUT", body });
  } finally {
    settingsSent += 1;
  }
}

// --- the imagery source ------------------------------------------------------------------------

function sourceLabel(p) {
  return p.extent ? `${countryName(p.extent)} · ${p.name}` : p.name;
}

/** The list grouped as OrthoStudio XP's Plan groups it: the whole world, the user's own, then
 * the countries' sources. */
function renderProviders(current) {
  const select = $("set-provider");
  select.replaceChildren();
  const groups = [
    ["source.group_world", providers.filter((p) => !p.extent && !p.custom)],
    ["source.group_mine", providers.filter((p) => p.custom)],
    ["source.group_country", providers.filter((p) => p.extent && !p.custom)
      .sort((a, b) => sourceLabel(a).localeCompare(sourceLabel(b), language()))],
  ];
  for (const [title, list] of groups) {
    if (!list.length) continue;
    const group = document.createElement("optgroup");
    group.label = t(title);
    for (const p of list) {
      const option = document.createElement("option");
      option.value = p.code;
      option.textContent = sourceLabel(p);
      group.append(option);
    }
    select.append(group);
  }
  if (providers.some((p) => p.code === current)) select.value = current;
  drawSource();
}

/** The source chosen on Live's screen, before Start: saved at once, the next start takes it. */
async function chooseProvider() {
  drawSource();
  $("source-error").hidden = true;
  try {
    follow(await putSettings({ provider: $("set-provider").value }));
  } catch (error) {
    $("source-error").textContent = error.message;
    $("source-error").hidden = false;
    renderProviders(saved?.provider || "BI");
  }
}

/** Under the list: what the source does not cover (its credit and licence: at the map's foot). */
function drawSource() {
  const p = providers.find((q) => q.code === $("set-provider").value);
  const notes = [];
  if (p && p.extent) notes.push(t("source.fallback", { country: countryName(p.extent) }));
  if (p && p.max_zl < SHARP_ZOOM) notes.push(t("source.low_zoom", { zl: p.max_zl }));
  $("provider-note").textContent = notes.join(" ");
  $("provider-note").hidden = !notes.length;
  sourceTest.draw();
}

// --- the settings ------------------------------------------------------------------------------

/** The zooms offered, as AutoOrtho's: below the package's, the same, one above (8192 px). */
const ZOOMS = { max_zoom: [16, [14, 15, 16, 17]], max_zoom_airports: [18, [16, 17, 18, 19]] };

/** The combinations offered, in one list: lighter, airports as the rest, the package's, sharper
 * airports, sharper everywhere; none with 14, nor 18 away from airports (16,384 px textures). */
const ZOOM_CHOICES = [
  [15, 17, "zoom.choice_light"],
  [16, 16, "zoom.choice_even"],
  [16, 18, "zoom.choice_standard"],
  [16, 19, "zoom.choice_airports"],
  [17, 19, "zoom.choice_sharpest"],
];

/** The zooms chosen in the list: [away from airports, around them]. */
function zoomsChosen() {
  const [zoom, airports] = ($("set-zooms").value || "16/18").split("/").map(Number);
  return [zoom, airports];
}

/** The list of combinations, ``current`` chosen. */
function renderZooms(current) {
  const select = $("set-zooms");
  const value = current || select.value || "16/18";
  select.replaceChildren(...ZOOM_CHOICES.map(([zoom, airports, key]) => {
    const option = document.createElement("option");
    option.value = `${zoom}/${airports}`;
    option.textContent = t(key);
    return option;
  }));
  select.value = value;
  drawZooms();
}

/** The list locked while Live runs, as the photos; in its hover, what each combination does and
 * when a new one takes effect. */
function drawZooms() {
  const idle = !last || last.state === "idle";
  const select = $("set-zooms");
  select.disabled = !idle;
  select.title = [t("zoom.choices_help"), idle ? t("zoom.change") : t("zoom.running")].join("\n");
}

/* The two zooms chosen apart, before the one list (2026-10-12), kept in case they come back:
const zoomSelect = (name) => $(name === "max_zoom" ? "set-max-zoom" : "set-max-zoom-airports");

/** The zooms beside the photos, on Live's screen: their choices short (ZL16), on one line with the
 * photos (the user, 2026-10-09), what each does in their hover (drawZooms). * /
function renderZooms() {
  for (const [name, [, zooms]] of Object.entries(ZOOMS)) {
    const select = zoomSelect(name);
    const current = select.value;
    select.replaceChildren(...zooms.map((zl) => {
      const option = document.createElement("option");
      option.value = String(zl);
      option.textContent = `ZL${zl}`;
      return option;
    }));
    if (current) select.value = current;
  }
  drawZooms();
}

/** The zooms locked while Live runs, as the photos; in their hover, where each applies, what the
 * chosen one does, and when a new one takes effect. * /
function drawZooms() {
  const idle = !last || last.state === "idle";
  for (const [name, [mesh]] of Object.entries(ZOOMS)) {
    const select = zoomSelect(name);
    const zl = Number(select.value);
    let choice = t("zoom.same", { zl });
    if (zl < mesh) choice = t("zoom.lower", { zl, times: 4 ** (mesh - zl) });
    else if (zl > mesh) choice = t("zoom.higher", { zl });
    select.disabled = !idle;
    select.title = [
      name === "max_zoom" ? t("zoom.max_help") : t("zoom.airports_help"),
      choice,
      idle ? t("zoom.change") : t("zoom.running"),
    ].join("\n");
  }
}
*/

/** A zoom chosen on Live's screen, before Start, as the photos: saved at once, the next start lays
 * the textures out for it. */
async function chooseZoom() {
  drawMemory();
  drawZooms();
  $("source-error").hidden = true;
  $("zoom-disk").hidden = true;
  const disk = saved?.disk_gb;
  try {
    follow(await putSettings({ max_zoom: zoomsChosen()[0], max_zoom_airports: zoomsChosen()[1] }));
    // a space under the floor of these zooms, raised by Live as it saved them: said here
    if (disk !== undefined && saved.disk_gb > disk) {
      $("zoom-disk").textContent = t("zoom.disk", { gb: number(saved.disk_gb) });
      $("zoom-disk").hidden = false;
    }
  } catch (error) {
    $("source-error").textContent = error.message;
    $("source-error").hidden = false;
    if (saved) renderZooms(`${saved.max_zoom}/${saved.max_zoom_airports}`);
    drawMemory();
    drawZooms();
  }
}

/** Whether zooms above the package's (8192 px textures) are chosen on a computer with less memory
 * than they need (the checks' `machine`): the checks and the zoom settings say so. */
export function shortOfMemory(machine, maxZoom, maxZoomAirports) {
  if (!machine) return false;
  const sharp = maxZoom > ZOOMS.max_zoom[0] || maxZoomAirports > ZOOMS.max_zoom_airports[0];
  return sharp && machine.ram_gb < machine.sharp_ram_gb;
}

/** Under the zooms, as they are chosen: ZL17 or ZL19 on a computer short of memory for them. */
function drawMemory() {
  const m = last?.checks?.machine;
  const note = $("zoom-memory");
  const short = shortOfMemory(m, ...zoomsChosen());
  note.hidden = !short;
  if (short) note.textContent = t("zoom.memory", { ram: m.ram_gb, need: m.sharp_ram_gb });
  drawQuality();
}

/** Under the zooms too: X-Plane's texture quality below Maximum (Live builds the zoom chosen
 *  whatever it is). At High X-Plane shows each texture one size smaller, measured 2026-11-13: the
 *  note says which ZL; below High it was not measured, so the note gives no number. */
function drawQuality() {
  const q = last?.checks?.xplane_quality;
  const note = $("zoom-quality");
  const below = Number.isInteger(q) && q < 4;
  note.hidden = !below;
  if (!below) return;
  const zoom = zoomsChosen()[0];
  note.textContent = t(q === 3 ? "zoom.quality_high" : "zoom.quality_low", { zl: zoom - 1, zoom });
}

// ---------------------------------------------------------------- the season

/** The flight's season: the one the stream builds in, else what the next start takes. */
function seasonText(running, settings) {
  const season = running?.season || settings?.season || "auto";
  return season === "auto" ? t("state.season_auto") : t(`season.${season}`);
}

let seasonLooks = null; // each season's colours as the sliders hold them, saved with the form
let seasonEdited = "autumn"; // the season whose sliders are shown
let seasonPlace = 0; // which of the places Live keeps the preview shows (GET look/sample)
let seasonPhoto = null; // its image, once loaded; false: Live keeps no photo yet
let seasonFrame = 0;

/** The season answers of the settings: the switch, the season chosen without it, the sliders. */
function fillSeason(settings) {
  const auto = (settings.season || "auto") === "auto";
  $("set-season-auto").checked = auto;
  $("set-season").value = auto ? "summer" : settings.season; // greyed while the date decides
  seasonLooks = structuredClone(settings.seasons || DEFAULT_LOOKS);
  if (!auto) seasonEdited = settings.season;
  drawSeason();
}

function seasonChosen() {
  return $("set-season-auto").checked ? "auto" : $("set-season").value;
}

/** The sliders of the season shown, and its preview. */
function drawSeason() {
  $("set-season").disabled = $("set-season-auto").checked;
  for (const tab of $("season-tabs").querySelectorAll(".tab")) {
    tab.setAttribute("aria-selected", String(tab.dataset.season === seasonEdited));
  }
  const box = $("season-sliders");
  box.replaceChildren();
  const look = seasonLooks?.[seasonEdited] || DEFAULT_LOOKS[seasonEdited];
  for (const [key, min, max] of LOOK_VALUES) {
    const id = `season-${key}`;
    const slider = document.createElement("input");
    Object.assign(slider, { type: "range", id, min: String(min), max: String(max), step: "0.01" });
    slider.value = String(look[key] ?? 0);
    const shown = document.createElement("output");
    shown.className = "colour-value";
    shown.htmlFor = id;
    const show = () => {
      const v = Math.round(Number(slider.value) * 100);
      shown.textContent = `${v > 0 ? "+" : ""}${v} %`;
    };
    show();
    slider.addEventListener("input", () => {
      seasonLooks[seasonEdited] = { ...seasonLooks[seasonEdited], [key]: Number(slider.value) };
      show();
      paintSeason(true);
    });
    const label = document.createElement("label");
    label.className = "sub-question-title";
    label.htmlFor = id;
    label.textContent = t(`season.v_${key}`);
    label.title = t(`season.v_${key}_help`);
    const row = document.createElement("div");
    row.className = "colour-row";
    row.append(label, slider, shown);
    box.append(row);
  }
  $("season-after-label").textContent = t(`season.${seasonEdited}`);
  paintSeason();
}

/** The preview: a photo Live keeps, as delivered and in the season shown; at the next frame while
 * a slider moves (``soon``), at once otherwise: a hidden page has no frames to wait for. */
function paintSeason(soon = false) {
  if (seasonPhoto === null) {
    loadSeasonPhoto();
    return;
  }
  const quiet = seasonPhoto === false;
  $("season-preview").hidden = quiet;
  $("season-place").hidden = quiet;
  $("season-preview-note").textContent = t(quiet ? "season.preview_none" : "season.preview_note");
  if (exampleShown()) {
    $("season-place").hidden = true; // there is no other place to show
    $("season-preview-note").textContent = t("season.preview_example");
  }
  if (quiet || seasonPhoto === undefined) return; // none, or on its way
  cancelAnimationFrame(seasonFrame);
  const paint = () => {
    const side = $("season-before").width;
    for (const [id, look] of [["season-before", null], ["season-after", seasonLooks?.[seasonEdited]]]) {
      const ctx = $(id).getContext("2d", { willReadFrequently: true });
      ctx.drawImage(seasonPhoto, 0, 0, side, side);
      if (look) ctx.putImageData(lookImageData(ctx.getImageData(0, 0, side, side), look), 0, 0);
    }
  };
  if (soon) seasonFrame = requestAnimationFrame(paint);
  else paint();
}

let seasonExample = null; // the example photo, once loaded
const exampleShown = () => Boolean(seasonExample) && seasonPhoto === seasonExample;

/** Show an example photo while Live keeps none, except in the old layout. */
function showSeasonExample() {
  if (oldLayout) {
    if (!seasonExample || (seasonPhoto && !exampleShown())) return; // leave a photo that Live keeps
    seasonPhoto = false;
    paintSeason();
  } else if (seasonPhoto === false) {
    const image = new Image();
    image.addEventListener("load", () => {
      if (oldLayout || seasonPhoto !== false) return; // a photo came, or the layout changed
      seasonExample = seasonPhoto = image;
      paintSeason();
    });
    image.src = "static/images/ground-example.jpg";
  }
}

/** Ask for a photo again if the example is shown and Live keeps some now. */
function replaceSeasonExample() {
  if (exampleShown() && last?.checks.imagery_bytes) loadSeasonPhoto();
}

function loadSeasonPhoto() {
  const image = new Image();
  seasonPhoto = undefined; // on its way
  image.addEventListener("load", () => {
    seasonPhoto = image;
    paintSeason();
  });
  image.addEventListener("error", () => {
    seasonPhoto = false;
    paintSeason();
    showSeasonExample();
  });
  image.src = `api/live/look/sample?index=${seasonPlace}`;
}

function bindSeason() {
  $("set-season-auto").addEventListener("change", drawSeason);
  $("set-season").addEventListener("change", () => {
    seasonEdited = $("set-season").value;
    drawSeason();
  });
  $("season-tabs").addEventListener("click", (event) => {
    const tab = event.target.closest(".tab");
    if (!tab) return;
    seasonEdited = tab.dataset.season;
    drawSeason();
  });
  $("season-default").addEventListener("click", () => {
    seasonLooks[seasonEdited] = { ...DEFAULT_LOOKS[seasonEdited] };
    drawSeason();
  });
  $("season-place").addEventListener("click", () => {
    seasonPlace += 1;
    loadSeasonPhoto();
  });
}

const LIVE_DECAL = "maquify_2_green_key.dcl"; // orthostudio.live.settings.LIVE_DECAL
let decalList = []; // OrthoStudio XP's decals, from the status (orthostudio.decals.DECALS)
let decalsDrawn = "";

/** The decals the select offers (the status's list, OrthoStudio XP's), none first, then chosen. */
function fillDecal(decals, chosen) {
  const select = $("set-decal");
  const shape = JSON.stringify([language(), decals]);
  if (shape !== decalsDrawn) {
    decalsDrawn = shape;
    select.replaceChildren();
    const none = document.createElement("option");
    none.value = "";
    none.textContent = t("decal.none");
    select.append(none);
    for (const file of decals) {
      const option = document.createElement("option");
      option.value = file;
      const name = file.replace(/\.dcl$/, "");
      option.textContent = file === LIVE_DECAL ? t("decal.default", { name }) : name;
      select.append(option);
    }
  }
  select.value = chosen ?? LIVE_DECAL;
}

let roughnessSteps = []; // the values offered, from the status (orthostudio.textures.ter.ROUGHNESS_STEPS)
let roughnessDrawn = "";

/** The ground's roughness the select offers, in the window's language: X-Plane's own first, the
 * default, then up to the most matte. */
function fillRoughness(steps, chosen) {
  const select = $("set-roughness");
  const shape = JSON.stringify([language(), steps]);
  if (shape !== roughnessDrawn) {
    roughnessDrawn = shape;
    select.replaceChildren(...steps.map((step, i) => {
      const option = document.createElement("option");
      option.value = String(step);
      const value = number(step, 1);
      option.textContent = i === 0 ? `${value} · ${t("settings.recommended")}`
        : i === steps.length - 1 ? t("roughness.matte", { value }) : value;
      return option;
    }));
  }
  select.value = String(chosen ?? steps[0]);
}

function fillSettings(settings) {
  renderZooms(`${settings.max_zoom}/${settings.max_zoom_airports}`);
  fillDecal(decalList, settings.decal);
  fillRoughness(roughnessSteps, settings.ground_roughness);
  $("set-disk").value = String(settings.disk_gb);
  $("set-folder").value = settings.folder || "";
  $("set-simbrief").value = settings.simbrief_user || "";
  for (const input of document.querySelectorAll('input[name="app_home"]')) {
    input.checked = input.value === (settings.app_home || "ask");
  }
  $("set-auto-start-live").checked = Boolean(settings.auto_start_live);
  drawAutoStartLive();
  for (const input of document.querySelectorAll('input[name="overlays"]')) {
    input.checked = input.value === (settings.overlays || "auto");
  }
  for (const input of document.querySelectorAll('input[name="own_tiles"]')) {
    input.checked = input.value === (settings.own_tiles || "first");
  }
  const mesh = settings.mesh || "live";
  for (const input of document.querySelectorAll('input[name="mesh"]')) {
    input.checked = input.value === mesh;
  }
  $("set-mesh-folder").value = settings.mesh_folder || "";
  meshChanged();
  drawMeshUsed();
  for (const input of document.querySelectorAll('input[name="night"]')) {
    input.checked = input.value === nightChoice(settings);
  }
  for (const input of document.querySelectorAll('input[name="rivers_fade"]')) {
    input.checked = input.value === (settings.rivers_fade ? "soft" : "even");
  }
  drawSimbrief();
  drawMemory();
  drawZooms();
  fillSeason(settings);
  if (providers.length) renderProviders(settings.provider);
  drawSubjects();
}

/** The regions' list as the mesh shown wants it, open on Live's, folded on X-Plane's, each time
 * that mesh changes: a click on it, the page opening, Undo, a save elsewhere; else as the pilot left
 * it. What needs the pilot there and was not seen (foldOpen) still opens it. */
function showMesh(mesh) {
  if (mesh === meshShown) return;
  meshShown = mesh;
  folds.regions?.choose(mesh === "live", false);
}

/** The folder of another tool's mesh, its row shown while that mesh is the one chosen in the
 * form; what Live takes there under it, as the checks last said (orthostudio/live/control.py
 * _chosen_said), for the folder saved only: one typed and not saved yet is not read. */
function drawMeshFolder() {
  const chosen = meshChosen() === "folder";
  $("mesh-folder-row").hidden = !chosen;
  const said = last?.checks?.chosen_mesh;
  const same = said && said.folder === $("set-mesh-folder").value.trim();
  const text = chosen && same ? chosenText(said) : "";
  const warn = Boolean(said?.unused);
  if ($("mesh-folder-said").textContent !== text) $("mesh-folder-said").textContent = text;
  $("mesh-folder-said").classList.toggle("is-warn", warn);
  $("mesh-folder-said").hidden = !text;
}

/** Another tool's mesh chosen, in words, by the engine's case (orthostudio/live/scenery.py
 * chosen_unused): not there, no mesh Live can use, or its squares and where its roads come from. */
export function chosenText(said) {
  if (said.unused === "gone") return t("mesh.folder_gone");
  if (said.unused === "no_mesh") return t("mesh.folder_no_mesh");
  const roads = said.overlays.length ? t("mesh.folder_roads", { names: said.overlays.join(", ") }) : t("mesh.folder_no_roads");
  const squares = t(said.squares === 1 ? "mesh.folder_squares_one" : "mesh.folder_squares", { count: said.squares });
  return `${squares} ${roads}`;
}

/** The "Night lights" answer of settings saved: off, or how bright. */
function nightChoice(settings) {
  return settings?.night === false ? "off" : (settings?.night_light || "normal");
}

/** The mesh chosen in the form, else as saved. */
function meshChosen() {
  return document.querySelector('input[name="mesh"]:checked')?.value || saved?.mesh || "live";
}

/** Mark the mesh saved, whatever the form shows. The old layout has no mark. */
function drawMeshUsed() {
  for (const input of document.querySelectorAll('input[name="mesh"]')) {
    input.closest(".choice").querySelector(".is-used").hidden = oldLayout || input.value !== saved?.mesh;
  }
}

/** What follows the mesh chosen in the form, before it is saved: its regions' fold, another tool's
 * folder, the water's edge question, the title of the regions. */
function meshChanged() {
  showMesh(meshChosen());
  drawMeshFolder();
  drawRivers(last);
  if (last) drawRegionsTitle(last.regions);
}

/** What the app opens at its start, as chosen in the form, else as saved. */
function homeChosen() {
  return document.querySelector('input[name="app_home"]:checked')?.value || saved?.app_home || "ask";
}

/** "Auto-start Live", shown while Live is the one chosen to open at the app's start. */
function drawAutoStartLive() {
  $("auto-start-live-row").hidden = homeChosen() !== "live";
}

/** The "Night lights" answer the form holds. */
function nightChosen() {
  return document.querySelector('input[name="night"]:checked')?.value || nightChoice(saved);
}

/** The answers the form holds, as Save sends them. The source and its zooms are not among them:
 * Live's screen saves them as soon as they are chosen. */
function formSettings() {
  return {
    disk_gb: Number($("set-disk").value),
    folder: $("set-folder").value.trim(),
    simbrief_user: $("set-simbrief").value.trim(),
    app_home: homeChosen(),
    auto_start_live: $("set-auto-start-live").checked,
    overlays: document.querySelector('input[name="overlays"]:checked')?.value || saved?.overlays || "auto",
    own_tiles: document.querySelector('input[name="own_tiles"]:checked')?.value || saved?.own_tiles || "first",
    mesh: meshChosen(),
    mesh_folder: $("set-mesh-folder").value.trim(),
    night: nightChosen() !== "off",
    night_light: nightChosen() === "off" ? (saved?.night_light || "normal") : nightChosen(),
    rivers_fade: (document.querySelector('input[name="rivers_fade"]:checked')?.value
      || (saved?.rivers_fade ? "soft" : "even")) === "soft",
    decal: $("set-decal").options.length ? $("set-decal").value : (saved?.decal ?? LIVE_DECAL),
    ground_roughness: $("set-roughness").options.length ? Number($("set-roughness").value)
      : (saved?.ground_roughness ?? roughnessSteps[0]),
    season: seasonChosen(),
    seasons: seasonLooks || saved?.seasons,
  };
}

/** The form's answers changed without Save: those that differ from the settings saved. */
function changedAnswers() {
  if (!saved) return {};
  // the seasons' sliders are an object: compared as written
  const text = (value) => (typeof value === "object" ? JSON.stringify(value) : String(value ?? ""));
  const answers = formSettings();
  const edits = Object.fromEntries(
    Object.entries(answers).filter(([key, value]) => text(value) !== text(saved[key])),
  );
  if ("night" in edits || "night_light" in edits) { // the night lights: one answer, two settings
    Object.assign(edits, { night: answers.night, night_light: answers.night_light });
  }
  return edits;
}

/** Whether an answer was changed without Save. */
function settingsChanged() {
  if (!saved) return false;
  return $("set-xplane").value.trim() !== namedXplane || checkUpdatesChanged() || Object.keys(changedAnswers()).length > 0;
}

/** Whether these settings fade the banks with the masks of Live's regions. X-Plane's mesh has its
 * own, downloaded in flight. */
export const regionBanks = (settings) => Boolean(settings?.rivers_fade) && settings.mesh !== "xplane";

/** Return the regions on the disk whose soft banks are missing, the size of their whole download,
 * and whether it holds more than the soft banks. */
export function banksMissing(regions) {
  const due = (regions?.list || []).filter((r) => r.rivers_bytes > 0 && regionIdle(r, regions.progress));
  return {
    ids: due.map((r) => r.id),
    size: due.reduce((sum, r) => sum + r.download, 0),
    more: !due.every(onlyBanks),
  };
}

let banksLater = false; // « Not now » answered, which holds until soft banks are chosen again

/** Offer to download the soft banks the regions on the disk are missing. */
async function offerBanks() {
  await askRegions(); // what a download takes follows the settings just saved
  const { ids, size, more } = banksMissing(last?.regions);
  if (!size || last.checks.folder_problem) return;
  const answer = await ask($("banks-missing"), () => {
    $("banks-missing-text").textContent = t(more ? "banks.text_more" : "banks.text",
      { size: amount(size), names: listed(ids.map(regionName)) });
  });
  banksLater = answer !== "download";
  if (banksLater) return;
  showScreen("settings", "regions"); // where the download shows
  await downloadRegions(ids);
}

async function saveSettings(event) {
  event.preventDefault();
  const body = formSettings();
  $("settings-error").hidden = true;
  $("settings-status").textContent = "";
  try {
    const before = saved;
    await saveXplaneFolder();
    await saveCheckUpdates();
    saved = await putSettings(body);
    fillSettings(saved);
    tellFrame?.(); // take the dot off the tab
    $("settings-status").textContent = t("settings.saved");
    // under the floor of the zooms chosen: Live raised it, and says so beside the field
    $("disk-raised").hidden = !(saved.disk_gb > body.disk_gb);
    if (saved.disk_gb > body.disk_gb) {
      $("disk-raised").textContent = t("disk.raised", { gb: number(saved.disk_gb) });
      // say it beside Save too when the field is in a subject not shown
      if ($("disk-raised").closest(".subject")?.hidden) $("settings-status").textContent += ` ${$("disk-raised").textContent}`;
    }
    if (saved.simbrief_user !== before?.simbrief_user) suggestDeparture({ fresh: true, now: true }); // their plan
    if (!regionBanks(before)) banksLater = false;
    if (regionBanks(saved) && !banksLater) offerBanks();
  } catch (error) {
    $("settings-error").hidden = false;
    $("settings-error").textContent = error.message;
  }
}

async function chooseFolder(field, prompt, now) {
  const start = field.value.trim() || now || null;
  try {
    const got = await api("choose-folder", { method: "POST", body: { prompt, start } });
    if (got.path) field.value = got.path;
    return got.path;
  } catch (error) {
    $("settings-error").hidden = false;
    $("settings-error").textContent = error.message;
    return null;
  }
}

// --- delete ------------------------------------------------------------------------------------

function openDelete() {
  const c = last.checks;
  $("delete-textures-name").textContent = t("delete.textures_name", { gb: gb(c.textures_bytes) });
  $("delete-imagery-name").textContent = t("delete.imagery_name", { gb: gb(c.imagery_bytes) });
  // X-Plane reads the textures: they stay while it runs
  $("delete-textures").disabled = c.xplane_running;
  $("delete-textures").checked = !c.xplane_running;
  $("delete-textures").closest(".choice").title = c.xplane_running ? t("delete.xplane_running") : "";
  $("delete-imagery").checked = true;
  $("delete-dialog").showModal();
}

async function deleteClosed() {
  if ($("delete-dialog").returnValue !== "delete") return;
  const textures = $("delete-textures").checked && !$("delete-textures").disabled;
  const imagery = $("delete-imagery").checked;
  if (!textures && !imagery) return;
  await act("delete", { textures, imagery });
  // the map without them at once, not at the next change of tab (the user, 2026-11-01)
  liveMap?.builtChanged();
}

// --- the log -----------------------------------------------------------------------------------

async function readLog() {
  const got = await api(`log?after=${logSeq}`);
  if (!got.lines.length) return;
  const pre = $("log");
  const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 20;
  pre.append(document.createTextNode(`${got.lines.map((l) => l.text).join("\n")}\n`));
  logSeq = got.seq;
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

// --- the loop and the buttons ------------------------------------------------------------------

/**
 * Whether a click lands on a field's title: a label naming a field outside it. OrthoStudio XP's own
 * (app.js isTitleClick): a label hands its clicks to its field, so a double click on a title to
 * copy it put the caret in the field. A title is text, and such a click is left to the text. A
 * label around its own box (a choice, a switch) is that box's target, and keeps it.
 */
export function isTitleClick(target) {
  const label = target?.closest?.("label");
  const control = label?.control;
  return Boolean(control) && !label.contains(control);
}

async function poll() {
  try {
    const sent = settingsSent;
    const status = await api("status");
    if (status.api !== API_LEVEL) throw new Error(`API ${status.api}, the page reads ${API_LEVEL}`);
    draw(status);
    if (status.auto_start_live && !autoStartLiveAnswered) autoStartLive(status);
    // the settings as saved now, unless a save of the page's went out or answered meanwhile: its
    // answer is newer
    if (sent === settingsSent && JSON.stringify(status.settings) !== JSON.stringify(saved)) {
      follow(status.settings);
    }
    if (status.log_seq > logSeq) await readLog();
  } catch (error) {
    $("state-error").hidden = false;
    $("state-error").textContent = t("error.api", { error: error.message });
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

/**
 * A question in one of the page's modal <dialog>s, whose form closes it with the value of the
 * button clicked: that value, or "" when closed with Escape, nothing done then; one at a time ("" while
 * one is open). ``fill`` writes its words first. The one way of the quit's, the build's and the
 * regions' questions.
 */
function ask(dialog, fill) {
  if (dialog.open) return Promise.resolve("");
  fill?.();
  dialog.returnValue = "";
  dialog.onkeydown = (ev) => {
    if (ev.key !== "Escape") return;
    ev.preventDefault();
    dialog.close();
  };
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true });
    dialog.showModal();
  });
}

/** Lines into a dialog's text, a paragraph each. */
function paragraphs(box, lines) {
  box.replaceChildren(...lines.map((line) => {
    const p = document.createElement("p");
    p.textContent = line;
    return p;
  }));
}

/** OrthoStudio XP's question before quitting (app.js confirmQuit), with Live's lines. */
async function confirmQuit(lines) {
  return (await ask($("quit-confirm"), () => paragraphs($("quit-confirm-text"), lines))) === "quit";
}

/** "Quit", as OrthoStudio XP's: asks, saying what a stream is worth, then Live goes, at once when
 * nothing streams, else once the stream is out and X-Plane has let go of the pack. Cmd+Q asks
 * elsewhere: in the app's frame (frame.py may_quit), or, with two windows (OSXP_FRAME=0), in a box
 * of the system's (web.py app_may_quit). */
async function quitLive() {
  let status = last;
  try {
    status = await api("status");
  } catch (_e) {
    // Live may be going already: the question stays the same
  }
  const running = Boolean(status && status.state !== "idle");
  const lines = [t("quit.text")];
  if (running) lines.push(t("quit.streaming"));
  if (status?.checks?.downloading) lines.push(t("quit.downloading")); // stopped too (control.close)
  if (running && status.checks?.xplane_running) lines.push(t("quit.xplane"));
  if (!(await confirmQuit(lines))) return;
  await act("close");
}

/**
 * Whether to go on while OrthoStudio XP builds (GET /api/live/osxp-build, a second at most): a
 * build uses a lot of processor time and may slow X-Plane and Live down. Asked in the page's modal
 * <dialog> before a start or a departure prepared; never refused, the pilot may fly all the same.
 */
async function askedWhileBuilding() {
  let building = false;
  try {
    building = Boolean((await api("osxp-build"))?.building);
  } catch (_e) {
    building = false; // no answer: nothing worth asking about
  }
  if (!building) return true;
  return (await ask($("build-running"))) === "go";
}

let autoStartLiveAnswered = false; // the app's start answered, by this page (autoStartLive)

/** Auto-start Live once per run, as Start does (which asks first in the rare case a build is
 * already running). */
async function autoStartLive(status) {
  autoStartLiveAnswered = true;
  const go = status.state === "idle" && !blocking(status.checks) && await askedWhileBuilding();
  await act("auto-start-live", { start: go });
}

/** Return what the buttons depend on. A refusal no longer holds once it changes. */
function situation({ state, checks, stream }) {
  return `${state} ${checks.xplane_running} ${Boolean(stream?.aircraft)} ${stream?.streamer?.standby?.state}`;
}

async function act(path, body) {
  let text = "";
  refusal = null;
  try {
    await api(path, { method: "POST", body });
  } catch (error) {
    text = error.message;
    if (shownScreen !== "live") toast(text); // the settings have no line for it
  }
  try {
    const status = await api("status");
    if (text) refusal = { text, when: situation(status) };
    draw(status);
  } catch (_e) {
    // the loop says it
  }
}

// --- a departure prepared before X-Plane loads it ------------------------------------------------

let departurePlan = null; // the SimBrief plan the box was filled from: {icao, plan, briefing, coordinates}
let departureOffer = null; // a newer plan, offered to load ("Flight plan updated")
let departureAskedAt = 0;
const DEPARTURE_AGAIN_MS = 30_000; // asked again at most this often, the window back in front...
const DEPARTURE_EVERY_MS = 120_000; // ... and this often while it is shown

/**
 * What the "Preload" box shows of the pilot's SimBrief plans, from the plan it was filled from
 * (`shown`), the last one SimBrief gave (`got`: {icao, plan, briefing, coordinates}, or {}) and the
 * code in the box (`typed`): `fill`, the code to put in the box (the first plan, into an empty
 * box); `shown`, the plan the box now comes from; `offer`, a plan to offer instead, never put in
 * the box unasked (the pilot may have typed another departure): one of another briefing than the
 * box's.
 */
export function departureView(shown, got, typed) {
  const plan = got && got.icao ? got : null;
  const box = (typed || "").trim();
  if (plan && !shown && !box) return { fill: plan.icao, shown: plan, offer: null };
  const offer = plan && (!shown || plan.briefing !== shown.briefing) ? plan : null;
  return { fill: null, shown, offer };
}

/** The box's plan named under it while the box holds its departure; a newer plan offered. */
function drawDeparture() {
  const box = $("departure").value.trim().toUpperCase();
  const named = departurePlan && box === departurePlan.icao.toUpperCase();
  $("departure-plan").hidden = !named;
  $("departure-plan-text").textContent = named ? t("departure.from_plan", { plan: departurePlan.plan }) : "";
  $("departure-update").hidden = !departureOffer;
  $("departure-update-text").textContent = !departureOffer
    ? ""
    : departurePlan
      ? t("departure.updated", { plan: departureOffer.plan })
      : t("departure.last", { plan: departureOffer.plan });
}

/**
 * The pilot's last SimBrief plan: its departure put in the box while the box is empty, a newer plan
 * offered once the box holds one. `fresh`: asked again, at most every DEPARTURE_AGAIN_MS unless
 * `now` (a new SimBrief name, the plan line's button), the pilot perhaps back from simbrief.com
 * with a new plan. What SimBrief gave, or null when Live did not answer.
 */
async function suggestDeparture({ fresh = false, now = false } = {}) {
  if (fresh && !now && Date.now() - departureAskedAt < DEPARTURE_AGAIN_MS) return null;
  departureAskedAt = Date.now();
  let got = null;
  try {
    got = await api(now ? "departure?fresh=true&now=true" : fresh ? "departure?fresh=true" : "departure");
    const view = departureView(departurePlan, got, $("departure").value);
    departurePlan = view.shown;
    departureOffer = view.offer;
    if (view.fill) {
      $("departure").value = view.fill;
      liveMap?.openAt(departurePlan.coordinates); // a map not loaded yet opens there by itself (startMap)
    }
  } catch (_e) {
    // no suggestion: the box stays as it is
  }
  drawDeparture();
  return got;
}

/** The plan line's button: SimBrief asked at once, the arrow turning meanwhile; a newer plan shows
 * in the yellow notice, else a word says that none came (the user asked, 2026-10-03). */
async function checkDeparture() {
  const button = $("departure-check");
  if (button.classList.contains("is-busy")) return;
  button.classList.add("is-busy");
  let got = null;
  try {
    got = await suggestDeparture({ fresh: true, now: true });
  } finally {
    button.classList.remove("is-busy");
  }
  if (!got?.icao) toast(t("departure.no_plan"));
  else if (!departureOffer) toast(t("departure.no_newer"));
}

/** The newer plan taken: its departure in the box, named under it, its route on the map. */
function loadDeparture() {
  if (!departureOffer) return;
  departurePlan = departureOffer;
  departureOffer = null;
  $("departure").value = departurePlan.icao;
  $("departure-error").hidden = true;
  drawDeparture();
  showSimbriefRoute(); // as the map's own button: the plan just taken, seen where it goes
}

async function prepareDeparture() {
  if (!(await askedWhileBuilding())) return;
  const departure = $("departure").value.trim();
  $("departure-error").hidden = true;
  try {
    const prepared = await api("prepare", { method: "POST", body: { departure } });
    liveMap?.showDeparture(prepared.at); // the map on it: the pilot sees where Live builds
  } catch (error) {
    $("departure-error").hidden = false;
    $("departure-error").textContent =
      error.status === 404
        ? t(departure ? "departure.unknown" : "departure.empty", { code: departure })
        : error.status === 409
          ? t("departure.busy")
          : error.message;
  }
  try {
    draw(await api("status"));
  } catch (_e) {
    // the loop says it
  }
}

async function showSimbriefRoute() {
  $("map-error").hidden = true;
  try {
    const route = await api("map/route", { method: "POST" });
    liveMap?.showRoute(route.points);
  } catch (error) {
    $("map-error").hidden = false;
    $("map-error").textContent = error.status === 409
      ? t("map.route_no_name") // no SimBrief name in Live's settings
      : t("map.route_error", { error: error.message });
  }
}

async function startMap() {
  if (typeof L === "undefined") return; // Leaflet did not load: the rest of the page works
  // what the page keeps from one visit to the next (static/kept.js); without it, the map still
  // shows, its bar too
  await loadShared();
  mapSizeTools?.bindMapSize();
  try {
    // loaded here, not with the page: the map's modules read OrthoStudio XP's own (static/geo.js)
    const { createLiveMap } = await import("./livemap.js");
    liveMap = createLiveMap($("live-map"), {
      api, info: $("map-info"), legend: $("map-legend"), onOther: toggleFront,
    });
  } catch (_e) {
    liveMap = null;
    return;
  }
  liveMap.openAt(departurePlan?.coordinates); // the box filled before the map came
  $("map-follow").addEventListener("change", (event) => liveMap.setFollow(event.target.checked));
  // the bar over the map: shown unless hidden once, kept by the page's server (static/kept.js)
  const details = keptTools?.pageKept(MAP_DETAILS_KEY) !== "0";
  $("map-details").checked = details;
  liveMap.setDetails(details);
  $("map-details").addEventListener("change", (event) => {
    liveMap.setDetails(event.target.checked);
    keptTools?.pageKeep(MAP_DETAILS_KEY, event.target.checked ? "1" : "0");
  });
  $("live-map").addEventListener("live-map-follow", (event) => {
    $("map-follow").checked = event.detail;
  });
  $("map-route").addEventListener("click", showSimbriefRoute);
}

// --- the window's keys and the settings' search, as OrthoStudio XP's ---------------------------

/**
 * `then` once this page is known to be in Live's own window, never in a browser's tab: pywebview
 * writes `window.pywebview` into the page it opens and announces it with `pywebviewready`, not
 * always before the page starts (as OrthoStudio XP's app.js whenInOwnWindow).
 */
function whenInOwnWindow(then) {
  if (window.pywebview) then();
  else window.addEventListener("pywebviewready", then, { once: true });
}

let toastTimer = 0;

/** A word for a moment, as OrthoStudio XP's: the text size just chosen. */
function toast(message) {
  const el = $("toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 4000);
}

let osxpWords = null; // OrthoStudio XP's words (static/i18n.js), which its find bar and zoom speak
let updateBanner = null; // the new version's banner (static/update.js), once loaded
let versionTools = null; // the version beside the app's name (static/version.js), once loaded
let textSizeTools = null; // its text size (static/textsize.js), once loaded
let themeTools = null; // its theme and its button (static/theme.js), once loaded
let findTools = null; // its find bar (static/find.js), once loaded
let footTools = null; // what closes the checks and the log (static/foot.js), once loaded
let zoomRefresh = null; // writes the zoom's level again in the page's language, once bound
let textSizeRefresh = null; // writes the text size's choices again, once bound
let h = null; // its one way to make an element (static/dom.js), once loaded (bindDom)

/**
 * OrthoStudio XP's one way to make an element (static/dom.js), which the folders of other tools'
 * meshes are drawn with, and its "?" beside a name, loaded at the page's start on their own: another
 * of OrthoStudio XP's modules failing to load (bindPageTools) never hides that list and its buttons.
 * Drawn at the next status.
 */
async function bindDom() {
  try {
    const dom = await import("../static/dom.js");
    h = dom.h;
    for (const button of document.querySelectorAll(".plan-steps .help-toggle")) dom.bindHelp(button);
  } catch (_e) {
    // not there: the list waits for it
  }
}

/**
 * Bind the find bar, the zoom, the text size and the theme, with the same modules as Build's page.
 * Load them after the page, in its language, so that the page works without them. The find bar and
 * the zoom are for the app's own window only, since a browser has its own.
 */
async function bindPageTools() {
  try {
    const [words, find, foot, zoom, textSize, theme, embed, update, version] = await Promise.all([
      import("../static/i18n.js"),
      import("../static/find.js"),
      import("../static/foot.js"),
      import("../static/zoom.js"),
      import("../static/textsize.js"),
      import("../static/theme.js"),
      import("../static/embed.js"),
      import("../static/update.js"),
      import("../static/version.js"),
      loadShared(),
    ]);
    osxpWords = words;
    findTools = find;
    textSizeTools = textSize;
    osxpWords.setLanguage(language());
    mapSizeTools?.drawMapSize();
    if (last) drawFoot(last);
    textSize.applyTextSize(textSize.savedTextSize());
    themeTools = theme;
    theme.applyTheme(theme.storedTheme());
    // the new version's banner, as on Build's page: its words are OrthoStudio XP's
    updateBanner = update.bindUpdate({
      request: osxpRequest,
      place: $("main"),
      resized: measureMapTop,
      failed: (err) => toast(err.message),
      changed: () => {
        drawVersion();
        tellFrame?.(); // the app's frame shows the version instead of this page's bar
      },
    });
    versionTools = version;
    version.bindVersion(() => updateBanner.check(), () => updateBanner.forget());
    updateBanner.load(); // not awaited: a slow GitHub must never hold the page back
    textSizeRefresh = textSize.bindTextSize($("text-size"));
    import("../static/credits.js").then((credits) => credits.bindCredits($("status-credits")), () => {});
    find.bindFind();
    footTools = foot;
    foot.bindFoot();
    whenInOwnWindow(() => {
      find.bindFindKeys();
      zoomRefresh = zoom.bindZoom(toast, $("status-zoom"));
    });
    if (embed.inFrame()) find.bindFindKeys(); // in the app's frame: Cmd+F here, the zoom the frame's
    // in the app's frame, its screens are the frame's tabs, its choices the frame's (embed.js)
    tellFrame = embed.bindFrame({
      // the screens' names as the page's own bar says them, in its language
      tabs: () => SCREENS.map((id) => ({ id, label: $("nav").querySelector(`[data-screen="${id}"]`)?.textContent || id })),
      current: () => shownScreen,
      show: (id) => showScreen(id),
      shown: () => {
        if (shownScreen === "settings") readShared();
        else liveMap?.shown();
        updateBanner.load(); // Not now may have been said on Build's page
      },
      prefs: framePrefs,
      ownPrefs: () => ({ language: language(), textSize: textSize.savedTextSize() }), // no theme, so that the window takes Build's at its first start
      busy: () => last?.state || "",
      unsaved: () => (settingsChanged() ? t("settings.left_unsaved") : ""),
      update: () => updateBanner.version(),
      checkUpdate: () => updateBanner.check(),
      forgetUpdate: () => updateBanner.forget(),
    });
  } catch (_e) {
    // not there: the page works without them
  }
}

/** Draw the version beside the app's name (static/version.js), shown where the page is on its own. */
function drawVersion() {
  if (!versionTools) return;
  const update = updateBanner.version();
  versionTools.drawVersion(update.current ? `v${update.current}` : "", update);
}

/** Whether this page is shown in the app's frame (static/embed.js frameOrigin, which comes with
 * OrthoStudio XP's other parts a moment later): known at once, so that the bars the frame shows
 * for it never show here meanwhile. */
function inAppFrame() {
  try {
    return window.parent !== window && /^http:\/\/127\.0\.0\.1:\d+$/.test(location.ancestorOrigins?.[0] || "");
  } catch (_e) {
    return false;
  }
}

let searching = null; // OrthoStudio XP's settings search (static/settings.js), once loaded

/** The text a reader sees in a question: what is hidden left out, a list's choices in. */
// Add the full version of a shortened text, so that the search finds its words too.
export function shownText(node) {
  let text = "";
  for (const child of node.childNodes) {
    if (!child.hidden && child.dataset?.i18n?.includes(".short_")) text += ` ${t(fullKey(child))}`;
    if (child.nodeType === 3) text += ` ${child.nodeValue}`;
    else if (child.nodeType === 1 && !child.hidden) text += shownText(child);
  }
  return text;
}

/**
 * The settings' search, as OrthoStudio XP's (its searchWords and matchesSearch): every word
 * typed, in any order, accents, case and a plural's s aside. The questions left out leave the two
 * columns, so that those found gather at the top.
 */
function drawSearch() {
  const words = searching ? searching.searchWords($("settings-search").value) : [];
  const on = words.length > 0;
  const boxes = document.querySelectorAll("#settings-form .question:not(.is-absent)");
  let shown = 0;
  for (const box of boxes) {
    const hit = !on || searching.matchesSearch(shownText(box), words);
    if (box.hidden !== !hit) box.hidden = !hit;
    if (hit) shown += 1;
  }
  showSubjects(on);
  for (const fold of Object.values(folds)) fold.searched(on); // its words found, shown
  const note = $("settings-search-note");
  note.hidden = !on;
  note.classList.toggle("is-warn", on && shown === 0);
  note.textContent = !on
    ? ""
    : shown
      ? t("settings.search_found", { n: shown, total: boxes.length })
      : t("settings.search_none");
}

async function bindSearch() {
  $("settings-search").addEventListener("input", drawSearch);
  try {
    const { searchWords, matchesSearch } = await import("../static/settings.js");
    searching = { searchWords, matchesSearch };
  } catch (_e) {
    $("settings-search").closest(".settings-search").hidden = true; // nothing to search with
    return;
  }
  drawSearch();
}

// --- the settings by subject --------------------------------------------------------------------

const LAYOUT_KEY = "osxp.live.settings-layout"; // "old", or nothing for the layout by subject
let oldLayout = false;
let oldOrder = null; // the cards in the order of the old layout

/** The cards of each subject, by their name in index.html. */
const SUBJECTS = {
  mesh: ["mesh", "overlays", "own-tiles", "others"],
  season: ["season", "night"],
  ground: ["rivers", "decal", "roughness"],
  computer: ["xplane", "folder", "disk", "plan", "home", "updates"],
};

/** Where each part of the regions' card goes: its id, its place by subject, its place in the old
 * layout. In the order of the card. */
const PARTS = [
  ["mesh-choice", "q-mesh", "q-regions"],
  ["regions-head", "q-mesh", "regions-legend"],
  ["regions-body", "q-mesh", "q-regions"],
  ["others-block", "q-others", "q-regions"],
];

/** Lay out the cards by subject, or in the old layout. Move them rather than copy them, so that they
 * keep what was typed in them. */
function showSettingsLayout() {
  const old = document.querySelector(".settings-questions");
  oldOrder ??= [...old.children];
  if (!oldLayout) {
    for (const section of document.querySelectorAll("#subject-pane > .subject")) {
      const cards = SUBJECTS[section.dataset.subject].map((name) => $(`q-${name}`));
      section.append(...cards.map((card) => card.closest(".question-pair") || card));
    }
  } else old.append(...oldOrder);
  old.hidden = !oldLayout;
  for (const [part, bySubject, inOld] of PARTS) $(oldLayout ? inOld : bySubject).append($(part));
  for (const card of ["q-mesh", "q-others"]) setAbsent($(card), oldLayout);
  setAbsent($("q-regions"), !oldLayout);
  $("others-lead").hidden = oldLayout;
  drawMeshUsed();
  $("settings-subjects").hidden = oldLayout;
  const button = $("settings-layout");
  button.dataset.i18n = oldLayout ? "settings.layout_new" : "settings.layout_old";
  button.textContent = t(button.dataset.i18n);
  if (last) drawRegionsTitle(last.regions);
  showLargeShots(!oldLayout);
  showSeasonExample();
  showShortWords(!oldLayout);
  drawRivers(last); // its words follow the mesh and the layout
  // move the disk space in use under its field, so that the field lines up with the one beside it
  $("set-disk").closest(".sub-question")[oldLayout ? "before" : "after"]($("disk-now"));
  drawSearch();
  findTools?.findForget(); // make an open find bar search the layout now shown
}

/** Return the key of an element's full text. */
const fullKey = (words) => words.dataset.i18n.replace(".short_", ".");

/** Show the short version of each text that has one ("x.short_y" for "x.y"), or the full text. */
function showShortWords(short) {
  for (const words of document.querySelectorAll("#settings-form [data-i18n]")) {
    const full = fullKey(words);
    const shorter = full.replace(".", ".short_");
    const key = short && shorter in STRINGS.en ? shorter : full;
    if (words.dataset.i18n === key) continue;
    words.dataset.i18n = key;
    words.textContent = t(key);
  }
  // hide "From the next start", which the top of the page already says
  for (const said of document.querySelectorAll('#settings-form [data-i18n$=".restart"]')) said.hidden = short;
}

/** Show the large pictures of the water's edge, or the small ones of the old layout. */
function showLargeShots(large) {
  for (const shot of document.querySelectorAll(".choice-shot")) {
    const small = shot.getAttribute("src").replace("-large.jpg", ".jpg");
    const src = large ? small.replace(".jpg", "-large.jpg") : small;
    if (shot.getAttribute("src") !== src) shot.src = src;
  }
}

/** Show the layout kept from the last visit. Read it from the page, because static/kept.js loads
 * after the settings are first drawn. */
function showKeptLayout() {
  try {
    oldLayout = JSON.parse($("page-kept").textContent)?.[LAYOUT_KEY] === "old";
  } catch (_e) {
    // nothing kept
  }
  showSettingsLayout();
}

function changeLayout() {
  oldLayout = !oldLayout;
  keptTools?.pageKeep(LAYOUT_KEY, oldLayout ? "old" : null);
  showSettingsLayout();
}

const FIRST_SUBJECT = "mesh";
let subjectShown = null; // null until one is chosen

/** Choose the subject shown first, once. This computer comes first when X-Plane is not found,
 * because it asks for the folder. */
function chooseFirstSubject(xplane) {
  if (subjectShown) return;
  subjectShown = xplane ? FIRST_SUBJECT : "computer";
  if (!oldLayout) drawSearch();
}

/** Show the subject chosen, or every subject with a question found during a search. */
function showSubjects(inSearch) {
  const current = subjectShown || FIRST_SUBJECT;
  for (const section of document.querySelectorAll("#subject-pane > .subject")) {
    section.hidden = inSearch ? !section.querySelector(".question:not([hidden])") : section.dataset.subject !== current;
  }
  for (const link of $("subject-list").children) {
    if (!inSearch && link.dataset.subject === current) link.setAttribute("aria-current", "true");
    else link.removeAttribute("aria-current");
  }
}

/** Show another subject and end a search. From the list (``inList``), go back to where the subject
 * was left. Otherwise, after a search or on the subject already shown, start from its top. */
function chooseSubject(name, inList = false) {
  const pane = $("subject-pane");
  const shown = subjectShown || FIRST_SUBJECT;
  const back = inList && !$("settings-search").value.trim() && name !== shown;
  if (back) keptTools?.keepPlace(pane, shown);
  subjectShown = name;
  $("settings-search").value = "";
  drawSearch();
  findTools?.findForget(); // make an open find bar search the subject now shown
  keptTools?.showPlace(pane, back ? name : null);
}

/** Say in a few words what each subject is set to. ``answers`` are the form's (formSettings);
 * ``softBanks`` is false on a mesh where they change nothing (riversWords). */
export function subjectWords(answers, { xplane, softBanks }) {
  const season = answers.season === "auto" ? "now.season_auto" : `season.${answers.season}`;
  const said = {
    mesh: [t(`now.mesh_${answers.mesh}`), t(`now.overlays_${answers.overlays}`)],
    season: [t(season), t(`now.night_${answers.night ? answers.night_light : "off"}`)],
    ground: [t(answers.rivers_fade && softBanks ? "rivers.soft" : "now.rivers_even")],
    computer: [t(xplane ? "now.xplane_found" : "now.xplane_missing")],
  };
  if (answers.disk_gb > 0) said.computer.push(t("now.disk", { gb: number(answers.disk_gb) }));
  return Object.fromEntries(Object.entries(said).map(([name, words]) => [name, words.join(", ")]));
}

/** Write what each subject is set to in the list, from the answers in the form, saved or not. */
function drawSubjects() {
  if (!saved) return;
  const answers = formSettings();
  const softBanks = !document.querySelector("#q-rivers input").disabled; // drawRivers greys them when they change nothing
  const words = subjectWords(answers, { xplane: last?.checks.xplane, softBanks });
  for (const link of $("subject-list").children) {
    const now = link.querySelector(".subject-now");
    const text = words[link.dataset.subject];
    if (now.textContent !== text) now.textContent = text;
  }
}

// --- the two screens, as OrthoStudio XP's -------------------------------------------------------

const SCREENS = ["live", "settings"];
let shownScreen = "live";

/** The screen an address names: #live, #settings, #settings/regions (that question in view).
 * Live's by default. */
export function screenFromHash(hash) {
  const m = String(hash || "").match(/^#(\w+)(?:\/([\w-]+))?$/);
  if (!m || !SCREENS.includes(m[1])) return { name: "live", question: null };
  return { name: m[1], question: m[1] === "settings" ? m[2] || null : null };
}

// --- the map as tall as the screen, as OrthoStudio XP's Plan's ------------------------------------

/**
 * How far down the page the map starts, as --map-top, so that it reaches the foot bar
 * (styles.css .plan-map), as OrthoStudio XP's app.js measureMapTop: .plan-flow measured, not the
 * map, which sticks to the top as the page scrolls, then the map's title and tools over it, whose
 * height is also kept as --map-head.
 * Nothing measured while the settings are shown.
 */
function measureMapTop() {
  const flow = document.querySelector("#screen-live .plan-flow");
  if (!flow || flow.offsetParent === null) return;
  const y = (selector) => flow.querySelector(selector).getBoundingClientRect().top;
  const head = y(".map-wrap") - y(".map-col");
  let top = head;
  for (let el = flow; el; el = el.offsetParent) top += el.offsetTop;
  const root = document.documentElement;
  for (const [name, now] of [["--map-top", `${Math.round(top)}px`], ["--map-head", `${head}px`]]) {
    if (root.style.getPropertyValue(name) !== now) root.style.setProperty(name, now);
  }
}

/** The foot bar's height, which grows when its items wrap, as --statusbar-h (OrthoStudio XP's
 * trackStatusbarHeight): the map ends above it. */
function trackStatusbarHeight() {
  const bar = $("statusbar");
  if (!bar) return;
  const set = () => document.documentElement.style.setProperty("--statusbar-h", `${bar.offsetHeight}px`);
  set();
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(set).observe(bar);
}

/**
 * Live's screen (the source, Start, the map, the flight, the textures) or its
 * settings, one at a time, as OrthoStudio XP's screens: in flight only the first is looked at, and
 * the settings are answered once (a user, 2026-09-27).
 */
function showScreen(name, question = null) {
  footTools?.closeFoot();
  if (!SCREENS.includes(name)) name = "live";
  if (shownScreen === "settings" && name !== "settings" && settingsChanged()) {
    toast(t("settings.left_unsaved")); // as OrthoStudio XP says it: nothing applies without Save
  }
  shownScreen = name;
  for (const s of SCREENS) $(`screen-${s}`).hidden = s !== name;
  for (const btn of $("nav").querySelectorAll(".nav-btn")) {
    if (btn.dataset.screen === name) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  }
  if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
  tellFrame?.(); // the app's frame shows these screens as its tabs (embed.js)
  findTools?.findForget(); // an open find bar looks in the screen now shown
  if (name === "settings") readShared();
  if (name === "settings") replaceSeasonExample();
  if (name === "live") {
    measureMapTop(); // measured nothing while hidden
    liveMap?.shown();
  }
  if (question) showQuestion(question);
  else window.scrollTo(0, 0);
}

/** A question of the settings in view, as a button pointing at it asks: shown even where the
 * search had left it out, and marked for a moment. */
function showQuestion(question) {
  // the card that holds a folding list depends on the layout
  const box = $(`${question}-head`)?.closest(".question") ?? $(`q-${question}`);
  if (!box) return;
  const subject = box.closest(".subject"); // none in the old layout
  if (subject) chooseSubject(subject.dataset.subject);
  if (box.hidden) {
    $("settings-search").value = "";
    drawSearch();
  }
  folds[question]?.open(); // the regions' list, folded or not, open for the visit
  box.scrollIntoView({ block: "start" });
  box.classList.add("is-pointed");
  setTimeout(() => box.classList.remove("is-pointed"), 2000);
}

function tellLanguage() {
  // the plugin's words in X-Plane follow the window's language
  api("language", { method: "POST", body: { language: language() } }).catch(() => {});
}

async function askRegions() {
  // the host's list of OrthoStudio XP's regions, read by the engine in the background
  try {
    const regions = await api("regions");
    if (last) draw({ ...last, regions });
  } catch (_e) {
    // the status says it
  }
}

async function loadProviders() {
  try {
    providers = await api("providers");
  } catch (_e) {
    providers = [{ code: "BI", name: "Bing Maps", attribution: "", licence: "", max_zl: 19 }];
  }
  renderProviders(saved?.provider || "BI");
}

let tellFrame = null; // gives the app's frame these screens again, in it (embed.js)

/** Everything the page says again in a new language, chosen here or in the app's frame. */
function languageChanged() {
  osxpWords?.setLanguage(language());
  updateBanner?.render();
  drawVersion();
  tellLanguage();
  liveMap?.languageChanged();
  applyStatic(document);
  showFolds(); // their chevrons, which applyStatic named « show » again
  measureMapTop(); // the bar above may wrap otherwise in the new language
  zoomRefresh?.();
  textSizeRefresh?.();
  mapSizeTools?.drawMapSize();
  renderZooms();
  renderProviders($("set-provider").value);
  if ($("set-decal").options.length) fillDecal(decalList, $("set-decal").value); // its none, Live's
  if ($("set-roughness").options.length) fillRoughness(roughnessSteps, Number($("set-roughness").value));
  if (seasonLooks) drawSeason();
  drawSearch();
  drawDeparture();
  if (last) draw(last);
  tellFrame?.();
}

/** What the pilot chose in the app's frame, applied as if chosen here (embed.js). */
function framePrefs({ language: wanted, theme, textSize, smallMap }) {
  if (wanted && wanted !== language()) {
    setLanguage(wanted, true);
    $("lang-select").value = language();
    languageChanged();
  }
  if (theme !== undefined && theme !== null) themeTools?.applyTheme(theme);
  if (textSize) textSizeTools?.applyTextSize(textSize);
  if (smallMap !== undefined) mapSizeTools?.applySmallMap(smallMap);
}

function boot() {
  if (inAppFrame()) document.documentElement.classList.add("in-frame"); // its bars, the frame's
  // before any other listener: the click is the text's, not the field's
  document.addEventListener("click", (ev) => {
    if (isTitleClick(ev.target)) ev.preventDefault();
  }, true);
  // seen before the button's own click: a click on the armed Delete deletes, any other disarms it
  document.addEventListener("click", (ev) => {
    if (removeArmed !== null && !ev.target.closest?.("[data-armed]")) disarmRemove();
  }, true);
  setLanguage(detectLanguage());
  $("lang-select").value = language();
  applyStatic(document);
  folds.regions = foldSection("regions", () => ({ show: t("regions.fold_show"), hide: t("regions.fold_hide") }));
  folds.others = foldSection("others", () => ({ show: t("other_mesh.fold_show"), hide: t("other_mesh.fold_hide") }));
  for (const input of document.querySelectorAll('input[name="mesh"]')) {
    input.addEventListener("change", meshChanged);
  }
  for (const input of document.querySelectorAll('input[name="app_home"]')) {
    input.addEventListener("change", drawAutoStartLive);
  }
  $("set-mesh-folder").addEventListener("input", drawMeshFolder);
  sourceTest = createSourceTest({
    api,
    ask,
    choose: (code) => {
      $("set-provider").value = code;
      chooseProvider();
    },
    chosen: () => $("set-provider").value,
    label: sourceLabel,
    number,
    place: () => liveMap?.centre() ?? null,
    providers: () => providers,
  });
  loadShared().then(showFolds); // as the viewer left them
  renderZooms();
  drawMemory();
  trackStatusbarHeight();
  measureMapTop();
  window.addEventListener("resize", measureMapTop); // the frame sends one when it shows the page
  $("lang-select").addEventListener("change", (event) => {
    setLanguage(event.target.value, true);
    languageChanged();
  });
  $("quit-btn").addEventListener("click", quitLive);
  $("start-btn").addEventListener("click", async () => {
    if (await askedWhileBuilding()) act("start");
  });
  $("departure-btn").addEventListener("click", prepareDeparture);
  $("departure").addEventListener("keydown", (event) => {
    if (event.key === "Enter") prepareDeparture();
  });
  $("departure").addEventListener("input", drawDeparture);
  $("departure-load").addEventListener("click", loadDeparture);
  $("departure-check").addEventListener("click", checkDeparture);
  $("jump-tod").addEventListener("click", () => askJump("tod", null));
  $("jump-point-btn").addEventListener("click", () => askJump("point", Number($("jump-point").value)));
  $("jump-amount-btn").addEventListener("click", jumpAhead);
  $("jump-amount").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !$("jump-amount-btn").disabled) jumpAhead();
  });
  // a new SimBrief plan: looked for when the pilot comes back to the window (from simbrief.com,
  // say), and every two minutes while it is shown
  window.addEventListener("focus", () => suggestDeparture({ fresh: true }));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") suggestDeparture({ fresh: true });
  });
  setInterval(() => {
    if (document.visibilityState === "visible") suggestDeparture({ fresh: true });
  }, DEPARTURE_EVERY_MS);
  $("stop-btn").addEventListener("click", () => act("stop"));
  $("standby-btn").addEventListener("click", () => act("standby", { on: !standbyView(last)?.on }));
  $("xplane-btn").addEventListener("click", () => act("launch-xplane"));
  $("osxp-btn").addEventListener("click", () => act("osxp"));
  $("set-zooms").addEventListener("change", chooseZoom);
  $("leave-btn").addEventListener("click", () => act("leave"));
  $("uninstall-btn").addEventListener("click", () => act("uninstall"));
  $("set-provider").addEventListener("change", chooseProvider);
  $("set-simbrief").addEventListener("input", drawSimbrief);
  $("simbrief-osxp").addEventListener("click", () => {
    $("set-simbrief").value = last?.checks?.osxp_simbrief || "";
    drawSimbrief();
  });
  $("folder-choose").addEventListener("click", () => chooseFolder($("set-folder"), t("folder.prompt"), last?.checks.folder));
  // a folder of another tool's mesh added at the bottom of the list, typed then Enter (not the
  // form's Save), or chosen in the system's dialog
  $("set-other-mesh").addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    addOtherMesh($("set-other-mesh").value);
  });
  $("other-mesh-choose").addEventListener("click", async () => {
    const folders = last?.checks.other_meshes?.folders || [];
    const chosen = await chooseFolder($("set-other-mesh"), t("other_mesh.prompt"), folders[folders.length - 1]?.folder);
    if (chosen) addOtherMesh(chosen);
  });
  $("xplane-choose").addEventListener("click", () => chooseFolder($("set-xplane"), t("xplane.prompt"), last?.checks.xplane));
  $("mesh-folder-choose").addEventListener("click", async () => {
    await chooseFolder($("set-mesh-folder"), t("mesh.folder_prompt"), last?.checks.chosen_mesh?.folder);
    drawMeshFolder();
  });
  $("delete-btn").addEventListener("click", openDelete);
  $("delete-here").addEventListener("click", openDelete);
  $("delete-dialog").addEventListener("close", deleteClosed);
  $("settings-form").addEventListener("submit", saveSettings);
  // on change too, because drawRivers greys its answers only then
  for (const type of ["input", "change"]) $("settings-form").addEventListener(type, drawSubjects);
  // update the dot on the tab without waiting for the next status
  $("settings-form").addEventListener("input", () => tellFrame?.());
  // keep the reader's subject when the first status comes late
  for (const type of ["pointerdown", "focusin"]) {
    $("subject-pane").addEventListener(type, () => { subjectShown ||= FIRST_SUBJECT; });
  }
  $("subject-list").addEventListener("click", (event) => {
    const link = event.target.closest(".subject-link");
    if (link) chooseSubject(link.dataset.subject, true);
  });
  $("settings-layout").addEventListener("click", changeLayout);
  bindSeason();
  $("regions-update-all").addEventListener("click", () => { updateAll(); });
  $("mesh-update-btn").addEventListener("click", () => { updateAll(); });
  $("settings-undo").addEventListener("click", () => {
    if (saved) fillSettings(saved);
    $("set-xplane").value = namedXplane;
    if (looksForUpdates !== null) $("set-check-updates").checked = looksForUpdates;
    tellFrame?.();
    $("settings-status").textContent = "";
    $("settings-error").hidden = true;
  });
  $("theme-btn").addEventListener("click", () => themeTools?.applyTheme(themeTools.themeAsked()));
  $("nav").addEventListener("click", (event) => {
    const btn = event.target.closest(".nav-btn");
    if (btn) showScreen(btn.dataset.screen);
  });
  window.addEventListener("hashchange", () => {
    const route = screenFromHash(location.hash);
    showScreen(route.name, route.question);
  });
  const route = screenFromHash(location.hash);
  showKeptLayout();
  showScreen(route.name, route.question);
  startMap();
  bindDom();
  bindPageTools();
  bindSearch();
  loadProviders();
  suggestDeparture();
  tellLanguage();
  askRegions();
  setInterval(askRegions, 60_000); // read again only when old (orthostudio/live/control.py)
  poll();
}

if (typeof document !== "undefined") boot();
