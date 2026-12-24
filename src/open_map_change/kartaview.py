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

from .http import get_json

API = "https://api.kartaview.org/2.0/photo/"
KEEP = ["id", "sequenceId", "shotDate", "dateAdded", "lat", "lng", "heading", "projection", "fileurlLTh"]


def _circle(lat, lng, radius=500, max_pages=40):
    out, page = [], 1
    while page <= max_pages:
        d = get_json(API, {"lat": f"{lat:.6f}", "lng": f"{lng:.6f}", "radius": radius,
                           "page": page, "itemsPerPage": 100})
        res = d.get("result") or {}
        data = res.get("data") or []
        out += data
        if not res.get("hasMoreData") or not data:
            break
        page += 1
    return out


def fetch_photos(bbox, cache_dir: str, name: str = "aoi", refresh: bool = False, log=print,
                 budget_s: float = 240.0) -> dict:
    """All public KartaView photos in bbox (grid of 500 m radius queries). Cached."""
    os.makedirs(cache_dir, exist_ok=True)
    h = hashlib.sha1(",".join(f"{v:.6f}" for v in bbox).encode()).hexdigest()[:8]
    path = os.path.join(cache_dir, f"kartaview_{h}.json")
    if os.path.exists(path) and not refresh:
        d = json.load(open(path))
        log(f"[kartaview] cached {len(d['photos'])} photos")
        return d
    lo0, la0, lo1, la1 = bbox
    step = 0.0063  # ~700 m
    pts, lat = [], la0
    while lat <= la1 + step:
        lon = lo0
        while lon <= lo1 + step:
            pts.append((lat, lon)); lon += step
        lat += step
    photos, errors, t0 = {}, [], time.time()
    for la_c, lo_c in pts:
        if time.time() - t0 > budget_s:
            errors.append("time budget exceeded; partial coverage")
            break
        try:
            for p in _circle(la_c, lo_c):
                try:
                    la, ln = float(p["lat"]), float(p["lng"])
                except (KeyError, TypeError, ValueError):
                    continue
                if la0 - 0.002 <= la <= la1 + 0.002 and lo0 - 0.002 <= ln <= lo1 + 0.002:
                    photos[str(p["id"])] = {k: p.get(k) for k in KEEP}
        except Exception as e:
            errors.append(f"{la_c:.4f},{lo_c:.4f}: {e}")
    d = {"source": API, "license": "CC BY-SA 4.0", "bbox": list(bbox), "grid_points": len(pts),
         "errors": errors, "fetched": time.strftime("%Y-%m-%d %H:%M"), "photos": list(photos.values())}
    if photos or not errors:
        json.dump(d, open(path, "w"))
    log(f"[kartaview] {len(photos)} photos from {len(pts)} grid points, {len(errors)} errors, {time.time() - t0:.1f}s")
    return d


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
