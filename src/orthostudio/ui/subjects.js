// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The Settings screen by subject: the list of subjects with the answers chosen, then one subject,
// its questions first and its finer settings folded below.
//
// This screen draws everything itself, so the old layout's drawing code in settings.js can be deleted
// without changing it. It imports from settings.js what the settings are (their answers, names, limits and
// presets) and its helpers for the search and the scroll.

import { photoValues } from "./colour.js";
import { fmtNum, homely, t, tOpt } from "./i18n.js";
import { detailName } from "./map.js";
import { colourPreview } from "./preview.js";
import {
  answer, applyPreset, applyThreeSteps, dataFolderLine, dataFormats, fieldHint, fieldLabel, getPath, keptScroll, matchesSearch,
  matchingPreset, offeredFields, parseList, patchesFoundText, PRESETS, QUESTION_PATHS, questionChoices, rangeText,
  retiredShown, sameValue, schemaLeaves, searchWords, setPath,
} from "./settings.js";
import { sourceLabel } from "./sources.js";

const COAST = "essential.coast_transition.profile";
const WIDTH = "essential.coast_transition.width_m";
const LAKES = "advanced.ratio_water_pct";
const LAKES_FADE = "advanced.use_masks_for_inland";
const RELIEF = "essential.relief.source";
const PATCHES = "expert.patches_dir";
const EXAMPLE = "static/images/ground-example.jpg";

/** The subjects in their order. ``questions`` are shown first, then ``plain``, fields simple enough
 * to stay in view; ``moreQuestions`` and ``fields`` are folded under "More settings". */
export const SUBJECTS = [
  {
    id: "photos",
    questions: ["provider", "detail", "colours"],
    fields: ["expert.use_decal_on_terrain", "expert.decal_on_sea", "expert.decal", "expert.ground_roughness", "advanced.terrain_casts_shadows", "expert.normal_map_strength", "expert.photo_brightness", "expert.photo_contrast", "expert.photo_saturation"],
  },
  {
    id: "terrain",
    questions: ["relief"],
    moreQuestions: ["own"],
    fields: ["advanced.curvature_tol", "advanced.limit_tris", "expert.min_angle", "expert.patches_dir"],
  },
  {
    id: "airports",
    questions: ["airports"],
    fields: ["essential.airports.zoom_level", "essential.airports.extent_km", "advanced.apt_smoothing_pix", "expert.flatten_helipads", "expert.apt_curv_tol", "expert.apt_curv_ext"],
  },
  {
    id: "roads",
    questions: ["overlays"],
    fields: ["advanced.road_level", "expert.road_smoothing", "expert.rounded_road_ends", "expert.road_banking_limit", "expert.lane_width", "expert.max_levelled_segs", "expert.ovl_exclude_pol", "expert.ovl_exclude_net"],
  },
  {
    id: "coast",
    questions: ["coast", "water"],
    fields: ["expert.mask_zl", "advanced.overlay_lod_km", "expert.sea_texture_blur", "expert.distance_masks_too", "advanced.sea_smoothing_mode", "expert.coast_curv_tol", "expert.coast_curv_ext"],
  },
  {
    id: "lakes",
    questions: ["lakes"],
    fields: ["advanced.min_area", "advanced.max_area", "advanced.water_smoothing", "expert.water_simplification"],
  },
  {
    id: "computer",
    questions: ["xplane", "data", "simbrief"],
    plain: ["expert.check_updates"],
    fields: ["expert.build_memory", "expert.clouds_half_processor", "expert.osm_folder", "expert.osm_library", "expert.osm_library_token"],
  },
];

/** The settings that two questions change here, but not in the old layout. */
const MORE_PATHS = { coast: [COAST, WIDTH], lakes: [LAKES, LAKES_FADE] };

const questionPaths = (id) => MORE_PATHS[id] || QUESTION_PATHS[id];

/** The settings of a subject under "More settings". */
const foldedPaths = (subject) => [...(subject.moreQuestions || []).flatMap(questionPaths), ...subject.fields];

/** Every setting of a subject (the tests check that none is missing). */
export function subjectPaths(subject) {
  return [...subject.questions.flatMap(questionPaths), ...(subject.plain || []), ...foldedPaths(subject)];
}

// ---------------------------------------------------------------- the answers in a few words

