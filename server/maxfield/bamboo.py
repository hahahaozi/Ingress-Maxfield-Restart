# -*- coding: utf-8 -*-
"""
Ingress Maxfield - bamboo.py

「竹笋」（完全多重 / Homogeneous fields）规划。

结构：选一个外层三角形 ABC，在三角形内取一个中心 portal P 连到 A/B/C，
得到三个子三角形 ABP / BCP / CAP；如果每个子三角形都按同样方式递归
细分 r 层，那么外层三角形内每个点恰好被 r+1 重 field 覆盖。所需数量：

    P(n) = 3 + (3**(n-1) - 1) / 2      个 portal
    L(n) = 3 * (3**(n-1) + 1) / 2      条 link
    F(n) = (3**n - 1) / 2              个 field

规划分两步：
1. 几何搜索：递归找满足层数要求的实际 portal 三角形（不要求中心在
   正中央，只要严格在三角形内且子三角形能继续递归）。
2. 定向：为每条无向边选择一个施工起点，使每个 portal 的「起点 link」
   数量不超过上限（普通 8 条 / 带 2×SBUL 24 条），并满足 2km 规则：
   起点在已建成 field 内时，link 长度不得超过 under_field_limit；
   因此长边只能从外层顶点出发。

本实现参考了 Konano/Ingress-Field-Design 的 HCF 结构，但使用实际
portal 坐标，并额外处理起点限制与出度上限。
"""

from __future__ import annotations

import math
import random
import time

import networkx as nx
import numpy as np
from scipy.spatial import ConvexHull

_AP_PER_PORTAL = 1750
_AP_PER_LINK = 313
_AP_PER_FIELD = 1250
_OUTGOING_LIMIT = 8
_OUTGOING_LIMIT_SBUL = 24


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


def _counts(layers):
    n = int(layers)
    return {
        'portals': _need_portals(n),
        'links': 3 * (3 ** (n - 1) + 1) // 2,
        'fields': (3 ** n - 1) // 2,
    }


def _inside_mask(points, a, b, c, eps=1e-12):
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


def _solve_triangle(points, dist, verts, depth, outer_set, limit, cache,
                    deadline, state, eps=1e-12):
    """
    Recursively find a bamboo subtree of ``depth`` additional layers inside
    triangle ``verts`` (which is already a field). depth=0 means leaf.
    Returns _Node or None.
    """
    if depth == 0:
        return _Node(verts)
    state['calls'] += 1
    if state['calls'] % 64 == 0 and time.time() > deadline:
        raise TimeoutError()
    key = (tuple(sorted(verts)), int(depth))
    if key in cache:
        return cache[key]
    a, b, c = verts
    mask = _inside_mask(points, a, b, c)
    for v in (a, b, c):
        mask[v] = False
    pool = np.flatnonzero(mask)
    if len(pool) < (3 ** depth - 1) // 2:
        cache[key] = None
        return None
    need_child = 0 if depth == 1 else (3 ** (depth - 1) - 1) // 2
    candidates = []
    pset = points
    for p in pool:
        p = int(p)
        # Any edge from a centre (inside outer field) to an interior vertex
        # that is longer than the limit can never be built legally.
        bad = False
        for v in (a, b, c):
            if v not in outer_set and not _dist_ok(dist, p, v, limit):
                bad = True
                break
        if bad:
            continue
        # Count strictly interior portals of the three child triangles.
        submask_ab = _inside_mask(points, a, b, p)
        submask_bc = _inside_mask(points, b, c, p)
        submask_ca = _inside_mask(points, c, a, p)
        n1 = int(submask_ab.sum())
        n2 = int(submask_bc.sum())
        n3 = int(submask_ca.sum())
        if depth > 1 and (n1 < need_child or n2 < need_child or n3 < need_child):
            continue
        # Balance score: prefer balanced splits (fractal centre-like).
        score = (max(n1, n2, n3), -(min(n1, n2, n3)), n1 + n2 + n3)
        candidates.append((score, p))
    candidates.sort(key=lambda item: item[0])
    for _, p in candidates:
        child_nodes = []
        ok = True
        for child in ((a, b, p), (b, c, p), (c, a, p)):
            node = _solve_triangle(points, dist, child, depth - 1,
                                   outer_set, limit, cache, deadline, state)
            if node is None:
                ok = False
                break
            child_nodes.append(node)
        if ok:
            result = _Node(verts, p, child_nodes)
            cache[key] = result
            return result
    cache[key] = None
    return None


