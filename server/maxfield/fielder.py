#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - fielder.py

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

import itertools
import numpy as np
from scipy.spatial import ConvexHull
from .field import (Field, DeadendError, _interior_portals,
                    _deep_chain_plan)

# Number of attempts to complete a field in the event of a deadend
_N_FIELD_ATTEMPTS = 100


def find_chain_triple(portals_gno, need, max_candidates=10, samples=400):
    """
    Search for a starting triangle that supports a guaranteed chain of
    ``need`` nested splits (i.e. ``need + 1`` layers overall).

    Candidates are all triples of convex-hull portals (when the hull is
    small) plus random triples, ranked by the number of interior
    portals. The most promising candidates are then checked with the
    exact chain planner used by the fielding engine, so a returned
    triangle is guaranteed to be usable.

    Inputs:
      portals_gno :: (N,2) array of scalars
        The gnomonic projection coordinates of N portals
      need :: integer
        Number of further nesting levels to guarantee

    Returns: triple or None
      triple :: 3-length list of integers (portal indices), or None
                when no triangle can support the requested chain.
    """
    n = len(portals_gno)
    if need <= 0 or n < need + 1:
        return None
    try:
        hull = [int(i) for i in ConvexHull(portals_gno).vertices]
    except Exception:
        hull = list(range(min(n, 8)))
    if len(hull) < 3:
        return None
    pool = list(range(n))
    cands = set()
    # The starting triangle must itself be a perimeter triangle: the
    # fielding engine seeds the outermost fields from hull portals, so a
    # chain triangle that is not on the hull cannot be used as a root.
    if len(hull) <= 9:
        for triple in itertools.combinations(hull, 3):
            cands.add(tuple(sorted(int(i) for i in triple)))
    rng = np.random.default_rng(20240602)
    for _ in range(samples):
        cands.add(tuple(sorted(int(i) for i in
                               rng.choice(hull, 3, replace=False))))
    scored = []
    for triple in cands:
        contents = _interior_portals(portals_gno, list(triple), pool)
        scored.append((len(contents), triple, contents))
    scored.sort(key=lambda item: -item[0])
    for count, triple, contents in scored[:max_candidates]:
        if count < need:
            break
        plan = _deep_chain_plan(portals_gno, list(triple), contents,
                                need, [700])
        if plan is not None:
            return list(triple)
    return None

