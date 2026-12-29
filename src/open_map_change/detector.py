"""Multi-temporal spectral change detection of features missing from OpenStreetMap.

Stages
  1. Spectral change: dNDVI (vegetation loss), dNDBI (built-up / paved gain), dBSI (bare-soil /
     earthwork gain) between baseline and target, after robust per-index normalisation
     (median / MAD) so scene-wide brightness or phenology offsets cancel out.
  2. Masking: SCL cloud / shadow / cirrus / nodata / snow + water (SCL 6, NDWI, MNDWI), union
     over both dates and dilated.
  3. Persistence: the change must also be visible in a later pass (when one exists).
  4. OSM road-buffer masking: pixels within road_buffer m of any mapped highway=* are removed,
     so every remaining candidate is something missing from OSM.
  4b. Optional OSM building / construction-site context per candidate (review lane, not a mask).
  5. Connected components, fragmented blobs within merge_radius m merged -> geometry scoring: linear_corridor (unmapped road candidate),
     parcel_edge (thin strip hugging a larger changed parcel) or parcel (clearing / earthwork).
  6. Temporal KartaView fusion -> confidence tier (see kartaview.assign_tier).
"""
from __future__ import annotations

import json
import math
import os
import time

import numpy as np
from affine import Affine
from PIL import Image, ImageDraw, ImageFont
from rasterio.features import shapes as rio_shapes
from rasterio.warp import transform as warp_transform

from . import kartaview as kv
from . import osm
from .morph import (convex_hull, dilate, directional_ridge, edt, erode, label, merge_components, opening,
                    rect_aspect_ratio, skeleton_length_px, zhang_suen)

DEFAULTS = dict(road_buffer=20.0, min_area=1500.0, z_thr=2.5, kv_radius=150.0, water_dilate=2,
                road_water_dilate=1, persist=True, merge_radius=20.0, linear_elong=2.4, linear_max_width=45.0,
                edge_gap_m=30.0, edge_area_ratio=1.5, edge_contact=0.35, edge_surround=0.45, edge_keep_elong=4.0,
                linear_roads=True, existing_roads=False,
                road_min_area=600.0, road_min_skeleton_m=60.0, road_min_elong=2.4, road_max_width=25.0,
                road_max_connect_m=50.0, road_ridge_thr=1.1, road_z_thr=1.8, road_max_target_ndvi=0.45,
                existing_ridge_thr=0.10, existing_max_target_ndvi=0.50, existing_max_connect_m=45.0)

# OSM context thresholds, in percent of candidate area (used only with --fetch-buildings)
BUILDING_OVERLAP_PCT = 30.0
CONSTRUCTION_ZONE_PCT = 50.0

SCL_BAD = {0, 1, 3, 8, 9, 10, 11}


# ----------------------------------------------------------------------------- geo helpers
def to_lonlat(meta, xs, ys):
    t = Affine(*meta["transform"])
    X, Y = t * (np.asarray(xs, float), np.asarray(ys, float))
    lon, lat = warp_transform(meta["crs"], "EPSG:4326", list(np.atleast_1d(X)), list(np.atleast_1d(Y)))
    return np.array(lon), np.array(lat)


def lonlat_to_px(meta, lon, lat):
    X, Y = warp_transform("EPSG:4326", meta["crs"], list(lon), list(lat))
    inv = ~Affine(*meta["transform"])
    cols, rows = inv * (np.array(X), np.array(Y))
    return np.array(cols), np.array(rows)


def pixel_size_m(meta) -> float:
    return float(abs(meta["transform"][0]))


# ----------------------------------------------------------------------------- spectral
def reflectance(dn):
    # Element84 COGs for processing baseline >= 04.00 carry the -0.1 BOA offset; dark-water DNs in
    # the Jakarta POC were far below 1000, so stored values are treated as reflectance*10000.
    return dn.astype(np.float32) / 1e4


def indices(a):
    b, g, r, n, s = [reflectance(a[k]) for k in ["B02", "B03", "B04", "B08", "B11"]]
    e = 1e-6
    return {
        "ndvi": (n - r) / (n + r + e),
        "ndwi": (g - n) / (g + n + e),
        "mndwi": (g - s) / (g + s + e),
        "ndbi": (s - n) / (s + n + e),
        "bsi": ((s + r) - (n + b)) / ((s + r) + (n + b) + e),
        "alb": (b + g + r) / 3.0,
    }


def invalid_mask(a, ix, water_dilate):
    """Return (cloud/shadow/nodata mask, water mask, dilated water mask)."""
    scl = a["SCL"]
    bad = np.isin(scl, list(SCL_BAD)) | (a["B04"] == 0)
    # Sen2Cor SCL class 6 over-flags dark vegetation AND dry urban concrete/asphalt in coastal
    # cities. Require near-zero/positive MNDWI so dry paved roads are not masked as water.
    scl_water = (scl == 6) & (ix["ndvi"] < 0.15) & (ix["mndwi"] > -0.05)
    water = scl_water | (ix["mndwi"] > 0.05) | (ix["ndwi"] > 0.10)
    return bad, water, dilate(water, water_dilate)


def robust_norm(delta, ref):
    v = delta[ref] if ref.any() else delta.ravel()
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med)) * 1.4826 + 1e-6)
    return (delta - med) / mad, med, mad


