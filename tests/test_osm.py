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
        return {"elements": []}

    monkeypatch.setattr(osm, "post_form_json", post)
    osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a", "b"], sleep=waits.append, log=lambda s: None)
    assert calls == ["a", "b", "a"] and waits == [15.0]


def test_gives_up_with_every_error(tmp_path, monkeypatch):
    def post(url, form, timeout):
        raise OSError("down")

    monkeypatch.setattr(osm, "post_form_json", post)
    with pytest.raises(RuntimeError, match="all Overpass mirrors failed"):
        osm.fetch_roads(BBOX, str(tmp_path), mirrors=["a"], sleep=lambda s: None, log=lambda s: None)
    assert not list(tmp_path.glob("osm_*.json"))
