#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Perfect multi-field planner (server/maxfield/perfect.py)

Implements the "perfect partition / perfect multi-field" construction
described by Nuullll/multi-field (https://github.com/Nuullll/multi-field):

  A perfect partition is a non-crossing straight-line graph on the
  portals in which every interior portal P0 has exactly three mutually
  linked neighbours P1, P2, P3, P0 is strictly inside triangle P1P2P3,
  and P0 links to all three.  A valid build order is one where, before a
  link is added, its origin is not strictly inside any triangle already
  formed by built links (target may be inside - that is what creates
  "multiple" fields, and the Ingress rule that a portal inside a field
  cannot be the origin of a new link is honoured).

Algorithm (ported from planner.py of the reference project, with the
exhaustive convex-hull triangulation / key DP replaced by a balanced
hull triangulation plus backtracking feasibility search):

  * triangle ABC with divider D splits into ABD / BCD / DCA recursively,
    until every triangle has no inner portal;
  * each internal triangle has one "jet" link (jet vertex -> D) and two
    further divider edges (X->D / D->X);
  * children receive their 3 outer edges as directed links (orientation
    propagated consistently from the parent / hull edges);
  * testFeasibility/drawOtherLinks validates a candidate orientation:
      - jets are processed inside-out (other triangle covers jet origin),
      - jet A->D needs supports BD, CD, BC, AB, AC (built first), each
        emitted link's origin must not be strictly inside a triangle
        already formed by built links,
      - the whole set of partition edges (hull chords + dividers) is
        ordered this way;
  * fields created by each link are simulated by the Ingress rule: on
    each side of the new link, the largest triangle among portals that
    are already linked to both endpoints is completed.
"""
import time
import functools
import random

import numpy as np

from .reorder import get_path_length

_AP_PER_PORTAL = 1750
_AP_PER_LINK = 313
_AP_PER_FIELD = 1250
_OUTGOING_LIMIT = 8
_OUTGOING_LIMIT_SBUL = 24


class PerfectError(ValueError):
    """Raised when a perfect partition / valid order cannot be built."""


class _Infeasible(Exception):
    pass


# ---------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------
def _cross(P, o, a, b):
    return ((P[a][0] - P[o][0]) * (P[b][1] - P[o][1])
            - (P[a][1] - P[o][1]) * (P[b][0] - P[o][0]))


def _point_in_tri_strict(P, p, a, b, c, eps=1e-12):
    """Strict barycentric test: points on edges/vertices are NOT inside."""
    x1, y1 = P[a]
    x2, y2 = P[b]
    x3, y3 = P[c]
    area = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
    if abs(area) <= 1e-15:
        return False
    s1 = ((P[p][0] - x1) * (y3 - y1) - (P[p][1] - y1) * (x3 - x1)) / area
    s2 = ((x2 - x1) * (P[p][1] - y1) - (y2 - y1) * (P[p][0] - x1)) / area
    return s1 > eps and s2 > eps and (1.0 - s1 - s2) > eps


def _convex_hull(P):
    """CCW convex hull indices (monotone chain, collinear boundary dropped)."""
    n = len(P)
    order = sorted(range(n), key=lambda i: (P[i][0], P[i][1]))

    def cr(o, a, b):
        return ((P[a][0] - P[o][0]) * (P[b][1] - P[o][1])
                - (P[a][1] - P[o][1]) * (P[b][0] - P[o][0]))

    lower = []
    for i in order:
        while len(lower) >= 2 and cr(lower[-2], lower[-1], i) <= 0:
            lower.pop()
        lower.append(i)
    upper = []
    for i in reversed(order):
        while len(upper) >= 2 and cr(upper[-2], upper[-1], i) <= 0:
            upper.pop()
        upper.append(i)
    return lower[:-1] + upper[:-1]


def _point_on_segment(P, p, a, b, tol_lin):
    if p == a or p == b:
        return False
    ax, ay = P[a]
    bx, by = P[b]
    px, py = P[p]
    dx, dy = bx - ax, by - ay
    seg_len = (dx * dx + dy * dy) ** 0.5
    if seg_len <= 0:
        return False
    cross = abs((px - ax) * dy - (py - ay) * dx) / seg_len
    if cross > tol_lin:
        return False
    dot = (px - ax) * dx + (py - ay) * dy
    return 0 < dot < seg_len * seg_len


def _scale_of(P):
    xs = [p[0] for p in P]
    ys = [p[1] for p in P]
    return max(1e-9, max(max(xs) - min(xs), max(ys) - min(ys)))


def _triangulate_hull(hull, P, tol_lin):
    """Balanced triangulation of the convex-hull polygon (CCW list)."""
    out = []

    def edge_ok(u, v):
        for p in range(len(P)):
            if p == u or p == v:
                continue
            if _point_on_segment(P, p, u, v, tol_lin):
                return False
        return True

    def rec(seq):
        m = len(seq)
        if m == 3:
            out.append((seq[0], seq[1], seq[2]))
            return True
        ks = sorted(range(1, m - 1), key=lambda k: abs((k + 1) - (m - k)))
        for k in ks:
            if k >= 2 and not edge_ok(seq[0], seq[k]):
                continue
            if k <= m - 3 and not edge_ok(seq[k], seq[-1]):
                continue
            out.append((seq[0], seq[k], seq[-1]))
            ok = True
            if k >= 2:
                ok = rec(seq[:k + 1])
            if ok and k <= m - 3:
                ok = rec(seq[k:])
            if ok:
                return True
            while out and out[-1] != (seq[0], seq[k], seq[-1]):
                out.pop()
            if out and out[-1] == (seq[0], seq[k], seq[-1]):
                out.pop()
        return False

    if not rec(list(hull)):
        raise PerfectError('无法对凸包进行三角划分（存在共线 portal）')
    return out


# ---------------------------------------------------------------------
# Reference-style links and solver
# ---------------------------------------------------------------------
class _Link:
    __slots__ = ('o', 'd', 'jet', 'tri')

    def __init__(self, o, d, jet=False, tri=None):
        self.o = o
        self.d = d
        self.jet = jet
        self.tri = tri

    def key(self):
        return (self.o, self.d) if self.o < self.d else (self.d, self.o)

    def __repr__(self):
        return '{0}->{1}{2}'.format(self.o, self.d, ' J' if self.jet else '')


class _Solver:
    def __init__(self, P, time_limit, seed=None, variant=0):
        self.P = P
        self.n = len(P)
        self.start = time.time()
        self.deadline = self.start + max(0.5, float(time_limit))
        self.variant = variant
        self.succ = {}
        self.fail = set()
        self._inside_cache = {}

    # ----- triangle strict interior mask (cached) -----
    def inside_mask(self, a, b, c):
        key = tuple(sorted((a, b, c)))
        m = self._inside_cache.get(key)
        if m is None:
            m = 0
            x, y, z = key
            for p in range(self.n):
                if p == x or p == y or p == z:
                    continue
                if _point_in_tri_strict(self.P, p, x, y, z):
                    m |= (1 << p)
            self._inside_cache[key] = m
        return m

    # ----- testFeasibility / drawOtherLinks port -----
    def _cmp_jet(self, a, b):
        if _point_in_tri_strict(self.P, a.o, b.tri[0], b.tri[1], b.tri[2]):
            return -1
        if _point_in_tri_strict(self.P, b.o, a.tri[0], a.tri[1], a.tri[2]):
            return 1
        return 0

    def feasible_sequence(self, links, total_links=None):
        """Return ordered list of _Link, or raise _Infeasible.

        total_links: if given, all partition edges that must end up built
        (the reference testFeasibility builds everything reachable from
        jet supports; remaining hull chords are appended in the caller).
        """
        by_key = {}
        for l in links:
            k = l.key()
            if k not in by_key:
                by_key[k] = l
        jets = [l for l in links if l.jet]
        adj = [set() for _ in range(self.n)]
        blocked = 0
        built = set()
        order = []

        def add(k, check_origin, link=None):
            nonlocal blocked
            l = link if link is not None else by_key.get(k)
            if l is None:
                raise _Infeasible('missing link')
            if check_origin and ((blocked >> l.o) & 1):
                raise _Infeasible('origin inside existing triangle')
            u, v = k
            common = adj[u] & adj[v]
            for w in common:
                blocked |= self.inside_mask(u, v, w)
            adj[u].add(v)
            adj[v].add(u)
            built.add(k)
            order.append(l)

        jet_keys = set(l.key() for l in jets)
        jets_sorted = sorted(jets,
                             key=functools.cmp_to_key(self._cmp_jet))

        def draw(jet):
            A = jet.o
            D = jet.d
            tri = jet.tri
            idx = tri.index(A)
            B = tri[(idx + 1) % 3]
            C = tri[(idx + 2) % 3]
            supports = ((B, D), (C, D), (B, C), (A, B), (A, C))
            for (u, v) in supports:
                k = (u, v) if u < v else (v, u)
                if k in built:
                    continue
                l = by_key.get(k)
                if l is None:
                    # reference keeps the raw Link(u, v) even when it is not
                    # in `links` (parent outer edge / another jet's support)
                    l = _Link(u, v)
                if (blocked >> l.o) & 1:
                    raise _Infeasible('origin inside existing triangle')
                if k in jet_keys:
                    return draw(self._link_for_jet(k, jets_sorted))
                add(k, check_origin=False, link=l)
            add(jet.key(), check_origin=False, link=jet)
            remaining = [j for j in jets_sorted if j.key() not in built]
            if remaining:
                return draw(remaining[0])
            return None

        if not jets:
            # leaf: nothing to order; caller appends outer edges
            return order
        draw(jets_sorted[0])
        return order

    @staticmethod
    def _link_for_jet(key, jets):
        for j in jets:
            if j.key() == key:
                return j
        raise _Infeasible('jet missing')

    # ----- recursive partition / orientation search -----
    def solve(self, A, B, C, inner, outer):
        """Find directed divider links for triangle ABC with inner points.

        outer = (link AB, link BC, link CA) with directions.
        Returns list of _Link for the dividers of this triangle and its
        descendants (outer edges excluded), or None.
        """
        if time.time() > self.deadline:
            return None
        inner_key = tuple(sorted(inner))
        key = (A, B, C, inner_key,
               outer[0].o, outer[0].d, outer[1].o, outer[1].d,
               outer[2].o, outer[2].d)
        if key in self.succ:
            return self.succ[key]
        if key in self.fail:
            return None
        if not inner:
            self.succ[key] = []
            return []

        P = self.P
        # candidate dividers, most balanced first
        cx = (P[A][0] + P[B][0] + P[C][0]) / 3.0
        cy = (P[A][1] + P[B][1] + P[C][1]) / 3.0
        cands = []
        for D in inner:
            groups = ([], [], [])
            child_tris = ((A, B, D), (B, C, D), (D, C, A))
            ok = True
            for p in inner:
                if p == D:
                    continue
                placed = False
                for gi, ct in enumerate(child_tris):
                    if _point_in_tri_strict(P, p, ct[0], ct[1], ct[2]):
                        groups[gi].append(p)
                        placed = True
                        break
                if not placed:
                    ok = False
                    break
            if not ok:
                continue
            dist = ((P[D][0] - cx) ** 2 + (P[D][1] - cy) ** 2) ** 0.5
            score = (max(len(g) for g in groups),
                     sum(len(g) * len(g) for g in groups), dist)
            cands.append((score, D, groups, child_tris))
        cands.sort(key=lambda x: x[0])
        if self.variant == 1:
            # least balanced first: tries to reach a deeper nesting tree
            cands.reverse()
        elif self.variant >= 2:
            random.Random(20261214 + self.variant).shuffle(cands)

        for _, D, groups, child_tris in cands:
            g0, g1, g2 = groups
            for jet_point in (A, B, C):
                for d_BD in (0, 1):
                    for d_CD in (0, 1):
                        if jet_point == A:
                            AD = _Link(A, D, True, (A, B, C))
                            BD = _Link(B, D) if d_BD == 1 else _Link(D, B)
                            CD = _Link(C, D) if d_CD == 1 else _Link(D, C)
                        elif jet_point == B:
                            AD = _Link(A, D) if d_CD == 1 else _Link(D, A)
                            BD = _Link(B, D, True, (A, B, C))
                            CD = _Link(C, D) if d_BD == 1 else _Link(D, C)
                        else:
                            AD = _Link(A, D) if d_BD == 1 else _Link(D, A)
                            BD = _Link(B, D) if d_CD == 1 else _Link(D, B)
                            CD = _Link(C, D, True, (A, B, C))
                        c0 = self.solve(A, B, D, g0,
                                        (outer[0], BD, AD))
                        if c0 is None:
                            continue
                        c1 = self.solve(B, C, D, g1,
                                        (outer[1], CD, BD))
                        if c1 is None:
                            continue
                        c2 = self.solve(D, C, A, g2,
                                        (CD, outer[2], AD))
                        if c2 is None:
                            continue
                        links = c0 + c1 + c2 + [AD, BD, CD]
                        try:
                            self.feasible_sequence(links + list(outer))
                        except _Infeasible:
                            continue
                        self.succ[key] = links
                        return links
        self.fail.add(key)
        return None

    def plan(self, hull_tris, groups, hull_to_inner):
        """Top level: consistent outer-edge directions across hull triangles."""
        # adjacency: hull triangles share edges (hull diagonals)
        edge_dir = {}
        chosen = [None] * len(hull_tris)
        all_links = []
        hull_edges = set()
        for tri in hull_tris:
            for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
                hull_edges.add((a, b) if a < b else (b, a))

        def dirs_for(tri, fixed, free_edges):
            # enumerate all direction assignments for this triangle's 3 edges
            edges = [(tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])]
            res = []
            k = len(edges)
            for mask in range(1 << k):
                ok = True
                out = []
                for i, (a, b) in enumerate(edges):
                    ek = (a, b) if a < b else (b, a)
                    if ek in fixed:
                        d = fixed[ek]
                    else:
                        bit = (mask >> i) & 1
                        d = (a, b) if bit else (b, a)
                    out.append(d)
                res.append(out)
            return res

        def rec(i):
            if i == len(hull_tris):
                return True
            if time.time() > self.deadline:
                return False
            tri = hull_tris[i]
            A, B, C = tri
            edges = [(A, B), (B, C), (C, A)]
            free = [(a, b) if a < b else (b, a) for a, b in edges]
            free = [ek for ek in free if ek not in edge_dir]
            for combo in dirs_for(tri, edge_dir, free):
                outer = tuple(_Link(o, d) for o, d in combo)
                inner = groups[tri]
                res = self.solve(A, B, C, inner, outer)
                if res is None:
                    continue
                conflict = False
                for (o, d) in combo:
                    ek = (o, d) if o < d else (d, o)
                    if ek in edge_dir and edge_dir[ek] != (o, d):
                        conflict = True
                        break
                if conflict:
                    continue
                added = []
                for (o, d) in combo:
                    ek = (o, d) if o < d else (d, o)
                    if ek not in edge_dir:
                        edge_dir[ek] = (o, d)
                        added.append(ek)
                start_len = len(all_links)
                chosen[i] = res
                all_links.extend(res)
                if rec(i + 1):
                    return True
                del all_links[start_len:]
                for ek in added:
                    edge_dir.pop(ek, None)
                chosen[i] = None
            return False

        if not rec(0):
            raise PerfectError('找不到无交叉且合法的完美多重连接顺序')
        # Build complete link set: subtree divider links + all outer edges
        # with the committed directions.
        links = []
        seen = set()

        def push(l):
            k = l.key()
            if k in seen:
                return
            seen.add(k)
            links.append(l)

        for l in all_links:
            push(l)
        for ek, (o, d) in edge_dir.items():
            push(_Link(o, d))
        # the root outer edges are the hull boundary edges; make sure they
        # are present (they may only appear in hull triangle outer links)
        for (a, b) in ((hull_tris[0][0], hull_tris[0][1]),
                       (hull_tris[0][1], hull_tris[0][2]),
                       (hull_tris[0][2], hull_tris[0][0])):
            ek = (a, b) if a < b else (b, a)
            if ek not in seen:
                if ek in edge_dir:
                    o, d = edge_dir[ek]
                else:
                    o, d = a, b
                    edge_dir[ek] = (o, d)
                push(_Link(o, d))
        # ensure every hull edge has a direction (all appear in some
        # triangle's outer combo); if a hull edge is missing, fall back to
        # the direction from its first triangle's outer link (it was
        # stored in edge_dir during rec).
        seq = self.feasible_sequence(links)
        # append edges not emitted by drawOtherLinks (should only be hull
        # chords not reachable via jets; emit any leftover in stable order)
        emitted = set(l.key() for l in seq)
        leftover = [l for l in links if l.key() not in emitted]
        if leftover:
            # verify leftovers are safe to append (origin not inside any
            # triangle formed by previously built edges)
            adj = [set() for _ in range(self.n)]
            blocked = 0
            for l in seq:
                u, v = l.key()
                for w in adj[u] & adj[v]:
                    blocked |= self.inside_mask(u, v, w)
                adj[u].add(v)
                adj[v].add(u)
            for l in leftover:
                if (blocked >> l.o) & 1:
                    raise PerfectError('剩余边无法在合法位置加入')
                u, v = l.key()
                for w in adj[u] & adj[v]:
                    blocked |= self.inside_mask(u, v, w)
                adj[u].add(v)
                adj[v].add(u)
                seq.append(l)
        return seq


# ---------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------
def _inside_xyz(P, x, y, a, b, c):
    ax, ay = P[a]
    bx, by = P[b]
    cx, cy = P[c]
    d1 = (x - bx) * (ay - by) - (ax - bx) * (y - by)
    d2 = (x - cx) * (by - cy) - (bx - cx) * (y - cy)
    d3 = (x - ax) * (cy - ay) - (cx - ax) * (y - ay)
    neg = d1 < 0 or d2 < 0 or d3 < 0
    pos = d1 > 0 or d2 > 0 or d3 > 0
    return not (neg and pos)


def _max_nesting_depth(P, fields):
    """Max number of other fields covering a field's centroid."""
    tris = []
    for fl in fields:
        for tri in fl:
            tris.append((int(tri[0]), int(tri[1]), int(tri[2])))
    max_depth = 0
    for (a, b, c) in tris:
        x = (P[a][0] + P[b][0] + P[c][0]) / 3.0
        y = (P[a][1] + P[b][1] + P[c][1]) / 3.0
        cnt = 0
        for (a2, b2, c2) in tris:
            if (a2, b2, c2) == (a, b, c):
                continue
            if _inside_xyz(P, x, y, a2, b2, c2):
                cnt += 1
        if cnt > max_depth:
            max_depth = cnt
    return max_depth


def plan_perfect(portals_gno, portals, sbul=None, time_limit=6.0,
                 seed=20261214, max_evals=None, target_layers=None):
    """Plan a perfect multi-field build order.

    Returns dict {order, fields, depends, orient, score}.
    """
    n = len(portals)
    if n < 3:
        raise PerfectError('至少需要 3 个 portal')
    P = [(float(p[0]), float(p[1])) for p in portals_gno]
    tol_lin = 1e-7 * _scale_of(P)
    hull = _convex_hull(P)
    h = len(hull)
    hull_set = set(hull)
    for p in range(n):
        if p in hull_set:
            continue
        for i in range(h):
            if _point_on_segment(P, p, hull[i], hull[(i + 1) % h], tol_lin):
                raise PerfectError(
                    'portal #{0} 位于凸包边界上，无法生成严格完美划分'.format(p))
    hull_tris = _triangulate_hull(hull, P, tol_lin)

    groups = {tri: [] for tri in hull_tris}
    for p in range(n):
        if p in hull_set:
            continue
        placed = False
        for tri in hull_tris:
            if _point_in_tri_strict(P, p, tri[0], tri[1], tri[2]):
                groups[tri].append(p)
                placed = True
                break
        if not placed:
            raise PerfectError(
                'portal #{0} 无法归入凸包三角划分（存在共线）'.format(p))
    for tri in groups:
        groups[tri].sort()

    def build_info(seq):
        if len(seq) != 3 * n - h - 3:
            raise PerfectError(
                '完美划分边数异常：{0} != {1}'.format(len(seq), 3 * n - h - 3))
        orient = {l.key(): (l.o, l.d) for l in seq}
        order = [(l.o, l.d) for l in seq]

        # Out-degree limit check (8 normally, 24 for SBUL portals)
        out_deg = {}
        in_deg = {}
        for (o, d) in order:
            out_deg[o] = out_deg.get(o, 0) + 1
            in_deg[d] = in_deg.get(d, 0) + 1
        for i in range(n):
            limit = _OUTGOING_LIMIT_SBUL if (sbul and sbul[i]) else _OUTGOING_LIMIT
            if out_deg.get(i, 0) > limit:
                raise PerfectError('portal #{0} 出度超过上限'.format(i))
        max_key = 0
        max_in = 0
        for i in range(n):
            din = in_deg.get(i, 0)
            max_in = max(max_in, din)
            need = din - int(portals[i].get('keys', 0))
            if need > max_key:
                max_key = need
        score = (max_key, max_in, max(out_deg.values()) if out_deg else 0)

        # Fields created by each link (Ingress rule: on each side of the new
        # link, the largest triangle among portals already linked to both
        # endpoints is completed).
        adj = [set() for _ in range(n)]
        fields_for_link = []
        depends_for_link = []
        for (o, d) in order:
            cand = adj[o] & adj[d]
            left = []
            right = []
            for w in cand:
                cr = _cross(P, o, d, w)
                if cr > 0:
                    left.append((abs(cr), w))
                elif cr < 0:
                    right.append((abs(cr), w))
            fields = []
            for group in (left, right):
                if group:
                    group.sort()
                    w = group[-1][1]
                    fields.append((o, d, w))
            fields_for_link.append(fields)
            deps = []
            for (fo, fd, fw) in fields:
                for a, b in ((fo, fw), (fd, fw)):
                    k = (a, b) if a < b else (b, a)
                    e = orient[k]
                    if e not in deps:
                        deps.append(e)
            depends_for_link.append(deps)
            adj[o].add(d)
            adj[d].add(o)

        depth = _max_nesting_depth(P, fields_for_link)
        return {
            'order': order,
            'fields': fields_for_link,
            'depends': depends_for_link,
            'orient': orient,
            'score': score,
            'depth': depth,
            'layers': (depth + 1) if depth else 0,
        }

    # target_layers is a best-effort nesting-depth preference: the first
    # valid solution is returned unless it misses the target, in which case
    # a few alternate divider orderings are tried within the time budget.
    deadline = time.time() + max(0.5, float(time_limit))
    attempts = 1 if target_layers is None else 6
    best = None
    last_error = None
    for variant in range(attempts):
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        if target_layers is None or variant == 0:
            slice_limit = remaining
        else:
            slice_limit = max(0.5, remaining / (attempts - variant))
        solver = _Solver(P, slice_limit, seed=seed, variant=variant)
        try:
            seq = solver.plan(hull_tris, groups, None)
            info = build_info(seq)
        except PerfectError as exc:
            last_error = exc
            continue
        if target_layers is None or info['layers'] == target_layers:
            return info
        if best is None or (
                abs(info['layers'] - target_layers)
                < abs(best['layers'] - target_layers)):
            best = info
    if best is not None:
        return best
    if last_error is not None:
        raise last_error
    raise PerfectError('找不到无交叉且合法的完美多重连接顺序')


def build_perfect_plan(plan, time_limit=6.0, seed=20261214,
                       target_layers=None):
    """Fill ``plan.graph`` with a perfect multi-field plan."""
    portals = plan.portals
    sbul = [bool(p.get('sbul')) for p in portals]
    info = plan_perfect(plan.portals_gno, portals, sbul,
                        time_limit=time_limit, seed=seed,
                        target_layers=target_layers)
    order = info['order']
    graph = plan.graph
    graph.remove_edges_from(list(graph.edges))
    graph.link_order = []
    for i, (o, d) in enumerate(order):
        graph.add_edge(int(o), int(d), order=i, reversible=True,
                       fields=[list(f) for f in info['fields'][i]],
                       depends=list(info['depends'][i]))
        graph.link_order.append((int(o), int(d)))
    graph.firstgen_fields = None
    graph.num_links = len(order)
    graph.num_fields = sum(len(f) for f in info['fields'])
    dest = [int(d) for (_, d) in order]
    graph.max_keys = max(0, max(dest.count(i) - int(portals[i].get('keys', 0))
                                for i in range(len(portals))))
    graph.length = float(get_path_length(graph, plan.portals_dists))
    graph.ap_portals = _AP_PER_PORTAL * len(portals)
    graph.ap_links = _AP_PER_LINK * graph.num_links
    graph.ap_fields = _AP_PER_FIELD * graph.num_fields
    graph.ap = graph.ap_portals + graph.ap_links + graph.ap_fields
    # Nesting depth (max number of other fields strictly containing a
    # field centroid, +1) for the stats card; perfect plans have no
    # first-generation field tree, so provide a tiny stand-in node.
    depth = info.get('depth')
    if depth is None:
        try:
            P = [(float(p[0]), float(p[1])) for p in plan.portals_gno]
            depth = _max_nesting_depth(P, info['fields'])
            info['depth'] = depth
        except Exception:
            depth = None
    if depth is not None:
        graph.firstgen_fields = [_FieldNode(depth=depth)]
    else:
        graph.firstgen_fields = None
    return info


class _FieldNode:
    def __init__(self, depth=0, children=None):
        self.depth = depth
        self.children = children or []
