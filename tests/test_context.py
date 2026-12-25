import json

import numpy as np
import pytest
from fixtures_candidates import feature, write
from rasterio.warp import transform as wt
from test_pipeline import META, _osm_roads, _synth

from open_map_change import batch, coverage, exporters, kartaview, osm, stac
from open_map_change.cli import build_parser, main
from open_map_change.detector import add_osm_context, add_review_fields, detect, lonlat_to_px
from open_map_change.report import render_html

X0, Y0 = 688570.0, 9328100.0
quiet = lambda s: None


def ll(cols_rows):
    """Pixel-corner coordinates on the synthetic grid -> Overpass geometry."""
    lon, lat = wt(META["crs"], "EPSG:4326", [X0 + c * 10 for c, _ in cols_rows], [Y0 - r * 10 for _, r in cols_rows])
    return [{"lon": a, "lat": b} for a, b in zip(lon, lat)]


def rect(c0, r0, c1, r1):
    return ll([(c0, r0), (c1, r0), (c1, r1), (c0, r1), (c0, r0)])


def way(geometry, **tags):
    return {"type": "way", "tags": tags, "geometry": geometry}


def coverage_of(elements, kind="building"):
    return osm.rasterize_coverage(osm.context_polygons(elements)[kind], META, lonlat_to_px)


def cands_on_corridor():
    scenes = {r: (_synth(k), META) for r, k in (("baseline", "base"), ("target", "t"), ("persistence", "p"))}
    R, cands = detect(scenes, _osm_roads(), [], "2024-07-27", {"min_area": 400}, name="synth")
    assert cands[0]["shape_class"] == "linear_corridor"
    return R, cands


def annotate(elements, shape=None, **kw):
    R, cands = cands_on_corridor()
    if shape:
        cands[0]["shape_class"] = shape
    info = add_osm_context(R, cands, elements, **kw)
    for c in cands:
        add_review_fields(c, {})
    return info, cands[0]


# ------------------------------------------------------------------ query and fetch
def test_context_query_asks_for_buildings_and_construction_ways_and_relations():
    q = osm.context_query((1.0, 2.0, 1.01, 2.01))
    for part in ('way["building"]', 'relation["building"]', 'way["landuse"="construction"]',
                 'relation["landuse"="construction"]', "out tags geom"):
        assert part in q
    assert "highway" not in q and "(1.998000,0.998000,2.012000,1.012000)" in q


def test_context_is_cached_separately_from_roads(tmp_path, monkeypatch):
    calls = []

    def post(url, form, timeout):
        calls.append(form["data"])
        return {"elements": [{"type": "way"}] * (1 if "highway" in form["data"] else 2)}

    monkeypatch.setattr(osm, "post_form_json", post)
    bbox = (1.0, 2.0, 1.01, 2.01)
    for _ in range(2):
        assert len(osm.fetch_roads(bbox, str(tmp_path), log=quiet)["elements"]) == 1
        assert len(osm.fetch_context(bbox, str(tmp_path), log=quiet)["elements"]) == 2
    assert len(calls) == 2 and len(list(tmp_path.glob("osm_*.json"))) == 2


def test_truncated_context_answer_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(osm, "post_form_json",
                        lambda url, form, timeout: {"elements": [], "remark": "runtime error: out of memory"})
    with pytest.raises(RuntimeError, match="all Overpass mirrors failed"):
        osm.fetch_context((1, 2, 1.01, 2.01), str(tmp_path), mirrors=["a"], rounds=1, log=quiet)


# ------------------------------------------------------------------ polygons
def test_tags_select_the_layer_and_building_no_is_ignored():
    g = rect(1, 1, 3, 3)
    p = osm.context_polygons([way(g, building="yes"), way(g, building="no"), way(g, landuse="construction"),
                              way(g, building="construction", landuse="construction"), way(g, highway="service")])
    assert len(p["building"]) == 2 and len(p["construction"]) == 2 and p["skipped"] == 0


def test_unclosed_way_is_skipped_and_counted():
    p = osm.context_polygons([way(rect(1, 1, 3, 3)[:-1], building="yes")])
    assert p["building"] == [] and p["skipped"] == 1


def test_multipolygon_is_stitched_from_reversed_segments_and_keeps_its_hole():
    outer = rect(10, 10, 20, 20)
    rel = {"type": "relation", "tags": {"building": "yes", "type": "multipolygon"}, "members": [
        {"type": "way", "role": "outer", "geometry": outer[:3]},
        {"type": "way", "role": "outer", "geometry": outer[2:][::-1]},
        {"type": "way", "role": "inner", "geometry": rect(13, 13, 17, 17)}]}
    cov = coverage_of([rel])
    assert cov[11, 11] == pytest.approx(1.0) and cov[15, 15] == pytest.approx(0.0)
    assert cov.sum() == pytest.approx(100 - 16, abs=4)