/** Say in a few words what a subject is set to, for the list. */
export function subjectSummary(id, settings, { providers = [], xplane = null } = {}) {
  const value = (path) => getPath(settings, path);
  switch (id) {
    case "photos": {
      const code = value("essential.provider");
      const provider = providers.find((p) => p.code === code);
      return `${provider ? sourceLabel(provider) : code}, ${detailName(value("essential.zoom_level"))}`;
    }
    case "terrain":
      return reliefName(value(RELIEF), questionChoices("relief", settings));
    case "airports":
      return tOpt(`settings.s.airports_${value("essential.airports.mode")}`);
    case "roads":
      return tOpt(`settings.s.roads_${value("essential.overlays")}`);
    case "coast":
      return tOpt(`settings.s.coast_${value(COAST)}`, { n: fmtNum(Number(value(WIDTH)), 1) });
    case "lakes":
      if (value(LAKES_FADE)) return t("settings.s.lakes_fade");
      return tOpt(`settings.s.lakes_${value(LAKES)}`) ?? t("settings.q.lakes_other", { n: fmtNum(Number(value(LAKES)), 1) });
    case "computer":
      if (!xplane) return "";
      return xplane.detected ? t("settings.s.computer_found") : t("settings.s.computer_missing");
    default:
      return "";
  }
}

function reliefName(value, choices) {
  return tOpt(`settings.s.relief_${value}`) ?? choices.find((c) => c.value === value)?.label ?? String(value);
}

// ---------------------------------------------------------------- the pieces

/** Draw the card of a question, with its title, its help and its answers. Some helps are worded
 * differently here. */
function card(view, id, ...body) {
  const { h } = view.dom;
  return h("fieldset", { class: "question", id: `s-${id}` },
    h("legend", { class: "question-title" }, tOpt(`settings.s.${id}_title`) ?? tOpt(`settings.q.${id}`)),
    h("p", { class: "question-help" }, tOpt(`settings.s.${id}_help`) ?? tOpt(`settings.q.${id}_help`)),
    ...body);
}

/** ``choices`` as radio buttons, the one equal to ``current`` ticked. ``pick`` puts a value on the
 * draft. */
function radios(view, name, choices, current, pick) {
  const { h } = view.dom;
  return h("div", { class: "choices" }, choices.map((c) => {
    const input = h("input", { type: "radio", name, value: String(c.value), disabled: c.disabled, dataset: { focusKey: `${name}:${c.value}` } });
    input.checked = sameValue(c.value, current);
    input.addEventListener("change", () => {
      if (!input.checked) return;
      pick(c.value);
      view.changed();
    });
    return h("label", { class: c.disabled ? "choice is-disabled" : "choice" },
      input,
      h("span", { class: "choice-text" },
        h("span", { class: "choice-label" }, c.label, " ", c.recommended ? h("span", { class: "choice-tag" }, t("settings.recommended")) : null),
        c.note ? h("span", { class: "choice-note" }, c.note) : null));
  }));
}

/** The usual answers of a question, the saved one ticked. */
function answers(view, id, path = QUESTION_PATHS[id][0]) {
  const choices = questionChoices(id, view.draft, { providers: view.providers });
  return radios(view, `s-${id}`, choices, getPath(view.draft, path), (value) => answer(view.draft, id, value));
}

/** A text field that writes ``path`` as it is typed, or ``empty`` when it is cleared. */
function textField(view, id, path, { placeholder = "", empty = null, trim = true, ...attrs } = {}) {
  const input = view.dom.h("input", { type: "text", id: `s-${id}`, class: "question-path", spellcheck: "false", autocomplete: "off", placeholder, ...attrs, dataset: { focusKey: `s:${id}` } });
  input.value = getPath(view.draft, path) || "";
  input.addEventListener("input", () => setPath(view.draft, path, (trim ? input.value.trim() : input.value) || empty));
  input.addEventListener("change", () => view.changed());
  return input;
}

/** A button that asks for a folder with the system's own dialog and puts it in ``field``. */
function folderButton(view, key, label, prompt, path, field, start) {
  if (!view.chooseFolder) return null;
  // a button is drawn again when its data changes, so it never starts from an older folder
  return view.dom.h("button", { type: "button", class: "btn", dataset: { focusKey: `s:${key}-choose`, start: start || "" }, onclick: async () => {
    const picked = await view.chooseFolder(prompt, getPath(view.draft, path) || start || null);
    if (!picked) return;
    field.value = picked;
    setPath(view.draft, path, picked);
    view.changed();
  } }, label);
}

