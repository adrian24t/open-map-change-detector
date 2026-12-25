"""Side-by-side corridor comparison from run directories: one Markdown table plus JSON."""
from __future__ import annotations

import glob
import json
import math
import os
import sys

LANES = ("road_candidate", "unmapped_area_change", "mapped_construction_churn", "mapped_building_churn")


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: {e}") from e
    counts = d.get("counts") if isinstance(d, dict) else None
    return d if isinstance(counts, dict) and "tiers" in counts else None


def find_summaries(paths) -> list:
    """(path, summary) pairs. A directory is searched for *_summary.json, then one level down."""
    out, seen = [], set()
    for path in paths:
        if os.path.isdir(path):
            base = glob.escape(path)
            files = sorted(glob.glob(os.path.join(base, "*_summary.json")))
            files = [f for f in files if os.path.basename(f) != "batch_summary.json"]
            files = files or sorted(glob.glob(os.path.join(base, "*", "*_summary.json")))
        elif os.path.isfile(path):
            files = [path]
        else:
            raise ValueError(f"{path}: no such file or directory")
        found = [(f, d) for f in files if (d := _load(f)) is not None]
        if not found:
            raise ValueError(f"{path}: no run summaries found")
        for f, d in found:
            if os.path.realpath(f) not in seen:
                seen.add(os.path.realpath(f))
                out.append((f, d))
    return out


def _pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else None


def row(path: str, s: dict) -> dict:
    """One corridor. Values a run did not record stay None (older outputs, skipped KartaView)."""
    counts, cover = s["counts"], s.get("coverage") or {}
    n, tiers = counts.get("candidates", 0), counts["tiers"]
    area = cover.get("aoi_area_km2")
    if area is None and s.get("bbox"):
        w, so, e, no = s["bbox"]
        area = round((e - w) * 111.32 * math.cos(math.radians((so + no) / 2)) * (no - so) * 111.32, 3)
    ways = s.get("osm_highway_ways")
    roles = ((s.get("composite") or {}).get("roles") or {}).values()
    clear = [r["valid_pct"] for r in roles if r.get("valid_pct") is not None]
    kv_skipped = "kartaview_fetch" in s and not s["kartaview_fetch"]
    post = (counts.get("kv_status") or {}).get("post_baseline")
    dates = s.get("dates") or {}
    lanes = counts.get("review_lanes")
    ctx = s.get("osm_context") or {}
    return {
        "corridor": s.get("name") or os.path.basename(path).replace("_summary.json", ""),
        "source": os.path.relpath(path),
        "baseline": dates.get("baseline"),
        "target": dates.get("target"),
        "aoi_km2": area,
        "osm_highway_ways": ways,
        "drivable_road_km": cover.get("osm_drivable_length_km"),
        "drivable_road_density": cover.get("drivable_road_density_km_per_km2"),
        "building_cover_pct": ctx.get("aoi_building_cover_pct"),
        "road_post_baseline_kv_pct": cover.get("drivable_road_post_baseline_kv_pct"),
        "kv_complete": cover.get("kv_complete", (s.get("kartaview_fetch") or {}).get("complete")),
        "candidates": n,
        "candidates_post_baseline_kv_pct": None if kv_skipped or post is None else _pct(post, n),
        "p1": tiers.get("tier1", 0),
        "p2": tiers.get("tier2", 0),
        "p3": tiers.get("tier3", 0),
        "scene_clear_pct": cover.get("valid_pixel_pct"),
        "composite_clear_pct": min(clear) if clear else None,
        "review_lanes": lanes,
    }


COLUMNS = [("corridor", "Corridor"), ("aoi_km2", "AOI km²"), ("drivable_road_density", "Drivable road km/km²"),
           ("osm_highway_ways", "OSM highway ways"),
           ("building_cover_pct", "OSM building cover %"), ("road_post_baseline_kv_pct", "Road with fresh KartaView %"),
           ("candidates", "Candidates"), ("candidates_post_baseline_kv_pct", "Candidates with fresh KartaView %"),
           ("p1", "P1"), ("p2", "P2"), ("p3", "P3"), ("scene_clear_pct", "Usable land px %"),
           ("composite_clear_pct", "Composite clear %"), ("lanes", "Lanes road/area/constr/bldg"),
           ("window", "Baseline to target")]


def markdown(rows: list) -> str:
    lines = ["| " + " | ".join(h for _, h in COLUMNS) + " |", "|" + " --- |" * len(COLUMNS)]
    names = [r["corridor"] for r in rows]
    for r in rows:
        r = dict(r)
        if names.count(r["corridor"]) > 1:  # e.g. single-scene and composite runs of one area
            r["corridor"] += f" ({os.path.basename(r['source']).replace('_summary.json', '')})"
        r["lanes"] = None if not r["review_lanes"] else "/".join(str(r["review_lanes"].get(k, 0)) for k in LANES)
        r["window"] = None if not r["baseline"] else f"{r['baseline']} to {r['target']}"
        if r["kv_complete"] is False:
            for k in ("road_post_baseline_kv_pct", "candidates_post_baseline_kv_pct"):
                if r[k] is not None:
                    r[k] = f"≥{r[k]} (partial fetch)"
        lines.append("| " + " | ".join("n/a" if r[k] is None else str(r[k]).replace("|", "/").replace("\n", " ")
                                       for k, _ in COLUMNS) + " |")
    lines += ["",
              "Fresh = captured after that corridor's own baseline date, so windows differ between rows. "
              "Road share uses a 30 m match to drivable OSM ways. Usable land px % excludes cloud, shadow and "
              "water (so ponds and coastline lower it). OSM building cover % needs --fetch-buildings; where it is low, zero building overlap says "
              "little. Composite clear % is the worst date role, only for composite runs. Candidates are "
              "unverified satellite signals: counts compare review workload, not accuracy or map quality."]
    return "\n".join(lines) + "\n"


def _write(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run_summary(paths, output: str | None = None, json_output: str | None = None) -> int:
    rows = [row(f, d) for f, d in find_summaries(paths)]
    text = markdown(rows)
    if json_output:
        _write(json_output, json.dumps({"schema": "open-map-change/summary@1", "corridors": rows}, indent=1) + "\n")
    if output:
        _write(output, text)
        print(f"[summary] wrote {output}")
    else:
        sys.stdout.write(text)
    return 0