def change_rule(zz, t):
    veg_loss = zz["ndvi"] < -t
    built = zz["ndbi"] > t
    bare = zz["bsi"] > t
    # Newly paved bright concrete/asphalt roads often raise visible albedo strongly while
    # shifting SWIR less than NIR; include bright paving when albedo z-score is available.
    paving = (zz["alb"] > t) if "alb" in zz else False
    return veg_loss & (built | bare | paving)


# ----------------------------------------------------------------------------- pipeline
def analyse(scenes: dict, osm_elements, params=None):
    """scenes: {'baseline': (arrays, meta), 'target': (...), 'persistence': (...) or None}."""
    P = dict(DEFAULTS)
    P.update(params or {})
    A, ma = scenes["baseline"]
    B, mb = scenes["target"]
    C = scenes["persistence"][0] if scenes.get("persistence") else None
    meta = ma
    px_m = pixel_size_m(meta)
    ia, ib = indices(A), indices(B)

    bad_a, wat_a, watd_a = invalid_mask(A, ia, P["water_dilate"])
    bad_b, wat_b, watd_b = invalid_mask(B, ib, P["water_dilate"])
    cloud_shadow = bad_a | bad_b
    water_any = watd_a | watd_b
    # Target-only water with 1-px dilation preserves coastal/canal roads and land reclamation.
    water_road = dilate(wat_b, P["road_water_dilate"])
    valid = ~(cloud_shadow | water_road)
    ref = erode(valid, 1)

    d = {k: ib[k] - ia[k] for k in ["ndvi", "ndbi", "bsi", "alb"]}
    diff_l2 = np.sqrt(np.mean(
        [(reflectance(B[k]) - reflectance(A[k])) ** 2 for k in ["B02", "B03", "B04", "B08", "B11"]],
        axis=0,
    ))
    z, norm = {}, {}
    for k in d:
        z[k], med, mad = robust_norm(d[k], ref)
        norm[k] = [round(med, 4), round(mad, 4)]
    z_l2, l2_med, l2_mad = robust_norm(diff_l2, ref)
    z["l2"] = z_l2
    d["l2"] = diff_l2
    norm["l2"] = [round(l2_med, 4), round(l2_mad, 4)]

    t = P["z_thr"]
    chg = change_rule(z, t)

    ic = None
    valid_extra = None
    ze = None
    if C is not None:
        ic = indices(C)
        bad_c, wat_c, _ = invalid_mask(C, ic, P["water_dilate"])
        valid_extra = valid & ~(bad_c | dilate(wat_c, P["road_water_dilate"]))
        ref_c = erode(valid_extra, 1)
        ze = {}
        for k in ["ndvi", "ndbi", "bsi", "alb"]:
            ze[k], _, _ = robust_norm(ic[k] - ia[k], ref_c)
        diff_c = np.sqrt(np.mean(
            [(reflectance(C[k]) - reflectance(A[k])) ** 2 for k in ["B02", "B03", "B04", "B08", "B11"]],
            axis=0,
        ))
        ze["l2"], _, _ = robust_norm(diff_c, ref_c)
        # persistence: later pass shows the same change direction (dilated 1 px for co-registration);
        # where the later pass is invalid, do not veto.
        persist = dilate(change_rule(ze, max(t - 0.5, 1.5)), 1) | ~valid_extra
    else:
        persist = np.ones_like(valid)

    lines = osm.rasterize_roads(osm_elements, meta, lonlat_to_px)
    roadbuf = osm.road_buffer_mask(lines, P["road_buffer"], px_m, edt)
    n_roads = len(osm.road_lines(osm_elements))

    raw_rgb = np.abs(B["TCI"].astype(float) - A["TCI"].astype(float)).mean(0)
    masks = {"a_raw": ((raw_rgb > 28) | (np.abs(ib["ndvi"] - ia["ndvi"]) > 0.18)).astype(bool)}
    masks["a2_raw_directional"] = chg
    masks["b_masked"] = opening(chg & valid & (persist if P["persist"] else True), 1)
    full = chg & valid & (persist if P["persist"] else True)
    masks["c_full_change"] = opening(full, 1)
    masks["c_unmapped"] = masks["c_full_change"] & ~roadbuf

    # Linear road-change ridge map (multi-orientation 1D line filter on road-relevant change channels)
    def _pair_ridge(arr_b, arr_c):
        rb = directional_ridge(arr_b, lengths=(5, 7), off=2)
        if arr_c is not None and valid_extra is not None and P["persist"]:
            rc = directional_ridge(arr_c, lengths=(5, 7), off=2)
            return np.where(valid_extra, np.minimum(rb, rc), rb)
        return rb

    ridge_map = np.maximum.reduce([
        _pair_ridge(-z["ndvi"], -ze["ndvi"] if ze is not None else None),
        _pair_ridge(z["bsi"], ze["bsi"] if ze is not None else None),
        _pair_ridge(z["ndbi"], ze["ndbi"] if ze is not None else None),
        _pair_ridge(z["alb"], ze["alb"] if ze is not None else None),
        _pair_ridge(z["l2"], ze["l2"] if ze is not None else None),
    ])
    road_chg_b = np.maximum.reduce([-z["ndvi"], z["bsi"], z["ndbi"], z["alb"], z["l2"]])
    if ze is not None and valid_extra is not None and P["persist"]:
        road_chg_c = np.maximum.reduce([-ze["ndvi"], ze["bsi"], ze["ndbi"], ze["alb"], ze["l2"]])
        pers_rc = dilate(road_chg_c > max(P["road_z_thr"] - 0.3, 1.2), 1) | ~valid_extra
    else:
        pers_rc = np.ones_like(valid)
    masks["c_linear_change"] = (
        (ridge_map > P["road_ridge_thr"])
        & (road_chg_b > P["road_z_thr"])
        & (ib["ndvi"] < P["road_max_target_ndvi"])
        & valid
        & pers_rc
        & ~roadbuf
    )

    # Optional persistent target-image road ridge (for already-existing unmapped roads)
    rb_tgt = directional_ridge(-ib["ndvi"], lengths=(5, 7), off=2)
    if ic is not None and valid_extra is not None and P["persist"]:
        rc_tgt = directional_ridge(-ic["ndvi"], lengths=(5, 7), off=2)
        tgt_ridge_map = np.where(valid_extra, np.minimum(rb_tgt, rc_tgt), rb_tgt)
    else:
        tgt_ridge_map = rb_tgt
    masks["c_existing_road_ridge"] = (
        (tgt_ridge_map > P["existing_ridge_thr"])
        & (ib["ndvi"] < P["existing_max_target_ndvi"])
        & valid
        & ~roadbuf
    )

    return dict(params=P, meta=meta, px_m=px_m, A=A, B=B, C=C, ia=ia, ib=ib, z=z, d=d, norm=norm,
                valid=valid, cloud_shadow=cloud_shadow, water_any=water_any, water_road=water_road,
                lines=lines, roadbuf=roadbuf, n_roads=n_roads, masks=masks,
                ridge_map=ridge_map, tgt_ridge_map=tgt_ridge_map)