/** A button that shows a folder in the Finder, the File Explorer or the file manager. */
function revealButton(view, key, path) {
  return view.dom.h("button", { type: "button", class: "btn reveal-btn", dataset: { focusKey: `s:${key}-reveal`, path }, onclick: () => view.reveal.open(path) }, view.reveal.label);
}

function asked(view, title, ...body) {
  const { h } = view.dom;
  return h("div", { class: "sub-question", role: "group", "aria-label": title }, h("p", { class: "sub-question-title" }, title), ...body);
}

function labelled(view, label, field, ...more) {
  const { h } = view.dom;
  return h("div", { class: "sub-question" }, h("label", { class: "sub-question-title", for: `s-${field}` }, label), ...more);
}

/** Draw a part that folds and stays as it was left. ``forced`` opens it for a search, without keeping
 * that. */
function foldable(view, key, attrs, title, body, forced = false) {
  const { h } = view.dom;
  // read from the element, which stays on the screen when the rest is drawn again
  const keep = ({ currentTarget: part }) => {
    if (!part.dataset.forced) view.keepOpen(key, part.open);
  };
  return h("details", { ...attrs, open: forced || view.isOpen(key), "data-forced": forced ? "1" : null, ontoggle: keep },
    h("summary", { dataset: { focusKey: `s:fold-${key}` } }, title), body);
}

// ---------------------------------------------------------------- the questions

/** The questions that need more than a list of answers. */
const QUESTIONS = {
  provider: providerQuestion,
  colours: coloursQuestion,
  relief: reliefQuestion,
  own: ownFilesQuestion,
  coast: coastQuestion,
  lakes: lakesQuestion,
  xplane: xplaneQuestion,
  data: dataQuestion,
  simbrief: simbriefQuestion,
};

function providerQuestion(view) {
  const { h } = view.dom;
  const d = view.draft;
  const choices = questionChoices("provider", d, { providers: view.providers });
  const select = h("select", { class: "question-select", "aria-label": t("settings.q.provider"), dataset: { focusKey: "s:provider" } },
    choices.map((c) => h("option", { value: c.value, disabled: c.disabled }, c.recommended ? `${c.label} · ${t("settings.recommended")}` : c.label)));
  select.value = getPath(d, "essential.provider");
  select.addEventListener("change", () => {
    answer(d, "provider", select.value);
    view.changed();
  });
  return card(view, "provider", select);
}

/** Draw the photo colours: the usual answers, three numbers for the pilot's own values, and a
 * preview when the answer changes the colours. */
function coloursQuestion(view) {
  const { h } = view.dom;
  const d = view.draft;
  const look = getPath(d, "essential.photo_look");
  const own = Object.fromEntries(["brightness", "contrast", "saturation"].map((name) => [name, getPath(d, `expert.photo_${name}`)]));
  const sample = view.photoSample ? view.photoSample(getPath(d, "essential.provider")) : null;
  const preview = look === "as_delivered" ? null
    : colourPreview(h, sample, photoValues(look, own), { size: 256, wide: true, example: EXAMPLE });
  return card(view, "colours", answers(view, "colours"),
    look === "custom" ? h("div", { class: "sub-question colour-values" }, Object.keys(own).map((name) => colourSlider(view, name))) : null,
    preview ? h("div", { class: "sub-question" }, preview) : null);
}

function colourSlider(view, name) {
  const { h } = view.dom;
  const path = `expert.photo_${name}`;
  const id = `s-slider-${name}`;
  const shown = h("output", { class: "colour-value", for: id });
  const slider = h("input", { type: "range", id, min: name === "saturation" ? "-1" : "-0.5", max: "0.5", step: "0.05", dataset: { focusKey: `s:slider-${name}` } });
  const show = () => { shown.textContent = fmtNum(Number(slider.value), 2); };
  slider.value = String(getPath(view.draft, path) ?? 0);
  show();
  slider.addEventListener("input", () => {
    setPath(view.draft, path, Number(slider.value));
    show();
  });
  slider.addEventListener("change", () => view.changed());
  return h("div", { class: "colour-row" }, h("label", { class: "sub-question-title", for: id }, fieldLabel(path)), slider, shown);
}

