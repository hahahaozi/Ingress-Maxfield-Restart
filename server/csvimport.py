"""
CSV import for portal lists.

People export portal lists from many places, so this module is deliberately
tolerant.  It understands:

* ``name,lat,lon`` and ``name,latitude,longitude`` / ``lng`` / ``lon``
  style files (the usual spreadsheets);
* ``name,intel_url`` files (the upstream ``maxfield`` CSV format) and
  ``name,pll`` style cells;
* a single ``coordinates`` / ``position`` column holding ``lat,lon``;
* header-less files whose first three fields are name/latitude/longitude;
* full portal-statistics dumps (guid, level, team, health, resonators,
  shields, mods, owner, links, fields, AP, ...) -- the ``portals-list.csv``
  layout produced by Chinese Ingress statistics tools.  Those files do not
  contain coordinates at all, so they cannot be planned; in that case a
  clear error message is raised instead of silently producing garbage.

The importer normalises everything into the line format understood by
:func:`maxfield.parse_portal_text`:

    Name; lat,lon; keys; SBUL
"""

import csv
import io
import re

from .maxfield.maxfield import PortalParseError, parse_portal_text

# Guards against accidental giant uploads.
MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_PORTALS = 5000

_NAME_KEYS = {
    'name', 'portalname', 'portal', 'title', 'portal title',
    '名称', '名字', 'portal名称',
    'ポータル名', 'ポータル', '名前',
}
_LAT_KEYS = {'lat', 'latitude', '纬度', '北纬', '緯度'}
_LON_KEYS = {'lon', 'lng', 'long', 'longitude', '经度', '东经', '経度'}
_COORD_KEYS = {
    'coord', 'coords', 'coordinates', 'coordinate', 'position',
    'latlon', 'latlng', 'll', '坐标', '位置', '座標',
}
_INTEL_KEYS = {
    'intel', 'intelurl', 'intel link', 'intellink', 'url', 'link',
    'portalurl', 'portal url', '链接', 'intel链接', 'リンク',
}
_KEYS_KEYS = {'keys', 'key', '钥匙', 'key数', 'キー', '鍵'}
_SBUL_KEYS = {'sbul', 'bul', 'sbulflag', 'scout'}
_MORE_KEYS = {'morekeys', 'mk', 'morekey', '多key', 'マルチキー'}

_HEADER_FIELDS = [
    ('name', _NAME_KEYS),
    ('lat', _LAT_KEYS),
    ('lon', _LON_KEYS),
    ('coord', _COORD_KEYS),
    ('intel', _INTEL_KEYS),
    ('keys', _KEYS_KEYS),
    ('sbul', _SBUL_KEYS),
    ('more_keys', _MORE_KEYS),
]

_SEMICOLON_RE = re.compile(r'[;#]')
_PLL_COORD_RE = re.compile(
    r'pll=\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)', re.I)

# Common header words across the supported source languages.  A legacy
# encoding detector can otherwise not tell pure-kanji Shift_JIS from GBK
# (both byte streams decode to ideographs); seeing a real header like
# ``緯度,経度`` or ``名称,纬度`` is a strong, cheap signal.
_HEADER_HINT_WORDS = (
    'ポータル名', 'ポータル', '名前', '緯度', '経度', '座標', 'リンク',
    'キー', '鍵', 'マルチキー', '名称', '名字', '纬度', '经度', '坐标',
    '位置', '链接', '钥匙', '多key',
)

