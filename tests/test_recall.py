import numpy as np
from rasterio.warp import transform as wt

from open_map_change import cli, recall


META = {"crs": "EPSG:32648", "transform": [10.0, 0.0, 688570.0, 0.0, -10.0, 9328100.0], "shape": [60, 60]}


def _way(cols_px, rows_px, highway="residential", way_id=1):
    xs = [688570.0 + c * 10.0 + 5.0 for c in cols_px]
    ys = [9328100.0 - r * 10.0 - 5.0 for r in rows_px]
    lon, lat = wt(META["crs"], "EPSG:4326", xs, ys)
    return {
        "type": "way", "id": way_id, "tags": {"highway": highway},
        "geometry": [{"lon": a, "lat": b} for a, b in zip(lon, lat)],
    }


def _synth_scenes():
    def arr(seed):
        rng = np.random.default_rng(seed)
        a = {k: np.full((60, 60), 1000, np.uint16) for k in ["B02", "B03", "B04", "B08", "B11"]}
        a["B08"][:] = 3200; a["B04"][:] = 700; a["B03"][:] = 900; a["B11"][:] = 1500; a["B02"][:] = 600
        for k in a:
            a[k] = (a[k] + rng.integers(0, 40, (60, 60))).astype(np.uint16)
        a["SCL"] = np.full((60, 60), 4, np.uint8)
        a["TCI"] = np.full((3, 60, 60), 100, np.uint8)
        return a

    A, B, C = arr(1), arr(2), arr(3)
    for x in (B, C):
        x["B08"][30, 5:35] = 1500
        x["B04"][30, 5:35] = 1900
        x["B03"][30, 5:35] = 1400
        x["B02"][30, 5:35] = 1700
        x["B11"][30, 5:35] = 2600
    return {"baseline": (A, META), "target": (B, META), "persistence": (C, META)}


def test_recall_test_baseline_vs_current_osm_and_linear_branch():
    base_els = [_way([2, 2], [1, 58], "residential", way_id=10)]
    later_els = base_els + [
        _way([2, 35], [30, 30], "service", way_id=20),
        _way([10, 40], [10, 10], "footway", way_id=30),
    ]
    res = recall.evaluate_corridor(
        "synth", _synth_scenes(), base_els, later_els, "2024-07-27",
        modes=("v04_current_osm", "v04_baseline_osm", "v05_linear_roads"),
        split="dev",
    )
    assert res["segments_total"] == 1
    assert res["segments"][0]["highway"] == "service"
    assert res["modes"]["v04_current_osm"]["segments_hit"] == 0
    assert res["modes"]["v04_baseline_osm"]["segments_hit"] == 0
    assert res["modes"]["v05_linear_roads"]["segments_hit"] == 1
    assert res["modes"]["v05_linear_roads"]["length_weighted_recall"] == 1.0


def test_aggregate_dev_and_held_out_splits_and_markdown():
    base_els = [_way([2, 2], [1, 58], "residential", way_id=10)]
    later_els = base_els + [_way([2, 35], [30, 30], "residential", way_id=20)]
    r1 = recall.evaluate_corridor("c_dev", _synth_scenes(), base_els, later_els, "2024-07-27",
                                  modes=("v04_current_osm", "v05_linear_roads"), split="dev")
    r2 = recall.evaluate_corridor("c_ho", _synth_scenes(), base_els, later_els, "2024-07-27",
                                  modes=("v04_current_osm", "v05_linear_roads"), split="held_out")
    agg = recall.aggregate_results([r1, r2], ("v04_current_osm", "v05_linear_roads"))
    assert set(agg.keys()) == {"all", "dev", "held_out"}
    assert agg["all"]["v05_linear_roads"]["segments_hit"] == 2
    assert agg["held_out"]["v05_linear_roads"]["length_weighted_recall"] == 1.0
    md = recall.render_markdown({
        "generated": "2026-12-29", "modes": ["v04_current_osm", "v05_linear_roads"],
        "params": {"top_k": 25}, "caveats": recall.CAVEATS, "aggregate": agg, "corridors": [r1, r2],
    })
    assert "Held-Out (Evaluation) Corridors" in md
    assert "NOT human-verified ground truth" in md


def test_cli_recall_test_subcommand_parses():
    ap = cli.build_parser()
    a = ap.parse_args(["recall-test", "--config", "cfg.json", "--out-dir", "out"])
    assert a.cmd == "recall-test" and a.config == "cfg.json"
