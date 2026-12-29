#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
IITC -> Maxfield portal import store.

The browser userscript (static/iitc-maxfield.user.js) POSTs portals collected
from the IITC map to ``/api/iitc/import``.  Records are kept in a small JSON
file so the Maxfield web UI can pick the newest upload up automatically.
"""

import datetime
import json
import math
import os
import threading
import uuid
from pathlib import Path


MAX_PORTALS = 5000
MAX_NAME_LEN = 200
MAX_ITEMS = 50


class IitcImportError(ValueError):
    """Invalid IITC import payload."""


def _clean_name(value, index):
    name = value if isinstance(value, str) else ''
    name = name.replace('\r', ' ').replace('\n', ' ').strip()
    # maxfield's portal parser splits on ";" and treats "#" specially.
    name = name.replace(';', ',').replace('#', '＃')
    name = ' '.join(name.split())
    if not name:
        name = 'Portal {0}'.format(index + 1)
    return name[:MAX_NAME_LEN]


def _coord(value, name, low, high):
    if isinstance(value, bool):
        raise IitcImportError('{0} 必须是数值'.format(name))
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise IitcImportError('{0} 必须是数值'.format(name))
    if not math.isfinite(number) or number < low or number > high:
        raise IitcImportError('{0} 超出范围 [{1}, {2}]'.format(name, low, high))
    return number


def _keys(value):
    if value is None or value == '':
        return 0
    if isinstance(value, bool):
        return 0
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return 0
    return max(0, min(number, 99))


def _shape(value):
    if not isinstance(value, dict):
        return None
    kind = str(value.get('type') or '').strip().lower()
    if kind == 'circle':
        out = {'type': 'circle'}
        try:
            out['radius'] = round(float(value.get('radius') or 0), 2)
        except (TypeError, ValueError):
            out['radius'] = 0
        return out
    if kind == 'polygon':
        return {'type': 'polygon'}
    return None


def build_portals_text(portals):
    """Convert normalized portals into Maxfield's native portal-list text."""
    lines = []
    for portal in portals:
        parts = [portal['name'],
                 '{0:.7f},{1:.7f}'.format(portal['lat'], portal['lon'])]
        if portal.get('keys'):
            parts.append('keys={0}'.format(portal['keys']))
        lines.append('; '.join(parts))
    return '\n'.join(lines)


def normalize_import(payload):
    """Validate and normalize an IITC import payload.

    Returns a record without ``id``/``created_at`` (filled in by the store).
    """
    if not isinstance(payload, dict):
        raise IitcImportError('请求格式错误')
    raw_portals = payload.get('portals')
    if not isinstance(raw_portals, list):
        raise IitcImportError('portals 必须是数组')
    if len(raw_portals) > MAX_PORTALS:
        raise IitcImportError('portal 数量过多（上限 {0}）'.format(MAX_PORTALS))
    portals = []
    rejected = 0
    for index, item in enumerate(raw_portals):
        if not isinstance(item, dict):
            rejected += 1
            continue
        try:
            lat = _coord(item.get('lat'), 'lat', -90.0, 90.0)
            lon_value = item.get('lon', item.get('lng'))
            lon = _coord(lon_value, 'lon', -180.0, 180.0)
        except IitcImportError:
            rejected += 1
            continue
        entry = {
            'name': _clean_name(item.get('name'), index),
            'lat': round(lat, 7),
            'lon': round(lon, 7),
            'keys': _keys(item.get('keys')),
        }
        for optional in ('guid', 'team', 'level'):
            value = item.get(optional)
            if value is not None and isinstance(value, (str, int, float)) \
                    and not isinstance(value, bool):
                entry[optional] = value if optional != 'level' else int(value)
        portals.append(entry)
    if not portals:
        raise IitcImportError('没有可用的 portal（需要 lat/lon 数值）')
    return {
        'portals': portals,
        'portals_text': build_portals_text(portals),
        'count': len(portals),
        'rejected': rejected,
        'shape': _shape(payload.get('shape')),
        'source': str(payload.get('source') or 'iitc')[:80],
    }


def _write_json_atomic(path, data):
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                   encoding='utf-8')
    os.replace(str(tmp), str(path))


class IitcImportStore:
    """Tiny persistent, newest-first store for IITC uploads."""

    def __init__(self, data_dir):
        self.path = Path(data_dir) / 'iitc_imports.json'
        self._lock = threading.Lock()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('items'), list):
                return {'last_id': int(data.get('last_id') or 0),
                        'items': data['items']}
        except (OSError, ValueError, TypeError):
            pass
        return {'last_id': 0, 'items': []}

    def add(self, payload):
        record = normalize_import(payload)
        with self._lock:
            data = self._read()
            data['last_id'] = int(data.get('last_id') or 0) + 1
            now = datetime.datetime.now().astimezone().isoformat(timespec='seconds')
            record = dict(record)
            record['id'] = data['last_id']
            record['created_at'] = now
            data['items'].insert(0, record)
            data['items'] = data['items'][:MAX_ITEMS]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _write_json_atomic(self.path, data)
            return record

    def latest_snapshot(self):
        """Return ``(last_id, newest_item)`` from one consistent read."""
        with self._lock:
            data = self._read()
            return int(data.get('last_id') or 0), (
                data['items'][0] if data['items'] else None)

    def latest(self):
        return self.latest_snapshot()[1]

    def get(self, import_id):
        if isinstance(import_id, bool) or not isinstance(import_id, int):
            return None
        for item in self._read()['items']:
            if item.get('id') == import_id:
                return item
        return None

    def latest_id(self):
        return self.latest_snapshot()[0]
