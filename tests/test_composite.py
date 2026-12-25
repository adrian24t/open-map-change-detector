import json
import warnings

import numpy as np
import pytest

from open_map_change import batch, composite, stac
from open_map_change.cli import build_parser
from open_map_change.composite import median_composite, pick_scenes, valid_mask, windows
from open_map_change.detector import analyse, indices, invalid_mask

META = {"crs": "EPSG:32648", "transform": [10.0, 0.0, 688570.0, 0.0, -10.0, 9328100.0], "shape": [8, 8]}


def _a(value=1000, scl=4, shape=(8, 8)):
    a = {b: np.full(shape, value, np.uint16) for b in ["B02", "B03", "B04", "B08", "B11"]}
    a["SCL"] = np.full(shape, scl, np.uint8)
    a["TCI"] = np.full((3,) + shape, min(value // 10, 255), np.uint8)
    return a


def _cloud(a, rows, scl=9, value=9000):
    for k in ["B02", "B03", "B04", "B08", "B11"]:
        a[k][rows] = value
    a["SCL"][rows] = scl
    return a


@pytest.mark.parametrize("scl", sorted(stac.SCL_BAD))
def test_every_bad_scl_class_is_invalid(scl):
    assert not valid_mask(_a(scl=scl)).any()


def test_zero_reflectance_is_invalid():
    assert not valid_mask(_a(value=0)).any()


def test_median_rejects_an_unflagged_haze_outlier():
    out, _ = median_composite([_a(1000), _a(5000), _a(1100)])
    assert (out["B04"] == 1100).all() and out["B04"].dtype == np.uint16


def test_cloud_gap_is_filled_from_other_scenes():
    out, st = median_composite([_cloud(_a(1000), slice(0, 4)), _a(1200)])
    assert (out["B04"][:4] == 1200).all()      # only the clear scene contributes
    assert (out["B04"][4:] == 1100).all()      # two observations: their mean
    assert (out["SCL"] == 4).all()
    assert st["anchor_valid_pct"] == 50 and st["valid_pct"] == 100 and st["gap_filled_pct"] == 50
    assert st["multi_obs_pct"] == 50 and st["mean_obs"] == 1.5


def test_all_nan_pixels_stay_masked_without_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out, st = median_composite([_cloud(_a(), slice(0, 2)), _cloud(_a(), slice(0, 2), scl=3)])
    assert (out["B04"][:2] == 0).all() and (out["SCL"][:2] == 9).all()
    assert st["valid_pct"] == 75 and st["gap_filled_pct"] == 0
    bad, _, _ = invalid_mask(out, indices(out), 0)
    assert bad[:2].all() and not bad[2:].any()


def test_nodata_everywhere_is_scl_zero():
    out, st = median_composite([_a(0, scl=0), _a(0, scl=0)])
    assert (out["SCL"] == 0).all() and st["valid_pct"] == 0


def test_water_class_survives_the_vote():
    out, _ = median_composite([_a(scl=6), _a(scl=6), _a(scl=5)])
    assert (out["SCL"] == 6).all()


def test_tci_ignores_cloudy_scene():
    cloudy = _cloud(_a(1000), slice(0, 8))
    cloudy["TCI"][:] = 255
    out, _ = median_composite([cloudy, _a(800)])
    assert (out["TCI"] == 80).all() and out["TCI"].shape == (3, 8, 8)


def test_empty_and_misaligned_stacks_raise():
    with pytest.raises(ValueError):
        median_composite([])
    with pytest.raises(ValueError):
        median_composite([_a(), _a(shape=(4, 4))])


def test_composite_of_cloudy_passes_is_usable_by_the_detector():
    b = _cloud(_a(), slice(0, 4))
    comp, _ = median_composite([b, _cloud(_a(), slice(4, 8))])
    R = analyse({"baseline": (comp, META), "target": (_a(), META), "persistence": None}, [])
    assert R["valid"].all()


def _scene(i, day, cloud=1.0, tile="MGRS-48MXU"):
    return stac.Scene(id=f"S{i}", date=day, tile=tile, cloud_cover=cloud, assets={}, bbox=[0, 0, 10, 10])


def test_pick_scenes_keeps_anchor_dedupes_dates_and_drops_cloudy(monkeypatch):
    frac = {"S1": 0.3, "S2": 0.05, "S3": 0.9, "S4": 0.0}
    monkeypatch.setattr(stac, "local_bad_fraction", lambda s, *a, **k: frac[s.id])
    anchor = _scene(0, "2026-06-19")
    pool = [anchor, _scene(1, "2026-06-09"), _scene(2, "2026-06-29"), _scene(3, "2026-07-09"),
            _scene(4, "2026-07-19"), _scene(5, "2026-07-19", 2.0), _scene(6, "2026-07-24", tile="other"),
            _scene(7, "2025-07-24")]
    got = pick_scenes(anchor, pool, (1, 1, 2, 2), "", "a", {}, 3, "2026-05-01", "2026-08-01")
    assert [s.id for s in got] == ["S0", "S4", "S2"]
    assert [s.id for s in pick_scenes(anchor, pool, (1, 1, 2, 2), "", "a", {}, 1, "2026-05-01", "2026-08-01")] == ["S0"]


def test_target_and_persistence_windows_never_overlap():
    w = windows(_scene(0, "2024-07-27"), _scene(1, "2026-06-19"), _scene(2, "2026-07-27"), 60)
    assert w["target"][1] < w["persistence"][0] == "2026-07-27"
    assert w["baseline"] == ("2024-05-28", "2024-09-25")


def test_windows_respect_season_and_year():
    w = windows(_scene(0, "2024-06-10"), _scene(1, "2026-01-15"), None, 60, months=None)
    assert w["target"][0] == "2026-01-01" and w["persistence"] is None
    assert windows(_scene(0, "2024-06-10"), _scene(1, "2026-07-15"), None, 60, months=(6, 9))["baseline"][0] == "2024-06-01"


def test_build_reports_each_role(monkeypatch):
    by_day = {"2024-07-27": "b", "2026-06-19": "t", "2026-09-17": "p"}
    base, tgt, pers = (_scene(k, d) for d, k in by_day.items())
    monkeypatch.setattr(stac, "search", lambda bbox, start, end: [_scene("x" + end, end)])
    monkeypatch.setattr(stac, "local_bad_fraction", lambda *a, **k: 0.0)

    def fake_read(scene, bbox, cache_dir, name="aoi", bands=None, grid=None):
        a = _cloud(_a(), slice(0, 2)) if scene.id in ("Sb", "St", "Sp") else _a()
        return a, META

    monkeypatch.setattr(stac, "read_scene", fake_read)
    scenes, info = composite.build((1, 1, 2, 2), base, tgt, pers, 2, "", "a", log=lambda *a: None)
    assert set(scenes) == {"baseline", "target", "persistence"}
    for r in info["roles"].values():
        assert r["scenes_used"] == 2 and r["valid_pct"] == 100 and r["gap_filled_pct"] == 25
    assert info["roles"]["target"]["last_date"] < info["roles"]["persistence"]["first_date"]
    json.dumps(info)


def test_cli_flag_default_and_validation():
    p = build_parser()
    base = ["run", "--name", "a", "--bbox", "1,1,2,2"]
    assert p.parse_args(base).composite_scenes == 1
    assert p.parse_args(base + ["--composite-scenes", "4"]).composite_scenes == 4
    with pytest.raises(SystemExit):
        p.parse_args(base + ["--composite-scenes", "0"])


def test_batch_config_passes_v3_options():
    argv = batch.to_argv({"name": "x", "bbox": [1, 1, 2, 2], "composite_scenes": 4, "merge_radius_m": 0}, "out")
    a = build_parser().parse_args(argv)
    assert a.composite_scenes == 4 and a.merge_radius_m == 0


def test_persistence_window_is_capped_at_30_days():
    w = windows(_scene(0, "2024-07-27"), _scene(1, "2026-06-19"), _scene(2, "2026-09-17"), 60)
    assert w["persistence"] == ("2026-09-17", "2026-10-17")