# ----------------------------------------------------------------------------- components
def _component_polygon(meta, ys, xs):
    y0, x0 = ys.min(), xs.min()
    sub = np.zeros((ys.max() - y0 + 1, xs.max() - x0 + 1), np.uint8)
    sub[ys - y0, xs - x0] = 1
    tr = Affine(*meta["transform"]) * Affine.translation(int(x0), int(y0))
    polys = []
    for geom, val in rio_shapes(sub, mask=sub.astype(bool), transform=tr):
        if val != 1:
            continue
        rings = []
        for ring in geom["coordinates"]:
            lon, lat = warp_transform(meta["crs"], "EPSG:4326", [c[0] for c in ring], [c[1] for c in ring])
            rings.append([[round(a, 6), round(b, 6)] for a, b in zip(lon, lat)])
        polys.append(rings)
    if not polys:
        return None
    if len(polys) == 1:
        return {"type": "Polygon", "coordinates": polys[0]}
    return {"type": "MultiPolygon", "coordinates": polys}


def _elongation(ys, xs):
    pts = np.stack([xs - xs.mean(), ys - ys.mean()], 1).astype(float)
    cov = np.cov(pts.T) if len(xs) > 2 else np.eye(2)
    ev = np.sort(np.clip(np.linalg.eigvalsh(cov), 1e-6, None))[::-1]
    return float(math.sqrt(ev[0] / ev[1])), rect_aspect_ratio(xs, ys)


def merged_candidate_components(R, mask, min_area):
    """Candidate-sized components with fragments of one physical feature merged.

    Only components that already pass min_area take part, so merging never creates a candidate
    out of sub-threshold noise. A clearly road-like strip (elongation >= edge_keep_elong) is only
    merged with another such strip, so a new road is not swallowed by the parcel next to it.
    """
    P = R["params"]
    comps = [c for c in label(mask) if len(c[0]) * R["px_m"] ** 2 >= min_area]
    road_like = [max(_elongation(ys, xs)) >= P["edge_keep_elong"] for ys, xs in comps]
    merged = merge_components(comps, R["px_m"], P["merge_radius"],
                              can_merge=lambda i, j: road_like[i] == road_like[j])
    return comps, merged


def compute_road_score(elong: float, skel_m: float, width_m: float, dist_to_road_m: float | None,
                       ridge_resp: float = 0.0) -> float:
    """0-100 road-likeness score combining elongation, length, 5-20 m width, baseline connectivity,
    and directional line-ridge contrast."""
    elong_pts = min(30.0, max(0.0, (elong - 1.5) / 3.5) * 30.0)
    skel_pts = min(20.0, max(0.0, skel_m / 200.0) * 20.0)
    if 5.0 <= width_m <= 20.0:
        width_pts = 20.0
    elif width_m < 5.0:
        width_pts = max(0.0, 20.0 * (width_m / 5.0))
    else:
        width_pts = max(0.0, 20.0 * (1.0 - (width_m - 20.0) / 25.0))
    if dist_to_road_m is None:
        connect_pts = 0.0
    elif dist_to_road_m <= 35.0:
        connect_pts = 20.0
    else:
        connect_pts = max(0.0, 20.0 * (1.0 - (dist_to_road_m - 35.0) / 45.0))
    ridge_pts = min(10.0, max(0.0, ridge_resp) * 5.0)
    return round(elong_pts + skel_pts + width_pts + connect_pts + ridge_pts, 1)


