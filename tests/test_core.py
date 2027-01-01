#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Offline tests for the Ingress Maxfield web backend.

Run with::

    python -m unittest discover -s tests -v

These tests never touch the network and only need the maxfield core
dependencies (numpy / networkx / scipy / ortools).
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import csvimport, llm  # noqa: E402
from server.maxfield.maxfield import (  # noqa: E402
    PortalParseError, parse_portal_text, read_portal_file)
from server.planbuild import run, _parse_start_vertices, _specified_off_hull_warning  # noqa: E402

EXAMPLE = os.path.join(ROOT, 'examples', 'example_portals.txt')


class PlanbuildHelpersTest(unittest.TestCase):
    def test_portals_text_roundtrip(self):
        from server.planbuild import _portals_text
        from server.maxfield.maxfield import parse_portal_text
        items = [{'name': 'A', 'lat': 25.01, 'lon': 121.52,
                  'keys': 2, 'sbul': True}]
        parsed, _ = parse_portal_text(_portals_text(items))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]['name'], 'A')
        self.assertAlmostEqual(parsed[0]['lat'], 25.01, places=5)
        self.assertAlmostEqual(parsed[0]['lon'], 121.52, places=5)
        self.assertEqual(parsed[0]['keys'], 2)
        self.assertTrue(parsed[0]['sbul'])

    def test_parse_existing_links_normalises_and_validates(self):
        from server.planbuild import _parse_existing_links
        portals = [{'name': str(i)} for i in range(5)]
        self.assertEqual(
            _parse_existing_links([{'o': 0, 'd': 1}, [1, 0], [2, 3]],
                                  portals),
            [(0, 1), (2, 3)])
        self.assertEqual(_parse_existing_links('[[3, 4]]', portals),
                         [(3, 4)])
        for bad in ([[0, 0]], [[0, 9]], [[0, 1, 2]], [['a', 1]],
                    [[True, 1]], 'not json', [[0, 1.5]]):
            with self.assertRaises(ValueError):
                _parse_existing_links(bad, portals)


class PortalParsingTest(unittest.TestCase):

    def test_intel_url_with_keys_and_sbul(self):
        text = (
            'Church; https://www.ingress.com/intel?ll=38.0,-78.4&z=18'
            '&pll=38.031796,-78.479439; 3; SBUL\n'
            'Park; https://www.ingress.com/intel?ll=38.0,-78.4&z=18'
            '&pll=38.031745,-78.478592; SBUL; 2\n'
        )
        portals, warnings = parse_portal_text(text)
        self.assertEqual(len(portals), 2)
        self.assertEqual(warnings, [])
        self.assertAlmostEqual(portals[0]['lat'], 38.031796, places=6)
        self.assertAlmostEqual(portals[0]['lon'], -78.479439, places=6)
        self.assertEqual(portals[0]['keys'], 3)
        self.assertTrue(portals[0]['sbul'])
        self.assertEqual(portals[1]['keys'], 2)
        self.assertTrue(portals[1]['sbul'])

    def test_bare_pll_and_bare_coordinates(self):
        text = 'pll=38.031796,-78.479439\n38.031745,-78.478592\n'
        portals, _ = parse_portal_text(text)
        self.assertEqual(len(portals), 2)
        self.assertEqual(portals[1]['keys'], 0)

    def test_comments_and_duplicates(self):
        text = (
            '# comment line\n'
            '\n'
            'pll=38.03,-78.47  # inline comment\n'
            'pll=38.03,-78.47\n'
        )
        portals, warnings = parse_portal_text(text)
        self.assertEqual(len(portals), 1)
        self.assertTrue(any('重复' in w for w in warnings))

    def test_single_portal_parses_but_api_requires_three(self):
        # The parser itself accepts one portal; the >=3 rule lives in
        # the HTTP API layer (server/app.py).
        portals, _ = parse_portal_text('pll=38.03,-78.47\n')
        self.assertEqual(len(portals), 1)

    def test_unparseable_line_raises(self):
        with self.assertRaises(PortalParseError):
            parse_portal_text('garbage without coordinates\npll=1,2\n')

    def test_keys_equals_and_keys_prefix_syntax(self):
        text = (
            '海边白帆; pll=38.031796,-78.479439; keys=1\n'
            'B; pll=38.031745,-78.478592; keys2; sbul\n'
            'C; pll=38.0315,-78.4773; 4\n'
        )
        portals, warnings = parse_portal_text(text)
        self.assertEqual(warnings, [])
        self.assertEqual([p['keys'] for p in portals], [1, 2, 4])

    def test_parse_errors_are_chinese(self):
        with self.assertRaises(PortalParseError) as cm:
            parse_portal_text('海边白帆; pll=38.031796,-78.479439; bogus\n')
        msg = str(cm.exception)
        self.assertIn('第 1 行', msg)
        self.assertIn('未知属性', msg)
        self.assertNotIn('improperly formatted', msg)
        with self.assertRaises(PortalParseError) as cm:
            parse_portal_text('pll=91,0\n')
        self.assertIn('纬度', str(cm.exception))
        self.assertNotIn('latitude', str(cm.exception))

    def test_read_example_file(self):
        portals = read_portal_file(EXAMPLE)
        self.assertEqual(len(portals), 18)

    def test_more_keys_flag_parsed(self):
        text = ('A; pll=38.031796,-78.479439; 3; SBUL; mk\n'
                'B; pll=38.031745,-78.478592; more_keys\n'
                'C; pll=38.0315,-78.4773\n')
        portals, warnings = parse_portal_text(text)
        self.assertEqual(warnings, [])
        self.assertTrue(portals[0]['more_keys'])
        self.assertTrue(portals[1]['more_keys'])
        self.assertFalse(portals[2]['more_keys'])
        with self.assertRaises(PortalParseError):
            parse_portal_text('D; pll=38.03,-78.47; mk; more_keys\n')


class CsvImportTest(unittest.TestCase):

    def test_name_lat_lon_header(self):
        raw = ('\ufeff名称,纬度,经度\n'
               '甲,38.0315,-78.4773\n'
               '乙,38.0326,-78.4775\n'
               '丙,38.0325,-78.4774\n').encode('utf-8')
        result = csvimport.parse_portal_csv(raw, 'a.csv')
        self.assertEqual(result['count'], 3)
        self.assertEqual(result['names'], ['甲', '乙', '丙'])
        portals, _ = parse_portal_text(result['portals_text'])
        self.assertEqual(len(portals), 3)
        self.assertAlmostEqual(portals[0]['lat'], 38.0315, places=6)

    def test_semicolon_and_english_headers(self):
        raw = ('name;latitude;longitude;keys;sbul\n'
               'A;38.03;-78.47;2;yes\n'
               'B;38.04;-78.48;0;\n'
               'C;38.05;-78.49;1;\n')
        result = csvimport.parse_portal_csv(raw, 'b.csv')
        portals, _ = parse_portal_text(result['portals_text'])
        self.assertEqual([p['keys'] for p in portals], [2, 0, 1])
        self.assertTrue(portals[0]['sbul'])
        self.assertFalse(portals[1]['sbul'])

    def test_more_keys_csv_roundtrip(self):
        raw = ('name,lat,lon,more_keys\n'
               'A,38.03,-78.47,mk\n'
               'B,38.04,-78.48,1\n'
               'C,38.05,-78.49,\n')
        result = csvimport.parse_portal_csv(raw, 'mk.csv')
        portals, _ = parse_portal_text(result['portals_text'])
        self.assertEqual([p['more_keys'] for p in portals], [True, True, False])
        from server.planbuild import _portals_text
        portals2, _ = parse_portal_text(_portals_text(portals))
        self.assertEqual([p['more_keys'] for p in portals2], [True, True, False])

    def test_intel_url_column(self):
        raw = ('Name,Intel URL\n'
               'A,https://intel.ingress.com/intel?ll=38,-78&z=18'
               '&pll=38.0315,-78.4773\n'
               'B,https://intel.ingress.com/intel?ll=38,-78&z=18'
               '&pll=38.0326,-78.4775\n'
               'C,https://intel.ingress.com/intel?ll=38,-78&z=18'
               '&pll=38.0325,-78.4774\n')
        result = csvimport.parse_portal_csv(raw, 'c.csv')
        self.assertEqual(result['count'], 3)

    def test_headerless_rows(self):
        raw = 'A,38.0315,-78.4773\nB,38.0326,-78.4775\nC,38.0325,-78.4774\n'
        result = csvimport.parse_portal_csv(raw, 'd.csv')
        self.assertEqual(result['count'], 3)

    def test_gbk_encoding(self):
        raw = ('名称,纬度,经度\n甲,38.0315,-78.4773\n'
               '乙,38.0326,-78.4775\n丙,38.0325,-78.4774\n').encode('gbk')
        result = csvimport.parse_portal_csv(raw, 'e.csv')
        self.assertEqual(result['names'], ['甲', '乙', '丙'])

    def test_japanese_csv_encodings(self):
        header = 'ポータル名,緯度,経度,キー\n'
        rows = ('東京タワー,35.6586,139.7454,2\n'
                '浅草寺,35.7148,139.7967,1\n'
                '新宿駅,35.6896,139.7006,0\n')
        for encoding in ('cp932', 'shift_jis', 'euc_jp', 'utf-8'):
            with self.subTest(encoding=encoding):
                result = csvimport.parse_portal_csv(
                    (header + rows).encode(encoding), 'jp.csv')
                self.assertEqual(result['names'], ['東京タワー', '浅草寺', '新宿駅'])

    def test_shift_jis_pure_kanji_without_kana(self):
        # A Shift_JIS file with only Kanji is also valid GBK; the recognized
        # Japanese header must still select Shift_JIS.
        raw = ('name,緯度,経度\n'
               '大阪城,34.6873,135.5259\n'
               '道頓堀,34.6687,135.5013\n'
               '通天閣,34.6525,135.5063\n').encode('shift_jis')
        result = csvimport.parse_portal_csv(raw, 'jp-kanji.csv')
        self.assertEqual(result['names'], ['大阪城', '道頓堀', '通天閣'])

    def test_shift_jis_headerless_pure_kanji(self):
        raw = ('大阪城,34.6873,135.5259\n'
               '道頓堀,34.6687,135.5013\n'
               '通天閣,34.6525,135.5063\n').encode('shift_jis')
        result = csvimport.parse_portal_csv(raw, 'jp-headerless.csv')
        self.assertEqual(result['names'], ['大阪城', '道頓堀', '通天閣'])

    def test_portal_list_without_coordinates_is_rejected(self):
        raw = ('#,Guid,,Portal Name,Level,Team,Health\n'
               '1,abc.16,abc.16,致远楼,5,1,85\n'
               '2,def.16,def.16,四海广场,4,1,40\n')
        with self.assertRaises(ValueError) as ctx:
            csvimport.parse_portal_csv(raw, 'portals-list.csv')
        self.assertIn('经纬度', str(ctx.exception))

    def test_fewer_than_three_portals_is_rejected(self):
        raw = 'name,lat,lon\nA,38.03,-78.47\nB,38.04,-78.48\n'
        with self.assertRaises(ValueError):
            csvimport.parse_portal_csv(raw, 'f.csv')

    def test_single_portal_allowed_with_min_portals_for_replace(self):
        raw = 'name,lat,lon\nA,38.0315,-78.4773\n'
        with self.assertRaises(ValueError):
            csvimport.parse_portal_csv(raw, 'one.csv')
        result = csvimport.parse_portal_csv(raw, 'one.csv', min_portals=1)
        self.assertEqual(result['count'], 1)
        self.assertIn('A; 38.0315,-78.4773', result['portals_text'])

    def test_portal_text_lines_are_accepted_for_replace(self):
        result = csvimport.parse_portal_csv(
            'New Test Portal; 38.0315,-78.4773; 2; SBUL', 'replace.txt',
            min_portals=1)
        self.assertEqual(result['count'], 1)
        self.assertEqual(result['names'], ['New Test Portal'])
        self.assertIn('New Test Portal; 38.0315,-78.4773; 2; SBUL',
                      result['portals_text'])


class PlanBuildTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with open(EXAMPLE, encoding='utf-8') as fin:
            lines = fin.read().splitlines()
        cls.text = '\n'.join(lines[:6])

    def test_linear_order_respects_dependencies(self):
        params = {
            'num_agents': 1,
            'num_field_iterations': 10,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'linear_order': True,
        }
        result = run(self.text, params)
        for link in result['links']:
            for dep in (link.get('depends_links') or []):
                self.assertLess(int(dep), int(link['order']))
        self.assertGreaterEqual(result['stats'].get('build_segments', 0), 1)

    @staticmethod
    def _bamboo_text(layers, extra=0):
        """Recursive centroid construction of a synthetic bamboo portal set."""
        pts = [(38.0, -78.0), (38.0, -77.995), (38.012, -78.0)]

        def rec(tri, depth):
            if depth <= 1:
                return
            a, b, c = tri
            p = ((a[0] + b[0] + c[0]) / 3.0,
                 (a[1] + b[1] + c[1]) / 3.0)
            pts.append(p)
            rec((a, b, p), depth - 1)
            rec((b, c, p), depth - 1)
            rec((c, a, p), depth - 1)

        rec(tuple(pts), layers)
        # Distant extra portals make the portal count exceed the fast-search
        # threshold (_DP_PORTAL_LIMIT) without disturbing the bamboo geometry.
        for k in range(extra):
            pts.append((38.05 + 0.0002 * (k % 30),
                        -77.99 + 0.0002 * (k // 30)))
        return '\n'.join(
            'P{0}; pll={1:.8f},{2:.8f}'.format(i, p[0], p[1])
            for i, p in enumerate(pts))

    def test_bamboo_plan_3_layers_runs(self):
        params = {
            'mode': 'bamboo',
            'layers': 3,
            'num_agents': 2,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 30,
        }
        result = run(self._bamboo_text(3), params)
        stats = result['stats']
        self.assertEqual(stats['mode'], 'bamboo')
        self.assertEqual(stats['layers'], 3)
        self.assertEqual(stats['num_links'], 15)
        self.assertEqual(stats['num_fields'], 13)
        self.assertEqual(stats['crossings'], 0)
        self.assertEqual(stats['under_field_links'], 0)
        self.assertEqual(stats['under_field_violations'], 0)
        for i, a in enumerate(result['assignments']):
            self.assertEqual(int(a['order']), i)
        for link in result['links']:
            for dep in (link.get('depends_links') or []):
                self.assertLess(int(dep), int(link['order']))

    def test_bamboo_plan_4_layers_runs(self):
        params = {
            'mode': 'bamboo',
            'layers': 4,
            'num_agents': 2,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 30,
        }
        result = run(self._bamboo_text(4), params)
        stats = result['stats']
        self.assertEqual(stats['mode'], 'bamboo')
        self.assertEqual(stats['layers'], 4)
        self.assertEqual(stats['num_links'], 42)
        self.assertEqual(stats['num_fields'], 40)
        self.assertEqual(stats['crossings'], 0)
        self.assertEqual(stats['under_field_links'], 0)
        self.assertEqual(stats['under_field_violations'], 0)

    def test_bamboo_large_portal_set_uses_fast_search_and_reports_progress(self):
        events = []
        params = {
            'mode': 'bamboo',
            'layers': 3,
            'num_agents': 1,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 30,
        }
        result = run(self._bamboo_text(3, extra=200), params,
                     progress=lambda frac, msg: events.append((frac, msg)))
        stats = result['stats']
        self.assertEqual(stats['mode'], 'bamboo')
        self.assertEqual(stats['layers'], 3)
        self.assertEqual(stats['num_links'], 15)
        self.assertEqual(stats['num_fields'], 13)
        self.assertEqual(stats['under_field_links'], 0)
        self.assertEqual(stats['under_field_violations'], 0)
        self.assertEqual(stats['crossings'], 0)
        self.assertTrue(any('快速几何搜索' in msg for _, msg in events))
        fractions = [frac for frac, _ in events]
        self.assertEqual(fractions, sorted(fractions))

    def test_bamboo_coarse_helpers_cover_all_candidates(self):
        from server.maxfield import bamboo
        grid_x, grid_y = [], []
        for i in range(10):
            for j in range(10):
                grid_x.append(float(i))
                grid_y.append(float(j))
        reps = bamboo._coarse_portal_reps(grid_x, grid_y, max_reps=16)
        self.assertTrue(set(reps) <= set(range(len(grid_x))))
        self.assertEqual(len(reps), len(set(reps)))
        self.assertLess(len(reps), len(grid_x))
        x = [0.0, 10.0, 0.0]
        y = [0.0, 0.0, 10.0]
        for i in range(1, 7):
            for j in range(1, 7 - i):
                x.append(float(i))
                y.append(float(j))
        cands = list(range(3, len(x)))
        items = sorted((bamboo._balance_score(x, y, 0, 1, 2, x[p], y[p]) + (p,), p)
                       for p in cands)
        order = bamboo._coarse_candidate_order(x, y, 0, 1, 2, items)
        self.assertEqual(sorted(order), sorted(cands))
        self.assertEqual(len(order), len(cands))

    def test_bamboo_explicit_outer_triangle_runs(self):
        params = {
            'mode': 'bamboo',
            'layers': 3,
            'num_agents': 1,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 30,
            'start_vertices': 'P0, P1, P2',
        }
        result = run(self._bamboo_text(3), params)
        stats = result['stats']
        self.assertEqual(stats['layers'], 3)
        self.assertEqual(stats['num_links'], 15)
        self.assertEqual(stats['under_field_links'], 0)
        self.assertEqual(stats['under_field_violations'], 0)

    def test_validation_boundary_is_not_inside_field(self):
        import numpy as np
        from server.maxfield.validate import _point_in_triangle
        tri = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
        for point in (tri[0], tri[1], tri[2], (0.5, 0.0), (0.0, 0.5),
                      (0.5, 0.5)):
            self.assertFalse(_point_in_triangle(np.array(point), tri),
                             'boundary point must be outside: %r' % (point,))
        self.assertTrue(_point_in_triangle(np.array((0.25, 0.25)), tri))

    def test_bamboo_api_rejects_bad_layers(self):
        from fastapi.testclient import TestClient
        from server.app import create_app
        with TestClient(create_app(ROOT)) as client:
            res = client.post('/api/plan', json={
                'portals': self._bamboo_text(3),
                'params': {'mode': 'bamboo', 'layers': 2},
            })
        self.assertEqual(res.status_code, 400, res.text)

    def test_bamboo_layers_max_and_7_accepted(self):
        from fastapi.testclient import TestClient
        from server.app import create_app
        params = {
            'mode': 'bamboo',
            'layers': 'max',
            'num_agents': 1,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 30,
        }
        result = run(self._bamboo_text(3), params)
        self.assertEqual(result['stats']['layers'], 3)
        with TestClient(create_app(ROOT)) as client:
            res = client.post('/api/plan', json={
                'portals': self._bamboo_text(3),
                'params': {'mode': 'bamboo', 'layers': 8},
            })
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn('3 到 7', res.text)

    def test_more_keys_shared_key_prep(self):
        marked = '\n'.join(
            line + '; mk' for line in self.text.splitlines())
        params = {
            'num_agents': 2,
            'num_field_iterations': 10,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
        }
        result = run(marked, params)
        for portal in result['portals']:
            self.assertTrue(portal['more_keys'])
        for row in result['key_prep']:
            self.assertTrue(row['more_keys'])
            self.assertEqual(row['remaining'], 0)
        self.assertTrue(all(len(items) == 0 for items in result['agent_keys']))

    def test_existing_link_is_reused_not_counted_as_new(self):
        params = {
            'num_agents': 1,
            'num_field_iterations': 20,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
        }
        base = run(self.text, params)
        first = base['links'][0]
        existing = [[first['o'], first['d']]]
        result = run(self.text, dict(params, existing_links=existing))
        stats = result['stats']
        self.assertEqual(stats['existing_links'], 1)
        self.assertEqual(stats['existing_links_reused'], 1)
        self.assertEqual(stats['num_links'], base['stats']['num_links'] - 1)
        self.assertEqual(result['existing_links'],
                         [{'o': existing[0][0], 'd': existing[0][1]}])
        self.assertEqual(result['links'][0]['order'], 0)
        self.assertEqual(stats['crossings'], 0)
        self.assertEqual(stats['under_field_violations'], 0)
        for link in result['links']:
            self.assertNotIn(
                (min(link['o'], link['d']), max(link['o'], link['d'])),
                {(min(*existing[0]), max(*existing[0]))})
        # keys are only needed for newly built links
        dests = [l['d'] for l in result['links']]
        needed = {row['portal']: row['needed'] for row in result['key_prep']}
        for i, n in needed.items():
            self.assertEqual(n, dests.count(i))

    def test_crossings_with_existing_link_are_flagged(self):
        import networkx as nx
        from server.maxfield.generator import _count_crossings
        points = [(0.0, 0.0), (2.0, 2.0), (2.0, 0.0), (0.0, 2.0)]
        graph = nx.DiGraph()
        graph.add_edge(0, 1, existing=True)
        graph.add_edge(2, 3, existing=False)
        self.assertEqual(_count_crossings(graph, points), (1, 1))
        graph2 = nx.DiGraph()
        graph2.add_edge(0, 1, existing=True)
        graph2.add_edge(2, 3, existing=True)
        self.assertEqual(_count_crossings(graph2, points), (0, 0))

    def test_add_link_prunes_crossing_existing_edge(self):
        import numpy as np
        import networkx as nx
        from server.maxfield.field import DeadendError, add_link
        points = np.array([[0.0, 0.0], [2.0, 2.0], [2.0, 0.0],
                           [0.0, 2.0]])
        graph = nx.DiGraph()
        graph.graph['_portals_gno'] = points
        graph.add_edge(0, 1, existing=True, order=-1,
                       reversible=False, fields=[], depends=[])
        # 2-3 crosses the existing diagonal 0-1.
        with self.assertRaises(DeadendError):
            add_link(graph, 2, 3)

    def test_add_link_uses_cached_existing_links(self):
        import numpy as np
        import networkx as nx
        from server.maxfield.field import DeadendError, add_link
        points = np.array([[0.0, 0.0], [2.0, 2.0], [2.0, 0.0],
                           [0.0, 2.0]])
        graph = nx.DiGraph()
        graph.graph['_portals_gno'] = points
        # The Fielder path stores existing links in this cache instead of
        # scanning all graph edges on every candidate link.
        graph.graph['_existing_links'] = [(0, 1)]
        graph.add_edge(0, 1, existing=True, order=-1,
                       reversible=False, fields=[], depends=[])
        with self.assertRaises(DeadendError):
            add_link(graph, 2, 3)

    def test_non_exterior_final_links_can_reverse_at_outbound_limit(self):
        import networkx as nx
        from server.maxfield.field import Field
        graph = nx.DiGraph()
        for node in range(50):
            graph.add_node(node)
        graph.link_order = []
        for other in range(3, 43):
            graph.add_edge(0, other, order=0, reversible=False,
                           fields=[], depends=[])
            graph.link_order.append((0, other))
        field = Field((0, 1, 2), exterior=False)
        field.build_final_links(graph, [(0.0, 0.0)] * 50)
        self.assertTrue(graph.has_edge(1, 0))
        self.assertTrue(graph.has_edge(2, 0))
        self.assertFalse(graph.has_edge(0, 1))
        self.assertFalse(graph.has_edge(0, 2))

    def test_degenerate_triangle_has_empty_contents(self):
        import numpy as np
        from server.maxfield.field import Field
        # Three collinear vertices plus a fourth portal on the same
        # line.  A zero-area triangle has no strict interior, so the
        # collinear portal must NOT be reported as a split candidate.
        gno = np.array([
            [0.0, 0.0],
            [1.0, 0.0],
            [2.0, 0.0],
            [0.5, 0.0],
        ])
        field = Field((0, 1, 2))
        field.get_contents(gno)
        self.assertEqual(field.contents, [])

    def test_non_degenerate_triangle_still_finds_contents(self):
        import numpy as np
        from server.maxfield.field import Field
        gno = np.array([
            [0.0, 0.0],
            [2.0, 0.0],
            [0.0, 2.0],
            [0.5, 0.5],
        ])
        field = Field((0, 1, 2))
        field.get_contents(gno)
        self.assertEqual(field.contents, [3])

    def test_collinear_grid_does_not_recurse_forever(self):
        import math
        from server.maxfield.plan import Plan
        # A regular grid makes many portals collinear (shared longitude
        # columns).  Maximize mode used to recurse forever on the
        # degenerate triangles this produces (RecursionError).  It must
        # now terminate: either a valid plan, or a graceful RuntimeError
        # (no planar plan), but never an unbounded recursion.
        n = 60
        rows = int(math.sqrt(n)) + 1
        portals = []
        for i in range(n):
            portals.append({
                'name': 'p{0}'.format(i),
                'lat': 39.90 + (i // rows) * 0.0005,
                'lon': 116.40 + (i % rows) * 0.0005,
                'keys': 3,
                'sbul': False,
            })
        plan = Plan(portals, field_strategy='maximize')
        started = time.time()
        try:
            plan.optimize(num_field_iterations=20, num_cpus=1)
        except RecursionError:
            self.fail('maximize mode recursed forever on collinear portals')
        except RuntimeError:
            pass  # "no valid planar plan" is acceptable for this input
        self.assertLess(time.time() - started, 60.0)

    def test_large_dual_portal_set_generates_without_stall(self):
        from server.maxfield.plan import Plan
        portals = []
        for i in range(20):
            for j in range(20):
                portals.append({
                    'name': 'p{0}_{1}'.format(i, j),
                    'lat': 38.0 + i * 0.0003,
                    'lon': -78.0 + j * 0.0004,
                    'keys': 0,
                    'sbul': False,
                })
        plan = Plan(portals, field_strategy='dual', field_max_depth=3)
        started = time.time()
        plan.optimize(num_field_iterations=1, num_cpus=1)
        elapsed = time.time() - started
        # Before the reversible non-exterior jet-link fix this took
        # minutes because the dual strategy kept hitting outbound-link
        # dead ends.  Keep a generous bound for slow CI machines.
        self.assertLess(elapsed, 30.0)
        self.assertGreater(plan.graph.num_links, 0)
        self.assertGreater(plan.graph.num_fields, 0)

    def test_pool_path_stops_after_ap_convergence(self):
        from server.maxfield.generator import Generator
        from server.maxfield.plan import Plan
        portals, _warnings = parse_portal_text(self.text)

        class FakePool:
            size = 1
            calls = []

            def run_batch(self, plan, total, report=None, limit=None):
                self.calls.append(total)
                out = []
                for index in range(total):
                    out.append(Generator(plan).generate(index))
                    if report is not None:
                        report((index + 1) / float(total), 'fake')
                return out

        pool = FakePool()
        plan = Plan(portals)
        plan.optimize(num_field_iterations=100, num_cpus=1, pool=pool)
        # patience = max(64, 100 // 5) = 64; batches of 16 stop at 80
        # instead of dispatching all 100 iterations.
        self.assertLess(sum(pool.calls), 100)
        self.assertGreaterEqual(sum(pool.calls), 80)

    def test_pool_progress_uses_global_iteration_counts(self):
        # Regression: the pool reports progress inside each chunk; the UI must
        # show "done / num_field_iterations", not "done / chunk_size".
        from server.maxfield.generator import Generator
        from server.maxfield.plan import Plan
        portals, _warnings = parse_portal_text(self.text)

        class FakePool:
            size = 1

            def run_batch(self, plan, total, report=None, limit=None):
                out = []
                for index in range(total):
                    out.append(Generator(plan).generate(index))
                    if report is not None:
                        report((index + 1) / float(total),
                               'generating fields ~{0}/{1}'.format(
                                   index + 1, total))
                return out

        events = []
        plan = Plan(portals)
        plan.optimize(num_field_iterations=20, num_cpus=1,
                      pool=FakePool(),
                      progress=lambda frac, msg: events.append((frac, msg)))
        messages = [msg for _frac, msg in events]
        self.assertIn('正在生成 field 方案（16/20）', messages)
        self.assertIn('正在生成 field 方案（20/20）', messages)
        self.assertNotIn('generating fields ~', ' '.join(messages))
        # reported fractions map to the global iteration count (16 / 20 * 0.4)
        self.assertTrue(any(abs(frac - 0.32) < 1e-9 for frac, _ in events))

    def test_bamboo_existing_link_is_reused(self):
        params = {
            'mode': 'bamboo',
            'layers': 3,
            'num_agents': 1,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 30,
        }
        base = run(self._bamboo_text(3), params)
        first = base['links'][0]
        existing = [[first['o'], first['d']]]
        result = run(self._bamboo_text(3),
                     dict(params, existing_links=existing))
        stats = result['stats']
        self.assertEqual(stats['existing_links'], 1)
        self.assertEqual(stats['existing_links_reused'], 1)
        self.assertEqual(stats['num_links'], base['stats']['num_links'] - 1)
        self.assertEqual(stats['num_fields'], base['stats']['num_fields'])
        self.assertEqual(stats['under_field_links'], 0)
        self.assertEqual(stats['crossings'], 0)
        self.assertEqual(result['links'][0]['order'], 0)

    def test_existing_links_api_validation(self):
        from fastapi.testclient import TestClient
        from server.app import create_app
        with TestClient(create_app(ROOT)) as client:
            bad = client.post('/api/plan', json={
                'portals': self.text,
                'params': {'existing_links': [[0, 99]]},
            })
            badself = client.post('/api/plan', json={
                'portals': self.text,
                'params': {'existing_links': [[1, 1]]},
            })
        self.assertEqual(bad.status_code, 400, bad.text)
        self.assertIn('已有 link', bad.text)
        self.assertEqual(badself.status_code, 400, badself.text)

    def test_theoretical_out_limit_40_and_sbul_usage(self):
        import networkx as nx
        from server.maxfield import field as field_module
        self.assertEqual(field_module._OUTGOING_LIMIT, 40)
        g = nx.DiGraph()
        g.add_node(0, sbul=False)
        for k in range(1, 41):
            g.add_node(k, sbul=False)
            g.add_edge(0, k)
        # 40 outgoing links already used -> cannot add more, regardless of sbul flag
        self.assertFalse(field_module.can_add_outbound(g, 0))
        g.remove_edge(0, 1)
        self.assertTrue(field_module.can_add_outbound(g, 0))
        g.nodes[0]['sbul'] = True
        # design stage: sbul input flag does not lower/raise the 40 theoretical cap
        self.assertTrue(field_module.can_add_outbound(g, 0))

        params = {
            'mode': 'bamboo',
            'layers': 4,
            'num_agents': 1,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 30,
        }
        result = run(self._bamboo_text(4), params)
        for portal in result['portals']:
            out = int(portal['out_degree'])
            expected = min(4, max(0, (out - 8 + 7) // 8))
            self.assertEqual(portal['sbul_used'], expected)
        for row in result['key_prep']:
            portal = result['portals'][row['portal']]
            self.assertEqual(row['out_degree'], portal['out_degree'])
            self.assertEqual(row['sbul_used'], portal['sbul_used'])
        self.assertEqual(result['stats']['sbul_total'],
                         sum(p['sbul_used'] for p in result['portals']))

    def test_max_sbul_limit_non_bamboo_and_api_defaults(self):
        import random
        import numpy as np
        from server.app import _validate_request
        with open(EXAMPLE, encoding='utf-8') as fh:
            text = fh.read()
        base = {
            'num_agents': 1, 'num_field_iterations': 20, 'num_cpus': 1,
            'max_route_solutions': 100, 'max_route_runtime': 10,
            'output_csv': False, 'images': False, 'step_plots': False,
            'mode': 'single', 'seed': 20261214,
        }
        random.seed(20261214)
        np.random.seed(20261214)
        # Unlimited (key omitted) lets direction optimisation use SBUL
        # when it improves keys/routes.
        unlimited = run(text, dict(base))
        needed = int(unlimited['stats']['sbul_total'])
        self.assertGreaterEqual(needed, 0)
        random.seed(20261214)
        np.random.seed(20261214)
        # Directions can now be chosen to avoid SBUL entirely.
        zero = run(text, dict(base, max_sbul=0))
        self.assertEqual(int(zero['stats']['sbul_total']), 0)
        self.assertLessEqual(
            max(int(p['out_degree']) for p in zero['portals']), 8)
        random.seed(20261214)
        np.random.seed(20261214)
        limited = run(text, dict(base, max_sbul=needed))
        self.assertLessEqual(int(limited['stats']['sbul_total']), needed)
        # API / planbuild default: omitted/blank = 0 (no SBUL).
        portals = self._bamboo_text(3)
        self.assertEqual(
            _validate_request({'portals': portals, 'params': {}})
            ['params']['max_sbul'], 0)
        self.assertEqual(
            _validate_request({'portals': portals,
                               'params': {'max_sbul': ''}})
            ['params']['max_sbul'], 0)
        self.assertEqual(
            _validate_request({'portals': portals,
                               'params': {'max_sbul': 7}})
            ['params']['max_sbul'], 7)
        from fastapi import HTTPException
        for bad in (-1, 1.5, 'abc', True):
            with self.assertRaises(HTTPException) as cm2:
                _validate_request({'portals': portals,
                                   'params': {'max_sbul': bad}})
            self.assertEqual(cm2.exception.status_code, 400)

    def test_max_sbul_limit_bamboo(self):
        params = {
            'mode': 'bamboo', 'layers': 4, 'num_agents': 1, 'num_cpus': 1,
            'output_csv': False, 'images': False, 'step_plots': False,
            'bamboo_time_limit': 30,
        }
        unlimited = run(self._bamboo_text(4), dict(params))
        needed = int(unlimited['stats']['sbul_total'])
        self.assertGreater(needed, 0)
        ok = run(self._bamboo_text(4), dict(params, max_sbul=needed))
        self.assertLessEqual(int(ok['stats']['sbul_total']), needed)
        with self.assertRaises(ValueError) as cm:
            run(self._bamboo_text(4), dict(params, max_sbul=needed - 1))
        self.assertIn('SBUL', str(cm.exception))
        with self.assertRaises(ValueError):
            run(self._bamboo_text(4), dict(params, max_sbul=0))

    def test_small_plan_is_consistent_and_json_safe(self):
        params = {
            'num_agents': 2,
            'num_field_iterations': 20,
            'num_cpus': 1,
            'max_route_solutions': 100,
            'max_route_runtime': 5,
            'under_field_limit': 2000,
            'output_csv': False,
            'images': False,
            'step_plots': False,
        }
        result = run(self.text, params)
        stats = result['stats']
        self.assertGreater(stats['num_links'], 0)
        self.assertGreater(stats['num_fields'], 0)
        self.assertEqual(stats['ap'],
                         stats['num_portals'] * 1750 +
                         stats['num_links'] * 313 +
                         stats['num_fields'] * 1250)
        self.assertEqual(stats['num_agents'], 2)
        self.assertGreaterEqual(stats['max_keys'], 1)
        # every assignment must reference a real link and a real agent
        for assignment in result['assignments']:
            self.assertIn(assignment['agent'], (0, 1))
            self.assertLess(assignment['order'], stats['num_links'])
        # no crossing links, by construction
        self.assertEqual(result['validation']['crossings'], [])
        # the whole payload must be JSON serialisable
        json.dumps(result, ensure_ascii=False)

    def test_under_field_limit_is_reported(self):
        params = {
            'num_agents': 1,
            'num_field_iterations': 20,
            'num_cpus': 1,
            'max_route_solutions': 50,
            'max_route_runtime': 5,
            'under_field_limit': 500,
            'output_csv': False,
            'images': False,
            'step_plots': False,
        }
        result = run(self.text, params)
        validation = result['validation']
        self.assertEqual(validation['under_field_limit'], 500)
        for info in validation['links']:
            self.assertLessEqual(info['length'], 500)
            self.assertFalse(info['violation'])
        self.assertEqual(validation['violations'], [])

    def test_under_field_limit_allows_ordering_without_covered_links(self):
        # A small limit is still satisfiable: the planner orders links so
        # none is thrown from a portal already under a field.
        params = {
            'num_agents': 1,
            'num_field_iterations': 5,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'under_field_limit': 10,
        }
        result = run(self.text, params)
        stats = result['stats']
        self.assertGreater(stats['num_fields'], 0)
        self.assertEqual(stats['under_field_violations'], 0)
        self.assertEqual(result['validation']['violations'], [])

    def test_long_outer_hull_link_is_not_rejected_by_under_field_limit(self):
        # A far-away portal makes one convex-hull edge ~3.3 km long.
        text = (
            'A; 25.0330,121.5654\n'
            'B; 25.0340,121.5664\n'
            'C; 25.0320,121.5660\n'
            '远方; 25.0630,121.5654\n'
        )
        params = {
            'num_agents': 1,
            'num_field_iterations': 100,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'under_field_limit': 2000,
        }
        result = run(text, params)
        stats = result['stats']
        self.assertGreater(stats['num_links'], 0)
        self.assertEqual(stats['under_field_violations'], 0)
        lengths = [link['length'] for link in result['validation']['links']]
        self.assertGreater(max(lengths), 2000)

    def test_disconnected_portals_still_plan_with_under_field_limit(self):
        # A 20-gon with 5 km radius has hull edges of ~1.56 km (within the
        # 2 km limit), while its centre portal is 5 km from every vertex.
        # Those 5 km centre links are not under a field, so they are legal.
        import math
        lines = []
        for k in range(20):
            angle = 2.0 * math.pi * k / 20.0
            lat = 0.045 * math.cos(angle)
            lon = 0.045 * math.sin(angle)
            lines.append('R{0}; {1:.7f},{2:.7f}'.format(k, lat, lon))
        lines.append('中心; 0.0,0.0')
        params = {
            'num_agents': 1,
            'num_field_iterations': 30,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'under_field_limit': 2000,
        }
        result = run('\n'.join(lines), params)
        stats = result['stats']
        self.assertGreater(stats['num_links'], 0)
        self.assertEqual(stats['under_field_violations'], 0)
        lengths = [link['length'] for link in result['validation']['links']]
        self.assertGreater(max(lengths), 2000)

    def test_existing_link_is_not_checked_against_under_field_limit(self):
        # Existing links are fixed input: they are not counted as new
        # under-field links, and their length does not invalidate a plan.
        params = {
            'num_agents': 1,
            'num_field_iterations': 5,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'under_field_limit': 10,
            'existing_links': [[0, 2]],
        }
        result = run(self.text, params)
        stats = result['stats']
        self.assertEqual(stats['existing_links'], 1)
        self.assertEqual(stats['under_field_violations'], 0)
        self.assertEqual(result['validation']['violations'], [])

    def test_bamboo_long_links_are_allowed_when_not_under_field(self):
        # Bamboo construction guarantees zero links under a field, so even
        # a 500 m limit does not reject its long outer links.
        params = {
            'mode': 'bamboo',
            'layers': 3,
            'num_agents': 1,
            'num_cpus': 1,
            'output_csv': False,
            'images': False,
            'step_plots': False,
            'bamboo_time_limit': 10,
            'start_vertices': 'P0, P1, P2',
            'under_field_limit': 500,
        }
        result = run(self._bamboo_text(3), params)
        stats = result['stats']
        self.assertEqual(stats['num_fields'], 13)
        self.assertEqual(stats['under_field_links'], 0)
        self.assertEqual(stats['under_field_violations'], 0)
        lengths = [link['length'] for link in result['validation']['links']]
        self.assertGreater(max(lengths), 500)

    def test_validate_flags_long_link_from_portal_under_field(self):
        import networkx as nx
        import numpy as np
        from server.maxfield.validate import (has_under_field_violation,
                                              validate_plan)
        g = nx.DiGraph()
        for i in range(4):
            g.add_node(i)
        # Field (0,1,2) completed by link 2->0 (order 2).
        g.add_edge(0, 1, order=0, fields=[], existing=False)
        g.add_edge(1, 2, order=1, fields=[], existing=False)
        g.add_edge(2, 0, order=2, fields=[(0, 1, 2)], existing=False)
        # Portal 3 is inside the field; link 3->4 is longer than the limit.
        g.add_edge(3, 4, order=3, fields=[], existing=False)
        gno = np.array([[0.0, 0.0], [10.0, 0.0], [0.0, 10.0],
                        [2.0, 2.0], [100.0, 2.0]])
        dists = np.zeros((5, 5), dtype=int)
        dists[3, 4] = dists[4, 3] = 98
        dists[0, 1] = dists[1, 2] = dists[2, 0] = 10
        bad = has_under_field_violation(g, gno, dists, 50)
        self.assertEqual(bad, (3, 4, 98))
        report = validate_plan(g, gno, dists, under_field_limit=50)
        self.assertEqual(len(report['violations']), 1)
        self.assertEqual(report['violations'][0]['origin'], 3)
        # Without the field, the same long link is not a violation.
        g.remove_edges_from([(2, 0)])
        g.add_edge(2, 0, order=2, fields=[], existing=False)
        self.assertIsNone(has_under_field_violation(g, gno, dists, 50))


    def test_guid_name_lat_lon_without_header(self):
        # Layout seen in the wild: "guid, name, lat, lon" with quoted names
        # and no header row.
        text = (
            '6ef16fd8aca73993b8d520a03237866f.16,"海边白帆",36.865243,121.748907\n'
            '43307570f8263c22bfb3717f5037485a.16,"石雕海螺",36.865553,121.746155\n'
            '4df3130de4d73af1a6d988de9ce90b1f.16,"文溯桥",36.874447,121.748935\n'
        )
        result = csvimport.parse_portal_csv(text, 'portal.txt')
        self.assertEqual(result['count'], 3)
        self.assertEqual(result['names'][0], '海边白帆')
        self.assertIn('海边白帆; 36.865243,121.748907', result['portals_text'])

    def test_portal_statistics_dump_is_rejected(self):
        # A statistics-only export (no coordinates) must fail with a clear
        # message instead of inventing lat/lon from level/team/AP columns.
        text = (
            '序号,Guid,Portal Name,Level,Team,Health,Res,AP,Dist,Keys\n'
            '1,6ef16fd8aca73993b8d520a03237866f.16,致远楼,5,1,3,8,1750,25,2\n'
            '2,43307570f8263c22bfb3717f5037485a.16,四海广场,4,1,3,8,1750,31,2\n'
            '3,4df3130de4d73af1a6d988de9ce90b1f.16,图书馆,3,1,3,8,1750,44,2\n'
        )
        with self.assertRaises(ValueError) as ctx:
            csvimport.parse_portal_csv(text, 'portals-list.csv')
        self.assertIn('经纬度', str(ctx.exception))


class JobPersistenceTest(unittest.TestCase):

    def test_log_is_restored_after_restart(self):
        import tempfile
        from pathlib import Path
        from server.jobs import JobManager

        with tempfile.TemporaryDirectory() as tmp:
            jobdir = Path(tmp) / 'jobs' / '20260101-000000-abcdef'
            jobdir.mkdir(parents=True)
            status = {
                'id': jobdir.name, 'state': 'done', 'progress': 1.0,
                'message': 'done',
                'created_at': 1.0, 'finished_at': 2.0,
                'stats': {'ap': 1}, 'warnings': [],
            }
            (jobdir / 'status.json').write_text(
                json.dumps(status), encoding='utf-8')
            (jobdir / 'request.json').write_text(
                json.dumps({'portals': '', 'params': {}}), encoding='utf-8')
            (jobdir / 'plan.json').write_text('{}', encoding='utf-8')
            (jobdir / 'log.txt').write_text(
                'line one\nline two\n', encoding='utf-8')

            manager = JobManager(ROOT, data_dir=tmp)
            try:
                job = manager.get(jobdir.name, include_log=True)
                self.assertEqual(job['state'], 'done')
                self.assertEqual(job['log'], ['line one', 'line two'])
            finally:
                manager.executor.shutdown(wait=False)


class AtomicWriteTest(unittest.TestCase):
    """status.json writes must survive transient Windows sharing errors."""

    def test_retries_sharing_violations(self):
        import shutil
        import tempfile
        from pathlib import Path

        import server.jobs as jobs

        data = {'state': 'running', 'progress': 0.5}
        directory = Path(tempfile.mkdtemp(prefix='maxfield-test-'))
        target = directory / 'status.json'
        real_replace = jobs.os.replace
        calls = {'count': 0}

        def flaky_replace(src, dst):
            calls['count'] += 1
            if calls['count'] <= 2:
                raise PermissionError(13, 'sharing violation')
            return real_replace(src, dst)

        jobs.os.replace = flaky_replace
        try:
            jobs._write_json_atomic(target, data)
            written = json.loads(target.read_text(encoding='utf-8'))
        finally:
            jobs.os.replace = real_replace
            shutil.rmtree(str(directory), True)
        self.assertEqual(written, data)
        self.assertGreaterEqual(calls['count'], 3)


class StaticEncodingTest(unittest.TestCase):
    """前端静态文件必须是干净的 UTF-8：防止 PowerShell 对中文文件二次编码。"""

    def test_no_mojibake(self):
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent / 'server' / 'static'
        bad = []
        for name in ('index.html', 'app.js', 'style.css'):
            text = (root / name).read_text(encoding='utf-8')
            if '\ufffd' in text:
                bad.append(f'{name}: U+FFFD')
            for marker in ('锛', '鐨', '璁＄畻', '瀹屾垚', '鉁', '鈼'):
                if marker in text:
                    bad.append(f'{name}: {marker}')
        self.assertEqual(bad, [])

    def test_debug_tab_removed(self):
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent / 'server' / 'static'
        html = (root / 'index.html').read_text(encoding='utf-8')
        js = (root / 'app.js').read_text(encoding='utf-8')
        css = (root / 'style.css').read_text(encoding='utf-8')
        self.assertNotIn('data-tab="debug"', html)
        self.assertNotIn('id="tab-debug"', html)
        self.assertNotIn('tab-debug', js)
        self.assertNotIn('renderDebug', js)
        self.assertNotIn('debug-log', css)
        self.assertNotIn('「调试」', js)


class _IsolatedDataDir(unittest.TestCase):
    """Point ``MAXFIELD_DATA`` at a throwaway directory.

    The LLM settings store lives next to the job data; tests must never
    read (or write) the real ``data/llm_settings.json`` saved by the
    person running the server.
    """

    def _isolate_data_dir(self):
        self._saved_data = os.environ.get('MAXFIELD_DATA')
        self._tmp_data = tempfile.mkdtemp(prefix='maxfield-test-')
        os.environ['MAXFIELD_DATA'] = self._tmp_data

    def _restore_data_dir(self):
        shutil.rmtree(getattr(self, '_tmp_data', ''), ignore_errors=True)
        if getattr(self, '_saved_data', None) is None:
            os.environ.pop('MAXFIELD_DATA', None)
        else:
            os.environ['MAXFIELD_DATA'] = self._saved_data


class LlmTest(_IsolatedDataDir):
    """自然语言助手：配置检测、JSON 解析、参数白名单（全部走 mock，不联网）。"""

    def setUp(self):
        self._isolate_data_dir()
        self.keys = (llm.ENV_BASE_URL, llm.ENV_API_KEY, llm.ENV_MODEL,
                     llm.ENV_TIMEOUT)
        self.backup = {k: os.environ.pop(k, None) for k in self.keys}

    def tearDown(self):
        for key, value in self.backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._restore_data_dir()

    def configure(self):
        os.environ[llm.ENV_BASE_URL] = 'https://example.invalid/v1'
        os.environ[llm.ENV_API_KEY] = 'test-key'
        os.environ[llm.ENV_MODEL] = 'test-model'

    def test_not_configured(self):
        with self.assertRaises(llm.LLMNotConfigured):
            llm.extract_params('竹笋 5 重')

    @mock.patch('server.llm._chat')
    def test_fenced_json_is_parsed(self, chat):
        self.configure()
        chat.return_value = (
            '```json\n'
            '{"params": {"mode": "bamboo", "layers": 5, '
            '"num_agents": 2, "num_cpus": 1}, "explain": "已设置"}\n'
            '```')
        params, explain = llm.extract_params('竹笋 5 重，2 个探员')
        self.assertEqual(params, {'mode': 'bamboo', 'layers': 5,
                                  'num_agents': 2, 'num_cpus': 1})
        self.assertEqual(explain, '已设置')

    @mock.patch('server.llm._chat')
    def test_rejects_unknown_mode(self, chat):
        self.configure()
        chat.return_value = '{"params": {"mode": "turbo"}}'
        with self.assertRaises(llm.LLMError):
            llm.extract_params('乱写')

    @mock.patch('server.llm._chat')
    def test_layers_only_with_bamboo(self, chat):
        self.configure()
        chat.return_value = '{"params": {"mode": "single", "layers": 5}}'
        params, _ = llm.extract_params('单顶点多重')
        self.assertNotIn('layers', params)

    @mock.patch('server.llm._chat')
    def test_unknown_keys_are_dropped(self, chat):
        self.configure()
        chat.return_value = '{"params": {"mode": "dual", "portals": [[1, 2]]}}'
        params, _ = llm.extract_params('双顶点多重')
        self.assertEqual(params, {'mode': 'dual'})

    @mock.patch('server.llm._chat')
    def test_zones_text_passes_through(self, chat):
        self.configure()
        chat.return_value = ('{"params": {"zones_text": '
                             '"东校区: Alpha, Beta"}, "explain": "ok"}')
        params, _ = llm.extract_params('按区域分组')
        self.assertEqual(params['zones_text'], '东校区: Alpha, Beta')


class AssistantEndpointTest(_IsolatedDataDir):
    """POST /api/assistant：未配置 503、参数越界 400、正常 200。"""

    def setUp(self):
        self._isolate_data_dir()
        self.keys = (llm.ENV_BASE_URL, llm.ENV_API_KEY, llm.ENV_MODEL)
        self.backup = {k: os.environ.pop(k, None) for k in self.keys}

    def tearDown(self):
        for key, value in self.backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._restore_data_dir()

    def configure(self):
        os.environ[llm.ENV_BASE_URL] = 'https://example.invalid/v1'
        os.environ[llm.ENV_API_KEY] = 'test-key'
        os.environ[llm.ENV_MODEL] = 'test-model'

    def test_503_without_config(self):
        from fastapi.testclient import TestClient
        from server.app import create_app

        with TestClient(create_app(ROOT)) as client:
            res = client.post('/api/assistant', json={'text': '你好'})
        self.assertEqual(res.status_code, 503)

    @mock.patch('server.llm._chat')
    def test_validated_params_are_returned(self, chat):
        from fastapi.testclient import TestClient
        from server.app import create_app

        self.configure()
        chat.return_value = (
            '{"params": {"num_agents": 2, "under_field_limit": 500}, '
            '"explain": "ok"}')
        with TestClient(create_app(ROOT)) as client:
            res = client.post('/api/assistant', json={'text': '两个探员'})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body['params'], {'num_agents': 2,
                                          'under_field_limit': 500})
        self.assertEqual(body['model'], 'test-model')

    @mock.patch('server.llm._chat')
    def test_out_of_range_is_rejected(self, chat):
        from fastapi.testclient import TestClient
        from server.app import create_app

        self.configure()
        chat.return_value = '{"params": {"num_cpus": 99}}'
        with TestClient(create_app(ROOT)) as client:
            res = client.post('/api/assistant', json={'text': 'CPU 99'})
        self.assertEqual(res.status_code, 400)


class ZoneParseTest(unittest.TestCase):
    """区域软约束：按已知 portal 名做最长前缀匹配。"""

    PORTALS = [
        {'i': 0, 'name': 'Alpha'},
        {'i': 1, 'name': 'Beta'},
        {'i': 2, 'name': 'Early Hotels: Dining, Dancing, and the Mail'},
    ]

    def test_basic_mapping(self):
        from server.planbuild import _parse_zones

        zone_of, zones = _parse_zones('A区: Alpha, Beta', self.PORTALS)
        self.assertEqual(zone_of, [0, 0, -1])
        self.assertEqual(zones, [{'name': 'A区', 'count': 2, 'strict': False}])

    def test_names_with_colons_and_commas(self):
        from server.planbuild import _parse_zones

        zone_of, zones = _parse_zones(
            'B区: Alpha, Early Hotels: Dining, Dancing, and the Mail',
            self.PORTALS)
        self.assertEqual(zone_of, [0, -1, 0])
        self.assertEqual(zones[0]['count'], 2)

    def test_unknown_and_duplicate_are_rejected(self):
        from server.planbuild import _parse_zones

        with self.assertRaises(ValueError):
            _parse_zones('A区: Alpha, 不存在的名字', self.PORTALS)
        with self.assertRaises(ValueError):
            _parse_zones('A区: Alpha\nB区: Alpha', self.PORTALS)
        with self.assertRaises(ValueError):
            _parse_zones('A区: ', self.PORTALS)

    def test_allow_and_blocked_merge(self):
        from server.planbuild import _merge_zones, _parse_zones

        allow_of, allow = _parse_zones('A区: Alpha', self.PORTALS)
        block_of, blocked = _parse_zones('B区: Beta', self.PORTALS)
        zone_of, zones = _merge_zones(
            allow_of, allow, block_of, blocked, self.PORTALS)
        self.assertEqual(zone_of, [0, 1, -1])
        self.assertEqual(zones[0]['name'], 'A区')
        self.assertTrue(zones[1].get('strict'))
        self.assertFalse(zones[0].get('strict'))

    def test_allow_and_blocked_overlap_rejected(self):
        from server.planbuild import _merge_zones, _parse_zones

        allow_of, allow = _parse_zones('A区: Alpha', self.PORTALS)
        block_of, blocked = _parse_zones('A区: Beta', self.PORTALS)
        with self.assertRaises(ValueError):
            _merge_zones(allow_of, allow, block_of, blocked, self.PORTALS)
        block_of2, blocked2 = _parse_zones('B区: Alpha', self.PORTALS)
        with self.assertRaises(ValueError):
            _merge_zones(allow_of, allow, block_of2, blocked2, self.PORTALS)


class StartVerticesParseTest(unittest.TestCase):
    """指定顶点：名称/前缀解析、共有错误与坐标系校验。"""

    PORTALS = [
        {'i': 0, 'name': '冬季花架', 'lon': 0.0, 'lat': 0.0},
        {'i': 1, 'name': '五大连池', 'lon': 1000.0, 'lat': 0.0},
        {'i': 2, 'name': '山译阅海苑', 'lon': 0.0, 'lat': 1000.0},
        {'i': 3, 'name': '山译阅海苑·南门', 'lon': 500.0, 'lat': 500.0},
    ]

    def test_exact_names(self):
        got = _parse_start_vertices(
            '冬季花架, 五大连池, 山译阅海苑', self.PORTALS)
        self.assertEqual(got['triple'], (0, 1, 2))
        self.assertEqual(got['specified'], [0, 1, 2])
        self.assertEqual(got['added'], [])

    def test_unique_prefix_is_accepted(self):
        got = _parse_start_vertices(
            ['冬季', '五大', '山译阅海苑·南'], self.PORTALS)
        self.assertEqual(got['triple'], (0, 1, 3))

    def test_ambiguous_prefix_raises(self):
        with self.assertRaises(ValueError) as ctx:
            _parse_start_vertices('山译, 五大连池, 冬季花架', self.PORTALS)
        self.assertIn('多个匹配', str(ctx.exception))

    def test_wrong_count_raises(self):
        with self.assertRaises(ValueError):
            _parse_start_vertices('冬季花架, 五大连池', self.PORTALS)

    def test_single_mode_takes_one_and_completes(self):
        got = _parse_start_vertices('冬季花架', self.PORTALS, 'single')
        self.assertEqual(got['specified'], [0])
        self.assertEqual(got['triple'][0], 0)
        self.assertEqual(len(got['triple']), 3)
        self.assertEqual(len(got['added']), 2)
        with self.assertRaises(ValueError):
            _parse_start_vertices('冬季花架, 五大连池', self.PORTALS, 'single')

    def test_sector_mode_takes_exactly_one_anchor(self):
        got = _parse_start_vertices('山译阅海苑·南门', self.PORTALS, 'sector')
        self.assertEqual(got['specified'], [3])
        self.assertIsNone(got['triple'])
        self.assertEqual(got['added'], [])
        with self.assertRaises(ValueError):
            _parse_start_vertices('冬季花架, 五大连池', self.PORTALS, 'sector')

    def test_sector_mode_generates_fan_sectors_around_anchor(self):
        from server.app import GEN_MODES
        from server.maxfield.generator import Generator
        from server.maxfield.plan import Plan
        from server.maxfield.validate import validate_plan

        self.assertIn('sector', GEN_MODES)
        portals = []
        for iy in range(5):
            for ix in range(5):
                portals.append({
                    'name': 'P{0}_{1}'.format(ix, iy),
                    'lon': 121.50 + ix * 0.003,
                    'lat': 25.00 + iy * 0.003,
                    'keys': 0,
                    'sbul': False,
                })
        anchor = 12  # centre portal of the 5x5 grid
        plan = Plan(
            portals, field_strategy='sector', field_max_depth=3,
            field_start=[anchor], under_field_limit=2000, max_sbul=None)
        plan.pinned_start = True
        graph = Generator(plan).generate(0)
        self.assertGreaterEqual(graph.ap, 0, graph.graph.get('_reject'))
        roots = list(graph.firstgen_fields)
        self.assertGreaterEqual(len(roots), 8)
        for fld in roots:
            self.assertIn(anchor, fld.vertices)
        validation = validate_plan(
            graph, plan.portals_gno, plan.portals_dists, under_field_limit=2000)
        self.assertEqual(validation['violations'], [])
        self.assertEqual(validation['crossings'], [])

    def test_off_hull_start_vertex_warning(self):
        sel = _parse_start_vertices('山译阅海苑·南门', self.PORTALS, 'single')
        msg = _specified_off_hull_warning(self.PORTALS, sel, [0, 1, 2])
        self.assertIn('不在 portal 集合的凸包', msg)
        self.assertIn('山译阅海苑·南门', msg)
        self.assertIsNone(_specified_off_hull_warning(
            self.PORTALS, sel, [0, 1, 2, 3]))

    @staticmethod
    def _grid_text(n=4):
        lines = []
        for iy in range(n):
            for ix in range(n):
                lines.append('P{0}_{1}; {2},{3}'.format(
                    ix, iy, 25.0 + iy * 0.003, 121.5 + ix * 0.003))
        return '\n'.join(lines)

    def test_single_interior_vertex_auto_switches_to_sector(self):
        """单顶点模式的指定点位于凸包内时自动切换为扇区模式。"""
        params = {
            'mode': 'single', 'start_vertices': 'P1_1',
            'num_field_iterations': 10, 'num_cpus': 1,
            'output_csv': False, 'images': False, 'step_plots': False,
            'max_sbul': None,
        }
        result = run(self._grid_text(4), params)
        self.assertEqual(result['stats']['mode'], 'sector')
        self.assertEqual(result['meta']['params']['mode'], 'sector')
        self.assertTrue(any('自动切换为扇区多重' in w and 'P1_1' in w
                            for w in result['warnings']))
        self.assertTrue(any('指定锚点：P1_1' in w
                            for w in result['warnings']))
        anchor = next(p['i'] for p in result['portals']
                      if p['name'] == 'P1_1')
        self.assertTrue(any(anchor in f['vertices']
                            for f in result['fields']))

    def test_dual_interior_vertices_are_main_vertices(self):
        """双顶点模式允许指定凸包内点（作为主顶点，外层三角形自动选）。"""
        params = {
            'mode': 'dual', 'start_vertices': 'P1_1, P2_1',
            'num_field_iterations': 10, 'num_cpus': 1,
            'output_csv': False, 'images': False, 'step_plots': False,
            'max_sbul': 0,
        }
        result = run(self._grid_text(4), params)
        self.assertEqual(result['stats']['mode'], 'dual')
        self.assertTrue(any('外层起始三角形已改为自动从凸包选取' in w
                            and 'P1_1、P2_1' in w
                            for w in result['warnings']))
        self.assertTrue(any('主顶点' in w for w in result['warnings']))
        used = {i for f in result['fields'] for i in f['vertices']}
        for name in ('P1_1', 'P2_1'):
            idx = next(p['i'] for p in result['portals']
                       if p['name'] == name)
            self.assertIn(idx, used)
            self.assertTrue(any(
                l['o'] == idx or l['d'] == idx for l in result['links']))
        self.assertLessEqual(result['stats']['sbul_total'], 0)

    def test_triple_interior_vertex_is_allowed(self):
        params = {
            'mode': 'triple', 'start_vertices': 'P1_1',
            'num_field_iterations': 10, 'num_cpus': 1,
            'output_csv': False, 'images': False, 'step_plots': False,
            'max_sbul': 0,
        }
        result = run(self._grid_text(4), params)
        self.assertEqual(result['stats']['mode'], 'triple')
        self.assertTrue(any('主顶点' in w and 'P1_1' in w
                            for w in result['warnings']))
        idx = next(p['i'] for p in result['portals']
                   if p['name'] == 'P1_1')
        self.assertTrue(any(idx in f['vertices']
                            for f in result['fields']))

    def test_dual_mode_takes_one_or_two(self):
        one = _parse_start_vertices('冬季花架', self.PORTALS, 'dual')
        self.assertEqual(len(one['triple']), 3)
        self.assertEqual(one['triple'][1], 0)
        two = _parse_start_vertices('冬季花架, 五大连池', self.PORTALS, 'dual')
        self.assertEqual(two['specified'], [0, 1])
        self.assertEqual(two['triple'][1:], (0, 1))
        with self.assertRaises(ValueError):
            _parse_start_vertices('冬季花架, 五大连池, 山译阅海苑',
                                  self.PORTALS, 'dual')

    def test_triple_mode_takes_1_to_3(self):
        got = _parse_start_vertices('冬季花架, 五大连池', self.PORTALS, 'triple')
        self.assertEqual(len(got['triple']), 3)
        self.assertEqual(got['specified'], [0, 1])
        one = _parse_start_vertices('冬季花架', self.PORTALS, 'triple')
        self.assertEqual(len(one['triple']), 3)
        # Bamboo now accepts exactly 3 outer vertices (or blank = auto).
        got = _parse_start_vertices(
            '冬季花架, 五大连池, 山译阅海苑', self.PORTALS, 'bamboo')
        self.assertEqual(got['triple'], (0, 1, 2))
        with self.assertRaises(ValueError):
            _parse_start_vertices('冬季花架', self.PORTALS, 'bamboo')
        with self.assertRaises(ValueError):
            _parse_start_vertices('冬季花架, 五大连池', self.PORTALS, 'bamboo')

    def test_unknown_name_raises(self):
        with self.assertRaises(ValueError) as ctx:
            _parse_start_vertices('不存在, 五大连池, 冬季花架', self.PORTALS)
        self.assertIn('不是已知 portal 名', str(ctx.exception))

    def test_duplicate_names_raise(self):
        with self.assertRaises(ValueError) as ctx:
            _parse_start_vertices('冬季花架, 冬季花架, 五大连池', self.PORTALS)
        self.assertIn('必须是不同的 portal', str(ctx.exception))

    def test_portal_name_with_comma(self):
        portals = [
            {'i': 0, 'name': 'A, B', 'lon': 0.0, 'lat': 0.0},
            {'i': 1, 'name': '冬季花架', 'lon': 1000.0, 'lat': 0.0},
            {'i': 2, 'name': '五大连池', 'lon': 0.0, 'lat': 1000.0},
        ]
        got = _parse_start_vertices('A, B; 冬季花架, 五大连池', portals)
        self.assertEqual(got['specified'], [0, 1, 2])

    def test_collinear_vertices_raise(self):
        portals = [
            {'i': 0, 'name': 'A', 'lon': 0.0, 'lat': 0.0},
            {'i': 1, 'name': 'B', 'lon': 100.0, 'lat': 0.0},
            {'i': 2, 'name': 'C', 'lon': 200.0, 'lat': 0.0},
        ]
        with self.assertRaises(ValueError) as ctx:
            _parse_start_vertices('A, B, C', portals)
        self.assertIn('共线', str(ctx.exception))

    def test_empty_returns_none(self):
        self.assertIsNone(_parse_start_vertices('', self.PORTALS))
        self.assertIsNone(_parse_start_vertices(None, self.PORTALS))

    def test_api_rejects_bad_start_vertices(self):
        from fastapi.testclient import TestClient
        from server.app import create_app

        with TestClient(create_app(ROOT)) as client:
            res = client.post('/api/plan', json={
                'portals': self._example(),
                'params': {'start_vertices': '不存在, 五大连池, 冬季花架'},
            })
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn('指定顶点有误', res.text)

    @staticmethod
    def _example():
        try:
            with open(os.path.join(ROOT, 'examples', 'portal_sample.txt'),
                      encoding='utf-8') as fh:
                return fh.read()
        except OSError:
            return 'A; pll=38.0,-78.4\nB; pll=38.01,-78.41\nC; pll=38.02,-78.42'


class GatesParseTest(unittest.TestCase):

    def _portals(self):
        with open(EXAMPLE, encoding='utf-8') as handle:
            text = handle.read()
        portals, _warnings = parse_portal_text(text)
        return portals

    def test_unknown_name_raises(self):
        from server.planbuild import _parse_gates
        with self.assertRaises(ValueError) as ctx:
            _parse_gates('不存在的 portal', self._portals())
        self.assertIn('不是已知 portal 名', str(ctx.exception))

    def test_duplicate_gate_raises(self):
        from server.planbuild import _parse_gates
        with self.assertRaises(ValueError) as ctx:
            _parse_gates('The Kissing Stone, The Kissing Stone',
                         self._portals())
        self.assertIn('重复', str(ctx.exception))

    def test_too_many_gates_raises(self):
        from server.planbuild import _parse_gates
        with self.assertRaises(ValueError) as ctx:
            _parse_gates(', '.join(['The Kissing Stone'] * 11),
                         self._portals())
        self.assertIn('最多 10 个', str(ctx.exception))

    def test_empty_returns_no_gates(self):
        from server.planbuild import _parse_gates
        self.assertEqual(_parse_gates('', self._portals()), [])


class JobDaemonTest(unittest.TestCase):
    """A warm worker daemon is reused by consecutive jobs."""

    PORTALS = (
        'A; pll=38.02930,-78.47670\n'
        'B; pll=38.03000,-78.47800\n'
        'C; pll=38.02850,-78.47900\n'
        'D; pll=38.02780,-78.47750')

    def test_two_jobs_reuse_one_daemon(self):
        from server.jobs import JobManager

        tmp = tempfile.mkdtemp(prefix='maxfield-daemon-')
        self.addCleanup(shutil.rmtree, tmp, True)
        manager = JobManager(Path(ROOT), data_dir=Path(tmp))
        self.addCleanup(manager.close)
        states = []
        for _ in range(2):
            created = manager.create({
                'portals': self.PORTALS,
                'num_field_iterations': 2,
                'num_cpus': 1,
            })
            deadline = time.time() + 180
            state = created
            while time.time() < deadline:
                state = manager.get(created['id'])
                if state['state'] in ('done', 'failed', 'canceled'):
                    break
                time.sleep(0.2)
            self.assertEqual(state['state'], 'done',
                             state.get('error'))
            states.append(state)
        self.assertEqual(states[0]['stats']['ap'],
                         states[1]['stats']['ap'])


class JobIdTest(unittest.TestCase):
    def test_short_job_id_format(self):
        from server.jobs import _JOB_ID_RE, _new_job_id

        for _ in range(50):
            job_id = _new_job_id()
            self.assertEqual(len(job_id), 13)
            self.assertRegex(job_id, r'^\d{8}-[a-z0-9]{4}$')
            tail = job_id.split('-', 1)[1]
            self.assertTrue(any(c.isalpha() for c in tail), job_id)
            self.assertTrue(any(c.isdigit() for c in tail), job_id)
            self.assertTrue(_JOB_ID_RE.match(job_id), job_id)


class JobTimeoutTest(unittest.TestCase):
    """MAXFIELD_JOB_TIMEOUT: 默认 0=不限制；显式 timeout=0 不被环境覆盖。"""

    def _manager(self, **kw):
        from server.jobs import JobManager
        tmp = tempfile.mkdtemp(prefix='mf-timeout-')
        self.addCleanup(shutil.rmtree, tmp, True)
        mgr = JobManager(str(ROOT), data_dir=tmp, **kw)
        self.addCleanup(mgr.close)
        return mgr

    def test_default_no_limit(self):
        old = os.environ.pop('MAXFIELD_JOB_TIMEOUT', None)
        try:
            self.assertEqual(self._manager().timeout, 0.0)
        finally:
            if old is not None:
                os.environ['MAXFIELD_JOB_TIMEOUT'] = old

    def test_positive_env_value(self):
        old = os.environ.get('MAXFIELD_JOB_TIMEOUT')
        os.environ['MAXFIELD_JOB_TIMEOUT'] = '7200'
        try:
            self.assertEqual(self._manager().timeout, 7200.0)
        finally:
            if old is None:
                os.environ.pop('MAXFIELD_JOB_TIMEOUT', None)
            else:
                os.environ['MAXFIELD_JOB_TIMEOUT'] = old

    def test_explicit_zero_overrides_env(self):
        old = os.environ.get('MAXFIELD_JOB_TIMEOUT')
        os.environ['MAXFIELD_JOB_TIMEOUT'] = '7200'
        try:
            self.assertEqual(self._manager(timeout=0).timeout, 0.0)
        finally:
            if old is None:
                os.environ.pop('MAXFIELD_JOB_TIMEOUT', None)
            else:
                os.environ['MAXFIELD_JOB_TIMEOUT'] = old

if __name__ == '__main__':
    unittest.main()


class LinearAssignmentTest(unittest.TestCase):
    """线性路线多人分配：默认按路线分段，也可选轮流出 link。"""

    @staticmethod
    def _plan(n, depends=None):
        import numpy as np
        import networkx as nx

        class Fake:
            pass

        plan = Fake()
        plan.portals_dists = np.zeros((n, n))
        graph = nx.DiGraph()
        for i in range(n - 1):
            graph.add_edge(i, i + 1, order=i, depends=[])
        if depends:
            for edge, deps in depends.items():
                graph.edges[edge]['depends'] = list(deps)
        plan.graph = graph
        return plan

    def test_round_robin_agents(self):
        from server.planbuild import _linear_assignments
        ass = _linear_assignments(self._plan(7), 3, strategy='round_robin')
        self.assertEqual([a.get("agent") for a in ass], [0, 1, 2, 0, 1, 2])
        self.assertEqual([a.get("location") for a in ass], [0, 1, 2, 3, 4, 5])

    def test_route_strategy_contiguous_chunks(self):
        from server.planbuild import _linear_assignments
        ass = _linear_assignments(self._plan(7), 3)
        agents = [a['agent'] for a in ass]
        self.assertEqual(agents[0], 0)
        self.assertEqual(set(agents), {0, 1, 2})
        runs = [agents[0]]
        for a in agents[1:]:
            if a != runs[-1]:
                runs.append(a)
        self.assertEqual(len(runs), len(set(agents)))  # 每名探员一段连续
        self.assertEqual([a['location'] for a in ass], list(range(6)))

    def test_walk_uses_origins(self):
        import numpy as np
        from server.planbuild import _linear_assignments
        plan = self._plan(4)
        plan.portals_dists = np.zeros((4, 4))
        plan.portals_dists[0, 1] = 10.0
        ass = _linear_assignments(plan, 2, strategy='round_robin')
        self.assertEqual([a.get("agent") for a in ass], [0, 1, 0])
        # 第一条无步行；第二条从上一个 link 起点 0 走到起点 1（10 m），
        # 不是从终点 1 出发（那样会是 0 m）
        self.assertAlmostEqual(ass[0]["arrive"], 0.0, places=2)
        self.assertAlmostEqual(ass[0]["walk_m"], 0.0, places=2)
        self.assertAlmostEqual(ass[1]["walk_m"], 10.0, places=2)
        self.assertAlmostEqual(ass[1]["arrive"], 40.0, places=2)
        self.assertAlmostEqual(ass[2]["arrive"], 70.0, places=2)

    def test_route_strategy_waits_for_dependency(self):
        from server.planbuild import _linear_assignments
        depends = {(2, 3): [(0, 1)]}
        plan = self._plan(5, depends)
        ass = _linear_assignments(plan, 2)
        # 4 条 link 分两段（2/2）：探员 1 的第一条 link 依赖探员 0 的第一条
        self.assertEqual(ass[2]['agent'], 1)
        self.assertAlmostEqual(ass[0]['depart'], 30.0, places=2)
        self.assertAlmostEqual(ass[2]['arrive'], 30.0, places=2)
        self.assertAlmostEqual(ass[2]['depart'], 60.0, places=2)
        self.assertAlmostEqual(ass[3]['depart'], 90.0, places=2)

    def test_simultaneous_schedule_runs_parallel_and_keeps_deps(self):
        from server.planbuild import _simultaneous_assignments
        # 两条互不依赖的 link 用两名探员同时开工：30 秒完成而不是 60 秒。
        depends = {}
        plan = self._plan(4, depends)
        plan.num_agents = 2
        ass = _simultaneous_assignments(plan, 2, time_limit=0.2,
                                        seed=1)
        self.assertEqual(len(ass), 3)
        self.assertAlmostEqual(max(a['depart'] for a in ass[:2]), 30.0,
                               places=2)
        # 第三条依赖 link 排在依赖之后，全部 link 仍在结果里。
        self.assertAlmostEqual(ass[2]['depart'], 60.0, places=2)
        self.assertGreaterEqual(ass[2]['depart'], ass[0]['depart'])

    def test_simultaneous_portal_dependency(self):
        from server.planbuild import _simultaneous_assignments
        import numpy as np
        import networkx as nx

        class Fake:
            pass

        plan = Fake()
        plan.portals_dists = np.zeros((4, 4))
        graph = nx.DiGraph()
        graph.add_edge(0, 1, order=0, depends=[])
        graph.add_edge(0, 2, order=1, depends=[])
        graph.add_edge(1, 2, order=2, depends=[0])  # 依赖 portal 0 的出 link
        plan.graph = graph
        plan.num_agents = 2
        ass = _simultaneous_assignments(plan, 2, time_limit=0.2, seed=1)
        self.assertEqual(len(ass), 3)
        self.assertEqual(ass[-1]['location'], 1)
        self.assertEqual(ass[-1]['link'], 2)
        self.assertGreaterEqual(ass[-1]['depart'], 60.0)

    def test_simultaneous_uses_walk_pace(self):
        from server.planbuild import (_simultaneous_assignments,
                                      _walk_speed_mps)
        import numpy as np
        plan = self._plan(4)
        plan.portals_dists = np.zeros((4, 4))
        plan.portals_dists[0, 1] = 100.0
        plan.portals_dists[1, 0] = 100.0
        plan.portals_dists[1, 2] = 100.0
        plan.portals_dists[2, 1] = 100.0
        plan.portals_dists[0, 2] = 100.0
        plan.portals_dists[2, 0] = 100.0
        # Force the 0->1 -> 1->2 -> 2->3 dependency chain.
        plan.graph.edges[(1, 2)]['depends'] = [(0, 1)]
        plan.graph.edges[(2, 3)]['depends'] = [(1, 2)]
        plan.num_agents = 1
        self.assertAlmostEqual(_walk_speed_mps({'walk_pace': 20}),
                               1000.0 / 1200.0, places=6)
        ass = _simultaneous_assignments(
            plan, 1, walk_speed_mps=_walk_speed_mps({'walk_pace': 15}),
            time_limit=0.1, seed=1)
        # 100 m 配速 15 分钟/公里 => 90 s；第一条 30s 完成后再走 90s。
        self.assertAlmostEqual(ass[1]['walk_m'], 100.0, places=2)
        self.assertAlmostEqual(ass[1]['arrive'], 120.0, places=2)
        self.assertAlmostEqual(ass[1]['depart'], 150.0, places=2)

class MultiSolutionTest(unittest.TestCase):
    """多方案输出：按使用的 portal 集合区分方案，同一集合只保留最短耗时。"""

    PORTALS = (
        'A; 25.0330,121.5654\n'
        'B; 25.0478,121.5319\n'
        'C; 25.0330,121.5049\n'
        'D; 24.9936,121.5200\n'
        'E; 25.0600,121.5700\n'
        'F; 25.0200,121.5500')

    def test_run_multi_returns_distinct_portal_sets_and_subfolder_files(self):
        from server.planbuild import run_multi
        tmp = tempfile.mkdtemp(prefix='maxfield-multi-')
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(EXAMPLE, encoding='utf-8') as fh:
            portals = fh.read()
        result = run_multi(portals, {
            'mode': 'bamboo', 'layers': 3, 'bamboo_time_limit': 20,
            'num_cpus': 1, 'num_solutions': 3,
        }, outdir=tmp)
        solutions = result['solutions']
        self.assertEqual(len(solutions), 3)
        self.assertEqual(result['solution_count'], 3)
        self.assertEqual(result['solution_index'], 1)
        self.assertTrue(any('方案' in w for w in result['warnings']))
        from server.planbuild import _solution_portal_set, _solution_time_key
        sets = [_solution_portal_set(s) for s in solutions]
        self.assertEqual(len(set(sets)), 3)
        for s in solutions:
            self.assertEqual(s['stats']['used_portals'], len(_solution_portal_set(s)))
            self.assertEqual(s['stats']['ap_portals'],
                             1750 * s['stats']['used_portals'])
        times = [_solution_time_key(s)[0] for s in solutions]
        self.assertEqual(times, sorted(times))
        self.assertTrue(os.path.isdir(os.path.join(tmp, 'solutions', 'sol2')))
        self.assertTrue(os.path.isdir(os.path.join(tmp, 'solutions', 'sol3')))

    def test_dedupe_keeps_shortest_time_per_portal_set(self):
        from server.planbuild import _dedupe_solutions
        def sol(used, t):
            return {
                'links': [{'o': used[0], 'd': used[1]}],
                'fields': [], 'existing_links': [],
                'stats': {'build_time_s': t, 'ap': 1},
            }
        a = sol((0, 1), 30.0)
        b = sol((1, 0), 12.0)
        c = sol((0, 2), 20.0)
        out = _dedupe_solutions([a, b, c])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]['stats']['build_time_s'], 12.0)
        self.assertEqual(out[1]['stats']['build_time_s'], 20.0)

    def test_run_multi_progress_reports_candidate_not_solution(self):
        # Requesting 2 solutions allows up to 4 candidate attempts. Progress
        # must say "候选方案 i/4", not "方案 i" (which looked like solution 4).
        from server import planbuild
        progress = []
        calls = []

        def fake_run(portals_text, sub, progress=None, **kwargs):
            n = len(calls)
            calls.append(sub)
            if progress is not None:
                progress(0.5, 'generating field plans (500/1000)')
            link = {'o': 0, 'd': n + 1, 'order': 0}
            return {
                'portals': [{'name': 'p', 'lat': 0.0, 'lon': 0.0}] * 4,
                'links': [link], 'fields': [], 'existing_links': [],
                'params': dict(sub), 'warnings': [],
                'stats': {'build_time_s': float(10 + n), 'ap': 100.0,
                          'total_walk_m': 1.0, 'total_wait_s': 0.0},
            }

        with mock.patch.object(planbuild, 'run', side_effect=fake_run):
            result = planbuild.run_multi(
                self.PORTALS,
                {'mode': 'single', 'num_field_iterations': 1000,
                 'num_cpus': 1, 'num_solutions': 2},
                progress=lambda frac, msg: progress.append((frac, msg)))
        self.assertEqual(len(result['solutions']), 2)
        self.assertEqual(len(calls), 2)
        msgs = [msg for _frac, msg in progress]
        self.assertIn('候选方案 1/4（目标 2 个方案，已找到 0/2） · '
                      'generating field plans (500/1000)', msgs)
        self.assertIn('候选方案 2/4（目标 2 个方案，已找到 1/2） · '
                      'generating field plans (500/1000)', msgs)
        self.assertIn('方案已就绪（2/2）', msgs)
        self.assertTrue(all('candidate' not in m for m in msgs))

    def test_dedupe_keeps_same_portal_set_with_different_structure(self):
        from server.planbuild import _dedupe_solutions, _solution_plan_signature
        def sol(links, fields, t):
            return {
                'links': [{'o': o, 'd': d} for o, d in links],
                'fields': [{'vertices': list(v)} for v in fields],
                'existing_links': [],
                'stats': {'build_time_s': t, 'ap': 1},
            }
        a = sol([(0, 1), (1, 2)], [(0, 1, 2)], 30.0)
        b = sol([(0, 1), (0, 2)], [(0, 1, 2)], 25.0)
        b_dup = sol([(0, 2), (0, 1)], [(2, 1, 0)], 12.0)
        self.assertNotEqual(_solution_plan_signature(a),
                            _solution_plan_signature(b))
        self.assertEqual(_solution_plan_signature(b),
                         _solution_plan_signature(b_dup))
        out = _dedupe_solutions([a, b, b_dup])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]['stats']['build_time_s'], 12.0)
        self.assertEqual(out[1]['stats']['build_time_s'], 30.0)

    def test_run_multi_returns_requested_count_when_all_portals_used(self):
        from server.planbuild import (
            run_multi, _solution_plan_signature, _solution_portal_set,
        )
        with open(EXAMPLE, encoding='utf-8') as fh:
            portals = fh.read()
        result = run_multi(portals, {
            'mode': 'single', 'num_field_iterations': 30,
            'num_cpus': 1, 'num_solutions': 2, 'num_agents': 1,
        })
        solutions = result['solutions']
        self.assertEqual(len(solutions), 2)
        self.assertEqual(result['solution_count'], 2)
        sets = [_solution_portal_set(s) for s in solutions]
        self.assertEqual(len(sets[0]), len(sets[1]))
        self.assertNotEqual(_solution_plan_signature(solutions[0]),
                            _solution_plan_signature(solutions[1]))

    def test_api_rejects_bad_num_solutions(self):
        from fastapi.testclient import TestClient
        from server.app import create_app
        with TestClient(create_app(ROOT)) as client:
            res = client.post('/api/plan', json={
                'portals': self.PORTALS, 'params': {'num_solutions': 9}})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn('num_solutions', res.text)

    def test_no_time_limit_disables_bamboo_solver_budget(self):
        from server.planbuild import run
        captured = {}

        def fake_build(plan, **kw):
            captured.update(kw)
            raise RuntimeError('stop-after-capture')

        with mock.patch('server.planbuild.build_bamboo_plan', fake_build):
            with self.assertRaises(RuntimeError):
                run(self.PORTALS, {
                    'mode': 'bamboo', 'layers': 3,
                    'bamboo_time_limit': 120, 'no_time_limit': True,
                    'output_csv': False, 'images': False, 'step_plots': False,
                })
        self.assertEqual(captured.get('time_limit'), 0.0)

    def test_job_request_payload_for_reuse(self):
        import tempfile
        from pathlib import Path
        from server.jobs import JobManager

        with tempfile.TemporaryDirectory() as tmp:
            jobdir = Path(tmp) / 'jobs' / '20260101-000000-abcdef'
            jobdir.mkdir(parents=True)
            (jobdir / 'status.json').write_text(json.dumps({
                'id': jobdir.name, 'state': 'done', 'progress': 1.0,
                'message': 'done', 'created_at': 1.0, 'finished_at': 2.0,
                'stats': {}, 'warnings': [],
            }), encoding='utf-8')
            request = {
                'portals': 'A; 38.03,-78.47\nB; 38.04,-78.46\nC; 38.05,-78.45',
                'params': {'mode': 'bamboo', 'layers': 4, 'num_agents': 2},
                'num_portals': 3, 'started_at': 1.0,
            }
            (jobdir / 'request.json').write_text(
                json.dumps(request), encoding='utf-8')
            manager = JobManager(ROOT, data_dir=tmp)
            try:
                payload = manager.request_payload(jobdir.name)
                self.assertEqual(payload['portals'], request['portals'])
                self.assertEqual(payload['params']['num_agents'], 2)
                self.assertIsNone(manager.request_payload('20260101-000000-000000'))
            finally:
                manager.executor.shutdown(wait=False)

    def test_api_report_error_saves_diagnostic_bundle(self):
        import tempfile
        from pathlib import Path
        from fastapi.testclient import TestClient
        from server.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            jobdir = data_dir / 'jobs' / '20260101-000000-abcdef'
            jobdir.mkdir(parents=True)
            (jobdir / 'status.json').write_text(json.dumps({
                'id': jobdir.name, 'state': 'failed', 'progress': 0.5,
                'message': 'failed', 'error': 'boom',
                'created_at': 1.0, 'finished_at': 2.0,
            }), encoding='utf-8')
            (jobdir / 'request.json').write_text(json.dumps({
                'portals': 'A; 38.03,-78.47\nB; 38.04,-78.46',
                'params': {'mode': 'maximize'},
            }), encoding='utf-8')
            (jobdir / 'log.txt').write_text('some log line\n', encoding='utf-8')
            with mock.patch.dict(os.environ, {'MAXFIELD_DATA': tmp, 'MAXFIELD_PREWARM': '0'}):
                app = create_app(ROOT)
                with TestClient(app) as client:
                    payload = {
                        'portals_text': 'A; 38.03,-78.47\nB; 38.04,-78.46',
                        'params': {'mode': 'bamboo', 'layers': 4},
                        'error': '测试错误',
                        'client': {'user_agent': 'test-agent'},
                    }
                    res = client.post('/api/report-error', json=payload)
                    self.assertEqual(res.status_code, 200, res.text)
                    body = res.json()
                    self.assertTrue(body['ok'])
                    self.assertTrue(body['file'].startswith('data/reports/'))
                    report_file = data_dir / 'reports' / (body['report_id'] + '.json')
                    self.assertTrue(report_file.is_file())
                    report = json.loads(report_file.read_text(encoding='utf-8'))
                    self.assertEqual(report['error'], '测试错误')
                    self.assertEqual(report['portals_text'], payload['portals_text'])
                    self.assertEqual(report['params']['layers'], 4)
                    self.assertEqual(report['job_id'], jobdir.name)
                    self.assertEqual(report['job']['snapshot']['state'], 'failed')
                    self.assertIn('some log line', report['job']['snapshot']['log'])
                    self.assertEqual(report['client']['user_agent'], 'test-agent')
                    self.assertIn('version', report['server'])
                    self.assertNotIn('api_key', json.dumps(report).lower())
                    bad = client.post('/api/report-error', json={'portals_text': 42})
                    self.assertEqual(bad.status_code, 400)

    def test_api_report_error_rate_limits_flooding(self):
        import tempfile
        from pathlib import Path
        from fastapi.testclient import TestClient
        from server import app as app_module
        from server.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {'MAXFIELD_DATA': tmp, 'MAXFIELD_PREWARM': '0'}), \
                 mock.patch.object(app_module, 'MAX_REPORTS_PER_WINDOW', 2), \
                 mock.patch.object(app_module, 'REPORT_RATE_WINDOW', 60.0):
                with app_module._report_lock:
                    app_module._report_timestamps.clear()
                app = create_app(ROOT)
                with TestClient(app) as client:
                    payload = {'portals_text': 'A; 38.03,-78.47\nB; 38.04,-78.46',
                               'params': {'mode': 'maximize'}, 'error': 'flood'}
                    self.assertEqual(client.post('/api/report-error', json=payload).status_code, 200)
                    self.assertEqual(client.post('/api/report-error', json=payload).status_code, 200)
                    self.assertEqual(client.post('/api/report-error', json=payload).status_code, 429)

    def test_api_report_error_prunes_old_reports(self):
        import tempfile
        from pathlib import Path
        from fastapi.testclient import TestClient
        from server import app as app_module
        from server.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            with mock.patch.dict(os.environ, {'MAXFIELD_DATA': tmp, 'MAXFIELD_PREWARM': '0'}), \
                 mock.patch.object(app_module, 'MAX_REPORTS', 3), \
                 mock.patch.object(app_module, 'MAX_REPORTS_PER_WINDOW', 1000):
                with app_module._report_lock:
                    app_module._report_timestamps.clear()
                app = create_app(ROOT)
                with TestClient(app) as client:
                    payload = {'portals_text': 'A; 38.03,-78.47\nB; 38.04,-78.46',
                               'params': {'mode': 'maximize'}, 'error': 'prune'}
                    for _ in range(5):
                        res = client.post('/api/report-error', json=payload)
                        self.assertEqual(res.status_code, 200, res.text)
                    files = list((data_dir / 'reports').glob('*.json'))
                    self.assertLessEqual(len(files), 3)


