import threading
import time

import pytest

from open_map_change import kartaview as kv

BBOX = (23.50, 46.75, 23.53, 46.77)
NOSLEEP = lambda s: None


def photo(i, shot, lat=46.76, lng=23.51, added=None):
    return {"id": str(i), "lat": str(lat), "lng": str(lng), "shotDate": shot + " 10:00:00",
            "dateAdded": (added or shot) + " 12:00:00", "sequenceId": "7", "sequenceIndex": "3"}


def resp(data, more=False, code=600):
    return {"status": {"apiCode": code, "apiMessage": "x"}, "result": {"data": data, "hasMoreData": more}}


def test_tile_grid_covers_every_corner():
    for bbox in [BBOX, (106.70, -6.11, 106.74, -6.07), (10.0, 59.0, 10.02, 59.01), (0, -0.01, 0.02, 0.01)]:
        pts = kv.tile_grid(bbox)
        lo0, la0, lo1, la1 = bbox
        for i in range(11):
            for j in range(11):
                la, lo = la0 + (la1 - la0) * i / 10, lo0 + (lo1 - lo0) * j / 10
                assert min(kv.haversine_m(la, lo, a, b) for a, b in pts) <= 500


def test_early_cutoff_stops_at_first_fully_old_page():
    pages = {1: [photo(9, "2026-01-01")], 2: [photo(5, "2023-01-01")], 3: [photo(1, "2019-01-01")]}
    seen = []

    def getter(url, p):
        seen.append(p["page"])
        assert p["orderBy"] == "id" and p["orderDirection"] == "desc"
        return resp(pages[p["page"]], more=p["page"] < 3)

    data, n, complete = kv._circle(46.76, 23.51, since="2024-06-01", getter=getter)
    assert seen == [1, 2] and n == 2 and complete
    assert [p["id"] for p in data] == ["9", "5"]  # the old page is kept as stale evidence


def test_late_upload_of_new_capture_is_not_cut_off():
    pages = {1: [photo(9, "2019-01-01", added="2026-02-01")], 2: [photo(8, "2025-05-05")]}
    data, n, _ = kv._circle(1, 2, since="2024-01-01", getter=lambda u, p: resp(pages[p["page"]], p["page"] < 2))
    assert n == 2 and len(data) == 2


def test_no_cutoff_reads_every_page():
    _, n, complete = kv._circle(1, 2, getter=lambda u, p: resp([photo(p["page"], "2001-01-01")], p["page"] < 5))
    assert n == 5 and complete


def test_page_cap_is_reported_incomplete():
    _, _, complete = kv._circle(1, 2, max_pages=2, getter=lambda u, p: resp([photo(1, "2026-01-01")], True))
    assert not complete


def test_retry_with_backoff_then_success():
    calls, waits = [], []

    def getter(u, p):
        calls.append(1)
        if len(calls) < 3:
            raise OSError("boom")
        return resp([photo(1, "2026-01-01")])

    data, _ = kv._page(1, 2, 500, 1, getter, sleep=waits.append)
    assert len(data) == 1 and waits == [1.0, 2.0]


def test_api_level_error_is_not_read_as_empty():
    with pytest.raises(kv.KartaViewError):
        kv._page(1, 2, 500, 1, lambda u, p: resp([], code=610), sleep=NOSLEEP)


def test_concurrency_is_bounded(tmp_path):
    lock, live, peak = threading.Lock(), [0], [0]

    def getter(u, p):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.01)
        with lock:
            live[0] -= 1
        return resp([])

    d = kv.fetch_photos(BBOX, str(tmp_path), getter=getter, workers=32, log=NOSLEEP)
    assert d["workers"] == 4 and 1 < peak[0] <= 4 and d["complete"]


def test_dedup_bbox_filter_and_disk_cache(tmp_path):
    calls = []

    def getter(u, p):
        calls.append(1)
        return resp([photo(1, "2026-01-01"), photo(2, "2026-01-01", lat=10.0)])

    d = kv.fetch_photos(BBOX, str(tmp_path), getter=getter, log=NOSLEEP, since="2024-01-01")
    assert [p["id"] for p in d["photos"]] == ["1"]
    assert d["photos"][0]["sequenceIndex"] == "3"
    n = len(calls)
    again = kv.fetch_photos(BBOX, str(tmp_path), getter=getter, log=NOSLEEP, since="2024-01-01")
    assert len(calls) == n and again["photos"] == d["photos"]
    kv.fetch_photos(BBOX, str(tmp_path), getter=getter, log=NOSLEEP, since="2025-01-01")
    assert len(calls) > n  # a different cutoff is a different cache entry


def test_failed_tiles_are_reported_and_resumed(tmp_path):
    pts = kv.tile_grid(BBOX)
    bad = f"{pts[0][0]:.6f}"
    broken, calls = [True], []

    def getter(u, p):
        calls.append(1)
        if broken[0] and p["lat"] == bad:
            raise OSError("down")
        return resp([])

    d = kv.fetch_photos(BBOX, str(tmp_path), getter=getter, log=NOSLEEP, sleep=NOSLEEP)
    assert not d["complete"] and d["failed_tiles"] and d["errors"]
    broken[0] = False
    calls.clear()
    d2 = kv.fetch_photos(BBOX, str(tmp_path), getter=getter, log=NOSLEEP)
    assert d2["complete"] and len(calls) == len(d["failed_tiles"])  # only the missing tiles


def test_exhausted_budget_is_partial_not_cached(tmp_path):
    d = kv.fetch_photos(BBOX, str(tmp_path), getter=lambda u, p: resp([]), budget_s=-1, log=NOSLEEP)
    assert not d["complete"] and len(d["failed_tiles"]) == d["grid_points"]
    assert not list(tmp_path.glob("kartaview_*.json"))


def test_probe_clamps_radius_and_reads_one_page():
    got = []

    def getter(u, p):
        got.append(p)
        return resp([photo(1, "2019-01-01")], more=True)

    assert len(kv.probe(1, 2, 9000, getter=getter)) == 1
    assert len(got) == 1 and got[0]["radius"] == 500
