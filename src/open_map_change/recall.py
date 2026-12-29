"""First-class missing-road recall test built from roads added to OpenStreetMap after baseline.

Builds positive reference segments from drivable OSM highways present in a later/current OSM
snapshot that lie outside the baseline road buffer (> road_buffer_m from any highway mapped on
the baseline date), then scores detector modes on segment recall, length-weighted recall, pixel
recall, and the candidate-count / flagged-area workload tradeoff.

Important caveats (always surfaced in outputs):
  - Later-mapped OSM roads are NOT human-verified ground truth.
  - A road added to OSM after the baseline date may already have existed on the ground before
    the baseline satellite image (late mapping vs newly constructed road).
  - Unmatched detector candidates are not automatically false positives, because real unmapped
    roads or land changes may still be absent from the current OSM snapshot.
"""
from __future__ import annotations

import glob as _glob
import json
import os
import time

import numpy as np

from . import detector as D
from . import morph as M
from . import osm, stac

CAVEATS = [
    "Reference positives are drivable OSM roads added after the baseline date; they are NOT human-verified ground truth.",
    "A road added to OSM after the baseline date may have already existed on the ground before the baseline image (late mapping rather than new construction).",
    "Candidate counts and flagged area (ha) measure review-workload / precision tradeoff, not exact precision, because real unmapped roads may still be absent from current OSM.",
]

RANK_KEYS = {
    # v0.6 default review priority: max(percentile skeleton length, percentile low strength)
    "priority_score": lambda c: (c.get("priority_score", 0.0), c.get("road_score", 0.0), c.get("score", 0.0)),
    # v0.5 ranking, kept for comparison
    "road_score": lambda c: (c.get("road_score", 0.0), c.get("score", 0.0)),
}

DEFAULT_MODES = (
    "v04_current_osm",
    "v04_baseline_osm",
    "v05_base_only",
    "v05_linear_roads",
    "v05_with_existing_roads",
)


def _dist_m(mask: np.ndarray, px_m: float) -> np.ndarray:
    return M.edt(mask) * px_m if mask.any() else np.full(mask.shape, np.inf, dtype=np.float64)


def _legacy_v04_detect(scenes: dict, osm_elements: list[dict], params: dict | None = None) -> tuple[dict, list[dict]]:
    """Reproduce v0.4.0 detector behaviour (legacy SCL==6 union water mask, 2-px water dilation,
    no bright-paving rule, no linear-road branch) for apples-to-apples before/after recall tests."""
    P = dict(D.DEFAULTS)
    P.update(params or {})
    P["linear_roads"] = False
    P["existing_roads"] = False
    A, ma = scenes["baseline"]
    B, _ = scenes["target"]
    C = scenes["persistence"][0] if scenes.get("persistence") else None
    meta = ma
    px_m = D.pixel_size_m(meta)
    ia, ib = D.indices(A), D.indices(B)

    def old_invalid(a, ix):
        scl = a["SCL"]
        bad = np.isin(scl, list(D.SCL_BAD)) | (a["B04"] == 0)
        scl_w = (scl == 6) & (ix["ndvi"] < 0.15)
        w = scl_w | (ix["mndwi"] > 0.0) | (ix["ndwi"] > 0.05)
        return bad, w, M.dilate(w, P["water_dilate"])

    bad_a, _, watd_a = old_invalid(A, ia)
    bad_b, _, watd_b = old_invalid(B, ib)
    valid = ~(bad_a | bad_b | watd_a | watd_b)
    ref = M.erode(valid, 1)
    d = {k: ib[k] - ia[k] for k in ("ndvi", "ndbi", "bsi")}
    z = {k: D.robust_norm(d[k], ref)[0] for k in d}
    t = P["z_thr"]
    old_rule = lambda zz: (zz["ndvi"] < -t) & ((zz["ndbi"] > t) | (zz["bsi"] > t))
    chg = old_rule(z)
    if C is not None and P["persist"]:
        ic = D.indices(C)
        bad_c, _, watd_c = old_invalid(C, ic)
        ve = valid & ~(bad_c | watd_c)
        ze = {k: D.robust_norm(ic[k] - ia[k], M.erode(ve, 1))[0] for k in d}
        pers = M.dilate(old_rule(ze), 1) | ~ve
    else:
        pers = np.ones_like(valid)

    lines = osm.rasterize_roads(osm_elements, meta, D.lonlat_to_px)
    roadbuf = osm.road_buffer_mask(lines, P["road_buffer"], px_m, M.edt)
    unmapped = M.opening(chg & valid & pers, 1) & ~roadbuf
    R = dict(params=P, meta=meta, px_m=px_m, z=z, d=d, valid=valid,
             lines=lines, roadbuf=roadbuf, masks={"c_unmapped": unmapped})
    cands = D.describe_components(R, unmapped, P["min_area"])
    D.classify_parcel_edges(cands, unmapped.shape, px_m, P, R=R)
    return R, cands


