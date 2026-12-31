#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - sector.py

Single-anchor fan-sector multilayer mode.

The outer convex hull is split into fan triangles that share one anchor
portal V (a user-specified portal or an interior portal near the hull
centroid):

    V, H_i, H_(i+1)

Each fan triangle is filled independently with the single-vertex
multilayer strategy.  Inside every sector, inner fields/links are built
before outer ones, so fields complete from the inside out.
"""

import numpy as np

from .field import Field, DeadendError
from .fielder import Fielder, _N_FIELD_ATTEMPTS


class SectorFielder(Fielder):
    """Fielder for the single-anchor fan-sector mode."""

    def __init__(self, graph, portals_gno, max_depth=None,
                 start_triple=None, pinned_start=False,
                 zone_of=None, existing_edges=None):
        super().__init__(
            graph, portals_gno, strategy='single', max_depth=max_depth,
            start_triple=start_triple, pinned_start=pinned_start,
            zone_of=zone_of, existing_edges=existing_edges)
        self.anchor = None

    def _auto_anchor(self, hull):
        """Pick the interior portal closest to the hull centroid.

        Falls back to the closest portal overall when every portal is on
        the convex hull.
        """
        points = np.asarray(self.portals_gno)
        hp = points[np.asarray(hull, dtype=int)]
        centroid = hp.mean(axis=0)
        interior = np.array([], dtype=int)
        try:
            from scipy.spatial import ConvexHull
            hull_obj = ConvexHull(hp)
            eq = hull_obj.equations
            slacks = points @ eq[:, :2].T + eq[:, 2]
            # Strictly inside (all half-space slacks negative)
            interior = np.where(slacks.max(axis=1) < -1e-12)[0]
        except Exception:
            interior = np.array([], dtype=int)
        pool = interior if len(interior) else np.arange(len(points))
        d = ((points[pool] - centroid) ** 2).sum(axis=1)
        return int(pool[int(np.argmin(d))])

    def _build_sector(self, anchor, a, b, num_links, num_firstgen):
        """Build one fan triangle with retries; roll back on deadends."""
        for _ in range(_N_FIELD_ATTEMPTS):
            try:
                fld = Field(
                    [anchor, int(a), int(b)], exterior=True,
                    zone_of=self.zone_of,
                    existing_edges=self.existing_edges)
                fld.build_links(
                    self.graph, self.portals_gno,
                    strategy='single', max_depth=self.max_depth)
                fld.build_final_links(self.graph, self.portals_gno)
                return fld
            except DeadendError:
                self.reset(num_links, num_firstgen)
        return None

    def _ordered_boundary(self, hull):
        """
        Return all portals lying on the convex-hull boundary in cyclic order.

        ``plan.perim_portals`` only contains the extreme hull vertices, but
        portals that sit on a hull edge (e.g. several portals along a road)
        also need to be fan vertices.  Otherwise such a portal remains on the
        boundary of a larger fan triangle and can be picked as an interior
        splitter, producing a link that almost overlaps the sector edge and is
        flagged as a crossing.
        """
        points = np.asarray(self.portals_gno)
        hull = [int(v) for v in hull]
        if len(hull) < 3:
            return hull
        ordered = []
        seen = set()
        hull_set = set(hull)
        n = len(hull)
        for i in range(n):
            a = hull[i]
            b = hull[(i + 1) % n]
            pa = points[a]
            pb = points[b]
            seg = pb - pa
            seg_len = float(np.hypot(seg[0], seg[1]))
            if seg_len <= 1e-9:
                continue
            if a not in seen:
                ordered.append(a)
                seen.add(a)
            tol = max(0.05, 1e-4 * seg_len)
            extra = []
            for k in range(len(points)):
                if k in hull_set:
                    continue
                pk = points[k]
                # Project onto the edge and measure perpendicular distance.
                t = float(((pk - pa) @ seg) / (seg_len * seg_len))
                if t <= 0.0 or t >= 1.0:
                    continue
                proj = pa + t * seg
                if float(np.hypot(pk[0] - proj[0], pk[1] - proj[1])) <= tol:
                    extra.append((t, k))
            extra.sort(key=lambda item: item[0])
            for _, k in extra:
                if k not in seen:
                    ordered.append(k)
                    seen.add(k)
        return ordered

    def make_fields(self, perim_portals, first=True):
        """
        Build every fan sector over the convex hull.

        Notes:
          * Adjacent fan triangles share a radial link (H_i -> anchor).
            ``add_link`` is idempotent for an existing edge, so the shared
            radial link is not counted or oriented twice.
          * When the anchor lies on the hull, sectors on the two hull
            edges incident to it are skipped; the remaining n-2 triangles
            still cover the polygon.
        """
        hull = self._ordered_boundary(
            [int(v) for v in np.asarray(perim_portals).tolist()])
        if len(hull) < 3:
            return True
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
        if self.pinned_start and self.start_triple:
            anchor = int(self.start_triple[0])
        else:
            anchor = self._auto_anchor(hull)
        if not (0 <= anchor < len(self.portals_gno)):
            return False
        self.anchor = anchor
        points = np.asarray(self.portals_gno)
        n = len(hull)
        built = 0
        for i in range(n):
            a = hull[i]
            b = hull[(i + 1) % n]
            if anchor == a or anchor == b:
                continue
            pa, pb, po = points[a], points[b], points[anchor]
            area2 = abs(
                (pb[0] - po[0]) * (pa[1] - po[1]) -
                (pa[0] - po[0]) * (pb[1] - po[1]))
            if area2 < 1e-12:
                continue
            fld = self._build_sector(
                anchor, a, b, num_links, num_firstgen)
            if fld is None:
                self.reset(num_links, num_firstgen)
                return False
            self.graph.firstgen_fields.append(fld)
            built += 1
        if not built:
            self.reset(num_links, num_firstgen)
            return False
        #
        # Fan sectors share radial links (anchor -- hull vertex).  Such a
        # link may have been created by an earlier sector, so a later
        # sector's outer triangle would otherwise be completed as soon as
        # its hull edge is added -- before the interior links of that
        # sector are thrown.  Defer all anchor-to-hull radial links to the
        # end so every sector's outer field completes after all links
        # originating inside it.
        #
        hull_set = {int(v) for v in hull}
        radial = []
        interior = []
        for link in self.graph.link_order:
            u, v = int(link[0]), int(link[1])
            if (u == anchor and v in hull_set) or (
                    v == anchor and u in hull_set):
                radial.append(link)
            else:
                interior.append(link)
        self.graph.link_order = interior + radial
        for idx, link in enumerate(self.graph.link_order):
            self.graph.edges[link]['order'] = idx
        self.start_vertices = [anchor]
        return True
