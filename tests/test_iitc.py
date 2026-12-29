#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Tests for the IITC userscript import API and store."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from server.iitc_import import (IitcImportError, IitcImportStore,
                                build_portals_text, normalize_import)

ROOT = Path(__file__).resolve().parent.parent


class NormalizeTest(unittest.TestCase):
    def test_builds_native_portal_text_and_sanitizes_names(self):
        payload = {
            'portals': [
                {'name': 'A; #1\nline', 'lat': 25.033, 'lon': 121.5654,
                 'keys': 150, 'guid': 'g1', 'team': 'ENL', 'level': 8},
                {'name': '', 'lat': 25.0478, 'lng': 121.5319, 'keys': -3},
                {'lat': 'bad', 'lon': 1},
                'not-an-object',
            ],
            'shape': {'type': 'circle', 'radius': '120.456'},
            'source': 'iitc-userscript',
        }
        out = normalize_import(payload)
        self.assertEqual(out['count'], 2)
        self.assertEqual(out['rejected'], 2)
        self.assertEqual(out['shape'], {'type': 'circle', 'radius': 120.46})
        first, second = out['portals']
        self.assertEqual(first['name'], 'A, ＃1 line')
        self.assertEqual(first['keys'], 99)
        self.assertEqual(first['guid'], 'g1')
        self.assertEqual(first['level'], 8)
        self.assertEqual(second['name'], 'Portal 2')
        self.assertEqual(second['keys'], 0)
        self.assertNotIn('keys', build_portals_text([second]).split(';')[-1])
        self.assertEqual(
            out['portals_text'].splitlines(),
            ['A, ＃1 line; 25.0330000,121.5654000; keys=99',
             'Portal 2; 25.0478000,121.5319000'])

    def test_shape_polygon_and_defaults(self):
        out = normalize_import({
            'portals': [{'name': 'P', 'lat': 0, 'lon': 0}],
            'shape': {'type': 'polygon', 'ring': [[0, 0]]},
        })
        self.assertEqual(out['shape'], {'type': 'polygon'})
        self.assertEqual(out['source'], 'iitc')
        self.assertEqual(out['portals'][0]['keys'], 0)

    def test_rejects_bad_payloads(self):
        for payload in (None, [], {'portals': 'x'}, {'portals': []},
                        {'portals': [{'lat': 999, 'lon': 0}]},
                        {'portals': [{'name': 'P'}]}):
            with self.assertRaises(IitcImportError):
                normalize_import(payload)

    def test_lon_falls_back_to_lng(self):
        out = normalize_import({'portals': [
            {'name': 'X', 'lat': 1.5, 'lng': 2.5}]})
        self.assertEqual(out['portals'][0]['lon'], 2.5)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='maxfield-iitc-')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_persistence_latest_and_lookup(self):
        store = IitcImportStore(self.tmp)
        self.assertIsNone(store.latest())
        self.assertEqual(store.latest_id(), 0)
        one = store.add({'portals': [{'name': 'A', 'lat': 1, 'lon': 2}]})
        two = store.add({'portals': [{'name': 'B', 'lat': 3, 'lon': 4}]})
        self.assertEqual((one['id'], two['id']), (1, 2))
        self.assertIn('created_at', one)
        # a new store instance reads the same file
        again = IitcImportStore(self.tmp)
        self.assertEqual(again.latest_id(), 2)
        self.assertEqual(again.latest()['portals'][0]['name'], 'B')
        self.assertEqual(again.get(1)['portals'][0]['name'], 'A')
        self.assertIsNone(again.get(99))
        self.assertIsNone(again.get('1'))
        self.assertIsNone(again.get(True))
        data = json.loads((Path(self.tmp) / 'iitc_imports.json')
                          .read_text(encoding='utf-8'))
        self.assertEqual([item['id'] for item in data['items']], [2, 1])

    def test_keeps_most_recent_fifty(self):
        store = IitcImportStore(self.tmp)
        for i in range(55):
            store.add({'portals': [{'name': 'P%d' % i, 'lat': 1, 'lon': 2}]})
        data = store._read()
        self.assertEqual(data['last_id'], 55)
        self.assertEqual(len(data['items']), 50)
        self.assertEqual(data['items'][0]['id'], 55)
        self.assertEqual(data['items'][-1]['id'], 6)


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='maxfield-iitc-api-')
        self.saved = {key: os.environ.get(key)
                      for key in ('MAXFIELD_DATA', 'MAXFIELD_PREWARM')}
        os.environ['MAXFIELD_DATA'] = self.tmp
        os.environ['MAXFIELD_PREWARM'] = '0'

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def app_client(self):
        from fastapi.testclient import TestClient
        from server.app import create_app
        return TestClient(create_app(ROOT))

    def test_post_latest_get_and_cors(self):
        with self.app_client() as client:
            empty = client.get('/api/iitc/import/latest')
            self.assertEqual(empty.status_code, 200)
            self.assertEqual(empty.json(), {'id': 0, 'import': None})
            res = client.post('/api/iitc/import', json={
                'portals': [
                    {'name': 'Foo; Bar', 'lat': 25.033, 'lon': 121.5654,
                     'keys': 2, 'guid': 'a'},
                    {'name': 'Bad', 'lat': 999, 'lon': 0},
                ],
                'shape': {'type': 'polygon'},
            }, headers={
                'Origin': 'https://intel.ingress.com',
                'Access-Control-Request-Private-Network': 'true',
            })
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertTrue(body['ok'])
            self.assertEqual(body['id'], 1)
            self.assertEqual(body['count'], 1)
            self.assertEqual(body['rejected'], 1)
            self.assertEqual(body['portals_text'],
                             'Foo, Bar; 25.0330000,121.5654000; keys=2')
            self.assertEqual(res.headers.get('access-control-allow-origin'), '*')
            self.assertEqual(
                res.headers.get('access-control-allow-private-network'), 'true')

            latest = client.get('/api/iitc/import/latest').json()
            self.assertEqual(latest['id'], 1)
            self.assertEqual(latest['import']['portals'][0]['guid'], 'a')
            self.assertEqual(latest['import']['shape'], {'type': 'polygon'})

            # after=<current latest> means "nothing new"
            unchanged = client.get('/api/iitc/import/latest?after=1').json()
            self.assertEqual(unchanged, {'id': 1})
            self.assertNotIn('import', unchanged)
            older = client.get('/api/iitc/import/latest?after=0').json()
            self.assertIn('import', older)

            one = client.get('/api/iitc/import/1')
            self.assertEqual(one.status_code, 200)
            self.assertEqual(one.json()['import']['portals_text'],
                             body['portals_text'])
            self.assertEqual(client.get('/api/iitc/import/99').status_code, 404)

    def test_bad_requests_and_preflight(self):
        with self.app_client() as client:
            bad = client.post('/api/iitc/import', json={'portals': []})
            self.assertEqual(bad.status_code, 400)
            self.assertIn('没有可用的 portal', bad.json()['detail'])
            pre = client.options('/api/iitc/import', headers={
                'Origin': 'https://intel.ingress.com',
                'Access-Control-Request-Method': 'POST',
                'Access-Control-Request-Headers': 'content-type',
                'Access-Control-Request-Private-Network': 'true',
            })
            self.assertEqual(pre.status_code, 204)
            self.assertEqual(pre.headers.get('access-control-allow-origin'), '*')
            self.assertIn('POST', pre.headers.get('access-control-allow-methods'))
            self.assertEqual(
                pre.headers.get('access-control-allow-private-network'), 'true')
            # CORS headers are scoped to /api/iitc/* only
            other = client.get('/api/health', headers={
                'Origin': 'https://intel.ingress.com'})
            self.assertIsNone(other.headers.get('access-control-allow-origin'))

    def test_static_userscript_is_served(self):
        with self.app_client() as client:
            res = client.get('/static/iitc-maxfield.user.js')
            self.assertEqual(res.status_code, 200)
            self.assertIn('Update to Maxfield', res.text)
            self.assertIn('/api/iitc/import', res.text)


if __name__ == '__main__':
    unittest.main()
