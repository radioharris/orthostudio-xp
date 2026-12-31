// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
// The test of the photo sources on Live's tab: which ones answer this computer, and how fast. The
// engine tests one source at a time (orthostudio/live/api.py), so that none slows another.

import { t } from "./strings.js";

const $ = (id) => document.getElementById(id);

/** The rows of the test, the fastest first: `top`, the chosen source with those of the whole world
 * and the pilot's own, and `countries`, the others. `result` is null until a source is tested. */
export function testRows(providers, chosen, results) {
  const LAST = ["no_photo", "refused", "silent"];
  const rank = ({ result }) => (result ? 1 + LAST.indexOf(result.answer) : LAST.length + 1);
  const rows = providers
    .map((p) => ({ p, chosen: p.code === chosen, result: results.get(p.code) ?? null }))
    .sort((a, b) => rank(a) - rank(b) || (b.result?.mb_s ?? 0) - (a.result?.mb_s ?? 0));
  const isTop = (row) => row.chosen || !row.p.extent || row.p.custom;
  return { top: rows.filter(isTop), countries: rows.filter((row) => !isTop(row)) };
}

/** What stands above the rows of `top`: `text`, and whether it is a `warning`, the chosen source
 * refusing this connection or not answering. */
export function testNote(top, label) {
  const tested = top.filter((row) => row.result);
  const all = tested.length === top.length;
  if (top.every((row) => row.result?.answer === "silent")) return { text: t("source.test_none"), warning: true };
  const chosen = tested.find((row) => row.chosen);
  const trouble = { refused: "source.test_refuses", silent: "source.test_silent" }[chosen?.result.answer];
  if (!trouble) return { text: t(all ? "source.test_done" : "source.test_choose"), warning: false };
  const best = tested.find((row) => row.result.mb_s !== undefined);
  const next = best ? t("source.test_take", { provider: label(best.p) }) : all ? "" : t("source.test_others");
  return { text: `${t(trouble, { provider: label(chosen.p) })} ${next}`.trim(), warning: true };
}

/** The gauge button, the line it gives under the source chosen, and the window that lists them all.
 * `providers()` and `chosen()`: the sources and the code of the one chosen; `choose(code)`: a row
 * clicked; `label(p)`: a source's name; `place()`: where the map is, [lat, lon] or null; `ask` and
 * `number`: the page's way to open a window and to write a figure. */
export function createSourceTest({ api, ask, providers, chosen, choose, label, place, number }) {
  const results = new Map();
  const waiting = new Set(); // the codes to test, the first one being tested
  const list = $("source-test");
  let asked = false; // the line under the source chosen, until its cross closes it
  let idle = false; // whether Live is stopped
  let running = false; // whether a loop takes the codes in turn
  let problem = "";

  async function test(codes) {
    codes.forEach((code) => waiting.add(code));
    draw();
    if (running) return; // the test under way takes them in turn
    running = true;
    problem = "";
    const at = place();
    for (const code of waiting) {
      try {
        const result = await api("sources/test", { method: "POST", body: { code, at } });
        if (idle) results.set(code, result);
      } catch (error) {
        if (idle) problem = error.message;
        waiting.clear();
      }
      waiting.delete(code);
      draw();
    }
    running = false;
  }

  function part(tag, kind, text) {
    const el = document.createElement(tag);
    el.className = kind;
    el.textContent = text;
    return el;
  }

  /** A result in words: its answer, then its figures when it has some. */
  function said(result) {
    if (!result) return [];
    const { answer, ms, mb_s: rate } = result;
    const words = [part("span", `source-test-answer is-${answer}`, t(`source.answer.${answer}`))];
    if (rate !== undefined) words.push(part("span", "source-test-pace num", t("source.test_pace", { ms: number(ms), mbs: number(rate, rate < 10 ? 1 : 0) })));
    return words;
  }

  function line(row) {
    const el = part("div", "source-test-row", "");
    el.classList.toggle("is-chosen", row.chosen);
    const take = part("button", "source-test-take", "");
    take.type = "button";
    take.dataset.keep = `take ${row.p.code}`;
    take.setAttribute("aria-pressed", String(row.chosen));
    take.addEventListener("click", () => choose(row.p.code));
    const name = part("span", "source-test-name", label(row.p));
    if (row.chosen) name.append(part("span", "source-test-chosen", t("source.test_chosen")));
    take.append(name, ...said(row.result).reverse());
    const [now] = waiting; // the one being tested
    const waits = waiting.has(row.p.code);
    const again = part("button", "btn btn-icon source-test-again", "");
    again.append(row.p.code === now ? part("span", "spinner", "") : waits ? "…" : part("span", "icon icon-gauge", ""));
    again.type = "button";
    again.dataset.keep = `test ${row.p.code}`;
    again.setAttribute("aria-disabled", String(waits)); // disabled, it would lose the focus
    again.title = t("source.test_one", { provider: label(row.p) });
    again.setAttribute("aria-label", again.title);
    again.addEventListener("click", () => test([row.p.code]));
    el.append(take, again);
    return el;
  }

  function draw() {
    const testing = waiting.size > 0;
    for (const [id, title] of [["source-test-btn", "source.test_hint"], ["source-list-btn", "source.test_title"]]) {
      $(id).disabled = !idle;
      $(id).title = t(idle ? title : "source.test_running");
    }
    $("source-test-btn").setAttribute("aria-disabled", String(testing));
    const { top, countries } = testRows(providers(), chosen(), results);
    const note = problem ? { text: problem, warning: true } : testNote(top, label);
    const under = waiting.has(chosen()) ? [t("source.testing")] : note.warning ? [note.text] : said(results.get(chosen()));
    $("source-test-line").hidden = !asked || !under.length;
    $("source-test-line").classList.toggle("is-warn", note.warning && !waiting.has(chosen()));
    $("source-test-said").replaceChildren(...under);
    if (!list.open) return;
    const focused = document.activeElement?.dataset.keep;
    $("source-test-all").setAttribute("aria-disabled", String(testing));
    $("source-test-note").textContent = note.text;
    $("source-test-note").classList.toggle("is-warn", note.warning);
    $("source-test-rows").replaceChildren(...top.map(line));
    $("source-test-countries").hidden = !countries.length;
    $("source-test-countries-title").textContent = `${t("source.group_country")} (${number(countries.length)})`;
    $("source-test-countries-rows").replaceChildren(...countries.map(line));
    if (focused) list.querySelector(`[data-keep="${CSS.escape(focused)}"]`)?.focus();
  }

  $("source-test-btn").addEventListener("click", () => {
    if (waiting.size) return;
    asked = true;
    test([chosen()]);
  });
  $("source-test-line-close").addEventListener("click", () => {
    asked = false;
    draw();
    $("source-test-btn").focus(); // the cross goes with its line
  });
  $("source-list-btn").addEventListener("click", () => {
    ask(list);
    draw();
  });
  $("source-test-close").addEventListener("click", () => list.close());
  $("source-test-all").addEventListener("click", () => {
    if (waiting.size) return;
    const { top, countries } = testRows(providers(), chosen(), results);
    const rows = $("source-test-countries").open ? [...top, ...countries] : top;
    test(rows.map((row) => row.p.code));
  });

  return {
    draw,
    /** At each status: the results leave the page when Live starts, as the source is locked. */
    update(isIdle) {
      if (isIdle === idle) return;
      idle = isIdle;
      if (!idle) {
        asked = false;
        problem = "";
        waiting.clear();
        results.clear();
        list.close();
      }
      draw();
    },
  };
}
