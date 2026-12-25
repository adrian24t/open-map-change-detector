"""Temporal-aware KartaView 2.0 client (street-level imagery, CC BY-SA 4.0).

Fixes the POC's pre-change bug: a nearby KartaView photo only corroborates a satellite change
if it was captured strictly *after* the baseline scene date. Older nearby photos are reported
as stale_kv_only and never promote a candidate to Tier 1.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor

from .http import get_json

API = "https://api.kartaview.org/2.0/photo/"
PAGE_SIZE = 100  # larger values make the API silently return nothing
MAX_WORKERS = 4
KEEP = ["id", "sequenceId", "sequenceIndex", "shotDate", "dateAdded", "lat", "lng", "heading", "projection", "fileurlLTh"]


class KartaViewError(RuntimeError):
    pass


def _page(lat, lng, radius, page, getter, retries=2, backoff=1.0, sleep=time.sleep):
    """One API page, newest upload first, with polite retry and exponential backoff."""
    params = {"lat": f"{lat:.6f}", "lng": f"{lng:.6f}", "radius": int(radius), "page": page,
              "itemsPerPage": PAGE_SIZE, "orderBy": "id", "orderDirection": "desc"}
    for attempt in range(retries + 1):
        try:
            d = getter(API, params)
            status = d.get("status") or {}
            if int(status.get("apiCode", 600)) != 600:
                raise KartaViewError(f"apiCode {status.get('apiCode')}: {status.get('apiMessage')}")
            res = d.get("result") or {}
            return res.get("data") or [], bool(res.get("hasMoreData"))
        except Exception:
            if attempt == retries:
                raise
            sleep(backoff * 2 ** attempt)


def _added_day(p) -> str:
    return (p.get("dateAdded") or "")[:10]


def _circle(lat, lng, radius=500, max_pages=200, since=None, getter=None, deadline=None, sleep=time.sleep):
    """All photos in one circle. Returns (photos, pages, complete).

    Pages arrive newest upload first. A photo cannot be shot after it was uploaded, so once a whole
    page was uploaded on or before `since`, no later page can hold a post-`since` capture and
    paging stops. The photos already fetched (including older ones) are kept as stale evidence.
    """
    getter = getter or get_json
    out, page = [], 1
    while page <= max_pages:
        if deadline is not None and time.time() > deadline:
            return out, page - 1, False
        data, more = _page(lat, lng, radius, page, getter, sleep=sleep)
        out += data
        if not more or not data:
            return out, page, True
        if since and all(_added_day(p) and _added_day(p) <= since for p in data):
            return out, page, True
        page += 1
    return out, max_pages, False


def tile_grid(bbox, side_m: float = 700.0):
    """Circle centres whose 500 m radius covers the bbox (700 m squares, half-diagonal 495 m)."""
    lo0, la0, lo1, la1 = bbox
    dlat = side_m / 111_320.0
    widest = 0.0 if la0 <= 0 <= la1 else min(abs(la0), abs(la1))
    dlon = side_m / (111_320.0 * max(math.cos(math.radians(widest)), 0.01))
    rows = max(1, math.ceil((la1 - la0) / dlat))
    cols = max(1, math.ceil((lo1 - lo0) / dlon))
    slat, slon = (la1 - la0) / rows, (lo1 - lo0) / cols
    return [(la0 + (i + 0.5) * slat, lo0 + (j + 0.5) * slon) for i in range(rows) for j in range(cols)]


def _slim(p):
    return {k: p.get(k) for k in KEEP}


def _write_json(path, obj):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def fetch_photos(bbox, cache_dir: str | None, name: str = "aoi", refresh: bool = False, log=print,
                 budget_s: float = 240.0, since: str | None = None, workers: int = 4,
                 getter=None, sleep=time.sleep) -> dict:
    """Public KartaView photos in bbox: concurrent tiles, early date cutoff, resumable disk cache.

    `since` (YYYY-MM-DD) limits paging to what is needed to see every capture after that date.
    Each finished tile is cached on its own, so a run that hits the budget or a network error
    resumes where it stopped. Failed tiles are listed in `failed_tiles` and `complete` is False;
    an incomplete result is never cached as the final answer.
    """
    workers = max(1, min(int(workers), MAX_WORKERS))
    key = hashlib.sha1((",".join(f"{v:.6f}" for v in bbox) + f"|{since}|v2").encode()).hexdigest()[:8]
    path = tile_dir = None
    if cache_dir:
        path = os.path.join(cache_dir, f"kartaview_{key}.json")
        tile_dir = os.path.join(cache_dir, "kv_tiles")
        os.makedirs(tile_dir, exist_ok=True)
        cached = None if refresh else _read_json(path)
        if cached is not None:
            log(f"[kartaview] cached {len(cached['photos'])} photos")
            return cached
    lo0, la0, lo1, la1 = bbox
    pts = tile_grid(bbox)
    t0 = time.time()
    deadline = t0 + budget_s

    def one(pt):
        tpath = os.path.join(tile_dir, f"{pt[0]:.6f}_{pt[1]:.6f}_{since or 'all'}.json") if tile_dir else None
        if tpath and not refresh:
            hit = _read_json(tpath)
            if hit is not None:
                return hit["photos"], 0, True, None
        try:
            data, pages, complete = _circle(*pt, since=since, getter=getter, deadline=deadline, sleep=sleep)
        except Exception as e:
            return [], 0, False, str(e)
        data = [_slim(p) for p in data]
        if complete and tpath:
            _write_json(tpath, {"photos": data})
        return data, pages, complete, None if complete else "time budget or page cap reached"

    photos, errors, failed, pages = {}, [], [], 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for pt, (data, n, complete, err) in zip(pts, pool.map(one, pts)):
            pages += n
            if not complete:
                failed.append([round(pt[0], 6), round(pt[1], 6)])
                errors.append(f"{pt[0]:.4f},{pt[1]:.4f}: {err}")
            for p in data:
                try:
                    la, ln = float(p["lat"]), float(p["lng"])
                except (KeyError, TypeError, ValueError):
                    continue
                if la0 - 0.002 <= la <= la1 + 0.002 and lo0 - 0.002 <= ln <= lo1 + 0.002:
                    photos[str(p["id"])] = p
    d = {"source": API, "license": "CC BY-SA 4.0", "bbox": list(bbox), "since": since,
         "grid_points": len(pts), "pages_requested": pages, "workers": workers,
         "complete": not failed, "failed_tiles": failed, "errors": errors,
         "elapsed_s": round(time.time() - t0, 1), "fetched": time.strftime("%Y-%m-%d %H:%M"),
         "photos": sorted(photos.values(), key=lambda p: str(p["id"]))}
    if path and not failed:
        _write_json(path, d)
    log(f"[kartaview] {len(photos)} photos from {len(pts)} tiles / {pages} pages, "
        f"{len(failed)} incomplete tiles, {d['elapsed_s']}s ({workers} workers)")
    return d


def probe(lat, lng, radius, getter=None, sleep=time.sleep) -> list:
    """Newest page around one point. Used to find stale-only evidence that early cutoff skipped."""
    data, _ = _page(lat, lng, min(max(int(radius), 1), 500), 1, getter or get_json, sleep=sleep)
    return [_slim(p) for p in data]


def shot_day(p) -> str:
    return (p.get("shotDate") or "")[:10]


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def classify_hits(hits: list[dict], baseline_date: str) -> dict:
    """Split nearby KartaView hits into post-baseline (usable corroboration) and stale.

    A hit is post-baseline only if its capture date is strictly newer than baseline_date.
    """
    post = [h for h in hits if h.get("date") and h["date"] > baseline_date]
    stale = [h for h in hits if not (h.get("date") and h["date"] > baseline_date)]
    if post:
        status = "post_baseline"
    elif stale:
        status = "stale_kv_only"
    else:
        status = "none"
    return {"kv_status": status, "post_baseline_hits": post, "stale_hits": stale}


def assign_tier(kv_status: str, shape_class: str) -> tuple[int, str]:
    if kv_status == "post_baseline":
        return 1, "Tier 1 (High): satellite change + OSM gap + post-baseline KartaView capture nearby"
    if shape_class == "linear_corridor":
        return 2, "Tier 2 (Medium): linear satellite change + OSM gap, needs street-level / field check"
    if shape_class == "parcel_edge":
        return 3, "Tier 3 (Low / Watch): edge strip of a changed parcel, not a distinct road"
    return 3, "Tier 3 (Low / Watch): non-linear earthwork / parcel clearing"
