#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - orient.py

Direction optimisation for generated links.

Ingress links are drawn from an origin portal to a destination portal.
The field-generation code builds links in one particular direction, but
the same geometric link may be reversed when the plan is deployed.  This
module chooses the final directions subject to:

* existing links keep their fixed direction;
* at most 40 outgoing links per portal;
* the usable SBUL budget (first 8 outgoing links are free, then one SBUL
  per additional 8 links, at most 4 SBUL / 40 links per portal);
* the under-field 2 km rule (the direction of a reversing link must not
  be an origin that is already under a field when the link is thrown);
* main vertices are preferred as destinations, not origins;
* route length and key demand are used as soft tie-breakers.
"""

import heapq

import numpy as np
from ortools.graph.python import max_flow as _max_flow
from ortools.graph.python import min_cost_flow as _min_cost_flow

from .validate import _point_in_triangle

MAX_OUTGOING = 40

_MAIN_ORIGIN_COST = 100000

# Soft-objective weights (in "metres of walking").  The hard constraints
# (outgoing cap, SBUL budget, under-field limit) are enforced exactly by
# the flow / local search.  Main vertices are strongly preferred as
# destinations; local search may use an origin-main link only when it
# saves at least this much walking distance (or reduces key demand).
_W_MAIN = 2000.0
_W_KEY = 2500.0
_W_KEY_SQ = 200.0
_W_SBUL = 1000.0


def sbul_used(out_degree):
    """SBUL needed by one portal for the given total outgoing degree."""
    return min(4, max(0, (int(out_degree) - 8 + 7) // 8))


def _free_new_capacity(existing_out):
    """Extra outgoing links possible without buying another SBUL."""
    if existing_out >= MAX_OUTGOING:
        return 0
    boundary = min(MAX_OUTGOING, 8 + 8 * sbul_used(existing_out))
    return max(0, boundary - existing_out)


def _first_cover_orders(graph, ordered_links, portals_gno, limit,
                        all_links=False):
    """Earliest link order at which each portal is strictly under a field.

    Only portals that are endpoints of a link longer than ``limit`` need
    to be known, which keeps this cheap even for large plans.
    """
    long_links = []
    wanted = set()
    for link in ordered_links:
        u, v = int(link[0]), int(link[1])
        # Distance is checked by the caller; use lengths stored by the
        # caller via a helper attribute on the edge if present.
        if all_links or graph.edges[link].get('_orient_long'):
            long_links.append(link)
            wanted.add(u)
            wanted.add(v)
    if not long_links:
        return {}, set()
    wanted_list = sorted(wanted)
    first_cover = {p: float('inf') for p in wanted_list}
    remaining = set(wanted_list)
    # Fields completed by pre-existing links are already standing before
    # any new link is thrown, so their interior portals are under a field.
    for link in sorted((l for l in graph.edges
                        if graph.edges[l].get('existing')),
                       key=lambda l: graph.edges[l].get('order', 0)):
        for fld in graph.edges[link].get('fields', []):
            if not remaining:
                break
            tri = portals_gno[[int(i) for i in fld]]
            xmin, xmax = tri[:, 0].min(), tri[:, 0].max()
            ymin, ymax = tri[:, 1].min(), tri[:, 1].max()
            for p in list(remaining):
                pt = portals_gno[p]
                if (xmin <= pt[0] <= xmax and ymin <= pt[1] <= ymax
                        and _point_in_triangle(pt, tri)):
                    first_cover[p] = -1
                    remaining.discard(p)
    for link in ordered_links:
        edge = graph.edges[link]
        order = int(edge['order'])
        for fld in edge.get('fields', []):
            if not remaining:
                break
            tri = portals_gno[[int(i) for i in fld]]
            xmin = tri[:, 0].min()
            xmax = tri[:, 0].max()
            ymin = tri[:, 1].min()
            ymax = tri[:, 1].max()
            for p in list(remaining):
                if first_cover[p] <= order:
                    remaining.discard(p)
                    continue
                pt = portals_gno[p]
                if not (xmin <= pt[0] <= xmax and ymin <= pt[1] <= ymax):
                    continue
                if _point_in_triangle(pt, tri):
                    first_cover[p] = order
                    remaining.discard(p)
    return first_cover, wanted


def _build_options(graph, ordered_links, portals_gno, portals_dists,
                   under_limit, all_links=False):
    """Allowed (origin, destination) pairs for each non-existing link."""
    limit = float(under_limit) if under_limit else 0.0
    if limit > 0 or all_links:
        for link in ordered_links:
            u, v = int(link[0]), int(link[1])
            graph.edges[link]['_orient_long'] = bool(
                all_links or int(portals_dists[u, v]) > limit + 1e-6)
        first_cover, wanted = _first_cover_orders(
            graph, ordered_links, portals_gno, limit,
            all_links=all_links)
    else:
        first_cover, wanted = {}, set()
        for link in ordered_links:
            graph.edges[link].pop('_orient_long', None)

    options = []
    for link in ordered_links:
        u, v = int(link[0]), int(link[1])
        edge = graph.edges[link]
        order = int(edge['order'])
        length = int(portals_dists[u, v])

        def allowed(portal):
            if (not all_links and
                    (not limit or length <= limit + 1e-6)):
                return True
            return first_cover.get(portal, float('inf')) >= order

        if edge.get('reversible'):
            opts = []
            if allowed(u):
                opts.append((u, v))
            if allowed(v):
                opts.append((v, u))
        else:
            opts = [(u, v)] if allowed(u) else []
        if not opts:
            graph.edges[link].pop('_orient_long', None)
            return None
        options.append(opts)
    for link in ordered_links:
        graph.edges[link].pop('_orient_long', None)
    return options


def _portal_capacity(existing_out, blocks):
    cap = _free_new_capacity(existing_out) + 8 * blocks
    return max(0, min(MAX_OUTGOING - existing_out, cap))


def _flow_nodes(num_portals, num_links):
    source = num_portals + num_links
    sink = source + 1
    return source, sink


def _run_max_flow(num_portals, options, capacities):
    """Return (flow, reachable_node_set) for the current capacities."""
    num_links = len(options)
    source, sink = _flow_nodes(num_portals, num_links)
    solver = _max_flow.SimpleMaxFlow()
    arcs = []
    # source -> link nodes
    for i in range(num_links):
        arc = solver.add_arc_with_capacity(source, num_portals + i, 1)
        arcs.append((source, num_portals + i, arc))
    # link nodes -> allowed origin portals
    for i, opts in enumerate(options):
        for origin, _dest in opts:
            arc = solver.add_arc_with_capacity(
                num_portals + i, origin, 1)
            arcs.append((num_portals + i, origin, arc))
    # portals -> sink, ordered by portal
    for p, cap in enumerate(capacities):
        if cap > 0:
            arc = solver.add_arc_with_capacity(p, sink, int(cap))
            arcs.append((p, sink, arc))
    solver.solve(source, sink)
    flow = int(solver.optimal_flow())
    if flow == num_links:
        return flow, set()
    # Residual reachability from source for min-cut detection.
    residual = {}
    for u, v, arc in arcs:
        f = int(solver.flow(arc))
        cap = int(solver.capacity(arc))
        if f < cap:
            residual.setdefault(u, []).append(v)
        if f > 0:
            residual.setdefault(v, []).append(u)
    seen = {source}
    stack = [source]
    while stack:
        u = stack.pop()
        for v in residual.get(u, ()):
            if v not in seen:
                seen.add(v)
                stack.append(v)
    return flow, seen


def _run_min_cost_flow(num_portals, options, capacities, main_vertices):
    num_links = len(options)
    source, sink = _flow_nodes(num_portals, num_links)
    solver = _min_cost_flow.SimpleMinCostFlow()
    option_arcs = []
    for i in range(num_links):
        solver.add_arc_with_capacity_and_unit_cost(
            source, num_portals + i, 1, 0)
    for i, opts in enumerate(options):
        for origin, dest in opts:
            cost = _MAIN_ORIGIN_COST if origin in main_vertices else 0
            arc = solver.add_arc_with_capacity_and_unit_cost(
                num_portals + i, origin, 1, cost)
            option_arcs.append((i, origin, dest, arc))
    for p, cap in enumerate(capacities):
        if cap > 0:
            solver.add_arc_with_capacity_and_unit_cost(
                p, sink, int(cap), 0)
    solver.set_node_supply(source, num_links)
    solver.set_node_supply(sink, -num_links)
    status = solver.solve()
    if status != solver.OPTIMAL:
        return None
    origins = [None] * num_links
    dests = [None] * num_links
    for i, origin, dest, arc in option_arcs:
        if solver.flow(arc):
            origins[i] = origin
            dests[i] = dest
    if any(o is None for o in origins):
        return None
    return origins, dests


def _orient_local_search(origins, dests, options, existing_out,
                         portals_dists, under_limit, max_sbul,
                         main_vertices, key_count, portals_gno,
                         ordered_links, cost=None):
    """Soft-objective flips: route length, key demand, main preference."""
    num_links = len(origins)
    if num_links == 0:
        return origins
    opts_by_index = []
    for i, link in enumerate(ordered_links):
        opts_by_index.append({o for o, _d in options[i]})
    out = [int(x) for x in existing_out]
    incoming = [0] * len(portals_gno)
    for i, origin in enumerate(origins):
        out[int(origin)] += 1
        incoming[int(dests[i])] += 1
    sbul_total = sum(sbul_used(x) for x in out)
    main_count = sum(1 for o in origins if int(o) in main_vertices)
    # Soft walking objective: optionally a zone-penalised distance matrix.
    if cost is None:
        cost = portals_dists
    walk = 0.0
    for i in range(num_links - 1):
        walk += float(cost[int(origins[i]), int(origins[i + 1])])
    keys = [int(k) for k in key_count]
    val = [int(incoming[i]) - keys[i] for i in range(len(keys))]
    def _sq(v):
        v = v if v > 0 else 0
        return v * v

    sq_total = sum(_sq(v) for v in val)
    heap = [(-v, i) for i, v in enumerate(val)]
    heapq.heapify(heap)

    def current_max_key():
        while heap and -heap[0][0] != val[heap[0][1]]:
            heapq.heappop(heap)
        return max(0, -heap[0][0]) if heap else 0

    max_keys = current_max_key()
    for _pass in range(3):
        changed = False
        for j in range(num_links):
            if len(options[j]) < 2:
                continue
            a = int(origins[j])
            d = int(dests[j])
            b = d  # the other endpoint
            if b not in opts_by_index[j]:
                continue
            if out[b] + 1 > MAX_OUTGOING:
                continue
            new_sbul = (sbul_total - sbul_used(out[a]) - sbul_used(out[b])
                        + sbul_used(out[a] - 1) + sbul_used(out[b] + 1))
            if max_sbul is not None and new_sbul > max_sbul:
                continue
            # Walking delta when origin changes a -> b at position j.
            old_walk = 0.0
            new_walk = 0.0
            if j > 0:
                prev = int(origins[j - 1])
                old_walk += float(cost[prev, a])
                new_walk += float(cost[prev, b])
            if j + 1 < num_links:
                nxt = int(origins[j + 1])
                old_walk += float(cost[a, nxt])
                new_walk += float(cost[b, nxt])
            walk_delta = new_walk - old_walk
            # incoming/destination changes: old dest d becomes origin,
            # old origin a becomes destination.
            old_d = val[d]
            old_a = val[a]
            val[d] -= 1
            val[a] += 1
            new_sq_total = (sq_total - _sq(old_d) - _sq(old_a)
                            + _sq(val[d]) + _sq(val[a]))
            heapq.heappush(heap, (-val[d], d))
            heapq.heappush(heap, (-val[a], a))
            new_max_keys = current_max_key()
            delta_main = (1 if b in main_vertices else 0) - (
                1 if a in main_vertices else 0)
            delta_obj = (
                _W_MAIN * delta_main + walk_delta +
                _W_KEY * (new_max_keys - max_keys) +
                _W_KEY_SQ * (new_sq_total - sq_total) +
                _W_SBUL * (new_sbul - sbul_total))
            if delta_obj < -1e-9:
                # accept
                origins[j] = b
                dests[j] = a
                out[a] -= 1
                out[b] += 1
                incoming[d] -= 1
                incoming[a] += 1
                sbul_total = new_sbul
                main_count += delta_main
                walk += walk_delta
                max_keys = new_max_keys
                sq_total = new_sq_total
                changed = True
            else:
                # revert
                val[d] += 1
                val[a] -= 1
                heapq.heappush(heap, (-val[d], d))
                heapq.heappush(heap, (-val[a], a))
                max_keys = current_max_key()
        if not changed:
            break
    return origins


def orient_links(graph, portals_gno, portals_dists, under_field_limit=None,
                 max_sbul=None, main_vertices=(), key_count=None,
                 zone_of=None, zone_strict=None, avoid_under_field=False):
    """Choose link directions in-place.

    Returns ``(True, None)`` on success or ``(False, reason)`` with
    ``reason`` in ``{'sbul_limit', 'under_field_too_long'}``.
    Existing links and non-reversible new links keep their direction.
    """
    new_links = [link for link in sorted(
        (l for l in graph.edges if not graph.edges[l].get('existing')),
        key=lambda l: graph.edges[l]['order'])]
    if not new_links:
        return True, None
    main_set = {int(v) for v in main_vertices}
    num_portals = len(portals_gno)
    num_links = len(new_links)
    existing_out = [0] * num_portals
    for u, v, data in graph.edges(data=True):
        if data.get('existing'):
            existing_out[int(u)] += 1
    base_sbul = sum(sbul_used(x) for x in existing_out)
    if max_sbul is not None and base_sbul > int(max_sbul):
        return False, 'sbul_limit'
    options = _build_options(
        graph, new_links, portals_gno, portals_dists, under_field_limit,
        all_links=avoid_under_field)
    if options is None:
        return False, 'under_field_too_long'

    blocks = [0] * num_portals
    capacities = [_portal_capacity(existing_out[i], 0)
                  for i in range(num_portals)]
    remaining = None if max_sbul is None else int(max_sbul) - base_sbul
    incident = [0] * num_portals
    for opts in options:
        for origin, _dest in opts:
            incident[origin] += 1
    while True:
        flow, reachable = _run_max_flow(num_portals, options, capacities)
        if flow == num_links:
            break
        if remaining is not None and remaining <= 0:
            return False, 'sbul_limit'
        candidates = []
        for p in reachable:
            if not (0 <= p < num_portals):
                continue
            if blocks[p] >= 4 - sbul_used(existing_out[p]):
                continue
            if existing_out[p] + capacities[p] >= MAX_OUTGOING:
                continue
            candidates.append(p)
        if not candidates:
            return False, ('sbul_limit' if max_sbul is not None
                           else 'no-solution')
        # Prefer non-main portals as origins, then portals incident to
        # many candidate links.
        candidates.sort(key=lambda p: (p in main_set, -incident[p], p))
        p = candidates[0]
        blocks[p] += 1
        capacities[p] = _portal_capacity(existing_out[p], blocks[p])
        if remaining is not None:
            remaining -= 1
    result = _run_min_cost_flow(
        num_portals, options, capacities, main_set)
    if result is None:
        return False, 'sbul_limit'
    origins, dests = result
    # Soft improvement (route / keys / main trade-off).
    if key_count is not None:
        from .reorder import _zone_cost_matrix
        cost = _zone_cost_matrix(
            portals_dists, zone_of or [], zone_strict or [])
        origins = _orient_local_search(
            origins, dests, options, existing_out, portals_dists,
            under_field_limit, max_sbul, main_set, key_count,
            portals_gno, new_links, cost=cost)
    # Apply directions in-place, preserving all edge attributes.
    current_link_order = getattr(graph, 'link_order', None)
    remap = {}
    for link, origin in zip(new_links, origins):
        u, v = int(link[0]), int(link[1])
        origin = int(origin)
        if origin == u:
            dest = v
        else:
            dest = u
        if (u, v) != (origin, dest):
            data = dict(graph.edges[u, v])
            graph.remove_edge(u, v)
            graph.add_edge(origin, dest, **data)
        remap[(u, v)] = (origin, dest)
    if current_link_order is not None:
        graph.link_order = [remap.get(tuple(link), link)
                            for link in current_link_order]
    return True, None