def _outer_candidates(points, num_need, seed, try_all_limit=40, max_candidates=250):
    n = len(points)
    if n < 3:
        return []
    try:
        hull = ConvexHull(points)
        hull_idx = [int(i) for i in hull.vertices]
    except Exception:
        hull_idx = list(range(n))
    combos = set()
    hlen = len(hull_idx)
    if hlen <= 120:
        for i in range(hlen):
            for j in range(i + 1, hlen):
                for k in range(j + 1, hlen):
                    combos.add(tuple(sorted((hull_idx[i], hull_idx[j], hull_idx[k]))))
    if n <= try_all_limit:
        for i in range(n):
            for j in range(i + 1, n):
                for k in range(j + 1, n):
                    combos.add((i, j, k))
    else:
        rng = random.Random(seed)
        for _ in range(4000):
            combos.add(tuple(sorted(rng.sample(range(n), 3))))
    scored = []
    # Limit raw candidate count to keep the check cheap.
    all_combos = list(combos)
    if len(all_combos) > 6000:
        all_combos = all_combos[:6000]
    for tri in all_combos:
        a, b, c = tri
        cnt = int(_inside_mask(points, a, b, c).sum())
        if cnt < num_need:
            continue
        # Small triangle area preference (after enough interior points).
        ax, ay = points[a]
        bx, by = points[b]
        cx, cy = points[c]
        area = abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax))
        scored.append((cnt, area, tri))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:max_candidates]]


def _orient_edges(points, edges, outer_set, sbul, limit, dist):
    """
    Choose an origin endpoint for every undirected edge under outbound caps
    and the under-field length rule. Returns list of (origin, dest) or None.
    """
    n = len(points)
    caps = []
    for i in range(n):
        caps.append(_OUTGOING_LIMIT_SBUL if (sbul and sbul[i])
                    else _OUTGOING_LIMIT)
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
            # A portal on the outer boundary is not under a field when it
            # emits its outer links; any interior portal is inside the outer
            # field once ABC is built.
            if lo or origin in outer_set:
                ends.append(origin)
                G.add_edge(e, ('v', origin), capacity=1)
        if not ends:
            return None
        allowed.append(ends)
    for i in range(n):
        G.add_edge(('v', i), T, capacity=caps[i])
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


def plan_bamboo(portals_gno, portals, layers, sbul=None,
                under_field_limit=2000.0, time_limit=120.0,
                seed=20261214, dist=None):
    """
    Build a homogeneous (bamboo) field plan of exactly ``layers`` layers.

    Returns dict with keys:
      order: list[(origin, dest)]
      fields: list[list[(v0,v1,v2)]] per link
      depends: list[list[(origin,dest)]] per link
      layers: requested layers
      counts: {'portals','links','fields'}
      score: arbitrary quality score (higher better)
    """
    n_layers = int(layers)
    if n_layers < 2:
        raise BambooError('竹笋层数至少为 2 层。')
    if n_layers > 8:
        raise BambooError('竹笋层数过大（最多 8 层）。')
    pts = np.asarray(portals_gno, dtype=float)
    n = len(pts)
    need = _counts(n_layers)
    if n < need['portals']:
        raise BambooError(
            '竹笋 {0} 层至少需要 {1} 个 portal（当前 {2} 个）；'
            'portal 数量不足。'.format(n_layers, need['portals'], n))
    if under_field_limit is not None and float(under_field_limit) <= 0:
        under_field_limit = None
    limit = None if under_field_limit is None else float(under_field_limit)
    if dist is None:
        # Gnomonic coordinates are in radians; convert to metres.
        _R = 6371000.0
        diff = pts[:, None, :] - pts[None, :, :]
        dist = np.hypot(diff[..., 0], diff[..., 1]) * _R
    if sbul is None:
        sbul = [bool(p.get('sbul')) for p in portals]
    deadline = time.time() + max(1.0, float(time_limit))
    state = {'calls': 0}
    need_inner = (3 ** (n_layers - 1) - 1) // 2
    candidates = _outer_candidates(pts, need_inner, seed)
    if not candidates:
        raise BambooError(
            '在给定 portal 中找不到能容纳 {0} 层竹笋的外层三角形。'
            .format(n_layers))
    last_reason = None
    for tri in candidates:
        if time.time() > deadline:
            break
        cache = {}
        outer_set = {tri[0], tri[1], tri[2]}
        try:
            root = _solve_triangle(pts, dist, tri, n_layers - 1,
                                   outer_set, limit, cache, deadline, state)
        except TimeoutError:
            break
        if root is None:
            continue
        # Re-check: strict interior count for outer must cover all nodes.
        try:
            info = _build_plan_info(pts, dist, root, tri, outer_set,
                                    sbul, limit, n_layers)
        except _OrientFailed as exc:
            last_reason = str(exc)
            continue
        return info
    if last_reason:
        raise BambooError(last_reason)
    raise BambooError(
        '在 {0:.1f} 秒内没有找到满足 {1} 层竹笋结构的 portal 组合'
        '（需要外层三角形内递归找到 {2} 个中心点，并满足 2km/出度限制）；'
        '请检查 portal 分布或减少层数。'.format(
            max(1.0, float(time_limit)), n_layers, need_inner))


