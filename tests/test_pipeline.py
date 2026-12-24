import json

import numpy as np
import pytest

from open_map_change import kartaview as kv
from open_map_change.detector import (DEFAULTS, add_review_fields, classify_parcel_edges,
                                      describe_components, detect, invalid_mask, to_geojson, indices)
from open_map_change.morph import edt
from open_map_change.osm import road_buffer_mask
from open_map_change.stac import parse_bbox, season_gap_days


# ------------------------------------------------------------------ temporal KartaView filtering
def test_stale_pre_baseline_hits_do_not_reach_tier1():
    hits = [{"id": "a", "date": "2024-04-01"}, {"id": "b", "date": "2022-10-24"}]
    cls = kv.classify_hits(hits, "2024-07-22")
    assert cls["kv_status"] == "stale_kv_only"
    assert len(cls["post_baseline_hits"]) == 0 and len(cls["stale_hits"]) == 2
    tier, _ = kv.assign_tier(cls["kv_status"], "parcel")
    assert tier == 3
    tier, _ = kv.assign_tier(cls["kv_status"], "linear_corridor")
    assert tier == 2


def test_post_baseline_hit_promotes_tier1():
    hits = [{"id": "a", "date": "2024-04-01"}, {"id": "b", "date": "2026-04-17"}]
    cls = kv.classify_hits(hits, "2024-07-22")
    assert cls["kv_status"] == "post_baseline"
    assert [h["id"] for h in cls["post_baseline_hits"]] == ["b"]
    assert kv.assign_tier(cls["kv_status"], "parcel")[0] == 1


def test_capture_on_baseline_day_is_not_newer():
    cls = kv.classify_hits([{"id": "a", "date": "2024-07-22"}], "2024-07-22")
    assert cls["kv_status"] == "stale_kv_only"
    assert kv.classify_hits([], "2024-07-22")["kv_status"] == "none"


def test_missing_date_is_stale():
    assert kv.classify_hits([{"id": "x", "date": ""}], "2024-01-01")["kv_status"] == "stale_kv_only"


# ------------------------------------------------------------------ SCL / water masking
def _scene(scl_val, ndvi_like="veg", n=12):
    a = {k: np.full((n, n), 1000, np.uint16) for k in ["B02", "B03", "B04", "B08", "B11"]}
    if ndvi_like == "veg":
        a["B08"][:] = 3000; a["B04"][:] = 800
    elif ndvi_like == "water":
        a["B03"][:] = 1200; a["B08"][:] = 300; a["B11"][:] = 200
    a["SCL"] = np.full((n, n), scl_val, np.uint8)
    a["TCI"] = np.zeros((3, n, n), np.uint8)
    return a


def test_scl_cloud_shadow_masked():
    for scl in [0, 1, 3, 8, 9, 10, 11]:
        a = _scene(scl)
        bad, _, _ = invalid_mask(a, indices(a), 2)
        assert bad.all(), scl
    a = _scene(4)
    bad, water, _ = invalid_mask(a, indices(a), 2)
    assert not bad.any() and not water.any()


def test_water_masked_by_indices_and_scl6_only_when_not_vegetation():
    w = _scene(6, "water")
    _, water, water_d = invalid_mask(w, indices(w), 1)
    assert water.all() and water_d.all()
    v = _scene(6, "veg")  # SCL 6 over-flags dark vegetation in dense tropical cities
    _, water_v, _ = invalid_mask(v, indices(v), 1)
    assert not water_v.any()


# ------------------------------------------------------------------ OSM road-buffer masking
def test_road_buffer_mask_distance():
    lines = np.zeros((21, 21), bool)
    lines[10, :] = True
    buf = road_buffer_mask(lines, buffer_m=20.0, px_m=10.0, edt=edt)
    assert buf[10, 5] and buf[12, 5] and not buf[13, 5]
    buf10 = road_buffer_mask(lines, buffer_m=10.0, px_m=10.0, edt=edt)
    assert buf10[11, 5] and not buf10[12, 5]
    assert not road_buffer_mask(np.zeros((5, 5), bool), 20, 10, edt).any()


