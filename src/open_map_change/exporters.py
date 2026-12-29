"""Turn candidate GeoJSON into review queues: MapRoulette, MapOps CSV and a spatial-eval bridge.

Every row is an unverified satellite signal. Nothing here edits OpenStreetMap; a human reviews first.
"""
from __future__ import annotations

import csv
import io
import json
import math

KV_RANK = {"post_baseline": 0, "stale_kv_only": 1, "none": 2}
LANE_RANK = {"road_candidate": 0, "unmapped_area_change": 1, "mapped_construction_churn": 2,
             "mapped_building_churn": 3}
CONTEXT_KEYS = ["review_lane", "osm_building_overlap_pct", "in_osm_construction_zone"]
SHAPE_RANK = {"linear_corridor": 0, "parcel": 1, "parcel_edge": 2}
KV_TEXT = {"post_baseline": "street-level imagery captured after the baseline exists nearby",
           "stale_kv_only": "nearby street-level imagery predates the change window",
           "none": "no KartaView imagery within the match radius"}
CSV_COLUMNS = ["rank", "id", "aoi", "priority", "tier", "shape_class", "area_m2", "elongation", "strength",
               "score", "priority_score", "priority_rank", "road_score", "kv_status", "kv_coverage", "change_after", "change_by", "lat", "lon",
               "osm_id_editor", "josm_remote", "kartaview", "review_action"] + CONTEXT_KEYS


def load_candidates(path: str) -> list:
    """Candidate polygon features from a detector GeoJSON (centroid helper points are skipped)."""
    with open(path, encoding="utf-8") as fh:
        gj = json.load(fh)
    if gj.get("type") != "FeatureCollection":
        raise ValueError(f"{path}: expected a GeoJSON FeatureCollection")
    out = []
    for f in gj.get("features", []):
        p = f.get("properties") or {}
        if p.get("role") == "centroid" or not f.get("geometry"):
            continue
        missing = [k for k in ("id", "tier", "centroid_lat", "centroid_lon") if k not in p]
        if missing:
            raise ValueError(f"{path}: feature is missing {missing}; is this a detector output?")
        out.append(f)
    return out


def load_many(paths) -> list:
    feats, seen = [], set()
    for path in paths:
        for f in load_candidates(path):
            p = f["properties"]
            key = (p.get("aoi"), p["id"])
            if key in seen:
                raise ValueError(f"duplicate candidate {key} in {path}; give each run a distinct --name")
            seen.add(key)
            feats.append(f)
    return rank(feats)


def priority(p) -> str:
    return p.get("review_priority") or f"P{p['tier']}"


def rank(features) -> list:
    """Priority, then review lane (runs with OSM context), fresh imagery, linear shapes, larger area."""
    def key(f):
        p = f["properties"]
        return (priority(p), LANE_RANK.get(p.get("review_lane"), 1), KV_RANK.get(p.get("kv_status"), 3), SHAPE_RANK.get(p.get("shape_class"), 3),
                -float(p.get("area_m2") or 0), str(p.get("aoi")), str(p["id"]))
    return sorted(features, key=key)


def bbox_of(geometry) -> list:
    xs, ys = [], []

    def walk(c):
        if c and isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
        else:
            for item in c:
                walk(item)

    walk(geometry["coordinates"])
    return [min(xs), min(ys), max(xs), max(ys)]


def links(feature, pad_m: float = 60.0) -> dict:
    p = feature["properties"]
    lat, lon = float(p["centroid_lat"]), float(p["centroid_lon"])
    w, s, e, n = bbox_of(feature["geometry"])
    dy = pad_m / 111_320.0
    dx = dy / max(math.cos(math.radians(lat)), 0.01)
    kv = f"https://kartaview.org/map/@{lat:.6f},{lon:.6f},17z"
    for h in p.get("kartaview_hits") or []:
        seq, idx = str(h.get("sequence_id") or ""), str(h.get("sequence_index") or "")
        if seq.isdigit() and idx.isdigit():  # hits are ordered post-baseline first
            kv = f"https://kartaview.org/details/{seq}/{idx}/track-info"
            break
    return {
        "osm_id_editor": f"https://www.openstreetmap.org/edit?editor=id#map=17/{lat:.6f}/{lon:.6f}",
        "josm_remote": (f"http://127.0.0.1:8111/load_and_zoom?left={w - dx:.6f}&right={e + dx:.6f}"
                        f"&top={n + dy:.6f}&bottom={s - dy:.6f}"),
        "kartaview": kv,
    }