# High-frequency Han characters (Chinese + Japanese names, places and common
# portal words).  Used only to break ties between legacy encodings: mojibake
# usually turns into rare ideographs, while real names stay in this set.
_COMMON_HAN = (
    '的一是不了人我在有他这为之大来以个中上们到说国和地也子时道出而要于'
    '就下得可你年生自会那后能对着事其里所去行过家十用发天如然作方成者多'
    '日都三小军二无同么经法当起与好看学进种将还分此心前面又定见只主没公'
    '从门安门故宫王府井上海北京广州深圳成都杭州南京武汉西安重庆天津苏州'
    '长沙郑州东莞莞佛佛山宁波无锡门厦门福州合肥昆明济南南青岛大连沈阳哈尔滨'
    '长春春石家庄庄太原原南昌昌贵阳阳兰州州乌鲁木齐海口口南宁宁银川川西宁'
    '香港澳门台北北高雄雄台中中台南南新北北桃园园中正大安信义万华山中中正'
    '松山内湖士林北投文山南港大同中区和歌歌山大大阪京都东京横浜名古屋福冈'
    '札幌仙台广岛神户奈良镰仓浅草新宿涉谷池袋上野东京站大阪城通天阁道顿堀'
    '京都站金阁寺清水寺富士山横浜站纬度经度名名前前ポータルキー座標リンク'
    '鍵緯度経度選選択線路路公園園区區駅駅口出入口入口中心广场广场站前商店街'
)


def decode_bytes(raw):
    """Decode an uploaded CSV (UTF-8, UTF-8 with BOM, Japanese, GBK, GB18030)."""
    if isinstance(raw, str):
        return raw.lstrip('\ufeff')
    for encoding in ('utf-8-sig', 'utf-8'):
        try:
            return raw.decode(encoding).lstrip('\ufeff')
        except UnicodeDecodeError:
            continue
    # Legacy encodings can often decode the same bytes into different text
    # (e.g. Shift_JIS bytes are also valid GB18030).  Score candidates by how
    # much natural Japanese/Chinese text they yield, so a Shift_JIS/CP932 file
    # with kana is not silently turned into Chinese mojibake.
    candidates = []
    # Keep GB family first so a tie (e.g. pure-kanji text where both decode to
    # ideographs) stays with the existing Chinese behaviour; text with kana
    # gets extra points above and wins for Japanese encodings.
    for encoding in ('gb18030', 'gbk', 'cp932', 'shift_jis', 'euc_jp'):
        try:
            text = raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        score = 0
        for ch in text:
            code = ord(ch)
            if 0x3040 <= code <= 0x30FF:  # hiragana / katakana
                score += 6
            elif 0x4E00 <= code <= 0x9FFF:
                score += 2
                if ch in _COMMON_HAN:
                    score += 2
            elif 0xFF01 <= code <= 0xFF60:  # full-width punctuation
                score += 1
            elif code < 32 and ch not in '\r\n\t':
                score -= 8
            elif ch == '\ufffd':
                score -= 8
        for word in _HEADER_HINT_WORDS:
            if word in text:
                score += 50
        candidates.append((score, encoding, text))
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][2].lstrip('\ufeff')
    try:
        return raw.decode('latin-1').lstrip('\ufeff')
    except Exception:
        pass
    return raw.decode('utf-8', 'replace').lstrip('\ufeff')


def _norm(value):
    """Normalise a header cell for lookup."""
    return re.sub(r'[\s_\-]+', '', str(value or '').strip().lower())


def _sniff_delimiter(text):
    sample = text[:8192]
    try:
        return csv.Sniffer().sniff(sample, delimiters=',;\t|').delimiter
    except csv.Error:
        return ','


def _find_columns(header):
    """Map column indexes to semantic fields (first match wins)."""
    columns = {}
    for index, cell in enumerate(header):
        key = _norm(cell)
        if not key:
            continue
        for field, keys in _HEADER_FIELDS:
            if field not in columns and key in keys:
                columns[field] = index
                break
    return columns


def _float(value):
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if number != number or number in (float('inf'), float('-inf')):
        return None
    return number


def _parse_coord_pair(cell):
    """Parse ``38.03,-78.47`` (also with spaces) into (lat, lon)."""
    parts = re.split(r'[,;\s]+', str(cell or '').strip())
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return None
    lat = _float(parts[0])
    lon = _float(parts[1])
    if lat is None or lon is None:
        return None
    return lat, lon


def _intel_has_coords(cell):
    return _PLL_COORD_RE.search(str(cell or '')) is not None


