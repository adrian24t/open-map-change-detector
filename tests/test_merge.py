import numpy as np

from open_map_change.cli import build_parser
from open_map_change.detector import DEFAULTS, describe_components
from open_map_change.morph import label, merge_components

META = {"crs": "EPSG:32648", "transform": [10.0, 0.0, 688570.0, 0.0, -10.0, 9328100.0], "shape": [60, 60]}


def _mask(*boxes, shape=(60, 60)):
    m = np.zeros(shape, bool)
    for y, x, h, w in boxes:
        m[y:y + h, x:x + w] = True
    return m


def _R(mask, radius=20.0):
    z = {k: np.zeros(mask.shape) for k in ["ndvi", "ndbi", "bsi"]}
    return {"params": {**DEFAULTS, "merge_radius": radius}, "meta": META, "px_m": 10.0,
            "lines": np.zeros(mask.shape, bool), "z": z, "d": z}


def test_one_pixel_gap_merges_at_20m_but_not_at_10m_or_0():
    comps = label(_mask((5, 5, 4, 4), (5, 10, 4, 4)))
    assert len(comps) == 2
    assert [c[2] for c in merge_components(comps, 10.0, 20.0)] == [[0, 1]]
    assert len(merge_components(comps, 10.0, 10.0)) == 2
    assert len(merge_components(comps, 10.0, 0)) == 2


def test_two_pixel_gap_stays_separate_at_default():
    comps = label(_mask((5, 5, 4, 4), (5, 11, 4, 4)))
    assert len(merge_components(comps, 10.0, 20.0)) == 2
    assert len(merge_components(comps, 10.0, 30.0)) == 1


def test_chain_is_transitive_and_pixels_are_preserved():
    comps = label(_mask((5, 5, 3, 3), (5, 9, 3, 3), (5, 13, 3, 3)))
    (ys, xs, members), = merge_components(comps, 10.0, 20.0)
    assert members == [0, 1, 2] and len(ys) == len(xs) == 27


def test_veto_holds_across_a_chain():
    comps = label(_mask((5, 5, 3, 3), (5, 9, 3, 3), (5, 13, 3, 3)))
    out = merge_components(comps, 10.0, 20.0, can_merge=lambda i, j: {i, j} != {0, 2})
    assert [c[2] for c in out] == [[0, 1], [2]]


def test_empty_input():
    assert merge_components([], 10.0, 20.0) == []


def test_merged_count_recorded_and_pin_is_on_a_changed_pixel():
    mask = _mask((10, 10, 5, 5), (10, 16, 5, 5))
    c, = describe_components(_R(mask), mask, 1500)
    assert c["merged_component_count"] == 2 and c["area_m2"] == 5000
    assert mask[c["_ys"], c["_xs"]].all()
    two = describe_components(_R(mask, 0), mask, 1500)
    assert [x["merged_component_count"] for x in two] == [1, 1]


def test_subthreshold_fragments_never_become_a_candidate():
    mask = _mask((10, 10, 3, 3), (10, 14, 3, 3))  # 900 m2 each
    assert describe_components(_R(mask), mask, 1500) == []


def test_broken_road_fragments_merge_into_one_corridor():
    mask = _mask((20, 5, 2, 12), (20, 18, 2, 12))
    c, = describe_components(_R(mask), mask, 1500)
    assert c["shape_class"] == "linear_corridor" and c["merged_component_count"] == 2


def test_road_strip_is_not_swallowed_by_adjacent_parcel():
    mask = _mask((10, 5, 2, 30), (13, 5, 10, 10))
    out = describe_components(_R(mask), mask, 1500)
    assert sorted(c["shape_class"] for c in out) == ["linear_corridor", "parcel"]


def test_two_square_parcels_merged_are_not_called_a_road():
    mask = _mask((10, 10, 4, 4), (10, 15, 4, 4))
    c, = describe_components(_R(mask), mask, 1500)
    assert c["shape_class"] == "parcel"


def test_cli_default_and_disable():
    p = build_parser()
    base = ["run", "--name", "a", "--bbox", "1,1,2,2"]
    assert p.parse_args(base).merge_radius_m == 20.0
    assert p.parse_args(base + ["--merge-radius-m", "0"]).merge_radius_m == 0.0