def _build_candidate(R, ys, xs, members, parts, road_dist, linear: bool, detection_mode: str,
                     ridge_arr=None) -> dict:
    P = R["params"]
    meta = R["meta"]
    px_m = R["px_m"]
    px_area = px_m * px_m
    area = len(ys) * px_area
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    sub = np.zeros((y1 - y0 + 3, x1 - x0 + 3), bool)
    sub[ys - y0 + 1, xs - x0 + 1] = True
    skel_m = skeleton_length_px(zhang_suen(sub)) * px_m
    pca_elong, rect_aspect = _elongation(ys, xs)
    width_m = area / max(skel_m, px_m)
    hull = convex_hull(xs, ys)
    hull_area = 0.0
    if len(hull) >= 3:
        hull_area = 0.5 * abs(np.dot(hull[:, 0], np.roll(hull[:, 1], 1)) - np.dot(hull[:, 1], np.roll(hull[:, 0], 1)))
    solidity = float(min(1.0, len(ys) / hull_area)) if hull_area > 0 else 1.0
    cx, cy = xs.mean() + 0.5, ys.mean() + 0.5
    if len(members) > 1:
        k = int(np.argmin((xs + 0.5 - cx) ** 2 + (ys + 0.5 - cy) ** 2))
        cx, cy = xs[k] + 0.5, ys[k] + 0.5
    lon, lat = to_lonlat(meta, [cx], [cy])
    dz = {k: float(np.mean(R["z"][k][ys, xs])) for k in ("ndvi", "ndbi", "bsi")}
    dd = {k: float(np.mean(R["d"][k][ys, xs])) for k in ("ndvi", "ndbi", "bsi")}
    strength = float(np.mean(-R["z"]["ndvi"][ys, xs] + np.maximum(R["z"]["ndbi"][ys, xs], R["z"]["bsi"][ys, xs])))
    near_road_m = float(road_dist[ys, xs].min()) if road_dist is not None else None
    r_arr = ridge_arr if ridge_arr is not None else R.get("ridge_map")
    ridge_resp = float(np.mean(r_arr[ys, xs])) if r_arr is not None else 0.0
    road_score = compute_road_score(max(pca_elong, rect_aspect), skel_m, width_m, near_road_m, ridge_resp)
    connected = (near_road_m is not None) and (near_road_m <= P.get("road_max_connect_m", 50.0))
    return dict(
        pixels=int(len(ys)), area_m2=float(area), merged_component_count=len(members),
        centroid_lon=round(float(lon[0]), 6), centroid_lat=round(float(lat[0]), 6),
        bbox_px=[int(x0), int(y0), int(x1), int(y1)],
        skeleton_m=round(skel_m, 1), mean_width_m=round(width_m, 1), pca_elongation=round(pca_elong, 2),
        elongation=round(pca_elong, 2), rect_aspect=round(rect_aspect, 2), solidity=round(solidity, 2),
        linear=bool(linear), shape_class="linear_corridor" if linear else "parcel",
        detection_mode=detection_mode,
        road_score=road_score,
        ridge_response=round(ridge_resp, 2),
        connected_to_baseline_road=bool(connected),
        d_ndvi=round(dd["ndvi"], 3), d_ndbi=round(dd["ndbi"], 3), d_bsi=round(dd["bsi"], 3),
        z_ndvi=round(dz["ndvi"], 2), z_ndbi=round(dz["ndbi"], 2), z_bsi=round(dz["bsi"], 2),
        strength=round(strength, 2),
        dist_to_mapped_road_m=round(near_road_m, 1) if near_road_m is not None else None,
        _ys=ys, _xs=xs,
    )


def describe_linear_road_components(R, mask, detection_mode: str, min_area: float, min_skeleton_m: float,
                                    min_elong: float, max_width: float, max_connect_m: float | None,
                                    ridge_arr=None) -> list[dict]:
    """Extract thin, road-shaped components connected to existing baseline roads."""
    px_m = R["px_m"]
    px_area = px_m * px_m
    road_dist = edt(R["lines"]) * px_m if R["lines"].any() else None
    out = []
    for ys, xs in label(mask):
        if len(ys) * px_area < min_area:
            continue
        if max_connect_m is not None and road_dist is not None:
            if float(road_dist[ys, xs].min()) > max_connect_m:
                continue
        pca_elong, rect_aspect = _elongation(ys, xs)
        if max(pca_elong, rect_aspect) < min_elong:
            continue
        c = _build_candidate(R, ys, xs, [0], [(ys, xs)], road_dist, linear=True,
                             detection_mode=detection_mode, ridge_arr=ridge_arr)
        if c["skeleton_m"] < min_skeleton_m or c["mean_width_m"] > max_width:
            continue
        c["edge_contact_frac"] = 0.0
        c["surround_change_frac"] = None
        c["edge_neighbour"] = None
        c["_edge_neighbour_idx"] = None
        out.append(c)
    return out


def describe_components(R, mask, min_area):
    P = R["params"]
    meta = R["meta"]
    px_m = R["px_m"]
    px_area = px_m * px_m
    road_dist = edt(R["lines"]) * px_m if R["lines"].any() else None
    out = []
    parts, merged = merged_candidate_components(R, mask, min_area)
    R["components_before_merge"] = len(parts)
    for ys, xs, members in merged:
        c = _build_candidate(R, ys, xs, members, parts, road_dist, linear=False, detection_mode="change_blob")
        pca_elong, rect_aspect = c["pca_elongation"], c["rect_aspect"]
        linear = (max(pca_elong, rect_aspect) >= P["linear_elong"]) and c["mean_width_m"] <= P["linear_max_width"]
        if len(members) > 1:
            def part_linear(k):
                pys, pxs = parts[k]
                return max(_elongation(pys, pxs)) >= P["linear_elong"]
            linear = linear and (max(pca_elong, rect_aspect) >= P["edge_keep_elong"]
                                 or any(part_linear(k) for k in members))
        c["linear"] = bool(linear)
        c["shape_class"] = "linear_corridor" if linear else "parcel"
        out.append(c)
    return out


