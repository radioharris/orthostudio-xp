# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Adversarial fidelity review (P2a): the overlay's binary cut against a statement-by-statement
transcription of Ortho4XP ``build_overlay`` (``O4_Overlay_Utils.py:101-172``) run on the same
DSF's text, DSFTool's own where it runs here, and the wiring of the Ortho4XP ``ovl_exclude_pol``
/ ``ovl_exclude_net`` settings into ``osxp build``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from orthostudio.dsf.container import parse_dsf, properties
from orthostudio.errors import OsxpError
from orthostudio.overlays import overlay_dsf
from orthostudio.overlays.exclusions import (
    ALWAYS_EXCLUDED_POLYGONS,
    OverlayExclusions,
    resolve_polygon_exclusions,
)
from orthostudio.pipeline.build import BuildSpec, OverlayParams
from orthostudio.programs import executable_name
from test_live_xpmesh import POLYGON_DEFS, _names, _placed, xplane_square

# --------------------------------------------------------------------- transcription of Ortho4XP


def reference_select_overlays(text: str, ovl_exclude_pol: list, ovl_exclude_net: list) -> str:
    """``O4_Overlay_Utils.py:101-172`` on a text (line loop kept verbatim, ``f``/``g`` become
    lists)."""
    lines = iter(text.splitlines(keepends=True))
    out: list[str] = []

    def readline() -> str:
        return next(lines, "")

    line = readline()
    out.append("PROPERTY sim/overlay 1\n")
    pol_type = 0
    pol_dict: dict[int, str] = {}
    exclude_set_updated = False
    full_ovl_exclude_pol: set = set(ovl_exclude_pol)
    while line:
        if "PROPERTY" in line:
            out.append(line)
        elif "POLYGON_DEF" in line:
            pol_dict[pol_type] = line.split()[1]
            pol_type += 1
            out.append(line)
        elif "NETWORK_DEF" in line:
            out.append(line)
        elif "BEGIN_POLYGON" in line:
            if not exclude_set_updated:
                tmp: set = set()
                for item in full_ovl_exclude_pol:
                    if isinstance(item, int):
                        tmp.add(item)
                    elif isinstance(item, str):
                        if item and item[0] == "!":
                            item = item[1:]
                            tmp = tmp.union([k for k in pol_dict if item not in pol_dict[k]])
                        else:
                            tmp = tmp.union([k for k in pol_dict if item in pol_dict[k]])
                full_ovl_exclude_pol = tmp
                exclude_set_updated = True
            pol_type = int(line.split()[1])
            if pol_type not in full_ovl_exclude_pol:
                while line and ("END_POLYGON" not in line):
                    out.append(line)
                    line = readline()
                out.append(line)
            else:
                while line and ("END_POLYGON" not in line):
                    line = readline()
        elif "BEGIN_SEGMENT" in line:
            road_type = int(line.split()[2])
            if (
                road_type not in ovl_exclude_net
                and "" not in ovl_exclude_net
                and "*" not in ovl_exclude_net
            ):
                while line and ("END_SEGMENT" not in line):
                    out.append(line)
                    line = readline()
                out.append(line)
            else:
                while line and ("END_SEGMENT" not in line):
                    line = readline()
        line = readline()
    return "".join(out)


def as_text(data: bytes) -> str:
    """A DSF as DSFTool's text gives what Ortho4XP's step 4 reads of it: its properties, its
    polygon and road definitions, each polygon by its definition's index and parameter, each road
    chain by its subtype, their points; its objects as ``OBJECT`` lines."""
    dsf = parse_dsf(data)
    polygons = _names(dsf.find("DEFN/POLY").payload(data))
    lines = [f"PROPERTY {name} {value}" for name, value in properties(data, dsf)]
    lines += [f"POLYGON_DEF {name}" for name in polygons]
    lines += [f"NETWORK_DEF {name}" for name in _names(dsf.find("DEFN/NETW").payload(data))]
    for kind, name, param, points in _placed(data):
        if kind == "polygon":
            lines.append(f"BEGIN_POLYGON {polygons.index(name)} {param} 2")
            for winding in points:
                lines += ["BEGIN_WINDING", *(f"POLYGON_POINT {x} {y}" for x, y in winding)]
                lines.append("END_WINDING")
            lines.append("END_POLYGON")
        elif kind == "chain":
            (x0, y0, *_), *shape, (x1, y1, *_) = points
            lines.append(f"BEGIN_SEGMENT 0 {param} 0 {x0} {y0} 0")
            lines += [f"SHAPE_POINT {x} {y} 0" for x, y, *_ in shape]
            lines.append(f"END_SEGMENT 0 {x1} {y1} 0")
        else:
            lines.append(f"OBJECT {name} {points[0][0]} {points[0][1]} {points[0][2]}")
    return "".join(f"{line}\n" for line in lines)


