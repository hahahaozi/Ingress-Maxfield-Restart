#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - planbuild.py

Glue between the maxfield optimisation library and the web API: run a
plan and serialise everything the frontend needs into plain JSON.
"""

import datetime
import itertools
import math
import os
import re
import time
import traceback

import numpy as np

from .maxfield.maxfield import parse_portal_text, __version__
from .maxfield.plan import Plan
from .maxfield.generator import Generator
from .maxfield.fielder import find_chain_triple
from .maxfield.field import _interior_portals, _deep_chain_plan, _inside_triangle
from .maxfield.validate import collect_fields, validate_plan


def _as_int(value):
    return int(value)


def _as_float(value):
    return float(value)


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
    * ``dual``     -> 1-2 vertices (the pair);
    * ``triple``   -> 1-3 vertices;
    * ``maximize`` / ``perfect`` -> exactly 3 (or empty = auto).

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
        'single': (1, 1), 'dual': (1, 2), 'triple': (1, 3),
        'perfect': (3, 3), 'maximize': (3, 3),
    }.get(mode, (3, 3))
    lo, hi = limits
    if not lo <= len(names) <= hi:
        label = {'single': '单顶点多重', 'dual': '双顶点多重',
                 'triple': '三顶点多重', 'perfect': '完美多重',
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
        segments.append({
            'fields': sorted(member_ids),
            'portals': portals,
            'links': int(seg_links),
            'centroid': [lon, lat],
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
        graph.edges, key=lambda edge: graph.edges[edge]['order'])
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
                depends_links.append(
                    _as_int(graph.edges[tuple(dep)]['order']))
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
        portals.append({
            'i': i,
            'name': portal['name'],
            'lon': _as_float(portal['lon']),
            'lat': _as_float(portal['lat']),
            'x': _as_float(plan.portals_mer[i, 0]),
            'y': _as_float(plan.portals_mer[i, 1]),
            'keys': _as_int(portal['keys']),
            'sbul': bool(portal['sbul']),
            'in_degree': _as_int(graph.in_degree(i)),
        })
    #
    # Agent assignments
    #
    assignments = []
    last_dest = {}
    for order, ass in enumerate(plan.assignments):
        agent = _as_int(ass['agent'])
        origin = _as_int(ass['location'])
        dest = _as_int(ass['link'])
        walk = 0
        if agent in last_dest:
            walk = _as_int(plan.portals_dists[last_dest[agent], origin])
        assignments.append({
            'order': order,
            'agent': agent,
            'o': origin,
            'd': dest,
            'arrive': _as_float(ass['arrive']),
            'depart': _as_float(ass['depart']),
            'walk_m': walk,
        })
        last_dest[agent] = dest
    #
    # Key preparation
    #
    key_prep = []
    for i, portal in enumerate(plan.portals):
        needed = _as_int(graph.in_degree(i))
        have = _as_int(portal['keys'])
        key_prep.append({
            'portal': i,
            'name': portal['name'],
            'needed': needed,
            'have': have,
            'remaining': max(0, needed - have),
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
                 'walk_m': step['walk_m']} for step in steps]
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
                dest, origin = prev.get('d'), nxt.get('o')
                if not (isinstance(dest, int) and isinstance(origin, int)):
                    continue
                if not (0 <= dest < len(zones_list)
                        and 0 <= origin < len(zones_list)):
                    continue
                z1, z2 = zones_list[dest], zones_list[origin]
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
        'build_time_s': build_time,
        'single_agent_length_m': _as_float(graph.length),
        'under_field_links': sum(1 for link in links
                                 if link['under_field']),
        'under_field_violations': len(validation['violations']),
        'crossings': len(validation['crossings']),
        'cross_zone_links': _as_int(cross_zone_links),
        'zone_crossings': _as_int(zone_crossings),
        'backtrack_links': _as_int(backtrack_links),
        'gate_failures': _as_int(gate_failures),
        'num_agents': plan.num_agents,
        'mode': str(params.get('mode', 'maximize')),
        'path_first': bool(params.get('path_first', True)),
        'layers': _field_nesting_depth(
            getattr(graph, 'firstgen_fields', None)),
    }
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


def _segment_nn_order(segments):
    """Nearest-neighbour order of segments starting from the westmost one."""
    cents = [s['centroid'] for s in segments]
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
    ordered = sorted(graph.edges,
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
    #
    # Topological order with segment priority: dependencies must always
    # be built first (a field needs its earlier edges), while the
    # segment rank keeps the team sweeping across the map instead of
    # jumping back and forth.
    #
    original_index = {edge: i for i, edge in enumerate(ordered)}
    children = {edge: [] for edge in ordered}
    indegree = {edge: 0 for edge in ordered}
    for edge in ordered:
        for dep in graph.edges[edge]['depends']:
            if not isinstance(dep, (tuple, list)):
                continue
            dep_edge = tuple(dep)
            if dep_edge not in indegree:
                continue
            children[dep_edge].append(edge)
            indegree[edge] += 1
    import heapq
    heap = [(seg_rank.get(link_segment(edge), len(sequence)),
             original_index[edge], edge)
            for edge in ordered if indegree[edge] == 0]
    heapq.heapify(heap)
    new_order = []
    while heap:
        _, _, edge = heapq.heappop(heap)
        new_order.append(edge)
        for child in children[edge]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(
                    heap,
                    (seg_rank.get(link_segment(child), len(sequence)),
                     original_index[child], child))
    if len(new_order) != len(ordered):
        return False
    for index, edge in enumerate(new_order):
        graph.edges[edge]['order'] = index
    plan.linear_order = True
    return True


def _linear_assignments(plan, num_agents):
    """Assign the linear build order to agents as contiguous chunks.

    Each agent keeps a single walking route over its own consecutive
    chunk, so the team never walks back and forth between segments.
    Walking speed 1 m/s and 30 s per link mirror ``Plan.route_agents``.
    """
    graph = plan.graph
    ordered = sorted(graph.edges,
                     key=lambda edge: graph.edges[edge]['order'])
    count = max(1, int(num_agents))
    chunk = max(1, len(ordered) // count)
    clock = [0.0] * count
    position = [None] * count
    assignments = []
    for index, (origin, dest) in enumerate(ordered):
        agent = min(count - 1, index // chunk)
        if position[agent] is None:
            walk = 0.0
            arrive = 0.0
        else:
            walk = float(plan.portals_dists[position[agent], origin])
            arrive = clock[agent] + walk / _WALK_SPEED_MPS
        depart = arrive + _LINK_BUILD_S
        clock[agent] = depart
        position[agent] = dest
        assignments.append({
            'agent': int(agent),
            'location': int(origin),
            'link': int(dest),
            'arrive': round(arrive, 3),
            'depart': round(depart, 3),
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
        lines.append(line)
    return '\n'.join(lines)


def run(portals_text, params, progress=None, outdir=None,
        started_at=None, pool=None):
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

    report(0.02, 'parsing portal list')
    print('[plan] start  params: mode={0} iterations={1} cpus={2} agents={3}'.format(
        params.get('mode', 'maximize'),
        params.get('num_field_iterations', 1000),
        params.get('num_cpus', 1),
        params.get('num_agents', 1)), flush=True)
    portals, parse_warnings = parse_portal_text(portals_text)
    warnings.extend(parse_warnings)
    if len(portals) < 3:
        raise ValueError(
            'At least three portals are required to build fields; '
            'the portal list contains {0}.'.format(len(portals)))
    #
    # Merge duplicate names (the plan is keyed by index, names are
    # only labels, so this is a warning only).
    #
    names = [portal['name'] for portal in portals]
    dupes = sorted({name for name in names if names.count(name) > 1})
    if dupes:
        warnings.append(
            'Duplicate portal names (they remain separate portals): '
            + ', '.join(dupes))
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
    if mode not in ('maximize', 'single', 'dual', 'triple', 'perfect'):
        raise ValueError('Unknown generation mode: {0}'.format(mode))
    #
    # Optional explicit starting triangle ("指定顶点"): single/dual/triple
    # allow 1-3 names and auto-complete the triangle from nearby portals;
    # maximize/perfect require exactly 3 (or empty = auto).
    #
    start_sel = _parse_start_vertices(
        params.get('start_vertices', ''), portals, mode)
    if start_sel and mode == 'perfect':
        names = '、'.join(portals[gno]['name'] for gno in start_sel['specified'])
        if start_sel['added']:
            added = '、'.join(portals[gno]['name'] for gno in start_sel['added'])
            warnings.append(
                '指定顶点：{0}（已自动补全「{1}」组成首个三角形）。'
                .format(names, added))
        else:
            warnings.append(
                '指定顶点：{0}（首个三角形以这三个 portal 为顶点）。'
                .format(names))
    #
    # Plan & optimise
    #
    strategy = mode
    requested_layers = None
    if mode == 'perfect':
        requested_layers = int(params.get('layers', 5))
        if not 3 <= requested_layers <= 6:
            raise ValueError(
                'Perfect multi-layer mode supports 3-6 layers, '
                'got {0}.'.format(requested_layers))
    report(0.05, 'initialising plan')
    plan = Plan(portals,
                num_agents=int(params.get('num_agents', 1)),
                verbose=False,
                field_strategy=strategy,
                zone_of=zone_of,
                zone_strict=zone_strict)

    def _trial_plan(triple, depth):
        """Build one plan pinned to ``triple``; return it only if valid."""
        trial = Plan(portals,
                     num_agents=int(params.get('num_agents', 1)),
                     verbose=False,
                     field_strategy=strategy,
                     field_start=[int(g) for g in triple],
                     zone_of=zone_of,
                     zone_strict=zone_strict)
        trial.pinned_start = True
        trial.field_max_depth = depth
        try:
            graph = Generator(trial).generate(0)
        except Exception:
            return None
        return graph if (graph.ap is not None and graph.ap >= 0) else None

    if mode == 'perfect':
        #
        # Find the deepest chain the portal layout can actually support
        # and downgrade explicitly instead of silently missing layers.
        # depth 0 is the outer field, so x layers = max depth x-1.
        # A geometric chain can still be rejected because its links
        # cross, so every candidate is trial-generated once first.
        #
        target = requested_layers

        def _maximize_fallback(reason):
            warnings.append(reason)
            params['mode'] = 'maximize'
            return Plan(portals,
                        num_agents=int(params.get('num_agents', 1)),
                        verbose=False,
                        field_strategy='maximize',
                        zone_of=zone_of,
                        zone_strict=zone_strict)

        def _drop_outliers_retry(label):
            """完美模式允许不把全部 Po 用上：从离群点开始逐个剔除重试。"""
            if params.get('_no_drop') or len(portals) <= 12:
                return None
            lons = np.array([p['lon'] for p in portals], dtype=float)
            lats = np.array([p['lat'] for p in portals], dtype=float)
            cx, cy = lons.mean(), lats.mean()
            order = [int(i) for i in np.argsort(
                np.hypot(lons - cx, lats - cy))[::-1]]
            pinned = set(start_sel['triple']) if start_sel else set()
            dropped = []
            max_k = min(8, max(0, len(portals) - 12))
            for idx in order[:max_k]:
                if idx in pinned:
                    continue
                dropped.append(idx)
                drop_set = set(dropped)
                sub = [p for i, p in enumerate(portals)
                       if i not in drop_set]
                sub_params = dict(params)
                sub_params['_no_drop'] = True
                try:
                    res = run(sub, sub_params, progress=progress)
                except Exception:
                    continue
                if res.get('stats', {}).get('mode') != 'perfect':
                    continue
                names = [portals[i]['name'] for i in dropped]
                res.setdefault('warnings', [])
                res['warnings'].insert(
                    0,
                    '{0}：为能嵌套打满，已忽略 {1} 个离群 Po（{2}）；'
                    '如需全部使用，请改用「最大化」模式。'
                    .format(label, len(dropped), '、'.join(names)))
                res['stats']['requested_num_portals'] = len(portals)
                return res
            return None

        def _subset_perfect_retry(triple):
            """
            完美模式允许不用全部 Po：只用起始三角形内/上的点做计划，
            三角形外的 Po 直接忽略（它们的场无法无交叉地并进嵌套结构）。
            """
            if params.get('_no_drop'):
                return None
            proj = plan.portals_gno
            tri = [int(i) for i in triple]
            pts = proj[tri]
            keep = set(tri)
            for i in range(len(proj)):
                if i in keep:
                    continue
                if _inside_triangle(pts, proj[i]):
                    keep.add(i)
            if len(keep) < target + 1 or len(keep) >= len(portals):
                return None
            sub = [portals[i] for i in sorted(keep)]
            sub_params = dict(params)
            sub_params['_no_drop'] = True
            sub_params['output_csv'] = False
            sub_params['images'] = False
            sub_params['step_plots'] = False
            sub_params['num_cpus'] = 1
            sub_params['num_field_iterations'] = max(
                10, min(int(sub_params.get('num_field_iterations', 10)), 50))
            sub_params['start_vertices'] = '; '.join(
                portals[i]['name'] for i in tri)
            try:
                res = run(_portals_text(sub), sub_params, progress=progress)
            except Exception as exc:
                print('[plan] subset retry error: {0}'.format(exc),
                      file=sys.stderr, flush=True)
                return None
            if res.get('stats', {}).get('mode') != 'perfect':
                return None
            # 试跑只用了最少迭代；最终计划用用户要求的迭代次数重跑，
            # 避免「选 1000 次却只迭代 50 次」以及层数打不满的问题。
            final_params = dict(params)
            final_params['_no_drop'] = True
            final_params['start_vertices'] = sub_params['start_vertices']
            try:
                final_res = run(_portals_text(sub), final_params,
                                progress=progress)
            except Exception as exc:
                print('[plan] subset final error: {0}'.format(exc),
                      file=sys.stderr, flush=True)
                final_res = None
            if (final_res is not None
                    and final_res.get('stats', {}).get('mode') == 'perfect'):
                res = final_res
            else:
                return None
            dropped = [portals[i]['name'] for i in range(len(portals))
                       if i not in keep]
            actual = int(res.get('stats', {}).get('layers', 0))
            res.setdefault('warnings', [])
            res['warnings'].insert(
                0,
                '完美 {0} 重只使用起始三角形内/上的 {1} 个 Po（共 {2} 个），'
                '已忽略三角形外的 {3} 个 Po（{4}{5}）；'
                '如需全部使用，请改用「最大化」模式。'
                .format(actual, len(sub), len(portals), len(dropped),
                        '、'.join(dropped[:8]),
                        ' 等' if len(dropped) > 8 else ''))
            if actual < requested_layers:
                res['warnings'].insert(
                    0,
                    '完美 {0} 重无法打满：指定顶点与「link 不能交叉」约束下，'
                    '当前最多只能做到完美 {1} 重（请求 {0} 重）。'
                    '如需更高层数，请更换顶点或减少层数。'
                    .format(requested_layers, actual))
            res['stats']['requested_num_portals'] = len(portals)
            return res

        if start_sel:
            triple = list(start_sel['triple'])
            all_idx = list(range(len(plan.portals_gno)))
            contents = _interior_portals(
                plan.portals_gno, triple, all_idx)
            while target > 3 and _deep_chain_plan(
                    plan.portals_gno, triple, contents,
                    target - 1, [800]) is None:
                target -= 1
            if _deep_chain_plan(plan.portals_gno, triple,
                                contents, target - 1, [800]) is None:
                retried = _subset_perfect_retry(triple)
                if retried is not None:
                    return retried
                retried = _drop_outliers_retry(
                    '完美 {0} 重'.format(target))
                if retried is not None:
                    return retried
                plan = _maximize_fallback(
                    '指定的三个顶点内部没有足够的可逐层收缩的 Po，'
                    '连完美 3 重都无法打满；已改用「最大化」模式生成。')
                mode = 'maximize'
                strategy = 'maximize'
            else:
                if target != requested_layers:
                    warnings.append(
                        '指定顶点下最多只能完美 {0} 重（请求 {1} 重），'
                        '已按 {0} 重生成。'.format(target, requested_layers))
                if _trial_plan(triple, target - 1) is not None:
                    plan.field_start = triple
                    plan.pinned_start = True
                    plan.field_max_depth = target - 1
                else:
                    chosen = None
                    for t in range(target, 2, -1):
                        cand = _find_planar_chain_triple(
                            plan.portals_gno, t - 1,
                            lambda tr, dep=t - 1: _trial_plan(tr, dep))
                        if cand is not None:
                            chosen = (cand, t)
                            break
                    if chosen is not None:
                        triple, target = chosen
                        plan.field_start = triple
                        plan.pinned_start = True
                        plan.field_max_depth = target - 1
                        warnings.append(
                            '指定顶点与「link 不能交叉」冲突：以这些顶点为起始三角形'
                            '的方案会产生交叉 link（Ingress 不允许），已自动改用其它'
                            '起始三角形（完美 {0} 重）。如需使用指定顶点，请更换顶点。'
                            .format(target))
                    else:
                        retried = _subset_perfect_retry(triple)
                        if retried is not None:
                            return retried
                        retried = _drop_outliers_retry(
                            '完美 {0} 重'.format(target))
                        if retried is not None:
                            return retried
                        plan = _maximize_fallback(
                            '指定顶点下没有找到无交叉的完美 {0} 重方案；'
                            '已自动改用「最大化」模式生成（AP 优先，不强制层数）。'
                            '如需完美多重，请更换顶点或降低层数。'.format(target))
                        mode = 'maximize'
                        strategy = 'maximize'
        else:
            chosen = None
            for t in range(target, 2, -1):
                triple = _find_planar_chain_triple(
                    plan.portals_gno, t - 1,
                    lambda tr, dep=t - 1: _trial_plan(tr, dep))
                if triple is not None:
                    chosen = (list(triple), t)
                    break
            if chosen is None:
                cand_triples = _planar_chain_candidates(
                    plan.portals_gno, target - 1,
                    max_candidates=8, samples=200)
                for cand in cand_triples:
                    retried = _subset_perfect_retry(list(cand))
                    if retried is not None:
                        return retried
                retried = _drop_outliers_retry(
                    '完美 {0} 重'.format(target))
                if retried is not None:
                    return retried
                plan = _maximize_fallback(
                    '当前 Po 群在完美模式下没有找到无交叉的起始三角形'
                    '（至少 3 重）；已自动改用「最大化」模式生成。')
                mode = 'maximize'
                strategy = 'maximize'
            else:
                triple, target = chosen
                if target != requested_layers:
                    warnings.append(
                        '因 Po 的数量/位置限制，无法实现完美 {0} 重；当前为完美 {1} 重，'
                        '并按完美 {1} 重打满（{0} 层需要至少 {2} 个可逐层收缩的内部 Po）。'
                        .format(requested_layers, target, requested_layers - 1))
                plan.field_start = list(triple)
                plan.field_max_depth = target - 1
    elif start_sel:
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
                         zone_strict=zone_strict)
            trial.pinned_start = True
            try:
                graph = Generator(trial).generate(0)
            except Exception:
                continue
            if graph.ap is not None and graph.ap >= 0:
                chosen = triple
                break
            if graph.graph.get('_reject') == 'crossing':
                crossing_conflict = True
        if chosen is None:
            if crossing_conflict:
                warnings.append(
                    '指定顶点与「link 不能交叉」冲突：以这些顶点为起始三角形的方案都会'
                    '产生交叉 link（Ingress 不允许），已自动改用其它起始三角形。'
                    '如需使用指定顶点，请更换顶点组合。')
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
    plan.optimize(
        num_field_iterations=int(params.get('num_field_iterations', 1000)),
        num_cpus=int(params.get('num_cpus', 1)),
        progress=report,
        pool=pool,
        path_first=bool(params.get('path_first', True)))
    print('[plan] field plans done in {0:.1f}s'.format(time.time() - t_gen),
          flush=True)
    linear_reordered = False
    if mode != 'perfect' and bool(params.get('linear_order', True)):
        try:
            linear_reordered = _linearize_build_order(
                plan, int(params.get('build_segments', 10)))
        except Exception as err:  # never fail the job over ordering
            warnings.append(
                '线性施工顺序重排失败：{0}（保持原顺序）。'.format(err))
    if linear_reordered:
        plan.assignments = _linear_assignments(
            plan, int(params.get('num_agents', 1)))
        print('[plan] linear build order applied ({0} links)'.format(
            len(plan.graph.edges)), flush=True)
    else:
        t_route = time.time()
        plan.route_agents(
            max_route_solutions=int(params.get('max_route_solutions', 1000)),
            max_route_runtime=int(params.get('max_route_runtime', 60)),
            progress=report)
        print('[plan] agent routes done in {0:.1f}s'.format(
            time.time() - t_route), flush=True)
    under_field_limit = params.get('under_field_limit', 2000)
    if under_field_limit is not None:
        under_field_limit = float(under_field_limit)
        if under_field_limit <= 0:
            under_field_limit = None
    report(0.96, 'validating plan')
    result = to_dict(plan, warnings, params, started_at,
                     time.time() - start,
                     under_field_limit=under_field_limit,
                     zones=zones)
    if result['stats']['cross_zone_links']:
        result['warnings'].append(
            '跨区 link {0} 条（软约束：已优先同区域，允许跨区，仅提示）。'
            .format(result['stats']['cross_zone_links']))
    if result['stats']['backtrack_links']:
        result['warnings'].append(
            '回头路：共 {0} 处连续反向 link（同一探员 A→B 后立即 B→A），'
            '建议调整施工顺序。'.format(result['stats']['backtrack_links']))
    if mode == 'perfect' and result['stats']['layers'] < target:
        result['warnings'].append(
            '完美 {0} 重打满失败：实际只嵌套到 {1} 层。'.format(
                target, result['stats']['layers']))
    if result['stats'].get('zone_crossings'):
        result['warnings'].append(
            '禁止串区（软约束）：探员施工顺序在区域间移动 {0} 次（未强制，仅提示；'
            '可减少禁止串区的区域或调整施工顺序）。'
            .format(result['stats']['zone_crossings']))
    #
    # Optional output files
    #
    if outdir is not None:
        report(0.96, 'writing output files')
        try:
            file_errors = write_output_files(
                plan, outdir,
                output_csv=bool(params.get('output_csv', True)),
                want_images=bool(params.get('images', False)),
                want_step_plots=bool(params.get('step_plots', False)))
            for name, err in file_errors:
                result['warnings'].append(
                    'Unable to generate {0}: {1}'.format(name, err))
        except Exception as err:
            result['warnings'].append(
                'Unable to write output files: {0}'.format(err))
    return result