def build_reference_segments(meta: dict, base_elements: list[dict], later_elements: list[dict],
                             road_buffer_m: float = 20.0, min_segment_px: int = 10) -> dict:
    """Extract drivable OSM road segments present in later_elements and > road_buffer_m from base_elements."""
    px_m = D.pixel_size_m(meta)
    base_lines = osm.rasterize_roads(base_elements, meta, D.lonlat_to_px)
    base_buf = osm.road_buffer_mask(base_lines, road_buffer_m, px_m, M.edt)
    drivable = osm.drivable_road_lines(later_elements)
    later_lines = osm.rasterize_roads(drivable, meta, D.lonlat_to_px)
    new_mask = later_lines & ~base_buf

    segments = []
    for ys, xs in M.label(new_mask):
        if len(ys) < min_segment_px:
            continue
        best_hw, best_id, best_name, best_ov = None, None, "", 0
        sm = np.zeros_like(new_mask)
        sm[ys, xs] = True
        for w in drivable:
            g = w.get("geometry") or []
            if not g:
                continue
            cols, rows = D.lonlat_to_px(meta, [p["lon"] for p in g], [p["lat"] for p in g])
            if cols.max() < xs.min() - 2 or cols.min() > xs.max() + 2 or rows.max() < ys.min() - 2 or rows.min() > ys.max() + 2:
                continue
            wm = osm.rasterize_roads([w], meta, D.lonlat_to_px) & sm
            ov = int(wm.sum())
            if ov > best_ov:
                best_ov = ov
                tags = w.get("tags") or {}
                best_hw = tags.get("highway")
                best_id = w.get("id")
                best_name = tags.get("name", "")
        ym, xm = int(round(float(np.median(ys)))), int(round(float(np.median(xs))))
        k = int(np.argmin((ys - ym) ** 2 + (xs - xm) ** 2))
        lon, lat = D.to_lonlat(meta, [xs[k] + 0.5], [ys[k] + 0.5])
        segments.append({
            "index": len(segments) + 1,
            "pixels": int(len(ys)),
            "approx_length_m": float(len(ys) * px_m),
            "highway": best_hw,
            "osm_way": best_id,
            "name": best_name,
            "lon": round(float(lon[0]), 6),
            "lat": round(float(lat[0]), 6),
            "_ys": ys,
            "_xs": xs,
        })
    return {
        "px_m": px_m,
        "new_mask": new_mask,
        "base_lines": base_lines,
        "base_buf": base_buf,
        "road_pixels_total": int(new_mask.sum()),
        "segments": segments,
    }


