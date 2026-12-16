# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The Settings screen by subject offers what the old layout offers: every setting, answer, limit
and text, and each control writes the same thing. The two screens share no drawing code, so both
are drawn here, under node, on a small stand-in for the page."""

from __future__ import annotations

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

import orthostudio.ui
from orthostudio.config import Settings, leaf_properties
from orthostudio.config.schema import settings_schema

UI = Path(orthostudio.ui.__file__).parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

PAGE = """
class Node {
  constructor(tag) {
    Object.assign(this, { tagName: tag.toUpperCase(), childNodes: [], attrs: {} });
    Object.assign(this, { dataset: {}, on: {} });
    this.classList = { add() {}, remove() {}, contains: () => false, toggle() {} };
  }
  append(...kids) { this.childNodes.push(...kids); }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(name, fn) { this.on[name] = fn; }
  querySelectorAll() { return []; }
  closest() { return null; }
  get type() { return this.attrs.type ?? (this.tagName === 'SELECT' ? 'select-one' : 'text'); }
  get textContent() { return this.text ?? this.childNodes.map((c) => c.textContent).join(''); }
  set textContent(text) { this.childNodes = [document.createTextNode(String(text))]; }
}
globalThis.Node = Node;
globalThis.Image = class { addEventListener() {} };
globalThis.document = {
  documentElement: {}, querySelectorAll: () => [], getElementById: () => null,
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => Object.assign(new Node('#text'), { text }),
};
const S = await import('./settings.js');
const B = await import('./subjects.js');
const { h } = await import('./dom.js');
const { setLanguage } = await import('./i18n.js');
setLanguage('en');
const clear = (box) => { box.childNodes = []; return box; };
const walk = (node, see) => { see(node); for (const c of node.childNodes || []) walk(c, see); };
const viewOf = (draft, more = {}) => ({
  dom: { h, clear }, draft, schema: INPUT.schema, providers: INPUT.providers, platform: 'darwin',
  home: '/h/.orthostudio', xplane: { detected: true, path: '/X-Plane 12', others: ['/Other'] },
  dataDir: { path: '/h/.orthostudio', chosen: false, present: true },
  patches: { exists: true, tiles: {} },
  reveal: { label: 'Show', open() {} }, chooseFolder: async () => null, changed() {},
  photoSample: () => null, isOpen: () => false, keepOpen() {}, chooseSubject() {}, ...more,
});
const draw = (draft, layout, searching = true) => {
  const box = new Node('div');
  if (layout === 'old') {
    const names = ['presets', 'questions', 'experts'];
    const parts = Object.fromEntries(names.map((n) => [n, new Node('div')]));
    S.renderSettingsView(parts, viewOf(draft));
    box.append(parts.questions, parts.experts);
  } else if (searching) box.append(...B.subjectSections(viewOf(draft), true));
  else {
    for (const id of [...B.SUBJECTS.map((s) => s.id), 'retired']) {
      box.append(...B.subjectSections({ ...viewOf(draft), subject: id }, false));
    }
  }
  return box;
};
// the key of a control by subject, from its key in the old layout
const KEYS = {
  'q:xplane': 's:xplane-dir', 'q:xplane-choose': 's:xplane-dir-choose',
  'q:data': 's:data-dir', 'q:data-choose': 's:data-dir-choose', 'q:simbrief': 's:simbrief-name',
  'x:coast.three_steps': 's-coast-other:3steps', 'x:advanced.use_masks_for_inland': 's-lakes:fade',
  'q-coast:soft': 's-coast-other:soft', 'q-coast:3steps': 's-coast-other:3steps',
};
const keyNow = (key) => KEYS[key]
  ?? key.replace('q:expert.photo_', 's:slider-').replace(/^q-/, 's-').replace(/^[qx]:/, 's:');