# ------------------------------------------------------------------ linearity / parcel edges
META = {"crs": "EPSG:32648", "transform": [10.0, 0.0, 688570.0, 0.0, -10.0, 9328100.0], "shape": [60, 60]}


def _fake_R(mask):
    H, W = mask.shape
    z = {k: np.zeros((H, W)) for k in ["ndvi", "ndbi", "bsi"]}
    z["ndvi"][mask] = -4; z["ndbi"][mask] = 3; z["bsi"][mask] = 3
    lines = np.zeros((H, W), bool); lines[:, 2] = True
    return dict(params=dict(DEFAULTS), meta=META | {"shape": [H, W]}, px_m=10.0, z=z, d={k: v / 10 for k, v in z.items()},
                lines=lines, roadbuf=np.zeros((H, W), bool), valid=np.ones((H, W), bool), masks={"c_unmapped": mask})


def test_linear_corridor_vs_parcel_shape():
    mask = np.zeros((80, 80), bool)
    mask[20, 20:50] = True          # 300 m x 10 m corridor
    mask[50:60, 55:65] = True       # 100 m x 100 m parcel
    cands = describe_components(_fake_R(mask), mask, 1000)
    by_shape = {c["shape_class"] for c in cands}
    assert by_shape == {"linear_corridor", "parcel"}
    lin = [c for c in cands if c["linear"]][0]
    assert lin["elongation"] > 3


def test_strip_inside_changing_parcel_becomes_parcel_edge():
    mask = np.zeros((80, 80), bool)
    mask[30:33, 20:29] = True
    R = _fake_R(mask)
    # surroundings show the same directional change, below the detection threshold
    ring = np.zeros_like(mask); ring[26:37, 16:36] = True
    for k, v in [("ndvi", -2.0), ("ndbi", 2.0), ("bsi", 2.0)]:
        R["z"][k][ring & ~mask] = v
    cands = describe_components(R, mask, 1000)
    assert cands[0]["linear"]
    classify_parcel_edges(cands, mask.shape, 10.0, R["params"], R=R)
    assert cands[0]["shape_class"] == "parcel_edge" and not cands[0]["linear"]


def test_isolated_corridor_stays_linear():
    mask = np.zeros((80, 80), bool)
    mask[30:32, 20:45] = True
    R = _fake_R(mask)
    cands = describe_components(R, mask, 1000)
    classify_parcel_edges(cands, mask.shape, 10.0, R["params"], R=R)
    assert cands[0]["shape_class"] == "linear_corridor"


# ------------------------------------------------------------------ end-to-end on synthetic scenes + GeoJSON schema
def _synth(kind, H=60, W=60):
    a = {k: np.full((H, W), 1000, np.uint16) for k in ["B02", "B03", "B04", "B08", "B11"]}
    a["B08"][:] = 3200; a["B04"][:] = 700; a["B03"][:] = 900; a["B11"][:] = 1500; a["B02"][:] = 600
    rng = np.random.default_rng(1 if kind == "base" else 2)
    for k in a:
        a[k] = (a[k] + rng.integers(0, 60, (H, W))).astype(np.uint16)
    if kind != "base":
        # new bare corridor rows 30-31, cols 15-45, away from the mapped road at col 2
        for (r0, r1, c0, c1) in [(29, 33, 15, 45)]:
            a["B08"][r0:r1, c0:c1] = 1500; a["B04"][r0:r1, c0:c1] = 1600
            a["B11"][r0:r1, c0:c1] = 2600; a["B02"][r0:r1, c0:c1] = 1300
    a["SCL"] = np.full((H, W), 4, np.uint8)
    a["TCI"] = np.full((3, H, W), 100, np.uint8)
    return a