def score_candidates_against_segments(shape: tuple[int, int], px_m: float, cands: list[dict],
                                      ref: dict, match_dist_m: float = 10.0, match_frac: float = 0.25,
                                      match_min_px: int = 3, top_k: int = 25,
                                      rank_by: str = "priority_score",
                                      top_ks: tuple[int, ...] = (10, 25, 50, 100)) -> dict:
    """Compute segment recall, length-weighted recall, pixel recall, and candidate-count tradeoff."""
    def _eval_subset(sub_cands):
        m = np.zeros(shape, bool)
        for c in sub_cands:
            m[c["_ys"], c["_xs"]] = True
        d = _dist_m(m, px_m)
        near = d <= match_dist_m
        hit_ids = []
        len_hit = 0.0
        len_tot = 0.0
        for s in ref["segments"]:
            ys, xs = s["_ys"], s["_xs"]
            len_tot += s["approx_length_m"]
            n_near = int(near[ys, xs].sum())
            if n_near >= match_min_px and (n_near / len(ys)) >= match_frac:
                hit_ids.append(s["index"])
                len_hit += s["approx_length_m"]
        return m, d, near, hit_ids, len_hit, len_tot

    m, d, near, hit_ids, len_hit, len_tot = _eval_subset(cands)
    n_seg = len(ref["segments"])
    n_cands = len(cands)
    road_cands = sum(1 for c in cands if c.get("shape_class") == "linear_corridor")
    new_mask = ref["new_mask"]
    px_tot = max(1, int(new_mask.sum()))
    px_10 = int((new_mask & near).sum())
    px_20 = int((new_mask & (d <= 20.0)).sum())

    if rank_by not in RANK_KEYS:
        raise ValueError(f"unknown rank_by {rank_by!r}; choose from {sorted(RANK_KEYS)}")
    if cands and rank_by == "priority_score" and any("priority_score" not in c for c in cands):
        D.assign_priority_scores(cands)
    ranked = sorted(cands, key=RANK_KEYS[rank_by], reverse=True)
    _, _, _, topk_hits, topk_len_hit, _ = _eval_subset(ranked[:top_k])
    curve = {}
    for k in sorted(set(top_ks) | {top_k}):
        _, _, _, kh, _, _ = _eval_subset(ranked[:k])
        curve[str(k)] = len(kh)
    base_ranked = sorted(cands, key=RANK_KEYS["road_score"], reverse=True)
    base_curve = {}
    for k in sorted(set(top_ks) | {top_k}):
        _, _, _, kh, _, _ = _eval_subset(base_ranked[:k])
        base_curve[str(k)] = len(kh)

    return {
        "segments_total": n_seg,
        "segments_hit": len(hit_ids),
        "hit_segment_indices": hit_ids,
        "segment_recall": round(len(hit_ids) / n_seg, 4) if n_seg else 0.0,
        "length_total_m": round(len_tot, 1),
        "length_hit_m": round(len_hit, 1),
        "length_weighted_recall": round(len_hit / len_tot, 4) if len_tot else 0.0,
        "road_pixels_total": int(new_mask.sum()),
        "road_pixels_near_10m": px_10,
        "road_pixels_near_20m": px_20,
        "pixel_recall_10m": round(px_10 / px_tot, 4),
        "pixel_recall_20m": round(px_20 / px_tot, 4),
        "candidates": n_cands,
        "road_candidates": road_cands,
        "candidate_area_ha": round(float(m.sum() * px_m * px_m / 1e4), 2),
        "segments_hit_per_100_candidates": round(100.0 * len(hit_ids) / n_cands, 2) if n_cands else 0.0,
        f"top{top_k}_segments_hit": len(topk_hits),
        f"top{top_k}_segment_recall": round(len(topk_hits) / n_seg, 4) if n_seg else 0.0,
        f"top{top_k}_length_weighted_recall": round(topk_len_hit / len_tot, 4) if len_tot else 0.0,
        "rank_by": rank_by,
        "topk_curve_segments_hit": curve,
        "topk_curve_segments_hit_road_score": base_curve,
    }


