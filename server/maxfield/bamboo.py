# -*- coding: utf-8 -*-
"""
Ingress Maxfield - bamboo.py

「竹笋」（完全多重 / Homogeneous fields）规划。

结构：选一个外层三角形 ABC，在三角形内取一个中心 portal P 连到 A/B/C，
得到三个子三角形 ABP / BCP / CAP；如果每个子三角形都按同样方式递归
细分 N-1 层，那么外层三角形内每个点恰好被 N 重 field 覆盖。数量：

    P(N) = 3 + (3**(N-1) - 1) / 2      个 portal
    L(N) = 3 * (3**(N-1) + 1) / 2      条 link
    F(N) = (3**N - 1) / 2              个 field

本模块的层数 DP 借用 Konano/Ingress-Field-Design（MIT 许可）的 HCF
思路：枚举所有 portal 三角形，按层递推「该三角形内能否容纳 k 层竹笋」。
参考实现用 C++ 数组和链表维护状态；这里用 Python 大整数位集保存每个
三角形对（pair）可容纳的第三点集合，按层递推：

    H(1, a,b,c) = 三角形非退化
    H(k, a,b,c) = 存在内点 p，使 H(k-1,a,b,p)、H(k-1,b,c,p)、
                  H(k-1,a,c,p) 同时成立

从而一次 DP 就能得到每个三角形能容纳的最大层数，并支持
layers='max' 时从 7 层向下找最大可实施方案。

在参考实现之上，本工程额外强制两项实际游戏限制：
  * 每个 portal 作为起点的 link 数不超过最多 40 条（4×SBUL 上限）；
  * 起点在已有 field 内时 link 长度不超过 under_field_limit（默认 2km）。

第二条通过施工顺序而不是几何剪枝满足：任何「原点严格位于某个 field 内」
的 link 都排在该 field 的三条边之前，拓扑排序后所有 link 的 origin 都
不在已闭合的 field 内（field 下 link 为 0），因此长边不受 2km 限制。
出度限制由最终 link 定向（最大流）求解。
"""

from __future__ import annotations

import heapq
import math
import random
import time

import networkx as nx
import numpy as np

_AP_PER_PORTAL = 1750
_AP_PER_LINK = 313
_AP_PER_FIELD = 1250
# Ingress portal 最多可带 4 个 SBUL，即最多 40 条出站 link。
_OUTGOING_LIMIT = 40
_MIN_LAYER = 3
_MAX_LAYER = 7
_EPS = 1e-12
# 全量位集 DP 是 O(n^3)/层的 Python 循环；点数达到几百时会先在 DP 层超时。
# 超过该阈值改用快速几何回溯搜索（不枚举所有三元组），仍按「先用小面积
# 外层三角形」的顺序找可行方案。
_DP_PORTAL_LIMIT = 200
# 大点群递归搜索时，候选中心先按重心坐标粗分格（虚拟粗点），每格只先试
# 最靠近格均值的那一个真实 portal；格子代表都失败后再回退到格内其余 portal。
_COARSE_MIN_CANDIDATES = 24


def _emit_progress(progress, frac, message):
    if progress is not None:
        try:
            progress(max(0.0, min(1.0, float(frac))), message)
        except Exception:
            pass


class BambooError(ValueError):
    """Raised when a bamboo (homogeneous field) plan cannot be built."""


class _Node:
    __slots__ = ('verts', 'center', 'children')

    def __init__(self, verts, center=None, children=None):
        self.verts = tuple(int(v) for v in verts)
        self.center = int(center) if center is not None else None
        self.children = children or []


def _need_portals(layers):
    """Total portals required for a full ``layers``-layer bamboo."""
    return 3 + (3 ** (int(layers) - 1) - 1) // 2


def _need_inner(layers):
    """Strict interior portals required inside the root triangle."""
    return (3 ** (int(layers) - 1) - 1) // 2


def _counts(layers):
    n = int(layers)
    return {
        'portals': _need_portals(n),
        'links': 3 * (3 ** (n - 1) + 1) // 2,
        'fields': (3 ** n - 1) // 2,
    }


def _parse_layers(layers):
    """Return an int in 3..7, or the string 'max'."""
    if isinstance(layers, str) and layers.strip().lower() in (
            'max', 'auto', 'maximum'):
        return 'max'
    try:
        val = int(layers)
    except (TypeError, ValueError):
        raise BambooError('竹笋层数必须是 3 到 7 之间的整数，或 max（最大）。')
    if val < _MIN_LAYER or val > _MAX_LAYER:
        raise BambooError('竹笋层数必须在 3 到 7 之间。')
    return val


def _inside_mask(points, a, b, c, eps=_EPS):
    """Boolean mask of points strictly inside triangle abc (points in Nx2)."""
    ax, ay = float(points[a][0]), float(points[a][1])
    bx, by = float(points[b][0]), float(points[b][1])
    cx, cy = float(points[c][0]), float(points[c][1])
    px = points[..., 0]
    py = points[..., 1]
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if abs(area) <= eps:
        return np.zeros(len(points), dtype=bool)
    s = 1.0 if area > 0 else -1.0
    d1 = s * ((bx - ax) * (py - ay) - (by - ay) * (px - ax))
    d2 = s * ((cx - bx) * (py - by) - (cy - by) * (px - bx))
    d3 = s * ((ax - cx) * (py - cy) - (ay - cy) * (px - cx))
    return (d1 > eps) & (d2 > eps) & (d3 > eps)


def _dist_ok(dist, u, v, limit):
    if limit is None:
        return True
    return float(dist[u][v]) <= float(limit) + 1e-6


def _left_bitsets(points, eps=_EPS):
    """left[i][j] is a Python int bitset of portals strictly left of i->j."""
    n = len(points)
    x = np.asarray(points[:, 0], dtype=float)
    y = np.asarray(points[:, 1], dtype=float)
    left = [[0] * n for _ in range(n)]
    for i in range(n):
        xi = x[i]
        yi = y[i]
        dx = x - xi
        dy = y - yi
        # cross[j, p] = (Pj-Pi) x (Pp-Pi)
        cross = dx[:, None] * dy[None, :] - dy[:, None] * dx[None, :]
        packed = np.packbits(cross > eps, axis=1, bitorder='little')
        for j in range(n):
            left[i][j] = int.from_bytes(packed[j].tobytes(), 'little')
    return left


