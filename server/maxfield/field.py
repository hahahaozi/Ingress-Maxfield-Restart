#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - field.py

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

_OUTGOING_LIMIT = 8
_OUTGOING_LIMIT_SBUL = 24  # assume deployed with two SBULs


class DeadendError(Exception):
    """
    Exception in case of failure to converge
    """

    def __init__(self, message):
        super(DeadendError, self).__init__(message)
        self.explain = message


def can_add_outbound(graph, portal):
    """
    Check if a link can be added outbound from a portal.

    Inputs:
      graph :: networkx.DiGraph object
        The graph for this plan
      portal :: integer
        The index of the origin portal

    Returns: can_add
      can_add :: boolean
        True if we can add another outgoing link from portal
    """
    max_out = _OUTGOING_LIMIT
    if graph.nodes[portal]['sbul']:
        max_out = _OUTGOING_LIMIT_SBUL
    return graph.out_degree(portal) < max_out


def _orient(a, b, c):
    """Signed area of the triangle (a, b, c)."""
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def add_link(graph, portal1, portal2, reversible=False):
    """
    Add a link to the graph from portal1 to portal2, if possible.
    Otherwise, try things in this order:
    - Adding link from portal2 to portal1
    - Reducing number of links originating from portal1
    - Reducing number of links originating from portal2
    If all fail, return DeadendError

    Inputs:
      graph :: nextworkx graph object
        The graph for this plan
      portal1 :: integer
        The index of portal portal1
      portal2 :: integer
        The index of portal portal2
      reversible :: boolean
        If True, this link can be reversed.

    Returns: Nothing
    """
    #
    # Check that edge doesn't already exist
    #
    if (graph.has_edge(portal1, portal2) or
            graph.has_edge(portal2, portal1)):
        return
    #
    # Check that we haven't already reached the outgoing link limit
    #
    num_links = len(graph.link_order)
    if can_add_outbound(graph, portal1):
        #
        # Add the link from portal1 to portal2
        #
        graph.add_edge(portal1, portal2, order=num_links,
                       reversible=reversible,
                       fields=[], depends=[])
        graph.link_order.append((portal1, portal2))
        return
    #
    # If link is reversible and portal2 hasn't reached outgoing link
    # limit, add link from portal2 to portal1
    #
    if reversible and can_add_outbound(graph, portal2):
        graph.add_edge(portal2, portal1, order=num_links,
                       reversible=reversible,
                       fields=[], depends=[])
        graph.link_order.append((portal2, portal1))
        return
    #
    # Try reducing number of links from portal1, then add link
    # from portal1 to portal2
    #
    try:
        is_reversible, p1other = \
            zip(*[((graph.edges[portal1, link[1]]['reversible'] and
                    can_add_outbound(graph, link[1])), link[1])
                  for link in graph.edges(portal1)])
    except ValueError:
        # none are reversible
        is_reversible = []
    if np.sum(is_reversible) > 0:
        #
        # Reverse one from portal1
        #
        p1other = p1other[np.where(is_reversible)[0][0]]
        graph.add_edge(p1other, portal1, **graph.edges[portal1, p1other])
        graph.remove_edge(portal1, p1other)
        old_order_idx = graph.link_order.index((portal1, p1other))
        graph.link_order[old_order_idx] = (p1other, portal1)
        #
        # Add link from portal1 to portal2
        #
        graph.add_edge(portal1, portal2, order=num_links,
                       reversible=reversible,
                       fields=[], depends=[])
        graph.link_order.append((portal1, portal2))
        return
    #
    # If reversible, try reducing number of links from portal2,
    # then add link from portal2 to portal1
    #
    try:
        is_reversible, p2other = \
            zip(*[((graph.edges[portal2, link[1]]['reversible'] and
                    can_add_outbound(graph, link[1])), link[1])
                  for link in graph.edges(portal2)])
    except ValueError:
        # none are reversible
        is_reversible = []
    if reversible and np.sum(is_reversible) > 0:
        #
        # Reverse one from portal2
        #
        p2other = p2other[np.where(is_reversible)[0][0]]
        graph.add_edge(p2other, portal2, **graph.edges[portal2, p2other])
        graph.remove_edge(portal2, p2other)
        old_order_idx = graph.link_order.index((portal2, p2other))
        graph.link_order[old_order_idx] = (p2other, portal2)
        #
        # Add new one
        #
        graph.add_edge(portal2, portal1, order=num_links,
                       reversible=reversible,
                       fields=[], depends=[])
        graph.link_order.append((portal2, portal1))
        return
    #
    # No options
    #
    raise DeadendError("All portals have maximum outgoing links.")


