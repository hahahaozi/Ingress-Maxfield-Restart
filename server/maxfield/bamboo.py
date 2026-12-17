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
  * 起点在已有 field 内时 link 长度不超过 under_field_limit（默认 2km），
    因此长边只能从外层 3 个顶点出发；
  * 每个 portal 作为起点的 link 数不超过最多 40 条（4×SBUL 上限）。

出度与长度限制通过最终 link 定向（最大流）求解；长度规则同时在递归
选中心时剪枝，避免生成必然无法定向的几何结构。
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


def _dp_levels(left, x, y, n, max_layer, deadline):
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
    for layer in range(2, max_layer + 1):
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
        levels.append(cur)
        B = cur
        if true_count == 0:
            break
    return levels, len(levels) - 1


def _root_candidates(levels, layer, n, x, y, left, seed,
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
                limit, failures, deadline, state):
    """Choose centers recursively while enforcing the under-field 2km rule."""
    if depth <= 1:
        return _Node(verts)
    state['calls'] += 1
    if (state['calls'] & 127) == 0 and time.time() > deadline:
        raise TimeoutError('竹笋几何搜索超时')
    key = (tuple(sorted(verts)), int(depth))
    if key in failures:
        return None
    a, b, c = verts
    cand = _cand_bits(levels, depth, a, b, c) & _inside_bits(
        left, x, y, a, b, c)
    if not cand:
        failures.add(key)
        return None
    # Build a candidate list, filtering long interior-interior edges and
    # ordering by balanced sub-triangle areas (centroid-like centers first).
    ax, ay = x[a], y[a]
    bx, by = x[b], y[b]
    cx, cy = x[c], y[c]
    items = []
    bits = cand
    while bits:
        low = bits & -bits
        p = low.bit_length() - 1
        bits ^= low
        if limit is not None:
            bad = False
            for v in (a, b, c):
                if v not in outer_set and not _dist_ok(dist, p, v, limit):
                    bad = True
                    break
            if bad:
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
    for _, p in items:
        child_nodes = []
        ok = True
        for child in ((a, b, p), (b, c, p), (c, a, p)):
            node = _build_tree(points, x, y, left, levels, dist, child,
                               depth - 1, outer_set, limit, failures,
                               deadline, state)
            if node is None:
                ok = False
                break
            child_nodes.append(node)
        if ok:
            return _Node(verts, p, child_nodes)
    failures.add(key)
    return None


def _orient_edges(points, edges, outer_set, out_limit, limit, dist):
    """
    Choose an origin endpoint for every undirected edge under outbound caps
    and the under-field length rule. Returns list of (origin, dest) or None.
    """
    n = len(points)
    m = len(edges)
    S = ('s',)
    T = ('t',)
    G = nx.DiGraph()
    allowed = []
    for idx, (u, v) in enumerate(edges):
        e = ('e', idx)
        G.add_edge(S, e, capacity=1)
        ends = []
        lo = _dist_ok(dist, u, v, limit)
        for origin, other in ((u, v), (v, u)):
            # Only the outer boundary vertices are never covered by a field;
            # every other portal is inside the outer field when it links.
            if lo or origin in outer_set:
                ends.append(origin)
                G.add_edge(e, ('v', origin), capacity=1)
        if not ends:
            return None
        allowed.append(ends)
    for i in range(n):
        G.add_edge(('v', i), T, capacity=int(out_limit))
    try:
        value, flow = nx.maximum_flow(G, S, T)
    except Exception:
        return None
    if value < m:
        return None
    result = []
    for idx, (u, v) in enumerate(edges):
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


def _build_plan_info(points, dist, root, outer_tri, outer_set, limit,
                     n_layers, out_limit=_OUTGOING_LIMIT):
    """Flatten recursive tree into ordered links/fields/depends + orient."""
    edges = []
    edge_fields = []
    edge_deps = []
    edge_key_to_id = {}

    def ensure_edge(u, v):
        key = (u, v) if u < v else (v, u)
        if key in edge_key_to_id:
            return edge_key_to_id[key]
        eid = len(edges)
        edge_key_to_id[key] = eid
        edges.append(key)
        edge_fields.append([])
        edge_deps.append(set())
        return eid

    A, B, C = outer_tri
    ab = ensure_edge(A, B)
    bc = ensure_edge(B, C)
    ca = ensure_edge(C, A)
    edge_fields[ca].append((A, B, C))
    edge_deps[ca].update((ab, bc))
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
        edge_deps[pb].update((eab, pa))
        edge_fields[pc].append((b, c, p))
        edge_deps[pc].update((ebc, pb))
        edge_fields[pc].append((c, a, p))
        edge_deps[pc].update((eca, pa))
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
    oriented = _orient_edges(points, edges, outer_set, out_limit, limit, dist)
    if oriented is None:
        raise _OrientFailed(
            '找到了竹笋几何结构，但在出度上限（每个 portal 最多 {0} 条出站 '
            'link）与 2km under-field 规则下无法为所有 link 选择合法起点；'
            '请收小外层三角形（使内部 link 不超过 2km）或减少层数。'.format(
                int(out_limit)))
    edge_order = list(range(len(edges)))
    order = [oriented[i] for i in edge_order]
    fields = [[list(t) for t in edge_fields[i]] for i in edge_order]
    depends = [[oriented[d] for d in edge_deps[i]] for i in edge_order]
    return {
        'order': order,
        'fields': fields,
        'depends': depends,
        'layers': int(n_layers),
        'counts': _counts(n_layers),
        'score': len(order),
    }


