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

# 设计模式按理论最大计算：每个 portal 可装最多 4 个 SBUL，即 40 条出站 link。
_OUTGOING_LIMIT = 40
# How many near-target candidates the single/dual/triple strategies may
# choose from.  A larger pool explores more decompositions, but retries
# of dead-end divisions can grow exponentially on big portal sets.
_SPLIT_POOL_SIZE = 3
# Relative epsilon for the collinearity test in ``Field.get_contents``.
# A triangle whose three vertices are (nearly) collinear has no strict
# interior; the barycentric inside-test below mis-classifies collinear
# points as "inside" a zero-area triangle because of floating-point
# error, which lets ``split`` recurse forever on the same collinear
# portals (observed on regular grids where many portals share a great
# circle).  |sin(angle)| <= this epsilon is treated as degenerate.
_DEGENERATE_EPS = 1e-6


def _triangle_degenerate(v_gno):
    """
    Return True if the three points in ``v_gno`` (a 3x2 array of
    gnomonic coordinates) are (nearly) collinear or coincident.

    A zero-area triangle has no strict interior and can never form a
    valid Ingress field: its outer link would pass through the middle
    portal.  The test compares |cross| = 2*|area| against a scale-
    invariant bound, so |sin(angle)| <= ``_DEGENERATE_EPS`` is treated
    as degenerate regardless of the portal spacing.
    """
    e1 = v_gno[1] - v_gno[0]
    e2 = v_gno[2] - v_gno[0]
    scale = float(np.dot(e1, e1)) * float(np.dot(e2, e2))
    if scale <= 0.0:
        return True
    cross = float(e1[0] * e2[1] - e1[1] * e2[0])
    return cross * cross <= _DEGENERATE_EPS * _DEGENERATE_EPS * scale


class DeadendError(Exception):
    """
    Exception in case of failure to converge
    """

    def __init__(self, message):
        super(DeadendError, self).__init__(message)
        self.explain = message


def _orient(a, b, c):
    return ((b[0] - a[0]) * (c[1] - a[1]) -
            (b[1] - a[1]) * (c[0] - a[0]))


def _segments_cross(a, b, c, d, eps=1e-15):
    """True if segments a-b and c-d cross at interior points."""
    o1 = _orient(a, b, c)
    o2 = _orient(a, b, d)
    o3 = _orient(c, d, a)
    o4 = _orient(c, d, b)
    return (o1 * o2 < -eps) and (o3 * o4 < -eps)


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
    return graph.out_degree(portal) < _OUTGOING_LIMIT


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
    # A new link must not cross any fixed (existing) link.  Prune such
    # candidates immediately instead of generating a whole plan and
    # rejecting it afterwards; this lets the recursive field builder
    # backtrack into a compatible ear decomposition when one exists.
    #
    coords = (graph.graph.get('_portals_gno')
              if getattr(graph, 'graph', None) is not None else None)
    existing_links = (graph.graph.get('_existing_links')
                      if getattr(graph, 'graph', None) is not None else None)
    if coords is not None and existing_links is None:
        # Backwards compatibility for direct callers that only seed the
        # graph with existing edges (Fielder sets the cached list).
        existing_links = [(u, v) for u, v, data in graph.edges(data=True)
                          if data.get('existing')]
    if coords is not None and existing_links:
        coords = np.asarray(coords)
        pa, pb = coords[portal1], coords[portal2]
        for u, v in existing_links:
            if len({int(portal1), int(portal2), int(u), int(v)}) < 4:
                continue
            if _segments_cross(pa, pb, coords[u], coords[v]):
                raise DeadendError(
                    "New link {0}-{1} crosses existing link {2}-{3}".format(
                        portal1, portal2, u, v))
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
    raise DeadendError("所有 portal 的出站 link 均已达到上限。")


def _interior_portals(portals_gno, vertices, pool):
    """
    Return the portals of ``pool`` strictly inside the triangle ``vertices``.

    The barycentric test is vectorised over ``pool``.  This runs for every
    candidate starting triangle during field generation, so the per-portal
    Python loop it replaces is the dominant cost at scale.
    """
    v_gno = portals_gno[vertices]
    if _triangle_degenerate(v_gno):
        return []
    area = 0.5*(-v_gno[1, 1]*v_gno[2, 0] +
                v_gno[0, 1]*(-v_gno[1, 0] + v_gno[2, 0]) +
                v_gno[0, 0]*(v_gno[1, 1] - v_gno[2, 1]) +
                v_gno[1, 0]*v_gno[2, 1])
    sign = 1
    if area < 0:
        sign = -1
    s_parts = [v_gno[0, 1]*v_gno[2, 0] - v_gno[0, 0]*v_gno[2, 1],
               v_gno[2, 1] - v_gno[0, 1],
               v_gno[0, 0] - v_gno[2, 0]]
    t_parts = [v_gno[0, 0]*v_gno[1, 1] - v_gno[0, 1]*v_gno[1, 0],
               v_gno[0, 1] - v_gno[1, 1],
               v_gno[1, 0] - v_gno[0, 0]]
    coords = portals_gno[pool]
    sbary = sign*(s_parts[0] + s_parts[1]*coords[:, 0] +
                  s_parts[2]*coords[:, 1])
    tbary = sign*(t_parts[0] + t_parts[1]*coords[:, 0] +
                  t_parts[2]*coords[:, 1])
    inside = ((sbary > 0) & (tbary > 0) &
              (sbary + tbary < 2.*area*sign))
    vert_mask = np.isin(pool, vertices)
    inside[vert_mask] = False
    return [int(pool[i]) for i in np.flatnonzero(inside)]