def evaluate_corridor(name: str, scenes: dict, base_elements: list[dict], later_elements: list[dict],
                      baseline_date: str, params: dict | None = None,
                      modes: tuple[str, ...] = DEFAULT_MODES, split: str = "unspecified",
                      min_segment_px: int = 10, match_dist_m: float = 10.0,
                      match_frac: float = 0.25, match_min_px: int = 3, top_k: int = 25,
                      rank_by: str = "priority_score") -> dict:
    """Run requested detector modes on one corridor and score against later-mapped OSM roads."""
    meta = scenes["baseline"][1]
    px_m = D.pixel_size_m(meta)
    shape = tuple(meta["shape"])
    road_buf = (params or {}).get("road_buffer", D.DEFAULTS["road_buffer"])
    ref = build_reference_segments(meta, base_elements, later_elements,
                                   road_buffer_m=road_buf, min_segment_px=min_segment_px)

    mode_results = {}
    for mode in modes:
        p = dict(params or {})
        if mode == "v04_current_osm":
            _, cands = _legacy_v04_detect(scenes, later_elements, p)
        elif mode == "v04_baseline_osm":
            _, cands = _legacy_v04_detect(scenes, base_elements, p)
        elif mode == "v05_base_only":
            p["linear_roads"] = False
            p["existing_roads"] = False
            _, cands = D.detect(scenes, base_elements, [], baseline_date, p, name=name)
        elif mode == "v05_linear_roads":
            p["linear_roads"] = True
            p["existing_roads"] = False
            _, cands = D.detect(scenes, base_elements, [], baseline_date, p, name=name)
        elif mode == "v05_with_existing_roads":
            p["linear_roads"] = True
            p["existing_roads"] = True
            _, cands = D.detect(scenes, base_elements, [], baseline_date, p, name=name)
        else:
            raise ValueError(f"unknown recall-test mode: {mode}")

        mode_results[mode] = score_candidates_against_segments(
            shape, px_m, cands, ref,
            match_dist_m=match_dist_m, match_frac=match_frac, match_min_px=match_min_px, top_k=top_k,
            rank_by=rank_by,
        )

    clean_segs = [{k: v for k, v in s.items() if not k.startswith("_")} for s in ref["segments"]]
    return {
        "corridor": name,
        "split": split,
        "baseline_date": baseline_date,
        "px_m": px_m,
        "road_pixels_total": ref["road_pixels_total"],
        "segments_total": len(clean_segs),
        "length_total_m": round(sum(s["approx_length_m"] for s in clean_segs), 1),
        "modes": mode_results,
        "segments": clean_segs,
    }


def aggregate_results(corridor_results: list[dict], modes: tuple[str, ...], top_k: int = 25) -> dict:
    """Aggregate metrics across all corridors and separately by split (dev / held_out)."""
    def _agg(rows):
        out = {}
        for mode in modes:
            seg_tot = sum(r["modes"][mode]["segments_total"] for r in rows)
            seg_hit = sum(r["modes"][mode]["segments_hit"] for r in rows)
            len_tot = sum(r["modes"][mode]["length_total_m"] for r in rows)
            len_hit = sum(r["modes"][mode]["length_hit_m"] for r in rows)
            px_tot = sum(r["modes"][mode]["road_pixels_total"] for r in rows)
            px_10 = sum(r["modes"][mode]["road_pixels_near_10m"] for r in rows)
            px_20 = sum(r["modes"][mode]["road_pixels_near_20m"] for r in rows)
            cands = sum(r["modes"][mode]["candidates"] for r in rows)
            rcands = sum(r["modes"][mode]["road_candidates"] for r in rows)
            area_ha = sum(r["modes"][mode]["candidate_area_ha"] for r in rows)
            tk_hit = sum(r["modes"][mode][f"top{top_k}_segments_hit"] for r in rows)
            out[mode] = {
                "corridors": len(rows),
                "segments_total": seg_tot,
                "segments_hit": seg_hit,
                "segment_recall": round(seg_hit / seg_tot, 4) if seg_tot else 0.0,
                "length_total_m": round(len_tot, 1),
                "length_hit_m": round(len_hit, 1),
                "length_weighted_recall": round(len_hit / len_tot, 4) if len_tot else 0.0,
                "pixel_recall_10m": round(px_10 / px_tot, 4) if px_tot else 0.0,
                "pixel_recall_20m": round(px_20 / px_tot, 4) if px_tot else 0.0,
                "candidates": cands,
                "road_candidates": rcands,
                "candidate_area_ha": round(area_ha, 2),
                "segments_hit_per_100_candidates": round(100.0 * seg_hit / cands, 2) if cands else 0.0,
                f"top{top_k}_segments_hit": tk_hit,
                f"top{top_k}_segment_recall": round(tk_hit / seg_tot, 4) if seg_tot else 0.0,
            }
        return out

    agg = {"all": _agg(corridor_results)}
    splits = sorted({r.get("split", "unspecified") for r in corridor_results})
    for sp in splits:
        if sp != "unspecified":
            agg[sp] = _agg([r for r in corridor_results if r.get("split") == sp])
    return agg


