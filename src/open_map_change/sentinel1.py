"""Optional cloud-proof Sentinel-1 RTC backscatter change via Microsoft Planetary Computer.

Uses only the public Planetary Computer STAC API and public SAS token endpoint (no credentials
or extra dependencies required). Reprojects VV and VH backscatter (in dB) onto the Sentinel-2 AOI
grid, computes baseline->target delta (dVV, dVH) and robust z-scores, and annotates candidates.

Caveat: single-pass 10 m Sentinel-1 RTC carries radar speckle, so it is used as an optional
corroborating signal (especially useful when optical persistence is cloudy), not a standalone
thin-road detector.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date, timedelta

import numpy as np
import rasterio
from affine import Affine
from rasterio.warp import Resampling, reproject

from .http import get_json, post_json

PC_STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
PC_SAS_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token/sentinel-1-rtc"
COLLECTION = "sentinel-1-rtc"


def _date_window(iso_date: str, window_days: int = 45) -> str:
    d = date.fromisoformat(iso_date[:10])
    lo = (d - timedelta(days=window_days)).isoformat()
    hi = (d + timedelta(days=window_days)).isoformat()
    return f"{lo}/{hi}"


def _pick_closest(items: list[dict], target_iso: str, prefer_orbit: str | None = None) -> dict | None:
    if not items:
        return None
    t = date.fromisoformat(target_iso[:10])

    def key(it):
        dt = date.fromisoformat(it["properties"]["datetime"][:10])
        orbit = it["properties"].get("sat:orbit_state")
        orbit_pen = 0 if (prefer_orbit is None or orbit == prefer_orbit) else 1
        return (orbit_pen, abs((dt - t).days))

    return min(items, key=key)


def search_s1_pair(bbox, baseline_date: str, target_date: str, window_days: int = 45,
                   timeout: int = 18) -> tuple[dict | None, dict | None]:
    """Find orbit-matched Sentinel-1 RTC scenes near baseline_date and target_date."""
    q_base = {"collections": [COLLECTION], "bbox": list(bbox),
              "datetime": _date_window(baseline_date, window_days), "limit": 12}
    q_tgt = {"collections": [COLLECTION], "bbox": list(bbox),
             "datetime": _date_window(target_date, window_days), "limit": 12}
    items_a = post_json(PC_STAC_URL, q_base, timeout=timeout).get("features", [])
    items_b = post_json(PC_STAC_URL, q_tgt, timeout=timeout).get("features", [])
    a = _pick_closest(items_a, baseline_date)
    if a is None:
        return None, None
    orbit = a.get("properties", {}).get("sat:orbit_state")
    b = _pick_closest(items_b, target_date, prefer_orbit=orbit)
    return a, b


def _read_pol_db(url: str, meta: dict) -> np.ndarray:
    H, W = meta["shape"]
    dst = np.full((H, W), np.nan, dtype=np.float32)
    with rasterio.open(url) as src:
        reproject(
            source=rasterio.band(src, 1),
            destination=dst,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=Affine(*meta["transform"]),
            dst_crs=meta["crs"],
            resampling=Resampling.bilinear,
        )
    valid = np.isfinite(dst) & (dst > 0)
    out = np.full((H, W), np.nan, dtype=np.float32)
    out[valid] = 10.0 * np.log10(np.clip(dst[valid], 1e-5, None))
    return out


def fetch_s1_change(bbox, meta: dict, baseline_date: str, target_date: str, cache_dir: str,
                    name: str = "aoi", refresh: bool = False, window_days: int = 45,
                    log=print) -> dict:
    """Fetch (or load cached) Sentinel-1 RTC VV/VH dB change arrays aligned to `meta`."""
    os.makedirs(cache_dir, exist_ok=True)
    key = hashlib.sha1(f"{name}:{bbox}:{baseline_date}:{target_date}".encode()).hexdigest()[:10]
    path = os.path.join(cache_dir, f"s1_rtc_{key}.npz")
    if os.path.exists(path) and not refresh:
        z = np.load(path)
        info = json.loads(str(z["info"]))
        log(f"[s1-rtc] cached {info['baseline_id']} -> {info['target_id']}")
        return {"dvv": z["dvv"], "dvh": z["dvh"], "info": info}

    a, b = search_s1_pair(bbox, baseline_date, target_date, window_days=window_days)
    if not a or not b:
        raise RuntimeError("no Sentinel-1 RTC pair found for baseline/target windows")
    tok = get_json(PC_SAS_URL, timeout=15)["token"]
    sign = lambda href: f"{href}?{tok}"
    vv_a = _read_pol_db(sign(a["assets"]["vv"]["href"]), meta)
    vv_b = _read_pol_db(sign(b["assets"]["vv"]["href"]), meta)
    vh_a = _read_pol_db(sign(a["assets"]["vh"]["href"]), meta)
    vh_b = _read_pol_db(sign(b["assets"]["vh"]["href"]), meta)
    dvv = (vv_b - vv_a).astype(np.float32)
    dvh = (vh_b - vh_a).astype(np.float32)
    info = {
        "status": "ok",
        "collection": COLLECTION,
        "baseline_id": a["id"],
        "baseline_date": a["properties"]["datetime"][:10],
        "target_id": b["id"],
        "target_date": b["properties"]["datetime"][:10],
        "orbit_state": a["properties"].get("sat:orbit_state"),
        "target_orbit_state": b["properties"].get("sat:orbit_state"),
    }
    np.savez_compressed(path, dvv=dvv, dvh=dvh, info=json.dumps(info))
    log(f"[s1-rtc] {info['baseline_date']} -> {info['target_date']} ({info['orbit_state']})")
    return {"dvv": dvv, "dvh": dvh, "info": info}


def annotate_candidates_s1(R: dict, cands: list[dict], s1: dict, z_thr: float = 1.0) -> dict:
    """Attach Sentinel-1 RTC dVV/dVH dB and robust z-scores to each candidate."""
    dvv, dvh = s1["dvv"], s1["dvh"]
    ref = R["valid"] & np.isfinite(dvv) & np.isfinite(dvh)

    def rnorm(arr):
        v = arr[ref] if ref.any() else arr[np.isfinite(arr)]
        if v.size == 0:
            return np.zeros_like(arr, dtype=np.float32)
        med = float(np.median(v))
        mad = float(np.median(np.abs(v - med)) * 1.4826 + 1e-6)
        return ((arr - med) / mad).astype(np.float32)

    z_vv = rnorm(dvv)
    z_vh = rnorm(dvh)
    corroborated = 0
    for c in cands:
        ys, xs = c["_ys"], c["_xs"]
        vv_vals = dvv[ys, xs]
        vh_vals = dvh[ys, xs]
        fin = np.isfinite(vv_vals) & np.isfinite(vh_vals)
        if not fin.any():
            c["s1_d_vv_db"] = None
            c["s1_d_vh_db"] = None
            c["s1_z_vv"] = None
            c["s1_z_vh"] = None
            c["s1_corroborated"] = False
            continue
        mvv = float(np.median(vv_vals[fin]))
        mvh = float(np.median(vh_vals[fin]))
        mzvv = float(np.median(z_vv[ys, xs][fin]))
        mzvh = float(np.median(z_vh[ys, xs][fin]))
        ok = (abs(mzvv) >= z_thr) or (abs(mzvh) >= z_thr)
        if ok:
            corroborated += 1
        c["s1_d_vv_db"] = round(mvv, 2)
        c["s1_d_vh_db"] = round(mvh, 2)
        c["s1_z_vv"] = round(mzvv, 2)
        c["s1_z_vh"] = round(mzvh, 2)
        c["s1_corroborated"] = bool(ok)
    info = dict(s1["info"])
    info["corroborated_candidates"] = corroborated
    info["z_thr"] = z_thr
    return info
