import json

import pytest

from open_map_change import osm

BBOX = (1.0, 2.0, 1.01, 2.01)
ROAD = {"type": "way", "tags": {"highway": "residential"}, "geometry": []}


def test_timeout_on_every_mirror_raises_clean_error(tmp_path, monkeypatch):
    calls = []

    def post(url, form, timeout):
        calls.append(url)
        raise TimeoutError("mock Overpass timeout")

    monkeypatch.setattr(osm, "post_form_json", post)
    with pytest.raises(osm.OverpassUnavailable, match="all Overpass mirrors failed"):
        osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b"], sleep=lambda s: None, log=lambda s: None)
    assert calls == ["a", "b", "a", "b"]  # retried, and the fallback mirror was tried
    assert not list(tmp_path.glob("osm_*.json"))


def test_timeout_falls_back_to_next_mirror(tmp_path, monkeypatch):
    def post(url, form, timeout):
        if url == "a":
            raise TimeoutError("mock Overpass timeout")
        return {"elements": [ROAD]}

    monkeypatch.setattr(osm, "post_form_json", post)
    d = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b"], sleep=lambda s: None, log=lambda s: None)
    assert d["_source"] == "b" and d["_osm_status"] == "ok"


def test_backoff_grows_between_retries(tmp_path, monkeypatch):
    waits = []

    def post(url, form, timeout):
        raise TimeoutError("t")

    monkeypatch.setattr(osm, "post_form_json", post)
    with pytest.raises(osm.OverpassUnavailable):
        osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b", "c"], sleep=waits.append, log=lambda s: None)
    assert waits == [2.0, 4.0, 15.0, 15.0, 15.0]  # 15 s pause before each new pass over the mirrors


def test_timeout_with_refresh_uses_stale_cache_and_marks_degraded(tmp_path, monkeypatch):
    monkeypatch.setattr(osm, "post_form_json", lambda url, form, timeout: {"elements": [ROAD]})
    osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], log=lambda s: None)

    def boom(url, form, timeout):
        raise TimeoutError("mock Overpass timeout")

    monkeypatch.setattr(osm, "post_form_json", boom)
    d = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], refresh=True, sleep=lambda s: None, log=lambda s: None)
    assert d["elements"] == [ROAD] and d["_osm_status"] == "degraded_stale_cache"


def test_empty_answer_is_retried_on_next_mirror_and_not_cached(tmp_path, monkeypatch):
    answers = {"a": {"elements": [], "remark": ""}, "b": {"elements": [ROAD]}}
    monkeypatch.setattr(osm, "post_form_json", lambda url, form, timeout: dict(answers[url]))
    d = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b"], sleep=lambda s: None, log=lambda s: None)
    assert d["_source"] == "b" and len(d["elements"]) == 1


def test_empty_everywhere_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setattr(osm, "post_form_json", lambda url, form, timeout: {"elements": [], "remark": ""})
    with pytest.raises(osm.EmptyOsmError, match="--allow-empty-osm"):
        osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b"], sleep=lambda s: None, log=lambda s: None)
    assert not list(tmp_path.glob("osm_*.json"))


def test_empty_allowed_explicitly_is_marked(tmp_path, monkeypatch):
    monkeypatch.setattr(osm, "post_form_json", lambda url, form, timeout: {"elements": [], "remark": ""})
    d = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], sleep=lambda s: None, log=lambda s: None,
                        allow_empty=True)
    assert d["elements"] == [] and d["_osm_status"] == "empty_allowed"


def test_previously_cached_empty_file_is_not_trusted(tmp_path, monkeypatch):
    monkeypatch.setattr(osm, "post_form_json", lambda url, form, timeout: {"elements": [], "remark": ""})
    osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], sleep=lambda s: None, log=lambda s: None, allow_empty=True)
    calls = []

    def post(url, form, timeout):
        calls.append(url)
        return {"elements": [ROAD]}

    monkeypatch.setattr(osm, "post_form_json", post)
    d = osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], sleep=lambda s: None, log=lambda s: None)
    assert calls == ["a"] and len(d["elements"]) == 1


def test_context_fetch_still_accepts_empty(tmp_path, monkeypatch):
    # no buildings in an area is a normal answer for the optional context query
    monkeypatch.setattr(osm, "post_form_json", lambda url, form, timeout: {"elements": []})
    d = osm.fetch_context(BBOX, str(tmp_path), mirrors=["a"], log=lambda s: None)
    assert d["elements"] == []