# ---------------------------------------------------------------------------
# Header-less layout detection
#
# Exports are not always well-labelled: some tools dump
# ``guid, name, lat, lon`` (with or without a header row), some dump
# ``name, pll`` cells.  When no header columns are recognised, sniff the
# data itself: find a column pair whose values are plausible latitudes and
# longitudes and pick the most name-like remaining column.
# ---------------------------------------------------------------------------

_HEXISH_RE = re.compile(r'^[0-9a-f]{16,}(?:\.\d+)?$', re.I)


def _plausible_lat(value):
    return value is not None and -90.0 <= value <= 90.0


def _plausible_lon(value):
    return value is not None and -180.0 <= value <= 180.0


def _looks_like_name(value):
    text = str(value or '').strip().strip('"').strip("'")
    if not text:
        return False
    if _HEXISH_RE.match(text):
        return False
    if _float(text) is not None:
        return False
    return any(ch.isalpha() or '\u4e00' <= ch <= '\u9fff' for ch in text)


def _name_column(rows, excluded):
    """Pick the most name-like column outside ``excluded`` (indexes)."""
    if not rows:
        return 0
    width = max(len(row) for row in rows)
    best = None
    for index in range(width):
        if index in excluded:
            continue
        values = [row[index] for row in rows if index < len(row)]
        if not values:
            continue
        hits = sum(1 for v in values if _looks_like_name(v))
        if hits and hits >= len(values) * 0.5:
            return index
        if best is None and hits:
            best = index
    return best if best is not None else 0


def _detect_columns(rows):
    """Guess ``{'name': .., 'lat': .., 'lon': ..}`` (or ``coord``) from data.

    Returns ``None`` when no plausible coordinate layout is found.
    """
    sample = [row for row in rows[:12] if row]
    if not sample:
        return None
    width = max(len(row) for row in sample)

    # Single column holding "lat,lon".
    for index in range(width):
        pairs = []
        decimal_hits = 0
        for row in sample:
            if index >= len(row):
                continue
            raw = row[index]
            pair = _parse_coord_pair(raw)
            if pair is not None and _plausible_lat(pair[0]) and _plausible_lon(pair[1]):
                if '.' in str(raw):
                    decimal_hits += 1
                pairs.append(pair)
        if pairs and decimal_hits >= max(2, len(sample) * 0.8):
            excluded = {index}
            return {'name': _name_column(sample, excluded), 'coord': index}

    # Two numeric columns; vote on orientation so "lon,lat" works too.
    # Real coordinates carry a decimal point; requiring one keeps integer
    # statistics columns (level, team, AP, keys, ...) from looking like geo
    # coordinates.
    candidates = []
    for lat_col in range(width):
        for lon_col in range(width):
            if lat_col == lon_col:
                continue
            normal = swapped = 0
            decimal_hits = 0
            for row in sample:
                if lat_col >= len(row) or lon_col >= len(row):
                    continue
                a = _float(row[lat_col])
                b = _float(row[lon_col])
                if a is None or b is None:
                    continue
                if _plausible_lat(a) and _plausible_lon(b):
                    normal += 1
                elif _plausible_lat(b) and _plausible_lon(a):
                    swapped += 1
                else:
                    continue
                if '.' in str(row[lat_col]) or '.' in str(row[lon_col]):
                    decimal_hits += 1
            valid = normal + swapped
            if valid < max(2, len(sample) * 0.8):
                continue
            if decimal_hits < max(2, len(sample) * 0.8):
                continue
            if swapped > normal:
                candidates.append((valid, abs(lon_col - lat_col), lat_col, lon_col, True))
            else:
                candidates.append((valid, abs(lon_col - lat_col), lat_col, lon_col, False))
    if not candidates:
        return None
    candidates.sort(key=lambda c: (-c[0], c[1], c[2], c[3]))
    valid, _, lat_col, lon_col, swapped = candidates[0]
    if swapped:
        lat_col, lon_col = lon_col, lat_col
    excluded = {lat_col, lon_col}
    return {'name': _name_column(sample, excluded), 'lat': lat_col, 'lon': lon_col}


