"""Pure-numpy morphology / geometry helpers (no scipy dependency)."""
from __future__ import annotations

import numpy as np

NB8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def shift(a, dy, dx, fill=False):
    out = np.full_like(a, fill)
    H, W = a.shape
    ys0, ys1 = max(0, dy), H + min(0, dy)
    xs0, xs1 = max(0, dx), W + min(0, dx)
    out[ys0:ys1, xs0:xs1] = a[ys0 - dy:ys1 - dy, xs0 - dx:xs1 - dx]
    return out


def dilate(m, it=1):
    m = m.astype(bool)
    for _ in range(it):
        m = m | np.logical_or.reduce([shift(m, dy, dx) for dy, dx in NB8])
    return m


def erode(m, it=1):
    m = m.astype(bool)
    for _ in range(it):
        m = m & np.logical_and.reduce([shift(m, dy, dx, True) for dy, dx in NB8])
    return m


def opening(m, it=1):
    return dilate(erode(m, it), it)


def edt(mask):
    """Chamfer distance (pixels) to the nearest True pixel."""
    INF = 1e6
    d = np.where(mask, 0.0, INF).astype(np.float64)
    H, W = d.shape
    for y in range(H):
        for x in range(W):
            v = d[y, x]
            if y > 0:
                v = min(v, d[y - 1, x] + 1)
                if x > 0:
                    v = min(v, d[y - 1, x - 1] + 1.414)
                if x < W - 1:
                    v = min(v, d[y - 1, x + 1] + 1.414)
            if x > 0:
                v = min(v, d[y, x - 1] + 1)
            d[y, x] = v
    for y in range(H - 1, -1, -1):
        for x in range(W - 1, -1, -1):
            v = d[y, x]
            if y < H - 1:
                v = min(v, d[y + 1, x] + 1)
                if x > 0:
                    v = min(v, d[y + 1, x - 1] + 1.414)
                if x < W - 1:
                    v = min(v, d[y + 1, x + 1] + 1.414)
            if x < W - 1:
                v = min(v, d[y, x + 1] + 1)
            d[y, x] = v
    return d


def label(m):
    """8-connected components -> list of (ys, xs) arrays."""
    H, W = m.shape
    seen = np.zeros((H, W), bool)
    comps = []
    ys, xs = np.nonzero(m)
    for y0, x0 in zip(ys, xs):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]
        seen[y0, x0] = True
        pts = []
        while stack:
            y, x = stack.pop()
            pts.append((y, x))
            for dy, dx in NB8:
                yy, xx = y + dy, x + dx
                if 0 <= yy < H and 0 <= xx < W and m[yy, xx] and not seen[yy, xx]:
                    seen[yy, xx] = True
                    stack.append((yy, xx))
        p = np.array(pts)
        comps.append((p[:, 0], p[:, 1]))
    return comps


def zhang_suen(img):
    """Morphological thinning -> skeleton."""
    img = np.pad(img.copy().astype(np.uint8), 1)
    changed = True
    while changed:
        changed = False
        for step in (0, 1):
            P = [shift(img, -1, 0), shift(img, -1, 1), shift(img, 0, 1), shift(img, 1, 1),
                 shift(img, 1, 0), shift(img, 1, -1), shift(img, 0, -1), shift(img, -1, -1)]
            B = sum(p.astype(int) for p in P)
            seq = P + [P[0]]
            A = sum(((seq[i] == 0) & (seq[i + 1] == 1)).astype(int) for i in range(8))
            if step == 0:
                c = (P[0] * P[2] * P[4] == 0) & (P[2] * P[4] * P[6] == 0)
            else:
                c = (P[0] * P[2] * P[6] == 0) & (P[0] * P[4] * P[6] == 0)
            rm = (img == 1) & (B >= 2) & (B <= 6) & (A == 1) & c
            if rm.any():
                img[rm] = 0
                changed = True
    return img[1:-1, 1:-1].astype(bool)


def rect_aspect_ratio(xs, ys):
    """Aspect ratio of the minimum-area rotated bounding rectangle (rotating calipers)."""
    pts = np.unique(np.stack([xs, ys], 1).astype(float), axis=0)
    if len(pts) < 3:
        return 1.0
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in pts[::-1]:
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = np.array(lower[:-1] + upper[:-1])
    best = None
    for i in range(len(hull)):
        e = hull[(i + 1) % len(hull)] - hull[i]
        L = np.hypot(*e)
        if L == 0:
            continue
        u = e / L
        v = np.array([-u[1], u[0]])
        pu = hull @ u
        pv = hull @ v
        w = pu.max() - pu.min() + 1
        h = pv.max() - pv.min() + 1
        if best is None or w * h < best[0]:
            best = (w * h, max(w, h) / max(min(w, h), 1e-6))
    return float(best[1]) if best else 1.0