/** Draw the relief: one line for each source, and the whole text of the chosen one on demand. A
 * search shows every whole text, so that the words found can be seen. */
function reliefQuestion(view, searching) {
  const { h } = view.dom;
  const d = view.draft;
  const full = questionChoices("relief", d);
  const now = getPath(d, RELIEF);
  const chosen = full.find((c) => c.value === now);
  const short = full.map((c) => ({ ...c, label: reliefName(c.value, full), note: tOpt(`settings.s.relief_${c.value}_note`) ?? c.note }));
  const missing = !String(getPath(d, "essential.relief.file") || "").trim();
  return card(view, "relief",
    radios(view, "s-relief", searching ? full : short, now, (value) => answer(d, "relief", value)),
    !searching && chosen?.note && !["auto", "file"].includes(now)
      ? foldable(view, "relief", { class: "about-relief" }, [t("settings.s.relief_about")],
        h("p", { class: "question-help" }, h("strong", {}, chosen.label), ": ", h("span", {}, chosen.note)))
      : null,
    now === "file" ? [
      labelled(view, t("settings.q.relief_path"), "relief-file",
        textField(view, "relief-file", "essential.relief.file", { placeholder: "/…/elevation.tif", empty: "", trim: false }),
        h("p", { class: missing ? "question-help is-warn" : "question-help" }, missing ? t("settings.q.relief_path_missing") : t("settings.q.relief_path_help"))),
      asked(view, t("settings.q.holes"), h("p", { class: "question-help" }, t("settings.q.holes_help")), answers(view, "holes", "essential.relief.fill_nodata")),
    ] : null);
}

function ownFilesQuestion(view) {
  const { h } = view.dom;
  const d = view.draft;
  const path = "essential.relief.folder";
  const field = textField(view, "relief-folder", path, { placeholder: t("settings.q.own_placeholder"), empty: "" });
  const first = h("input", { type: "checkbox", id: "s-relief-own-first", dataset: { focusKey: "s:relief-own-first" } });
  first.checked = Boolean(getPath(d, "essential.relief.own_first"));
  first.addEventListener("change", () => {
    setPath(d, "essential.relief.own_first", first.checked);
    view.changed();
  });
  return card(view, "own",
    labelled(view, t("settings.q.own_folder"), "relief-folder",
      h("div", { class: "path-row" }, field, folderButton(view, "relief-folder", t("settings.q.own_choose"), t("settings.q.own_prompt"), path, field))),
    h("p", { class: "question-help" }, t("settings.q.own_names")),
    h("p", { class: "question-help" }, t("settings.q.own_rest")),
    h("label", { class: "check-row", for: "s-relief-own-first" }, first, " ", t("settings.q.own_first")),
    h("p", { class: "question-help" }, t("settings.q.own_first_help")));
}

/** Draw the coast: the two common fades, the others under a third answer, and how far the photo
 * goes. A search shows the others too, so that it can find them. */
function coastQuestion(view, searching) {
  const { h } = view.dom;
  const d = view.draft;
  const profile = getPath(d, COAST);
  const steps = profile === "3steps";
  const other = steps || profile === "soft";
  const pick = (value) => {
    if (value === "3steps") applyThreeSteps(d, "100, 200, 100");
    else answer(d, "coast", value);
  };
  const common = questionChoices("coast", d).filter((c) => c.value === "sand" || c.value === "rocks");
  return card(view, "coast",
    radios(view, "s-coast", [...common, { value: "other", label: t("settings.s.coast_other") }], other ? "other" : profile,
      (value) => pick(value === "other" ? "soft" : value)),
    other || searching ? h("div", { class: "nested-answers", role: "group", "aria-label": t("settings.s.coast_other") },
      radios(view, "s-coast-other", [
        { value: "soft", label: t("settings.s.coast_rivers") },
        { value: "3steps", label: t("settings.s.coast_three"), note: t("settings.s.coast_three_note") },
      ], profile, pick),
      steps ? h("div", { class: "step-widths" }, [1, 2, 3].map((n) => stepWidth(view, n))) : null) : null,
    steps ? null : asked(view, t("settings.q.width"), h("p", { class: "question-help" }, t("settings.q.width_help")), answers(view, "width")));
}