def _osm_roads():
    from rasterio.warp import transform as wt
    # road along column 2
    xs = [688570.0 + 25.0, 688570.0 + 25.0]
    ys = [9328100.0 - 5.0, 9328100.0 - 595.0]
    lon, lat = wt(META["crs"], "EPSG:4326", xs, ys)
    return [{"type": "way", "tags": {"highway": "residential"},
             "geometry": [{"lon": lon[0], "lat": lat[0]}, {"lon": lon[1], "lat": lat[1]}]}]


def _lonlat_of(col, row):
    from rasterio.warp import transform as wt
    lon, lat = wt(META["crs"], "EPSG:4326", [688570.0 + col * 10 + 5], [9328100.0 - row * 10 - 5])
    return lat[0], lon[0]


def _run(photos):
    scenes = {"baseline": (_synth("base"), META), "target": (_synth("t"), META), "persistence": (_synth("p"), META)}
    return detect(scenes, _osm_roads(), photos, "2024-07-27", {"min_area": 400}, name="synth")


def test_end_to_end_temporal_kv_and_geojson_schema():
    lat, lon = _lonlat_of(30, 30)
    stale = [{"id": "old", "shotDate": "2024-04-01 10:00:00", "lat": str(lat), "lng": str(lon)}]
    R, cands = _run(stale)
    assert len(cands) >= 1
    c = cands[0]
    assert c["kv_status"] == "stale_kv_only" and c["tier"] != 1

    fresh = stale + [{"id": "new", "shotDate": "2025-04-16 10:00:00", "lat": str(lat), "lng": str(lon)}]
    R, cands = _run(fresh)
    assert cands[0]["kv_status"] == "post_baseline" and cands[0]["tier"] == 1

    dates = {"baseline": "2024-07-27", "target": "2026-06-19", "persistence": "2026-09-17"}
    for c in cands:
        add_review_fields(c, dates)
    gj = json.loads(json.dumps(to_geojson(R, cands, "synth")))
    assert gj["type"] == "FeatureCollection" and gj["features"]
    polys = [f for f in gj["features"] if f["geometry"]["type"] in ("Polygon", "MultiPolygon")]
    assert polys
    required = {"id", "tier", "tier_label", "shape_class", "area_m2", "centroid_lon", "centroid_lat",
                "dist_to_mapped_road_m", "kv_status", "kartaview_post_baseline", "kartaview_stale",
                "review_priority", "review_action", "street_level_freshness", "osm_status", "score"}
    for f in polys:
        assert required <= set(f["properties"]), required - set(f["properties"])
        assert f["properties"]["review_priority"] in {"P1", "P2", "P3"}
        assert f["properties"]["osm_status"] == "absent_from_osm_roads"
        ring = f["geometry"]["coordinates"][0]
        assert ring[0] == ring[-1] and all(len(pt) == 2 for pt in ring)
    assert polys[0]["properties"]["review_priority"] == "P1"


def test_candidate_near_mapped_road_is_masked():
    scenes = {"baseline": (_synth("base"), META), "target": (_synth("t"), META), "persistence": (_synth("p"), META)}
    R, _ = detect(scenes, _osm_roads(), [], "2024-07-27", {"min_area": 400}, name="synth")
    # the corridor starts at col 15, far from road col 2; road buffer covers cols 0-4
    assert R["roadbuf"][:, 3].all() and not R["roadbuf"][30, 15]
    assert not (R["masks"]["c_unmapped"] & R["roadbuf"]).any()


# ------------------------------------------------------------------ helpers
def test_parse_bbox_and_season_gap():
    assert parse_bbox("23.48,46.73,23.54,46.77") == (23.48, 46.73, 23.54, 46.77)
    with pytest.raises(ValueError):
        parse_bbox("23.54,46.73,23.48,46.77")
    assert season_gap_days("2024-12-20", "2025-01-10") == 21 - 1  # day-of-year distance
