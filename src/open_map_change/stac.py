"""City-agnostic Sentinel-2 L2A discovery + windowed COG reads.

Discovery uses the public Element84 Earth Search STAC API; pixels are read as windowed COGs
from the public sentinel-cogs bucket (Copernicus Sentinel data, free and open).

Scene roles chosen automatically for any bbox:
  baseline     low-cloud scene in --baseline-year
  target       low-cloud scene in --target-year, season-matched to the baseline
  persistence  a later low-cloud scene after the target (second pass)
Cloud cover is measured *locally* over the AOI from the SCL band, because the scene-level
eo:cloud_cover describes the whole 110 km tile.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field, asdict
from datetime import date

import numpy as np

os.environ.setdefault("GDAL_HTTP_TIMEOUT", "18")
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "1")
os.environ.setdefault("GDAL_HTTP_CONNECTTIMEOUT", "10")
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
os.environ.setdefault("GDAL_HTTP_MULTIRANGE", "YES")

from .http import post_json  # noqa: E402

STAC_URL = "https://earth-search.aws.element84.com/v1/search"
COLLECTION = "sentinel-2-l2a"
ASSET_KEYS = {"B02": "blue", "B03": "green", "B04": "red", "B08": "nir", "B11": "swir16", "SCL": "scl", "TCI": "visual"}
BANDS = ["B02", "B03", "B04", "B08", "B11", "SCL", "TCI"]
SCL_BAD = {0, 1, 3, 8, 9, 10, 11}  # nodata, saturated, cloud shadow, cloud med/high, thin cirrus, snow


@dataclass
class Scene:
    id: str
    date: str
    tile: str
    cloud_cover: float
    assets: dict
    bbox: list
    local_bad_frac: float | None = None
    epsg: int | None = None

    def to_dict(self):
        d = asdict(self)
        d.pop("assets")
        return d


def parse_bbox(text) -> tuple[float, float, float, float]:
    if isinstance(text, (list, tuple)):
        parts = [float(p) for p in text]
    else:
        parts = [float(p) for p in str(text).replace(" ", "").split(",")]
    if len(parts) != 4:
        raise ValueError("bbox must be min_lon,min_lat,max_lon,max_lat")
    a, b, c, d = parts
    if not (a < c and b < d):
        raise ValueError("bbox must satisfy min_lon<max_lon and min_lat<max_lat")
    if not (-180 <= a and c <= 180 and -90 <= b and d <= 90):
        raise ValueError("bbox out of lon/lat range")
    return a, b, c, d


def _contains(outer, inner, tol=1e-4) -> bool:
    if not outer or len(outer) != 4:
        return False
    return (outer[0] <= inner[0] + tol and outer[1] <= inner[1] + tol
            and outer[2] >= inner[2] - tol and outer[3] >= inner[3] - tol)


def search(bbox, start: str, end: str, max_items: int = 400) -> list[Scene]:
    """All Sentinel-2 L2A items intersecting bbox between start and end (YYYY-MM-DD)."""
    payload = {"collections": [COLLECTION], "bbox": list(bbox),
               "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z", "limit": 100}
    scenes, url, body = [], STAC_URL, payload
    while url and len(scenes) < max_items:
        d = post_json(url, body)
        for f in d.get("features", []):
            p = f["properties"]
            assets = {b: f["assets"][k]["href"] for b, k in ASSET_KEYS.items() if k in f.get("assets", {})}
            if len(assets) < len(ASSET_KEYS):
                continue
            scenes.append(Scene(id=f["id"], date=p["datetime"][:10], tile=p.get("grid:code", ""),
                                cloud_cover=float(p.get("eo:cloud_cover", 100.0)), assets=assets,
                                bbox=list(f.get("bbox") or []), epsg=p.get("proj:epsg")))
        nxt = [l for l in d.get("links", []) if l.get("rel") == "next"]
        if nxt and nxt[0].get("method", "GET").upper() == "POST":
            url, body = nxt[0]["href"], nxt[0].get("body", payload)
        else:
            url = None
    seen, out = set(), []
    for s in scenes:
        if s.id not in seen:
            seen.add(s.id); out.append(s)
    return out


def _doy(d: str) -> int:
    return date.fromisoformat(d).timetuple().tm_yday


def season_gap_days(a: str, b: str) -> int:
    g = abs(_doy(a) - _doy(b))
    return min(g, 365 - g)


def _cache_key(name: str, scene_id: str, bbox) -> str:
    h = hashlib.sha1(",".join(f"{v:.6f}" for v in bbox).encode()).hexdigest()[:8]
    return f"{name}_{scene_id}_{h}.npz"


def read_scene(scene: Scene, bbox, cache_dir: str, name: str = "aoi", bands=BANDS, grid: dict | None = None):
    """Windowed read of the AOI. Returns (arrays, meta). Cached as compressed npz."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds

    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, _cache_key(name, scene.id, bbox))
    if os.path.exists(path):
        z = np.load(path)
        meta = json.loads(str(z["meta"]))
        if all(b in z.files for b in bands) and (grid is None or meta["transform"] == list(grid["transform"])):
            return {k: z[k] for k in z.files if k != "meta"}, meta

    arrays, meta = {}, {}
    t0 = time.time()
    with rasterio.open(scene.assets["B04"]) as src:
        if grid is None:
            b = transform_bounds("EPSG:4326", src.crs, *bbox, densify_pts=21)
            win = from_bounds(*b, src.transform).round_offsets().round_lengths()
            H, W = int(win.height), int(win.width)
            meta = {"crs": str(src.crs), "transform": list(src.window_transform(win))[:6]}
        else:
            if str(src.crs) != grid["crs"]:
                raise RuntimeError(f"scene {scene.id} CRS {src.crs} differs from reference {grid['crs']}")
            gt = list(grid["transform"])
            col = round((gt[2] - src.transform.c) / src.transform.a)
            row = round((gt[5] - src.transform.f) / src.transform.e)
            H, W = grid["shape"]
            win = Window(col, row, W, H)
            meta = {"crs": grid["crs"], "transform": gt}
    meta["shape"] = [H, W]
    gt = meta["transform"]
    # projected bounds of the reference 10 m grid; each band computes its own window from them,
    # because B11 / SCL are 20 m and TCI is 10 m.
    pb = (gt[2], gt[5] + gt[4] * H, gt[2] + gt[0] * W, gt[5])
    for band in bands:
        with rasterio.open(scene.assets[band]) as src:
            win = from_bounds(*pb, src.transform)
            if band == "TCI":
                arrays["TCI"] = src.read(window=win, out_shape=(3, H, W), resampling=Resampling.bilinear,
                                         boundless=True, fill_value=0)
            else:
                res = Resampling.nearest if band == "SCL" else Resampling.bilinear
                arrays[band] = src.read(1, window=win, out_shape=(H, W), resampling=res, boundless=True, fill_value=0)
    meta.update({"scene": scene.id, "date": scene.date, "bbox": list(bbox), "fetch_s": round(time.time() - t0, 2)})
    np.savez_compressed(path, meta=json.dumps(meta), **arrays)
    return arrays, meta