def _format_portal(name, lat, lon, keys, sbul, more_keys=False):
    """Build one canonical portal line for ``parse_portal_text``."""
    name = _SEMICOLON_RE.sub(' ', str(name or '')).strip()
    if not name:
        name = 'Portal'
    line = '{0}; {1!r},{2!r}'.format(name, float(lat), float(lon))
    if keys:
        line += '; {0}'.format(int(keys))
    if sbul:
        line += '; SBUL'
    if more_keys:
        line += '; MK'
    return line


def _portal_import_result(portals, warnings, min_portals):
    """Shared validation/result builder for CSV and portal-text imports."""
    if len(portals) > MAX_CSV_PORTALS:
        raise ValueError('CSV 里的 portal 超过 {0} 个上限'.format(MAX_CSV_PORTALS))
    if min_portals < 1:
        min_portals = 1
    if len(portals) < min_portals:
        if min_portals == 3:
            raise ValueError(
                'CSV 里只解析出 {0} 个唯一 portal，至少需要 3 个才能规划'.format(
                    len(portals)))
        raise ValueError(
            'CSV 里只解析出 {0} 个唯一 portal，至少需要 {1} 个'.format(
                len(portals), min_portals))
    canonical = '\n'.join(
        _format_portal(p['name'], p['lat'], p['lon'], p['keys'], p['sbul'],
                       p.get('more_keys', False))
        for p in portals)
    return {
        'portals_text': canonical,
        'count': len(portals),
        'warnings': warnings,
        'names': [p['name'] for p in portals[:5]],
    }