def classify_parcel_edges(cands, shape, px_m, params=None, R=None):
    """Re-label linear strips that belong to a larger changed parcel as parcel_edge.

    A thin elongated strip along the boundary of a bigger clearing is usually the rim of that
    parcel (late earthwork, a verge) rather than a distinct unmapped road. Two context cues:
      1. adjacency: a neighbouring *candidate* component >= edge_area_ratio x larger occupies
         >= edge_contact of the ring within edge_gap_m around the strip;
      2. surroundings: the ring around the strip (outside mapped-road buffers, valid pixels)
         shows the same directional change (vegetation loss + built-up/bare gain) even if it
         stayed below the detection threshold, i.e. the strip sits inside a changing parcel.
    Strips with elongation >= edge_keep_elong (clearly road-like, e.g. the ~250 m PIK 2 corridor)
    are never demoted.
    """
    P = dict(DEFAULTS)
    P.update(params or {})
    gap_px = max(1, int(round(P["edge_gap_m"] / px_m)))
    lab = np.zeros(shape, np.int32)
    for i, c in enumerate(cands, 1):
        lab[c["_ys"], c["_xs"]] = i
    for i, c in enumerate(cands, 1):
        c["edge_contact_frac"] = 0.0
        c["surround_change_frac"] = None
        c["edge_neighbour"] = None
        c["_edge_neighbour_idx"] = None
        if not c["linear"]:
            continue
        m = lab == i
        ring_all = dilate(m, gap_px) & ~dilate(m, 1)
        ring = ring_all & (lab != i) & (lab != 0)
        n_ring = int(ring.sum())
        best = None
        if n_ring:
            ids, counts = np.unique(lab[ring], return_counts=True)
            for j, cnt in zip(ids, counts):
                nb = cands[j - 1]
                if nb["area_m2"] >= P["edge_area_ratio"] * c["area_m2"]:
                    frac = cnt / n_ring
                    if best is None or frac > best[0]:
                        best = (frac, int(j))
        if best:
            c["edge_contact_frac"] = round(float(best[0]), 2)
            c["_edge_neighbour_idx"] = best[1]
        surround = None
        if R is not None:
            ctx = ring_all & ~R["roadbuf"] & R["valid"]
            if ctx.sum() >= 8:
                zn = R["z"]["ndvi"][ctx]
                zb = np.maximum(R["z"]["ndbi"][ctx], R["z"]["bsi"][ctx])
                surround = float(((zn < -1.5) & (zb > 1.5)).mean())
                c["surround_change_frac"] = round(surround, 2)
        elong = max(c["pca_elongation"], c["rect_aspect"])
        if elong >= P["edge_keep_elong"]:
            continue
        if (best and best[0] >= P["edge_contact"]) or (surround is not None and surround >= P["edge_surround"]):
            c["shape_class"] = "parcel_edge"
            c["linear"] = False
    return cands


def fuse_kv(R, cand, photos, baseline_date):
    P = R["params"]
    ys, xs = cand["_ys"], cand["_xs"]
    hits = []
    for p, c, r in zip(photos, R.get("kv_cols", []), R.get("kv_rows", [])):
        dm = float(np.sqrt((xs + 0.5 - c) ** 2 + (ys + 0.5 - r) ** 2).min() * R["px_m"])
        if dm <= P["kv_radius"]:
            hits.append({"id": p.get("id"), "date": kv.shot_day(p), "dist_m": round(dm, 1),
                         "projection": p.get("projection"), "lat": p.get("lat"), "lng": p.get("lng"),
                         "thumb": p.get("fileurlLTh"), "sequence_id": p.get("sequenceId"),
                         "sequence_index": p.get("sequenceIndex")})
    hits.sort(key=lambda h: h["dist_m"])
    cls = kv.classify_hits(hits, baseline_date)
    for h in cls["post_baseline_hits"]:
        h["temporal"] = "post_baseline"
    for h in cls["stale_hits"]:
        h["temporal"] = "stale_pre_baseline"
    cand["kv_status"] = cls["kv_status"]
    cand["kartaview_within_radius"] = len(hits)
    cand["kartaview_post_baseline"] = len(cls["post_baseline_hits"])
    cand["kartaview_stale"] = len(cls["stale_hits"])
    cand["kartaview_hits"] = (cls["post_baseline_hits"] + cls["stale_hits"])[:5]
    tier, lbl = kv.assign_tier(cls["kv_status"], cand["shape_class"])
    cand["tier"], cand["tier_label"] = tier, lbl
    lin = 1.0 + min(cand["elongation"], 6.0) / 3.0 if cand["shape_class"] == "linear_corridor" else 1.0
    kvb = 1.0 + min(len(cls["post_baseline_hits"]), 5) * 0.15
    cand["score"] = round(math.log10(cand["area_m2"]) * max(cand["strength"], 0.1) * lin * kvb
                          * (1.3 if tier == 1 else 1.0), 2)



PRIORITY_RULE = "max_pct_skeleton_or_low_strength"