def _inside_bits(left, x, y, a, b, c, eps=_EPS):
    """Bitset of portals strictly inside triangle abc."""
    cross = (x[b] - x[a]) * (y[c] - y[a]) - (y[b] - y[a]) * (x[c] - x[a])
    if cross > eps:
        return left[a][b] & left[b][c] & left[c][a]
    if cross < -eps:
        return left[b][a] & left[c][b] & left[a][c]
    return 0


def _cand_bits(levels, depth, a, b, c):
    """Candidate center bitset for a depth-layer bamboo inside triangle abc."""
    prev = levels[depth - 1]
    kab = (a, b) if a < b else (b, a)
    kbc = (b, c) if b < c else (c, b)
    kac = (a, c) if a < c else (c, a)
    return prev[kab[0]][kab[1]] & prev[kbc[0]][kbc[1]] & prev[kac[0]][kac[1]]


def _has_level(B, a, b, c):
    i, j, k = sorted((a, b, c))
    return bool((B[i][j] >> k) & 1)


def _dp_levels(left, x, y, n, max_layer, deadline, progress=None):
    """Reference-HCF style layer DP using bitsets.

    levels[k][i][j] (i < j) stores bitset of portals p such that the
    triangle (i, j, p) can contain a homogeneous k-layer bamboo.
    Returns ``(levels, geom_max)`` where levels[k] exists for 1..geom_max.
    """
    # level 1: any non-degenerate triangle
    B = [[0] * n for _ in range(n)]
    for i in range(n):
        Li = left[i]
        Bi = B[i]
        for j in range(i + 1, n):
            Bi[j] = Li[j] | left[j][i]
    levels = [None, B]
    bits = [1 << i for i in range(n)]
    xa_arr = x
    ya_arr = y
    total_layers = max(1, max_layer - 1)
    pair_total = max(1, (n - 2) * (n - 1) // 2)
    last_report = 0.0
    for layer in range(2, max_layer + 1):
        if progress is not None:
            progress((layer - 2) / float(total_layers),
                     '竹笋层数 DP：第 {0}/{1} 层'.format(layer, max_layer))
        pair_done = 0
        prev = B
        cur = [[0] * n for _ in range(n)]
        need_inside = _need_inner(layer)
        true_count = 0
        checks = 0
        for a in range(n - 2):
            xa = xa_arr[a]
            ya = ya_arr[a]
            La = left[a]
            Pa = prev[a]
            Ca = cur[a]
            for b in range(a + 1, n - 1):
                xb = xa_arr[b]
                yb = ya_arr[b]
                Lb = left[b]
                Pb = prev[b]
                Cb = cur[b]
                dx_ab = xb - xa
                dy_ab = yb - ya
                lab = La[b]
                lba = Lb[a]
                Bab = Pa[b]
                for c in range(b + 1, n):
                    checks += 1
                    if (checks & 4095) == 0 and time.time() > deadline:
                        raise TimeoutError('竹笋层数 DP 超时')
                    xc = xa_arr[c]
                    yc = ya_arr[c]
                    cross = dx_ab * (yc - ya) - dy_ab * (xc - xa)
                    if cross > _EPS:
                        ins = lab & Lb[c] & left[c][a]
                    elif cross < -_EPS:
                        ins = lba & left[c][b] & La[c]
                    else:
                        continue
                    if not ins or ins.bit_count() < need_inside:
                        continue
                    if Bab & Pb[c] & Pa[c] & ins:
                        Ca[b] |= bits[c]
                        Ca[c] |= bits[b]
                        Cb[c] |= bits[a]
                        true_count += 1
            pair_done += max(0, n - 2 - a)
            if progress is not None and time.time() - last_report >= 0.2:
                frac = ((layer - 2) + pair_done / float(pair_total)) / float(total_layers)
                progress(min(1.0, max(0.0, frac)),
                         '竹笋层数 DP：第 {0}/{1} 层'.format(layer, max_layer))
                last_report = time.time()
        levels.append(cur)
        B = cur
        if true_count == 0:
            break
    if progress is not None:
        progress(1.0, '竹笋层数 DP：完成')
    return levels, len(levels) - 1


def _root_candidates(levels, layer, n, x, y, left, seed, dist=None, limit=None,
                     max_candidates=240):
    """Collect promising root triangles supporting ``layer`` layers."""
    BL = levels[layer]
    rng = random.Random(seed)
    # keep smallest-area roots; compact plans tend to have short interior links.
    small = []  # max-heap via (-area, tri)
    large = []  # min-heap
    reservoir = []
    seen = 0
    for a in range(n - 2):
        xa = x[a]
        ya = y[a]
        Ba = BL[a]
        for b in range(a + 1, n - 1):
            xb = x[b]
            yb = y[b]
            bab = Ba[b]
            if not bab:
                continue
            dx_ab = xb - xa
            dy_ab = yb - ya
            for c in range(b + 1, n):
                if not ((bab >> c) & 1):
                    continue
                xc = x[c]
                yc = y[c]
                cross = dx_ab * (yc - ya) - dy_ab * (xc - xa)
                if abs(cross) <= _EPS:
                    continue
                if (dist is not None and
                        not (_dist_ok(dist, a, b, limit) and
                             _dist_ok(dist, b, c, limit) and
                             _dist_ok(dist, c, a, limit))):
                    continue
                area = abs(cross) * 0.5
                tri = (a, b, c)
                seen += 1
                item = (-area, tri)
                if len(small) < 120:
                    heapq.heappush(small, item)
                elif area < -small[0][0]:
                    heapq.heapreplace(small, item)
                item2 = (area, tri)
                if len(large) < 24:
                    heapq.heappush(large, item2)
                elif area > large[0][0]:
                    heapq.heapreplace(large, item2)
                if len(reservoir) < 96:
                    reservoir.append(tri)
                else:
                    k = rng.randrange(seen)
                    if k < 96:
                        reservoir[k] = tri
    out = []
    out_set = set()
    # Prefer the smallest-area roots first (compact bamboo plans); users can
    # still force a specific outer triangle through start_vertices.
    for _, tri in sorted(small, key=lambda it: -it[0]):
        if tri not in out_set:
            out.append(tri)
            out_set.add(tri)
    for tri in reservoir:
        if tri not in out_set:
            out.append(tri)
            out_set.add(tri)
    for _, tri in sorted(large):
        if tri not in out_set:
            out.append(tri)
            out_set.add(tri)
    return out[:max_candidates]


def _build_tree(points, x, y, left, levels, dist, verts, depth, outer_set,
                limit, failures, deadline, state, variant=0, seed=0):
    """Choose centers recursively from the HCF layer DP candidates."""
    if depth <= 1:
        return _Node(verts)
    state['calls'] += 1
    if (state['calls'] & 127) == 0 and time.time() > deadline:
        raise TimeoutError('竹笋几何搜索超时')
    key = (tuple(sorted(verts)), int(depth))
    if key in failures:
        return None
    a, b, c = verts
    if (limit is not None and dist is not None and
            not (_dist_ok(dist, a, b, limit) and
                 _dist_ok(dist, b, c, limit) and
                 _dist_ok(dist, c, a, limit))):
        failures.add(key)
        return None
    cand = _cand_bits(levels, depth, a, b, c) & _inside_bits(
        left, x, y, a, b, c)
    if not cand:
        failures.add(key)
        return None
    # Build a candidate list ordered by balanced sub-triangle areas
    # (centroid-like centers first).  Link length does not need pruning:
    # the topological build order places every link from an interior origin
    # before the fields that will cover it.
    ax, ay = x[a], y[a]
    bx, by = x[b], y[b]
    cx, cy = x[c], y[c]
    items = []
    bits = cand
    while bits:
        low = bits & -bits
        p = low.bit_length() - 1
        bits ^= low
        if (limit is not None and dist is not None and
                not (_dist_ok(dist, p, a, limit) and
                     _dist_ok(dist, p, b, limit) and
                     _dist_ok(dist, p, c, limit))):
            continue
        px, py = x[p], y[p]
        s1 = abs((bx - ax) * (py - ay) - (by - ay) * (px - ax))
        s2 = abs((cx - bx) * (py - by) - (cy - by) * (px - bx))
        s3 = abs((ax - cx) * (py - cy) - (ay - cy) * (px - cx))
        # Prefer centres giving balanced children; tie-break compactness.
        score = (-min(s1, s2, s3), max(s1, s2, s3), p)
        items.append((score, p))
    if not items:
        failures.add(key)
        return None
    items.sort(key=lambda it: it[0])
    order = [p for _, p in items]
    order = _variant_order(order, variant, seed, key)
    for p in order:
        child_nodes = []
        ok = True
        for child in ((a, b, p), (b, c, p), (c, a, p)):
            node = _build_tree(points, x, y, left, levels, dist, child,
                               depth - 1, outer_set, limit, failures,
                               deadline, state, variant=variant, seed=seed)
            if node is None:
                ok = False
                break
            child_nodes.append(node)
        if ok:
            return _Node(verts, p, child_nodes)
    failures.add(key)
    return None


def _heuristic_inside(left, x, y, inside_cache, a, b, c):
    key = tuple(sorted((a, b, c)))
    bits = inside_cache.get(key)
    if bits is None:
        bits = _inside_bits(left, x, y, a, b, c)
        inside_cache[key] = bits
    return bits


def _balance_score(x, y, a, b, c, px, py):
    """Sort key for a candidate center: prefer balanced sub-triangles."""
    ax, ay = x[a], y[a]
    bx, by = x[b], y[b]
    cx, cy = x[c], y[c]
    s1 = abs((bx - ax) * (py - ay) - (by - ay) * (px - ax))
    s2 = abs((cx - bx) * (py - by) - (cy - by) * (px - bx))
    s3 = abs((ax - cx) * (py - cy) - (ay - cy) * (px - cx))
    return (-min(s1, s2, s3), max(s1, s2, s3))


def _variant_order(items, variant, seed, key):
    """Deterministically shuffle the top candidates for ``variant > 0``.

    Multi-solution tasks need genuinely different portal sets, not just
    different random seeds feeding an otherwise deterministic heuristic.
    Keeping the best candidates in the prefix and shuffling only that
    prefix preserves solution quality while letting each variant pick a
    different balanced centre (backtracking still tries all of them).
    """
    if variant <= 0 or len(items) <= 1:
        return list(items)
    mix = (int(seed) * 1000003 + int(variant) * 7919 +
           sum((i + 1) * ord(ch) for i, ch in enumerate(repr(key))))
    rng = random.Random(mix)
    k = min(len(items), 4 + 2 * int(variant))
    top = list(items[:k])
    rng.shuffle(top)
    return top + list(items[k:])


def _variant_root_order(candidates, variant, seed):
    """Rotate the leading root candidates for multi-solution variants."""
    if variant <= 0 or len(candidates) <= 1:
        return list(candidates)
    rng = random.Random(int(seed) * 1000003 + int(variant) * 104729 + 13)
    k = min(len(candidates), 12)
    top = list(candidates[:k])
    rng.shuffle(top)
    return top + list(candidates[k:])


def _coarse_candidate_order(x, y, a, b, c, items):
    """Coarse-to-fine candidate order for the recursive center search.

    ``items`` is the already balance-sorted ``[(score, portal), ...]`` list.
    Large candidate sets are first grouped by their barycentric coordinates
    in triangle ``abc``: each non-empty cell gets a virtual centre (mean of
    its real portals) used only to rank cells, and the real portal closest to
    that coarse centre is tried first.  If no cell representative leads to a
    plan, the remaining real portals are still tried in the original
    balance-sorted order (so the search stays complete).
    """
    if len(items) <= _COARSE_MIN_CANDIDATES:
        return [p for _, p in items]
    ax, ay = float(x[a]), float(y[a])
    bx, by = float(x[b]), float(y[b])
    cx, cy = float(x[c]), float(y[c])
    denom = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(denom) <= _EPS:
        return [p for _, p in items]
    m = len(items)
    side = int(round(math.sqrt(max(4, m) / 2.0)))
    side = max(4, min(12, side))
    cells = {}
    for _, p in items:
        px, py = float(x[p]), float(y[p])
        u = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / denom
        v = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / denom
        cu = min(side - 1, max(0, int(u * side)))
        cv = min(side - 1, max(0, int(v * side)))
        cells.setdefault((cu, cv), []).append((px, py, p))
    reps = []
    for key, members in cells.items():
        mx = sum(it[0] for it in members) / len(members)
        my = sum(it[1] for it in members) / len(members)
        best = min(members,
                   key=lambda it: ((it[0] - mx) ** 2 + (it[1] - my) ** 2,
                                   it[2]))
        score = _balance_score(x, y, a, b, c, mx, my)
        reps.append((score, key, best[2]))
    reps.sort(key=lambda it: (it[0], it[1]))
    order = [p for _, _, p in reps]
    used = set(order)
    order.extend(p for _, p in items if p not in used)
    return order


def _coarse_portal_reps(x, y, max_reps=160):
    """Spatial coarse cells over the whole point set, one real rep each."""
    n = len(x)
    if n <= 60:
        return list(range(n))
    x0, x1 = min(x), max(x)
    y0, y1 = min(y), max(y)
    span = max(x1 - x0, y1 - y0)
    if span <= _EPS:
        return list(range(n))
    side = max(4, int(round(math.sqrt(float(max_reps)))))
    cell = span / float(side)
    cells = {}
    for i in range(n):
        key = (int((x[i] - x0) / cell), int((y[i] - y0) / cell))
        cells.setdefault(key, []).append(i)
    reps = []
    for members in cells.values():
        mx = sum(x[i] for i in members) / len(members)
        my = sum(y[i] for i in members) / len(members)
        best = min(members,
                   key=lambda i: ((x[i] - mx) ** 2 + (y[i] - my) ** 2, i))
        reps.append(best)
    return reps


def _build_tree_heuristic(points, x, y, left, verts, depth, failures,
                          deadline, state, inside_cache, variant=0, seed=0,
                          dist=None, limit=None):
    """Fast recursive bamboo search without the O(n^3) layer DP.

    For large portal sets (hundreds/thousands), the full triple-enumeration
    DP cannot finish in a reasonable time.  This builder only looks at
    portals strictly inside the current triangle and backtracks with a
    failure memo, keeping the same balanced-centre ordering as the DP path.
    """
    if depth <= 1:
        return _Node(verts)
    state['calls'] += 1
    if (state['calls'] & 63) == 0:
        if time.time() > deadline:
            raise TimeoutError('竹笋几何搜索超时')
        tick = state.get('tick')
        if tick is not None:
            tick()
    key = (tuple(sorted(verts)), int(depth))
    if key in failures:
        return None
    a, b, c = verts
    if (limit is not None and dist is not None and
            not (_dist_ok(dist, a, b, limit) and
                 _dist_ok(dist, b, c, limit) and
                 _dist_ok(dist, c, a, limit))):
        failures.add(key)
        return None
    cand = _heuristic_inside(left, x, y, inside_cache, a, b, c)
    if cand.bit_count() < _need_inner(depth):
        failures.add(key)
        return None
    ax, ay = x[a], y[a]
    bx, by = x[b], y[b]
    cx, cy = x[c], y[c]
    items = []
    bits = cand
    while bits:
        low = bits & -bits
        p = low.bit_length() - 1
        bits ^= low
        if (limit is not None and dist is not None and
                not (_dist_ok(dist, p, a, limit) and
                     _dist_ok(dist, p, b, limit) and
                     _dist_ok(dist, p, c, limit))):
            continue
        px, py = x[p], y[p]
        score = _balance_score(x, y, a, b, c, px, py) + (p,)
        items.append((score, p))
    if not items:
        failures.add(key)
        return None
    items.sort(key=lambda it: it[0])
    order = _coarse_candidate_order(x, y, a, b, c, items)
    order = _variant_order(order, variant, seed, key)
    for p in order:
        child_nodes = []
        ok = True
        for child in ((a, b, p), (b, c, p), (c, a, p)):
            node = _build_tree_heuristic(
                points, x, y, left, child, depth - 1, failures,
                deadline, state, inside_cache, variant=variant, seed=seed,
                dist=dist, limit=limit)
            if node is None:
                ok = False
                break
            child_nodes.append(node)
        if ok:
            return _Node(verts, p, child_nodes)
    failures.add(key)
    return None


def _largest_triangle_candidate(x, y):
    """A large-area fallback outer triangle for the fast-search path."""
    n = len(x)
    if n < 3:
        return None
    pts = np.column_stack((x, y))
    diff = pts[:, None, :] - pts[None, :, :]
    d2 = diff[..., 0] * diff[..., 0] + diff[..., 1] * diff[..., 1]
    i, j = np.unravel_index(int(np.argmax(d2)), d2.shape)
    cross = ((x[j] - x[i]) * (y - y[i]) -
             (y[j] - y[i]) * (x - x[i]))
    k = int(np.argmax(np.abs(cross)))
    if abs(float(cross[k])) <= _EPS:
        return None
    return tuple(sorted((int(i), int(j), int(k))))


def _heuristic_root_candidates(left, x, y, n, layer, seed,
                               forced_tri=None, fallback_tri=None,
                               max_candidates=160, dist=None, limit=None):
    """Sample valid-area outer triangles, smallest-area first.

    Besides random triples of all portals, a coarse pass samples triples of
    spatial cell representatives (each cell stands for a small group of
    nearby portals) so large point sets get well-spread outer triangles
    quickly before the fine search runs.
    """
    if forced_tri is not None:
        return [tuple(forced_tri)]
    need = _need_inner(layer)
    rng = random.Random(seed + 7919 * layer)
    valid = {}
    seen = set()
    coarse_reps = _coarse_portal_reps(x, y, max_reps=160)

    def add_valid(tri):
        if tri in seen:
            return
        seen.add(tri)
        a, b, c = tri
        cross = ((x[b] - x[a]) * (y[c] - y[a]) -
                 (y[b] - y[a]) * (x[c] - x[a]))
        if abs(cross) <= _EPS:
            return
        if (dist is not None and
                not (_dist_ok(dist, a, b, limit) and
                     _dist_ok(dist, b, c, limit) and
                     _dist_ok(dist, c, a, limit))):
            return
        bits = _inside_bits(left, x, y, a, b, c)
        if bits.bit_count() >= need:
            valid[tri] = abs(cross) * 0.5

    # Coarse stage: triangles among cell representatives.
    for _ in range(min(3000, max(600, len(coarse_reps) * 20))):
        if len(valid) >= max_candidates * 3:
            break
        a, b, c = sorted(rng.sample(coarse_reps, 3))
        add_valid((a, b, c))
    # Fine stage: random triples of all real portals.
    tries = 0
    max_tries = min(9000, max(900, n * 12))
    while tries < max_tries and len(valid) < max_candidates * 4:
        tries += 1
        add_valid(tuple(sorted(rng.sample(range(n), 3))))
    out = [tri for tri, _ in sorted(valid.items(), key=lambda it: it[1])]
    out = out[:max_candidates]
    if fallback_tri is not None and tuple(fallback_tri) not in out:
        out.append(tuple(fallback_tri))
    return out


def _plan_bamboo_heuristic(points, x, y, left, dist, layers, forced_tri,
                           limit, sbul, seed, deadline, out_limit,
                           progress=None, existing_dirs=None,
                           existing_keys=None, existing_out=None,
                           variant=0):
    """Large-portal-set bamboo planner (targeted recursive search)."""
    explicit = layers if isinstance(layers, int) else None
    targets = ([explicit] if explicit is not None
               else list(range(_MAX_LAYER, _MIN_LAYER - 1, -1)))
    fallback_tri = (None if forced_tri is not None
                    else _largest_triangle_candidate(x, y))
    if (fallback_tri is not None and limit is not None and
            not all(_dist_ok(dist, fallback_tri[i], fallback_tri[(i + 1) % 3],
                             limit) for i in range(3))):
        fallback_tri = None
    t_start = time.time()
    total_span = max(1.0, deadline - t_start)
    state = {'calls': 0, 'tick': None}
    last_tick = [0.0]

    def _try_root(tri, root_deadline, inside_cache, target):
        outer_set = set(tri)
        failures = set()
        try:
            root = _build_tree_heuristic(
                points, x, y, left, tri, target, failures,
                root_deadline, state, inside_cache,
                variant=variant, seed=seed, dist=dist, limit=limit)
        except TimeoutError:
            return None
        if root is None:
            return None
        try:
            return _build_plan_info(points, dist, root, tri, outer_set,
                                    limit, target, out_limit,
                                    existing_dirs=existing_dirs,
                                    existing_keys=existing_keys,
                                    existing_out=existing_out)
        except _OrientFailed:
            return None

    for ti, target in enumerate(targets):
        now = time.time()
        if now > deadline:
            break
        remaining_targets = len(targets) - ti
        if explicit is None:
            slice_deadline = min(
                deadline, now + max(1.0, (deadline - now) / remaining_targets))
        else:
            slice_deadline = deadline

        def tick(_target=target):
            now_t = time.time()
            if now_t - last_tick[0] < 0.15:
                return
            last_tick[0] = now_t
            frac = 0.16 + 0.62 * min(
                1.0, (now_t - t_start) / total_span)
            _emit_progress(progress, frac,
                           '竹笋：快速几何搜索（{0} 层）'.format(_target))

        state['tick'] = tick
        _emit_progress(
            progress,
            0.16 + 0.62 * min(1.0, (time.time() - t_start) / total_span),
            '竹笋：快速几何搜索（{0} 层）'.format(target))
        inside_cache = {}
        fallback_info = None
        if fallback_tri is not None:
            fb_deadline = min(slice_deadline, time.time() + min(6.0, max(0.5, slice_deadline - time.time())))
            fallback_info = _try_root(
                tuple(fallback_tri), fb_deadline, inside_cache, target)
        cands = _heuristic_root_candidates(
            left, x, y, len(points), target, seed,
            forced_tri=forced_tri, fallback_tri=None,
            dist=dist, limit=limit)
        if existing_keys:
            def _score(tri):
                return sum(
                    1 for a, b in ((tri[0], tri[1]), (tri[1], tri[2]),
                                   (tri[2], tri[0]))
                    if (min(a, b), max(a, b)) in existing_keys)
            cands = sorted(cands, key=lambda t: -_score(t))
        if fallback_tri is not None and fallback_info is not None:
            # We already have a valid fallback; only spend a short budget
            # looking for a more compact (smaller-area) outer triangle.
            small_budget = min(slice_deadline, time.time() + 3.0)
        else:
            small_budget = slice_deadline
        for tri in cands:
            now = time.time()
            if now >= small_budget:
                break
            if fallback_tri is not None and tri == tuple(fallback_tri):
                continue
            rem = small_budget - now
            if forced_tri is not None or len(cands) == 1:
                root_deadline = small_budget
            else:
                root_deadline = min(small_budget, now + max(0.6, min(3.0, rem)))
            info = _try_root(tri, root_deadline, inside_cache, target)
            if info is not None:
                _emit_progress(
                    progress, 0.80,
                    '竹笋：完成 {0} 层方案（{1} links）'.format(
                        target, len(info['order'])))
                return info
        if fallback_info is not None:
            _emit_progress(
                progress, 0.80,
                '竹笋：完成 {0} 层方案（{1} links）'.format(
                    target, len(fallback_info['order'])))
            return fallback_info
    return None


def _orient_edges(points, edges, outer_set, out_limit, limit, dist,
                   existing_dirs=None, existing_out=None):
    """
    Choose an origin endpoint for every undirected edge under outbound caps.

    Both endpoints are allowed as origin: the build order produced by
    ``_order_edges_no_cover`` places every link before all fields covering
    its origin, so no link is created under a field and the under-field
    length rule never applies.  Returns list of (origin, dest) or None.
    """
    n = len(points)
    m = len(edges)
    existing_dirs = existing_dirs or {}
    existing_out = existing_out or {}
    fixed = {}
    new_count = 0
    S = ('s',)
    T = ('t',)
    G = nx.DiGraph()
    allowed = []
    for idx, (u, v) in enumerate(edges):
        key = (u, v) if u < v else (v, u)
        if key in existing_dirs:
            fixed[idx] = existing_dirs[key]
            allowed.append([])
            continue
        new_count += 1
        e = ('e', idx)
        G.add_edge(S, e, capacity=1)
        ends = []
        for origin, other in ((u, v), (v, u)):
            ends.append(origin)
            G.add_edge(e, ('v', origin), capacity=1)
        allowed.append(ends)
    for i in range(n):
        cap = max(0, int(out_limit) - int(existing_out.get(i, 0)))
        G.add_edge(('v', i), T, capacity=cap)
    try:
        value, flow = nx.maximum_flow(G, S, T)
    except Exception:
        return None
    if value < new_count:
        return None
    result = []
    for idx, (u, v) in enumerate(edges):
        if idx in fixed:
            result.append(tuple(fixed[idx]))
            continue
        e = ('e', idx)
        chosen = None
        for origin in allowed[idx]:
            if flow.get(e, {}).get(('v', origin), 0) > 0:
                chosen = origin
                break
        if chosen is None:
            return None
        result.append((chosen, v if chosen == u else u))
    return result


def _order_edges_no_cover(points, edges, oriented, edge_fields, edge_key_to_id,
                           existing_keys=None):
    """Order/orient fields so every link is thrown from an uncovered portal.

    For every link e whose origin is strictly inside field f, require e to be
    built before all three edges of f.  The connectivity graph of these
    constraints is a DAG for a recursive bamboo (field containment is a
    partial order).  A topological order therefore guarantees that when e is
    built none of the fields containing its origin has been completed yet.

    Fields are re-attached to the edge that actually closes them in the new
    order, and each link's ``depends`` lists the other edges needed for the
    fields it closes.
    """
    m = len(edges)
    existing_keys = set(existing_keys or ())
    existing_ids = {i for i, key in enumerate(edges) if key in existing_keys}
    new_ids = [i for i in range(m) if i not in existing_ids]
    field_tris = []
    seen = set()
    for lst in edge_fields:
        for tri in lst:
            ft = tuple(int(v) for v in tri)
            key = tuple(sorted(ft))
            if key not in seen:
                seen.add(key)
                field_tris.append(ft)
    field_edges = []
    for tri in field_tris:
        ids = []
        for i in range(3):
            u, v = tri[i], tri[(i + 1) % 3]
            key = (u, v) if u < v else (v, u)
            ids.append(edge_key_to_id[key])
        field_edges.append(ids)
    # Fields containing each portal (strictly interior).
    portal_fields = [[] for _ in range(len(points))]
    for fid, tri in enumerate(field_tris):
        mask = _inside_mask(points, tri[0], tri[1], tri[2])
        for p in np.flatnonzero(mask):
            portal_fields[int(p)].append(fid)
    succ = [set() for _ in range(m)]
    indeg = [0] * m
    inside_edges_by_field = [[] for _ in field_tris]
    for eid in new_ids:
        origin = oriented[eid][0]
        for fid in portal_fields[origin]:
            inside_edges_by_field[fid].append(eid)
            for g in field_edges[fid]:
                if g == eid or g in existing_ids or g in succ[eid]:
                    continue
                succ[eid].add(g)
                indeg[g] += 1
    heap = [i for i in new_ids if indeg[i] == 0]
    heapq.heapify(heap)
    edge_order = []
    while heap:
        eid = heapq.heappop(heap)
        edge_order.append(eid)
        for g in succ[eid]:
            indeg[g] -= 1
            if indeg[g] == 0:
                heapq.heappush(heap, g)
    if len(edge_order) != len(new_ids):
        raise _OrientFailed(
            'field 包含约束存在环，无法安排「无 field 下 link」的施工顺序。')
    pos = [-10 ** 9] * m
    for i, eid in enumerate(sorted(existing_ids)):
        pos[eid] = -1 - i
    for i, eid in enumerate(edge_order):
        pos[eid] = i
    fields_by_pos = [[] for _ in range(len(new_ids))]
    deps_by_edge = [set() for _ in range(m)]
    for fid, ids in enumerate(field_edges):
        if all(g in existing_ids for g in ids):
            continue
        closing = max(ids, key=lambda g: pos[g])
        if closing in existing_ids:
            continue
        fields_by_pos[pos[closing]].append(fid)
        # The closing edge must wait for the other two sides of the field,
        # and also for every link whose origin lies inside this field:
        # otherwise a simultaneous/parallel schedule could finish the field
        # before one of those links is thrown, creating a field-under link.
        for g in ids:
            if g != closing and g not in existing_ids:
                deps_by_edge[closing].add(g)
        for g in inside_edges_by_field[fid]:
            if g != closing:
                deps_by_edge[closing].add(g)
    fields = []
    depends = []
    for i, eid in enumerate(edge_order):
        fields.append([list(field_tris[fid])
                       for fid in fields_by_pos[i]])
        depends.append([oriented[g] for g in deps_by_edge[eid]])
    order = [oriented[eid] for eid in edge_order]
    return order, fields, depends


def _build_plan_info(points, dist, root, outer_tri, outer_set, limit,
                     n_layers, out_limit=_OUTGOING_LIMIT,
                     existing_dirs=None, existing_keys=None,
                     existing_out=None):
    """Flatten recursive tree into ordered links/fields/depends + orient."""
    edges = []
    edge_fields = []
    edge_key_to_id = {}

    def ensure_edge(u, v):
        key = (u, v) if u < v else (v, u)
        if key in edge_key_to_id:
            return edge_key_to_id[key]
        eid = len(edges)
        edge_key_to_id[key] = eid
        edges.append(key)
        edge_fields.append([])
        return eid

    A, B, C = outer_tri
    ab = ensure_edge(A, B)
    bc = ensure_edge(B, C)
    ca = ensure_edge(C, A)
    edge_fields[ca].append((A, B, C))
    root_bnd = {(min(A, B), max(A, B)): ab,
                (min(B, C), max(B, C)): bc,
                (min(C, A), max(C, A)): ca}

    def split(node, bnd):
        if node.center is None:
            return
        a, b, c = node.verts
        p = node.center
        pa = ensure_edge(p, a)
        pb = ensure_edge(p, b)
        pc = ensure_edge(p, c)
        eab = bnd[(min(a, b), max(a, b))]
        ebc = bnd[(min(b, c), max(b, c))]
        eca = bnd[(min(c, a), max(c, a))]
        edge_fields[pb].append((a, b, p))
        edge_fields[pc].append((b, c, p))
        edge_fields[pc].append((c, a, p))
        if node.children:
            ch = node.children
            split(ch[0], {
                (min(a, b), max(a, b)): eab,
                (min(b, p), max(b, p)): pb,
                (min(p, a), max(p, a)): pa,
            })
            split(ch[1], {
                (min(b, c), max(b, c)): ebc,
                (min(c, p), max(c, p)): pc,
                (min(p, b), max(p, b)): pb,
            })
            split(ch[2], {
                (min(c, a), max(c, a)): eca,
                (min(a, p), max(a, p)): pa,
                (min(p, c), max(p, c)): pc,
            })

    split(root, root_bnd)
    if limit is not None:
        for u, v in edges:
            if not _dist_ok(dist, u, v, limit):
                raise _OrientFailed(
                    '竹笋 link 长度超过硬性上限 {0:g} m（portal {1}–{2} 为 '
                    '{3} m）；请提高上限、增加范围内 portal 或调整外层顶点。'
                    .format(float(limit), u, v, int(dist[u][v])))
    oriented = _orient_edges(points, edges, outer_set, out_limit, limit, dist,
                             existing_dirs=existing_dirs,
                             existing_out=existing_out)
    if oriented is None:
        raise _OrientFailed(
            '找到了竹笋几何结构，但在出度上限（每个 portal 最多 {0} 条出站 '
            'link）下无法为所有 link 选择合法起点；请减少层数或调整 portal '
            '位置。'.format(
                int(out_limit)))
    order, fields, depends = _order_edges_no_cover(
        points, edges, oriented, edge_fields, edge_key_to_id,
        existing_keys=existing_keys)
    return {
        'order': order,
        'fields': fields,
        'depends': depends,
        'layers': int(n_layers),
        'counts': _counts(n_layers),
        'score': len(order),
        'existing_reused': len(set(edge_key_to_id) &
                               set(existing_keys or ())),
    }


class _OrientFailed(Exception):
    pass


def _existing_info(existing_links):
    """Normalise existing link list into (dirs, keys, out_counts)."""
    dirs = {}
    out_counts = {}
    for item in existing_links or ():
        try:
            o, d = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if o == d:
            continue
        key = (o, d) if o < d else (d, o)
        if key in dirs:
            continue
        dirs[key] = (o, d)
        out_counts[o] = out_counts.get(o, 0) + 1
    return dirs, set(dirs), out_counts


def _find_plan_for_layer(points, x, y, left, levels, dist, layer, outer_limit,
                         sbul, seed, deadline, state, out_limit,
                         forced_tri=None, existing_dirs=None,
                         existing_keys=None, existing_out=None, variant=0):
    if forced_tri is not None:
        candidates = [tuple(forced_tri)]
    else:
        candidates = _root_candidates(levels, layer, len(points), x, y, left,
                                      seed, dist=dist, limit=outer_limit)
    if not candidates:
        return None
    candidates = _variant_root_order(candidates, variant, seed)
    if existing_keys:
        def _score(tri):
            return sum(
                1 for a, b in ((tri[0], tri[1]), (tri[1], tri[2]),
                               (tri[2], tri[0]))
                if (min(a, b), max(a, b)) in existing_keys)
        candidates = sorted(candidates, key=lambda t: -_score(t))
    for tri in candidates:
        if time.time() > deadline:
            raise TimeoutError('竹笋求解超时')
        outer_set = set(tri)
        failures = set()
        try:
            root = _build_tree(points, x, y, left, levels, dist, tri,
                               layer, outer_set, outer_limit, failures,
                               deadline, state, variant=variant, seed=seed)
        except TimeoutError:
            raise
        if root is None:
            continue
        try:
            return _build_plan_info(points, dist, root, tri, outer_set,
                                    outer_limit, layer, out_limit,
                                    existing_dirs=existing_dirs,
                                    existing_keys=existing_keys,
                                    existing_out=existing_out)
        except _OrientFailed:
            continue
    return None


def plan_bamboo(portals_gno, portals, layers, sbul=None,
                under_field_limit=2000.0, time_limit=120.0,
                seed=20261214, dist=None, out_limit=_OUTGOING_LIMIT,
                start_vertices=None, progress=None, existing_links=None,
                variant=0):
    """
    Build a homogeneous (bamboo) field plan of ``layers`` layers.

    ``layers`` may be an integer 3..7 or 'max' (find the largest achievable
    layer count up to 7).  Returns a dict with order/fields/depends/layers/
    counts/score.

    When ``start_vertices`` contains three portal indices, that triangle is
    used as the outer triangle (the same meaning as the map's dedicated
    "指定外层顶点" selection).  ``layers='max'`` then finds the largest
    layer count supported inside that triangle.

    ``progress`` is an optional ``progress(fraction, message)`` callback.
    """
    layers = _parse_layers(layers)
    existing_dirs, existing_keys, existing_out = _existing_info(existing_links)
    pts = np.asarray(portals_gno, dtype=float)
    n = len(pts)
    if n < _need_portals(_MIN_LAYER):
        raise BambooError(
            '竹笋至少需要 {0} 个 portal（3 层），当前只有 {1} 个。'
            .format(_need_portals(_MIN_LAYER), n))
    explicit = layers if isinstance(layers, int) else None
    if explicit is not None and n < _need_portals(explicit):
        raise BambooError(
            '竹笋 {0} 层至少需要 {1} 个 portal（当前 {2} 个）；'
            'portal 数量不足。'.format(explicit, _need_portals(explicit), n))
    if under_field_limit is not None and float(under_field_limit) <= 0:
        under_field_limit = None
    limit = None if under_field_limit is None else float(under_field_limit)
    if dist is None:
        _R = 6371000.0
        diff = pts[:, None, :] - pts[None, :, :]
        dist = np.hypot(diff[..., 0], diff[..., 1]) * _R
    x = pts[:, 0].astype(float)
    y = pts[:, 1].astype(float)
    if time_limit is None or float(time_limit) <= 0:
        deadline = float('inf')
        time_label = '无上限'
    else:
        deadline = time.time() + max(1.0, float(time_limit))
        time_label = '{0:.1f} 秒'.format(max(1.0, float(time_limit)))
    max_dp = explicit if explicit is not None else _MAX_LAYER
    forced_tri = None
    if start_vertices is not None:
        try:
            raw_tri = [int(v) for v in start_vertices]
        except (TypeError, ValueError):
            raise BambooError('指定外层顶点格式无效。')
        if len(set(raw_tri)) != 3 or len(raw_tri) != 3:
            raise BambooError('竹笋的指定外层顶点需要恰好 3 个不同的 portal。')
        if any(v < 0 or v >= n for v in raw_tri):
            raise BambooError('指定外层顶点不在当前 portal 列表中。')
        tri = tuple(sorted(raw_tri))
        cross = ((x[tri[1]] - x[tri[0]]) * (y[tri[2]] - y[tri[0]]) -
                 (y[tri[1]] - y[tri[0]]) * (x[tri[2]] - x[tri[0]]))
        if abs(cross) <= _EPS:
            raise BambooError('指定的三个外层顶点共线，无法构成三角形。')
        forced_tri = tri
        if limit is not None:
            bad = [(u, v, float(dist[u][v]))
                   for u, v in ((tri[0], tri[1]), (tri[1], tri[2]),
                                (tri[2], tri[0]))
                   if not _dist_ok(dist, u, v, limit)]
            if bad:
                u, v, length = bad[0]
                raise BambooError(
                    '指定的外层三角形中 portal {0}–{1} 的 link 长 {2:.0f} m，'
                    '超过硬性上限 {3:g} m；请更换外层顶点或提高上限。'
                    .format(u, v, length, float(limit)))
    left = None
    try:
        _emit_progress(progress, 0.10, '竹笋：计算几何关系')
        left = _left_bitsets(pts)
        if n > _DP_PORTAL_LIMIT:
            _emit_progress(progress, 0.16, '竹笋：快速几何搜索')
            info = _plan_bamboo_heuristic(
                pts, x, y, left, dist, layers, forced_tri, limit,
                sbul, seed, deadline, out_limit, progress=progress,
                existing_dirs=existing_dirs, existing_keys=existing_keys,
                existing_out=existing_out, variant=variant)
            if info is not None:
                return info
            if explicit is not None:
                if time_label == '无上限':
                    msg = ('portal 较多（{0} 个），已使用快速几何搜索'
                           '（无时间上限），仍未找到满足 {1} 层的竹笋方案。'
                           .format(n, explicit))
                else:
                    msg = ('portal 较多（{0} 个），已使用快速几何搜索，'
                           '但未在 {1} 内找到满足 {2} 层的竹笋方案。'
                           .format(n, time_label, explicit))
                raise BambooError(msg)
            if time_label == '无上限':
                msg = ('portal 较多（{0} 个），已使用快速几何搜索'
                       '（无时间上限），仍未找到至少 3 层的竹笋方案。'
                       .format(n))
            else:
                msg = ('portal 较多（{0} 个），已使用快速几何搜索，'
                       '但未在 {1} 内找到至少 3 层的竹笋方案。'
                       .format(n, time_label))
            raise BambooError(msg)
        dp_progress = None
        if progress is not None:
            def dp_progress(frac, msg):
                _emit_progress(progress, 0.16 + 0.44 * float(frac), msg)
        levels, geom_max = _dp_levels(
            left, x, y, n, max_dp, deadline, progress=dp_progress)
    except TimeoutError:
        raise BambooError(
            '竹笋层数 DP 在 {0}内未完成（portal 较多时最大层数枚举'
            '较慢）；请减少 portal 数量或直接指定 3–7 层。'.format(
                time_label))
    if explicit is not None:
        if explicit > geom_max:
            raise BambooError(
                '在给定 portal 中找不到能容纳 {0} 层竹笋的外层三角形'
                '（DP 得到最大 {1} 层）。'.format(explicit, geom_max))
        if forced_tri is not None:
            if not (3 <= explicit < len(levels) and
                    _cand_bits(levels, explicit, *forced_tri)):
                raise BambooError(
                    '指定的外层三角形内找不到满足 {0} 层竹笋的几何结构。'
                    .format(explicit))
        targets = [explicit]
    else:
        targets = list(range(min(_MAX_LAYER, geom_max), _MIN_LAYER - 1, -1))
        if forced_tri is not None:
            targets = [t for t in targets
                       if t < len(levels) and
                       _cand_bits(levels, t, *forced_tri)]
    if not targets:
        raise BambooError(
            '在给定 portal 中找不到能容纳至少 3 层竹笋的外层三角形。')
    state = {'calls': 0}
    for target in targets:
        if time.time() > deadline:
            break
        info = _find_plan_for_layer(pts, x, y, left, levels, dist, target,
                                    limit, sbul, seed, deadline, state,
                                    out_limit, forced_tri=forced_tri,
                                    existing_dirs=existing_dirs,
                                    existing_keys=existing_keys,
                                    existing_out=existing_out,
                                    variant=variant)
        if info is not None:
            return info
    raise BambooError(
        '在 {0}内没有找到满足层数/出度/硬性 link 长度上限的竹笋方案'
        '（请求 {1}）。'.format(time_label,
                                 layers if explicit is None
                                 else '{0} 层'.format(explicit)))


def build_bamboo_plan(plan, layers=3, under_field_limit=2000.0,
                      time_limit=120.0, seed=20261214, start_vertices=None,
                      progress=None, existing_links=None, variant=0):
    """Fill ``plan.graph`` with a bamboo (homogeneous field) plan."""
    portals = plan.portals
    sbul = [bool(p.get('sbul')) for p in portals]
    if existing_links is None:
        existing_links = [
            (int(u), int(v)) for u, v, data in plan.graph.edges(data=True)
            if data.get('existing')]
    info = plan_bamboo(
        plan.portals_gno, portals, layers, sbul=sbul,
        under_field_limit=under_field_limit, time_limit=time_limit,
        seed=seed, dist=plan.portals_dists, start_vertices=start_vertices,
        progress=progress, existing_links=existing_links, variant=variant)
    order = info['order']
    graph = plan.graph
    graph.remove_edges_from(list(graph.edges))
    graph.link_order = []
    existing_keys = set()
    idx = 0
    for o, d in existing_links or ():
        o, d = int(o), int(d)
        if o == d:
            continue
        key = (o, d) if o < d else (d, o)
        if key in existing_keys:
            continue
        existing_keys.add(key)
        graph.add_edge(o, d, order=-1 - idx, reversible=False,
                       fields=[], depends=[], existing=True)
        idx += 1
    for i, (o, d) in enumerate(order):
        graph.add_edge(int(o), int(d), order=i, reversible=False,
                       fields=[list(f) for f in info['fields'][i]],
                       depends=list(info['depends'][i]))
        graph.link_order.append((int(o), int(d)))
    graph.num_links = len(order)
    graph.num_fields = sum(len(f) for f in info['fields'])
    used_ids = set()
    for o, d in order:
        used_ids.add(int(o))
        used_ids.add(int(d))
    for flds in info['fields']:
        for tri in flds:
            for v in tri:
                used_ids.add(int(v))
    for o, d in existing_links or ():
        used_ids.add(int(o))
        used_ids.add(int(d))
    dest_counts = {}
    for (_, d) in order:
        dest_counts[d] = dest_counts.get(d, 0) + 1
    graph.max_keys = max(
        [max(0, dest_counts.get(i, 0) - int(portals[i].get('keys', 0)))
         for i in range(len(portals))] or [0])
    graph.length = float(get_path_length(graph, plan.portals_dists))
    graph.ap_portals = _AP_PER_PORTAL * (len(used_ids) or len(portals))
    graph.ap_links = _AP_PER_LINK * graph.num_links
    graph.ap_fields = _AP_PER_FIELD * graph.num_fields
    graph.ap = graph.ap_portals + graph.ap_links + graph.ap_fields
    actual_layers = int(info['layers'])
    graph.firstgen_fields = [_BambooFieldNode(depth=max(0, actual_layers - 1))]
    info['depth'] = max(0, actual_layers - 1)
    return info


class _BambooFieldNode:
    def __init__(self, depth=0):
        self.depth = depth
        self.children = []


# Imported lazily at module bottom to avoid a circular import at import time.
from .reorder import get_path_length  # noqa: E402
