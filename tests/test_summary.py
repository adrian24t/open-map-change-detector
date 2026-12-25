import json

import pytest

from open_map_change import summary
from open_map_change.cli import main


def doc(name, **extra):
    return {"name": name, "bbox": [106.70, -6.11, 106.73, -6.08], "osm_highway_ways": 100,
            "dates": {"baseline": "2024-05-28", "target": "2026-06-19"},
            "kartaview_fetch": {"complete": True},
            "counts": {"candidates": 4, "tiers": {"tier1": 1, "tier2": 1, "tier3": 2},
                       "kv_status": {"post_baseline": 1, "stale_kv_only": 0, "none": 3}}} | extra


def run_dir(tmp_path, name, **extra):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}_summary.json").write_text(json.dumps(doc(name, **extra)))
    return str(d)


def rows_of(tmp_path, *dirs):
    out = tmp_path / "s.json"
    assert main(["summary", *dirs, "-o", str(tmp_path / "s.md"), "--json", str(out)]) == 0
    return json.loads(out.read_text())["corridors"], (tmp_path / "s.md").read_text()


def test_compares_several_cities(tmp_path):
    cover = {"aoi_area_km2": 11.0, "drivable_road_density_km_per_km2": 9.5, "osm_drivable_length_km": 104.5,
             "drivable_road_post_baseline_kv_pct": 12.0, "valid_pixel_pct": 88.0, "kv_complete": True}
    dirs = [run_dir(tmp_path, n, coverage=cover) for n in ("pik2", "bekasi", "cluj", "hcmc")]
    rows, md = rows_of(tmp_path, *dirs)
    assert [r["corridor"] for r in rows] == ["pik2", "bekasi", "cluj", "hcmc"]
    r = rows[0]
    assert (r["p1"], r["p2"], r["p3"], r["candidates_post_baseline_kv_pct"]) == (1, 1, 2, 25.0)
    assert r["drivable_road_density"] == 9.5 and r["road_post_baseline_kv_pct"] == 12.0
    assert md.count("\n| ") >= 4 and "not accuracy" in md


def test_older_outputs_show_na_instead_of_zero(tmp_path):
    rows, md = rows_of(tmp_path, run_dir(tmp_path, "old"))
    r = rows[0]
    assert r["drivable_road_density"] is None and r["composite_clear_pct"] is None and r["review_lanes"] is None
    assert r["aoi_km2"] == pytest.approx(11.0, abs=0.1) and "n/a" in md


def test_skipped_kartaview_is_unknown_not_zero(tmp_path):
    rows, _ = rows_of(tmp_path, run_dir(tmp_path, "nokv", kartaview_fetch={}))
    assert rows[0]["candidates_post_baseline_kv_pct"] is None


def test_partial_fetch_is_marked_as_lower_bound(tmp_path):
    _, md = rows_of(tmp_path, run_dir(tmp_path, "p", kartaview_fetch={"complete": False}))
    assert "≥25.0 (partial fetch)" in md


def test_composite_clear_pct_is_the_worst_role_and_lanes_are_listed(tmp_path):
    comp = {"roles": {"baseline": {"valid_pct": 99.0}, "target": {"valid_pct": 91.5}}}
    base = doc("x")
    base["counts"]["review_lanes"] = dict(zip(summary.LANES, (2, 1, 0, 1)))
    rows, md = rows_of(tmp_path, run_dir(tmp_path, "c", composite=comp, counts=base["counts"]))
    assert rows[0]["composite_clear_pct"] == 91.5 and "2/1/0/1" in md


def test_parent_batch_directory_is_searched_one_level_down(tmp_path):
    for n in ("a", "b"):
        run_dir(tmp_path / "out", n)
    (tmp_path / "out" / "batch_summary.json").write_text(json.dumps({"corridors": []}))
    rows, _ = rows_of(tmp_path, str(tmp_path / "out"))
    assert [r["corridor"] for r in rows] == ["a", "b"]


def test_same_file_twice_is_counted_once_and_stdout_works(tmp_path, capsys):
    d = run_dir(tmp_path, "a")
    assert main(["summary", d, f"{d}/a_summary.json"]) == 0
    assert capsys.readouterr().out.count("| a |") == 1


@pytest.mark.parametrize("make", ["missing", "empty", "corrupt"])
def test_bad_inputs_exit_2_with_a_message(tmp_path, capsys, make):
    d = tmp_path / make
    if make != "missing":
        d.mkdir()
    if make == "corrupt":
        (d / "x_summary.json").write_text("{")
    assert main(["summary", str(d)]) == 2
    assert "error:" in capsys.readouterr().err


def test_repeated_corridor_names_are_told_apart_by_file(tmp_path):
    d = tmp_path / "comp"
    d.mkdir()
    for stem in ("x_single", "x_composite"):
        (d / f"{stem}_summary.json").write_text(json.dumps(doc("x")))
    _, md = rows_of(tmp_path, str(d))
    assert "x (x_single)" in md and "x (x_composite)" in md