def test_coverage_is_fractional_and_overlapping_buildings_do_not_exceed_one():
    half = way(rect(5, 5, 5.5, 6), building="yes")
    assert coverage_of([half])[5, 5] == pytest.approx(0.5, abs=0.11)
    assert coverage_of([way(rect(2, 2, 4, 4), building="yes")] * 3).max() == pytest.approx(1.0)
    assert not coverage_of([]).any()


# ------------------------------------------------------------------ lanes
def test_no_context_elements_leaves_a_linear_candidate_as_road_candidate():
    info, c = annotate([])
    assert info["status"] == "ok" and c["review_lane"] == "road_candidate"
    assert c["osm_building_overlap_pct"] == 0 and c["in_osm_construction_zone"] is False
    assert c["review_action"].startswith("Road candidate.")


def test_candidate_on_mapped_building_becomes_building_churn_and_keeps_tier():
    _, before = cands_on_corridor()
    info, c = annotate([way(rect(10, 25, 50, 37), building="industrial")])
    assert c["review_lane"] == "mapped_building_churn" and c["osm_building_overlap_pct"] > 95
    assert "do not treat it as a new road" in c["review_action"]
    assert (c["tier"], c["id"]) == (before[0]["tier"], before[0]["id"]) and info["building_polygons"] == 1


def test_building_threshold_is_configurable():
    quarter = [way(rect(15, 29, 23, 33), building="yes")]  # about a quarter of the 30 px corridor
    assert annotate(quarter)[1]["review_lane"] == "road_candidate"
    assert annotate(quarter, building_pct=10)[1]["review_lane"] == "mapped_building_churn"


def test_linear_candidate_in_construction_zone_stays_a_road_candidate():
    _, c = annotate([way(rect(0, 0, 60, 60), landuse="construction")])
    assert c["review_lane"] == "road_candidate" and c["in_osm_construction_zone"] is True
    assert "inside a mapped OSM construction zone" in c["review_action"]


@pytest.mark.parametrize("zone,lane", [(True, "mapped_construction_churn"), (False, "unmapped_area_change")])
def test_area_candidate_lane_depends_on_the_zone(zone, lane):
    elements = [way(rect(0, 0, 60, 60), landuse="construction")] if zone else []
    assert annotate(elements, shape="parcel")[1]["review_lane"] == lane


def test_stale_street_level_note_is_kept_with_a_lane():
    c = {"tier": 2, "shape_class": "parcel", "kv_status": "stale_kv_only", "review_lane": "mapped_building_churn",
         "osm_building_overlap_pct": 80.0}
    add_review_fields(c, {})
    assert c["review_action"].startswith("Check existing OSM buildings: 80%")
    assert "schedule a fresh capture" in c["review_action"]


def test_without_context_review_fields_are_unchanged():
    R, cands = cands_on_corridor()
    add_review_fields(cands[0], {})
    assert not {"review_lane", "osm_building_overlap_pct", "in_osm_construction_zone"} & set(cands[0])
    assert cands[0]["review_action"].startswith("Review next: linear unmapped-road candidate")


# ------------------------------------------------------------------ exporters and report
def lane_feature(i, lane, **kw):
    f = feature(i, 2, **kw)
    f["properties"].update(review_lane=lane, osm_building_overlap_pct=64.0, in_osm_construction_zone=False)
    return f


def test_road_candidates_rank_before_building_churn_within_a_priority(tmp_path):
    path = write(tmp_path / "a.geojson", [lane_feature(1, "mapped_building_churn", area=9000),
                                          lane_feature(2, "road_candidate", area=1500)])
    feats = exporters.load_many([path])
    assert [f["properties"]["id"] for f in feats] == ["DEMO-02", "DEMO-01"]
    csv_text = exporters.to_csv(feats)
    assert csv_text.splitlines()[0].endswith("review_lane,osm_building_overlap_pct,in_osm_construction_zone")
    task = exporters.to_maproulette(feats)["features"][1]["properties"]
    assert task["review_lane"] == "mapped_building_churn" and "64% on mapped buildings" in task["instruction"]
    assert '"review_lane":"road_candidate"' in render_html(feats)


def test_legacy_candidates_export_with_empty_context_columns(tmp_path):
    feats = exporters.load_many([write(tmp_path / "a.geojson", [feature(1, 2)])])
    assert exporters.to_csv(feats).splitlines()[1].endswith("look,,,")
    task = exporters.to_maproulette(feats)["features"][0]["properties"]
    assert "review_lane" not in task and "OSM context" not in task["instruction"]


# ------------------------------------------------------------------ coverage metrics
BBOX = (0.0, 0.0, 0.01, 0.01)


def road(y, x0=0.0, x1=0.01, hw="residential"):
    return {"type": "way", "tags": {"highway": hw}, "geometry": [{"lon": x0, "lat": y}, {"lon": x1, "lat": y}]}


def shot(lon, lat, day):
    return {"lng": str(lon), "lat": str(lat), "shotDate": f"{day} 09:00:00"}


