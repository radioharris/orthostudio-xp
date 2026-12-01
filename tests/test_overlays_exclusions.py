# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The overlay's exclusion grammar: which polygon definitions and road types stay out, Ortho4XP's
items read by index, substring and negation, OrthoStudio XP's defaults by name. What the cut keeps
with them is ``test_review2_fidelite_overlay`` and ``test_live_xpmesh``'s."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from orthostudio.overlays import (
    DEFAULT_EXCLUDED_POLYGONS,
    OverlayExclusions,
    exclusions_by_name,
    resolve_network_exclusions,
    resolve_polygon_exclusions,
)
from orthostudio.overlays.exclusions import networks_all_excluded

POL_DEFS = [
    "lib/g12/beaches.bch",
    "lib/g8/broad_tmp_sdry.for",
    "lib/g10/autogen/urban_low_broken_0.ags",
    "lib/g10/facades/warehouse.fac",
]


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([0], {0}),
        ([1, 3], {1, 3}),
        ([".for"], {1}),
        (["!.for"], {0, 2, 3}),
        (["lib/g12/beaches.bch"], {0}),
        (["beaches.bch", ".ags"], {0, 2}),
        ([0, ".fac"], {0, 3}),
        ([""], {0, 1, 2, 3}),
        (["!"], set()),
        ([], set()),
        ([99], {99}),
        (["lib/g8/beaches.bch"], set()),
        (list(DEFAULT_EXCLUDED_POLYGONS), {0}),
    ],
)
def test_resolve_polygon_exclusions(items: list, expected: set[int]) -> None:
    assert resolve_polygon_exclusions(POL_DEFS, items) == frozenset(expected)


def test_the_airport_border_line_joins_whatever_is_asked() -> None:
    defs = [*POL_DEFS[:1], "lib/g10/terrain10/apt_border_hot_dry.lin", *POL_DEFS[2:]]
    for asked in ([], [0], ["lib/g12/beaches.bch"], [2]):
        assert 1 in resolve_polygon_exclusions(defs, asked), asked


def test_network_exclusion_by_road_type_and_all() -> None:
    assert networks_all_excluded(["*"]) and networks_all_excluded([""])
    assert not networks_all_excluded([10])
    assert resolve_network_exclusions([10, "*", 22001]) == frozenset({10, 22001})


def test_exclusions_validation() -> None:
    with pytest.raises(ValidationError):
        OverlayExclusions(ovl_exclude_net=["22001"])
    with pytest.raises(ValidationError):
        OverlayExclusions(ovl_exclude_net=["power"])
    with pytest.raises(ValidationError):
        OverlayExclusions(ovl_exclude_pol=[-1])
    with pytest.raises(ValidationError):
        OverlayExclusions(ovl_exclude_pol=[1.5])  # type: ignore[list-item]
    with pytest.raises(ValidationError):
        OverlayExclusions(ovl_exclude_net=[True])  # type: ignore[list-item]
    with pytest.raises(ValidationError):
        OverlayExclusions(unknown=1)  # type: ignore[call-arg]
    e = OverlayExclusions(ovl_exclude_pol=[0, ".for"], ovl_exclude_net=[22001, "*"])
    assert e.ovl_exclude_pol == [0, ".for"] and e.ovl_exclude_net == [22001, "*"]
    assert OverlayExclusions().ovl_exclude_pol == list(DEFAULT_EXCLUDED_POLYGONS)
    assert OverlayExclusions().ovl_exclude_net == [] and OverlayExclusions().keep_objects
    assert OverlayExclusions().canonical() == {
        "ovl_exclude_pol": list(DEFAULT_EXCLUDED_POLYGONS),
        "ovl_exclude_net": [],
        "keep_objects": True,
    }


def test_exclusions_by_name_translates_ortho4xp_indices() -> None:
    ortho4xp_default = OverlayExclusions(ovl_exclude_pol=[0])
    by_name = exclusions_by_name(ortho4xp_default, POL_DEFS)
    assert by_name.ovl_exclude_pol == ["lib/g12/beaches.bch"]
    assert by_name.ovl_exclude_net == [] and by_name.keep_objects
    mixed = exclusions_by_name(OverlayExclusions(ovl_exclude_pol=[3, ".for", 0, 3, 99]), POL_DEFS)
    assert mixed.ovl_exclude_pol == ["lib/g10/facades/warehouse.fac", ".for", "lib/g12/beaches.bch"]
    assert resolve_polygon_exclusions(POL_DEFS, by_name.ovl_exclude_pol) == frozenset({0})
