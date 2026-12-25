import json
import os

import pytest
from fixtures_candidates import feature, write

from open_map_change import batch
from open_map_change.cli import build_parser, main


def config(tmp_path, corridors, defaults=None, name="c.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"defaults": defaults or {}, "corridors": corridors}))
    return str(p)


def fake_runner(fail=()):
    def run(argv):
        a = build_parser().parse_args(argv)
        if a.name in fail:
            raise SystemExit("no usable scene")
        os.makedirs(a.out_dir, exist_ok=True)
        from pathlib import Path
        write(Path(a.out_dir) / f"{a.name}_candidates.geojson", [feature(1, 2, aoi=a.name)])
        with open(os.path.join(a.out_dir, f"{a.name}_summary.json"), "w") as fh:
            json.dump({"counts": {"candidates": 1, "tiers": {"tier1": 0, "tier2": 1, "tier3": 0}},
                       "kartaview_fetch": {"complete": False}}, fh)
        return 0
    return run


def test_argv_handles_negative_coordinates_and_defaults(tmp_path):
    c = batch.load_config(config(tmp_path, [{"name": "a", "bbox": [-70.1, -33.5, -70.0, -33.4]}],
                                 {"z_thr": 2.0, "no_kartaview": True}))[0]
    a = build_parser().parse_args(batch.to_argv(c, str(tmp_path)))
    assert a.bbox == "-70.1,-33.5,-70.0,-33.4" and a.z_thr == 2.0 and a.no_kartaview


@pytest.mark.parametrize("corridors", [[], [{"name": "a"}], [{"name": "a", "bbox": "1,2,3,4", "zthr": 1}],
                                       [{"name": "a b", "bbox": "1,2,3,4"}, {"name": "a_b", "bbox": "1,2,3,4"}]])
def test_bad_config_fails_before_running(tmp_path, corridors):
    with pytest.raises(ValueError):
        batch.load_config(config(tmp_path, corridors))


def test_one_failure_does_not_stop_the_batch(tmp_path):
    cfg = config(tmp_path, [{"name": n, "bbox": "1,2,3,4"} for n in ("a", "bad", "c")])
    out = tmp_path / "out"
    assert batch.run_batch(cfg, str(out), fake_runner(fail={"bad"}), log=lambda s: None) == 1
    rows = json.loads((out / "batch_summary.json").read_text())["corridors"]
    assert [r["status"] for r in rows] == ["ok", "failed", "ok"] and rows[0]["kartaview"] == "PARTIAL"
    assert "no usable scene" in (out / "batch_summary.md").read_text()
    assert (out / "triage_map.html").exists()


def test_all_ok_exits_zero(tmp_path):
    cfg = config(tmp_path, [{"name": "a", "bbox": "1,2,3,4"}])
    assert batch.run_batch(cfg, str(tmp_path / "o"), fake_runner(), log=lambda s: None) == 0


def test_shipped_example_config_is_valid():
    path = os.path.join(os.path.dirname(__file__), "..", "examples", "batch.json")
    assert len(batch.load_config(path)) == 3


def test_cli_batch_bad_config(tmp_path, capsys):
    assert main(["batch", "--config", str(tmp_path / "missing.json")]) == 2
    assert "error:" in capsys.readouterr().err
