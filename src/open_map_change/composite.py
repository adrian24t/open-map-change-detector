"""Cloud-gap-filling multi-scene median composites for cloudy tropical AOIs.

A single Sentinel-2 pass over Jakarta, Manila or Ho Chi Minh City often has cloud, shadow or
haze over part of the AOI, and a masked pixel can never become a candidate. For each role
(baseline / target / persistence) up to N scenes around the anchor scene are masked per scene
with SCL and reduced with a per-pixel nanmedian. The output has the same layout as a single
scene, so the detector does not change.

Limits: SCL misses thin haze, and a median only rejects such an outlier with three or more
observations. With one observation the pixel is that observation; with two it is their mean.
A change that completed inside a window can be diluted, so keep the window narrow.
"""
from __future__ import annotations

import warnings
from datetime import date

import numpy as np

from . import stac

SPECTRAL = ["B02", "B03", "B04", "B08", "B11"]
SCL_CLASSES = 12


def valid_mask(a: dict) -> np.ndarray:
    """True where a scene has a usable observation (no cloud / shadow / cirrus / snow / nodata)."""
    return ~np.isin(a["SCL"], list(stac.SCL_BAD)) & (a["B04"] > 0)


def _nanmedian(stack: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN pixels are expected
        med = np.nanmedian(stack, axis=0)
    return np.nan_to_num(med, nan=0.0)


def median_composite(scenes: list[dict]) -> tuple[dict, dict]:
    """Per-pixel median over the valid observations of aligned scenes.

    scenes[0] is the anchor (the scene a single-scene run would use). Pixels with no valid
    observation get band value 0 and a masked SCL class, so the detector drops them.
    Returns (arrays, coverage stats).
    """
    if not scenes:
        raise ValueError("median_composite needs at least one scene")
    shape = scenes[0]["B04"].shape
    if any(s["B04"].shape != shape for s in scenes):
        raise ValueError("composite scenes must share one grid")
    valid = np.stack([valid_mask(s) for s in scenes])
    n_obs = valid.sum(0)
    out = {}
    for band in SPECTRAL:
        stack = np.stack([np.where(v, s[band].astype(np.float32), np.nan) for s, v in zip(scenes, valid)])
        out[band] = np.rint(_nanmedian(stack)).astype(scenes[0][band].dtype)
    tci = np.stack([np.where(v[None], s["TCI"].astype(np.float32), np.nan) for s, v in zip(scenes, valid)])
    out["TCI"] = np.rint(_nanmedian(tci)).astype(np.uint8)
    # SCL: most frequent valid class, so water (6) still reaches the water mask.
    votes = np.stack([sum(((s["SCL"] == k) & v).astype(np.int16) for s, v in zip(scenes, valid))
                      for k in range(SCL_CLASSES)])
    seen_data = np.logical_or.reduce([s["SCL"] != 0 for s in scenes])
    out["SCL"] = np.where(n_obs > 0, votes.argmax(0), np.where(seen_data, 9, 0)).astype(np.uint8)

    pct = lambda m: round(100.0 * float(m.mean()), 2)
    stats = {
        "scenes_used": len(scenes),
        "valid_pct": pct(n_obs > 0),
        "anchor_valid_pct": pct(valid[0]),
        "gap_filled_pct": pct(~valid[0] & (n_obs > 0)),
        "multi_obs_pct": pct(n_obs >= 2),
        "three_plus_obs_pct": pct(n_obs >= 3),
        "mean_obs": round(float(n_obs.mean()), 2),
    }
    return out, stats


def _day(text: str) -> date:
    return date.fromisoformat(text[:10])


def pick_scenes(anchor, scenes: list, bbox, cache_dir: str, name: str, grid: dict, n: int,
                start: str, end: str, max_bad: float = 0.6, log=print) -> list:
    """Anchor plus up to n-1 more scenes in [start, end], least locally clouded first.

    One scene per acquisition date. Scenes more than max_bad cloudy over the AOI are skipped.
    """
    pool, days = [], {anchor.date}
    for s in sorted(scenes, key=lambda s: (s.cloud_cover, s.date, s.id)):
        if s.tile == anchor.tile and start <= s.date <= end and s.date not in days and stac._contains(s.bbox, bbox):
            pool.append(s)
            days.add(s.date)
    probed = stac._rank_local(pool, bbox, cache_dir, name, 2 * n + 4, grid=grid, log=log) if n > 1 else []
    usable = sorted((s for s in probed if s.local_bad_frac <= max_bad),
                    key=lambda s: (round(s.local_bad_frac, 3), s.cloud_cover,
                                   abs((_day(s.date) - _day(anchor.date)).days)))
    return [anchor] + usable[: max(0, n - 1)]


def windows(baseline, target, persistence, window_days: int, months=None) -> dict:
    """Date range per role. Target and persistence ranges never overlap."""
    from datetime import timedelta

    def around(s):
        d = _day(s.date)
        if months:  # respect the user's season window in the anchor's year
            import calendar
            last = calendar.monthrange(d.year, months[1])[1]
            lo, hi = date(d.year, months[0], 1), date(d.year, months[1], last)
        else:
            lo, hi = date(d.year, 1, 1), date(d.year, 12, 31)
        span = timedelta(days=window_days)
        return max(lo, d - span).isoformat(), min(hi, d + span).isoformat()

    out = {"baseline": around(baseline), "target": around(target), "persistence": None}
    if persistence:
        first = _day(persistence.date)
        out["target"] = (out["target"][0], min(out["target"][1], (first - timedelta(days=1)).isoformat()))
        # narrower than the other roles: a late pass can lose the change signal to season
        # (seen over Cluj-Napoca with November scenes) and veto real changes
        out["persistence"] = (persistence.date, (first + timedelta(days=min(window_days, 30))).isoformat())
    return out


def build(bbox, baseline, target, persistence, n: int, cache_dir: str, name: str, window_days: int = 60,
          months=None, log=print) -> tuple[dict, dict]:
    """Read and composite all roles. Returns (scenes dict for detect(), report)."""
    anchors = {"baseline": baseline, "target": target, "persistence": persistence}
    win = windows(baseline, target, persistence, window_days, months)
    meta = stac.read_scene(baseline, bbox, cache_dir, name)[1]
    grid = {"crs": meta["crs"], "transform": meta["transform"], "shape": meta["shape"]}
    out, info = {"persistence": None}, {"requested_scenes": n, "window_days": window_days, "roles": {}}
    later_floor = None
    for role in ("baseline", "target", "persistence"):
        anchor = anchors[role]
        if anchor is None:
            continue
        start, end = win[role]
        if role == "persistence" and later_floor and start <= later_floor:
            raise RuntimeError("persistence scenes overlap the target composite")
        found = stac.search(bbox, start, end) if start <= end else []
        chosen = pick_scenes(anchor, found, bbox, cache_dir, name, grid, n, start, end, log=log)
        read, used = [], []
        for s in chosen:
            try:
                arrays, _ = stac.read_scene(s, bbox, cache_dir, name, grid=grid)
            except Exception as e:
                if s is anchor:
                    raise
                log(f"  [composite] skip {s.id}: {e}")
                continue
            read.append(arrays)
            used.append(s)
        arrays, stats = median_composite(read)
        stats["scenes"] = [{"id": s.id, "date": s.date,
                            "local_bad_frac": None if s.local_bad_frac is None else round(s.local_bad_frac, 4)}
                           for s in used]
        stats["first_date"] = min(s.date for s in used)
        stats["last_date"] = max(s.date for s in used)
        if role == "target":
            later_floor = stats["last_date"]
        out[role] = (arrays, meta)
        info["roles"][role] = stats
        log(f"[composite] {role}: {stats['scenes_used']} scenes {stats['first_date']}..{stats['last_date']} | "
            f"valid {stats['anchor_valid_pct']}% (anchor) -> {stats['valid_pct']}% | "
            f"filled {stats['gap_filled_pct']}% | 3+ obs {stats['three_plus_obs_pct']}%")
    return out, info
