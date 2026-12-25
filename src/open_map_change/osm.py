"""City-agnostic OpenStreetMap road fetcher (Overpass, with mirror fallback + caching)
and road-buffer rasterizer."""
from __future__ import annotations

import hashlib
import json
import os
import time

import numpy as np
from PIL import Image, ImageDraw

from .http import post_form_json

OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.osm.jp/api/interpreter",
]


def overpass_query(bbox, pad_deg: float = 0.002) -> str:
    w, s, e, n = bbox
    return (f'[out:json][timeout:15];way["highway"]({s - pad_deg:.6f},{w - pad_deg:.6f},'
            f'{n + pad_deg:.6f},{e + pad_deg:.6f});out tags geom;')


def fetch_roads(bbox, cache_dir: str, name: str = "aoi", refresh: bool = False, log=print,
                mirrors: list[str] | None = None, rounds: int = 2, pause_s: float = 15.0,
                sleep=time.sleep) -> dict:
    """Return Overpass JSON with every highway=* way (geometry) in bbox. Cached on disk."""
    os.makedirs(cache_dir, exist_ok=True)
    h = hashlib.sha1(",".join(f"{v:.6f}" for v in bbox).encode()).hexdigest()[:8]
    path = os.path.join(cache_dir, f"osm_{h}.json")
    if os.path.exists(path) and not refresh:
        d = json.load(open(path))
        log(f"[osm] cached {len(d.get('elements', []))} highway ways ({os.path.basename(path)})")
        return d
    q = overpass_query(bbox)
    errors = []
    urls = mirrors or OVERPASS_MIRRORS
    for attempt, url in ((r, u) for r in range(rounds) for u in urls):
        if attempt and url == urls[0]:
            log(f"[osm] every mirror failed; waiting {pause_s:.0f}s before another pass")
            sleep(pause_s)
        try:
            d = post_form_json(url, {"data": q}, timeout=20)
            if "elements" not in d:
                raise RuntimeError("no elements in response")
            # Overpass can answer 200 with a truncated result; missing roads would look like new ones.
            if "error" in str(d.get("remark", "")).lower():
                raise RuntimeError(f"incomplete result: {d['remark']}")
            d["_source"] = url
            json.dump(d, open(path, "w"))
            log(f"[osm] {len(d['elements'])} highway ways from {url}")
            return d
        except Exception as ex:
            errors.append(f"{url}: {ex}")
            log(f"[osm] mirror failed: {url}: {ex}")
    if os.path.exists(path):
        log("[osm] all mirrors failed; using stale cache")
        return json.load(open(path))
    raise RuntimeError("all Overpass mirrors failed: " + " | ".join(errors))


def road_lines(elements) -> list[dict]:
    """All highway=* ways count as mapped, including construction / path / footway."""
    out = []
    for w in elements:
        if w.get("type", "way") != "way":
            continue
        hw = (w.get("tags") or {}).get("highway")
        if not hw or "geometry" not in w:
            continue
        out.append(w)
    return out


def rasterize_roads(elements, meta, lonlat_to_px) -> np.ndarray:
    """Rasterize OSM road centrelines onto the scene grid -> boolean mask."""
    H, W = meta["shape"]
    im = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(im)
    for w in road_lines(elements):
        g = w["geometry"]
        cols, rows = lonlat_to_px(meta, [p["lon"] for p in g], [p["lat"] for p in g])
        pts = list(zip(cols.tolist(), rows.tolist()))
        if len(pts) >= 2:
            d.line(pts, fill=1, width=1)
    return np.array(im).astype(bool)


def road_buffer_mask(lines: np.ndarray, buffer_m: float, px_m: float, edt) -> np.ndarray:
    """Pixels within buffer_m of any mapped road centreline."""
    if not lines.any():
        return np.zeros_like(lines, dtype=bool)
    return edt(lines) <= (buffer_m / px_m)
