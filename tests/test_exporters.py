import csv
import io
import json

import pytest
from fixtures_candidates import feature, write

from open_map_change import exporters as ex
from open_map_change.cli import main


@pytest.fixture
def path(tmp_path):
    return write(tmp_path / "c.geojson", [
        feature(1, 3), feature(2, 2, "linear_corridor", area=900), feature(3, 2, "linear_corridor", area=4000),
        feature(4, 1, kv="post_baseline", hits=[{"sequence_id": "77", "sequence_index": "5"}]),
        feature(5, 2, "linear_corridor", kv="stale_kv_only")])


def test_loader_skips_centroid_points(path):
    assert len(ex.load_candidates(path)) == 5


def test_loader_rejects_non_detector_files(tmp_path):
    bad = write(tmp_path / "x.geojson", [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 2]},
                                          "properties": {}}])
    with pytest.raises(ValueError):
        ex.load_candidates(bad)


def test_duplicate_ids_across_files_are_rejected(path):
    with pytest.raises(ValueError):
        ex.load_many([path, path])


def test_ranking(path):
    assert [f["properties"]["id"][-2:] for f in ex.load_many([path])] == ["04", "05", "03", "02", "01"]


def test_links(path):
    ln = ex.links(ex.load_many([path])[0])
    assert ln["osm_id_editor"].startswith("https://www.openstreetmap.org/edit?editor=id#map=17/46.750100/")
    assert ln["kartaview"] == "https://kartaview.org/details/77/5/track-info"
    q = dict(kv.split("=") for kv in ln["josm_remote"].split("?")[1].split("&"))
    assert float(q["left"]) < float(q["right"]) and float(q["bottom"]) < float(q["top"])


def test_non_numeric_sequence_is_not_put_in_a_url():
    f = feature(1, 1, hits=[{"sequence_id": "1/../x", "sequence_index": "2"}])
    assert "/map/@" in ex.links(f)["kartaview"]


def test_csv(path):
    rows = list(csv.DictReader(io.StringIO(ex.export([path], "csv"))))
    assert [r["rank"] for r in rows] == ["1", "2", "3", "4", "5"]
    assert rows[0]["priority"] == "P1" and list(rows[0]) == ex.CSV_COLUMNS


def test_csv_neutralises_formulas():
    f = feature(1, 1, aoi='=HYPERLINK("x")')
    assert next(csv.DictReader(io.StringIO(ex.to_csv([f]))))["aoi"].startswith("'=")


def test_maproulette(path):
    d = json.loads(ex.export([path], "maproulette"))
    assert d["type"] == "FeatureCollection" and len(d["features"]) == 5
    p = d["features"][0]["properties"]
    assert p["priority"] == "P1" and "[Open in iD](https://www.openstreetmap.org/" in p["instruction"]
    assert len({f["id"] for f in d["features"]}) == 5


def test_eval_bridge_has_the_matcher_fields(path):
    dets = json.loads(ex.export([path], "eval", corridor="cluj"))["detections"]
    for d in dets:
        assert {"id", "corridor", "lat", "lon", "bbox", "strength"} <= set(d)
        assert d["corridor"] == "cluj" and d["bbox"][0] < d["bbox"][2]
    assert len({d["id"] for d in dets}) == 5


def test_cli_export(path, tmp_path):
    out = tmp_path / "q" / "queue.csv"
    assert main(["export", path, "--format", "csv", "-o", str(out)]) == 0
    assert out.read_text().startswith("rank,id,")


def test_cli_export_bad_input_is_a_clean_error(tmp_path, capsys):
    assert main(["export", str(tmp_path / "nope.geojson"), "--format", "csv"]) == 2
    assert "error:" in capsys.readouterr().err