def local_bad_fraction(scene: Scene, bbox, cache_dir: str, name: str, grid: dict | None = None) -> float:
    arrays, _ = read_scene(scene, bbox, cache_dir, name, bands=["SCL"], grid=grid)
    return float(np.isin(arrays["SCL"], list(SCL_BAD)).mean())


@dataclass
class Selection:
    baseline: Scene
    target: Scene
    persistence: Scene | None
    tile: str
    candidates: dict = field(default_factory=dict)

    def to_dict(self):
        return {"tile": self.tile, "baseline": self.baseline.to_dict(), "target": self.target.to_dict(),
                "persistence": self.persistence.to_dict() if self.persistence else None,
                "candidates_considered": self.candidates}


def _rank_local(cands, bbox, cache_dir, name, k, grid=None, log=print):
    cands = sorted(cands, key=lambda s: s.cloud_cover)[:k]
    ok = []
    for s in cands:
        try:
            s.local_bad_frac = local_bad_fraction(s, bbox, cache_dir, name, grid)
            ok.append(s)
        except Exception as e:
            log(f"  [stac] skip {s.id}: {e}")
    return ok


def select_scenes(bbox, baseline_year: int, target_year: int, cache_dir: str, name: str = "aoi",
                  months: tuple[int, int] | None = None, max_local_bad: float = 0.10,
                  probe_k: int = 6, log=print) -> Selection:
    """Pick baseline / target / persistence scenes on one MGRS tile covering the bbox."""
    if target_year <= baseline_year:
        raise ValueError("target-year must be after baseline-year")

    def window(year):
        if months is None:
            return f"{year}-01-01", f"{year}-12-31"
        import calendar
        last = calendar.monthrange(year, months[1])[1]
        return f"{year}-{months[0]:02d}-01", f"{year}-{months[1]:02d}-{last:02d}"

    base_all = [s for s in search(bbox, *window(baseline_year)) if _contains(s.bbox, bbox)]
    tgt_all = [s for s in search(bbox, *window(target_year)) if _contains(s.bbox, bbox)]
    if not base_all or not tgt_all:
        raise RuntimeError(f"no Sentinel-2 scenes fully covering bbox (baseline {len(base_all)}, target {len(tgt_all)})")

    tiles = sorted({s.tile for s in base_all} & {s.tile for s in tgt_all})
    if not tiles:
        raise RuntimeError("no single MGRS tile covers the bbox in both years")

    def tile_score(t):
        b = sorted(s.cloud_cover for s in base_all if s.tile == t)[:3]
        g = sorted(s.cloud_cover for s in tgt_all if s.tile == t)[:3]
        return float(np.mean(b) + np.mean(g))

    tile = min(tiles, key=tile_score)
    base_c = [s for s in base_all if s.tile == tile]
    tgt_c = [s for s in tgt_all if s.tile == tile]
    log(f"[stac] tile {tile}: {len(base_c)} baseline / {len(tgt_c)} target scenes covering bbox")

    tgt_ok = _rank_local(tgt_c, bbox, cache_dir, name, probe_k, log=log)
    if not tgt_ok:
        raise RuntimeError("could not read any target scene")
    clear_t = [s for s in tgt_ok if s.local_bad_frac <= max_local_bad] or tgt_ok
    target = min(clear_t, key=lambda s: (round(s.local_bad_frac, 3), s.cloud_cover))

    _, tmeta = read_scene(target, bbox, cache_dir, name, bands=["SCL"])
    grid = {"crs": tmeta["crs"], "transform": tmeta["transform"], "shape": tmeta["shape"]}
    base_ok = _rank_local(base_c, bbox, cache_dir, name, probe_k, grid=grid, log=log)
    if not base_ok:
        raise RuntimeError("could not read any baseline scene")
    clear_b = [s for s in base_ok if s.local_bad_frac <= max_local_bad] or base_ok
    baseline = min(clear_b, key=lambda s: (season_gap_days(s.date, target.date) > 45,
                                           round(s.local_bad_frac, 3), season_gap_days(s.date, target.date)))

    later = [s for s in search(bbox, target.date, f"{target_year + 1}-12-31")
             if s.tile == tile and s.date > target.date and _contains(s.bbox, bbox)]
    later_ok = _rank_local(later, bbox, cache_dir, name, probe_k + 2, grid=grid, log=log) if later else []
    persistence = None
    if later_ok:
        clear_p = [s for s in later_ok if s.local_bad_frac <= max_local_bad] or later_ok
        # Prefer a pass 15-50 days after the target: long enough for transient artefacts to
        # disappear, short enough to stay in the same season. A much later pass (e.g. late
        # autumn after a September target) can lose the change signal to phenology and wrongly
        # veto real changes, as seen over Cluj-Napoca with a November pass.
        def days_after(s):
            return (date.fromisoformat(s.date) - date.fromisoformat(target.date)).days
        window = [s for s in clear_p if 15 <= days_after(s) <= 50]
        later_any = [s for s in clear_p if days_after(s) > 50]
        if window:
            persistence = min(window, key=lambda s: (round(s.local_bad_frac, 3), s.cloud_cover))
        elif later_any:
            persistence = min(later_any, key=lambda s: (days_after(s), round(s.local_bad_frac, 3)))
        else:
            persistence = min(clear_p, key=lambda s: (round(s.local_bad_frac, 3), -days_after(s)))

    def fmt(s):
        return f"{s.id} ({s.date}, local cloud/shadow {s.local_bad_frac:.1%})"

    log(f"[stac] baseline {fmt(baseline)} | target {fmt(target)} | persistence "
        + (fmt(persistence) if persistence else "none"))
    return Selection(baseline, target, persistence, tile, candidates={
        "baseline": [s.to_dict() for s in base_ok], "target": [s.to_dict() for s in tgt_ok],
        "persistence": [s.to_dict() for s in later_ok]})


def scene_from_id(scene_id: str, bbox) -> Scene:
    """Resolve an explicit scene id (e.g. S2A_48MXU_20240727_0_L2A) through STAC."""
    d = scene_id.split("_")[2]
    day = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    for s in search(bbox, day, day):
        if s.id == scene_id:
            return s
    raise RuntimeError(f"scene {scene_id} not found in STAC for bbox")