SOURCE = xplane_square(defs=POLYGON_DEFS).data  # a beach, forests, a facade, an airport's border
ALWAYS = list(ALWAYS_EXCLUDED_POLYGONS)


def _osxp(data: bytes, **kw: object) -> str:
    return as_text(overlay_dsf(data, OverlayExclusions(**kw)).data)


@pytest.mark.parametrize(
    "pol, net",
    [
        ([0], []),
        ([], []),
        ([0, ".for"], [220]),
        (["!.for"], ["*"]),
        ([".fac", 3], [30]),
        ([""], []),
    ],
)
def test_the_cut_equals_the_ortho4xp_loop_when_objects_are_dropped(pol: list, net: list) -> None:
    """With ``keep_objects=False`` and a source without ``sim/overlay``, OrthoStudio XP's binary
    cut keeps what Ortho4XP keeps of the same DSF's text for every exclusion grammar form (index,
    substring, ``!``, ``""``, ``"*"``, road type), the airport borders apart."""
    reference = reference_select_overlays(as_text(SOURCE), [*pol, *ALWAYS], net)
    ours = _osxp(SOURCE, ovl_exclude_pol=pol, ovl_exclude_net=net, keep_objects=False)
    assert ours == reference
    assert "BEGIN_POLYGON" in as_text(SOURCE) and "BEGIN_SEGMENT" in as_text(SOURCE)


def _dsftool() -> Path:
    """The checkout's DSFTool for this platform (``native/dsftool``), the test skipped where it
    does not run."""
    sub = {"darwin": "mac", "win32": "win"}.get(sys.platform, "lin")
    tool = Path(__file__).resolve().parents[1] / "native" / "dsftool" / sub
    tool /= executable_name("DSFTool")
    try:
        subprocess.run([str(tool), "--version"], capture_output=True, timeout=30, check=False)
    except OSError:
        pytest.skip("DSFTool does not run here")
    return tool


def test_dsftool_reads_the_cut_as_the_ortho4xp_loop_keeps_dsftool_s_text(tmp_path: Path) -> None:
    """DSFTool's text of the overlay, line for line, is what the Ortho4XP loop keeps of DSFTool's
    text of the square with Build's default exclusions, the airport borders with them; the objects
    Build keeps besides (D3) are the square's, DSFTool reading them back too."""
    tool = _dsftool()
    texts = {}
    for name, data in (("square", SOURCE), ("overlay", overlay_dsf(SOURCE).data)):
        (tmp_path / f"{name}.dsf").write_bytes(data)
        subprocess.run(
            [str(tool), "--dsf2text", f"{name}.dsf", f"{name}.txt"],
            cwd=tmp_path,
            capture_output=True,
            check=True,
        )
        texts[name] = (tmp_path / f"{name}.txt").read_text()
    square = texts["square"].splitlines()
    header = ("#", "800", "DIVISIONS")
    overlay = [
        ln
        for ln in texts["overlay"].splitlines()
        if ln not in ("", "A", "I", "DSF2TEXT") and not ln.startswith(header)  # A on macOS, I else
    ]
    defs = [ln.split(" ", 1)[1] for ln in square if ln.startswith("POLYGON_DEF ")]
    out = sorted(resolve_polygon_exclusions(defs, OverlayExclusions().ovl_exclude_pol))
    reference = reference_select_overlays(texts["square"], out, []).splitlines()
    assert [ln for ln in overlay if not ln.startswith("OBJECT")] == reference
    objects = [ln for ln in square if ln.startswith("OBJECT")]
    assert [ln for ln in overlay if ln.startswith("OBJECT")] == objects
    assert {ln.split()[0] for ln in overlay} >= {"OBJECT", "BEGIN_POLYGON", "BEGIN_SEGMENT"}


def test_the_airport_borders_go_whatever_the_settings_say() -> None:
    """``apt_border_<climate>.lin`` feathers the edge of X-Plane's airport grass into the
    terrain; copied over a photograph it is a painted outline round every airfield, which no user
    could guess to exclude. Ortho4XP kept it; it goes even when the exclusion list is empty."""
    for asked in ([], [0], ["lib/g12/beaches.bch"], [2]):
        ours = _osxp(SOURCE, ovl_exclude_pol=asked)
        assert "BEGIN_POLYGON 3 " not in ours, asked  # the border, definition 3
        assert "BEGIN_POLYGON 1 " in ours  # the rest of the overlay is untouched
    assert "BEGIN_POLYGON 3 " in reference_select_overlays(as_text(SOURCE), [], [])