def percentile_ranks(values) -> np.ndarray:
    """Percentile rank in [0, 1] within this candidate set; ties get their average rank."""
    v = np.asarray(values, dtype=float)
    n = len(v)
    if n <= 1:
        return np.zeros(n)
    order = np.argsort(v, kind="stable")
    ranks = np.empty(n)
    sv = v[order]
    i = 0
    while i < n:
        j = i
        while j + 1 < n and sv[j + 1] == sv[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0
        i = j + 1
    return ranks / (n - 1)


def assign_priority_scores(cands: list[dict]) -> None:
    """Review-queue priority (v0.6): the higher of two within-run percentile ranks.

    - skeleton length: long candidates are more likely to cover a road segment;
    - low change strength: later-mapped roads are often faint, persistent linear traces, while the
      strongest spectral changes tend to be parcel clearing and earthworks.

    Taking the max lets a candidate rise if it is extreme on either cue. Chosen on the dev corridors
    only (see docs/RANKING.md). `road_score` (v0.5 road-likeness) is kept as a separate field.
    Percentiles are relative to the candidates of one run, so scores are comparable within a run,
    not across runs.
    """
    if not cands:
        return
    skel = percentile_ranks([float(c.get("skeleton_m") or 0.0) for c in cands])
    low = percentile_ranks([-float(c.get("strength") or 0.0) for c in cands])
    for i, c in enumerate(cands):
        c["priority_score"] = round(float(max(skel[i], low[i])), 4)
        c["priority_rule"] = PRIORITY_RULE
    order = sorted(range(len(cands)), key=lambda i: (-cands[i]["priority_score"],
                                                     -float(cands[i].get("road_score") or 0.0),
                                                     -float(cands[i].get("score") or 0.0), i))
    for rank, i in enumerate(order, 1):
        cands[i]["priority_rank"] = rank


def detect(scenes, osm_elements, kv_photos, baseline_date, params=None, name="aoi",
           kv_probe=None, kv_failed_tiles=None):
    R = analyse(scenes, osm_elements, params)
    P = R["params"]
    photos = list(kv_photos or [])
    cands = describe_components(R, R["masks"]["c_unmapped"], P["min_area"])
    classify_parcel_edges(cands, R["masks"]["c_unmapped"].shape, R["px_m"], P, R=R)
    occupied = np.zeros(R["masks"]["c_unmapped"].shape, bool)
    for c in cands:
        occupied[c["_ys"], c["_xs"]] = True
    if P.get("linear_roads", True):
        lin_mask = R["masks"]["c_linear_change"] & ~dilate(occupied, 1)
        lin_cands = describe_linear_road_components(
            R, lin_mask, "linear_change",
            min_area=P["road_min_area"], min_skeleton_m=P["road_min_skeleton_m"],
            min_elong=P["road_min_elong"], max_width=P["road_max_width"],
            max_connect_m=P["road_max_connect_m"], ridge_arr=R["ridge_map"],
        )
        for c in lin_cands:
            occupied[c["_ys"], c["_xs"]] = True
        cands.extend(lin_cands)
    if P.get("existing_roads", False):
        ex_mask = R["masks"]["c_existing_road_ridge"] & ~dilate(occupied, 1)
        ex_cands = describe_linear_road_components(
            R, ex_mask, "linear_road_ridge",
            min_area=P["road_min_area"], min_skeleton_m=P["road_min_skeleton_m"],
            min_elong=max(P["road_min_elong"], 2.5), max_width=min(P["road_max_width"], 24.0),
            max_connect_m=P["existing_max_connect_m"], ridge_arr=R["tgt_ridge_map"],
        )
        cands.extend(ex_cands)
    if kv_probe:
        # Early date cutoff can skip old imagery; look once around candidates that have none nearby.
        seen = {str(p.get("id")) for p in photos}
        for c in cands:
            if any(kv.haversine_m(c["centroid_lat"], c["centroid_lon"], float(p["lat"]), float(p["lng"]))
                   <= P["kv_radius"] for p in photos):
                continue
            radius = P["kv_radius"] + max(c.get("skeleton_m", 0) / 2, math.sqrt(c["area_m2"]))
            try:
                for p in kv_probe(c["centroid_lat"], c["centroid_lon"], radius):
                    if str(p.get("id")) not in seen and p.get("lat") and p.get("lng"):
                        seen.add(str(p.get("id")))
                        photos.append(p)
            except Exception as e:
                c["_kv_probe_failed"] = str(e)
    if photos:
        R["kv_cols"], R["kv_rows"] = lonlat_to_px(R["meta"], [float(p["lng"]) for p in photos],
                                                  [float(p["lat"]) for p in photos])
    else:
        R["kv_cols"], R["kv_rows"] = np.array([]), np.array([])
    for c in cands:
        fuse_kv(R, c, photos, baseline_date)
        # "none" only means "no imagery" when the tiles around the candidate were actually fetched.
        near_gap = any(kv.haversine_m(c["centroid_lat"], c["centroid_lon"], la, lo) <= 500 + P["kv_radius"]
                       for la, lo in (kv_failed_tiles or []))
        c["kv_coverage"] = "partial" if near_gap or c.pop("_kv_probe_failed", None) else "complete"

    assign_priority_scores(cands)
    cands.sort(key=lambda c: (c["tier"], -c["score"]))
    prefix = "".join(ch for ch in name.upper() if ch.isalnum()) or "AOI"
    for i, c in enumerate(cands, 1):
        c["rank"] = i
        c["id"] = f"{prefix}-{i:02d}"
    ids = {id(c): c["id"] for c in cands}
    for c in cands:
        j = c.pop("_edge_neighbour_idx", None)
        c["edge_neighbour"] = cands[j - 1]["id"] if j else None
    R["kv_total"] = len(photos)
    return R, cands


REVIEW_QUEUE = {
    1: ("P1", "Review first: confirm the change on post-baseline street-level imagery, then conflate into the base map"),
    2: ("P2", "Review next: linear unmapped-road candidate without fresh street-level imagery; request a street-level capture or check high-res imagery"),
    3: ("P3", "Watch / batch review: parcel clearing, earthwork or parcel-edge strip; re-check on the next pass"),
}


def add_osm_context(R, cands, elements, building_pct: float = BUILDING_OVERLAP_PCT) -> dict:
    """Annotate candidates with OSM building / construction-site overlap and pick a review lane.

    Context never removes a candidate or changes its tier. OSM is read as it is today, so a mapped
    building can be newer than the baseline (already-mapped churn) or already demolished (stale map).
    """
    polys = osm.context_polygons(elements)
    cov_b = osm.rasterize_coverage(polys["building"], R["meta"], lonlat_to_px)
    cov_c = osm.rasterize_coverage(polys["construction"], R["meta"], lonlat_to_px)
    for c in cands:
        b = round(100.0 * float(cov_b[c["_ys"], c["_xs"]].mean()), 1)
        z = round(100.0 * float(cov_c[c["_ys"], c["_xs"]].mean()), 1)
        c["osm_building_overlap_pct"] = b
        c["osm_construction_overlap_pct"] = z
        c["in_osm_construction_zone"] = z >= CONSTRUCTION_ZONE_PCT
        if b >= building_pct:
            c["review_lane"] = "mapped_building_churn"
        elif c["shape_class"] == "linear_corridor":
            # a construction site with no roads in it is exactly where new estate roads appear
            c["review_lane"] = "road_candidate"
        elif c["in_osm_construction_zone"]:
            c["review_lane"] = "mapped_construction_churn"
        else:
            c["review_lane"] = "unmapped_area_change"
    return {"status": "ok", "building_polygons": len(polys["building"]),
            "construction_polygons": len(polys["construction"]), "skipped_features": polys["skipped"],
            "aoi_building_cover_pct": round(100.0 * float(cov_b.mean()), 2),
            "aoi_construction_cover_pct": round(100.0 * float(cov_c.mean()), 2),
            "building_overlap_threshold_pct": building_pct, "construction_zone_threshold_pct": CONSTRUCTION_ZONE_PCT}


def _lane_action(c, action):
    lane = c.get("review_lane")
    if lane == "road_candidate":
        if c.get("in_osm_construction_zone"):
            return ("Road candidate inside a mapped OSM construction zone (the site is mapped, this road is not). "
                    + action)
        return "Road candidate. " + action
    if lane == "mapped_building_churn":
        return (f"Check existing OSM buildings: {c['osm_building_overlap_pct']:.0f}% of this change lies on mapped "
                "footprints. Confirm they are still right before adding anything; do not treat it as a new road")
    if lane == "mapped_construction_churn":
        return ("Batch review: change inside a mapped OSM construction zone. Check whether the site is finished "
                "and now needs buildings, roads or a new landuse")
    return action


def add_review_fields(c, dates):
    """MapOps-style review-queue fields derived from tier, shape and street-level freshness."""
    pr, action = REVIEW_QUEUE[c["tier"]]
    if c["shape_class"] == "parcel_edge" and c["tier"] == 3:
        action = "Watch / batch review: edge strip of a changed parcel, unlikely to be a distinct road"
    action = _lane_action(c, action)
    if c["kv_status"] == "stale_kv_only":
        action += "; nearby KartaView imagery predates the baseline, so schedule a fresh capture"
    c["review_priority"] = pr
    c["review_action"] = action
    c["street_level_freshness"] = {
        "post_baseline": "fresh_post_baseline_capture",
        "stale_kv_only": "stale_pre_baseline_only",
        "none": "no_kartaview_within_radius",
    }[c["kv_status"]]
    c["change_window"] = {"after": dates.get("baseline"), "by": dates.get("target"),
                          "confirmed_by": dates.get("persistence")}
    c["osm_status"] = "absent_from_osm_roads"
    return c


def strip_private(c):
    return {k: v for k, v in c.items() if not k.startswith("_")}


# ----------------------------------------------------------------------------- ablation
def ablation(R, min_area=1000.0):
    """Component counts per stage, to quantify false-positive reduction."""
    stages = ["a_raw", "a2_raw_directional", "b_masked", "c_unmapped"]
    res = {}
    bad = R["water_any"] | R["cloud_shadow"]
    for s in stages:
        m = R["masks"][s]
        comps = [c for c in label(m) if len(c[0]) * R["px_m"] ** 2 >= min_area]
        on_bad = sum(1 for ys, xs in comps if bad[ys, xs].mean() > 0.5)
        on_road = sum(1 for ys, xs in comps if R["roadbuf"][ys, xs].mean() > 0.5)
        res[s] = {"components": len(comps), "flagged_px": int(m.sum()),
                  "components_on_water_or_cloud": on_bad, "components_mostly_on_mapped_roads": on_road}
    base = res["a_raw"]["components"] or 1
    for s in stages:
        res[s]["component_reduction_vs_raw_pct"] = round(100 * (1 - res[s]["components"] / base), 1)
    return res


# ----------------------------------------------------------------------------- outputs
def to_geojson(R, cands, name):
    feats = []
    for c in cands:
        geom = _component_polygon(R["meta"], c["_ys"], c["_xs"])
        props = strip_private(c) | {"aoi": name}
        feats.append({"type": "Feature", "id": c["id"], "geometry": geom, "properties": props})
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [c["centroid_lon"], c["centroid_lat"]]},
                      "properties": {"id": c["id"], "role": "centroid", "tier": c["tier"], "aoi": name}})
    return {"type": "FeatureCollection", "features": feats}


