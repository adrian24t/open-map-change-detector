"""Command-line interface: open-map-change run ..."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import (__version__, batch, composite, coverage, exporters, kartaview, osm, recall, report, sentinel1,
               stac, summary as summary_mod)
from .detector import (BUILDING_OVERLAP_PCT, DEFAULTS, add_osm_context, add_review_fields, detect,
                       write_outputs)


def _positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def build_parser():
    ap = argparse.ArgumentParser(prog="open-map-change",
                                 description="Detect road / land-surface changes missing from OpenStreetMap "
                                             "using open Sentinel-2, OSM and KartaView data.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the detector on a bounding box")
    r.add_argument("--name", required=True, help="short AOI name used in output file names")
    r.add_argument("--bbox", required=True, help="min_lon,min_lat,max_lon,max_lat (WGS84)")
    r.add_argument("--baseline-year", type=int, default=2024)
    r.add_argument("--target-year", type=int, default=2026)
    r.add_argument("--months", default=None, help="optional season window MM-MM applied to both years, e.g. 6-9")
    r.add_argument("--baseline-scene", default=None, help="pin a baseline scene id instead of auto-selection")
    r.add_argument("--target-scene", default=None, help="pin a target scene id")
    r.add_argument("--persistence-scene", default=None, help="pin a persistence scene id ('none' disables)")
    r.add_argument("--composite-scenes", type=_positive_int, default=1,
                   help="median-composite up to N scenes per date role (1 = single scene)")
    r.add_argument("--composite-window-days", type=int, default=60,
                   help="how far from the anchor scene composite scenes may be")
    r.add_argument("--road-buffer", type=float, default=DEFAULTS["road_buffer"], help="OSM road buffer in m")
    r.add_argument("--osm-snapshot", choices=("baseline", "current"), default="baseline",
                   help="OSM road snapshot date: 'baseline' (default, historical Overpass at baseline scene date) or 'current'")
    r.add_argument("--current-osm", action="store_true",
                   help="shortcut for --osm-snapshot current (mask against current OSM instead of baseline date)")
    r.add_argument("--osm-date", default=None,
                   help="explicit YYYY-MM-DD Overpass attic date for OSM road filtering (overrides --osm-snapshot)")
    r.add_argument("--min-area", type=float, default=DEFAULTS["min_area"], help="minimum candidate area in m2")
    r.add_argument("--merge-radius-m", type=float, default=DEFAULTS["merge_radius"],
                   help="merge candidate blobs within this gap in m (0 disables)")
    r.add_argument("--z-thr", type=float, default=DEFAULTS["z_thr"])
    r.add_argument("--kv-radius", type=float, default=DEFAULTS["kv_radius"], help="KartaView match radius in m")
    r.add_argument("--fetch-buildings", "--osm-context", dest="fetch_buildings", action="store_true",
                   help="also query OSM building=* and landuse=construction and assign a review lane per candidate")
    r.add_argument("--building-overlap-pct", type=float, default=BUILDING_OVERLAP_PCT,
                   help="share of a candidate on mapped buildings that makes it building churn")
    r.add_argument("--no-linear-roads", action="store_true",
                   help="disable the directional linear road-change branch (keep blob change detector only)")
    r.add_argument("--existing-roads", action="store_true",
                   help="also enable persistent target-image linear road-ridge branch for already-existing unmapped roads")
    r.add_argument("--road-min-area", type=float, default=DEFAULTS["road_min_area"],
                   help="minimum area in m2 for thin linear road candidates (default 600)")
    r.add_argument("--road-max-connect", type=float, default=DEFAULTS["road_max_connect_m"],
                   help="maximum distance in m to an existing baseline road for linear road candidates (default 50)")
    r.add_argument("--s1-rtc", action="store_true",
                   help="annotate candidates with optional cloud-proof Sentinel-1 RTC backscatter change (Planetary Computer)")
    r.add_argument("--no-persist", action="store_true", help="disable the second-pass persistence check")
    r.add_argument("--no-kartaview", action="store_true", help="skip KartaView fusion")
    r.add_argument("--kv-workers", type=int, default=4, help="concurrent KartaView requests (max 4)")
    r.add_argument("--kv-budget", type=float, default=240.0, help="KartaView time budget in seconds")
    r.add_argument("--refresh", action="store_true", help="ignore cached OSM / KartaView downloads")
    r.add_argument("--allow-empty-osm", action="store_true",
                   help="accept an Overpass answer with zero highway ways (only for areas that genuinely have no mapped roads); "
                        "otherwise an empty answer is retried on the mirrors and the run fails loudly")
    r.add_argument("--out-dir", default="outputs")
    r.add_argument("--cache-dir", default=None, help="download cache (default <out-dir>/cache)")
    e = sub.add_parser("export", help="export candidates as a review queue")
    e.add_argument("inputs", nargs="+", help="candidate GeoJSON file(s)")
    e.add_argument("--format", required=True, choices=exporters.FORMATS)
    e.add_argument("--corridor", default=None, help="corridor name for --format eval (default: AOI name)")
    e.add_argument("-o", "--output", default=None, help="output file (default stdout)")
    h = sub.add_parser("report", help="build an interactive HTML triage map")
    h.add_argument("inputs", nargs="+", help="candidate GeoJSON file(s)")
    h.add_argument("-o", "--output", default="triage_map.html")
    h.add_argument("--title", default="Map change triage")
    m = sub.add_parser("summary", help="compare several corridor run directories")
    m.add_argument("run_dirs", nargs="+", help="run output directories or *_summary.json files")
    m.add_argument("-o", "--output", default=None, help="Markdown file (default stdout)")
    m.add_argument("--json", dest="json_output", default=None, help="also write the rows as JSON")
    b = sub.add_parser("batch", help="run several corridors from a JSON or YAML config")
    b.add_argument("--config", required=True)
    b.add_argument("--out-dir", default="outputs/batch")
    rt = sub.add_parser("recall-test", help="evaluate missing-road recall against roads added to OSM after baseline")
    rt.add_argument("--config", default=None, help="JSON config listing corridors (with optional dev/held_out split)")
    rt.add_argument("--name", default=None, help="single corridor name (when not using --config)")
    rt.add_argument("--bbox", default=None, help="single corridor min_lon,min_lat,max_lon,max_lat")
    rt.add_argument("--baseline-year", type=int, default=2024)
    rt.add_argument("--target-year", type=int, default=2026)
    rt.add_argument("--baseline-scene", default=None)
    rt.add_argument("--target-scene", default=None)
    rt.add_argument("--persistence-scene", default=None)
    rt.add_argument("--osm-baseline-date", default=None, help="override baseline OSM date (default: baseline scene date)")
    rt.add_argument("--osm-current-date", default=None, help="optional later OSM date (default: live current OSM)")
    rt.add_argument("--modes", default=",".join(recall.DEFAULT_MODES),
                    help="comma-separated detector modes to compare")
    rt.add_argument("--min-segment-px", type=int, default=10, help="minimum reference segment length in pixels (default 10)")
    rt.add_argument("--match-dist-m", type=float, default=10.0, help="max distance in m to count a road pixel as matched")
    rt.add_argument("--top-k", type=int, default=25, help="top-K candidates per corridor for ranked recall")
    rt.add_argument("--rank-by", choices=("priority_score", "road_score"), default="priority_score",
                    help="ranking for top-K recall: priority_score (v0.6 default) or road_score (v0.5)")
    rt.add_argument("--cache-dir", default=None)
    rt.add_argument("--refresh", action="store_true")
    rt.add_argument("--out-dir", default="outputs/recall_test")
    return ap


def run_batch(a) -> int:
    return batch.run_batch(a.config, a.out_dir, main)


def run_recall_test_cmd(a) -> int:
    modes = tuple(m.strip() for m in a.modes.split(",") if m.strip())
    if a.config:
        with open(a.config) as fh:
            cfg = json.load(fh)
        specs = cfg["corridors"] if isinstance(cfg, dict) else cfg
    else:
        if not a.name or not a.bbox:
            raise ValueError("recall-test requires --config or both --name and --bbox")
        specs = [{
            "name": a.name, "bbox": a.bbox,
            "baseline_year": a.baseline_year, "target_year": a.target_year,
            "baseline_scene": a.baseline_scene, "target_scene": a.target_scene,
            "persistence_scene": a.persistence_scene,
            "osm_baseline_date": a.osm_baseline_date, "osm_current_date": a.osm_current_date,
            "cache_dir": a.cache_dir,
        }]
    rep = recall.run_recall_test(
        specs, a.out_dir, modes=modes, min_segment_px=a.min_segment_px,
        match_dist_m=a.match_dist_m, top_k=a.top_k, refresh=a.refresh, rank_by=a.rank_by,
    )
    print(recall.render_markdown(rep))
    print(f"[recall-test] wrote {a.out_dir}/recall_test.json and {a.out_dir}/recall_test.md")
    return 0


def run_report(a) -> int:
    os.makedirs(os.path.dirname(os.path.abspath(a.output)), exist_ok=True)
    n = report.report(a.inputs, a.output, a.title)
    print(f"[report] {n} candidates -> {a.output}")
    return 0


def run_export(a) -> int:
    text = exporters.export(a.inputs, a.format, corridor=a.corridor)
    if a.output:
        os.makedirs(os.path.dirname(os.path.abspath(a.output)), exist_ok=True)
        with open(a.output, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        print(f"[export] wrote {a.output}")
    else:
        sys.stdout.write(text)
    return 0


def run_summary(a) -> int:
    return summary_mod.run_summary(a.run_dirs, a.output, a.json_output)


def _months(text):
    if not text:
        return None
    a, b = text.split("-")
    return int(a), int(b)


def run(a) -> int:
    t0 = time.time()
    bbox = stac.parse_bbox(a.bbox)
    name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in a.name)
    out_dir = a.out_dir
    cache_dir = a.cache_dir or os.path.join(out_dir, "cache")
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(cache_dir, exist_ok=True)

    pinned = any([a.baseline_scene, a.target_scene, a.persistence_scene])
    if pinned:
        if not (a.baseline_scene and a.target_scene):
            raise SystemExit("--baseline-scene and --target-scene must be given together")
        base = stac.scene_from_id(a.baseline_scene, bbox)
        tgt = stac.scene_from_id(a.target_scene, bbox)
        pers = None if a.persistence_scene in (None, "none") else stac.scene_from_id(a.persistence_scene, bbox)
        sel_info = {"mode": "pinned", "baseline": base.to_dict(), "target": tgt.to_dict(),
                    "persistence": pers.to_dict() if pers else None}
    else:
        sel = stac.select_scenes(bbox, a.baseline_year, a.target_year, cache_dir, name, months=_months(a.months))
        base, tgt, pers = sel.baseline, sel.target, sel.persistence
        sel_info = {"mode": "auto"} | sel.to_dict()

    composite_info = None
    if a.composite_scenes >= 2:
        scenes, composite_info = composite.build(bbox, base, tgt, pers, a.composite_scenes, cache_dir, name,
                                                 window_days=a.composite_window_days, months=_months(a.months))
        # the latest date in each composite: street-level photos must be newer than every baseline pass
        dates = {r: (composite_info["roles"][r]["last_date"] if r in composite_info["roles"] else None)
                 for r in ("baseline", "target", "persistence")}
    else:
        A = stac.read_scene(base, bbox, cache_dir, name)
        grid = {"crs": A[1]["crs"], "transform": A[1]["transform"], "shape": A[1]["shape"]}
        B = stac.read_scene(tgt, bbox, cache_dir, name, grid=grid)
        C = stac.read_scene(pers, bbox, cache_dir, name, grid=grid) if pers else None
        scenes = {"baseline": A, "target": B, "persistence": C}
        dates = {"baseline": A[1]["date"], "target": B[1]["date"], "persistence": C[1]["date"] if C else None}

    osm_mode = "current" if a.current_osm else a.osm_snapshot
    osm_date = a.osm_date or (dates["baseline"] if osm_mode == "baseline" else None)
    if a.osm_date:
        osm_mode = "pinned"
    try:
        roads = osm.fetch_roads(bbox, cache_dir, name, refresh=a.refresh, date=osm_date,
                                allow_empty=a.allow_empty_osm)
    except osm.EmptyOsmError as e:
        print(f"[{name}] ERROR: OSM road data unusable: {e}", file=sys.stderr)
        print(f"[{name}] no output written: without roads every mapped road would look like a change", file=sys.stderr)
        return 3
    except osm.OverpassUnavailable as e:
        print(f"[{name}] ERROR: Overpass unavailable after retries and mirror fallback: {e}", file=sys.stderr)
        print(f"[{name}] no output written; retry later or point --cache-dir at a previous download", file=sys.stderr)
        return 3
    if roads.get("_osm_status") == "degraded_stale_cache":
        print(f"[{name}] WARNING: Overpass failed; using stale cached OSM roads. Run marked degraded.")
    elif roads.get("_osm_status") == "empty_allowed":
        print(f"[{name}] WARNING: OSM returned zero highway ways and --allow-empty-osm is set. Run marked degraded.")
    photos, kv_info, probe = [], {}, None
    if not a.no_kartaview:
        probe = kartaview.probe
        try:
            kv_info = kartaview.fetch_photos(bbox, cache_dir, name, refresh=a.refresh, since=dates["baseline"],
                                             workers=a.kv_workers, budget_s=a.kv_budget)
            photos = kv_info["photos"]
        except Exception as e:
            kv_info = {"complete": False, "errors": [str(e)],
                       "failed_tiles": [list(p) for p in kartaview.tile_grid(bbox)]}
            probe = None
            print(f"[kartaview] unavailable ({e}); continuing without street-level fusion")

    params = dict(road_buffer=a.road_buffer, min_area=a.min_area, z_thr=a.z_thr, kv_radius=a.kv_radius,
                  persist=not a.no_persist, merge_radius=a.merge_radius_m,
                  linear_roads=not a.no_linear_roads, existing_roads=a.existing_roads,
                  road_min_area=a.road_min_area, road_max_connect_m=a.road_max_connect)
    R, cands = detect(scenes, roads.get("elements", []), photos, dates["baseline"], params, name=name,
                      kv_probe=probe, kv_failed_tiles=kv_info.get("failed_tiles"))
    context_info = None
    if a.fetch_buildings:
        try:
            ctx = osm.fetch_context(bbox, cache_dir, name, refresh=a.refresh)
            context_info = add_osm_context(R, cands, ctx.get("elements", []), a.building_overlap_pct)
            context_info |= {"source": ctx.get("_source", "cache"), "fetched": ctx.get("_fetched")}
        except Exception as e:
            # context only re-labels candidates, so losing it must not lose the run
            context_info = {"status": "unavailable", "error": str(e)[:300]}
            print(f"[osm] building context unavailable ({e}); continuing without review lanes")
    s1_info = None
    if a.s1_rtc:
        try:
            s1 = sentinel1.fetch_s1_change(bbox, R["meta"], dates["baseline"], dates["target"],
                                           cache_dir, name=name, refresh=a.refresh)
            s1_info = sentinel1.annotate_candidates_s1(R, cands, s1)
        except Exception as e:
            s1_info = {"status": "unavailable", "error": str(e)[:300]}
            print(f"[s1-rtc] unavailable ({e}); continuing without SAR annotation")
    for c in cands:
        add_review_fields(c, dates)
    extra_cover = coverage.metrics(bbox, roads.get("elements", []), R, kv_info if not a.no_kartaview else None,
                                   dates["baseline"])
    summary = write_outputs(R, cands, name, out_dir, dates,
                            {"baseline": base.id, "target": tgt.id, "persistence": pers.id if pers else None},
                            extra_summary={"bbox": list(bbox), "scene_selection": sel_info,
                                           "osm_source": roads.get("_source", "cache"),
                                           "osm_snapshot_mode": osm_mode,
                                           "osm_date": osm_date,
                                           "osm_status": roads.get("_osm_status", "ok"),
                                           "degraded": roads.get("_osm_status") in ("degraded_stale_cache", "empty_allowed"),
                                           "kartaview_fetch": {k: v for k, v in kv_info.items()
                                                               if k not in ("photos", "bbox")},
                                           "composite": composite_info, "coverage": extra_cover,
                                           "osm_context": context_info, "s1_rtc": s1_info, "runtime_s": None})
    if context_info and context_info["status"] == "ok":
        summary["counts"]["review_lanes"] = {lane: sum(x["review_lane"] == lane for x in cands)
                                             for lane in summary_mod.LANES}
    summary["runtime_s"] = round(time.time() - t0, 1)
    with open(os.path.join(out_dir, f"{name}_summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)

    c = summary["counts"]
    print(f"[{name}] scenes baseline {base.id} | target {tgt.id} | persistence {pers.id if pers else '-'}")
    print(f"[{name}] OSM ways {R['n_roads']} | KartaView photos {len(photos)} | candidates {c['candidates']} "
          f"| tiers {c['tiers']} | shapes {c['shape_classes']} | kv {c['kv_status']}")
    ab = summary["ablation"]
    print(f"[{name}] ablation components raw {ab['a_raw']['components']} -> directional {ab['a2_raw_directional']['components']}"
          f" -> masked+persist {ab['b_masked']['components']} -> unmapped {ab['c_unmapped']['components']}"
          f" ({ab['c_unmapped']['component_reduction_vs_raw_pct']}% fewer than raw)")
    for x in cands[:12]:
        print(f"  {x['id']} T{x['tier']} {x['shape_class']:15s} {x['area_m2']:7.0f} m2 elong {x['elongation']:.2f} "
              f"({x['centroid_lat']}, {x['centroid_lon']}) kv {x['kv_status']} "
              f"post {x['kartaview_post_baseline']} stale {x['kartaview_stale']} score {x['score']}"
              + (f" | {x['review_lane']} (bldg {x['osm_building_overlap_pct']}%, constr "
                 f"{x['osm_construction_overlap_pct']}%)" if "review_lane" in x else ""))
    print(f"[{name}] wrote {out_dir}/{name}_candidates.geojson, {name}_summary.json, {name}_diagnostic.png "
          f"({summary['runtime_s']}s)")
    return 0


def main(argv=None):
    a = build_parser().parse_args(argv)
    if a.cmd == "run":
        return run(a)
    try:
        return {"export": run_export, "report": run_report, "batch": run_batch,
                "summary": run_summary, "recall-test": run_recall_test_cmd}[a.cmd](a)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
