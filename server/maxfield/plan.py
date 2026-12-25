#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - plan.py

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

import time
import multiprocessing as mp
import numpy as np
import networkx as nx
from scipy.spatial import ConvexHull
from . import geometry
from .generator import Generator, reset
from .router import Router

# AP gained for various actions
_AP_PER_PORTAL = 1750 # assuming capture and full resonator deployment
_AP_PER_LINK = 313
_AP_PER_FIELD = 1250


def _generate_one(args):
    """Picklable top-level helper so multiprocessing works on spawn
    platforms (Windows/macOS)."""
    plan, num = args
    return Generator(plan).generate(num)

class Plan:
    """
    The Plan object handles the generation of the optimal fielding
    plan.
    """
    def __init__(self, portals, num_agents=1, verbose=False,
                 field_strategy='maximize', field_max_depth=None,
                 field_start=None, zone_of=None, zone_strict=None,
                 existing_links=None, link_limit=None):
        """
        Initialize a new Plan object.

        Inputs:
          portals :: N-length list of dictionaries
            The portals read from maxfield.read_portal_file()
            Each dict has keys:
            "name" :: string :: the portal name
            "lon" :: scalar :: the longitude in degrees
            "lat" :: scalar :: the latitude in degrees
            "keys" :: integer :: the number of keys collected
            "sbul" :: boolean :: True if portal has SBUL
          num_agents :: integer
            The number of agents in this fielding operation
          verbose :: boolean
            If True, print information along the way
          field_strategy :: string
            Splitter selection strategy for multi-layer generation:
            "maximize" (default, classical Maxfield random search),
            "single" (single-vertex multi-layer), "dual" (dual-vertex
            multi-layer), "triple" (centroid-balanced nesting).
          field_max_depth :: integer or None
            Maximum nesting depth (number of layers) for the
            multi-layer strategies. None means unlimited.
          zone_of :: list or None
            Optional soft zone constraint, one zone id (or -1) per
            portal, in the same order as ``portals``. Zone-coherent
            nesting is preferred, cross-zone links are only reported.
          zone_strict :: list or None
            Optional per-zone flags (aligned with zone ids): True marks
            a "禁止串区" zone whose construction order should avoid
            crossing into other zones. Soft check only.
          link_limit :: float or None
            Hard maximum length in metres for every link. ``None`` or a
            value <= 0 disables the limit. Fewer links than this limit
            are rejected during generation.

        Returns: a new Planner object
        """
        self.portals = portals
        self.num_agents = num_agents
        self.verbose = verbose
        self.field_strategy = field_strategy
        self.field_max_depth = field_max_depth
        self.field_start = field_start
        self.pinned_start = False
        self.zone_of = list(zone_of) if zone_of else []
        self.zone_strict = list(zone_strict) if zone_strict else []
        if link_limit is not None:
            link_limit = float(link_limit)
            if link_limit <= 0:
                link_limit = None
        self.link_limit = link_limit
        #
        # Basic validation
        #
        if len(portals) < 3:
            raise ValueError(
                "At least three portals are required to build fields; "
                "the portal list contains {0}.".format(len(portals)))
        if num_agents < 1:
            raise ValueError("num_agents must be at least 1.")
        #
        # Storage for agent link assignments and total build time.
        #
        self.assignments = None
        self.build_time = np.inf
        #
        # Get portal coordinates
        #
        self.portals_ll = np.column_stack(
            (np.deg2rad([portal['lon'] for portal in self.portals]),
             np.deg2rad([portal['lat'] for portal in self.portals])))
        #
        # Compute distance along sphere between each portal and each
        # other portal. Round to nearest meter.
        #
        self.portals_dists = \
            geometry.calc_spherical_distances(self.portals_ll)
        self.portals_dists = np.round(self.portals_dists)
        self.portals_dists = np.array(self.portals_dists, dtype=int)
        #
        # Convert coordinates via gnonomic projection and web
        # mercator projection. Also get the ideal zoom level and
        # center position for web mercator projection.
        #
        self.portals_gno = geometry.gnomonic_proj(self.portals_ll)
        self.portals_mer, self.zoom, self.LL_center = \
            geometry.web_mercator_proj(self.portals_ll)
        #
        # Find perimeter portals (portals along convex hull)
        #
        hull = ConvexHull(self.portals_gno)
        self.perim_portals = hull.vertices
        #
        # Initialize graph
        #
        self.graph = nx.DiGraph()
        for i, portal in enumerate(self.portals):
            self.graph.add_node(i)
            self.graph.nodes[i]['sbul'] = portal['sbul']
            self.graph.nodes[i]['keys'] = portal['keys']
        # Shared with Field.add_link / Generator so every new link can be
        # checked against the hard length limit during construction.
        self.graph.graph['_portals_ll'] = self.portals_ll
        self.graph.graph['_link_limit'] = self.link_limit
        #
        # Pre-existing links drawn/supplied by the user.  They are seeded
        # directly into the graph so every generated plan reuses them:
        # they have a negative order (built before any new link), are not
        # reversible and are excluded from new-link/AP/order statistics.
        #
        self.existing_links = []
        seen = set()
        n_portals = len(self.portals)
        for item in existing_links or []:
            try:
                a, b = int(item[0]), int(item[1])
            except (TypeError, ValueError, IndexError):
                continue
            if a == b or not (0 <= a < n_portals and 0 <= b < n_portals):
                continue
            key = (min(a, b), max(a, b))
            if key in seen:
                continue
            if self.link_limit is not None:
                length = int(self.portals_dists[a, b])
                if length > self.link_limit + 1e-6:
                    raise ValueError(
                        'Existing link {0}-{1} ({2} – {3}) is {4} m long, '
                        'exceeding the hard link limit of {5:g} m; remove it '
                        'or raise the link length limit.'.format(
                            a, b, self.portals[a].get('name', a),
                            self.portals[b].get('name', b), length,
                            self.link_limit))
            seen.add(key)
            self.graph.add_edge(a, b, order=-len(seen), reversible=False,
                                fields=[], depends=[], existing=True)
            self.existing_links.append((a, b))

    def optimize(self, num_field_iterations=1000, num_cpus=1,
                 progress=None, pool=None, path_first=False):
        """
        Generate many fielding plans and find the one that maximizes
        AP, minimizes single-agent walking distance, 
        and minimizes the number of required keys. The best graph is 
        saved to self.graph.

        Inputs:
          num_field_iterations :: integer
            The number of random field plans to generate before
            choosing the best. A larger number of iterations will
            mean the plan is more likely, or closer to, optimal, but
            it also increases runtime.
          num_cpus :: integer
            If 1, do not use multiprocessing.
            If < 1, use maximum available CPUs.
            Otherwise, use this many CPUs.
          progress :: callable or None
            Optional callable ``progress(fraction, message)`` invoked
            with a fraction in [0, 1] as the optimization advances.
          pool :: IterPool or None
            Optional warm process pool. When given, iterations are
            dispatched to the pool workers (Plan is sent once per
            worker instead of once per iteration, which is what makes
            multi-core useful).

        Returns: Nothing

        Raises:
          RuntimeError :: if no valid fielding plan could be generated
        """
        def report(frac, msg):
            if progress is not None:
                try:
                    progress(frac, msg)
                except Exception:
                    pass

        if num_field_iterations < 1:
            raise ValueError("num_field_iterations must be at least 1.")
        report(0.0, "generating field plans")
        #
        # Generate many field plans using a Generator
        #
        generator = Generator(self)
        if pool is not None:
            #
            # Warm process pool: each worker receives the Plan once and
            # then only iteration indices, so pickling is not repeated
            # for every single field generation.
            #
            if self.verbose:
                print("Starting field generation with warm pool.")
                start_time = time.time()
            results = pool.run_batch(
                self, num_field_iterations,
                report=lambda frac, msg: report(0.78 * frac, msg),
                limit=(None if num_cpus < 1 else num_cpus))
            if self.verbose:
                print("Field generation runtime: {0:.1f} seconds.".
                      format(time.time()-start_time))
                print()
        elif num_cpus == 1:
            #
            # No multiprocessing
            #
            if self.verbose:
                print("Starting field generation with 1 CPU.")
                start_time = time.time()
            results = []
            # Early stop: once the best AP has not improved for a while,
            # more iterations mostly re-roll the same nested plans.
            patience = max(64, num_field_iterations // 5)
            best_ap = -1.0
            best_at = 0
            for i in range(num_field_iterations):
                result = generator.generate(i)
                results.append(result)
                if result.ap > best_ap:
                    best_ap = result.ap
                    best_at = i + 1
                report(0.4 * (i + 1) / num_field_iterations,
                       "generating field plans ({0}/{1})".format(
                           i + 1, num_field_iterations))
                if ((i + 1) - best_at > patience and
                        (i + 1) >= patience):
                    report(0.4 * (i + 1) / num_field_iterations,
                           "提前收敛，已生成 {0}/{1} 个方案".format(
                               i + 1, num_field_iterations))
                    if self.verbose:
                        print("Early stop after {0} iterations "
                              "(no better AP for {1}).".format(
                                  i + 1, patience))
                    break
            if self.verbose:
                print("Field generation runtime: {0:.1f} seconds.".
                      format(time.time()-start_time))
                print()
        else:
            #
            # multiprocessing
            #
            if num_cpus < 1:
                num_cpus = min(mp.cpu_count(), 16)
            num_cpus = min(num_cpus, max(1, mp.cpu_count()))
            with mp.Pool(num_cpus) as pool:
                if self.verbose:
                    print("Starting field generation with {0} CPUs.".
                          format(num_cpus))
                    start_time = time.time()
                jobs = [(self, i) for i in range(num_field_iterations)]
                results = []
                patience = max(64, num_field_iterations // 5)
                best_ap = -1.0
                best_at = 0
                # imap_unordered reports each finished plan as it arrives,
                # so the web progress bar advances instead of sitting at
                # 0% until all iterations are done.
                for done, result in enumerate(
                        pool.imap_unordered(_generate_one, jobs), 1):
                    results.append(result)
                    if result.ap > best_ap:
                        best_ap = result.ap
                        best_at = done
                    report(0.4 * done / num_field_iterations,
                           "generating field plans ({0}/{1})".format(
                               done, num_field_iterations))
                    if done - best_at > patience and done >= patience:
                        report(0.4 * done / num_field_iterations,
                               "提前收敛，已生成 {0}/{1} 个方案".format(
                                   done, num_field_iterations))
                        if self.verbose:
                            print("Early stop after {0} iterations "
                                  "(no better AP for {1}).".format(
                                      done, patience))
                        break
                if self.verbose:
                    print("Field generation runtime: {0:.1f} seconds.".
                          format(time.time()-start_time))
                    print()
        #
        # Discard completely failed plans (no fields could be built).
        #
        failed = [result for result in results
                  if getattr(result, 'ap', -1) < 0]
        valid = [result for result in results if result.ap >= 0]
        if not valid:
            existing_conflict = any(
                isinstance(getattr(result, 'graph', None), dict)
                and result.graph.get('_reject') == 'crossing_existing'
                for result in failed)
            too_long = any(
                isinstance(getattr(result, 'graph', None), dict)
                and result.graph.get('_reject') == 'link_too_long'
                for result in failed)
            hint = ''
            if existing_conflict:
                hint = (
                    " Every attempt produced new links crossing an existing "
                    "link (existing links are treated as fixed). Remove or "
                    "redraw existing links that cut across the portal set, "
                    "or use a portal set compatible with them.")
            if too_long:
                hint += (
                    " Some attempts were discarded because they required "
                    "links longer than the hard link limit " +
                    ("{0:g} m".format(self.link_limit)
                     if self.link_limit else "(disabled)") +
                    "; add more portals inside the area or raise the limit.")
            if self.link_limit:
                hint += (
                    " Hard link length limit is {0:g} m; every link must "
                    "stay within it.".format(self.link_limit))
            raise RuntimeError(
                "Unable to generate any valid fielding plan from this "
                "portal set after {0} iterations. The portals may be "
                "too collinear/duplicated, or they may all be on the "
                "convex hull with no interior portals; a pinned start "
                "triangle may also be rejected because its links cross "
                "(Ingress does not allow crossing links).{1}".format(
                    num_field_iterations, hint))
        if failed and self.verbose:
            print("Discarded {0} of {1} generated plans (dead ends).".
                  format(len(failed), len(results)))
        #
        # Get best plan, sorted by:
        # max AP, min single agent distance, min keys
        #
        # N.B. Ideally we'd like to minimize the total build time,
        # but determining agent routes is too time consuming.
        #
        if path_first:
            # 路径优先：先最小化步行路径，再最大化 AP，最后最小化 key。
            best = sorted(valid,
                          key=lambda result: (result.length,     # min
                                              -result.ap,        # max
                                              result.max_keys))  # min
        else:
            best = sorted(valid,
                          key=lambda result: (-result.ap,      # max
                                              result.length,   # min
                                              result.max_keys))# min
        self.graph = best[0]
        report(0.4, "best field plan selected")
        self.num_failed_plans = len(failed)
        print("==============================")
        print("Maxfield Plan Results:")
        print("    portals         = {0}".
              format(len(self.portals_gno)))
        print("    links           = {0}".
              format(self.graph.num_links))
        print("    fields          = {0}".
              format(self.graph.num_fields))
        print("    max keys needed = {0}".
              format(self.graph.max_keys))
        print("    AP from portals = {0}".
              format(self.graph.ap_portals))
        print("    AP from links   = {0}".
              format(self.graph.ap_links))
        print("    AP from fields  = {0}".
              format(self.graph.ap_fields))
        print("    TOTAL AP        = {0}".
              format(self.graph.ap))
        print("==============================")
        print()

    def route_agents(self, max_route_solutions=1000,
                     max_route_runtime=60, progress=None):
        """
        Determine optimal agent link assignments and routes to
        minimize build time. The assignments and build times are
        saved as attributes to the plan.

        Inputs:
          max_route_solutions :: integer
            The maximum number of agent routing solutions to generate
            before choosing the best. Once max_route_solutions or
            max_route_runtime is reached, the best routing plan is
            selected.
          max_route_runtime :: integer
            The maximum runtime of the agent routing algorithm
            (seconds). Once max_route_solutions or max_route_runtime
            is reached, the best routing plan is selected.
          progress :: callable or None
            Optional callable ``progress(fraction, message)``.

        Returns: Nothing
        """
        def report(frac, msg):
            if progress is not None:
                try:
                    progress(frac, msg)
                except Exception:
                    pass

        report(0.80, "optimizing agent routes")
        #
        # Initialize router
        #
        router = Router(self.graph, self.portals_dists,
                        self.num_agents,
                        max_route_solutions=max_route_solutions,
                        max_route_runtime=max_route_runtime)
        #
        # Optimize
        #
        if self.verbose:
            print("Optimizing agent link assignments.")
            start = time.time()
        assignments = router.route_agents()
        report(0.92, "agent routes optimized")
        if self.verbose:
            print("Route optimization runtime: {0:.1f} seconds".
                  format(time.time()-start))
            print()
            print("Total plan build time: {0:.1f} minutes".
                  format(assignments[-1]['depart']/60.))
            print()
        #
        # Route optimization may have changed the build order, so
        # we should update the link and field dependencies
        #
        for i, ass in enumerate(assignments):
            self.graph.edges[ass['location'],ass['link']]['order'] = i
        reset(self.graph)
        #
        # Save attributes
        #
        self.assignments = assignments
