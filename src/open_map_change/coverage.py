"""Corridor readiness metrics computed at run time: road density, clear pixels, street-level freshness."""
from __future__ import annotations

import math

from .kartaview import shot_day
from .osm import road_lines

# highway=* values that are not part of the drivable network
NON_DRIVABLE = {"footway", "path", "cycleway", "steps", "pedestrian", "track", "bridleway", "corridor",
                "platform", "proposed", "construction", "elevator"}
M_PER_DEG = 111_320.0


def _clip(p, q, box):
    """Liang-Barsky: the part of segment p-q inside box (x0, y0, x1, y1), or None."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    t0, t1 = 0.0, 1.0
    for d, dist in ((-dx, p[0] - box[0]), (dx, box[2] - p[0]), (-dy, p[1] - box[1]), (dy, box[3] - p[1])):
        if d == 0:
            if dist < 0:
                return None
            continue
        t = dist / d
        if d < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return None
    return (p[0] + t0 * dx, p[1] + t0 * dy), (p[0] + t1 * dx, p[1] + t1 * dy)


def metrics(bbox, road_elements, R=None, kv_info=None, baseline_date=None, step_m: float = 25.0,
            match_m: float = 30.0) -> dict:
    """AOI area, clipped OSM road length and the share of drivable road with a post-baseline photo nearby.

    Local equirectangular projection, adequate for corridor-sized boxes. kv_info=None means KartaView
    was skipped, so freshness is reported as unknown (None) and not as zero.
    """
    w, s, e, n = bbox
    kx = M_PER_DEG * math.cos(math.radians((s + n) / 2))
    box = (0.0, 0.0, (e - w) * kx, (n - s) * M_PER_DEG)

    def xy(lon, lat):
        return (lon - w) * kx, (lat - s) * M_PER_DEG

    cells = None
    if kv_info is not None and baseline_date and (kv_info.get("photos") or kv_info.get("complete")):
        cells = {}
        for ph in kv_info.get("photos") or []:
            if shot_day(ph) > baseline_date:
                x, y = xy(float(ph["lng"]), float(ph["lat"]))
                cells.setdefault((int(x // match_m), int(y // match_m)), []).append((x, y))

    def near(x, y):
        i, j = int(x // match_m), int(y // match_m)
        return any((x - px) ** 2 + (y - py) ** 2 <= match_m ** 2
                   for di in (-1, 0, 1) for dj in (-1, 0, 1) for px, py in cells.get((i + di, j + dj), ()))

    total = drivable = covered = 0.0
    for way in road_lines(road_elements):
        drive = way["tags"]["highway"] not in NON_DRIVABLE
        pts = [xy(p["lon"], p["lat"]) for p in way["geometry"]]
        for p, q in zip(pts, pts[1:]):
            seg = _clip(p, q, box)
            if not seg:
                continue
            (ax, ay), (bx, by) = seg
            length = math.hypot(bx - ax, by - ay)
            total += length
            if not drive:
                continue
            drivable += length
            if cells is None:
                continue
            parts = max(1, math.ceil(length / step_m))
            hits = sum(near(ax + (bx - ax) * (k + 0.5) / parts, ay + (by - ay) * (k + 0.5) / parts)
                       for k in range(parts))
            covered += length * hits / parts

    area = box[2] * box[3] / 1e6
    return {
        "aoi_area_km2": round(area, 3),
        "osm_road_length_km": round(total / 1000, 2),
        "osm_drivable_length_km": round(drivable / 1000, 2),
        "drivable_road_density_km_per_km2": round(drivable / 1000 / area, 2) if area else None,
        "valid_pixel_pct": round(100.0 * float(R["valid"].mean()), 1) if R is not None else None,
        "drivable_road_post_baseline_kv_pct": (None if cells is None or not drivable
                                               else round(100.0 * covered / drivable, 1)),
        "kv_match_m": match_m,
        "kv_complete": None if kv_info is None else bool(kv_info.get("complete")),
    }