const controls = (box) => {
  const out = {};
  walk(box, (n) => {
    if (!['INPUT', 'SELECT', 'BUTTON'].includes(n.tagName)) return;
    const { type, min, max, step, placeholder, maxlength, disabled } = { type: n.type, ...n.attrs };
    const options = n.childNodes.map((o) => [o.attrs.value, o.textContent]);
    const shown = { value: n.value, checked: n.checked, options };
    const limits = { min, max, step, placeholder, maxlength, disabled };
    out[n.dataset.focusKey] = { type, ...limits, ...shown };
  });
  return out;
};
const texts = (box) => {
  const out = new Set();
  walk(box, (n) => {
    if (n.tagName === '#TEXT' && n.text.trim()) out.add(n.text.trim());
  });
  return [...out];
};
const find = (box, key) => {
  let hit = null;
  walk(box, (n) => { if (n.dataset?.focusKey === key) hit = n; });
  if (!hit) throw new Error(`no control ${key}`);
  return hit;
};
const fire = (box, key, value) => {
  const control = find(box, key);
  if (control.type === 'radio') control.checked = true;
  else if (control.type === 'checkbox') control.checked = value;
  else control.value = value;
  control.on.input?.();
  control.on.change();
};
"""


def _run(body: str, **data: Any) -> Any:
    document = {
        "schema": settings_schema(),
        "providers": json.loads((UI / "mock" / "providers.json").read_text(encoding="utf-8")),
        "settings": Settings().model_dump(mode="json"),
        **data,
    }
    script = (
        f"const INPUT = {json.dumps(document)};{PAGE}"
        f"const result = await (async () => {{ {body} }})();"
        "process.stdout.write(JSON.stringify(result));"
    )
    out = subprocess.run(
        [str(NODE), "--input-type=module"],
        input=script,
        cwd=UI,
        capture_output=True,
        encoding="utf-8",
    )
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout)


def _settings(**changes: Any) -> dict[str, Any]:
    """The default settings with ``path__to__leaf=value`` changes."""
    doc = Settings().model_dump(mode="json")
    for path, value in changes.items():
        *parents, leaf = path.split("__")
        at = doc
        for key in parents:
            at = at[key]
        at[leaf] = value
    Settings.model_validate(doc)  # a state the engine takes
    return doc


STATES = {
    "defaults": _settings(),
    "own file and colours": _settings(
        essential__relief__source="file",
        essential__relief__file="/relief/N47E011.tif",
        essential__photo_look="custom",
    ),
    "set by hand": _settings(
        advanced__ratio_water_pct=40,
        essential__coast_transition={"profile": "rocks", "width_m": 75},
        essential__zoom_level=19,
        essential__airports__mode="existing",
    ),
    "rivers keep their water": _settings(
        essential__coast_transition={"profile": "soft", "width_m": 200}
    ),
    "three steps": _settings(
        essential__coast_transition={"profile": "3steps", "width_m": [20, 50, 30]}
    ),
    "no longer offered": _settings(advanced__ratio_bathy=0.5, expert__mesh_zl=17),
}

# The controls asked in other words by subject, compared by what they write.
REWORDED = {
    "x:coast.three_steps",
    "x:advanced.use_masks_for_inland",
    "q-coast:soft",
    "q-coast:3steps",
}
# The controls with a shorter label or placeholder by subject.
SHORTENED = {"q:xplane-choose", "q:data", "q:data-choose"}


@pytest.mark.parametrize("state", STATES)
def test_every_control_of_the_old_layout_is_in_the_new_one(state: str) -> None:
    got = _run(
        "const old = controls(draw(structuredClone(INPUT.state), 'old'));"
        "const now = controls(draw(structuredClone(INPUT.state), 'subjects'));"
        "return Object.entries(old).map(([key, was]) => [key, was, now[keyNow(key)] ?? null]);",
        state=STATES[state],
    )
    assert len(got) > 75
    for key, was, now in got:
        if key in REWORDED:
            assert now is not None, key
        elif key in SHORTENED:
            assert {**now, "options": None, "placeholder": None} == {
                **was,
                "options": None,
                "placeholder": None,
            }, key
        else:
            assert now == was, key


@pytest.mark.parametrize("state", STATES)
def test_a_control_writes_the_same_thing_in_both_layouts(state: str) -> None:
    """Each control is used in both layouts, each time from the same settings, with every answer of
    a list and with values a field must refuse."""
    got = _run(
        "const values = (c) => c.type === 'checkbox' ? [!c.checked] : c.type === 'radio' ? [true]"
        "  : c.type === 'select-one' ? c.options.map(([value]) => value)"
        "  : c.type === 'number' ? ['3', '', 'x', '-2', '0.25'] : c.type === 'range' ? ['0.2']"
        "  : ['', '  /some/folder  ', '3, .for , 22001'];"
        "const use = (layout, key, value) => {"
        "  const draft = structuredClone(INPUT.state);"
        "  fire(draw(draft, layout), key, value);"
        "  return JSON.stringify(draft); };"
        "const out = {tried: 0, differ: []};"
        "const old = controls(draw(structuredClone(INPUT.state), 'old'));"
        "for (const [key, c] of Object.entries(old)) {"
        "  if (c.type === 'button' || INPUT.reworded.includes(key)) continue;"
        "  for (const value of values(c)) {"
        "    out.tried += 1;"
        "    const same = use('old', key, value) === use('subjects', keyNow(key), value);"
        "    if (!same) out.differ.push([key, value]);"
        "  }"
        "} return out;",
        state=STATES[state],
        reworded=sorted(REWORDED),
    )
    assert got["tried"] > 200
    assert got["differ"] == []


def test_every_text_of_the_old_layout_is_in_the_new_one() -> None:
    """Only the texts listed here are worded otherwise: the coast, the lakes, two answers of the
    relief, the folders, SimBrief and the titles of the old groups. The whole text of a relief
    shows once it is chosen."""
    reliefs = ("copernicus", "usgs", "usgs1", "canada", "south_america")
    got = _run(
        "const seen = {old: new Set(), subjects: new Set()};"
        "for (const state of INPUT.states) for (const layout of ['old', 'subjects'])"
        "  for (const text of texts(draw(state, layout, false))) seen[layout].add(text);"
        "const { t } = await import('./i18n.js');"
        "return {missing: [...seen.old].filter((text) => !seen.subjects.has(text)),"
        " reworded: INPUT.reworded.map((key) => t(key, INPUT.filled))};",
        states=[*STATES.values(), *(_settings(essential__relief__source=r) for r in reliefs)],
        filled={"formats": "APFS or Mac OS Extended", "path": "/h/.orthostudio"},
        reworded=[
            "settings.q.coast_soft",
            "settings.q.coast_3steps",
            "settings.x.three_steps",
            "settings.x.three_steps_hint",
            "settings.q.lakes_help",
            "settings.x.inland_masks",
            "settings.x.inland_masks_hint",
            "settings.q.relief_auto_note",
            "settings.q.relief_file",
            "settings.q.relief_file_note",
            "settings.q.xplane_help",
            "settings.q.xplane_choose",
            "settings.q.data",
            "settings.q.data_help",
            "settings.q.data_now_home",
            "settings.q.data_choose",
            "settings.q.data_kept",
            "settings.q.data_disk",
            "settings.q.data_outside",
            "settings.q.simbrief_help",
            "settings.q.simbrief_sent",
            "settings.x.group_look",
            "settings.x.group_objects",
            "settings.x.group_mapdata",
            "settings.x.group_app",
            "settings.x.group_roads",
        ],
    )
    # a question does not show its name in Ortho4XP
    assert sorted(got["missing"]) == sorted([*got["reworded"], "use_masks_for_inland"])


def test_a_search_finds_by_subject_what_it_finds_in_the_old_layout() -> None:
    """A setting is found by its name here and by its name in Ortho4XP, even the answers that show
    only once another one is chosen."""
    got = _run(
        "const boxes = (layout) => { const out = [];"
        "  walk(draw(INPUT.settings, layout), (n) => {"
        "    if (!/\\b(question|gen-field)( |$)/.test(n.className || '')) return;"
        "    out.push(layout === 'old' ? `${n.textContent} ${n.dataset.search || ''}`"
        "      : B.searchedText(n)); });"
        "  return out; };"
        "const old = boxes('old'); const now = boxes('subjects');"
        "const found = (list, query) => list.some((b) => S.matchesSearch(b, S.searchWords(query)));"
        "const leaves = Object.values(S.schemaLeaves(INPUT.schema));"
        "const { t } = await import('./i18n.js');"
        "const gone = INPUT.gone.map((key) => t(key));"
        "const shown = texts(draw(INPUT.settings, 'old')).filter((text) => !gone.includes(text));"
        "const plain = (text) => text.replace(/[^\\p{L}\\p{N}_' -]/gu, ' ');"
        "const words = shown.flatMap((text) => S.searchWords(plain(text)));"
        "const names = leaves.map((leaf) => leaf.ortho4xp).filter(Boolean);"
        "const asked = [...new Set([...names, ...words, ...INPUT.queries])];"
        "const before = asked.filter((q) => found(old, q));"
        "return {asked: before, lost: before.filter((q) => !found(now, q))};",
        # how to fill two fields that are now questions
        gone=["settings.x.three_steps_hint", "settings.x.inland_masks_hint"],
        queries=["three steps", "half-transparent"],
    )
    assert len(got["asked"]) > 300 and "use_masks_for_inland" in got["asked"]
    assert got["lost"] == []


def test_every_setting_has_one_subject() -> None:
    got = _run(
        "return {subjects: B.SUBJECTS.map((s) => B.subjectPaths(s)), retired: S.RETIRED,"
        " old: S.coveredPaths()};"
    )
    paths = [path for subject in got["subjects"] for path in subject]
    colours = {f"expert.photo_{name}" for name in ("brightness", "contrast", "saturation")}
    once = [path for path in paths if path not in colours]
    assert len(once) == len(set(once))
    assert sorted({*paths, *got["retired"]}) == got["old"] == sorted(leaf_properties())


def test_the_questions_asked_otherwise_write_the_same_settings() -> None:
    got = _run(
        "const d = structuredClone(INPUT.settings); const out = {};"
        "const ct = () => structuredClone(d.essential.coast_transition);"
        "const lakes = () => [d.advanced.use_masks_for_inland, d.advanced.ratio_water_pct];"
        "const set = (key, value) => fire(draw(d, 'subjects'), key, value);"
        "set('s-width:200'); out.wide = ct();"
        "set('s-coast:other'); out.other = ct();"
        "set('s-coast-other:3steps'); out.three = ct();"
        "set('s:coast-step-2', '250'); out.typed = ct();"
        "set('s:coast-step-1', '-5'); set('s:coast-step-3', ''); out.refused = ct();"
        "set('s-lakes:50'); out.share = lakes(); set('s-lakes:fade'); out.fade = lakes();"
        "set('s-lakes-band:10'); out.band = lakes();"
        "set('s-coast:sand'); out.sand = ct();"
        "out.bandGone = !('s-lakes-band:10' in controls(draw(d, 'subjects')));"
        "set('s-lakes:25'); out.back = lakes();"
        "set('s-relief:usgs'); out.relief = d.essential.relief.source; out.draft = d;"
        "return out;"
    )
    assert got["wide"] == {"profile": "sand", "width_m": 200}
    assert got["other"] == {"profile": "soft", "width_m": 200}
    assert got["three"] == {"profile": "3steps", "width_m": [100, 200, 100]}
    assert got["typed"] == got["refused"] == {"profile": "3steps", "width_m": [100, 250, 100]}
    assert (got["share"], got["fade"], got["band"]) == ([False, 50], [True, 50], [True, 10])
    assert got["sand"] == {"profile": "sand", "width_m": 100} and got["bandGone"]
    assert got["back"] == [False, 25] and got["relief"] == "usgs"
    Settings.model_validate(got["draft"])


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_list_says_every_answer_in_words(lang: str) -> None:
    """Whatever the settings, the list shows words and never a raw key."""
    got = _run(
        "setLanguage(INPUT.lang); const out = [];"
        "for (const state of INPUT.states) for (const s of B.SUBJECTS)"
        "  out.push(B.subjectSummary(s.id, state, viewOf(state)));"
        "return out;",
        lang=lang,
        states=[
            *STATES.values(),
            *(
                _settings(essential__relief__source=s)
                for s in ("copernicus", "usgs", "usgs1", "canada", "south_america", "vf30", "vf90")
            ),
            *(_settings(essential__overlays=o) for o in ("roads", "none")),
            *(_settings(essential__airports__mode=m) for m in ("on", "off")),
            _settings(advanced__use_masks_for_inland=True),
        ],
    )
    assert all(text and "settings." not in text and "{" not in text for text in got)


def test_the_old_layout_is_one_part_of_the_page() -> None:
    """One part holds all of the old layout, so that hiding it also takes it out of the app's own
    search (find.js). The profiles and Save stay for both."""
    within: dict[str, set[str]] = {}

    class Page(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.open: list[tuple[str, str]] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            name = dict(attrs).get("id") or ""
            within[name] = {id_ for _, id_ in self.open}
            if tag not in ("input", "br", "img", "meta", "link", "hr"):
                self.open.append((tag, name))

        def handle_endtag(self, tag: str) -> None:
            while self.open and self.open.pop()[0] != tag:
                pass

    Page().feed((UI / "index.html").read_text(encoding="utf-8"))
    for part in ("search", "presets", "questions", "experts", "expert-fields"):
        assert "settings-old" in within[f"settings-{part}"]
    for part in ("settings-profile", "settings-save", "settings-layout", "settings-subjects"):
        assert "settings-old" not in within[part]
        assert "settings-subjects" not in within[part]


def test_the_photo_colours_show_an_example_where_there_is_no_photo() -> None:
    """The preview shows the place, or an example when the place has no photo or the map is not
    there yet. An answer that changes nothing has no preview, and the old layout has no example."""
    got = _run(
        """
        const asked = [];
        const listeners = {};
        globalThis.Image = class {
          addEventListener(name, done) { (listeners[name] ??= []).push(done); }
          set src(url) { asked.push(url); }
        };
        const happen = (name) => {
          const all = listeners[name] || [];
          listeners.load = [];
          listeners.error = [];
          all.forEach((done) => done());
        };
        const pen = { drawImage() {}, getImageData: () => ({ data: [] }), putImageData() {} };
        Node.prototype.getContext = () => pen;
        const { colourPreview } = await import('./preview.js');
        const place = { url: '/sea', tile: '+39-019', lat: 39, lon: -19 };
        const colourWords = (look, sample) => {
          const draft = structuredClone(INPUT.settings);
          draft.essential.photo_look = look;
          const view = { ...viewOf(draft), photoSample: () => sample, subject: 'photos' };
          return texts(B.subjectSections(view, false)[0]).join(' ');
        };
        const out = {};
        const shows = (look, sample) => colourWords(look, sample).includes('With your answer');
        out.unchanged = [shows('as_delivered', place), asked.length];
        const box = colourPreview(h, place, { saturation: -0.5 }, { example: '/example' });
        happen('error');
        happen('load');
        out.sea = texts(box).join(' ');
        out.place = [];
        walk(box, (n) => {
          if (n.className?.includes('photo-where')) out.place.push(n.hidden);
        });
        out.asked = [...asked];
        out.no_map = shows('softer', null);
        const old = colourPreview(h, { ...place, url: '/ocean' }, { saturation: -0.5 });
        happen('error');
        out.old = [texts(old).join(' '), asked.at(-1), colourPreview(h, null, {})];
        return out;
        """
    )
    assert got["unchanged"] == [False, 0]
    assert got["asked"] == ["/sea", "/example"]
    assert "An example. Open Plan" in got["sea"]
    assert got["place"] == [True]  # the line on the place is hidden, the example is not there
    assert got["no_map"] is True
    assert "No image here for now" in got["old"][0] and got["old"][1:] == ["/ocean", None]
    assert (UI / "images" / "ground-example.jpg").is_file()