def _inside_triangle(vertices_pts, point):
    """
    Strict point-in-triangle test using barycentric coordinates.

    Inputs:
      vertices_pts :: (3,2) array of scalars
        The three triangle vertices.
      point :: (2,) array of scalars
        The point to test.

    Returns: inside
      inside :: boolean
        True if point lies strictly inside the triangle.
    """
    v = vertices_pts
    area = 0.5*(-v[1, 1]*v[2, 0] + v[0, 1]*(-v[1, 0] + v[2, 0]) +
                v[0, 0]*(v[1, 1] - v[2, 1]) + v[1, 0]*v[2, 1])
    if area == 0:
        return False
    sign = 1 if area > 0 else -1
    s_parts = [v[0, 1]*v[2, 0] - v[0, 0]*v[2, 1],
               v[2, 1] - v[0, 1],
               v[0, 0] - v[2, 0]]
    t_parts = [v[0, 0]*v[1, 1] - v[0, 1]*v[1, 0],
               v[0, 1] - v[1, 1],
               v[1, 0] - v[0, 0]]
    sbary = sign*(s_parts[0] + s_parts[1]*point[0] +
                  s_parts[2]*point[1])
    tbary = sign*(t_parts[0] + t_parts[1]*point[0] +
                  t_parts[2]*point[1])
    return bool((sbary > 0) and (tbary > 0) and
                (sbary + tbary < 2.*area*sign))


def _interior_portals(portals_gno, vertices, pool):
    """
    Return the portals of ``pool`` strictly inside the triangle ``vertices``.
    """
    v_pts = portals_gno[vertices]
    return [i for i in pool
            if i not in vertices and
            _inside_triangle(v_pts, portals_gno[i])]


def _child_sets(portals_gno, vertices, splitter, contents):
    """
    Compute the interior portal sets of the three children produced by
    splitting ``vertices`` on ``splitter``.

    Returns: sets :: 3-length list of lists
      sets[0] is the exterior child opposite the anchor vertex,
      sets[1] and sets[2] are the children sharing the anchor vertex.
    """
    v = list(vertices)
    triples = [[splitter, v[1], v[2]],
               [v[0], v[1], splitter],
               [v[0], v[2], splitter]]
    pool = [i for i in contents if i != splitter]
    return [_interior_portals(portals_gno, t, pool) for t in triples]


_DEEP_CHAIN_CACHE = {}


def _remember_chain(key, plan):
    if len(_DEEP_CHAIN_CACHE) > 8192:
        _DEEP_CHAIN_CACHE.clear()
    _DEEP_CHAIN_CACHE[key] = plan


def _deep_chain_plan(portals_gno, vertices, contents, need, budget):
    """
    Search for a split of ``vertices`` such that the resulting tree has a
    nested chain reaching ``need`` further levels.

    The chain visits one child per level; each split consumes one interior
    portal, so a child that continues the chain must contain at least
    ``need - 1`` interior portals.

    Returns: plan or None
      plan :: dict with keys 'splitter' and 'child' (index 0..2 of the
              child that continues the chain)
      None :: no split can reach the required depth
    """
    if need <= 0:
        return {'splitter': None, 'child': None}
    if len(contents) < need:
        return None
    cache_key = (tuple(int(v) for v in vertices),
                 need, frozenset(int(c) for c in contents))
    cached = _DEEP_CHAIN_CACHE.get(cache_key)
    if cached is not None:
        return cached
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    #
    # Order candidate splitters by the size of their largest child, so the
    # most promising split is tried first.
    #
    cands = []
    for splitter in contents:
        sets = _child_sets(portals_gno, vertices, splitter, contents)
        cands.append((max(len(s) for s in sets), splitter, sets))
    cands.sort(key=lambda item: -item[0])
    for _, splitter, sets in cands:
        if max(len(s) for s in sets) < need - 1:
            continue
        for ci in sorted(range(3), key=lambda i: -len(sets[i])):
            if len(sets[ci]) < need - 1:
                continue
            child_triple = ([splitter, vertices[1], vertices[2]],
                            [vertices[0], vertices[1], splitter],
                            [vertices[0], vertices[2], splitter])[ci]
            rest = _deep_chain_plan(portals_gno, child_triple, sets[ci],
                                    need - 1, budget)
            if rest is not None:
                plan = {'splitter': splitter, 'child': ci}
                _remember_chain(cache_key, plan)
                return plan
    return None