def test_default_keeps_objects_where_ortho4xp_dropped_them() -> None:
    """Documented deviation D3: the default ``keep_objects=True`` keeps the objects and their
    definitions; Ortho4XP dropped them. The XP12 Global Scenery tiles sampled hold 0 objects, so a
    comparison on them cannot see it; a source with objects gives a different overlay DSF than
    Ortho4XP."""
    reference = reference_select_overlays(as_text(SOURCE), [0, *ALWAYS], [])
    ours = _osxp(SOURCE, ovl_exclude_pol=[0])
    extra = [ln for ln in ours.splitlines() if ln not in reference.splitlines()]
    assert extra and all(ln.startswith("OBJECT lib/fake/thing.obj ") for ln in extra)
    made = overlay_dsf(SOURCE, OverlayExclusions(ovl_exclude_pol=[0]))
    dsf = parse_dsf(made.data)
    assert dsf.find("DEFN/OBJT").payload(made.data) == b"lib/fake/thing.obj\0"


def test_source_sim_overlay_property_is_dropped_where_ortho4xp_copied_it() -> None:
    """D4: a source ``sim/overlay 0`` property is copied by Ortho4XP (substring match) and
    dropped by OrthoStudio XP, ``sim/overlay 1`` first; DSFTool would otherwise see the property
    twice."""
    src = xplane_square(props="sim/overlay\x000\x00").data
    reference = reference_select_overlays(as_text(src), [0], [])
    ours = _osxp(src, ovl_exclude_pol=[0], ovl_exclude_net=[], keep_objects=False)
    assert reference.count("PROPERTY sim/overlay") == 2
    assert ours.count("PROPERTY sim/overlay") == 1 and ours.startswith("PROPERTY sim/overlay 1\n")


def test_by_name_default_equals_index_0_only_when_definition_0_is_the_beaches() -> None:
    """D7: the OrthoStudio XP default excludes ``lib/g12/beaches.bch`` by name. On a source whose
    definition 0 is not the beaches (an HD mesh, an XP11 source with another order) the two defaults
    diverge: Ortho4XP ``[0]`` drops definition 0, OrthoStudio XP drops the beaches wherever
    they are."""
    swapped = xplane_square(defs=[POLYGON_DEFS[1], POLYGON_DEFS[0], *POLYGON_DEFS[2:]]).data
    reference = reference_select_overlays(as_text(swapped), [0], [])
    ours = _osxp(swapped, keep_objects=False)  # default ovl_exclude_pol (by name)
    assert "BEGIN_POLYGON 0 " not in reference and "BEGIN_POLYGON 1 " in reference
    assert "BEGIN_POLYGON 0 " in ours and "BEGIN_POLYGON 1 " not in ours
    assert _osxp(SOURCE, ovl_exclude_pol=[0]) == _osxp(SOURCE)  # the beaches first: the same


# ------------------------------------------------------- wiring of the Ortho4XP settings in build


def _spec(tmp_path: Path, **config: object) -> BuildSpec:
    from orthostudio.model import TileRef

    return BuildSpec(TileRef(43, 5), "BI", 14, tmp_path, config=dict(config))


def test_overlay_exclusions_are_accepted_by_config_and_set(tmp_path: Path) -> None:
    """``ovl_exclude_pol`` / ``ovl_exclude_net`` are Ortho4XP *application* variables
    (``O4_Config_Utils.py:93-108``, ``list_app_vars``), not tile variables. P2a review finding
    (major): they were unreachable from ``osxp build``. Now ``BuildSpec.config`` and ``--set``
    accept them (typed like an Ortho4XP cfg line, no eval), ``BuildSpec`` has a field for each,
    and the overlay node is built from them (``overlay_settings``). The defaults are OrthoStudio
    XP's: an ``Ortho4XP.cfg`` is not read for them any more (decision 0010)."""
    from orthostudio.cli import _parse_sets

    assert _parse_sets(["ovl_exclude_net=[22001]", "ovl_exclude_pol=[0, '.for']"]) == {
        "ovl_exclude_net": [22001],
        "ovl_exclude_pol": [0, ".for"],
    }
    assert _parse_sets(["keep_objects=False"]) == {"keep_objects": False}
    with pytest.raises(OsxpError) as err:
        _parse_sets(["ovl_exclude_net=power"])
    assert err.value.code == "CFG_VALUE_INVALID"
    assert {f for f in BuildSpec.__dataclass_fields__ if "ovl" in f} == {
        "ovl_exclude_pol",
        "ovl_exclude_net",
    }
    cfg = _spec(tmp_path).tile_config()
    assert "ovl_exclude_net" not in cfg  # absent: the OrthoStudio XP default
    params = OverlayParams.subset_of({**cfg, "tile": "+43+005"})
    assert params.ovl_exclude_net == [] and params.keep_objects is True
    assert params.ovl_exclude_pol == list(OverlayExclusions().ovl_exclude_pol)


def test_overlay_exclusions_reach_the_overlay_node(tmp_path: Path) -> None:
    spec = _spec(tmp_path, ovl_exclude_net=[22001], ovl_exclude_pol=[".for"])
    cfg = spec.tile_config()
    params = OverlayParams.subset_of({**cfg, "tile": "+43+005"})
    assert params.ovl_exclude_net == [22001] and params.ovl_exclude_pol == [".for"]
