#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - planbuild.py

Glue between the maxfield optimisation library and the web API: run a
plan and serialise everything the frontend needs into plain JSON.
"""

import datetime
import itertools
import json
import math
import os
import random
import re
import shutil
import tempfile
import time
import traceback

import numpy as np

from .maxfield.maxfield import parse_portal_text, __version__
from .maxfield.plan import Plan
from .maxfield.generator import Generator
from .maxfield.field import _interior_portals, _inside_triangle
from .maxfield.bamboo import build_bamboo_plan, BambooError
from .maxfield.validate import collect_fields, validate_plan


def _as_int(value):
    return int(value)


def _as_float(value):
    return float(value)


def _sbul_used(out_degree):
    """理论所需 SBUL 数：基础 8 出度，每个 SBUL +8，最多 4 个（40 出度）。"""
    return min(4, max(0, (int(out_degree) - 8 + 7) // 8))


def _jsonable(value):
    """
    Recursively convert numpy scalars/arrays and tuple keys into plain
    JSON-serialisable Python objects.

    ``json`` cannot serialise ``numpy.int64`` / ``numpy.float64`` /
    ``numpy.ndarray``; some parts of the maxfield library return numpy
    values for historical reasons, so the whole API payload is passed
    through this converter before it leaves the backend.
    """
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _norm_name(name):
    """Normalise a portal name for the soft zone lookup."""
    return str(name).strip().lower().replace(' ', '')


def _parse_zones(text, portals):
    """
    Parse the optional soft zone constraint.

    Format: one zone per line, ``区域名: portal 名1, portal 名2 ...``
    (a full-width ``：`` is accepted too). Returns ``(zone_of, zones)``
    where ``zone_of`` is a list aligned with ``portals`` holding the
    zone id (-1 = portal outside every zone) and ``zones`` is a list of
    ``{'name': ..., 'count': ...}``.

    Raises ValueError for malformed lines, unknown portal names and
    portals listed in more than one zone.
    """
    zone_of = [-1] * len(portals)
    zones = []
    text = str(text or '').strip()
    if not text:
        return zone_of, zones

    def key_of(value):
        # 归一化：小写、去空格与常见分隔符。portal 名本身可能带冒号/逗号
        # （如 “Early Hotels: Dining, Dancing, and the Mail”），所以按已知
        # 名称做“最长前缀”匹配，而不是按逗号硬切。
        return ''.join(ch for ch in str(value).lower()
                       if ch not in ' \t,，、;；')

    by_key = {}
    for i, portal in enumerate(portals):
        key = key_of(portal['name'])
        if key:
            by_key.setdefault(key, i)
    ordered_keys = sorted(by_key, key=len, reverse=True)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if ':' in line:
            zone_name, rest = line.split(':', 1)
        elif '：' in line:
            zone_name, rest = line.split('：', 1)
        else:
            raise ValueError(
                '区域约束格式应为「区域名: portal 名1, portal 名2 …」，'
                '无法解析该行：{0}'.format(line))
        zone_name = zone_name.strip()
        if not zone_name:
            raise ValueError('区域名为空：{0}'.format(line))
        key_rest = key_of(rest)
        if not key_rest:
            raise ValueError('区域「{0}」没有指定 portal。'.format(zone_name))
        zone_id = len(zones)
        count = 0
        pos = 0
        while pos < len(key_rest):
            matched = None
            for key in ordered_keys:
                if key_rest.startswith(key, pos):
                    matched = key
                    break
            if matched is None:
                raise ValueError(
                    '区域「{0}」里有一段 portal 名无法识别（接近：{1}）'
                    .format(zone_name, rest.strip()[-16:]))
            idx = by_key[matched]
            if zone_of[idx] != -1:
                raise ValueError(
                    'portal 名「{0}」出现在多个区域里。'
                    .format(portals[idx]['name']))
            zone_of[idx] = zone_id
            count += 1
            pos += len(matched)
        if count == 0:
            raise ValueError('区域「{0}」没有指定 portal。'.format(zone_name))
        zones.append({'name': zone_name, 'count': count, 'strict': False})
    return zone_of, zones


def _merge_zones(zone_of, zones, blocked_of, blocked_zones, portals):
    """
    Merge the "允许串区" zones with the "禁止串区" zones.

    Zone ids are offset so both lists share one id space; blocked zones
    get ``strict: True``. Raises ValueError when a zone name or a portal
    appears in both lists.
    """
    if not blocked_zones:
        return zone_of, zones
    allow_names = {zone['name'] for zone in zones}
    for zone in blocked_zones:
        if zone['name'] in allow_names:
            raise ValueError(
                '区域名「{0}」同时出现在允许串区与禁止串区里。'
                .format(zone['name']))
    offset = len(zones)
    for i, zid in enumerate(blocked_of):
        if zid < 0:
            continue
        if zone_of[i] != -1:
            raise ValueError(
                'portal 名「{0}」同时出现在允许串区与禁止串区里。'
                .format(portals[i]['name']))
        zone_of[i] = zid + offset
    zones = zones + [dict(zone, strict=True) for zone in blocked_zones]
    return zone_of, zones


def _match_portal_name(portals, name):
    """
    Resolve one portal name against the parsed portal list.

    Exact (normalised) matches win; otherwise unique prefix matches are
    accepted so names may be abbreviated the same way as in zones.
    Returns ``(gno, None)`` on success or ``(None, candidates)`` where
    ``candidates`` lists ambiguous matches (possibly empty).
    """
    norm = _norm_name(name)
    if not norm:
        return None, []
    exact = [i for i, p in enumerate(portals)
             if _norm_name(p['name']) == norm]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, [portals[i] for i in exact]
    matches = [i for i, p in enumerate(portals)
               if _norm_name(p['name']).startswith(norm)]
    if len(matches) == 1:
        return matches[0], None
    return None, [portals[i] for i in matches]


def _complete_start_triangle(portals, gnos):
    """Given 1-2 portal indices, pick the remaining vertices from ``portals``
    to form a non-degenerate triangle, maximising its area near the given
    vertices.  Returns ``(triple, added)``.  Raises ValueError when the
    remaining portals cannot form a valid triangle at all."""
    import math

    lats = [p['lat'] for p in portals]
    coslat = math.cos(math.radians(sum(lats) / len(lats)))
    pts = [(p['lon'] * coslat, p['lat']) for p in portals]

    def area2(i, j, k):
        x0, y0 = pts[i]
        x1, y1 = pts[j]
        x2, y2 = pts[k]
        return abs((x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0))

    gnos = list(gnos)
    cand = [i for i in range(len(portals)) if i not in gnos]
    if not cand:
        raise ValueError('指定顶点之外没有可用 portal 来补全三角形，请直接指定 3 个顶点。')
    cx = sum(pts[g][0] for g in gnos) / len(gnos)
    cy = sum(pts[g][1] for g in gnos) / len(gnos)
    cand.sort(key=lambda i: (pts[i][0] - cx) ** 2 + (pts[i][1] - cy) ** 2)
    near = cand[:40]
    best = None
    best_area = 0.0
    if 3 - len(gnos) == 2:
        for a in range(len(near)):
            for b in range(a + 1, len(near)):
                i, j = near[a], near[b]
                ar = area2(gnos[0], i, j)
                if ar > best_area:
                    best_area = ar
                    best = (i, j)
    else:
        for i in near:
            ar = area2(gnos[0], gnos[1], i)
            if ar > best_area:
                best_area = ar
                best = (i,)
    if best is None or best_area < 1e-14:
        raise ValueError('无法用附近的 portal 自动补全三角形，请直接指定 3 个顶点。')
    return gnos + list(best), list(best)


def _start_triple_candidates(portals, start_sel, mode, limit=12):
    """Candidate starting triangles honouring the specified vertices.

    The first entry is the auto-completed triple from
    ``_parse_start_vertices``; the remaining entries replace the
    auto-completed vertex/vertices with other nearby portals.  Some
    triangles cannot be decomposed by the requested strategy at all
    (the split-point heuristic dead-ends), so trying a few nearby
    variants avoids failing the whole run.  With three explicitly
    specified vertices their permutations are tried instead.
    """
    import itertools

    spec = list(start_sel['specified'])
    if len(spec) == 3:
        return [tuple(p) for p in itertools.permutations(spec)][:limit]
    pts = [(p['lon'] * math.cos(math.radians(p['lat'])), p['lat'])
           for p in portals]
    cx = sum(pts[g][0] for g in spec) / len(spec)
    cy = sum(pts[g][1] for g in spec) / len(spec)
    near = [i for i in range(len(portals)) if i not in spec]
    near.sort(key=lambda i: (pts[i][0] - cx) ** 2 + (pts[i][1] - cy) ** 2)
    near = near[:12]
    cands = []
    if mode == 'single':
        for a, b in itertools.combinations(near, 2):
            cands.append((spec[0], a, b))
    elif mode == 'dual':
        for c in near:
            cands.append((c, spec[0], spec[1]))
    else:  # triple with 1-2 specified vertices
        if len(spec) == 2:
            for c in near:
                cands.append((spec[0], spec[1], c))
        else:
            for a, b in itertools.combinations(near, 2):
                cands.append((spec[0], a, b))
    return cands[:limit]


def _specified_off_hull_warning(portals, start_sel, hull):
    """Explain why a user-specified start vertex cannot be used.

    The outermost field triangle must contain every portal, so all of its
    vertices must lie on the convex hull of the portal set.  Returns None
    if every specified vertex is on the hull.
    """
    hull = [int(g) for g in hull]
    hull_set = set(hull)
    off = [int(g) for g in start_sel['specified'] if int(g) not in hull_set]
    if not off:
        return None
    names = '、'.join(portals[g]['name'] for g in off)
    hull_names = '、'.join(portals[g]['name'] for g in hull[:10])
    more = ' 等' if len(hull) > 10 else ''
    return (
        '指定顶点「{0}」不在 portal 集合的凸包（最外层边界）上，'
        '无法作为最外层起始三角形的顶点（最大化/竹笋模式的指定顶点'
        '必须在凸包上）；本次已自动改用其它起始顶点。'
        '可选凸包 portal：{1}{2}。'
        .format(names, hull_names, more))


def _norm_name(name):
    return ''.join(ch for ch in str(name).lower()
                   if ch not in ' \u3000,，、;；')


def _split_name_tokens(text, portals):
    """Split user text into portal indices, tolerating commas in names.

    Portal names may themselves contain commas (``"A, B"``), so a naive
    ``re.split`` breaks them apart.  This scanner instead repeatedly
    matches the longest known portal name (normalised: whitespace and
    comma-like separators removed) at the current position; everything
    else acts as a separator.  Unknown leftovers are skipped, so typos
    surface as "not a known portal" later.
    """
    joined, mapping = [], []
    for idx, ch in enumerate(str(text)):
        if ch in ' \u3000,，、;；':
            continue
        joined.append(ch.lower())
        mapping.append(idx)
    joined = ''.join(joined)
    ordered = sorted(
        ((_norm_name(p['name']), i) for i, p in enumerate(portals)
         if _norm_name(p['name'])),
        key=lambda item: -len(item[0]))
    tokens, cursor, skipped = [], 0, 0
    while cursor < len(joined):
        hit = None
        for key, gno in ordered:
            if joined.startswith(key, cursor):
                hit = (key, gno)
                break
        if hit:
            tokens.append(hit[1])
            cursor += len(hit[0])
        else:
            cursor += 1
            skipped += 1
    return tokens, skipped


def _match_start_names(portals, names):
    """Resolve names to portal indices, raising the Chinese error text."""
    gnos = []
    for name in names:
        gno, candidates = _match_portal_name(portals, name)
        if gno is None:
            if candidates:
                if len(candidates) > 4:
                    hint = '、'.join(p['name'] for p in candidates[:4]) + ' 等'
                else:
                    hint = '、'.join(p['name'] for p in candidates)
                raise ValueError(
                    '指定顶点「{0}」有多个匹配的 portal（{1}），'
                    '请写更完整的名字。'.format(name, hint))
            raise ValueError(
                '指定顶点「{0}」不是已知 portal 名。'.format(name))
        gnos.append(gno)
    return gnos


def _parse_start_vertices(raw, portals, mode='maximize'):
    """
    Parse the optional "specify the starting triangle" parameter.

    Accepts 1-3 portal names (list, or a string separated by comma /
    comma-like / semicolon / newline), depending on the mode:

    * ``single``   -> exactly 1 vertex (the shared vertex);
    * ``sector``   -> 1 anchor portal (or empty = automatic); the anchor
                      splits the convex hull into fan sectors;
    * ``dual``     -> 1-2 vertices (the pair);
    * ``triple``   -> 1-3 vertices;
    * ``maximize`` -> exactly 3 (or empty = auto);
    * ``bamboo``   -> 恰好 3 个（作为外层三角形，或留空自动）。

    When fewer than 3 names are given, the remaining vertices are
    auto-completed from nearby portals (largest triangle area) so the
    first field always starts from a valid triangle.  Returns a dict
    ``{'triple': (i0, i1, i2), 'specified': [...], 'added': [...]}``
    or ``None`` when not given.  Raises ValueError with a Chinese
    message for bad input.

    Portal names may contain commas; a comma-aware longest-prefix scan
    is used for strings, falling back to a plain split only for error
    reporting when nothing matched.
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        names = [str(name).strip() for name in raw]
        gnos = _match_start_names(portals, names)
    else:
        text = str(raw).strip()
        if not text:
            return None
        gnos, skipped = _split_name_tokens(text, portals)
        if gnos and not skipped:
            names = [portals[gno]['name'] for gno in gnos]
        else:
            names = [name.strip()
                     for name in re.split(r'[,，、;；\n]+', text)
                     if name.strip()]
            gnos = _match_start_names(portals, names)
    if not gnos:
        return None
    limits = {
        'single': (1, 1), 'sector': (1, 1), 'dual': (1, 2), 'triple': (1, 3),
        'bamboo': (3, 3), 'maximize': (3, 3),
    }.get(mode, (3, 3))
    lo, hi = limits
    if not lo <= len(names) <= hi:
        label = {'single': '单顶点多重', 'sector': '单顶点扇区多重',
                 'dual': '双顶点多重',
                 'triple': '三顶点多重', 'bamboo': '竹笋',
                 'maximize': '最大化模式'}.get(mode, '该模式')
        if lo == hi:
            raise ValueError(
                '{0}下「指定顶点」需要恰好 {1} 个 portal 名，收到 {2} 个。'
                .format(label, lo, len(names)))
        raise ValueError(
            '{0}下「指定顶点」需要 {1}–{2} 个 portal 名，收到 {3} 个。'
            .format(label, lo, hi, len(names)))
    if len(set(gnos)) != len(gnos):
        raise ValueError('指定的顶点必须是不同的 portal。')
    if mode == 'sector':
        # A sector anchor is a single portal (may be interior or on the
        # convex hull); it is not auto-completed into a starting triangle.
        return {'triple': None, 'specified': gnos, 'added': []}
    if len(gnos) == 3:
        p0, p1, p2 = (portals[gno] for gno in gnos)
        area2 = abs((p1['lon'] - p0['lon']) * (p2['lat'] - p0['lat']) -
                    (p2['lon'] - p0['lon']) * (p1['lat'] - p0['lat']))
        if area2 < 1e-14:
            raise ValueError('指定的三个顶点共线，无法构成三角形。')
        return {'triple': tuple(gnos), 'specified': gnos, 'added': []}
    triple, added = _complete_start_triangle(portals, gnos)
    if mode == 'single':
        triple = [gnos[0]] + added
    elif mode == 'dual':
        if len(gnos) == 2:
            triple = [added[0], gnos[0], gnos[1]]
        else:
            triple = [added[0], gnos[0], added[1]]
    return {'triple': tuple(triple), 'specified': gnos, 'added': added}


