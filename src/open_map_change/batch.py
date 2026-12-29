"""Run several corridors from one config file and summarise them together."""
from __future__ import annotations

import json
import os
import time

from . import report

# config key -> `run` command-line flag
OPTIONS = {"baseline_year": "--baseline-year", "target_year": "--target-year", "months": "--months",
           "baseline_scene": "--baseline-scene", "target_scene": "--target-scene",
           "persistence_scene": "--persistence-scene", "road_buffer": "--road-buffer", "min_area": "--min-area",
           "z_thr": "--z-thr", "merge_radius_m": "--merge-radius-m",
           "composite_scenes": "--composite-scenes", "composite_window_days": "--composite-window-days", "kv_radius": "--kv-radius", "kv_workers": "--kv-workers",
           "kv_budget": "--kv-budget", "building_overlap_pct": "--building-overlap-pct"}
FLAGS = {"no_persist": "--no-persist", "no_kartaview": "--no-kartaview", "refresh": "--refresh",
         "fetch_buildings": "--fetch-buildings",
         "allow_empty_osm": "--allow-empty-osm"}


def safe_name(name) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(name))


def load_config(path: str) -> list:
    """Read a JSON or YAML config and return one merged dict per corridor. Fails before any run."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if path.lower().endswith((".yml", ".yaml")):
        try:
            import yaml
        except ImportError as e:
            raise ValueError("YAML configs need PyYAML (pip install pyyaml), or use JSON") from e
        try:
            cfg = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ValueError(f"{path}: {e}") from e
    else:
        cfg = json.loads(text)
    if not isinstance(cfg, dict) or not isinstance(cfg.get("corridors"), list) or not cfg["corridors"]:
        raise ValueError(f"{path}: expected a non-empty 'corridors' list")
    out, seen = [], set()
    for i, corridor in enumerate(cfg["corridors"]):
        merged = {**(cfg.get("defaults") or {}), **corridor}
        unknown = sorted(set(merged) - {"name", "bbox"} - set(OPTIONS) - set(FLAGS))
        if unknown:
            raise ValueError(f"{path}: corridor {i + 1} has unknown keys {unknown}")
        if not merged.get("name") or not merged.get("bbox"):
            raise ValueError(f"{path}: corridor {i + 1} needs 'name' and 'bbox'")
        if safe_name(merged["name"]) in seen:
            raise ValueError(f"{path}: duplicate corridor name {merged['name']!r}")
        seen.add(safe_name(merged["name"]))
        out.append(merged)
    return out


def to_argv(c: dict, out_dir: str) -> list:
    bbox = c["bbox"] if isinstance(c["bbox"], str) else ",".join(str(v) for v in c["bbox"])
    # "--flag=value" keeps negative coordinates from being read as options.
    argv = ["run", f"--name={c['name']}", f"--bbox={bbox}", f"--out-dir={os.path.join(out_dir, safe_name(c['name']))}",
            f"--cache-dir={os.path.join(out_dir, 'cache', safe_name(c['name']))}"]
    argv += [f"{flag}={c[k]}" for k, flag in OPTIONS.items() if c.get(k) is not None]
    argv += [flag for k, flag in FLAGS.items() if c.get(k)]
    return argv


def markdown(rows: list) -> str:
    head = ["corridor", "status", "candidates", "P1", "P2", "P3", "KartaView", "seconds"]
    lines = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    for r in rows:
        status = r["status"] if r["status"] == "ok" else f"failed: {r['error']}"
        cells = [r["name"], status] + [r.get(k, "-") for k in ("candidates", "p1", "p2", "p3", "kartaview", "seconds")]
        lines.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
    return "\n".join(lines) + "\n"


def run_batch(config: str, out_dir: str, runner, log=print) -> int:
    """`runner(argv)` runs one corridor. One failure does not stop the others. Returns 0 or 1."""
    corridors = load_config(config)
    os.makedirs(out_dir, exist_ok=True)
    rows, geojsons = [], []
    for c in corridors:
        name, t0 = safe_name(c["name"]), time.time()
        log(f"[batch] {name}")
        try:
            code = runner(to_argv(c, out_dir))
            if code:
                raise RuntimeError(f"run exited with code {code}")
            folder = os.path.join(out_dir, name)
            with open(os.path.join(folder, f"{name}_summary.json"), encoding="utf-8") as fh:
                s = json.load(fh)
            tiers = s["counts"]["tiers"]
            fetch = s.get("kartaview_fetch") or {}
            rows.append({"name": name, "status": "ok", "candidates": s["counts"]["candidates"],
                         "p1": tiers["tier1"], "p2": tiers["tier2"], "p3": tiers["tier3"],
                         "kartaview": "skipped" if not fetch else "complete" if fetch.get("complete") else "PARTIAL",
                         "seconds": round(time.time() - t0, 1)})
            geojsons.append(os.path.join(folder, f"{name}_candidates.geojson"))
        except (Exception, SystemExit) as e:
            rows.append({"name": name, "status": "failed", "error": str(e)[:200],
                         "seconds": round(time.time() - t0, 1)})
            log(f"[batch] {name} failed: {e}")
    with open(os.path.join(out_dir, "batch_summary.json"), "w", encoding="utf-8") as fh:
        json.dump({"config": os.path.basename(config), "corridors": rows}, fh, indent=1)
    table = markdown(rows)
    with open(os.path.join(out_dir, "batch_summary.md"), "w", encoding="utf-8") as fh:
        fh.write(table)
    if geojsons:
        report.report(geojsons, os.path.join(out_dir, "triage_map.html"), "Batch triage")
    log(table)
    return 0 if all(r["status"] == "ok" for r in rows) else 1