class Field:
    """
    A container for fields.
    """

    def __init__(self, vertices, exterior=False, depth=0, zone_of=None,
                 existing_edges=None):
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
        # optional soft zone constraint
        self.zone_of = zone_of or {}
        self.existing_edges = existing_edges if existing_edges is not None else set()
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
        #
        # Degenerate (collinear) triangles have no strict interior.
        # Their barycentric coordinates are ill-defined and the test
        # below can wrongly report collinear portals as inside, causing
        # ``split`` to cycle forever.  Compare |cross| = 2*|area| against
        # a scale-invariant bound (|sin(angle)| <= _DEGENERATE_EPS).
        #
        if _triangle_degenerate(v_gno):
            self.contents = []
            return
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

    def _existing_score(self, portal):
        """How many of the three sides would already exist if ``portal``
        is used as splitter (0-3)."""
        score = 0
        for v in self.vertices:
            key = (min(int(portal), int(v)), max(int(portal), int(v)))
            if key in self.existing_edges:
                score += 1
        return score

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
              'triple' :: interior portal closest to the centroid,
                  keeping the nested fields equally spaced.
          max_depth :: integer or None
            Stop splitting once this nesting depth is reached. Fields
            deeper than this are left unfilled (their interior portals
            are not linked).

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
        candidates = self._zone_candidates()
        #
        # Reject splitter candidates that would create a degenerate
        # (collinear) child triangle.  Such children have no strict
        # interior and made ``split`` recurse forever on regular grids
        # (or emit crossing "jet" links).  A splitter is usable only if
        # it is not collinear with any of the three edges.
        #
        if portals_gno is not None and candidates:
            v = portals_gno[self.vertices]
            keep = []
            for c in candidates:
                c_xy = portals_gno[c]
                if (_triangle_degenerate(np.stack([c_xy, v[1], v[2]])) or
                        _triangle_degenerate(np.stack([v[0], v[1], c_xy])) or
                        _triangle_degenerate(np.stack([v[0], v[2], c_xy]))):
                    continue
                keep.append(c)
            candidates = keep
        if not candidates:
            return
        if self.existing_edges and candidates:
            scores = [self._existing_score(c) for c in candidates]
            best = max(scores)
            if best > 0:
                candidates = [c for c, s in zip(candidates, scores)
                              if s == best]
        if strategy != 'maximize' and portals_gno is not None:
            v = portals_gno[self.vertices]
            if strategy == 'single':
                target = v[0]
            elif strategy == 'dual':
                target = 0.5 * (v[1] + v[2])
            else:  # 'triple' (and any unknown mode)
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
            order = np.argsort(dists)[:_SPLIT_POOL_SIZE]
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
                     zone_of=self.zone_of,
                     existing_edges=self.existing_edges)
        fld1 = Field([self.vertices[0], self.vertices[1], self.splitter],
                     exterior=False, depth=child_depth,
                     zone_of=self.zone_of,
                     existing_edges=self.existing_edges)
        fld2 = Field([self.vertices[0], self.vertices[2], self.splitter],
                     exterior=False, depth=child_depth,
                     zone_of=self.zone_of,
                     existing_edges=self.existing_edges)
        self.children = [fld0, fld1, fld2]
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
        # Anchors may already have one/both side links because a sibling
        # field or a neighbouring first-generation field added them.  That
        # does not block filling this triangle: add_link() is idempotent
        # for existing edges, and the remaining interior still has to be
        # split and fielded.  Raising here used to trigger a full rebuild
        # of the parent tree, which explodes combinatorially for large
        # portal sets (especially the dual strategy).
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
        # Build jet links for children first (inside-out), then finish this
        # field.  This makes every outer field complete after all links
        # originating inside it, so no link has to be thrown from under an
        # already-completed field.
        #
        if self.children:
            self.children[1].build_final_links(graph, portals_gno)
            self.children[2].build_final_links(graph, portals_gno)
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
                     reversible=True)
            add_link(graph, self.vertices[0], self.vertices[2],
                     reversible=True)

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
        v = self.vertices
        links = [(v[0], v[1]), (v[0], v[2]), (v[1], v[0]),
                 (v[1], v[2]), (v[2], v[0]), (v[2], v[1])]
        links = [link for link in links if graph.has_edge(link[0], link[1])]
        if len(links) != 3:
            raise ValueError("field 的三条边不完整！")
        #
        # Determine which link is last and completes this field
        #
        lastlink = max(links, key=lambda link: graph.edges[link]['order'])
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