/** One of the three widths of the fade in three steps, counted from the shore. */
function stepWidth(view, n) {
  const { h } = view.dom;
  const d = view.draft;
  const input = h("input", { type: "number", id: `s-coast-step-${n}`, min: "0", step: "any", inputmode: "decimal", dataset: { focusKey: `s:coast-step-${n}` } });
  input.value = String(getPath(d, WIDTH)[n - 1]);
  input.addEventListener("change", () => {
    const widths = [...getPath(d, WIDTH)];
    const before = widths[n - 1];
    widths[n - 1] = input.value;
    if (applyThreeSteps(d, widths.join(" "))) {
      view.changed();
      return;
    }
    input.value = String(before);
    view.changed(t("settings.s.coast_step_invalid"), "fail");
  });
  return h("div", {},
    h("label", { class: "sub-question-title", for: `s-coast-step-${n}` }, tOpt(`settings.s.coast_step_${n}`)),
    h("div", { class: "with-unit" }, input, h("span", { class: "unit" }, "m")));
}

/** Draw the lakes: a share of photo, or a fade from the banks. */
function lakesQuestion(view) {
  const d = view.draft;
  const fades = Boolean(getPath(d, LAKES_FADE));
  // the shares stay available here, because choosing one turns the fade off
  const shares = questionChoices("lakes", d).map((c) => ({ ...c, disabled: false }));
  return card(view, "lakes",
    radios(view, "s-lakes", [...shares, { value: "fade", label: t("settings.s.lakes_from_banks"), note: t("settings.s.lakes_from_banks_note") }],
      fades ? "fade" : getPath(d, LAKES), (value) => {
        setPath(d, LAKES_FADE, value === "fade");
        if (value !== "fade") answer(d, "lakes", value);
      }),
    // the share still sets the middle of a coast in three steps
    fades && getPath(d, COAST) === "3steps"
      ? asked(view, t("settings.s.lakes_band"), radios(view, "s-lakes-band", shares, getPath(d, LAKES), (value) => answer(d, "lakes", value)))
      : null);
}

function xplaneQuestion(view) {
  const { h } = view.dom;
  const xp = view.xplane;
  const found = Boolean(xp?.detected && xp.path);
  // the status can come after the screen, so do not say "not detected" before it
  let now = t("settings.q.xplane_looking");
  if (found) now = t("settings.q.xplane_detected", { path: homely(xp.path) });
  else if (xp) now = t("settings.q.xplane_not_detected");
  const path = "essential.xplane_dir";
  const field = textField(view, "xplane-dir", path, { placeholder: found ? t("settings.q.xplane_placeholder") : "" });
  return card(view, "xplane",
    h("p", { class: "question-detected" }, now, found && view.reveal ? [" ", revealButton(view, "xplane", xp.path)] : null),
    found && xp.others?.length ? h("p", { class: "question-help" }, t("settings.q.xplane_others", { paths: xp.others.join(", ") })) : null,
    labelled(view, t("settings.q.xplane_other"), "xplane-dir",
      h("div", { class: "path-row" }, field, folderButton(view, "xplane-dir", t("settings.x.patches_choose"), t("settings.q.xplane_prompt"), path, field, xp?.path))));
}

function dataQuestion(view) {
  const { h } = view.dom;
  const now = dataFolderLine(view.dataDir);
  const path = "essential.data_dir";
  const field = textField(view, "data-dir", path, { placeholder: t("settings.s.data_placeholder") });
  return card(view, "data",
    now ? h("p", { class: now.warn ? "question-detected is-warn" : "question-detected" },
      now.warn ? now.text : t("settings.q.data_now", { path: homely(view.dataDir.path) }),
      view.reveal && !now.warn ? [" ", revealButton(view, "data", view.dataDir.path)] : null) : null,
    labelled(view, t("settings.q.data_other"), "data-dir",
      h("div", { class: "path-row" }, field, folderButton(view, "data-dir", t("settings.x.patches_choose"), t("settings.q.data_prompt"), path, field, view.dataDir?.path))),
    h("p", { class: "question-help" }, t("settings.s.data_disk", { formats: dataFormats(view.platform) })));
}