def render_markdown(report: dict) -> str:
    modes = report["modes"]
    top_k = report["params"]["top_k"]
    bt = chr(96)
    lines = [
        "# Missing-Road Recall Test",
        "",
        f"Generated: {report['generated']}",
        "",
        "## Caveats",
        "",
    ]
    for cv in report["caveats"]:
        lines.append(f"- {cv}")
    lines.append("")

    for group_name, group_data in report["aggregate"].items():
        title = {"all": "All Corridors", "dev": "Dev (Tuning) Corridors",
                 "held_out": "Held-Out (Evaluation) Corridors"}.get(group_name, group_name)
        lines.append(f"## Aggregate: {title}")
        lines.append("")
        lines.append(f"| Mode | Seg Recall | Length-Weighted Recall | Px@10m | Candidates (Road) | Area (ha) | Hits/100 Cands | Top-{top_k}/corridor Seg Recall |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for m in modes:
            g = group_data[m]
            lines.append(
                f"| {bt}{m}{bt} | {g['segments_hit']}/{g['segments_total']} ({100*g['segment_recall']:.1f}%) "
                f"| {100*g['length_weighted_recall']:.1f}% ({g['length_hit_m']:.0f}/{g['length_total_m']:.0f} m) "
                f"| {100*g['pixel_recall_10m']:.1f}% | {g['candidates']} ({g['road_candidates']}) "
                f"| {g['candidate_area_ha']:.1f} | {g['segments_hit_per_100_candidates']:.1f} "
                f"| {g[f'top{top_k}_segments_hit']}/{g['segments_total']} ({100*g[f'top{top_k}_segment_recall']:.1f}%) |"
            )
        lines.append("")

    ks = ["10", "25", "50", "100"]
    lines.append("## Review-Queue Top-K Recall (segments hit within the first K candidates per corridor)")
    lines.append("")
    lines.append("Ranked by `priority_score` (v0.6 default) and, for comparison, by v0.5 `road_score`. "
                 "Labels are later-mapped OSM roads, not human-verified.")
    lines.append("")
    for group_name, _ in report["aggregate"].items():
        rows = [r for r in report["corridors"]
                if group_name == "all" or r.get("split", "unspecified") == group_name]
        title = {"all": "All Corridors", "dev": "Dev (Tuning) Corridors",
                 "held_out": "Held-Out (Evaluation) Corridors"}.get(group_name, group_name)
        lines.append(f"### {title}")
        lines.append("")
        lines.append("| Mode | Ranking | " + " | ".join(f"Top-{k}" for k in ks) + " | Full queue |")
        lines.append("|---|---|" + "---:|" * (len(ks) + 1))
        for m in modes:
            n = sum(r["modes"][m]["segments_total"] for r in rows)
            full = sum(r["modes"][m]["segments_hit"] for r in rows)
            for label, key in (("priority_score", "topk_curve_segments_hit"),
                               ("road_score (v0.5)", "topk_curve_segments_hit_road_score")):
                vals = [sum(r["modes"][m].get(key, {}).get(k, 0) for r in rows) for k in ks]
                lines.append(f"| {bt}{m}{bt} | {label} | " + " | ".join(f"{v}/{n}" for v in vals)
                             + f" | {full}/{n} |")
        lines.append("")

    lines.append("## Per-Corridor Breakdown")
    lines.append("")
    lines.append("| Corridor | Split | Mode | Seg Recall | Length-Weighted Recall | Px@10m | Candidates | Area (ha) |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|")
    for r in report["corridors"]:
        for m in modes:
            g = r["modes"][m]
            lines.append(
                f"| {bt}{r['corridor']}{bt} | {r['split']} | {bt}{m}{bt} "
                f"| {g['segments_hit']}/{g['segments_total']} ({100*g['segment_recall']:.1f}%) "
                f"| {100*g['length_weighted_recall']:.1f}% | {100*g['pixel_recall_10m']:.1f}% "
                f"| {g['candidates']} | {g['candidate_area_ha']:.1f} |"
            )
    lines.append("")
    return "\n".join(lines)


def _load_scenes_from_spec(spec: dict, cache_dir: str, refresh: bool = False) -> tuple[dict, str]:
    bbox = stac.parse_bbox(spec["bbox"])
    name = spec["name"]
    if spec.get("baseline_scene") and spec.get("target_scene"):
        def _try_local(scene_id):
            hits = _glob.glob(os.path.join(cache_dir, f"{name}_{scene_id}_*.npz"))
            if hits and not refresh:
                z = np.load(hits[0])
                meta = json.loads(str(z["meta"]))
                return ({k: z[k] for k in z.files if k != "meta"}, meta)
            return None

        A = _try_local(spec["baseline_scene"])
        B = _try_local(spec["target_scene"])
        C = _try_local(spec["persistence_scene"]) if spec.get("persistence_scene") else None
        if A is not None and B is not None and (not spec.get("persistence_scene") or C is not None):
            return {"baseline": A, "target": B, "persistence": C}, spec.get("baseline_date") or A[1]["date"]

    base, tgt, pers, _ = stac.choose_scenes(
        bbox, spec.get("baseline_year", 2024), spec.get("target_year", 2026),
        months=None, baseline_id=spec.get("baseline_scene"), target_id=spec.get("target_scene"),
        persistence_id=spec.get("persistence_scene"),
    )
    A = stac.read_scene(base, bbox, cache_dir, name)
    grid = {"crs": A[1]["crs"], "transform": A[1]["transform"], "shape": A[1]["shape"]}
    B = stac.read_scene(tgt, bbox, cache_dir, name, grid=grid)
    C = stac.read_scene(pers, bbox, cache_dir, name, grid=grid) if pers else None
    return {"baseline": A, "target": B, "persistence": C}, spec.get("baseline_date") or A[1]["date"]


def _load_osm_elements(spec: dict, key: str, bbox, cache_dir: str, date: str | None, refresh: bool) -> list[dict]:
    path = spec.get(key)
    if path and os.path.exists(path):
        with open(path) as fh:
            return json.load(fh).get("elements", [])
    return osm.fetch_roads(bbox, cache_dir, spec["name"], refresh=refresh, date=date).get("elements", [])


def run_recall_test(specs: list[dict], out_dir: str, modes: tuple[str, ...] = DEFAULT_MODES,
                    min_segment_px: int = 10, match_dist_m: float = 10.0, match_frac: float = 0.25,
                    match_min_px: int = 3, top_k: int = 25, refresh: bool = False,
                    rank_by: str = "priority_score") -> dict:
    os.makedirs(out_dir, exist_ok=True)
    results = []
    for spec in specs:
        bbox = stac.parse_bbox(spec["bbox"])
        cache_dir = spec.get("cache_dir") or os.path.join(out_dir, "cache", spec["name"])
        scenes, baseline_date = _load_scenes_from_spec(spec, cache_dir, refresh=refresh)
        base_els = _load_osm_elements(spec, "osm_baseline_path", bbox, cache_dir,
                                      spec.get("osm_baseline_date") or baseline_date, refresh)
        later_els = _load_osm_elements(spec, "osm_current_path", bbox, cache_dir,
                                       spec.get("osm_current_date"), refresh)
        res = evaluate_corridor(
            spec["name"], scenes, base_els, later_els, baseline_date,
            params=spec.get("params"), modes=modes, split=spec.get("split", "unspecified"),
            min_segment_px=min_segment_px, match_dist_m=match_dist_m,
            match_frac=match_frac, match_min_px=match_min_px, top_k=top_k, rank_by=rank_by,
        )
        results.append(res)

    report = {
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "modes": list(modes),
        "params": {
            "min_segment_px": min_segment_px,
            "match_dist_m": match_dist_m,
            "match_frac": match_frac,
            "match_min_px": match_min_px,
            "top_k": top_k,
            "rank_by": rank_by,
        },
        "caveats": CAVEATS,
        "aggregate": aggregate_results(results, modes, top_k=top_k),
        "corridors": results,
    }
    md = render_markdown(report)
    with open(os.path.join(out_dir, "recall_test.json"), "w") as fh:
        json.dump(report, fh, indent=2)
    with open(os.path.join(out_dir, "recall_test.md"), "w") as fh:
        fh.write(md)
    return report
