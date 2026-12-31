// OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
// Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
/**
 * Draw many polygons as one path on the Plan's map. Only those near the view are placed, so that
 * thousands of zones do not slow the map down.
 */

const MARGIN = 0.15; // of the ground drawn, added on each side to be ready for a short pan
const known = new WeakMap(); // ring -> its points and bounds in the map's pixels at zoom 0
let Polygons = null;

/** Return a ring of [lon, lat] in the map's pixels at zoom 0, `{xy, box: [west, north, east, south]}`. */
function atZoomZero(ring) {
  let got = known.get(ring);
  if (!got) {
    const { L } = window;
    const xy = new Float64Array(ring.length * 2);
    const box = [Infinity, Infinity, -Infinity, -Infinity];
    ring.forEach(([lon, lat], i) => {
      const { x, y } = L.CRS.EPSG3857.latLngToPoint(L.latLng(lat, lon), 0);
      xy[2 * i] = x;
      xy[2 * i + 1] = y;
      box[0] = Math.min(box[0], x);
      box[1] = Math.min(box[1], y);
      box[2] = Math.max(box[2], x);
      box[3] = Math.max(box[3], y);
    });
    got = { xy, box };
    known.set(ring, got);
  }
  return got;
}

/** Return the points of a ring at a zoom, without those that fall on the pixel of the one before. */
function onScreen(xy, scale, origin) {
  const points = [];
  let [lastX, lastY] = [NaN, NaN];
  for (let i = 0; i < xy.length; i += 2) {
    const x = Math.round(xy[i] * scale) - origin.x;
    const y = Math.round(xy[i + 1] * scale) - origin.y;
    if (x === lastX && y === lastY) continue;
    points.push(new window.L.Point(x, y));
    [lastX, lastY] = [x, y];
  }
  return points;
}

function polygonsClass() {
  const { L } = window;
  return L.Polygon.extend({
    initialize(polygons, options) {
      L.Polygon.prototype.initialize.call(this, [], options);
      this._polygons = polygons;
    },
    /** Forget the points when the zoom changes. The `_update` that follows places them again. */
    _project() {
      this._near = null;
    },
    _update() {
      if (!this._map) return;
      const scale = this._map.getZoomScale(this._map.getZoom(), 0);
      const { x, y } = this._map.getPixelOrigin();
      const { min, max } = this._renderer._bounds; // the view and a little around it
      const drawn = [min.x + x, min.y + y, max.x + x, max.y + y].map((v) => v / scale);
      const near = this._near;
      if (!near || drawn[0] < near[0] || drawn[1] < near[1] || drawn[2] > near[2] || drawn[3] > near[3]) {
        this._place(drawn, scale);
      }
      L.Polygon.prototype._update.call(this);
    },
    _place([west, north, east, south], scale) {
      const [w, h] = [(east - west) * MARGIN, (south - north) * MARGIN];
      const near = [west - w, north - h, east + w, south + h];
      const origin = this._map.getPixelOrigin();
      const bounds = L.bounds([]);
      this._near = near;
      this._rings = [];
      for (const rings of this._polygons) {
        const { box } = atZoomZero(rings[0]);
        if (box[0] > near[2] || box[2] < near[0] || box[1] > near[3] || box[3] < near[1]) continue;
        for (const ring of rings) {
          this._rings.push(onScreen(atZoomZero(ring).xy, scale, origin));
        }
        bounds.extend([box[0] * scale - origin.x, box[1] * scale - origin.y]);
        bounds.extend([box[2] * scale - origin.x, box[3] * scale - origin.y]);
      }
      this._pxBounds = this._rings.length ? bounds : null;
    },
  });
}

/** Return a Leaflet layer that draws `polygons`, each a list of rings of [lon, lat], as one path. */
export function polygonsPath(polygons, options) {
  Polygons ||= polygonsClass();
  return new Polygons(polygons, options);
}

/** Return the renderer of a pane, which draws its paths `frames` frames after the map stops: the
 * map jolts when all its panes are drawn in the same frame. */
export function lateRenderer(pane, frames) {
  const { L } = window;
  const Late = L.SVG.extend({
    getEvents() {
      const events = { moveend: this._later, movestart: this._cancel };
      return { ...L.SVG.prototype.getEvents.call(this), ...events };
    },
    _cancel() {
      cancelAnimationFrame(this._frame);
    },
    _later() {
      this._cancel();
      let left = frames;
      const step = () => {
        left -= 1;
        if (left) this._frame = requestAnimationFrame(step);
        else this._update();
      };
      this._frame = requestAnimationFrame(step);
    },
  });
  return new Late({ pane });
}
