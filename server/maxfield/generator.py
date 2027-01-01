#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - generator.py

GNU Public License
http://www.gnu.org/licenses/
Copyright(C) 2020 by
Trey Wenger; tvwenger@gmail.com

Maxfield is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

Maxfield is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with Maxfield.  If not, see <http://www.gnu.org/licenses/>.

Original concept by jpeterbaker
January 2020 - A complete re-write of original Ingress Maxfield.
"""

import copy
import numpy as np
from .fielder import Fielder
from .sector import SectorFielder
from .reorder import reorder_links_origin
from .reorder import reorder_links_depends
from .reorder import get_path_length
from .orient import orient_links

# Timeout link reordering after this many iterations
_N_REORDER_ATTEMPTS = 100

# AP gained for various actions
_AP_PER_PORTAL = 1750 # assuming capture and full resonator deployment
_AP_PER_LINK = 313
_AP_PER_FIELD = 1250


def _sbul_total(graph):
    """Total SBUL required for the graph's current outgoing degrees."""
    return sum(
        min(4, max(0, (int(graph.out_degree(i)) - 8 + 7) // 8))
        for i in graph.nodes)


def _orient(a, b, c):
    """Signed area of the triangle (a, b, c)."""
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_cross(a, b, c, d, eps=1e-15):
    """True if segments a-b and c-d cross at interior points."""
    o1 = _orient(a, b, c)
    o2 = _orient(a, b, d)
    o3 = _orient(c, d, a)
    o4 = _orient(c, d, b)
    return (o1 * o2 < -eps) and (o3 * o4 < -eps)


def _count_crossings(graph, portals_gno):
    """
    Count pairs of links in ``graph`` that cross at interior points.

    Ingress forbids crossing links.  ``graph`` must already contain
    all links of a complete plan.
    """
    coords = np.asarray(portals_gno)
    # Existing links may already cross each other in the user's data; only
    # crossings involving a newly planned link make the plan invalid.
    links = [(int(u), int(v), bool(data.get('existing')))
             for u, v, data in graph.edges(data=True)]
    n = len(links)
    if n < 2:
        return 0, 0
    # Precompute bounding boxes and sweep by minimum x.  A pair can only
    # cross if their x/y boxes overlap, which removes most of the O(E^2)
    # checks for large plans (700 portals => 2000+ links).
    items = []
    for a, b, existing in links:
        pa = coords[a]
        pb = coords[b]
        x1 = pa[0] if pa[0] < pb[0] else pb[0]
        x2 = pb[0] if pa[0] < pb[0] else pa[0]
        y1 = pa[1] if pa[1] < pb[1] else pb[1]
        y2 = pb[1] if pa[1] < pb[1] else pa[1]
        items.append((x1, x2, y1, y2, a, b, existing))
    items.sort(key=lambda item: item[0])
    crossings = 0
    existing_crossings = 0
    for i in range(n):
        x1, x2, y1, y2, a, b, ea = items[i]
        pa = coords[a]
        pb = coords[b]
        for j in range(i + 1, n):
            ox1, ox2, oy1, oy2, c, d, eb = items[j]
            if ox1 >= x2:
                break
            if oy1 >= y2 or oy2 <= y1:
                continue
            if ea and eb:
                continue
            if a == c or a == d or b == c or b == d:
                continue
            # Inline the orientation test: this loop runs over every
            # nearby link pair and Python function-call overhead dominates.
            pc = coords[c]
            pd = coords[d]
            abx = pb[0] - pa[0]
            aby = pb[1] - pa[1]
            o1 = abx * (pc[1] - pa[1]) - aby * (pc[0] - pa[0])
            o2 = abx * (pd[1] - pa[1]) - aby * (pd[0] - pa[0])
            if o1 * o2 >= -1e-15:
                continue
            cdx = pd[0] - pc[0]
            cdy = pd[1] - pc[1]
            o3 = cdx * (pa[1] - pc[1]) - cdy * (pa[0] - pc[0])
            o4 = cdx * (pb[1] - pc[1]) - cdy * (pb[0] - pc[0])
            if o3 * o4 < -1e-15:
                crossings += 1
                if ea or eb:
                    existing_crossings += 1
    return crossings, existing_crossings


def _zone_by_portal(plan):
    """
    Map portal gno -> soft zone id from ``plan.zone_of``.

    ``zone_of`` is aligned with ``plan.portals`` (and therefore with
    ``plan.portals_gno``); an empty list means "no zone constraint".
    """
    zones = getattr(plan, 'zone_of', None) or []
    if not zones or len(zones) != len(plan.portals_gno):
        return {}
    return {i: int(zone) for i, zone in enumerate(zones)
            if int(zone) >= 0}


def reset(graph):
    """
    After re-ordering links in the plan, we must reset the
    link field assignments and dependencies.

    Inputs:
      graph :: networkx.DiGraph object
        The graph we are resetting

    Returns: Nothing
    """
    for link in graph.edges:
        if graph.edges[link].get('existing'):
            continue
        graph.edges[link]['depends'] = []
        graph.edges[link]['fields'] = []
    for fld in graph.firstgen_fields:
        fld.assign_fields_to_links(graph)

class Generator:
    """
    The Generator object handles the field generation for a plan.
    """
    def __init__(self, plan):
        """
        Create a new Generator object.

        Inputs:
          plan :: plan.Plan object
            The plan for which we are creating fields.

        Returns: generator
          generator :: generator.Generator object
            A new Generator object.
        """
        self.plan = plan

    def generate(self, num):
        """
        Generate a fielding plan for this graph and re-order links
        to optimize single-agent walking distance. Several attributes
        are added to the returned graph.

        N.B. Ideally we would like to re-order links in this plan to
        minimize the total plan time. Unfortunately, that requires
        determining agent assignments, which is slow. Instead, we
        re-order links to minimize the total walking distance assuming
        1 agent, which should be okay.

        Inputs:
          num :: integer
            The index of this Generator object, which is typically
            called via multiprocessing.Pool. Unused.

        Returns: graph
          graph :: nextworkx graph object
            A copy of self.plan.graph, now completed.
        """
        #
        # Copy the original graph for completion
        #
        graph = copy.deepcopy(self.plan.graph)
        existing_edges = {
            (min(int(u), int(v)), max(int(u), int(v)))
            for u, v, data in graph.edges(data=True)
            if data.get('existing')
        }
        #
        # Initialize fielder
        #
        strategy = getattr(self.plan, 'field_strategy', 'maximize')
        if strategy == 'sector':
            fielder = SectorFielder(
                graph, self.plan.portals_gno,
                max_depth=getattr(self.plan, 'field_max_depth', None),
                start_triple=getattr(self.plan, 'field_start', None),
                pinned_start=getattr(self.plan, 'pinned_start', False),
                zone_of=_zone_by_portal(self.plan),
                existing_edges=existing_edges)
        else:
            fielder = Fielder(
                graph, self.plan.portals_gno,
                strategy=strategy,
                max_depth=getattr(self.plan, 'field_max_depth', None),
                start_triple=getattr(self.plan, 'field_start', None),
                pinned_start=getattr(self.plan, 'pinned_start', False),
                zone_of=_zone_by_portal(self.plan),
                existing_edges=existing_edges)
        #
        # Attempt to generate fields to fill the graph
        #
        if not fielder.make_fields(self.plan.perim_portals):
            #
            # No valid solution.
            #
            graph.ap = -1
            graph.length = np.inf
            graph.max_keys = np.inf
            graph.graph['_reject'] = 'no-solution'
            return graph
        #
        # Reject plans that would require crossing links.  Ingress
        # forbids link crossings, and the classical Maxfield
        # decomposition is not guaranteed to be planar for heavily
        # nested plans (long "jet" links across sibling fields can
        # cross deeper links).  Discarding such plans lets the
        # optimizer keep searching for a planar one.
        #
        crossings, existing_crossings = _count_crossings(
            graph, self.plan.portals_gno)
        if crossings > 0:
            graph.ap = -1
            graph.length = np.inf
            graph.max_keys = np.inf
            graph.graph['_reject'] = (
                'crossing_existing' if existing_crossings else 'crossing')
            return graph
        #
        # Assign fields and link dependencies to all links in graph
        #
        for fld in graph.firstgen_fields:
            fld.assign_fields_to_links(graph)
        #
        # Re-arrange links to minimize build time by grouping links with
        # common origins.
        #
        reorder_links_origin(graph)
        #
        # Re-ordering may have altered fields and dependencies, so
        # reset and re-determine
        #
        reset(graph)
        #
        # Re-arrange links to minimize build time by moving blocks
        # of links around. Do so until there is no further
        # improvement or we timeout.
        #
        num_tries = 0
        while (reorder_links_depends(graph, self.plan.portals_dists,
                                     zone_of=self.plan.zone_of,
                                     zone_strict=self.plan.zone_strict)
               and num_tries < _N_REORDER_ATTEMPTS):
            #
            # Re-ordering may have altered fields and dependencies, so
            # reset and re-determine
            #
            reset(graph)
            num_tries += 1
        #
        # Choose final link directions.  Field construction fixes an
        # arbitrary orientation, but Ingress links can be thrown from
        # either endpoint.  Orient to respect the outgoing 40-link cap,
        # the SBUL budget, the under-field length rule, and to prefer
        # main vertices as destinations; remaining route/key choices
        # are soft objective tie-breakers.
        #
        strategy = getattr(self.plan, 'field_strategy', 'maximize')
        start_vertices = getattr(fielder, 'start_vertices', None)
        main_vertices = list(getattr(self.plan, 'main_vertices', None) or [])
        if not main_vertices and start_vertices:
            if strategy == 'single':
                main_vertices = [start_vertices[0]]
            elif strategy == 'sector':
                main_vertices = [start_vertices[0]]
            elif strategy == 'dual':
                main_vertices = [start_vertices[1], start_vertices[2]]
            elif strategy == 'triple':
                main_vertices = list(start_vertices)
        ok, reason = orient_links(
            graph, self.plan.portals_gno, self.plan.portals_dists,
            under_field_limit=getattr(self.plan, 'under_field_limit', None),
            max_sbul=getattr(self.plan, 'max_sbul', None),
            main_vertices=main_vertices,
            key_count=[int(p.get('keys', 0)) for p in self.plan.portals],
            zone_of=getattr(self.plan, 'zone_of', None),
            zone_strict=getattr(self.plan, 'zone_strict', None),
            avoid_under_field=(strategy == 'sector'))
        if not ok:
            graph.ap = -1
            graph.length = np.inf
            graph.max_keys = np.inf
            graph.graph['_reject'] = reason
            return graph
        #
        # Link directions changed: reassign fields and dependencies.
        #
        reset(graph)
        #
        # Determine the maximum number of keys needed for any portal
        #
        destination_portals = [link[1] for link in graph.edges
                               if not graph.edges[link].get('existing')]
        if destination_portals:
            dest_counts = np.bincount(
                destination_portals, minlength=len(self.plan.portals))
            keys = np.asarray([p['keys'] for p in self.plan.portals],
                              dtype=int)
            graph.max_keys = int(max(0, int(np.max(dest_counts - keys))))
        else:
            graph.max_keys = 0
        #
        # Enforce the under-field link length rule: a link whose origin
        # portal is already under a field when thrown may not be longer
        # than the limit.  Links outside any field (including outer
        # convex-hull links) are not restricted.
        #
        under_limit = getattr(self.plan, 'under_field_limit', None)
        if under_limit:
            from .validate import has_under_field_violation
            if has_under_field_violation(
                    graph, self.plan.portals_gno, self.plan.portals_dists,
                    under_limit) is not None:
                graph.ap = -1
                graph.length = np.inf
                graph.max_keys = np.inf
                graph.graph['_reject'] = 'under_field_too_long'
                return graph
        #
        # Re-ordering can change the final direction of links, so enforce
        # the usable-SBUL budget against the final outgoing degrees too.
        #
        max_sbul = getattr(self.plan, 'max_sbul', None)
        if max_sbul is not None and _sbul_total(graph) > max_sbul:
            graph.ap = -1
            graph.length = np.inf
            graph.max_keys = np.inf
            graph.graph['_reject'] = 'sbul_limit'
            return graph
        #
        # Save link and field numbers to graph
        #
        graph.num_links = sum(1 for link in graph.edges
                              if not graph.edges[link].get('existing'))
        graph.num_fields = np.sum([len(graph.edges[link]['fields'])
                                   for link in graph.edges
                                   if not graph.edges[link].get('existing')])
        #
        # Get final walking length if this plan for one agent
        #
        graph.length = get_path_length(graph, self.plan.portals_dists)
        #
        # Save attributes to graph and return
        #
        graph.ap_portals = _AP_PER_PORTAL * len(self.plan.portals_gno)
        graph.ap_links = _AP_PER_LINK * graph.num_links
        graph.ap_fields = _AP_PER_FIELD * graph.num_fields
        graph.ap = graph.ap_portals + graph.ap_links + graph.ap_fields
        return graph