def test_road_length_is_clipped_to_the_bbox_and_footways_are_not_drivable():
    m = coverage.metrics(BBOX, [road(0.005, -0.01, 0.02), road(0.002, hw="footway"), road(0.05)])
    assert m["osm_drivable_length_km"] == pytest.approx(1.11, abs=0.01)
    assert m["osm_road_length_km"] == pytest.approx(2.23, abs=0.01)
    assert m["drivable_road_post_baseline_kv_pct"] is None and m["kv_complete"] is None


def test_only_post_baseline_photos_count_as_fresh_road():
    photos = [shot(x / 10000, 0.005, "2025-01-01") for x in range(0, 51, 2)]
    photos += [shot(x / 10000, 0.005, "2023-01-01") for x in range(50, 101, 2)]
    m = coverage.metrics(BBOX, [road(0.005)], kv_info={"complete": True, "photos": photos},
                         baseline_date="2024-01-01")
    assert m["drivable_road_post_baseline_kv_pct"] == pytest.approx(52, abs=4)


@pytest.mark.parametrize("info,expected", [({"complete": True, "photos": []}, 0.0),
                                           ({"complete": False, "photos": []}, None), (None, None)])
def test_no_photos_is_zero_only_when_the_fetch_completed(info, expected):
    m = coverage.metrics(BBOX, [road(0.005)], kv_info=info, baseline_date="2024-01-01")
    assert m["drivable_road_post_baseline_kv_pct"] == expected


# ------------------------------------------------------------------ CLI end to end
def fake_world(monkeypatch, context):
    def scene(sid, bbox):
        return stac.Scene(id=sid, date={"b": "2024-07-27", "t": "2026-06-19"}[sid], tile="x", cloud_cover=0,
                          assets={}, bbox=list(bbox))

    monkeypatch.setattr(stac, "scene_from_id", scene)
    monkeypatch.setattr(stac, "read_scene", lambda s, *a, **k: (_synth("base" if s.id == "b" else "t"), META | {"date": {"b": "2024-07-27", "t": "2026-06-19"}[s.id]}))
    monkeypatch.setattr(osm, "fetch_roads", lambda *a, **k: {"elements": _osm_roads()})
    monkeypatch.setattr(osm, "fetch_context", context)
    monkeypatch.setattr(kartaview, "fetch_photos", lambda *a, **k: pytest.fail("KartaView was disabled"))


def cli_run(tmp_path, *extra):
    g = ll([(0, 60), (60, 0)])
    bbox = f"{g[0]['lon']},{g[0]['lat']},{g[1]['lon']},{g[1]['lat']}"
    out = tmp_path / "out"
    assert main(["run", "--name=syn", f"--bbox={bbox}", "--baseline-scene=b", "--target-scene=t",
                 "--min-area=400", "--no-kartaview", f"--out-dir={out}", *extra]) == 0
    return json.loads((out / "syn_summary.json").read_text())


@pytest.mark.parametrize("flag", ["--fetch-buildings", "--osm-context"])
def test_cli_run_with_context_writes_lanes(tmp_path, monkeypatch, flag):
    fake_world(monkeypatch, lambda *a, **k: {"elements": [way(rect(10, 25, 50, 37), building="yes")]})
    s = cli_run(tmp_path, flag)
    assert s["osm_context"]["status"] == "ok" and s["counts"]["review_lanes"]["mapped_building_churn"] == 1
    assert s["candidates"][0]["review_lane"] == "mapped_building_churn"
    assert s["coverage"]["drivable_road_post_baseline_kv_pct"] is None
    assert s["osm_context"]["aoi_building_cover_pct"] == pytest.approx(100 * 40 * 12 / 3600, abs=1)


def test_cli_run_survives_context_failure(tmp_path, monkeypatch, capsys):
    def down(*a, **k):
        raise RuntimeError("all Overpass mirrors failed")

    fake_world(monkeypatch, down)
    s = cli_run(tmp_path, "--fetch-buildings")
    assert s["osm_context"]["status"] == "unavailable" and "review_lanes" not in s["counts"]
    assert "review_lane" not in s["candidates"][0] and "context unavailable" in capsys.readouterr().out


def test_cli_run_without_the_flag_never_queries_buildings(tmp_path, monkeypatch):
    fake_world(monkeypatch, lambda *a, **k: pytest.fail("context fetched without the flag"))
    s = cli_run(tmp_path)
    assert s["osm_context"] is None and "review_lanes" not in s["counts"]


def test_batch_config_passes_context_options(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"defaults": {"fetch_buildings": True, "building_overlap_pct": 40},
                               "corridors": [{"name": "a", "bbox": "1,2,3,4"}]}))
    a = build_parser().parse_args(batch.to_argv(batch.load_config(str(cfg))[0], str(tmp_path)))
    assert a.fetch_buildings and a.building_overlap_pct == 40