class Fielder:
    """
    The Fielder object handles the field generation for a plan.
    """
    def __init__(self, graph, portals_gno, strategy='maximize',
                 max_depth=None, start_triple=None, pinned_start=False,
                 zone_of=None):
        """
        Create a new Fielder object.

        Inputs:
          graph :: networkx.DiGraph object
            The graph we are fielding
          portals_gno :: (N,2) array of scalars
            The gnomonic projection coordinates of N portals
          strategy :: string
            Splitter selection strategy for the multi-layer modes
            ("maximize", "single", "dual", "triple", "perfect").
          max_depth :: integer or None
            Maximum field nesting depth for the multi-layer modes.
          zone_of :: dict or None
            Optional soft zone constraint mapping portal index -> zone
            id. Triangles whose vertices share a zone are preferred,
            but cross-zone fields/links are still allowed.

        Returns: fielder
          fielder :: fielder.Fielder object
            A new Fielder object.
        """
        self.graph = graph
        self.portals_gno = portals_gno
        self.strategy = strategy
        self.max_depth = max_depth
        self.start_triple = start_triple
        self.pinned_start = bool(pinned_start)
        self.zone_of = dict(zone_of) if zone_of else {}
        #
        # Expose coordinates to the link builder so it can reject links
        # that would cross an existing link (Inress forbids crossings).
        #
        self.graph.graph['_portals_gno'] = np.asarray(portals_gno)

    def _zone(self, gno):
        """Return the soft zone id of a portal (-1 = no zone)."""
        return int(self.zone_of.get(int(gno), -1))

    def _zone_score(self, triple):
        """Number of vertex pairs of ``triple`` sharing a known zone."""
        score = 0
        for a, b in itertools.combinations(triple, 2):
            zone = self._zone(a)
            if zone >= 0 and zone == self._zone(b):
                score += 1
        return score

    def _spread_triple(self, perim_portals):
        """
        Pick the "spread" perimeter triangle: a farthest pair of perimeter
        portals plus the perimeter portal farthest from their connecting
        line. This yields the largest starting triangle, which is what the
        guaranteed multi-layer chains need.

        Inputs:
          perim_portals :: M-length array of scalars
            The indices of M portals along the convex hull

        Returns: triple or None
          triple :: 3-length list of integers, or None if M < 3
        """
        m = len(perim_portals)
        if m < 3:
            return None
        pts = self.portals_gno[perim_portals]
        #
        # Farthest pair.
        #
        best_pair, best_dist = (0, 1), -1.0
        for a in range(m):
            for b in range(a + 1, m):
                d = float(np.hypot(*(pts[a] - pts[b])))
                if d > best_dist:
                    best_pair, best_dist = (a, b), d
        a, b = best_pair
        #
        # Perimeter portal farthest from line a-b.
        #
        line = pts[b] - pts[a]
        norm = np.hypot(*line)
        if norm == 0:
            return [perim_portals[a], perim_portals[b],
                    perim_portals[(a + 1) % m]]
        best_c, best_area = None, -1.0
        for c in range(m):
            if c in (a, b):
                continue
            rel = pts[c] - pts[a]
            area = abs(line[0]*rel[1] - line[1]*rel[0]) / norm
            if area > best_area:
                best_c, best_area = c, area
        if best_c is None:
            return None
        return [perim_portals[a], perim_portals[b], perim_portals[best_c]]

    def reset(self, num_links, num_firstgen):
        """
        In the event that we reach a DeadendError whilst fielding,
        this function will return the graph state to its previous
        state.

        Inputs:
          num_links :: integer
            The number of links in the previous graph state
          num_firstgen :: integer
            The number of first generation fields in the previous
            graph state

        Returns: Nothing
        """
        # remove links
        for link in self.graph.link_order[num_links:]:
            self.graph.remove_edge(link[0], link[1])
        # update link order
        self.graph.link_order = \
            self.graph.link_order[:num_links]
        # update firsgen_fields
        self.graph.firstgen_fields = \
            self.graph.firstgen_fields[:num_firstgen]

    def make_fields(self, perim_portals, first=True):
        """
        Recursively generate fields to fill the graph. Do so by
        starting with a random perimeter portal and its neighbors as
        the vertices of the initial field. Build fields within that
        initial field until all interior portals are used. Then, move
        on to neighboring portals and recursively call this function.

        Inputs:
          perim_portals :: M-length array of scalars
            The indices of M portals along the convex hull
          first :: boolean
            True on the outermost call. A user-specified starting
            triangle (``start_triple``) is only consumed here; the
            recursion must not rebuild that same pinned triangle.

        Returns: success
          success :: boolean
            True if fielding converged
        """
        #
        # Check if we've reached the end of recursion
        #
        num_perim = len(perim_portals)
        if num_perim < 3:
            return True
        #
        # Get initial number of links and fields in graph in case we
        # need to reset. These attributes may not exist if we've
        # just started
        #
        try:
            num_links = len(self.graph.link_order)
        except AttributeError:
            num_links = 0
            self.graph.link_order = []
        try:
            num_firstgen = len(self.graph.firstgen_fields)
        except AttributeError:
            num_firstgen = 0
            self.graph.firstgen_fields = []
        #
        # Loop over candidate starting triangles. For the "perfect
        # x-layer" mode, try the "spread" triangle (the three perimeter
        # portals with the largest enclosed area / the most interior
        # portals) first, because a guaranteed nested chain needs a
        # starting triangle that contains enough interior portals.
        #
        # All portal indices, used by candidate-triangle scoring.
        pool = list(range(len(self.portals_gno)))
        if self.strategy == 'perfect':
            triples = []
            seeds = {}
            if self.start_triple and first:
                triples.append(list(self.start_triple))
                seeds[tuple(int(v) for v in self.start_triple)] = \
                    int(self.start_triple[0])
            #
            # With pinned_start the user explicitly chose the vertices:
            # try only that triangle and let the layer ladder downgrade
            # the depth when it is geometrically impossible.
            #
            if not (self.pinned_start and first):
                spread = self._spread_triple(perim_portals)
                if spread is not None:
                    triples.append(spread)
                    seeds[tuple(int(v) for v in spread)] = int(spread[0])
                for i in range(num_perim):
                    triple = [perim_portals[i], perim_portals[i-1],
                              perim_portals[(i+1) % num_perim]]
                    if not any(set(triple) == set(t) for t in triples):
                        triples.append(triple)
                        seeds[tuple(int(v) for v in triple)] = \
                            int(perim_portals[i])
                triples[1:] = sorted(
                    triples[1:],
                    key=lambda t: (-self._zone_score(t),
                                   -len(_interior_portals(
                                       self.portals_gno, t, pool))))
        else:
            triples = []
            seeds = {}
            if self.pinned_start and self.start_triple and first:
                triples.append(list(self.start_triple))
                seeds[tuple(int(v) for v in self.start_triple)] = \
                    int(self.start_triple[0])
            else:
                for i in np.random.permutation(range(num_perim)):
                    triple = [perim_portals[i], perim_portals[i-1],
                              perim_portals[(i+1) % num_perim]]
                    triples.append(triple)
                    seeds[tuple(int(v) for v in triple)] = \
                        int(perim_portals[i])
                # Soft zone preference: try the most zone-coherent
                # perimeter triangles first, then the ones that contain
                # the most portals (they tend to succeed on the first
                # build attempt, which keeps the search from exploding).
                triples.sort(
                    key=lambda t: (-self._zone_score(t),
                                   -len(_interior_portals(
                                       self.portals_gno, t, pool))))
        for triple in triples:
            #
            # Build initial field from the candidate portals
            #
            vertices = np.random.permutation(triple)
            fld = Field(vertices, exterior=True,
                        force_chain=(self.strategy == 'perfect'),
                        zone_of=self.zone_of)
            #
            # Try to build fields within this field
            #
            for _ in range(_N_FIELD_ATTEMPTS):
                try:
                    fld.build_links(
                        self.graph, self.portals_gno,
                        strategy=self.strategy,
                        max_depth=self.max_depth)
                    fld.build_final_links(
                        self.graph, self.portals_gno)
                    break
                except DeadendError:
                    self.reset(num_links, num_firstgen)
            else:
                # build did not succeed, move on to next permutation
                continue
            #
            # Build succeeded, so now let's move on to neighboring
            # perimeter portals.  Exclude exactly the portal that seeded
            # this starting triangle (original Maxfield semantics).
            #
            key = tuple(int(v) for v in triple)
            seed = seeds.get(key)
            if seed is None:
                perim_vertices = [int(v) for v in fld.vertices
                                  if bool(np.any(perim_portals == v))]
                if not perim_vertices:
                    self.reset(num_links, num_firstgen)
                    continue
                seed = perim_vertices[0]
            seed_hit = np.where(perim_portals == seed)[0]
            if len(seed_hit) == 0:
                # The specified starting vertex is not on the perimeter
                # (e.g. a user-picked interior portal): fall back to one
                # of this field's perimeter vertices so the ring of
                # neighbouring fields can still be built.
                perim_vertices = [int(v) for v in fld.vertices
                                  if bool(np.any(perim_portals == v))]
                if not perim_vertices:
                    self.reset(num_links, num_firstgen)
                    continue
                seed = perim_vertices[0]
                seed_hit = np.where(perim_portals == seed)[0]
            i = int(seed_hit[0])
            new_perim_portals = \
                perim_portals[perim_portals != perim_portals[i]]
            if not self.make_fields(new_perim_portals, first=False):
                self.reset(num_links, num_firstgen)
                # move on to next permutation
                continue
            #
            # This field and the neighbors succeeded
            #
            self.graph.firstgen_fields.append(fld)
            return True
        #
        # There was no solution
        #
        return False
