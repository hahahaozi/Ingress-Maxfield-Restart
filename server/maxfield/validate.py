#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - validate.py

Validation helpers for generated plans.

Two real Ingress rules are checked here:

1. Since 2024-01-18 a link whose origin portal is already *under a
   field* may be no longer than 2000 m (the rule used to be 500 m
   between 2022-04 and 2024-01, and before that no such links were
   allowed at all).  The limit can be passed as ``under_field_limit``
   (0 or None disables the check).
2. Links must not cross each other.

Both checks are post-processing only: they never modify the plan.
"""

import numpy as np


def _point_in_triangle(point, tri, eps=0.0):
    """
    Strict point-in-triangle test (points on an edge/vertex are NOT
    inside), using the same barycentric formulation as
    ``field.Field.get_contents``.

    Inputs:
      point :: (2,) array of scalars
      tri :: (3, 2) array of scalars
      eps :: float
        Points closer than this to an edge are treated as outside.

    Returns: inside :: boolean
    """
    v0, v1, v2 = tri
    area = 0.5 * (-v1[1] * v2[0] + v0[1] * (-v1[0] + v2[0]) +
                  v0[0] * (v1[1] - v2[1]) + v1[0] * v2[1])
    if area == 0:
        return False
    sign = 1.0 if area > 0 else -1.0
    s_parts = (v0[1] * v2[0] - v0[0] * v2[1],
               v2[1] - v0[1],
               v0[0] - v2[0])
    t_parts = (v0[0] * v1[1] - v0[1] * v1[0],
               v0[1] - v1[1],
               v1[0] - v0[0])
    sbary = sign * (s_parts[0] + s_parts[1] * point[0] +
                    s_parts[2] * point[1])
    tbary = sign * (t_parts[0] + t_parts[1] * point[0] +
                    t_parts[2] * point[1])
    # Barycentric values are proportional to triangle area.  A tiny relative
    # tolerance avoids floating-point round-off classifying a portal exactly
    # on an edge/vertex as strictly inside a field.
    tol = max(float(eps), 1e-12 * abs(area))
    return (sbary > tol and tbary > tol and
            sbary + tbary < 2.0 * abs(area) - tol)


def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - \
        (b[1] - a[1]) * (c[0] - a[0])


def _segments_cross(a, b, c, d, eps=1e-9):
    """True if segments ab and cd cross in their interiors."""
    o1 = _orient(a, b, c)
    o2 = _orient(a, b, d)
    o3 = _orient(c, d, a)
    o4 = _orient(c, d, b)
    return (o1 * o2 < -eps) and (o3 * o4 < -eps)


def collect_fields(graph):
    """
    Return all fields of a completed graph, sorted by the order of the
    link that completes them.

    Returns: fields :: list of dicts with keys
      vertices :: list of 3 portal indices
      order :: int, order of the completing link
      link :: (origin, destination) tuple of the completing link
    """
    fields = []
    links = sorted(graph.edges,
                   key=lambda edge: graph.edges[edge]['order'])
    for link in links:
        if graph.edges[link].get('existing'):
            continue
        for fld in graph.edges[link]['fields']:
            fields.append({'vertices': [int(i) for i in fld],
                           'order': int(graph.edges[link]['order']),
                           'link': link})
    return fields


def has_under_field_violation(graph, portals_gno, portals_dists,
                              under_field_limit):
    """Fast check: is any link (origin under a prior field) too long?

    Links that are not under a field (for example the outer convex-hull
    boundary) are explicitly ignored.  Returns the first violating link
    as ``(origin, destination, length)`` or ``None``.
    """
    if not under_field_limit or under_field_limit <= 0:
        return None
    limit = float(under_field_limit)
    links = sorted(graph.edges,
                   key=lambda edge: graph.edges[edge]['order'])
    completed = []
    for link in links:
        edge = graph.edges[link]
        is_existing = bool(edge.get('existing'))
        origin, dest = int(link[0]), int(link[1])
        length = int(portals_dists[origin, dest])
        if not is_existing and length > limit + 1e-6:
            point = portals_gno[origin]
            for verts in completed:
                if _point_in_triangle(point, portals_gno[list(verts)]):
                    return (origin, dest, length)
        for fld in edge.get('fields', []):
            completed.append(tuple(sorted(int(i) for i in fld)))
    return None


def validate_plan(graph, portals_gno, portals_dists,
                  under_field_limit=2000.0):
    """
    Check a completed plan against the under-field link-length rule and
    the link-crossing rule.

    Inputs:
      graph :: networkx.DiGraph
        Completed plan graph (edges carry 'order' and 'fields').
      portals_gno :: (N, 2) array
        Gnomonic projection of the portals.
      portals_dists :: (N, N) integer array
        Spherical distances in meters.
      under_field_limit :: float or None
        Maximum link length (meters) from a portal that is under a
        field. 0 or None disables the check.

    Returns: report
      report :: dict with keys
        under_field_limit :: float or None
        links :: list (ordered) of dicts
          order, origin, destination, length, under_field (bool),
          covered_by (field index or None), violation (bool)
        violations :: list of dicts (subset of links with violation)
        crossings :: list of dicts with 'a' and 'b' order numbers
        fields :: list of dicts as returned by collect_fields()
    """
    fields = collect_fields(graph)
    links = sorted(graph.edges,
                   key=lambda edge: graph.edges[edge]['order'])
    #
    # Annotate each link with whether its origin is under a field at
    # the moment the link is thrown, and by which field.
    #
    link_info = []
    completed = []  # list of (field index, vertices list)
    field_index = {tuple(sorted(f['vertices'])): i
                   for i, f in enumerate(fields)}
    for link in links:
        if graph.edges[link].get('existing'):
            continue
        order = int(graph.edges[link]['order'])
        origin = int(link[0])
        dest = int(link[1])
        length = int(portals_dists[origin, dest])
        covering = None
        if under_field_limit and under_field_limit > 0:
            point = portals_gno[origin]
            for fid, verts in completed:
                inside = _point_in_triangle(point, portals_gno[verts])
                if inside:
                    covering = fid
                    break
        violation = bool(covering is not None and
                         under_field_limit and
                         under_field_limit > 0 and
                         length > under_field_limit)
        link_info.append({
            'order': order,
            'origin': origin,
            'destination': dest,
            'length': length,
            'under_field': covering is not None,
            'covered_by': covering,
            'violation': violation})
        #
        # Add fields completed by this link, now that the link has
        # been thrown.
        #
        for fld in graph.edges[link]['fields']:
            verts = sorted(int(i) for i in fld)
            fid = field_index.get(tuple(verts))
            if fid is None:
                raise ValueError(
                    "Internal error: field {0} completed by link {1} "
                    "was not collected.".format(verts, order))
            completed.append((fid, verts))
    #
    # Link crossing check (proper crossings only; links sharing a
    # portal are ignored).
    #
    crossings = []
    for i, link_a in enumerate(links):
        existing_a = bool(graph.edges[link_a].get('existing'))
        order_a = int(graph.edges[link_a]['order'])
        a1 = portals_gno[link_a[0]]
        a2 = portals_gno[link_a[1]]
        for link_b in links[i + 1:]:
            if existing_a and graph.edges[link_b].get('existing'):
                continue
            if set(link_a) & set(link_b):
                continue
            if _segments_cross(a1, a2,
                               portals_gno[link_b[0]],
                               portals_gno[link_b[1]]):
                crossings.append({
                    'a': order_a,
                    'b': int(graph.edges[link_b]['order'])})
    violations = [info for info in link_info if info['violation']]
    return {
        'under_field_limit': under_field_limit,
        'links': link_info,
        'violations': violations,
        'crossings': crossings,
        'fields': fields}
