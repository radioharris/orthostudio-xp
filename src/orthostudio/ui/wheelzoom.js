// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
/**
 * The maps' zoom with a wheel or two fingers, Build's (map.js) and Live's (live/basemap.js).
 * Leaflet's own goes level by level, each with its animation: here the zoom follows the fingers
 * and stops where they stop, between two levels too.
 */

const GLIDE_MS = 60; // the pace of the glide: longer is softer, shorter is closer to the fingers
const DONE = 0.002; // of a level: nothing moves any more
const LEVEL_PX = 180; // the fingers' way for one level
const PINCH_PX = 100 * Math.LN2; // the same for a pinch: the map grows as the fingers part
const MAC_STEP_PX = 4; // a Mac sends a mouse's wheel in steps of nearly this, fingers in whole pixels

/** Return true for a notch of a mouse's wheel, false for fingers. */
function isNotch({ deltaMode, deltaY, wheelDeltaY, ctrlKey }, mac) {
  if (deltaMode !== 0) return true; // in lines or pages: Firefox, when deltaMode is read first
  if (ctrlKey) return false; // a pinch
  if (!mac) return wheelDeltaY % 120 === 0;
  const steps = Math.round(deltaY / MAC_STEP_PX);
  return steps !== 0 && !Number.isInteger(deltaY) && Math.abs(deltaY / MAC_STEP_PX - steps) < 0.01;
}

/** Return the levels a wheel's event asks for, one at most, more than 0 to come closer. */
export function wheelLevels(ev, mac) {
  if (isNotch(ev, mac)) return -Math.sign(ev.deltaY);
  return Math.max(-1, Math.min(1, -ev.deltaY / (ev.ctrlKey ? PINCH_PX : LEVEL_PX)));
}

/** Put it in place of `map`'s own `scrollWheelZoom`, turned on and off as that one is. */
export function bindWheelZoom(map) {
  const { Browser, DomEvent, Handler } = window.L;
  const within = (zoom) => Math.max(map.getMinZoom(), Math.min(map.getMaxZoom(), zoom));
  map._limitZoom = within; // keep a zoom between two levels when the map is panned
  let frame = 0; // the glide's next frame, 0 at rest
  let target = 0;
  let shown = 0; // the zoom of the last frame
  let last = 0; // its time
  let point = null; // the pointer, and the place to hold under it
  let place = null;

  const stop = () => {
    if (!frame) return;
    cancelAnimationFrame(frame);
    frame = 0;
    map._moveEnd(true);
  };
  const step = (now) => {
    if (map.getZoom() !== shown) return stop(); // the page itself went elsewhere
    const left = target - shown;
    const done = Math.abs(left) < DONE;
    shown = done ? target : shown + left * (1 - Math.exp(-Math.max(now - last, 0) / GLIDE_MS));
    last = now;
    const fromCenter = point.subtract(map.getSize().divideBy(2));
    const center = map.unproject(map.project(place, shown).subtract(fromCenter), shown);
    map._move(map._limitCenter(center, shown, map.options.maxBounds), shown, { pinch: true, round: false });
    if (done) stop();
    else frame = requestAnimationFrame(step);
  };
  const wheel = (ev) => {
    DomEvent.stop(ev);
    const levels = wheelLevels(ev, Browser.mac);
    if (!levels || map._animatingZoom) return; // the + and - buttons finish first
    point = map.mouseEventToContainerPoint(ev);
    place = map.containerPointToLatLng(point);
    if (!frame) {
      map._stop();
      shown = target = map.getZoom();
      last = performance.now();
      map._moveStart(true, false);
      frame = requestAnimationFrame(step);
    }
    target = within(target + levels);
  };
  const Smooth = Handler.extend({
    addHooks() {
      DomEvent.on(map.getContainer(), "wheel", wheel);
      map.on("dragstart zoomanim unload", stop);
    },
    removeHooks() {
      DomEvent.off(map.getContainer(), "wheel", wheel);
      map.off("dragstart zoomanim unload", stop);
      stop();
    },
  });
  map.on("zoom zoomend", () => {
    map.getContainer().classList.toggle("is-between-levels", !Number.isInteger(map.getZoom()));
  });
  map.scrollWheelZoom.disable();
  map.scrollWheelZoom = new Smooth(map).enable();
}