class _OrientFailed(Exception):
    pass


def _build_plan_info(points, dist, root, outer_tri, outer_set, sbul, limit,
                     n_layers):
    """Flatten recursive tree into ordered links/fields/depends + orient."""
    edges = []          # index -> (u, v) canonical
    edge_fields = []    # per edge list of triangles
    edge_deps = []      # per edge set of edge ids
    edge_order = []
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
        edge_order.append(eid)
        return eid

    A, B, C = outer_tri
    ab = ensure_edge(A, B)
    bc = ensure_edge(B, C)
    ca = ensure_edge(C, A)
    # Field ABC created by the third outer edge CA.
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
        # Insertion order: p-a, p-b, p-c.
        eab = bnd[(min(a, b), max(a, b))]
        ebc = bnd[(min(b, c), max(b, c))]
        eca = bnd[(min(c, a), max(c, a))]
        # field (a,b,p) last link pb; depends on ab and pa
        edge_fields[pb].append((a, b, p))
        edge_deps[pb].update((eab, pa))
        # field (b,c,p) last link pc; depends on bc and pb
        edge_fields[pc].append((b, c, p))
        edge_deps[pc].update((ebc, pb))
        # field (c,a,p) also last link pc; depends on ca and pa
        edge_fields[pc].append((c, a, p))
        edge_deps[pc].update((eca, pa))
        if node.children:
            ch = node.children
            # children are ordered (a,b,p), (b,c,p), (c,a,p)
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
    oriented = _orient_edges(points, edges, outer_set, sbul, limit, dist)
    if oriented is None:
        raise _OrientFailed(
            '找到了竹笋几何结构，但在出度上限（普通 8 / 带 2 SBUL 24）'
            '与 2km under-field 规则下无法为所有 link 选择合法起点；'
            '可以把外层三角形收小到所有内部边不超过 2km，或给外层顶点加 SBUL。')
    eid_to_pair = oriented
    order = [eid_to_pair[i] for i in edge_order]
    fields = [[list(t) for t in edge_fields[i]] for i in edge_order]
    depends = []
    for i in edge_order:
        depends.append([eid_to_pair[d] for d in edge_deps[i]])
    return {
        'order': order,
        'fields': fields,
        'depends': depends,
        'layers': int(n_layers),
        'counts': _counts(n_layers),
        'score': len(order),
    }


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
    depth = int(layers)
    # planbuild._field_nesting_depth reports 1 + max node.depth, so the
    # synthetic node stores layers - 1 to make the stats card show N.
    graph.firstgen_fields = [_BambooFieldNode(depth=max(0, depth - 1))]
    info['depth'] = max(0, depth - 1)
    return info


class _BambooFieldNode:
    def __init__(self, depth=0):
        self.depth = depth
        self.children = []


# Imported lazily at module bottom to avoid a circular import at import time.
from .reorder import get_path_length  # noqa: E402