class LinkOrientationTest(unittest.TestCase):
    """Direction optimisation for new links."""

    def _graph(self, edges, node_count=4):
        import networkx as nx
        g = nx.DiGraph()
        g.add_nodes_from(range(node_count))
        for i, (u, v, data) in enumerate(edges):
            attrs = {'order': i, 'reversible': True}
            attrs.update(data or {})
            g.add_edge(u, v, **attrs)
        return g

    def test_main_vertex_prefers_destination(self):
        import numpy as np
        from server.maxfield.orient import orient_links
        g = self._graph([(0, 1, None), (0, 2, None), (1, 2, None)])
        gno = np.array([[0., 0.], [10., 0.], [0., 10.], [9., 9.]])
        dists = (np.abs(gno[:, None, :] - gno[None, :, :]).sum(-1) * 100).astype(int)
        ok, reason = orient_links(
            g, gno, dists, under_field_limit=None, max_sbul=0,
            main_vertices=[0], key_count=[5, 5, 5, 5])
        self.assertTrue(ok, reason)
        self.assertEqual(g.in_degree(0), 2)
        self.assertEqual(g.out_degree(0), 0)

    def test_sbul_budget_is_enforced(self):
        import numpy as np
        from server.maxfield.orient import orient_links, sbul_used
        n = 11
        edges = [(0, i, {'reversible': False}) for i in range(1, n)]
        g = self._graph(edges, node_count=n)
        gno = np.array([[i * 10., 0.] for i in range(n)])
        dists = (np.abs(gno[:, None, :] - gno[None, :, :]).sum(-1) * 10).astype(int)
        ok, reason = orient_links(
            g, gno, dists, under_field_limit=None, max_sbul=0,
            main_vertices=[], key_count=[0] * n)
        self.assertFalse(ok)
        self.assertEqual(reason, 'sbul_limit')
        g2 = self._graph(edges, node_count=n)
        ok, reason = orient_links(
            g2, gno, dists, under_field_limit=None, max_sbul=1,
            main_vertices=[], key_count=[0] * n)
        self.assertTrue(ok, reason)
        self.assertEqual(g2.out_degree(0), 10)
        self.assertEqual(sbul_used(g2.out_degree(0)), 1)

    def test_flexible_links_stay_within_free_outdegree(self):
        import networkx as nx
        import numpy as np
        from server.maxfield.orient import orient_links
        n = 13
        edges = [(0, i, None) for i in range(1, n)]
        g = self._graph(edges, node_count=n)
        gno = np.array([[i * 10., 0.] for i in range(n)])
        dists = (np.abs(gno[:, None, :] - gno[None, :, :]).sum(-1) * 10).astype(int)
        ok, reason = orient_links(
            g, gno, dists, under_field_limit=None, max_sbul=0,
            main_vertices=[], key_count=[0] * n)
        self.assertTrue(ok, reason)
        self.assertEqual(g.number_of_edges(), 12)
        self.assertLessEqual(max(dict(g.out_degree()).values()), 8)
        # The undirected set of links is unchanged; only directions flip.
        expected = {frozenset(e[:2]) for e in edges}
        self.assertEqual({frozenset(e) for e in g.edges}, expected)

    def test_long_link_origin_under_prior_field_is_disallowed(self):
        import numpy as np
        from server.maxfield.orient import orient_links
        # Triangle (2,3,4) is completed by link (2,1) at order 0. Portal 0
        # lies inside it, so the long link (0,1) at order 1 must be thrown
        # from 1, not from 0.
        g = self._graph([
            (2, 1, {'reversible': False, 'fields': [[2, 3, 4]]}),
            (0, 1, {'reversible': True}),
        ], node_count=5)
        gno = np.array([[1., 1.], [20., 20.], [0., 0.], [10., 0.], [0., 10.]])
        dists = (np.abs(gno[:, None, :] - gno[None, :, :]).sum(-1) * 100).astype(int)
        if dists[0, 1] <= 2000:
            dists[0, 1] = dists[1, 0] = 3000
        ok, reason = orient_links(
            g, gno, dists, under_field_limit=2000, max_sbul=0,
            main_vertices=[1], key_count=[0] * 5)
        self.assertTrue(ok, reason)
        self.assertTrue(g.has_edge(1, 0))
        self.assertFalse(g.has_edge(0, 1))
        # Both endpoints inside a prior field: impossible.
        g2 = self._graph([
            (2, 1, {'reversible': False, 'fields': [[2, 3, 4]]}),
            (0, 1, {'reversible': True}),
        ], node_count=5)
        gno2 = np.array([[1., 1.], [2., 2.], [0., 0.], [10., 0.], [0., 10.]])
        dists2 = (np.abs(gno2[:, None, :] - gno2[None, :, :]).sum(-1) * 100).astype(int)
        dists2[0, 1] = dists2[1, 0] = 3000
        ok, reason = orient_links(
            g2, gno2, dists2, under_field_limit=2000, max_sbul=0,
            main_vertices=[], key_count=[0] * 5)
        self.assertFalse(ok)
        self.assertEqual(reason, 'under_field_too_long')

    def test_existing_links_keep_direction_and_consume_capacity(self):
        import numpy as np
        from server.maxfield.orient import orient_links
        g = self._graph([
            (0, 1, {'existing': True}),
            (0, 2, None),
        ], node_count=3)
        gno = np.array([[0., 0.], [10., 0.], [0., 10.]])
        dists = (np.abs(gno[:, None, :] - gno[None, :, :]).sum(-1) * 100).astype(int)
        ok, reason = orient_links(
            g, gno, dists, under_field_limit=None, max_sbul=0,
            main_vertices=[0], key_count=[0, 0, 0])
        self.assertTrue(ok, reason)
        self.assertTrue(g.has_edge(0, 1))
        self.assertTrue(g.has_edge(2, 0))
        self.assertEqual(g.out_degree(0), 1)