function simbriefQuestion(view) {
  const { h } = view.dom;
  return card(view, "simbrief",
    labelled(view, t("settings.q.simbrief_name"), "simbrief-name",
      textField(view, "simbrief-name", "essential.simbrief_user", { placeholder: t("settings.q.simbrief_placeholder"), maxlength: "64" })),
    h("p", { class: "question-help" }, t("settings.s.simbrief_sent")));
}

// ---------------------------------------------------------------- the finer settings

/** The words for the values that the engine names by a code. */
function optionText(path, value, i, count) {
  const known = {
    "expert.decal": { "maquify_2_green_key.dcl": "settings.x.decal_ortho4xp" },
    "expert.build_memory": { high: "settings.x.memory_high", medium: "settings.x.memory_medium", low: "settings.x.memory_low" },
    "advanced.sea_smoothing_mode": { zero: "settings.x.sea_zero", mean: "settings.x.sea_mean", none: "settings.x.sea_none" },
  }[path]?.[value];
  if (known) return tOpt(known);
  if (path === "advanced.road_level") return tOpt(`settings.x.road_${value}`);
  if (path === "expert.road_smoothing") return tOpt(`settings.x.smooth_${value}`);
  if (path === "expert.mask_zl") return tOpt(`settings.x.mask_${value}`);
  if (path === "expert.ground_roughness") {
    const shown = fmtNum(value, 1, 1);
    if (i === 0) return `${t("settings.x.roughness_xplane", { value: shown })} · ${t("settings.recommended")}`;
    return i === count - 1 ? t("settings.x.roughness_matte", { value: shown }) : shown;
  }
  return String(value);
}

/** The unit of a setting in plain words. */
function unitText(path, prop) {
  if (path === "advanced.limit_tris") return t("settings.x.unit_million");
  if (path === "advanced.water_smoothing") return t("settings.x.unit_passes");
  if (path === "expert.max_levelled_segs") return t("settings.x.unit_points");
  return path === "expert.sea_texture_blur" ? "px" : prop.unit || "";
}

/** Draw the field of a setting that has no question, with its name, its control and its note. */
function fieldOf(view, path, prop) {
  const { h } = view.dom;
  const d = view.draft;
  const id = `s-${path.replace(/\W+/g, "-")}`;
  const key = { focusKey: `s:${path}` };
  const unit = unitText(path, prop);
  const put = (value) => {
    setPath(d, path, value);
    view.changed();
  };
  let control;
  if (Array.isArray(prop.enum)) {
    const values = prop.enum.filter((v) => v !== null);
    control = h("select", { id, dataset: key }, values.map((v, i) => h("option", { value: String(v) }, optionText(path, v, i, values.length))));
    control.value = String(getPath(d, path));
    control.addEventListener("change", () => put(typeof prop.enum[0] === "number" ? Number(control.value) : control.value));
  } else if (prop.type === "boolean") {
    control = h("input", { type: "checkbox", id, "aria-labelledby": `${id}-title`, dataset: key });
    control.checked = Boolean(getPath(d, path));
    control.addEventListener("change", () => put(control.checked));
  } else if (prop.type === "integer" || prop.type === "number") {
    const whole = prop.type === "integer";
    control = h("input", { type: "number", id, min: prop.minimum ?? prop.exclusiveMinimum, max: prop.maximum ?? prop.exclusiveMaximum, step: whole ? 1 : "any", inputmode: whole ? "numeric" : "decimal", dataset: key });
    control.value = String(getPath(d, path) ?? "");
    control.addEventListener("change", () => {
      const n = Number(control.value);
      if (control.value === "" || !Number.isFinite(n)) control.value = String(getPath(d, path));
      else put(n);
    });
  } else {
    const list = prop.type === "array";
    const home = view.home ? `${view.home}${view.home.includes("\\") ? "\\" : "/"}patches` : "";
    control = h("input", { type: "text", id, spellcheck: "false", autocomplete: "off", placeholder: path === PATCHES ? t("settings.x.patches_placeholder", { path: home }) : null, dataset: key });
    control.value = list ? (getPath(d, path) || []).join(", ") : getPath(d, path) ?? "";
    control.addEventListener("change", () => put(list ? parseList(control.value) : path === PATCHES ? control.value.trim() : control.value));
  }
  const tick = control.type === "checkbox";
  const choose = path === PATCHES ? folderButton(view, path, t("settings.x.patches_choose"), t("settings.x.patches_prompt"), path, control) : null;
  const range = control.type === "number" ? rangeText(prop, unit) : "";
  let held = control;
  if (tick) held = h("label", { class: "switch", for: id }, control, h("span", { class: "help" }, t("settings.x.on")));
  else if (unit && control.tagName === "INPUT") held = h("div", { class: "with-unit" }, control, h("span", { class: "unit" }, unit));
  else if (choose) held = h("div", { class: "path-row" }, control, choose);
  return h("div", { class: choose ? "field gen-field field-span2" : "field gen-field" },
    h("div", { class: "label-row" },
      // a press on the title of a check box must not flash the box, so the two are not tied
      h("label", tick ? { id: `${id}-title` } : { for: id }, fieldLabel(path)),
      prop.ortho4xp ? h("span", { class: "badge-ortho4xp", title: t("settings.ortho4xp", { name: prop.ortho4xp }) }, prop.ortho4xp) : null),
    held,
    h("div", { class: "hint" }, range ? [h("strong", { class: "hint-range" }, range), " "] : null, fieldHint(path),
      path === PATCHES ? h("span", { class: "hint-found" }, patchesFoundText(view.patches)) : null));
}