def _font(size, bold=False):
    try:
        return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans%s.ttf" % ("-Bold" if bold else ""), size)
    except Exception:
        return ImageFont.load_default()


def _rgb(a):
    t = a["TCI"].astype(np.float32)
    return np.clip(t.transpose(1, 2, 0), 0, 255).astype(np.uint8)


TIER_COLOR = {1: (255, 60, 60), 2: (255, 170, 0), 3: (80, 160, 255)}


def diagnostic_png(R, cands, name, dates, path, scale=2):
    A, B = R["A"], R["B"]
    H, W = A["B04"].shape
    panels = []
    base = Image.fromarray(_rgb(A)).resize((W * scale, H * scale), Image.NEAREST)
    tgt = Image.fromarray(_rgb(B)).resize((W * scale, H * scale), Image.NEAREST)
    panels.append((base, f"Baseline {dates['baseline']}"))
    panels.append((tgt, f"Target {dates['target']}"))

    ov = np.array(Image.fromarray(_rgb(B)).resize((W * scale, H * scale), Image.NEAREST)).copy()
    big = lambda m: np.array(Image.fromarray((m * 255).astype(np.uint8)).resize((W * scale, H * scale), Image.NEAREST)) > 0
    water = big(R["water_any"])
    ov[water] = (0.5 * ov[water] + 0.5 * np.array([0, 80, 200])).astype(np.uint8)
    roads = big(dilate(R["lines"], 0))
    ov[roads] = [255, 0, 255]
    unm = big(R["masks"]["c_unmapped"])
    ov[unm] = (0.35 * ov[unm] + 0.65 * np.array([255, 255, 0])).astype(np.uint8)
    ovp = Image.fromarray(ov)
    dr = ImageDraw.Draw(ovp)
    f = _font(13, True)
    for c in cands:
        x0, y0, x1, y1 = c["bbox_px"]
        col = TIER_COLOR[c["tier"]]
        dr.rectangle([x0 * scale - 2, y0 * scale - 2, (x1 + 1) * scale + 2, (y1 + 1) * scale + 2], outline=col, width=2)
        dr.text((x0 * scale, max(0, y0 * scale - 16)), f"{c['id']} T{c['tier']}", fill=col, font=f,
                stroke_width=2, stroke_fill=(0, 0, 0))
    panels.append((ovp, "OSM roads (magenta) + unmapped change (yellow); water masked (blue)"))

    pad, top = 8, 26
    Wp = W * scale
    canvas = Image.new("RGB", (3 * Wp + 4 * pad, H * scale + top + 2 * pad + 22), (20, 20, 20))
    d = ImageDraw.Draw(canvas)
    ft = _font(15, True)
    for i, (im, title) in enumerate(panels):
        x = pad + i * (Wp + pad)
        canvas.paste(im, (x, top + pad))
        d.text((x, 6), title, fill=(255, 255, 255), font=ft)
    legend = (f"{name}: {len(cands)} unmapped candidates | Tier1 red, Tier2 orange, Tier3 blue | "
              f"road buffer {R['params']['road_buffer']:.0f} m | Sentinel-2 L2A, OSM, KartaView")
    d.text((pad, H * scale + top + pad + 3), legend, fill=(220, 220, 220), font=_font(13))
    canvas.save(path)
    return path


