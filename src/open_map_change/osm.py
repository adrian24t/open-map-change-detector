"""City-agnostic OpenStreetMap fetcher (Overpass, with mirror fallback + caching): roads for the
road-buffer mask, and optional building / construction-site polygons as candidate context."""
from __future__ import annotations

import hashlib
import json
import os
import time

import numpy as np
from affine import Affine
from PIL import Image, ImageDraw
from rasterio.features import rasterize as rio_rasterize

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


def context_query(bbox, pad_deg: float = 0.002) -> str:
    """Building footprints and construction sites, ways and multipolygon relations."""
    w, s, e, n = bbox
    box = f"({s - pad_deg:.6f},{w - pad_deg:.6f},{n + pad_deg:.6f},{e + pad_deg:.6f})"
    return ("[out:json][timeout:18];("
            f'way["building"]{box};relation["building"]{box};'
            f'way["landuse"="construction"]{box};relation["landuse"="construction"]{box};'
            ");out tags geom;")


def _bbox_key(bbox) -> str:
    return hashlib.sha1(",".join(f"{v:.6f}" for v in bbox).encode()).hexdigest()[:8]


def _fetch(query: str, path: str, what: str, refresh: bool, log, mirrors, rounds, pause_s, sleep) -> dict:
    if os.path.exists(path) and not refresh:
        with open(path) as fh:
            d = json.load(fh)
        log(f"[osm] cached {len(d.get('elements', []))} {what} ({os.path.basename(path)})")
        return d
    errors = []
    urls = mirrors or OVERPASS_MIRRORS
    for attempt, url in ((r, u) for r in range(rounds) for u in urls):
        if attempt and url == urls[0]:
            log(f"[osm] every mirror failed; waiting {pause_s:.0f}s before another pass")
            sleep(pause_s)
        try:
            d = post_form_json(url, {"data": query}, timeout=20)
            if "elements" not in d:
                raise RuntimeError("no elements in response")
            # Overpass can answer 200 with a truncated result; missing roads would look like new ones.
            if "error" in str(d.get("remark", "")).lower():
                raise RuntimeError(f"incomplete result: {d['remark']}")
            d["_source"] = url
            d["_fetched"] = time.strftime("%Y-%m-%d")
            with open(path, "w") as fh:
                json.dump(d, fh)
            log(f"[osm] {len(d['elements'])} {what} from {url}")
            return d
        except Exception as ex:
            errors.append(f"{url}: {ex}")
            log(f"[osm] mirror failed: {url}: {ex}")
    if os.path.exists(path):
        log("[osm] all mirrors failed; using stale cache")
        with open(path) as fh:
            return json.load(fh)
    raise RuntimeError("all Overpass mirrors failed: " + " | ".join(errors))


def fetch_roads(bbox, cache_dir: str, name: str = "aoi", refresh: bool = False, log=print,
                mirrors: list[str] | None = None, rounds: int = 2, pause_s: float = 15.0,
                sleep=time.sleep) -> dict:
    """Return Overpass JSON with every highway=* way (geometry) in bbox. Cached on disk."""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"osm_{_bbox_key(bbox)}.json")
    return _fetch(overpass_query(bbox), path, "highway ways", refresh, log, mirrors, rounds, pause_s, sleep)


def fetch_context(bbox, cache_dir: str, name: str = "aoi", refresh: bool = False, log=print,
                  mirrors: list[str] | None = None, rounds: int = 2, pause_s: float = 15.0,
                  sleep=time.sleep) -> dict:
    """Return Overpass JSON with building=* and landuse=construction features in bbox. Cached on disk."""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"osm_context_{_bbox_key(bbox)}.json")
    return _fetch(context_query(bbox), path, "building/construction features", refresh, log, mirrors,
                  rounds, pause_s, sleep)


def _closed(points) -> bool:
    return len(points) >= 4 and points[0] == points[-1]


def _stitch(segments) -> list:
    """Join way segments of a multipolygon into closed rings; segments that never close are dropped."""
    rings, pool = [], [list(s) for s in segments if len(s) >= 2]
    while pool:
        ring = pool.pop()
        while ring[0] != ring[-1]:
            for i, seg in enumerate(pool):
                if seg[0] == ring[-1]:
                    ring += seg[1:]
                elif seg[-1] == ring[-1]:
                    ring += seg[::-1][1:]
                else:
                    continue
                pool.pop(i)
                break
            else:
                break
        if _closed(ring):
            rings.append(ring)
    return rings


def _points(geometry) -> list:
    return [(p["lon"], p["lat"]) for p in geometry or [] if p]


def context_polygons(elements) -> dict:
    """{'building': [...], 'construction': [...]}, each a list of (outer_rings, inner_rings) in lon/lat.

    building=no is ignored. Unclosed ways are skipped and counted in 'skipped'. A feature tagged both
    building=* and landuse=construction counts in both layers.
    """
    out = {"building": [], "construction": [], "skipped": 0}
    for el in elements:
        tags = el.get("tags") or {}
        kinds = []
        if tags.get("building") not in (None, "no"):
            kinds.append("building")
        if tags.get("landuse") == "construction":
            kinds.append("construction")
        if not kinds:
            continue
        if el.get("type", "way") == "way":
            ring = _points(el.get("geometry"))
            outers, inners = ([ring] if _closed(ring) else []), []
        else:
            members = el.get("members") or []
            outers = _stitch(_points(m.get("geometry")) for m in members if m.get("role") != "inner")
            inners = _stitch(_points(m.get("geometry")) for m in members if m.get("role") == "inner")
        if not outers:
            out["skipped"] += 1
            continue
        for k in kinds:
            out[k].append((outers, inners))
    return out


def rasterize_coverage(polygons, meta, lonlat_to_px, factor: int = 5) -> np.ndarray:
    """Fraction (0-1) of each scene pixel covered by the polygons, sampled on a factor x factor grid."""
    H, W = meta["shape"]

    def to_px(ring):
        cols, rows = lonlat_to_px(meta, [p[0] for p in ring], [p[1] for p in ring])
        return list(zip(cols.tolist(), rows.tolist()))

    shapes = []
    for outers, inners in polygons:
        holes = [to_px(r) for r in inners]
        for i, outer in enumerate(outers):
            # holes outside a given outer ring have no effect on rasterization of that ring
            shapes.append(({"type": "Polygon", "coordinates": [to_px(outer)] + holes}, 1))
    if not shapes:
        return np.zeros((H, W), np.float32)
    fine = rio_rasterize(shapes, out_shape=(H * factor, W * factor), transform=Affine.scale(1.0 / factor),
                         fill=0, dtype="uint8")
    return fine.reshape(H, factor, W, factor).mean(axis=(1, 3), dtype=np.float32)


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