// ---------------------------------------------------------------- the screen

/** The full texts of the questions that this screen shortens. */
const FULL_TEXTS = {
  xplane: ["xplane_choose"],
  data: ["data_now_home", "data_placeholder", "data_choose", "data_kept", "data_disk", "data_outside"],
  simbrief: ["simbrief_sent"],
};

/** Return more text to find a question by: its names in Ortho4XP, and the whole help and answers,
 * which this screen may shorten. */
function searchText(view, id, leaves) {
  return [
    ...questionPaths(id).map((path) => leaves[path]?.ortho4xp),
    tOpt(`settings.q.${id}`),
    tOpt(`settings.q.${id}_help`),
    ...(FULL_TEXTS[id] || []).map((key) => tOpt(`settings.q.${key}`, { path: "", formats: dataFormats(view.platform) })),
    ...questionChoices(id, view.draft, { providers: view.providers }).flatMap((c) => [c.label, c.note]),
  ].filter(Boolean).join(" ");
}

function section(view, subject, searching) {
  const { h } = view.dom;
  const leaves = schemaLeaves(view.schema);
  const draw = (id) => {
    const box = QUESTIONS[id] ? QUESTIONS[id](view, searching) : card(view, id, answers(view, id));
    box.dataset.search = searchText(view, id, leaves);
    return box;
  };
  const grid = (paths) => h("div", { class: "form-grid" }, offeredFields(paths, view.notHere).map((path) => fieldOf(view, path, leaves[path] || {})));
  return h("section", { class: "subject", id: `subject-${subject.id}` },
    h("h2", { class: "subject-title" }, titleOf(subject)),
    subject.help ? h("p", { class: "help" }, subject.help) : null,
    subject.questions.map(draw),
    subject.plain ? h("div", { class: "subject-fields" }, grid(subject.plain)) : null,
    subject.fields.length ? moreSettings(view, subject, searching, leaves, [...(subject.moreQuestions || []).map(draw), grid(subject.fields)]) : null);
}

/** Draw the finer settings of a subject, folded, and say how many there are and how many are not at
 * their default. */
function moreSettings(view, subject, searching, leaves, body) {
  const { h } = view.dom;
  const fields = offeredFields(subject.fields, view.notHere);
  const count = (subject.moreQuestions || []).length + fields.length;
  const notDefault = offeredFields(foldedPaths(subject), view.notHere)
    .filter((path) => leaves[path] && !sameValue(getPath(view.draft, path), leaves[path].default)).length;
  const named = fields.some((path) => leaves[path]?.ortho4xp);
  return foldable(view, subject.id, { class: "more-settings" }, [
    h("span", { class: "more-title" }, t("settings.more")), " ", h("span", { class: "more-count" }, String(count)),
    notDefault ? h("span", { class: "choice-tag" }, t("settings.more_not_default", { n: notDefault })) : null,
  ], h("div", { class: "more-body" }, named ? h("p", { class: "help more-lead" }, t("settings.more_lead")) : null, body), searching);
}