def write_outputs(R, cands, name, out_dir, dates, scenes_info, extra_summary=None):
    os.makedirs(out_dir, exist_ok=True)
    gj = to_geojson(R, cands, name)
    with open(os.path.join(out_dir, f"{name}_candidates.geojson"), "w") as fh:
        json.dump(gj, fh, indent=1)
    summary = {
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "name": name,
        "params": R["params"],
        "scenes": scenes_info,
        "dates": dates,
        "osm_highway_ways": R["n_roads"],
        "kartaview_photos_total": R.get("kv_total", 0),
        "normalisation_median_mad": R["norm"],
        "counts": {
            "candidates": len(cands),
            "tiers": {f"tier{t}": sum(c["tier"] == t for c in cands) for t in (1, 2, 3)},
            "shape_classes": {s: sum(c["shape_class"] == s for c in cands)
                              for s in ("linear_corridor", "parcel_edge", "parcel")},
            "detection_modes": {m: sum(c.get("detection_mode") == m for c in cands)
                                for m in ("change_blob", "linear_change", "linear_road_ridge")},
            "kv_status": {s: sum(c["kv_status"] == s for c in cands) for s in ("post_baseline", "stale_kv_only", "none")},
        },
        "merge": {"radius_m": R["params"]["merge_radius"], "components_before": R.get("components_before_merge", len(cands)),
                  "candidates_after": len(cands),
                  "merged_candidates": sum(c.get("merged_component_count", 1) > 1 for c in cands)},
        "ablation": ablation(R),
        "candidates": [strip_private(c) for c in cands],
    }
    if extra_summary:
        summary.update(extra_summary)
    with open(os.path.join(out_dir, f"{name}_summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    diagnostic_png(R, cands, name, dates, os.path.join(out_dir, f"{name}_diagnostic.png"))
    return summary