def _parse_gates(raw, portals):
    """
    Parse the optional "出入口" parameter.

    Accepts portal names of the gates/entrances of the area (a list, or
    a string separated by comma-like / semicolon / newline).  Returns a
    list of portal indices (1-10 names), or an empty list when not
    given.  Raises ValueError with a Chinese message for bad input.
    These are used for a *soft* feasibility check: each agent's walk
    should start and end near an entrance portal.  An "area" can be a
    residential compound, a campus, a park, a commercial block, etc.
    """
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        names = [str(name).strip() for name in raw]
    else:
        text = str(raw).strip()
        if not text:
            return []
        names = [name.strip() for name in re.split(r'[,，、;；\n]+', text)
                 if name.strip()]
    if not names:
        return []
    if len(names) > 10:
        raise ValueError('出入口最多 10 个，收到 {0} 个。'.format(
            len(names)))
    gnos = []
    for name in names:
        gno, candidates = _match_portal_name(portals, name)
        if gno is None:
            if candidates:
                hint = '、'.join(p['name'] for p in candidates[:4])
                raise ValueError(
                    '出入口「{0}」有多个匹配的 portal（{1}），'
                    '请写更完整的名字。'.format(name, hint))
            raise ValueError(
                '出入口「{0}」不是已知 portal 名。'.format(name))
        if gno in gnos:
            raise ValueError('出入口「{0}」重复。'.format(name))
        gnos.append(gno)
    return gnos


def _parse_existing_links(raw, portals):
    """Normalise user-supplied existing links ``[[o, d], ...]``.

    Accepts pairs or ``{"o": o, "d": d}`` dicts, validates indices against
    ``portals`` and removes duplicate/opposite pairs (first direction wins).
    Returns a list of ``(origin, destination)`` index tuples.
    """
    if raw in (None, '', '[]'):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raise ValueError('existing_links 必须是 [[起点, 终点], ...] 数组')
    if not isinstance(raw, (list, tuple)):
        raise ValueError('existing_links 必须是 [[起点, 终点], ...] 数组')
    if len(raw) > 1000:
        raise ValueError('existing_links 过多（最多 1000 条）')
    out = []
    seen = set()
    for item in raw:
        if isinstance(item, dict):
            a = item.get('o', item.get('origin'))
            b = item.get('d', item.get('dest', item.get('destination')))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            a, b = item
        else:
            raise ValueError('existing_links 每一项必须是 [起点, 终点]')
        if isinstance(a, bool) or isinstance(b, bool):
            raise ValueError('existing_links 的 portal 索引必须是整数')
        try:
            fa, fb = float(a), float(b)
            if fa != int(fa) or fb != int(fb):
                raise ValueError
            a, b = int(fa), int(fb)
        except (TypeError, ValueError, OverflowError):
            raise ValueError('existing_links 的 portal 索引必须是整数')
        if a == b:
            raise ValueError('existing_links 不能连接同一个 portal')
        if not (0 <= a < len(portals) and 0 <= b < len(portals)):
            raise ValueError('existing_links 中包含超出范围的 portal 索引')
        key = (min(a, b), max(a, b))
        if key in seen:
            continue
        seen.add(key)
        out.append((a, b))
    return out


def _haversine_m(lon1, lat1, lon2, lat2):
    """Great-circle distance between two lon/lat points, in metres."""
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = (math.sin(dphi / 2.0) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2)
    return 2.0 * radius * math.asin(min(1.0, math.sqrt(a)))


def _nearest_gate(portals, gates, gno):
    """Return (gate_gno, distance_m) of the nearest gate portal."""
    best = None
    portal = portals[gno]
    for gate in gates:
        gate_portal = portals[gate]
        dist = _haversine_m(portal['lon'], portal['lat'],
                            gate_portal['lon'], gate_portal['lat'])
        if best is None or dist < best[1]:
            best = (gate, dist)
    return best


def _field_nesting_depth(fields):
    """
    Return the maximum nesting depth of a field tree.

    The initial exterior field is depth 0; a field created by
    splitting a depth-d field is depth d+1. The returned value is
    ``1 + maximum leaf depth`` so that a plan with a single, never
    split exterior field reports 1 layer.
    """
    best = 0
    stack = list(fields or [])
    while stack:
        fld = stack.pop()
        best = max(best, int(getattr(fld, 'depth', 0)))
        stack.extend(getattr(fld, 'children', None) or [])
    return best + 1 if best else 0


def _strict_inside(pt, tri):
    """
    Return True when 2-D point ``pt`` lies strictly inside triangle
    ``tri`` (barycentric test, tolerant to shared edges/vertices).

    Coordinates are maxfield shape-space (metres), so a tiny epsilon is
    enough; a point on a shared edge or vertex is *not* inside.
    """
    x, y = float(pt[0]), float(pt[1])
    (x1, y1), (x2, y2), (x3, y3) = ((float(a), float(b)) for a, b in tri)
    area = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
    if area == 0:
        return False
    s1 = ((x - x1) * (y3 - y1) - (y - y1) * (x3 - x1)) / area
    s2 = ((x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)) / area
    eps = 1e-9
    return s1 > eps and s2 > eps and (1.0 - s1 - s2) > eps