class _OrientFailed(Exception):
    pass


def _find_plan_for_layer(points, x, y, left, levels, dist, layer, outer_limit,
                         sbul, seed, deadline, state, out_limit):
    candidates = _root_candidates(levels, layer, len(points), x, y, left, seed)
    if not candidates:
        return None
    for tri in candidates:
        if time.time() > deadline:
            raise TimeoutError('竹笋求解超时')
        outer_set = set(tri)
        failures = set()
        try:
            root = _build_tree(points, x, y, left, levels, dist, tri,
                               layer, outer_set, outer_limit, failures,
                               deadline, state)
        except TimeoutError:
            raise
        if root is None:
            continue
        try:
            return _build_plan_info(points, dist, root, tri, outer_set,
                                    outer_limit, layer, out_limit)
        except _OrientFailed:
            continue
    return None


def plan_bamboo(portals_gno, portals, layers, sbul=None,
                under_field_limit=2000.0, time_limit=120.0,
                seed=20261214, dist=None, out_limit=_OUTGOING_LIMIT):
    """
    Build a homogeneous (bamboo) field plan of ``layers`` layers.

    ``layers`` may be an integer 3..7 or 'max' (find the largest achievable
    layer count up to 7).  Returns a dict with order/fields/depends/layers/
    counts/score.
    """
    layers = _parse_layers(layers)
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
    deadline = time.time() + max(1.0, float(time_limit))
    max_dp = explicit if explicit is not None else _MAX_LAYER
    try:
        left = _left_bitsets(pts)
        levels, geom_max = _dp_levels(left, x, y, n, max_dp, deadline)
    except TimeoutError:
        raise BambooError(
            '竹笋层数 DP 在 {0:.1f} 秒内未完成（portal 较多时最大层数枚举'
            '较慢）；请减少 portal 数量或直接指定 3–7 层。'.format(
                max(1.0, float(time_limit))))
    if explicit is not None:
        if explicit > geom_max:
            raise BambooError(
                '在给定 portal 中找不到能容纳 {0} 层竹笋的外层三角形'
                '（DP 得到最大 {1} 层）。'.format(explicit, geom_max))
        targets = [explicit]
    else:
        targets = list(range(min(_MAX_LAYER, geom_max), _MIN_LAYER - 1, -1))
    if not targets:
        raise BambooError(
            '在给定 portal 中找不到能容纳至少 3 层竹笋的外层三角形。')
    state = {'calls': 0}
    for target in targets:
        if time.time() > deadline:
            break
        info = _find_plan_for_layer(pts, x, y, left, levels, dist, target,
                                    limit, sbul, seed, deadline, state,
                                    out_limit)
        if info is not None:
            return info
    raise BambooError(
        '在 {0:.1f} 秒内没有找到满足层数/2km/出度限制的竹笋方案'
        '（请求 {1}）。'.format(max(1.0, float(time_limit)),
                                 layers if explicit is None
                                 else '{0} 层'.format(explicit)))


def build_bamboo_plan(plan, layers=3, under_field_limit=2000.0,
                      time_limit=120.0, seed=20261214):
    """Fill ``plan.graph`` with a bamboo (homogeneous field) plan."""
    portals = plan.portals
    sbul = [bool(p.get('sbul')) for p in portals]
    info = plan_bamboo(
        plan.portals_gno, portals, layers, sbul=sbul,
        under_field_limit=under_field_limit, time_limit=time_limit,
        seed=seed, dist=plan.portals_dists)
    order = info['order']
    graph = plan.graph
    graph.remove_edges_from(list(graph.edges))
    graph.link_order = []
    for i, (o, d) in enumerate(order):
        graph.add_edge(int(o), int(d), order=i, reversible=False,
                       fields=[list(f) for f in info['fields'][i]],
                       depends=list(info['depends'][i]))
        graph.link_order.append((int(o), int(d)))
    graph.num_links = len(order)
    graph.num_fields = sum(len(f) for f in info['fields'])
    dest_counts = {}
    for (_, d) in order:
        dest_counts[d] = dest_counts.get(d, 0) + 1
    graph.max_keys = max(
        [max(0, dest_counts.get(i, 0) - int(portals[i].get('keys', 0)))
         for i in range(len(portals))] or [0])
    graph.length = float(get_path_length(graph, plan.portals_dists))
    graph.ap_portals = _AP_PER_PORTAL * len(portals)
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