def _row(i, f) -> dict:
    p = f["properties"]
    window = p.get("change_window") or {}
    row = {k: p.get(k) for k in ("id", "aoi", "tier", "shape_class", "area_m2", "elongation", "strength",
                                 "score", "priority_score", "priority_rank", "road_score", "kv_status", "kv_coverage", "review_action", *CONTEXT_KEYS)}
    row.update(rank=i, priority=priority(p), change_after=window.get("after"), change_by=window.get("by"),
               lat=p["centroid_lat"], lon=p["centroid_lon"], **links(f))
    return row


def _safe_cell(v):
    """Stop spreadsheet formula execution for text cells."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return "" if v is None else v


def to_csv(features) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    w.writeheader()
    for i, f in enumerate(rank(features), 1):
        w.writerow({k: _safe_cell(v) for k, v in _row(i, f).items()})
    return buf.getvalue()


INSTRUCTION = (
    "**{priority} possible unmapped change** ({shape}, about {area:,.0f} m²), seen between {after} and {by} "
    "on Sentinel-2.\n\nStreet level: {kv}.\n\n"
    "1. Check imagery you are allowed to trace from. This is a 10 m satellite signal and may be wrong.\n"
    "2. Add a `highway=*` way only if a road or track is clearly there; use `highway=construction` if unfinished.\n"
    "3. Otherwise mark the task as *Not an issue*.\n\n{context}"
    "[Open in iD]({id_url}) · [Load in JOSM]({josm}) · [KartaView]({kv_url})"
)


def _context_text(p) -> str:
    if not p.get("review_lane"):
        return ""
    zone = "inside" if p.get("in_osm_construction_zone") else "not inside"
    return (f"OSM context: {float(p.get('osm_building_overlap_pct') or 0):.0f}% on mapped buildings, {zone} a "
            f"mapped construction zone (lane: {p['review_lane'].replace('_', ' ')}).\n\n")


def to_maproulette(features) -> dict:
    """One task per candidate. Set MapRoulette priority rules on `priority` (P1 high, P2 medium, P3 low)."""
    out = []
    for f in rank(features):
        p = f["properties"]
        ln = links(f)
        window = p.get("change_window") or {}
        props = {
            "task_id": f"{p.get('aoi', 'aoi')}/{p['id']}",
            "priority": priority(p),
            "shape_class": p.get("shape_class"),
            "area_m2": p.get("area_m2"),
            "kv_status": p.get("kv_status"),
            **{k: p[k] for k in CONTEXT_KEYS if k in p},
            "osm_id_editor": ln["osm_id_editor"],
            "kartaview": ln["kartaview"],
            "instruction": INSTRUCTION.format(
                priority=priority(p), shape=str(p.get("shape_class", "change")).replace("_", " "),
                area=float(p.get("area_m2") or 0), after=window.get("after") or "the baseline",
                by=window.get("by") or "the latest pass", kv=KV_TEXT.get(p.get("kv_status"), "unknown"),
                id_url=ln["osm_id_editor"], josm=ln["josm_remote"], kv_url=ln["kartaview"],
                context=_context_text(p)),
        }
        out.append({"type": "Feature", "id": props["task_id"], "geometry": f["geometry"], "properties": props})
    return {"type": "FeatureCollection", "features": out}


def to_eval_bridge(features, corridor: str | None = None) -> dict:
    """`{"detections": [...]}` as read by dynamic-world-map-eval's spatial matcher."""
    dets = []
    for f in rank(features):
        p = f["properties"]
        lane = corridor or str(p.get("aoi") or "aoi").lower()
        det = {"id": f"{lane}:{p['id']}", "corridor": lane, "lat": p["centroid_lat"], "lon": p["centroid_lon"],
               "bbox": bbox_of(f["geometry"]), "strength": float(p.get("strength") or 0),
               "change_type": p.get("shape_class", "unknown"), "tier": p["tier"]}
        det.update({k: p[k] for k in ("area_m2", "score", "z_ndvi", "z_ndbi", "z_bsi") if p.get(k) is not None})
        dets.append(det)
    return {"schema": "open-map-change/detections@1", "detections": dets}


FORMATS = ("maproulette", "csv", "eval")


def export(paths, fmt: str, corridor: str | None = None) -> str:
    feats = load_many(paths)
    if fmt == "csv":
        return to_csv(feats)
    if fmt == "maproulette":
        return json.dumps(to_maproulette(feats), indent=1, ensure_ascii=False) + "\n"
    if fmt == "eval":
        return json.dumps(to_eval_bridge(feats, corridor), indent=1) + "\n"
    raise ValueError(f"unknown export format {fmt!r}")