const titleOf = (subject) => subject.title ?? tOpt(`settings.s.${subject.id}`);

/** Return the subjects to list. The settings no longer offered come last, if some were set by hand. */
function subjectsShown(view) {
  const retired = retiredShown(view.draft, view.schema);
  if (!retired.length) return SUBJECTS;
  return [...SUBJECTS, { id: "retired", title: t("settings.x.group_retired"), help: t("settings.x.retired_help"), questions: [], plain: retired, fields: [] }];
}

function currentSubject(view) {
  const all = subjectsShown(view);
  return all.find((s) => s.id === view.subject) || all[0];
}

/** Draw the subject chosen, or every subject during a search. */
export function subjectSections(view, searching) {
  return (searching ? subjectsShown(view) : [currentSubject(view)]).map((s) => section(view, s, searching));
}

function listButtons(view, searching) {
  const { h } = view.dom;
  const current = currentSubject(view);
  return subjectsShown(view).map((s) => h("button", {
    type: "button",
    class: s.id === "computer" ? "subject-link is-apart" : "subject-link",
    "aria-current": !searching && s === current ? "true" : null,
    dataset: { focusKey: `s:subject-${s.id}` },
    onclick: () => view.chooseSubject(s.id),
  }, h("span", { class: "subject-name" }, titleOf(s)), h("span", { class: "subject-now" }, subjectSummary(s.id, view.draft, view))));
}

function presets(view) {
  const { h } = view.dom;
  const current = PRESETS.find((p) => p.id === matchingPreset(view.draft));
  return [
    h("p", { class: "presets-title" }, t("settings.presets")),
    h("div", { class: "preset-list" }, PRESETS.map((p) => h("button", {
      type: "button",
      class: "preset",
      "aria-pressed": String(p === current),
      dataset: { focusKey: `s:preset-${p.id}` },
      onclick: () => {
        applyPreset(view.draft, p.id);
        view.changed(t("settings.preset.applied", { name: p.name() }));
      },
    }, h("span", { class: "preset-name" }, p.name()), h("span", { class: "preset-text" }, p.text())))),
    h("p", { class: "help presets-status" }, current ? t("settings.preset.matches", { name: current.name() }) : t("settings.preset.custom")),
  ];
}

/** The text a question or a field is searched by. */
export const searchedText = (box) => `${box.textContent} ${box.dataset.search || ""}`;

/** Hide the questions and fields that do not match the search, and count those that do. */
function filter(pane, words) {
  const boxes = [...pane.querySelectorAll(".question, .gen-field")];
  for (const box of boxes) box.hidden = !matchesSearch(searchedText(box), words);
  for (const group of pane.querySelectorAll(".subject-fields, .more-settings, .subject")) {
    group.hidden = ![...group.querySelectorAll(".question, .gen-field")].some((box) => !box.hidden);
  }
  return { shown: boxes.filter((box) => !box.hidden).length, total: boxes.length };
}

/**
 * Draw the screen in ``parts`` (root, presets, list, pane, note) from ``view``. Each part is drawn
 * apart and only what differs is put in, so that the screen does not flash, and the focus and the
 * scroll stay where they were.
 */
export function renderSubjects(parts, view) {
  const words = searchWords(view.search || "");
  const searching = words.length > 0;
  const focused = parts.root.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
  const scroll = keptScroll();
  const put = (box, nodes, finish = null) => {
    const fresh = box.cloneNode(false);
    fresh.append(...nodes);
    const result = finish?.(fresh);
    view.dom.morph(box, fresh);
    return result;
  };
  put(parts.presets, presets(view));
  put(parts.list, listButtons(view, searching));
  const found = put(parts.pane, subjectSections(view, searching), searching ? (fresh) => filter(fresh, words) : null);
  parts.presets.hidden = searching;
  parts.note.hidden = !searching;
  parts.note.classList.toggle("is-warn", searching && !found.shown);
  if (searching) parts.note.textContent = found.shown ? t("settings.search_found", { n: found.shown, total: found.total }) : t("settings.search_none");
  if (focused && document.activeElement?.dataset?.focusKey !== focused) {
    parts.root.querySelector(`[data-focus-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  }
  scroll?.restore();
}
