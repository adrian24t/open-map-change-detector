import pytest

from open_map_change import osm

BBOX = (1.0, 2.0, 1.01, 2.01)


def test_truncated_overpass_answer_is_rejected(tmp_path, monkeypatch):
    answers = {"a": {"elements": [], "remark": "runtime error: Query timed out"},
               "b": {"elements": [{"type": "way"}]}}
    monkeypatch.setattr(osm, "post_form_json", lambda url, form, timeout: dict(answers[url]))
    d = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b"], log=lambda s: None)
    assert d["_source"] == "b" and len(d["elements"]) == 1


def test_second_pass_after_all_mirrors_fail(tmp_path, monkeypatch):
    calls, waits = [], []

    def post(url, form, timeout):
        calls.append(url)
        if len(calls) <= 2:
            raise OSError("504")
        return {"elements": [{"type": "way", "tags": {"highway": "residential"}}]}

    monkeypatch.setattr(osm, "post_form_json", post)
    osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b"], sleep=waits.append, log=lambda s: None)
    assert calls == ["a", "b", "a"] and waits == [2.0, 15.0]


def test_gives_up_with_every_error(tmp_path, monkeypatch):
    def post(url, form, timeout):
        raise OSError("down")

    monkeypatch.setattr(osm, "post_form_json", post)
    with pytest.raises(RuntimeError, match="all Overpass mirrors failed"):
        osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], sleep=lambda s: None, log=lambda s: None)
    assert not list(tmp_path.glob("osm_*.json"))


def test_overpass_query_baseline_date_header():
    q_cur = osm.overpass_query(BBOX)
    assert "[date:" not in q_cur and "[timeout:15]" in q_cur
    q_hist = osm.overpass_query(BBOX, date="2024-07-27")
    assert '[date:"2024-07-27T00:00:00Z"]' in q_hist and "[timeout:60]" in q_hist


def test_fetch_roads_baseline_date_uses_separate_cache_file(tmp_path, monkeypatch):
    seen = []

    def post(url, form, timeout):
        seen.append((form["data"], timeout))
        return {"elements": [{"type": "way", "tags": {"highway": "residential"}, "geometry": []}]}

    monkeypatch.setattr(osm, "post_form_json", post)
    d_base = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], date="2024-07-27", log=lambda s: None)
    d_cur = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], date=None, log=lambda s: None)
    assert d_base["_osm_date"] == "2024-07-27T00:00:00Z"
    assert "_osm_date" not in d_cur
    assert len(seen) == 2
    assert '[date:"2024-07-27T00:00:00Z"]' in seen[0][0] and seen[0][1] == 75
    assert "[date:" not in seen[1][0] and seen[1][1] == 20
    files = sorted(p.name for p in tmp_path.glob("osm_*.json"))
    assert len(files) == 2 and any("2024-07-27" in f for f in files)


def test_drivable_road_lines_filters_non_drivable():
    els = [
        {"type": "way", "tags": {"highway": "residential"}, "geometry": [{"lon": 0, "lat": 0}]},
        {"type": "way", "tags": {"highway": "service"}, "geometry": [{"lon": 0, "lat": 0}]},
        {"type": "way", "tags": {"highway": "primary_link"}, "geometry": [{"lon": 0, "lat": 0}]},
        {"type": "way", "tags": {"highway": "footway"}, "geometry": [{"lon": 0, "lat": 0}]},
        {"type": "way", "tags": {"highway": "construction"}, "geometry": [{"lon": 0, "lat": 0}]},
        {"type": "node", "tags": {"highway": "residential"}},
    ]
    driv = osm.drivable_road_lines(els)
    assert [w["tags"]["highway"] for w in driv] == ["residential", "service", "primary_link"]