class Field:
    """
    A container for fields.
    """

    def __init__(self, vertices, exterior=False, depth=0,
                 force_chain=False, zone_of=None):
        """
        Initialize a new Field object.

        Inputs:
          vertices :: 3-length array of integers
            The indices of the portals at the vertices of this field.
            vertices[0] is the "anchor" or "nose" portal.
          exterior :: boolean
            If True, this is an exterior field or can be treated as
            one.
          depth :: integer
            Nesting depth of this field inside the plan (the initial
            exterior field is depth 0, its children depth 1, ...).
            Only used by the multi-layer generation modes.
          force_chain :: boolean
            True for fields on the guaranteed nested chain of the
            "perfect x-layer" mode.
          zone_of :: dict or None
            Optional mapping portal index -> soft zone id. Used to
            prefer splitter portals that share the zone of the
            triangle's vertices (a preference only, cross-zone links
            are allowed and reported as warnings).

        Returns: Nothing
        """
        self.vertices = list(vertices)
        self.exterior = exterior
        self.depth = depth
        # True only for the fields on the guaranteed nested chain of the
        # "perfect x-layer" mode; their splits are planned so that the
        # requested number of layers is actually reached.
        self.force_chain = force_chain
        # optional soft zone constraint
        self.zone_of = zone_of or {}
        # storage for the fields contained within this one
        self.children = []
        # storage for the portals contained within this one
        self.contents = []
        # storage for the interior portal used to split this field
        # into children
        self.splitter = None

    def get_contents(self, portals_gno):
        """
        Find portals within this field, and update self.contents

        Inputs:
          portals_gno :: (N,2) array of scalars
            The gnomonic projection of N portals

        Returns: Nothing
        """
        #
        # Get coordinates of vertices and area of field
        #
        v_gno = portals_gno[self.vertices]
        area = 0.5*(-v_gno[1, 1]*v_gno[2, 0] +
                    v_gno[0, 1]*(-v_gno[1, 0] + v_gno[2, 0]) +
                    v_gno[0, 0]*(v_gno[1, 1] - v_gno[2, 1]) +
                    v_gno[1, 0]*v_gno[2, 1])
        #
        # Determine sign of area and other useful quantities for
        # barycentric coordinates
        #
        sign = 1
        if area < 0:
            sign = -1
        s_parts = [v_gno[0, 1]*v_gno[2, 0] - v_gno[0, 0]*v_gno[2, 1],
                   v_gno[2, 1] - v_gno[0, 1],
                   v_gno[0, 0] - v_gno[2, 0]]
        t_parts = [v_gno[0, 0]*v_gno[1, 1] - v_gno[0, 1]*v_gno[1, 0],
                   v_gno[0, 1] - v_gno[1, 1],
                   v_gno[1, 0] - v_gno[0, 0]]
        #
        # Loop over all portals in graph. The barycentric test is
        # vectorised: at 100 portals a field contains dozens of
        # candidates and this runs for every field of every iteration.
        coords = portals_gno
        sbary = sign*(s_parts[0] + s_parts[1]*coords[:, 0] +
                      s_parts[2]*coords[:, 1])
        tbary = sign*(t_parts[0] + t_parts[1]*coords[:, 0] +
                      t_parts[2]*coords[:, 1])
        inside = ((sbary > 0) & (tbary > 0) &
                  (sbary + tbary < 2.*area*sign))
        inside[list(self.vertices)] = False
        self.contents.extend(np.flatnonzero(inside).tolist())

    def _zone(self, portal):
        """Return the soft zone id of a portal (-1 = no zone)."""
        return int(self.zone_of.get(int(portal), -1))

    def _zone_candidates(self):
        """
        Preference-restricted splitter candidates.

        When all three vertices share the same (known) zone, prefer
        interior portals of that zone; otherwise fall back to every
        interior portal. This only nudges the split choice towards
        same-zone nesting - cross-zone fields and links stay allowed
        and are reported as warnings later.
        """
        zones = {self._zone(v) for v in self.vertices}
        if len(zones) == 1 and -1 not in zones:
            zone = zones.pop()
            same = [c for c in self.contents if self._zone(c) == zone]
            if same:
                return same
        return self.contents

    def split(self, portals_gno=None, strategy='maximize', max_depth=None):
        """
        Split this field on an interior portal, and update
        self.splitter and self.children.

        Inputs:
          portals_gno :: (N,2) array of scalars or None
            The gnomonic projection of N portals. Required when
            strategy is one of the multi-layer modes; ignored for the
            default random split.
          strategy :: string
            Splitter selection strategy:
              'maximize' (default) :: random interior portal, the
                  classical Maxfield behaviour.
              'single' :: interior portal closest to the anchor
                  vertex, which stacks the nested fields towards one
                  shared vertex (single-vertex multi-layer).
              'dual' :: interior portal closest to the edge opposite
                  the anchor, stacking fields on a shared edge
                  (dual-vertex multi-layer).
              'triple'/'perfect' :: interior portal closest to the
                  centroid, keeping the nested fields as equally
                  spaced / "well-behaved" as possible.
          max_depth :: integer or None
            Stop splitting once this nesting depth is reached. Fields
            deeper than this are left unfilled (their interior portals
            are not linked); this is how the "perfect x-layer" mode
            limits the number of layers.

        Returns: Nothing
        """
        #
        # Skip if there are no interior portals
        #
        if not self.contents:
            return
        #
        # Respect the requested nesting depth
        #
        if max_depth is not None and self.depth >= max_depth:
            return
        #
        # Pick the splitter portal. With a soft zone constraint, prefer
        # interior portals that share the zone of this triangle.
        #
        self.depth_shortfall = False
        chain_child = None
        candidates = self._zone_candidates()
        if (strategy == 'perfect' and max_depth is not None
                and portals_gno is not None and self.force_chain):
            #
            # "Perfect x-layer" must actually reach x nested levels: search
            # for a split whose deepest child can be split further until the
            # requested depth is reached.
            #
            needed = max_depth - self.depth
            plan = _deep_chain_plan(portals_gno, self.vertices,
                                    self.contents, needed, [800])
            if plan is not None and plan['splitter'] is not None:
                self.splitter = plan['splitter']
                chain_child = plan['child']
            else:
                #
                # Geometry does not allow the requested number of layers.
                # Fall back to the split that keeps the largest child, i.e.
                # the deepest chain we can still get, and record the
                # shortfall so the caller can surface a warning.
                #
                self.depth_shortfall = True
                best, best_size = None, -1
                for splitter in self.contents:
                    sets = _child_sets(portals_gno, self.vertices,
                                       splitter, self.contents)
                    size = max(len(s) for s in sets)
                    if size > best_size:
                        best, best_size = splitter, size
                self.splitter = best
        elif strategy != 'maximize' and portals_gno is not None:
            v = portals_gno[self.vertices]
            if strategy == 'single':
                target = v[0]
            elif strategy == 'dual':
                target = 0.5 * (v[1] + v[2])
            else:  # 'triple' / 'perfect' (and any unknown mode)
                target = v.mean(axis=0)
            dists = np.linalg.norm(portals_gno[candidates] - target,
                                   axis=1)
            #
            # Pick randomly among the few candidates closest to the
            # target point.  Taking the single nearest candidate is
            # deterministic but makes the field decomposition fragile:
            # one unlucky splitter can leave a later "first generation"
            # field with no usable final vertex, which triggers a full
            # rebuild and, for wide portal sets, makes single/dual/
            # triple modes effectively hang.  A small random pool keeps
            # the mode's intent (split near the target) while letting
            # the builder retry cheaply.
            #
            order = np.argsort(dists)[:3]
            self.splitter = candidates[int(np.random.choice(order))]
        else:
            self.splitter = np.random.choice(candidates)
        #
        # Generate children
        #
        # First is the field opposite to our anchor portal, so we can
        # treat it as an exterior field (it is the "tail").
        #
        child_depth = self.depth + 1
        fld0 = Field([self.splitter, self.vertices[1], self.vertices[2]],
                     exterior=True, depth=child_depth,
                     zone_of=self.zone_of)
        fld1 = Field([self.vertices[0], self.vertices[1], self.splitter],
                     exterior=False, depth=child_depth,
                     zone_of=self.zone_of)
        fld2 = Field([self.vertices[0], self.vertices[2], self.splitter],
                     exterior=False, depth=child_depth,
                     zone_of=self.zone_of)
        self.children = [fld0, fld1, fld2]
        #
        # Only the child that continues the guaranteed chain needs the
        # expensive planned split; its siblings are split normally.
        #
        if chain_child is not None:
            self.children[chain_child].force_chain = True

    def build_links(self, graph, portals_gno, strategy='maximize',
                    max_depth=None):
        """
        Build all links within this field, except for the final
        links ("jet" links).

        Inputs:
          graph :: nextworkx graph object
            The graph for this plan
          portals_gno :: (N,2) array of scalars
            The gnomonic projection of N portals
          strategy :: string
            Splitter selection strategy passed down to ``split``.
          max_depth :: integer or None
            Maximum nesting depth passed down to ``split``.

        Returns: Nothing

        Raises:
          DeadendError :: Unable to build fields
        """
        #
        # Check that this field hasn't already been completed by
        # neighbors
        #
        if ((graph.has_edge(self.vertices[0], self.vertices[1]) or
             graph.has_edge(self.vertices[1], self.vertices[0])) and
                (graph.has_edge(self.vertices[0], self.vertices[2]) or
                 graph.has_edge(self.vertices[2], self.vertices[0]))):
            raise DeadendError("Final vertex completed by neighbor(s)")
        #
        # Find portals within this field, and split into children
        #
        if not self.contents:
            self.get_contents(portals_gno)
        self.split(portals_gno, strategy=strategy, max_depth=max_depth)
        #
        # If no children, add reversible edge
        #
        if not self.children:
            add_link(graph, self.vertices[2], self.vertices[1],
                     reversible=True)
        #
        # Otherwise, recursively build children
        #
        else:
            # child 0 is opposite to our anchor portal, so we can
            # build that graph entirely
            self.children[0].build_links(
                graph, portals_gno, strategy=strategy,
                max_depth=max_depth)
            self.children[0].build_final_links(graph, portals_gno)
            # other children
            self.children[1].build_links(
                graph, portals_gno, strategy=strategy,
                max_depth=max_depth)
            self.children[2].build_links(
                graph, portals_gno, strategy=strategy,
                max_depth=max_depth)

    def build_final_links(self, graph, portals_gno):
        """
        Build final links for this field ("jet" links).

        Inputs:
          graph :: nextworkx graph object
            The graph for this plan
          portals_gno :: (N,2) array of scalars
            The gnomonic projection of N portals

        Returns: Nothing

        Raises:
          DeadendError :: Unable to build fields
        """
        #
        # Add jet links for this field, which can be reversible if
        # it is exterior.
        #
        if self.exterior:
            add_link(graph, self.vertices[1], self.vertices[0],
                     reversible=True)
            add_link(graph, self.vertices[2], self.vertices[0],
                     reversible=True)
        else:
            add_link(graph, self.vertices[0], self.vertices[1],
                     reversible=False)
            add_link(graph, self.vertices[0], self.vertices[2],
                     reversible=False)
        #
        # Build jet links for children
        #
        if self.children:
            self.children[1].build_final_links(graph, portals_gno)
            self.children[2].build_final_links(graph, portals_gno)

    def assign_fields_to_links(self, graph):
        """
        For each link in this field and its children, assign the list
        of fields that the link completes. Also assign dependencies
        to the links.

        Inputs: None

        Returns: Nothing
        """
        #
        # Get all three links for this field
        #
        links = [link for link in itertools.permutations(self.vertices, 2)
                 if graph.has_edge(link[0], link[1])]
        if len(links) != 3:
            raise ValueError("Field does not have three edges!")
        link_orders = [graph.edges[link]['order'] for link in links]
        #
        # Determine which link is last and completes this field
        #
        lastlink = links[np.argmax(link_orders)]
        graph.edges[lastlink]['fields'].append(self.vertices)
        #
        # If not exterior, the last link depends on the other two.
        # Childless, exterior fields can be built in any order.
        #
        if not self.exterior:
            links.remove(lastlink)
            graph.edges[lastlink]['depends'].extend(links)
        #
        # Otherwise, if the field has children, only the link
        # opposite to the anchor portal is a dependency
        #
        elif self.children:
            #
            # Determine which link is opposite. It is the one not
            # containing the anchor portal
            #
            opplink = [
                link for link in links if self.vertices[0] not in link][0]
            graph.edges[lastlink]['depends'].append(opplink)
        #
        # Assign fields to childrens' links
        #
        for child in self.children:
            child.assign_fields_to_links(graph)
        #
        # All links starting from within this field have to be
        # completed first
        #
        graph.edges[lastlink]['depends'].extend(self.contents)