def _build_segments(plan, fields, links_ordered, limit):
    """
    把 field 按质心聚成最多 ``limit`` 个空间块（建场段）。

    段内依次建场，段与段之间只走路（线性移动）。返回每段的 field、
    portal、link 数量与质心经纬度；计划本身的施工顺序不变，分段用于
    施工组织与界面展示。
    """
    if not fields:
        return []
    k = max(1, min(int(limit or 10), len(fields)))
    pts = np.array([fld['centroid'] for fld in fields], dtype=float)
    centers = [pts[0]]
    while len(centers) < k:
        d = np.min([np.sum((pts - c) ** 2, axis=1) for c in centers],
                   axis=0)
        idx = int(np.argmax(d))
        if d[idx] <= 1e-12:
            break
        centers.append(pts[idx])
    centers = np.array(centers, dtype=float)
    labels = np.full(len(pts), -1, dtype=int)
    for _ in range(20):
        dist = np.stack([np.sum((pts - c) ** 2, axis=1)
                         for c in centers], axis=1)
        new_labels = np.argmin(dist, axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for ci in range(len(centers)):
            members = pts[labels == ci]
            if len(members):
                centers[ci] = members.mean(axis=0)
    fld_for_vertices = {
        tuple(sorted(int(v) for v in fld['vertices'])): int(fld['id'])
        for fld in fields}
    edge_owner = {}
    for origin, dest in links_ordered:
        edge = plan.graph.edges[origin, dest]
        owner = set()
        for vertices in edge['fields']:
            fid = fld_for_vertices.get(
                tuple(sorted(int(i) for i in vertices)))
            if fid is not None:
                owner.add(fid)
        edge_owner[(int(origin), int(dest))] = owner
    segments = []
    for ci in range(len(centers)):
        members = [fields[i] for i in range(len(fields))
                   if labels[i] == ci]
        if not members:
            continue
        member_ids = {int(fld['id']) for fld in members}
        portals = sorted({int(v) for fld in members
                          for v in fld['vertices']})
        seg_links = sum(1 for owner in edge_owner.values()
                        if owner & member_ids)
        lon = float(np.mean([plan.portals[v]['lon'] for v in portals]))
        lat = float(np.mean([plan.portals[v]['lat'] for v in portals]))
        cxy = plan.portals_mer[portals].mean(axis=0)
        segments.append({
            'fields': sorted(member_ids),
            'portals': portals,
            'links': int(seg_links),
            'centroid': [lon, lat],
            'centroid_xy': [float(cxy[0]), float(cxy[1])],
        })
    return segments


def to_dict(plan, warnings, params, started_at, runtime_s,
            under_field_limit=2000.0, zones=None, gates=None):
    """
    Serialise a completed Plan into a JSON-friendly dict.

    The returned structure is documented in the project README and is
    what the frontend consumes.
    """
    gates = list(gates or [])
    graph = plan.graph
    links_ordered = sorted(
        (edge for edge in graph.edges
         if not graph.edges[edge].get('existing')),
        key=lambda edge: graph.edges[edge]['order'])
    fields_report = collect_fields(graph)
    field_by_vertices = {
        tuple(sorted(int(i) for i in fld['vertices'])): i
        for i, fld in enumerate(fields_report)}
    #
    # Links in build order
    #
    links = []
    for order, (origin, dest) in enumerate(links_ordered):
        edge = graph.edges[origin, dest]
        field_ids = [field_by_vertices[tuple(sorted(int(i) for i in fld))]
                     for fld in edge['fields']]
        depends_links = []
        depends_portals = []
        for dep in edge['depends']:
            if isinstance(dep, (tuple, list)):
                dep_order = _as_int(graph.edges[tuple(dep)]['order'])
                if dep_order < 0:
                    # existing link: already present before the plan starts
                    continue
                depends_links.append(dep_order)
            else:
                depends_portals.append(_as_int(dep))
        links.append({
            'order': order,
            'o': _as_int(origin),
            'd': _as_int(dest),
            'length_m': _as_int(plan.portals_dists[origin, dest]),
            'reversible': bool(edge['reversible']),
            'fields': field_ids,
            'depends_links': depends_links,
            'depends_portals': depends_portals,
        })
    #
    # Fields in order of completion
    #
    fields = []
    for fid, fld in enumerate(fields_report):
        verts = [int(i) for i in fld['vertices']]
        pts = plan.portals_mer[verts]
        centroid = pts.mean(axis=0)
        area = 0.0
        try:
            from .maxfield.geometry import _R_EARTH  # noqa: F401
            gno = plan.portals_gno[verts]
            area = abs(0.5 * (
                (gno[1, 0] - gno[0, 0]) * (gno[2, 1] - gno[0, 1]) -
                (gno[2, 0] - gno[0, 0]) * (gno[1, 1] - gno[0, 1])))
        except Exception:
            area = 0.0
        fields.append({
            'id': fid,
            'vertices': verts,
            'order': _as_int(fld['order']),
            'centroid': [_as_float(centroid[0]), _as_float(centroid[1])],
            'area_m2': _as_float(area),
        })
    #
    # 嵌套深度（目标 7「层数着色」需要）：质心被多少个其它 field 严格包含。
    #
    for fld in fields:
        c = [fld['centroid'][0], fld['centroid'][1]]
        fld['depth'] = sum(
            1 for other in fields
            if other['id'] != fld['id']
            and _strict_inside(c, [plan.portals_mer[v] for v in other['vertices']]))
    #
    # Portals
    #
    portals = []
    for i, portal in enumerate(plan.portals):
        out_degree = _as_int(graph.out_degree(i))
        portals.append({
            'i': i,
            'name': portal['name'],
            'lon': _as_float(portal['lon']),
            'lat': _as_float(portal['lat']),
            'x': _as_float(plan.portals_mer[i, 0]),
            'y': _as_float(plan.portals_mer[i, 1]),
            'keys': _as_int(portal['keys']),
            'sbul': bool(portal['sbul']),
            'more_keys': bool(portal.get('more_keys')),
            'in_degree': _as_int(graph.in_degree(i)),
            'out_degree': out_degree,
            'sbul_used': _sbul_used(out_degree),
        })
    #
    # Agent assignments
    #
    assignments = []
    prev_origin_by_agent = {}
    for order, ass in enumerate(plan.assignments):
        agent = _as_int(ass['agent'])
        origin = _as_int(ass['location'])
        dest = _as_int(ass['link'])
        # 步行口径：玩家投完 link 仍站在起点，从该探员上一个 link 的
        # 起点走到本 link 的起点（与 router.route_agents 一致）。
        walk = ass.get('walk_m')
        if walk is None:
            prev = prev_origin_by_agent.get(agent)
            walk = 0 if prev is None else _as_int(
                plan.portals_dists[prev, origin])
        else:
            walk = _as_int(walk)
        assignments.append({
            'order': order,
            'agent': agent,
            'o': origin,
            'd': dest,
            'arrive': _as_float(ass['arrive']),
            'depart': _as_float(ass['depart']),
            'walk_m': walk,
            'wait_s': _as_float(ass.get('wait_s', 0.0)),
        })
        prev_origin_by_agent[agent] = origin
    #
    # Key preparation
    #
    key_prep = []
    for i, portal in enumerate(plan.portals):
        needed = _as_int(sum(
            1 for u, v, data in graph.edges(data=True)
            if int(v) == i and not data.get('existing')))
        out_degree = _as_int(graph.out_degree(i))
        have = _as_int(portal['keys'])
        more_keys = bool(portal.get('more_keys'))
        key_prep.append({
            'portal': i,
            'name': portal['name'],
            'needed': needed,
            'have': have,
            'more_keys': more_keys,
            'out_degree': out_degree,
            'sbul_used': _sbul_used(out_degree),
            # MoreKeys 视为多人共享 key 池：key 已备足，不再计入待准备。
            'remaining': 0 if more_keys else max(0, needed - have),
        })
    #
    # Ownership preparation, following the "first link" logic of
    # Results.ownership_prep
    #
    ordered_origins = [int(link[0]) for link in links_ordered]
    ordered_destinations = [int(link[1]) for link in links_ordered]
    incoming = []
    outgoing = []
    for i in range(len(plan.portals)):
        if i in ordered_destinations and i in ordered_origins:
            if (ordered_destinations.index(i) <
                    ordered_origins.index(i)):
                incoming.append(i)
            else:
                outgoing.append(i)
        elif i in ordered_destinations:
            incoming.append(i)
        elif i in ordered_origins:
            outgoing.append(i)
    #
    # Agent key preparation
    #
    agent_keys = []
    for agent in range(plan.num_agents):
        destinations = [ass['link'] for ass in plan.assignments
                        if ass['agent'] == agent]
        items = []
        for i, portal in enumerate(plan.portals):
            # MoreKeys 点的 key 由共享 key 池提供，不摊到单个探员头上。
            if portal.get('more_keys'):
                continue
            count = destinations.count(i)
            if count > 0:
                items.append({'portal': i,
                              'name': portal['name'],
                              'needed': count})
        agent_keys.append(items)
    #
    # Per-agent step lists, backtrack detection, gate checks (soft)
    #
    agent_paths = []
    backtrack_links = 0
    gate_failures = 0
    for agent in range(plan.num_agents):
        steps = [ass for ass in assignments if ass['agent'] == agent]
        path = [{'order': step['order'],
                 'o': step['o'],
                 'd': step['d'],
                 'arrive': step['arrive'],
                 'depart': step['depart'],
                 'walk_m': step['walk_m'],
                 'wait_s': step.get('wait_s', 0.0)} for step in steps]
        agent_paths.append(path)
        for prev, nxt in zip(steps, steps[1:]):
            if prev['o'] == nxt['d'] and prev['d'] == nxt['o']:
                backtrack_links += 1
        if gates and steps:
            for label, gno in (('起点', steps[0]['o']),
                               ('终点', steps[-1]['d'])):
                gate, dist = _nearest_gate(plan.portals, gates, gno)
                if dist <= 50.0:
                    continue
                gate_failures += 1
                warnings.append(
                    '出入口约束（软校验）：探员 {0} 的{1} portal「{2}」距最近出入口'
                    '「{3}」约 {4:.0f} m。'.format(
                        agent + 1, label, plan.portals[gno]['name'],
                        plan.portals[gate]['name'], dist))
    #
    # Validation (under-field rule + link crossings)
    #
    validation = validate_plan(
        graph, plan.portals_gno, plan.portals_dists,
        under_field_limit=under_field_limit)
    if validation['violations']:
        bad = max(validation['violations'], key=lambda item: item['length'])
        try:
            a_name = str(plan.portals[bad['origin']].get('name', '') or
                         'portal #{0}'.format(bad['origin']))
            b_name = str(plan.portals[bad['destination']].get('name', '') or
                         'portal #{0}'.format(bad['destination']))
        except Exception:
            a_name, b_name = bad['origin'], bad['destination']
        raise ValueError(
            '方案无效：存在超过 Field 下 Link 长度上限（{0:g} m）的 link：'
            '{1} ↔ {2}（{3} m）。请增加范围内 portal、提高上限或关闭限制。'
            .format(float(under_field_limit), a_name, b_name, bad['length']))
    #
    # Apply validation annotations to the serialised links
    #
    info_by_order = {info['order']: info
                     for info in validation['links']}
    for link in links:
        info = info_by_order[link['order']]
        link['under_field'] = info['under_field']
        link['covered_by'] = info['covered_by']
        link['violation'] = info['violation']
    #
    # Soft zone constraint bookkeeping
    #
    zones_list = list(getattr(plan, 'zone_of', None) or [])
    zone_by_gno = {i: int(zone) for i, zone in enumerate(zones_list)
                   if int(zone) >= 0}
    cross_zone_links = 0
    for link in links:
        zo = zone_by_gno.get(link['o'], -1)
        zd = zone_by_gno.get(link['d'], -1)
        if zo >= 0 and zd >= 0 and zo != zd:
            cross_zone_links += 1
    #
    # "禁止串区" soft check: count construction moves between different
    # zones where either endpoint belongs to a blocked zone.
    #
    strict_flags = [bool(zone.get('strict')) for zone in (zones or [])]
    zone_crossings = 0
    if strict_flags and zones_list:
        for path in agent_paths:
            for prev, nxt in zip(path, path[1:]):
                origin, origin2 = prev.get('o'), nxt.get('o')
                if not (isinstance(origin, int) and isinstance(origin2, int)):
                    continue
                if not (0 <= origin < len(zones_list)
                        and 0 <= origin2 < len(zones_list)):
                    continue
                z1, z2 = zones_list[origin], zones_list[origin2]
                if z1 < 0 or z2 < 0 or z1 == z2:
                    continue
                if (z1 < len(strict_flags) and strict_flags[z1]) or \
                        (z2 < len(strict_flags) and strict_flags[z2]):
                    zone_crossings += 1
    #
    # Stats
    #
    build_time = 0.0
    if plan.assignments:
        build_time = max(_as_float(ass['depart'])
                         for ass in plan.assignments)
    # 单探员走完全程的步行距离：相邻 link 起点之间的距离之和。
    single_walk = 0.0
    for k in range(1, len(links_ordered)):
        single_walk += float(
            plan.portals_dists[links_ordered[k - 1][0],
                               links_ordered[k][0]])
    graph.length = single_walk
    ap_portals = _as_int(graph.ap_portals)
    ap_links = _as_int(graph.ap_links)
    ap_fields = _as_int(graph.ap_fields)
    stats = {
        'num_portals': len(plan.portals),
        'num_links': len(links),
        'num_fields': len(fields),
        'ap': _as_int(graph.ap),
        'ap_portals': ap_portals,
        'ap_links': ap_links,
        'ap_fields': ap_fields,
        'max_keys': _as_int(graph.max_keys),
        'sbul_total': sum(_sbul_used(graph.out_degree(i))
                          for i in range(len(plan.portals))),
        'build_time_s': build_time,
        'single_agent_length_m': _as_float(single_walk),
        'total_walk_m': _as_float(sum(
            step['walk_m'] for step in assignments)),
        'total_wait_s': _as_float(sum(
            step.get('wait_s', 0.0) for step in assignments)),
        'walk_pace': _as_float(_walk_pace_min_per_km(params)),
        'under_field_links': sum(1 for link in links
                                 if link['under_field']),
        'under_field_violations': len(validation['violations']),
        'crossings': len(validation['crossings']),
        'cross_zone_links': _as_int(cross_zone_links),
        'zone_crossings': _as_int(zone_crossings),
        'backtrack_links': _as_int(backtrack_links),
        'gate_failures': _as_int(gate_failures),
        'num_agents': plan.num_agents,
        'agent_strategy': str(params.get('agent_strategy', 'simultaneous')),
        'mode': str(params.get('mode', 'maximize')),
        'path_first': bool(params.get('path_first', True)),
        'layers': _field_nesting_depth(
            getattr(graph, 'firstgen_fields', None)),
    }
    existing_edges = [
        (int(u), int(v)) for u, v, data in graph.edges(data=True)
        if data.get('existing')]
    existing_keys = {(min(u, v), max(u, v)) for u, v in existing_edges}
    field_sides = set()
    for fld in fields:
        vs = fld['vertices']
        for a, b in ((vs[0], vs[1]), (vs[1], vs[2]), (vs[2], vs[0])):
            field_sides.add((min(a, b), max(a, b)))
    stats['existing_links'] = len(existing_edges)
    stats['existing_links_reused'] = len(existing_keys & field_sides)
    used_portal_ids = set()
    for link in links:
        used_portal_ids.add(int(link['o']))
        used_portal_ids.add(int(link['d']))
    for fld in fields:
        used_portal_ids.update(int(v) for v in fld['vertices'])
    for u, v in existing_edges:
        used_portal_ids.update((int(u), int(v)))
    stats['used_portals'] = len(used_portal_ids)
    segments = _build_segments(plan, fields, links_ordered,
                               int(params.get('build_segments', 10)))
    stats['build_segments'] = len(segments)
    xs = plan.portals_mer[:, 0]
    ys = plan.portals_mer[:, 1]
    bounds = {
        'minx': _as_float(xs.min()), 'maxx': _as_float(xs.max()),
        'miny': _as_float(ys.min()), 'maxy': _as_float(ys.max()),
    }
    return _jsonable({
        'meta': {
            'version': __version__,
            'generated_at': started_at,
            'runtime_s': _as_float(runtime_s),
            'params': params,
            'zones': zones or [],
            'segments': segments,
            'gates': [{'portal': _as_int(gno),
                       'name': plan.portals[gno]['name'],
                       'lon': _as_float(plan.portals[gno]['lon']),
                       'lat': _as_float(plan.portals[gno]['lat'])}
                      for gno in gates],
            'map': {
                'center': [_as_float(plan.LL_center[0]),
                           _as_float(plan.LL_center[1])],
                'zoom': _as_int(plan.zoom),
                'bounds': bounds,
            },
        },
        'stats': stats,
        'portals': portals,
        'existing_links': [
            {'o': int(u), 'd': int(v)}
            for u, v, data in graph.edges(data=True)
            if data.get('existing')],
        'links': links,
        'fields': fields,
        'assignments': assignments,
        'key_prep': key_prep,
        'ownership': {'incoming': incoming, 'outgoing': outgoing},
        'agent_keys': agent_keys,
        'agent_paths': agent_paths,
        'validation': validation,
        'warnings': warnings,
    })


def write_output_files(plan, outdir, output_csv=True, want_images=False,
                       want_step_plots=False):
    """
    Write the classic maxfield text/CSV outputs (and optionally PNG
    maps) into ``outdir``.  Returns a list of (filename, error) tuples
    for optional artefacts that failed.
    """
    from .maxfield.results import Results
    errors = []
    results = Results(plan, outdir=outdir, output_csv=output_csv,
                      verbose=False)
    results.key_prep()
    results.ownership_prep()
    results.agent_key_prep()
    results.agent_assignments()
    if want_images:
        for name, func in (('portal_map.png', results.portal_map),
                           ('link_map.png', results.link_map)):
            try:
                func()
            except Exception as err:  # matplotlib missing etc.
                errors.append((name, str(err)))
    if want_step_plots:
        try:
            results.step_plots()
        except Exception as err:
            errors.append(('frames/', str(err)))
    return errors


_WALK_SPEED_MPS = 1.0
_LINK_BUILD_S = 30.0
_WALK_PACE_MIN_PER_KM_DEFAULT = 15.0
_SIMULTANEOUS_MAX_SECONDS = 8.0


def _walk_pace_min_per_km(params):
    """步行配速：走 1 km 需要多少分钟（默认 15，即 15–20 区间左端）。"""
    try:
        pace = float((params or {}).get(
            'walk_pace', _WALK_PACE_MIN_PER_KM_DEFAULT))
    except (TypeError, ValueError):
        pace = _WALK_PACE_MIN_PER_KM_DEFAULT
    if not math.isfinite(pace) or pace <= 0:
        pace = _WALK_PACE_MIN_PER_KM_DEFAULT
    return pace


def _walk_speed_mps(params):
    return 1000.0 / (_walk_pace_min_per_km(params) * 60.0)


def _segment_nn_order(segments):
    """Nearest-neighbour order of segments starting from the westmost one."""
    cents = [s.get('centroid_xy', s['centroid']) for s in segments]
    remaining = list(range(len(cents)))
    if not remaining:
        return []
    current = min(remaining, key=lambda i: cents[i][0])
    order = [current]
    remaining.remove(current)
    while remaining:
        lon, lat = cents[current]
        nxt = min(remaining,
                  key=lambda i: (cents[i][0] - lon) ** 2 +
                                (cents[i][1] - lat) ** 2)
        order.append(nxt)
        remaining.remove(nxt)
        current = nxt
    return order


def _linearize_build_order(plan, max_segments=10):
    """Rewrite the build order so construction sweeps segment by segment.

    The plan is split into up to ``max_segments`` spatial segments (see
    :func:`_build_segments`).  Segments are visited in nearest-neighbour
    order starting from the westmost one; inside a segment the next link
    is the one closest to where the previous link ended.  Because a
    link's dependencies are always satisfied by the generation order we
    only need to assign new consecutive ``order`` values, never to drop
    links.

    Returns ``True`` when the order was rewritten, ``False`` when the
    plan is too small / has no segments.
    """
    graph = getattr(plan, 'graph', None)
    if graph is None or not graph.edges:
        return False
    ordered = sorted(
        (edge for edge in graph.edges
         if not graph.edges[edge].get('existing')),
        key=lambda edge: graph.edges[edge]['order'])
    raw_fields = collect_fields(graph)
    fields = []
    for fid, fld in enumerate(raw_fields):
        verts = [int(i) for i in fld['vertices']]
        centroid = plan.portals_mer[verts].mean(axis=0)
        fields.append({
            'id': fid,
            'vertices': verts,
            'order': int(fld['order']),
            'centroid': [float(centroid[0]), float(centroid[1])],
        })
    segments = _build_segments(plan, fields, ordered,
                               int(max_segments or 10))
    if len(segments) < 2:
        return False
    seg_order = _segment_nn_order(segments)
    portal_segment = {}
    for si, segment in enumerate(segments):
        for gno in segment['portals']:
            portal_segment[int(gno)] = si

    def link_segment(edge):
        # A link does not always complete a field ('fields' may be
        # empty), so classify by the origin portal's segment; fall back
        # to the nearest segment centroid for portals outside any
        # segment.
        origin, dest = edge
        if int(origin) in portal_segment:
            return portal_segment[int(origin)]
        if int(dest) in portal_segment:
            return portal_segment[int(dest)]
        lon = (plan.portals[int(origin)]['lon'] +
               plan.portals[int(dest)]['lon']) / 2.0
        lat = (plan.portals[int(origin)]['lat'] +
               plan.portals[int(dest)]['lat']) / 2.0
        best, best_d = -1, float('inf')
        for si, segment in enumerate(segments):
            slon, slat = segment['centroid']
            dist = (slon - lon) ** 2 + (slat - lat) ** 2
            if dist < best_d:
                best, best_d = si, dist
        return best

    blocks = {}
    for edge in ordered:
        blocks.setdefault(link_segment(edge), []).append(edge)
    sequence = list(seg_order)
    sequence += [si for si in blocks if si not in sequence]
    seg_rank = {si: rank for rank, si in enumerate(sequence)}
    edge_segment = {edge: link_segment(edge) for edge in ordered}
    #
    # 拓扑顺序 + 段优先 + 段内最近邻：依赖必须先满足（field 需要它更早的
    # 边），段序保证队伍整体扫过地图；段内从当前位置挑起点最近的 ready
    # link。玩家投完 link 仍站在起点，所以"当前位置"是上一个 link 的起点
    # （与 router.route_agents / reorder.get_path_length 的口径一致）。
    #
    original_index = {edge: i for i, edge in enumerate(ordered)}
    children = {edge: [] for edge in ordered}
    indegree = {edge: 0 for edge in ordered}
    preds = {edge: [] for edge in ordered}
    for edge in ordered:
        for dep in graph.edges[edge]['depends']:
            if not isinstance(dep, (tuple, list)):
                continue
            dep_edge = tuple(dep)
            if dep_edge not in indegree:
                continue
            children[dep_edge].append(edge)
            preds[edge].append(dep_edge)
            indegree[edge] += 1
    ready_by_seg = {}
    for edge in ordered:
        if indegree[edge] == 0:
            ready_by_seg.setdefault(edge_segment[edge], []).append(edge)
    new_order = []
    current_seg = None
    last_origin = None
    remaining = len(ordered)
    while remaining:
        seg = None
        if current_seg in ready_by_seg and ready_by_seg[current_seg]:
            seg = current_seg
        else:
            candidates = [si for si, items in ready_by_seg.items() if items]
            if not candidates:
                break
            seg = min(candidates, key=lambda si: seg_rank.get(si, len(sequence)))
        items = ready_by_seg[seg]
        if last_origin is None:
            chosen = min(items, key=lambda e: original_index[e])
        else:
            chosen = min(
                items,
                key=lambda e: (float(plan.portals_dists[last_origin, e[0]]),
                               original_index[e]))
        items.remove(chosen)
        if not items:
            ready_by_seg.pop(seg, None)
        current_seg = seg
        new_order.append(chosen)
        last_origin = chosen[0]
        remaining -= 1
        for child in children[chosen]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready_by_seg.setdefault(edge_segment[child], []).append(child)
    if len(new_order) != len(ordered):
        return False
    if 4 <= len(new_order) <= 600:
        new_order = _relocate_linear_order(
            plan, new_order, edge_segment, preds, children)
    for index, edge in enumerate(new_order):
        graph.edges[edge]['order'] = index
    plan.linear_order = True
    return True


def _relocate_linear_order(plan, order, edge_segment, preds, children):
    """Precedence-preserving relocate local search for a linear order.

    Each move takes one link and re-inserts it at another position that
    keeps every dependency before its dependents.  Distance is measured
    between consecutive link origins (the player stays at the origin);
    crossing construction segments gets a large penalty so the search
    straightens each segment instead of breaking the sweep.
    """
    n = len(order)
    if n < 3:
        return order
    dist = lambda a, b: float(plan.portals_dists[a, b])
    JUMP_PENALTY = 1_000_000.0
    pos = {e: i for i, e in enumerate(order)}
    seg = [edge_segment[e] for e in order]

    def pair_cost(x, y, ix, iy):
        c = dist(x[0], y[0])
        if seg[ix] != seg[iy]:
            c += JUMP_PENALTY
        return c

    for _pass in range(4):
        improved = False
        for i in range(n):
            edge = order[i]
            lo, hi = 0, n - 1
            ok = True
            for p in preds.get(edge, ()):
                pp = pos.get(p)
                if pp is None:
                    continue
                lo = max(lo, pp if pp > i else pp + 1)
            for c in children.get(edge, ()):
                cc = pos.get(c)
                if cc is None:
                    continue
                hi = min(hi, cc - 1 if cc > i else cc)
            if not ok or lo > hi:
                continue
            a = order[i - 1] if i > 0 else None
            b = order[i + 1] if i + 1 < n else None
            remove_cost = 0.0
            if a is not None:
                remove_cost -= pair_cost(a, edge, i - 1, i)
            if b is not None:
                remove_cost -= pair_cost(edge, b, i, i + 1)
            if a is not None and b is not None:
                remove_cost += pair_cost(a, b, i - 1, i + 1)
            reduced = order[:i] + order[i + 1:]
            best_j, best_delta = None, -1e-9
            for j in range(lo, hi + 1):
                c = reduced[j - 1] if j > 0 else None
                f = reduced[j] if j < len(reduced) else None
                add_cost = 0.0
                if c is not None:
                    add_cost += pair_cost(c, edge, pos[c], i)
                if f is not None:
                    add_cost += pair_cost(edge, f, i, pos[f])
                if c is not None and f is not None:
                    add_cost -= pair_cost(c, f, pos[c], pos[f])
                delta = remove_cost + add_cost
                if delta < best_delta:
                    best_delta, best_j = delta, j
            if best_j is None:
                continue
            reduced.insert(best_j, edge)
            order = reduced
            pos = {e: idx for idx, e in enumerate(order)}
            seg = [edge_segment[e] for e in order]
            improved = True
        if not improved:
            break
    return order


def _route_chunks(plan, ordered, num_agents):
    """Split ordered links into contiguous chunks, one per agent.

    Small plans use a dynamic program minimising the slowest agent's
    estimated time (walk between origins + 30 s per link); larger plans
    split the link count evenly.  Returns one agent index per link.
    """
    n = len(ordered)
    if n == 0:
        return []
    count = max(1, min(int(num_agents), n))
    origins = [e[0] for e in ordered]
    prefix = [0.0] * (n + 1)
    for k in range(1, n):
        prefix[k + 1] = prefix[k] + float(
            plan.portals_dists[origins[k - 1], origins[k]])
    build = _LINK_BUILD_S

    def chunk_cost(i, j):
        return build * (j - i + 1) + (prefix[j + 1] - prefix[i + 1])

    if n <= 350:
        INF = float('inf')
        dp = [[INF] * (n + 1) for _ in range(count + 1)]
        cut = [[0] * (n + 1) for _ in range(count + 1)]
        dp[0][0] = 0.0
        for k in range(1, count + 1):
            for i in range(1, n + 1):
                best, best_j = INF, i
                for j in range(k - 1, i):
                    val = max(dp[k - 1][j], chunk_cost(j, i - 1))
                    if val < best:
                        best, best_j = val, j
                dp[k][i] = best
                cut[k][i] = best_j
        owners = [0] * n
        i = n
        bounds = []
        for k in range(count, 0, -1):
            j = cut[k][i]
            bounds.append((j, i - 1))
            i = j
        bounds.reverse()
        for agent, (lo, hi) in enumerate(bounds):
            for x in range(lo, hi + 1):
                owners[x] = agent
        return owners
    owners = []
    for idx in range(n):
        owners.append(min(count - 1, (idx * count) // n))
    return owners


def _linear_assignments(plan, num_agents, strategy='route'):
    """Assign the linear build order to agents.

    ``route`` (default): 按路线分段——整条施工路线按全局顺序切成连续的
    若干段，每个探员负责一段；各探员按自己的路线独立计时，遇到尚未满足
    的 link 依赖会等待。``round_robin``: 队伍沿同一条路线一起走，link
    轮流分给各探员（旧行为，保留可选）。

    步行口径统一为：玩家投完 link 仍站在起点，相邻 link 之间的步行距离
    是「上一个 link 的起点 → 本 link 的起点」（与 Plan.route_agents /
    reorder.get_path_length 一致）。
    """
    graph = plan.graph
    ordered = sorted(
        (edge for edge in graph.edges
         if not graph.edges[edge].get('existing')),
        key=lambda edge: graph.edges[edge]['order'])
    count = max(1, int(num_agents))
    strategy = str(strategy or 'route')
    if strategy not in ('route', 'round_robin'):
        strategy = 'route'
    if not ordered:
        return []
    if count == 1 or strategy == 'round_robin':
        clock = 0.0
        prev_origin = None
        assignments = []
        for index, (origin, dest) in enumerate(ordered):
            agent = index % count
            if prev_origin is None:
                walk = 0.0
                arrive = 0.0
            else:
                walk = float(plan.portals_dists[prev_origin, origin])
                arrive = clock + walk / _WALK_SPEED_MPS
            depart = arrive + _LINK_BUILD_S
            clock = depart
            prev_origin = origin
            assignments.append({
                'agent': int(agent),
                'location': int(origin),
                'link': int(dest),
                'arrive': round(arrive, 3),
                'depart': round(depart, 3),
                'walk_m': walk,
            })
        return assignments
    owners = _route_chunks(plan, ordered, count)
    agent_available = [0.0] * count
    agent_prev_origin = [None] * count
    depart_by_edge = {}
    assignments = []
    for index, (origin, dest) in enumerate(ordered):
        agent = owners[index]
        prev = agent_prev_origin[agent]
        if prev is None:
            walk = 0.0
        else:
            walk = float(plan.portals_dists[prev, origin])
        ready_time = 0.0
        for dep in graph.edges[(origin, dest)]['depends']:
            if isinstance(dep, (tuple, list)):
                d = depart_by_edge.get(tuple(dep))
                if d is not None:
                    ready_time = max(ready_time, d)
        reach_origin = agent_available[agent] + walk / _WALK_SPEED_MPS
        arrive = max(reach_origin, ready_time)
        depart = arrive + _LINK_BUILD_S
        agent_available[agent] = depart
        agent_prev_origin[agent] = origin
        depart_by_edge[(origin, dest)] = depart
        assignments.append({
            'agent': int(agent),
            'location': int(origin),
            'link': int(dest),
            'arrive': round(arrive, 3),
            'depart': round(depart, 3),
            'walk_m': walk,
        })
    return assignments


def _simultaneous_precedences(plan):
    """Build the full precedence DAG for simultaneous construction.

    Tuple dependencies are link→link prerequisites.  Portal dependencies
    mean "every link originating from that portal must be finished first";
    we only include links that were earlier in the generated plan order so
    the resulting graph is always acyclic.
    """
    graph = plan.graph
    edges = sorted(
        (e for e in graph.edges if not graph.edges[e].get('existing')),
        key=lambda e: graph.edges[e]['order'])
    index = {edge: i for i, edge in enumerate(edges)}
    origins = [int(edge[0]) for edge in edges]
    origin_indices = {}
    for i, origin in enumerate(origins):
        origin_indices.setdefault(origin, []).append(i)
    preds = [set() for _ in edges]
    for i, edge in enumerate(edges):
        for dep in graph.edges[edge].get('depends', ()) or ():
            if isinstance(dep, (tuple, list)):
                j = index.get(tuple(dep))
                if j is not None and j != i:
                    preds[i].add(int(j))
            else:
                for j in origin_indices.get(int(dep), ()):
                    if j >= i:
                        break
                    if j != i:
                        preds[i].add(int(j))
    succ = [[] for _ in edges]
    for i, items in enumerate(preds):
        for j in items:
            succ[j].append(i)
    return edges, origins, [sorted(items) for items in preds], succ


def _simultaneous_trial(origins, preds, succ, dists, count, speed,
                        noise=0.0, rng=None):
    """One earliest-finish list-scheduling trial (deterministic if noise=0)."""
    m = len(origins)
    indeg = [len(items) for items in preds]
    ready = [0.0] * m
    feasible = [i for i in range(m) if indeg[i] == 0]
    avail = [0.0] * count
    prev = [-1] * count
    depart = [0.0] * m
    arrive = [0.0] * m
    walk_m = [0.0] * m
    wait_s = [0.0] * m
    agent_of = [0] * m
    inv_speed = 1.0 / speed
    link_build = _LINK_BUILD_S
    while feasible:
        best_key = None
        best_data = None
        best_pos = 0
        for pos, i in enumerate(feasible):
            oi = origins[i]
            ri = ready[i]
            for a in range(count):
                p = prev[a]
                walk = 0.0 if p < 0 else float(dists[p][oi])
                reach = avail[a] + walk * inv_speed
                start = ri if ri > reach else reach
                finish = start + link_build
                score = finish
                if noise:
                    score += rng.random() * noise
                key = (score, walk, a, i)
                if best_key is None or key < best_key:
                    best_key = key
                    best_pos = pos
                    best_data = (a, i, oi, walk, reach, start, finish)
        a, i, oi, walk, reach, start, finish = best_data
        # Remove from feasible list in O(1).
        feasible[best_pos] = feasible[-1]
        feasible.pop()
        depart[i] = finish
        arrive[i] = start
        walk_m[i] = walk
        wait_s[i] = max(0.0, start - reach)
        agent_of[i] = a
        avail[a] = finish
        prev[a] = oi
        for v in succ[i]:
            if finish > ready[v]:
                ready[v] = finish
            indeg[v] -= 1
            if indeg[v] == 0:
                feasible.append(v)
    order = sorted(range(m), key=lambda j: (depart[j], agent_of[j], j))
    return order, depart, arrive, walk_m, wait_s, agent_of, avail


def _simultaneous_assignments(plan, num_agents, walk_speed_mps=None,
                              time_limit=_SIMULTANEOUS_MAX_SECONDS,
                              seed=20261214):
    """Assign links to agents for simultaneous shortest-makespan execution.

    The generated plan determines all links/fields (therefore AP).  This
    scheduler only chooses a valid build order and which agent does each
    link: every agent walks from its previous link origin, waits until the
    link dependencies are finished (explicit ``wait_s``), and all agents
    work in parallel.  Deterministic earliest-finish greedy is improved by
    randomized multi-start within ``time_limit``.  Returns assignments in
    the new build order and rewrites ``edge['order']`` accordingly.
    """
    graph = plan.graph
    edges, origins, preds, succ = _simultaneous_precedences(plan)
    m = len(edges)
    count = max(1, int(num_agents))
    if not m:
        return []
    speed = float(walk_speed_mps or _WALK_SPEED_MPS)
    if not math.isfinite(speed) or speed <= 0:
        speed = _WALK_SPEED_MPS
    dists = plan.portals_dists.tolist()
    best = _simultaneous_trial(
        origins, preds, succ, dists, count, speed)

    def metric(trial):
        order, depart, arrive, walk_m, wait_s, agent_of, avail = trial
        return (max(avail), sum(walk_m), sum(wait_s))

    best_metric = metric(best)
    deadline = time.time() + max(0.05, float(time_limit or 0.0))
    rng = random.Random(int(seed or 0))
    noise_levels = (8.0, 20.0, 45.0, 90.0, 160.0, 280.0)
    trials = 0
    no_improve = 0
    while time.time() < deadline and trials < 6000:
        noise = rng.choice(noise_levels)
        cand = _simultaneous_trial(
            origins, preds, succ, dists, count, speed, noise, rng)
        cand_metric = metric(cand)
        if cand_metric < best_metric:
            best = cand
            best_metric = cand_metric
            no_improve = 0
        else:
            no_improve += 1
        trials += 1
        if no_improve >= 1500:
            break
    order, depart, arrive, walk_m, wait_s, agent_of, avail = best
    # Rewrite build order: link['order'] follows chronological depart
    # (ties keep agent/original order) and is a valid topological order.
    for new_order, old_idx in enumerate(order):
        graph.edges[edges[old_idx]]['order'] = new_order
    assignments = []
    for new_order, old_idx in enumerate(order):
        origin, dest = edges[old_idx]
        assignments.append({
            'agent': int(agent_of[old_idx]),
            'location': int(origin),
            'link': int(dest),
            'arrive': round(float(arrive[old_idx]), 3),
            'depart': round(float(depart[old_idx]), 3),
            'walk_m': float(walk_m[old_idx]),
            'wait_s': round(float(wait_s[old_idx]), 3),
        })
    return assignments


def _planar_chain_candidates(portals_gno, need, max_candidates=120,
                             samples=800):
    """
    Candidate start triangles that can host ``need`` nested splits and
    are worth a trial plan: convex-hull triples (plus sampled hull
    triples), ranked by the number of interior portals.
    """
    from scipy.spatial import ConvexHull
    n = len(portals_gno)
    if n < need + 1:
        return []
    try:
        hull = [int(i) for i in ConvexHull(portals_gno).vertices]
    except Exception:
        hull = list(range(n))
    if len(hull) < 3:
        return []
    cands = set()
    for triple in itertools.combinations(hull, 3):
        cands.add(tuple(sorted(int(i) for i in triple)))
    rng = np.random.default_rng(20261214)
    for _ in range(samples):
        cands.add(tuple(sorted(
            int(i) for i in rng.choice(hull, 3, replace=False))))
    pool = list(range(n))
    scored = []
    for triple in cands:
        count = len(_interior_portals(portals_gno, list(triple), pool))
        if count >= need:
            scored.append((count, triple))
    scored.sort(key=lambda item: -item[0])
    return [triple for _count, triple in scored[:max_candidates]]


def _find_planar_chain_triple(portals_gno, need, trial,
                              max_candidates=120):
    """
    Return the first candidate triangle whose trial plan is valid
    (``trial`` returns a generated plan or None). ``trial`` is also
    what rejects crossing-link decompositions, which the geometric
    chain planner cannot see.
    """
    for triple in _planar_chain_candidates(portals_gno, need,
                                          max_candidates):
        if trial(list(triple)) is not None:
            return list(triple)
    return None


def _portals_text(items):
    """把 list[dict] 形式的 portal 列表还原成可再次解析的文本。"""
    lines = []
    for p in items:
        line = '{0}; pll={1:.6f},{2:.6f}'.format(
            p['name'], float(p['lat']), float(p['lon']))
        if p.get('keys'):
            line += '; {0}'.format(int(p['keys']))
        if p.get('sbul'):
            line += '; SBUL'
        if p.get('more_keys'):
            line += '; MK'
        lines.append(line)
    return '\n'.join(lines)


def run(portals_text, params, progress=None, outdir=None,
        started_at=None, pool=None, variant=0):
    """
    Run a complete maxfield plan.

    Inputs:
      portals_text :: string
        The portal list (same syntax as the maxfield portal file).
      params :: dict
        num_agents, num_field_iterations, num_cpus,
        max_route_solutions, max_route_runtime, under_field_limit,
        output_csv, images, step_plots.
      progress :: callable or None
        progress(fraction, message)
      outdir :: string or None
        If given, write text/CSV/PNG outputs there.
      started_at :: string or None
        ISO timestamp to embed in the result.

    Returns: result dict
    """
    started_at = started_at or datetime.datetime.now().astimezone() \
        .isoformat(timespec='seconds')
    start = time.time()
    warnings = []
    params = dict(params)

    def report(frac, msg):
        if progress is not None:
            try:
                progress(frac, msg)
            except Exception:
                pass

    report(0.02, '正在解析 portal 列表')
    _mode = params.get('mode', 'maximize')
    _iter_desc = ('n/a (bamboo geometric)'
                  if _mode == 'bamboo'
                  else params.get('num_field_iterations', 1000))
    print('[plan] start  params: mode={0} iterations={1} cpus={2} agents={3}'.format(
        _mode,
        _iter_desc,
        params.get('num_cpus', 1),
        params.get('num_agents', 1)), flush=True)
    portals, parse_warnings = parse_portal_text(portals_text)
    warnings.extend(parse_warnings)
    if len(portals) < 3:
        raise ValueError(
            '至少需要 3 个 portal 才能生成 field；当前 portal 列表只有 {0} 个。'
            .format(len(portals)))
    existing_links = _parse_existing_links(
        params.get('existing_links'), portals)
    if existing_links:
        warnings.append(
            '已有 link：{0} 条参与规划（优先复用，不重复计入新建 link/AP/钥匙）。'
            .format(len(existing_links)))
    #
    # Merge duplicate names (the plan is keyed by index, names are
    # only labels, so this is a warning only).
    #
    names = [portal['name'] for portal in portals]
    dupes = sorted({name for name in names if names.count(name) > 1})
    if dupes:
        warnings.append(
            '存在重名 portal（仍按独立 portal 处理）：'
            + '、'.join(dupes))
    #
    # Optional zone constraints: "允许串区" (soft, same-zone preferred)
    # and "禁止串区" (soft: construction order should avoid crossing).
    #
    zone_of, zones = _parse_zones(params.get('zones_text', ''), portals)
    blocked_of, blocked_zones = _parse_zones(
        params.get('zones_blocked_text', ''), portals)
    zone_of, zones = _merge_zones(
        zone_of, zones, blocked_of, blocked_zones, portals)
    zone_strict = [bool(zone.get('strict', True)) for zone in zones]
    if zones:
        allowed = [zone for zone in zones if not zone.get('strict')]
        blocked = [zone for zone in zones if zone.get('strict')]
        parts = []
        if allowed:
            parts.append('允许串区 {0} 个区域共 {1} 个 portal（优先同区，允许跨区）'
                         .format(len(allowed),
                                 sum(z['count'] for z in allowed)))
        if blocked:
            parts.append('禁止串区 {0} 个区域共 {1} 个 portal（施工顺序尽量不跨区）'
                         .format(len(blocked),
                                 sum(z['count'] for z in blocked)))
        warnings.append('区域约束：' + '；'.join(parts) + '。')
    #
    # Generation mode (needed before "指定顶点" to validate the count)
    #
    mode = str(params.get('mode', 'maximize'))
    if mode not in ('maximize', 'single', 'sector', 'dual', 'triple',
                    'bamboo'):
        raise ValueError('未知的生成模式：{0}'.format(mode))
    #
    # Optional explicit starting triangle ("指定顶点"): single/dual/triple
    # allow 1-3 names and auto-complete the triangle from nearby portals;
    # maximize and bamboo require exactly 3 (or empty = auto).
    #
    start_sel = _parse_start_vertices(
        params.get('start_vertices', ''), portals, mode)
    under_limit = params.get('under_field_limit', 2000)
    if under_limit is not None:
        try:
            under_limit = float(under_limit)
        except (TypeError, ValueError):
            raise ValueError('link 长度上限必须是数字，或 0 表示关闭。')
        if under_limit <= 0:
            under_limit = None
    if 'max_sbul' not in params:
        max_sbul = None
    else:
        raw_max_sbul = params.get('max_sbul')
        if raw_max_sbul in (None, ''):
            max_sbul = 0
        else:
            if isinstance(raw_max_sbul, bool):
                raise ValueError('可使用 SBUL 必须是非负整数，或留空表示不使用。')
            try:
                max_sbul = int(raw_max_sbul)
            except (TypeError, ValueError):
                raise ValueError('可使用 SBUL 必须是非负整数，或留空表示不使用。')
            if float(raw_max_sbul) != max_sbul or max_sbul < 0:
                raise ValueError('可使用 SBUL 必须是非负整数，或留空表示不使用。')
    #
    # Plan & optimise
    #
    strategy = mode
    report(0.05, '正在初始化方案')
    plan = Plan(portals,
                num_agents=int(params.get('num_agents', 1)),
                verbose=False,
                field_strategy=strategy,
                zone_of=zone_of,
                zone_strict=zone_strict,
                existing_links=existing_links,
                under_field_limit=under_limit,
                max_sbul=max_sbul)
    #
    # Specified vertices that are not on the convex hull.
    #
    # * old "single" mode: auto-switch to the single-anchor fan-sector
    #   mode with the specified portal as the shared anchor (an interior
    #   anchor is valid for sectors);
    # * dual/triple: keep the mode's geometry (automatic outer starting
    #   triangle from the hull) but use the specified vertices as the
    #   logical main vertices of link orientation (preferred destinations).
    # * maximize/bamboo: the 3 vertices define the outer triangle, so
    #   they still have to be on the hull (handled by the existing
    #   start-triangle fallback below).
    #
    hull_set = {int(v) for v in plan.perim_portals}
    interior_main = False
    if start_sel and mode in ('single', 'dual', 'triple'):
        off_hull = [int(g) for g in start_sel['specified']
                    if int(g) not in hull_set]
        if off_hull and mode == 'single':
            anchor = int(start_sel['specified'][0])
            names = '、'.join(portals[g]['name'] for g in off_hull)
            warnings.append(
                '指定顶点「{0}」不在 portal 集合的凸包（最外层边界）上：'
                '单顶点多重已自动切换为扇区多重（以该 portal 为公共锚点）。'
                .format(names))
            mode = 'sector'
            params['mode'] = 'sector'
            strategy = 'sector'
            plan.field_strategy = 'sector'
            start_sel = {'triple': None, 'specified': [anchor], 'added': []}
        elif off_hull and mode in ('dual', 'triple'):
            triple = start_sel.get('triple')
            if triple:
                if mode == 'dual':
                    plan.main_vertices = [int(triple[1]), int(triple[2])]
                else:
                    plan.main_vertices = [int(v) for v in triple]
            plan.pinned_start = False
            plan.field_start = None
            interior_main = True
            names = '、'.join(portals[g]['name'] for g in off_hull)
            warnings.append(
                '指定顶点「{0}」不在 portal 集合的凸包（最外层边界）上：'
                '外层起始三角形已改为自动从凸包选取，指定顶点作为主顶点'
                '（优先作为 link 终点；几何仍按该模式生成）。'
                .format(names))

    def _trial_plan(triple, depth):
        """Build one plan pinned to ``triple``; return it only if valid."""
        trial = Plan(portals,
                     num_agents=int(params.get('num_agents', 1)),
                     verbose=False,
                     field_strategy=strategy,
                     field_start=[int(g) for g in triple],
                     zone_of=zone_of,
                     zone_strict=zone_strict,
                     existing_links=existing_links,
                     under_field_limit=under_limit,
                     max_sbul=max_sbul)
        trial.pinned_start = True
        trial.field_max_depth = depth
        try:
            graph = Generator(trial).generate(0)
        except Exception:
            return None
        return graph if (graph.ap is not None and graph.ap >= 0) else None

    if mode == 'bamboo':
        #
        # 竹笋（完全多重 / Homogeneous fields）：外层三角形 ABC 内递归取
        # 中心点 P，连 PA/PB/PC 并递归三个子三角形，使外层三角形内均匀
        # 覆盖 N 层 field。层数由参考 HCF 思路的位集 DP 求出（3–7 层，
        # 支持 'max' 自动取最大可行层数）。链接方向由单 portal 出度上限
        # （40 条）与 2km under-field 规则共同决定。
        #
        if zones:
            warnings.append('竹笋按几何递归自动生成，区域约束不参与；已忽略。')
        raw_layers = params.get('layers', 3)
        if isinstance(raw_layers, str) and raw_layers.strip().lower() in (
                'max', 'auto', 'maximum'):
            layers = 'max'
        else:
            try:
                layers = int(raw_layers)
            except (TypeError, ValueError):
                raise ValueError(
                    '竹笋层数必须是 3 到 7 之间的整数，或 max（最大）。')
            if not 3 <= layers <= 7:
                raise ValueError('竹笋层数必须在 3 到 7 之间（或 max）。')
        report(0.08, '正在生成竹笋方案（均匀多重 field）')
        t_bam = time.time()
        # 勾选「无时间上限」时，不只是外层 JobManager 不杀任务，竹笋几何
        # 求解器的内部预算也要一并解除，否则 551 Po / 7 层仍会在 120s 处
        # 报「未在 120.0 秒内找到方案」。
        if bool(params.get('no_time_limit')):
            bamboo_time_limit = 0.0
        else:
            bamboo_time_limit = float(params.get('bamboo_time_limit', 120))
        try:
            info = build_bamboo_plan(
                plan, layers=layers, under_field_limit=under_limit,
                time_limit=bamboo_time_limit,
                seed=params.get('seed', 20261214),
                start_vertices=(start_sel['triple'] if start_sel else None),
                progress=report, variant=int(variant))
        except BambooError as exc:
            raise ValueError('无法生成竹笋方案：{0}'.format(exc))
        if max_sbul is not None:
            used_sbul = sum(_sbul_used(plan.graph.out_degree(i))
                            for i in plan.graph.nodes)
            if used_sbul > max_sbul:
                raise ValueError(
                    '无法生成竹笋方案：SBUL 总数 {0} 超过可使用 SBUL 上限 {1}。'
                    .format(used_sbul, max_sbul))
        if layers == 'max':
            warnings.append(
                '竹笋层数取最大：几何求解找到 {0} 层（3–7 层范围内）。'
                .format(info['layers']))
        print('[plan] bamboo built in {0:.1f}s (layers={1} links={2} '
              'fields={3})'.format(
                  time.time() - t_bam, info['layers'], len(info['order']),
                  sum(len(f) for f in info['fields'])), flush=True)
    elif mode == 'sector':
        # Single-anchor fan-sector mode: the optional "start_vertices"
        # entry is the shared anchor, not a starting triangle.
        if start_sel:
            anchor = int(start_sel['specified'][0])
            plan.field_start = [anchor]
            plan.pinned_start = True
            warnings.append(
                '指定锚点：{0}（以该 portal 为公共顶点划分扇区）。'
                .format(portals[anchor]['name']))
        else:
            plan.pinned_start = False
    elif start_sel and not interior_main:
        #
        # Try the user's vertices as the starting triangle.  Some
        # triangles cannot be decomposed by the requested strategy
        # (the split-point heuristic dead-ends), so also try a few
        # nearby replacements for the auto-completed vertex/vertices
        # before falling back to automatic selection.
        #
        chosen = None
        crossing_conflict = False
        for triple in _start_triple_candidates(portals, start_sel, mode):
            trial = Plan(portals,
                         num_agents=int(params.get('num_agents', 1)),
                         verbose=False,
                         field_strategy=strategy,
                         field_start=[int(g) for g in triple],
                         zone_of=zone_of,
                         zone_strict=zone_strict,
                         existing_links=existing_links,
                         under_field_limit=under_limit,
                         max_sbul=max_sbul)
            trial.pinned_start = True
            try:
                graph = Generator(trial).generate(0)
            except Exception:
                continue
            if graph.ap is not None and graph.ap >= 0:
                chosen = triple
                break
            if graph.graph.get('_reject') in ('crossing',
                                               'crossing_existing'):
                crossing_conflict = True
        if chosen is None:
            if crossing_conflict:
                warnings.append(
                    '指定顶点与「link 不能交叉」冲突：以这些顶点为起始三角形的方案都会'
                    '产生交叉 link（Ingress 不允许），已自动改用其它起始三角形。'
                    '如需使用指定顶点，请更换顶点组合。')
            else:
                hull_warning = _specified_off_hull_warning(
                    portals, start_sel, plan.perim_portals)
                if hull_warning:
                    warnings.append(hull_warning)
                else:
                    warnings.append(
                        '指定顶点无法作为起始三角形（已尝试附近 {0} 种组合），'
                        '本次改为自动选取顶点；建议更换顶点或模式。'
                        .format(len(_start_triple_candidates(portals, start_sel, mode))))
            plan.pinned_start = False
        else:
            plan.field_start = [int(g) for g in chosen]
            plan.pinned_start = True
            names = '、'.join(portals[g]['name'] for g in chosen)
            warnings.append(
                '指定顶点：{0}（首个三角形以这三个 portal 为顶点）。'
                .format(names))
    t_gen = time.time()
    print('[plan] portals={0} zones={1}  generating field plans ...'.format(
        len(portals), len(zones)), flush=True)
    if mode != 'bamboo':
        plan.optimize(
            num_field_iterations=int(params.get('num_field_iterations', 1000)),
            num_cpus=int(params.get('num_cpus', 1)),
            progress=report,
            pool=pool,
            path_first=bool(params.get('path_first', True)))
        print('[plan] field plans done in {0:.1f}s'.format(
            time.time() - t_gen), flush=True)
    agent_strategy = str(
        params.get('agent_strategy', 'simultaneous') or 'simultaneous')
    if agent_strategy == 'simultaneous':
        #
        # 多人同时行动：保留所选模式生成的全部 link/field（AP 不丢），
        # 只求解满足依赖的最短工期排程与任务分配；允许中间等待，步行
        # 配速由 walk_pace（分钟/公里）控制。
        #
        t_sim = time.time()
        sim_budget = min(
            _SIMULTANEOUS_MAX_SECONDS,
            max(0.2, float(params.get('max_route_runtime', 60) or 0.2)))
        try:
            plan.assignments = _simultaneous_assignments(
                plan, int(params.get('num_agents', 1)),
                walk_speed_mps=_walk_speed_mps(params),
                time_limit=sim_budget,
                seed=params.get('seed', 20261214))
            print('[plan] simultaneous schedule applied '
                  '({0} links, {1:.2f}s)'.format(
                      len(plan.graph.edges), time.time() - t_sim),
                  flush=True)
        except Exception as err:
            warnings.append(
                '同时行动调度失败：{0}（回退按路线分段分配）。'.format(err))
            plan.assignments = _linear_assignments(
                plan, int(params.get('num_agents', 1)), 'route')
    else:
        linear_reordered = False
        if mode == 'bamboo':
            # 竹笋的 link 顺序由几何依赖决定，不能再做线性重排；多人分配
            # 仍按 _linear_assignments（route / round_robin）处理。
            linear_reordered = True
            print('[plan] bamboo order kept (no linear reorder)', flush=True)
        elif bool(params.get('linear_order', True)):
            try:
                linear_reordered = _linearize_build_order(
                    plan, int(params.get('build_segments', 10)))
            except Exception as err:  # never fail the job over ordering
                warnings.append(
                    '线性施工顺序重排失败：{0}（保持原顺序）。'.format(err))
        if linear_reordered:
            plan.assignments = _linear_assignments(
                plan, int(params.get('num_agents', 1)), agent_strategy)
            print('[plan] linear build order applied ({0} links)'.format(
                len(plan.graph.edges)), flush=True)
        else:
            t_route = time.time()
            plan.route_agents(
                max_route_solutions=int(
                    params.get('max_route_solutions', 1000)),
                max_route_runtime=int(params.get('max_route_runtime', 60)),
                progress=report)
            print('[plan] agent routes done in {0:.1f}s'.format(
                time.time() - t_route), flush=True)
    under_field_limit = under_limit
    report(0.96, '正在校验方案')
    result = to_dict(plan, warnings, params, started_at,
                     time.time() - start,
                     under_field_limit=under_field_limit,
                     zones=zones)
    if existing_links:
        reused = int(result['stats'].get('existing_links_reused', 0))
        if reused < len(existing_links):
            result['warnings'].append(
                '已有 link 实际复用 {0}/{1} 条进入新 field；其余 link 未进入本次方案'
                '（受模式与几何约束），可调整绘制或顶点以提高复用。'
                .format(reused, len(existing_links)))
    if result['stats']['cross_zone_links']:
        result['warnings'].append(
            '跨区 link {0} 条（软约束：已优先同区域，允许跨区，仅提示）。'
            .format(result['stats']['cross_zone_links']))
    if result['stats']['backtrack_links']:
        result['warnings'].append(
            '回头路：共 {0} 处连续反向 link（同一探员 A→B 后立即 B→A），'
            '建议调整施工顺序。'.format(result['stats']['backtrack_links']))
    if result['stats'].get('zone_crossings'):
        result['warnings'].append(
            '禁止串区（软约束）：探员施工顺序在区域间移动 {0} 次（未强制，仅提示；'
            '可减少禁止串区的区域或调整施工顺序）。'
            .format(result['stats']['zone_crossings']))
    #
    # Optional output files
    #
    if outdir is not None:
        report(0.96, '正在写出输出文件')
        try:
            file_errors = write_output_files(
                plan, outdir,
                output_csv=bool(params.get('output_csv', True)),
                want_images=bool(params.get('images', False)),
                want_step_plots=bool(params.get('step_plots', False)))
            for name, err in file_errors:
                result['warnings'].append(
                    '无法生成 {0}：{1}'.format(name, err))
        except Exception as err:
            result['warnings'].append(
                '无法写出输出文件：{0}'.format(err))
    return result


def _solution_portal_set(result):
    """Return the frozenset of portal indices actually used by a solution."""
    used = set()
    for link in result.get('links') or ():
        try:
            used.add(int(link['o']))
            used.add(int(link['d']))
        except (KeyError, TypeError, ValueError):
            pass
    for fld in result.get('fields') or ():
        for vertex in fld.get('vertices') or ():
            try:
                used.add(int(vertex))
            except (TypeError, ValueError):
                pass
    for link in result.get('existing_links') or ():
        try:
            used.add(int(link['o']))
            used.add(int(link['d']))
        except (KeyError, TypeError, ValueError):
            pass
    return frozenset(used)


def _solution_time_key(result):
    """Ranking key: shortest construction time first."""
    stats = result.get('stats') or {}
    try:
        build_time = float(stats.get('build_time_s', float('inf')))
    except (TypeError, ValueError):
        build_time = float('inf')
    try:
        total_walk = float(stats.get('total_walk_m', float('inf')))
    except (TypeError, ValueError):
        total_walk = float('inf')
    try:
        total_wait = float(stats.get('total_wait_s', 0.0))
    except (TypeError, ValueError):
        total_wait = 0.0
    try:
        neg_ap = -float(stats.get('ap', 0.0))
    except (TypeError, ValueError):
        neg_ap = 0.0
    return (build_time, total_walk, total_wait, neg_ap)


def _solution_plan_signature(result):
    """Structural signature: portal set + undirected links + field vertex sets.

    Two plans with the same used portals but a different link/field layout are
    distinct solutions; plans that only differ in agent order/route for the
    same geometry are still treated as duplicates.
    """
    links = set()
    for link in list(result.get('links') or ()) + list(result.get('existing_links') or ()):
        try:
            o, d = int(link['o']), int(link['d'])
        except (KeyError, TypeError, ValueError):
            continue
        links.add((o, d) if o <= d else (d, o))
    fields = set()
    for fld in result.get('fields') or ():
        try:
            verts = tuple(sorted(int(v) for v in (fld.get('vertices') or ())))
        except (TypeError, ValueError):
            continue
        if verts:
            fields.add(verts)
    return (_solution_portal_set(result), tuple(sorted(links)),
            tuple(sorted(fields)))


def _dedupe_solutions(candidates):
    """Group by plan structure; keep the shortest-time plan per structure."""
    best = {}
    for result in candidates:
        signature = _solution_plan_signature(result)
        old = best.get(signature)
        if old is None or \
                _solution_time_key(result) < _solution_time_key(old):
            best[signature] = result
    out = list(best.values())
    out.sort(key=_solution_time_key)
    return out


def run_multi(portals_text, params, progress=None, outdir=None,
              started_at=None, pool=None):
    """Run up to ``num_solutions`` structurally distinct plans.

    Solutions are grouped by plan structure (used portal set + link/field
    layout).  Different portal sets are preferred; when every portal is used
    (so no other portal set is possible), variants with a different link or
    field layout are kept as additional solutions.  When several candidates
    share the same structure, only the plan with the shortest construction
    time (``stats.build_time_s``) is kept.  The fastest selected plan is
    returned at the top level and all selected plans are also stored in
    ``solutions``; additional output files live under ``solutions/solN/``.
    """
    params = dict(params or {})
    try:
        count = int(params.get('num_solutions', 1) or 1)
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(5, count))
    if count <= 1:
        return run(portals_text, params, progress=progress, outdir=outdir,
                   started_at=started_at, pool=pool)

    def report(frac, msg):
        if progress is not None:
            try:
                progress(frac, msg)
            except Exception:
                pass

    base_seed = int(params.get('seed', 20261214) or 20261214)
    started = started_at or datetime.datetime.now().astimezone() \
        .isoformat(timespec='seconds')
    attempts = []          # list of (result, staging_dir or None)
    seen_sets = set()
    seen_signatures = set()
    extra_warnings = []
    last_error = None
    consecutive_dupes = 0
    max_attempts = min(10, max(count, count * 2))
    temp_root = None
    if outdir is not None:
        os.makedirs(outdir, exist_ok=True)
        temp_root = tempfile.mkdtemp(prefix='.multi-', dir=outdir)

    attempt = 0
    try:
        while attempt < max_attempts and len(seen_sets) < count:
            sub = dict(params)
            sub['num_solutions'] = 1
            seed = base_seed + attempt * 7919
            sub['seed'] = seed
            random.seed(seed)
            np.random.seed(seed % (2 ** 32))
            sol_out = None
            if temp_root is not None:
                sol_out = os.path.join(
                    temp_root, 'attempt{0}'.format(attempt + 1))
                os.makedirs(sol_out, exist_ok=True)

            def _sub_progress(frac, msg, attempt=attempt):
                try:
                    f = max(0.0, min(1.0, float(frac)))
                except (TypeError, ValueError):
                    f = 0.0
                found = min(len(seen_signatures), count)
                report((attempt + f) / float(max_attempts),
                       '候选方案 {0}/{1}（目标 {2} 个方案，已找到 {3}/{2}）'
                       ' · {4}'.format(attempt + 1, max_attempts, count,
                                      found, msg))

            try:
                result = run(portals_text, sub, progress=_sub_progress,
                             outdir=sol_out, started_at=started, pool=pool,
                             variant=attempt)
            except Exception as err:  # noqa: BLE001 - one bad variant is ok
                last_error = err
                extra_warnings.append(
                    '方案 {0} 生成失败：{1}'.format(attempt + 1, err))
                attempt += 1
                continue

            pset = _solution_portal_set(result)
            signature = _solution_plan_signature(result)
            seen_sets.add(pset)
            if signature in seen_signatures:
                consecutive_dupes += 1
            else:
                seen_signatures.add(signature)
                consecutive_dupes = 0
            attempts.append((result, sol_out))
            attempt += 1

            # If one plan already uses every input portal, no new portal set
            # is possible; but the user still asked for N solutions, so keep
            # trying different seeds until we have N distinct structures
            # (or hit the attempt / duplicate limit).
            try:
                n_portals = len(result.get('portals') or ())
            except TypeError:
                n_portals = 0
            full_cover = bool(n_portals) and len(pset) >= n_portals
            if full_cover and len(seen_signatures) >= count:
                break
            if consecutive_dupes >= 3:
                break

        if not attempts:
            if last_error is not None:
                raise last_error
            raise ValueError('无法生成任何方案')

        selected = _dedupe_solutions([r for r, _ in attempts])[:count]

        if temp_root is not None:
            stage_by_id = {id(r): st for r, st in attempts}
            for idx, result in enumerate(selected):
                stage = stage_by_id.get(id(result))
                if not stage or not os.path.isdir(stage):
                    continue
                if idx == 0:
                    for name in os.listdir(stage):
                        src = os.path.join(stage, name)
                        dst = os.path.join(outdir, name)
                        if os.path.isdir(dst):
                            shutil.rmtree(dst, ignore_errors=True)
                        elif os.path.exists(dst):
                            os.remove(dst)
                        shutil.move(src, dst)
                else:
                    dst = os.path.join(outdir, 'solutions',
                                       'sol{0}'.format(idx + 1))
                    if os.path.isdir(dst):
                        shutil.rmtree(dst, ignore_errors=True)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(stage, dst)
    finally:
        if temp_root is not None:
            shutil.rmtree(temp_root, ignore_errors=True)

    selected = [dict(sol) for sol in selected]
    for idx, sol in enumerate(selected):
        sol['solution_index'] = idx + 1
        sol['solution_count'] = len(selected)
    primary = selected[0]
    primary['params'] = dict(params)
    primary['params']['num_solutions'] = count
    parent = dict(primary)
    parent['solutions'] = selected
    parent['warnings'] = list(primary.get('warnings') or []) + \
        extra_warnings + [
            '已生成 {0} 套方案（请求 {1} 套；按方案结构去重：portal 集合与 '
            'link/field 结构均相同才视为重复，同一结构仅保留用时最短的一套）。'
            '可在右上方「方案」切换查看。'
            .format(len(selected), count)
        ]
    report(1.0, '方案已就绪（{0}/{1}）'.format(len(selected), count))
    return parent