def parse_portal_csv(source, filename='', min_portals=3):
    """Convert a CSV export into portal text.

    Parameters
    ----------
    source : bytes | str
        Raw file content.
    filename : str
        Used in warnings / error messages.

    Returns
    -------
    dict with keys ``portals_text``, ``count``, ``warnings`` and
    ``names`` (first five portal names, for UI feedback).

    Raises
    ------
    ValueError
        When the file cannot be understood or carries no coordinates.
    """
    text = decode_bytes(source)
    if len(text.encode('utf-8', 'ignore')) > MAX_CSV_BYTES:
        raise ValueError('文件太大（最大 {0} MB）'.format(MAX_CSV_BYTES // (1024 * 1024)))
    if not text.strip():
        raise ValueError('文件是空的')

    # Portal text is also accepted here: canonical lines
    # ``Name; lat,lon; keys; SBUL`` (used by the replacement dialog),
    # Intel URL lists and ``pll=`` lines.  A real CSV never contains ';'
    # or 'pll='/'intel.ingress' tokens in a form the line parser accepts,
    # so a failed line-parse simply falls through to the CSV importer.
    low = text.lower()
    if (';' in text) or ('pll=' in low) or ('intel.ingress' in low):
        try:
            direct_portals, direct_warnings = parse_portal_text(
                text, filename or 'CSV 导入')
        except PortalParseError:
            direct_portals = None
        if direct_portals is not None:
            return _portal_import_result(
                direct_portals, direct_warnings, min_portals)

    delimiter = _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        raise ValueError('文件是空的')

    columns = _find_columns(rows[0])
    has_header = bool(columns)
    data_rows = rows[1:] if has_header else rows

    has_coords = (
        ('lat' in columns and 'lon' in columns) or
        'coord' in columns or
        'intel' in columns
    )
    if not has_coords:
        # Header-less layout: sniff the data cells themselves
        # (e.g. guid,name,lat,lon dumps or "name; lat,lon" exports).
        detected = _detect_columns(rows)
        if detected is not None:
            columns = detected
            data_rows = rows
            has_header = False
            has_coords = True
        else:
            names = []
            for row in data_rows[:5]:
                if row:
                    pos = columns.get('name', 0)
                    names.append(row[pos].strip() if pos < len(row) else '')
            joined = '、'.join(n for n in names if n) or '（无）'
            detected_cols = '、'.join(h for h in rows[0] if h.strip()) or '（无法识别表头）'
            raise ValueError(
                'CSV 里没有可用的经纬度：既没有 lat/lon（或 latitude/longitude、'
                'coordinates）列，也没有 Intel URL 列，也无法从数据里识别出'
                '「名称 + 经纬度」列（如 name,lat,lon 或 guid,name,lat,lon）。'
                '识别到的首行列：{0}。前几个 portal：{1}。'
                '请导出带经纬度的 CSV（例如 name,lat,lon），'
                '或在文件里补一列 "lat,lon"。'.format(detected_cols, joined))

    lines = []
    warnings = []
    for index, row in enumerate(data_rows, start=2 if has_header else 1):
        if not row:
            continue

        def cell(field):
            pos = columns.get(field)
            if pos is None or pos >= len(row):
                return ''
            return row[pos].strip()

        name = cell('name')
        if not name:
            # Fall back to the first column so files with only
            # "lat,lon" columns still produce usable names.
            name = row[0].strip() if row else ''

        lat = lon = None
        if 'lat' in columns and 'lon' in columns:
            lat = _float(cell('lat'))
            lon = _float(cell('lon'))
            if lat is None or lon is None:
                warnings.append(
                    '第 {0} 行坐标无效（{1!r}, {2!r}），已跳过'.format(
                        index, cell('lat'), cell('lon')))
                continue
        elif 'coord' in columns:
            pair = _parse_coord_pair(cell('coord'))
            if pair is None:
                warnings.append(
                    '第 {0} 行坐标无效（{1!r}），已跳过'.format(
                        index, cell('coord')))
                continue
            lat, lon = pair
        elif 'intel' in columns:
            url = cell('intel')
            if not url:
                warnings.append('第 {0} 行缺少 Intel URL，已跳过'.format(index))
                continue
            if not _intel_has_coords(url):
                # Some exports store plain "lat,lon" in the URL column.
                pair = _parse_coord_pair(url)
                if pair is not None:
                    lat, lon = pair
                else:
                    # Intel URLs contain commas, so a CSV that did not
                    # quote them gets split across cells; glue the row
                    # back together and look for pll= there.
                    joined = ','.join(row[columns['intel']:])
                    match = _PLL_COORD_RE.search(joined)
                    if match is None:
                        warnings.append(
                            '第 {0} 行的链接里没有坐标（pll=...），已跳过'.format(index))
                        continue
                    lat = float(match.group(1))
                    lon = float(match.group(2))
                    warnings.append(
                        '第 {0} 行 Intel URL 含逗号被拆成多列，已按坐标导入'.format(
                            index))
            else:
                safe_url = re.sub(r'[;#]', '', url)
                lines.append('{0}; {1}'.format(
                    _SEMICOLON_RE.sub(' ', name) or 'Portal', safe_url))
                continue

        keys = 0
        keys_cell = cell('keys')
        if keys_cell:
            if re.fullmatch(r'\d+', keys_cell):
                keys = int(keys_cell)
            else:
                warnings.append(
                    '第 {0} 行 key 数量 {1!r} 不是数字，按 0 处理'.format(
                        index, keys_cell))
        sbul_cell = cell('sbul')
        sbul = _norm(sbul_cell) in {
            'sbul', 'bul', 'sbulflag', '1', 'yes', 'true', 'y', '是',
        } if sbul_cell else False
        more_keys_cell = cell('more_keys')
        more_keys = _norm(more_keys_cell) in {
            'morekeys', 'mk', 'morekey', '1', 'yes', 'true', 'y', '是',
        } if more_keys_cell else False
        lines.append(_format_portal(name, lat, lon, keys, sbul, more_keys))

    if not lines:
        raise ValueError('CSV 里没有解析出任何 portal（共 {0} 行数据）'.format(
            len(data_rows)))

    try:
        portals, parse_warnings = parse_portal_text(
            '\n'.join(lines), filename or 'CSV 导入')
    except PortalParseError as exc:
        raise ValueError('CSV 第 {0} 行无法解析：{1}'.format(
            getattr(exc, 'lineno', '?'), exc)) from exc

    warnings.extend(parse_warnings)
    return _portal_import_result(portals, warnings, min_portals)
