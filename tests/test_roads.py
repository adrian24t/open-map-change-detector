import numpy as np

from open_map_change import detector as D, sentinel1
from open_map_change.morph import directional_ridge


META = {"crs": "EPSG:32648", "transform": [10.0, 0.0, 688570.0, 0.0, -10.0, 9328100.0], "shape": [60, 60]}


def test_directional_ridge_highlights_thin_line_and_suppresses_step_edge():
    arr = np.zeros((40, 40), dtype=np.float32)
    arr[10, 5:35] = 3.0       # 1-px thin horizontal road
    arr[25:, :] = 3.0         # wide parcel step edge
    r = directional_ridge(arr, lengths=(5, 7), off=2)
    assert r[10, 20] > 2.5
    # step edge has high signal on one side and low on the other -> min(c1, c2) <= 0
    assert r[25, 20] <= 0.1
    assert r[32, 20] <= 0.1


def test_scl6_does_not_mask_dry_urban_road():
    n = 10
    a = {k: np.full((n, n), 1800, np.uint16) for k in ["B02", "B03", "B04", "B08", "B11"]}
    a["B03"][:] = 1500
    a["B11"][:] = 2400   # dry concrete/asphalt -> MNDWI < -0.2
    a["SCL"] = np.full((n, n), 6, np.uint8)
    a["TCI"] = np.zeros((3, n, n), np.uint8)
    _, water, _ = D.invalid_mask(a, D.indices(a), 1)
    assert not water.any()


def test_bright_paving_change_rule():
    zz = {
        "ndvi": np.array([-3.0, -3.0, 0.0]),
        "ndbi": np.array([0.0, 0.0, 3.0]),
        "bsi": np.array([0.0, 0.0, 3.0]),
        "alb": np.array([3.2, 0.5, 3.2]),
    }
    m = D.change_rule(zz, 2.5)
    assert m.tolist() == [True, False, False]


def test_compute_road_score_ranks_connected_thin_road_above_isolated_blob():
    road = D.compute_road_score(elong=4.5, skel_m=180.0, width_m=12.0, dist_to_road_m=24.0, ridge_resp=1.8)
    blob = D.compute_road_score(elong=1.2, skel_m=30.0, width_m=45.0, dist_to_road_m=150.0, ridge_resp=0.0)
    assert road > 80.0
    assert blob < 15.0


def _synth_thin_road_scenes(H=60, W=60, connect_col=5):
    def base_arr(seed):
        rng = np.random.default_rng(seed)
        a = {k: np.full((H, W), 1000, np.uint16) for k in ["B02", "B03", "B04", "B08", "B11"]}
        a["B08"][:] = 3200; a["B04"][:] = 700; a["B03"][:] = 900; a["B11"][:] = 1500; a["B02"][:] = 600
        for k in a:
            a[k] = (a[k] + rng.integers(0, 40, (H, W))).astype(np.uint16)
        a["SCL"] = np.full((H, W), 4, np.uint8)
        a["TCI"] = np.full((3, H, W), 100, np.uint8)
        return a

    A = base_arr(1)
    B = base_arr(2)
    C = base_arr(3)
    # 1-px thin (10 m wide) road from col connect_col to col 30: erased by 1-px opening in blob detector,
    # but caught by the directional linear road-change branch!
    for arr in (B, C):
        arr["B08"][30, connect_col:30] = 1500
        arr["B04"][30, connect_col:30] = 1900
        arr["B03"][30, connect_col:30] = 1400
        arr["B02"][30, connect_col:30] = 1700
        arr["B11"][30, connect_col:30] = 2600
    return {"baseline": (A, META), "target": (B, META), "persistence": (C, META)}


def _osm_road_col2():
    from rasterio.warp import transform as wt
    xs = [688570.0 + 25.0, 688570.0 + 25.0]
    ys = [9328100.0 - 5.0, 9328100.0 - 595.0]
    lon, lat = wt(META["crs"], "EPSG:4326", xs, ys)
    return [{"type": "way", "tags": {"highway": "residential"},
             "geometry": [{"lon": lon[0], "lat": lat[0]}, {"lon": lon[1], "lat": lat[1]}]}]


def test_linear_road_branch_catches_1px_thin_connected_road():
    scenes = _synth_thin_road_scenes(connect_col=5)
    # Blob detector alone (linear_roads=False) misses the 1-px thin road due to 1-px opening
    _, cands_blob = D.detect(scenes, _osm_road_col2(), [], "2024-07-27",
                             {"linear_roads": False}, name="thin")
    assert len(cands_blob) == 0

    # With linear_roads=True (default), the 1-px thin connected road IS caught!
    _, cands_lin = D.detect(scenes, _osm_road_col2(), [], "2024-07-27",
                            {"linear_roads": True}, name="thin")
    assert len(cands_lin) == 1
    c = cands_lin[0]
    assert c["detection_mode"] == "linear_change"
    assert c["shape_class"] == "linear_corridor"
    assert c["connected_to_baseline_road"] is True
    assert c["road_score"] >= 60.0


def test_linear_road_branch_rejects_disconnected_strip():
    scenes = _synth_thin_road_scenes(connect_col=20)  # 180 m away from baseline road at col 2
    _, cands = D.detect(scenes, _osm_road_col2(), [], "2024-07-27",
                        {"linear_roads": True, "road_max_connect_m": 50.0}, name="disc")
    assert len(cands) == 0


def test_sentinel1_annotation_populates_sar_fields():
    scenes = _synth_thin_road_scenes(connect_col=5)
    R, cands = D.detect(scenes, _osm_road_col2(), [], "2024-07-27", {"linear_roads": True}, name="s1")
    assert len(cands) == 1
    H, W = R["meta"]["shape"]
    rng = np.random.default_rng(7)
    dvv = rng.normal(0.0, 0.5, (H, W)).astype(np.float32)
    dvh = rng.normal(0.0, 0.5, (H, W)).astype(np.float32)
    dvv[30, 5:30] = -2.5
    dvh[30, 5:30] = -3.0
    info = sentinel1.annotate_candidates_s1(R, cands, {"dvv": dvv, "dvh": dvh, "info": {"status": "ok"}})
    assert info["corroborated_candidates"] == 1
    assert cands[0]["s1_corroborated"] is True
    assert cands[0]["s1_d_vh_db"] < -2.0