def skeleton_length_px(sk):
    if sk.sum() == 0:
        return 0.0
    ortho = sum(shift(sk, dy, dx).astype(int) for dy, dx in [(-1, 0), (1, 0), (0, -1), (0, 1)])
    diag = sum(shift(sk, dy, dx).astype(int) for dy, dx in [(-1, -1), (-1, 1), (1, -1), (1, 1)])
    return float((ortho.sum() + 1.414 * diag.sum()) / 2.0) or float(sk.sum())


def convex_hull(xs, ys):
    pts = np.unique(np.stack([xs, ys], 1).astype(float), axis=0)
    if len(pts) < 3:
        return pts
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in pts[::-1]:
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.array(lower[:-1] + upper[:-1])


def _boundary_points(ys, xs):
    """Pixels of a component that have at least one 4-neighbour outside it."""
    y0, x0 = ys.min() - 1, xs.min() - 1
    sub = np.zeros((ys.max() - y0 + 2, xs.max() - x0 + 2), bool)
    sub[ys - y0, xs - x0] = True
    inner = sub & shift(sub, 1, 0) & shift(sub, -1, 0) & shift(sub, 0, 1) & shift(sub, 0, -1)
    by, bx = np.nonzero(sub & ~inner)
    return np.stack([by + y0, bx + x0], 1).astype(np.float64)


def _within(a, b, limit_px):
    lim = limit_px * limit_px + 1e-9
    for i in range(0, len(a), 512):
        d = a[i:i + 512, None, :] - b[None, :, :]
        if ((d * d).sum(-1) <= lim).any():
            return True
    return False


def merge_components(comps, px_m, radius_m, can_merge=None):
    """Spatial merge of fragmented blobs: single-linkage on the nearest pixel-centre distance.

    Two components are joined when any two of their pixels are within radius_m (20 m on a 10 m
    grid bridges a one-pixel gap) and can_merge(i, j) does not veto it. Returns a list of
    (ys, xs, member_indices), ordered by first member. radius_m <= 0 disables merging.
    A veto also holds transitively: two groups are not joined if any cross pair is vetoed.
    """
    n = len(comps)
    groups = {i: [i] for i in range(n)}
    root = list(range(n))
    if radius_m > 0 and n > 1:
        limit = radius_m / px_m
        pts = [_boundary_points(ys, xs) for ys, xs in comps]
        lo = [p.min(0) for p in pts]
        hi = [p.max(0) for p in pts]
        for i in range(n):
            for j in range(i + 1, n):
                ri, rj = root[i], root[j]
                if ri == rj:
                    continue
                gap = np.maximum(0, np.maximum(lo[i] - hi[j], lo[j] - hi[i]))
                if np.hypot(*gap) > limit or not _within(pts[i], pts[j], limit):
                    continue
                if can_merge and not all(can_merge(a, b) for a in groups[ri] for b in groups[rj]):
                    continue
                for k in groups[rj]:
                    root[k] = ri
                groups[ri] += groups.pop(rj)
    out = []
    for members in sorted((sorted(g) for g in groups.values()), key=lambda g: g[0]):
        out.append((np.concatenate([comps[k][0] for k in members]),
                    np.concatenate([comps[k][1] for k in members]), members))
    return out


def directional_ridge(arr: np.ndarray, lengths: tuple[int, ...] = (5, 7), off: int = 2) -> np.ndarray:
    """Multi-orientation 1D line/ridge detector (0, 45, 90, 135 deg) in pure NumPy.

    For each orientation and length L, compares the mean along the centreline to two parallel
    flanking lines offset by `off` pixels on either side, returning max_dir min(line - flank1,
    line - flank2). Taking the minimum of the two flanks strongly suppresses wide parcel edges
    and step boundaries while preserving 1-2 px thin linear roads.
    """
    a = np.asarray(arr, dtype=np.float32)
    H, W = a.shape
    best = np.full((H, W), -1e9, dtype=np.float32)
    base_dirs = (
        (0, 1, 1, 0),    # horizontal line, vertical flanks
        (1, 0, 0, 1),    # vertical line, horizontal flanks
        (1, 1, 1, -1),   # diagonal \
        (1, -1, 1, 1),   # diagonal /
    )
    for L in lengths:
        half = L // 2
        pad = half + off + 1
        p = np.pad(a, pad, mode="edge")
        for dy, dx, pdy, pdx in base_dirs:
            py, px_ = pdy * off, pdx * off
            ls = np.zeros((H, W), dtype=np.float32)
            f1 = np.zeros((H, W), dtype=np.float32)
            f2 = np.zeros((H, W), dtype=np.float32)
            for k in range(-half, half + 1):
                y0 = pad + k * dy
                x0 = pad + k * dx
                ls += p[y0:y0 + H, x0:x0 + W]
                f1 += p[y0 + py:y0 + py + H, x0 + px_:x0 + px_ + W]
                f2 += p[y0 - py:y0 - py + H, x0 - px_:x0 - px_ + W]
            lm = ls / float(L)
            resp = np.minimum(lm - f1 / float(L), lm - f2 / float(L))
            best = np.maximum(best, resp)
    return best
