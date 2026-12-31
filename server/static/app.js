'use strict';
/* Ingress Maxfield frontend — vanilla JS, no build step, no CDN. */
(() => {

  // ------------------------------------------------------------------ utils
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const T = (s) => (window.I18N ? window.I18N.t(s) : s);
  const TM = (s) => (window.I18N ? window.I18N.trMsg(s) : s);
  const uiLocale = () => (window.I18N ? window.I18N.locale : 'zh-CN');
  const fmtInt = (n) => Number(n || 0).toLocaleString(uiLocale());
  const fmtMeters = (m) => {
    m = Number(m) || 0;
    return m >= 1000 ? (m / 1000).toFixed(2) + ' km' : Math.round(m) + ' m';
  };
  const fmtClock = (s) => {
    s = Math.max(0, Number(s) || 0);
    const mm = Math.floor(s / 60);
    const ss = Math.floor(s % 60);
    return mm + ':' + String(ss).padStart(2, '0');
  };
  const fmtSize = (bytes) => {
    bytes = Number(bytes) || 0;
    if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB';
    if (bytes >= 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return bytes + ' B';
  };
  const fmtTime = (iso) => {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  // ---- 主题：light / dark / auto（8–18 白色，18–8 黑色） ----
  const THEME_KEY = 'maxfield.theme';
  const autoTheme = () => {
    const h = new Date().getHours();
    return (h >= 8 && h < 18) ? 'light' : 'dark';
  };
  const resolveTheme = (pref) => (pref === 'light' || pref === 'dark') ? pref : autoTheme();
  function themePref() {
    try { return localStorage.getItem(THEME_KEY) || 'auto'; } catch (e) { return 'auto'; }
  }
  function applyTheme(pref) {
    const resolved = resolveTheme(pref);
    document.documentElement.dataset.theme = resolved;
    syncCanvasTheme();
    try { localStorage.setItem(THEME_KEY, pref || 'auto'); } catch (e) {}
    // 画布与图例的颜色是从 PALETTE 读取的，切换主题后需要重绘刷新。
    if (window.app && window.app.map) {
      try { window.app.map.updateLegend(); window.app.map.draw(); } catch (e) { /* ignore */ }
    }
  }
  // 点是否在三角形内（含边界）。用于「field 层数」悬停提示。
  const pointInTriangle = (px, py, ax, ay, bx, by, cx, cy) => {
    const s = (x1, y1, x2, y2, x3, y3) =>
      (x1 - x3) * (y2 - y3) - (y1 - y3) * (x2 - x3);
    const d1 = s(px, py, ax, ay, bx, by);
    const d2 = s(px, py, bx, by, cx, cy);
    const d3 = s(px, py, cx, cy, ax, ay);
    const hasNeg = d1 < 0 || d2 < 0 || d3 < 0;
    const hasPos = d1 > 0 || d2 > 0 || d3 > 0;
    return !(hasNeg && hasPos);
  };
  // 点是否在多边形内（射线法）。用于地图选区（目标 7）。
  const pointInPolygon = (px, py, pts) => {
    let inside = false;
    for (let i = 0, j = pts.length - 1; i < pts.length; j = i, i += 1) {
      const [xi, yi] = pts[i];
      const [xj, yj] = pts[j];
      const cross = ((yi > py) !== (yj > py))
        && (px < ((xj - xi) * (py - yi)) / (yj - yi) + xi);
      if (cross) inside = !inside;
    }
    return inside;
  };
  // 整体平移选区（目标 7：拖选区内部任意位置）。
  const translateShape = (shape, dx, dy) => {
    const s = JSON.parse(JSON.stringify(shape));
    if (s.type === 'rect') {
      s.a = [s.a[0] + dx, s.a[1] + dy];
      s.b = [s.b[0] + dx, s.b[1] + dy];
    } else if (s.type === 'poly') {
      s.pts = s.pts.map((p) => [p[0] + dx, p[1] + dy]);
    } else if (s.type === 'circle') {
      s.c = [s.c[0] + dx, s.c[1] + dy];
    }
    return s;
  };

  const MODE_LABELS = {
    maximize: '当前定位最大化',
    single: '单顶点多重',
    sector: '扇区多重（单锚点）',
    dual: '双顶点多重',
    triple: '三顶点多重',
    bamboo: '竹笋',
  };
  const modeLabel = (mode) => T(MODE_LABELS[mode] || mode || '—');

  const state = {
    config: null,
    jobId: null,
    job: null,
    result: null,
    files: [],
    portals: [],
    portalWarnings: [],
    pollTimer: null,
    iitcLastId: 0,
    eta: { jobId: null, frac: -1, changedAt: 0, stalled: false },
    activeAgent: 0,
    solutions: null,
    solutionIndex: 0,
    keyHave: {},
    keySort: { key: 'default', dir: 1 },
    routeOn: false,
    itineraryOn: false,
    itin: {
      agents: [], steps: [], total_distance_m: 0, total_duration_s: 0,
      speed_mps: 4.2, editing: false, avoidMode: false, editAgent: 0,
      waypoints: {}, avoid: [], dirty: false, saved: false, jobId: null,
    },
    lastError: null,
    clientErrors: [],
  };

  window.addEventListener('error', (ev) => {
    try {
      state.clientErrors.push({
        type: 'error',
        message: String(ev.message || ''),
        source: String(ev.filename || ''),
        line: ev.lineno || 0,
        column: ev.colno || 0,
        time: new Date().toISOString(),
      });
      if (state.clientErrors.length > 20) state.clientErrors.shift();
    } catch (e) { /* ignore */ }
  });
  window.addEventListener('unhandledrejection', (ev) => {
    try {
      const r = ev.reason;
      state.clientErrors.push({
        type: 'unhandledrejection',
        message: r && r.message ? String(r.message) : String(r),
        stack: r && r.stack ? String(r.stack).slice(0, 2000) : '',
        time: new Date().toISOString(),
      });
      if (state.clientErrors.length > 20) state.clientErrors.shift();
    } catch (e) { /* ignore */ }
  });

  // ------------------------------------------------------------------ API
  async function api(path, opts) {
    const res = await fetch(path, Object.assign({
      headers: { 'Content-Type': 'application/json' },
    }, opts || {}));
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = { detail: text }; }
    if (!res.ok) {
      const msg = (data && (data.detail || data.error)) || ('HTTP ' + res.status);
      throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    }
    return data;
  }

  // ------------------------------------------------------------------ portal parsing
  // Preview parser: accepts the same lines the backend understands, i.e.
  // "pll=lat,lon; keys=2; sbul" or "Name; lat,lon; 3; SBUL".  The map only
  // needs coordinates; keys/SBUL are parsed for good measure.
  function parsePortals(text) {
    const portals = [];
    const warnings = [];
    const seen = new Set();
    String(text || '').split(/\r?\n/).forEach((raw, idx) => {
      const line = raw.replace(/#.*/, '').replace(/%.*/, '').trim();
      if (!line) return;
      let lat = null;
      let lon = null;
      let keys = 0;
      let sbul = false;
      let more_keys = false;
      let name = null;
      line.split(';').forEach((colRaw) => {
        const col = colRaw.trim();
        if (!col) return;
        let m = col.match(/pll=\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)/i);
        if (m) { lat = Number(m[1]); lon = Number(m[2]); return; }
        m = col.match(/^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$/);
        if (m) { lat = Number(m[1]); lon = Number(m[2]); return; }
        m = col.match(/^keys\s*=\s*(\d+)$/i);
        if (m) { keys = Number(m[1]); return; }
        m = col.match(/^keys(\d+)$/i);
        if (m) { keys = Number(m[1]); return; }
        if (/^\d+$/.test(col) && (name !== null || lat !== null)) {
          keys = Number(col);
          return;
        }
        if (/^sbul$/i.test(col)) { sbul = true; return; }
        if (/^(mk|more_keys|morekeys)$/i.test(col)) { more_keys = true; return; }
        if (name === null) name = col;
      });
      if (lat == null || lon == null) {
        warnings.push(`第 ${idx + 1} 行无法解析：${line}`);
        return;
      }
      if (!isFinite(lat) || !isFinite(lon) || lat < -90 || lat > 90 || lon < -180 || lon > 180) {
        warnings.push(`第 ${idx + 1} 行坐标超出范围：${line}`);
        return;
      }
      const gkey = `${lat.toFixed(7)},${lon.toFixed(7)}`;
      if (seen.has(gkey)) { warnings.push(`重复 portal：${line}`); return; }
      seen.add(gkey);
      portals.push({
        i: portals.length, lat, lon, keys, sbul, more_keys,
        name: name || `portal[${portals.length}]`,
        sourceLine: idx,
      });
    });
    return { portals, warnings };
  }

  // Same longest-prefix scanner as the backend: portal names may contain
  // commas, so a naive split would miscount "指定顶点".  Returns the number
  // of names; when something can't be matched, fall back to plain splitting
  // (the backend will catch the typo and report it).
  function countStartVertexNames(text, portals) {
    const raw = String(text || '').trim();
    if (!raw) return 0;
    const norm = (s) => String(s || '').replace(/[\s\u3000,，、;；]/g, '').toLowerCase();
    const joined = norm(raw);
    const ordered = (portals || [])
      .map(p => [norm(p.name), p.i])
      .filter(x => x[0])
      .sort((a, b) => b[0].length - a[0].length);
    let cursor = 0, count = 0, skipped = 0;
    while (cursor < joined.length) {
      let hit = null;
      for (const [key] of ordered) {
        if (joined.startsWith(key, cursor)) { hit = key; break; }
      }
      if (hit) { count += 1; cursor += hit.length; }
      else { skipped += 1; cursor += 1; }
    }
    if (skipped) {
      return raw.split(/[,，、;；\n]+/).map(s => s.trim()).filter(Boolean).length;
    }
    return count;
  }

  // ================================================================== MAP
  // 底图来源。OSM 官方瓦片没有「开发者权限」可申请：403 通常来自使用政策
  // （频率 / 缺少 referer / 地区网络限制）。这里给出多个免费、免 key 的来源，
  // 连续失败会自动切换；只做交互式显示，不做批量抓取，并保留署名。
  const TILE_PROVIDERS = [
    {
      id: 'osm',
      name: 'OSM 官方',
      url: (z, x, y) => `https://tile.openstreetmap.org/${z}/${x}/${y}.png`,
      attribution: '© OpenStreetMap contributors',
    },
    {
      id: 'osm_de',
      name: 'OSM 德国',
      url: (z, x, y) => `https://tile.openstreetmap.de/${z}/${x}/${y}.png`,
      attribution: '© OpenStreetMap contributors',
    },
    {
      id: 'topo',
      name: 'OpenTopoMap',
      url: (z, x, y) => `https://a.tile.opentopomap.org/${z}/${x}/${y}.png`,
      attribution: '© OpenStreetMap contributors, SRTM · © OpenTopoMap (CC-BY-SA)',
    },
    {
      id: 'esri',
      name: 'Esri 街道',
      url: (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/${z}/${y}/${x}`,
      attribution: '© Esri, HERE, Garmin, © OpenStreetMap contributors',
    },
  ];

  // ---------------------------------------------------------------------------
  // 离散高对比配色：不再用渐变，建造顺序按序号分档，同一档同色（便于打印/色弱）
  // ---------------------------------------------------------------------------
  // 画布配色：深色/浅色两套。切换主题时同步调色板，避免浅色主题下
  // 沿用深色高饱和色/白字导致看不清。
  const CANVAS = {
    dark: {
      bg: '#070910',
      grid: 'rgba(90, 104, 150, 0.16)', axis: 'rgba(140, 152, 190, 0.55)',
      field: ['#ff5252', '#ffb300', '#ffe14d', '#69f0ae', '#18ffff',
        '#40c4ff', '#536dfe', '#d500f9', '#ff6ec7', '#b2ff59'],
      link: ['#ff5252', '#ffb300', '#ffe14d', '#69f0ae', '#18ffff',
        '#40c4ff', '#536dfe', '#d500f9', '#ff6ec7', '#b2ff59'],
      layers: ['#5b8cff', '#b26bff', '#ffa23e', '#39d98a', '#ff6b8a'],
      portalOut: '#ff6ec7', portalOutHalo: 'rgba(255, 110, 199, 0.8)',
      portal: '#4dd0e1', portalHalo: 'rgba(77, 208, 225, 0.7)',
      portalEdge: 'rgba(255, 255, 255, 0.5)', portalEdgeHover: '#ffffff',
      portalLabel: 'rgba(226, 231, 255, 0.8)',
      selected: '#a48bff',
      selFill: 'rgba(124, 92, 255, ', selStroke: '#8b6eff',
      routeHalo: 'rgba(8, 10, 16, 0.55)', route: 'rgba(255, 176, 64, 0.92)',
      itinHalo: 'rgba(8, 10, 16, 0.55)', itin: 'rgba(255, 112, 200, 0.95)',
      itinEnd: '#ff7048', itinEndEdge: 'rgba(8, 10, 16, 0.85)',
      waypoint: '#ffffff', waypointEdge: 'rgba(255, 77, 109, 0.95)',
      waypointText: '#ff4d6d',
      stepRing: 'rgba(255, 255, 255, 0.95)', stepText: 'rgba(255, 255, 255, 0.95)',
      probeFill: 'rgba(255, 255, 255, .85)', probeStroke: '#7c5cff',
      probeBg: 'rgba(10, 12, 22, .82)', probeText: '#ffffff',
      tileDim: 'rgba(7, 9, 16, 0.55)',
    },
    light: {
      bg: '#eef1f7',
      grid: 'rgba(60, 72, 110, 0.16)', axis: 'rgba(45, 55, 85, 0.62)',
      field: ['#ff2e6d', '#ff7a00', '#eab308', '#00c853', '#00b8e6',
        '#2f6bff', '#8b3dff', '#e83fd0', '#ff5252', '#7ac943'],
      link: ['#ff2e6d', '#ff7a00', '#eab308', '#00c853', '#00b8e6',
        '#2f6bff', '#8b3dff', '#e83fd0', '#ff5252', '#7ac943'],
      layers: ['#2f6bff', '#a855f7', '#ff8a1e', '#17c964', '#ff4d8d'],
      portalOut: '#e6007e', portalOutHalo: 'rgba(230, 0, 126, 0.35)',
      portal: '#0096c7', portalHalo: 'rgba(0, 150, 199, 0.35)',
      portalEdge: 'rgba(255, 255, 255, 0.95)', portalEdgeHover: '#0f172a',
      portalLabel: 'rgba(30, 41, 59, 0.78)',
      selected: '#6d28d9',
      selFill: 'rgba(109, 40, 217, ', selStroke: '#6d28d9',
      routeHalo: 'rgba(255, 255, 255, 0.85)', route: 'rgba(194, 65, 12, 0.92)',
      itinHalo: 'rgba(255, 255, 255, 0.85)', itin: 'rgba(190, 24, 93, 0.9)',
      itinEnd: '#c2410c', itinEndEdge: 'rgba(255, 255, 255, 0.9)',
      waypoint: '#ffffff', waypointEdge: 'rgba(185, 28, 28, 0.95)',
      waypointText: '#b91c1c',
      stepRing: 'rgba(15, 23, 42, 0.9)', stepText: 'rgba(15, 23, 42, 0.95)',
      probeFill: 'rgba(15, 23, 42, .85)', probeStroke: '#6d28d9',
      probeBg: 'rgba(255, 255, 255, .95)', probeText: '#0f172a',
      tileDim: 'rgba(255, 255, 255, 0.30)',
    },
  };
  let PALETTE = CANVAS.dark.field;
  let LINK_PALETTE = CANVAS.dark.link;
  let LAYER_COLORS = CANVAS.dark.layers;
  function canvasTheme() {
    return document.documentElement.dataset.theme === 'light'
      ? CANVAS.light : CANVAS.dark;
  }
  function syncCanvasTheme() {
    const t = canvasTheme();
    PALETTE = t.field;
    LINK_PALETTE = t.link;
    LAYER_COLORS = t.layers;
  }
  const paletteField = (t) => PALETTE[clamp(Math.floor((t || 0) * PALETTE.length),
    0, PALETTE.length - 1)];
  const paletteLink = (t) => LINK_PALETTE[clamp(Math.floor((t || 0) * LINK_PALETTE.length),
    0, LINK_PALETTE.length - 1)];
  const hexAlpha = (hex, a) => {
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    return `rgba(${r},${g},${b},${a})`;
  };

  // ---------------------------------------------------------------------------
  // 纯前端 GIF 编码（GIF89a + LZW）：把步骤帧直接编码成 GIF，不依赖后端/外部库
  // 调色板：中位切分自适应 256 色（比固定 6×6×6 web-safe 更保留地图细节）
  // ---------------------------------------------------------------------------
  function lzwEncode(pixels, minCodeSize) {
    const clear = 1 << minCodeSize;
    const end = clear + 1;
    let next = end + 1;
    let size = minCodeSize + 1;
    let dict = new Map();
    const out = [];
    let bitBuf = 0;
    let bitCnt = 0;
    const push = (code) => {
      bitBuf |= code << bitCnt;
      bitCnt += size;
      while (bitCnt >= 8) {
        out.push(bitBuf & 0xff);
        bitBuf >>>= 8;
        bitCnt -= 8;
      }
    };
    push(clear);
    let prefix = pixels[0];
    for (let i = 1; i < pixels.length; i += 1) {
      const k = pixels[i];
      const key = (prefix << 8) | k;
      const code = dict.get(key);
      if (code !== undefined) {
        prefix = code;
        continue;
      }
      push(prefix);
      dict.set(key, next);
      next += 1;
      if (next === 4096) {
        push(clear);
        dict = new Map();
        next = end + 1;
        size = minCodeSize + 1;
      } else if (next > (1 << size) && size < 12) {
        size += 1;
      }
      prefix = k;
    }
    push(prefix);
    push(end);
    if (bitCnt > 0) out.push(bitBuf & 0xff);
    return out;
  }

  const gifU16 = (arr, v) => { arr.push(v & 255, (v >> 8) & 255); };

  // 从 RGB 像素采样（Uint8Array/Array，3 字节一个像素）统计颜色并做中位切分，
  // 返回 256 色全局调色板（768 字节，调色板不足 256 色时用最后一色补齐）。
  function adaptivePalette(samples) {
    const hist = new Map();
    for (let i = 0; i + 2 < samples.length; i += 3) {
      const r = samples[i];
      const g = samples[i + 1];
      const b = samples[i + 2];
      const key = ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3);
      let e = hist.get(key);
      if (!e) { e = { n: 0, r: 0, g: 0, b: 0 }; hist.set(key, e); }
      e.n += 1; e.r += r; e.g += g; e.b += b;
    }
    const entries = Array.from(hist.values());
    if (!entries.length) return new Uint8Array(768);
    const makeBox = (items) => {
      let n = 0; let sr = 0; let sg = 0; let sb = 0;
      let minR = 255; let maxR = 0; let minG = 255; let maxG = 0; let minB = 255; let maxB = 0;
      for (const e of items) {
        n += e.n; sr += e.r; sg += e.g; sb += e.b;
        const r = e.r / e.n; const g = e.g / e.n; const b = e.b / e.n;
        if (r < minR) minR = r; if (r > maxR) maxR = r;
        if (g < minG) minG = g; if (g > maxG) maxG = g;
        if (b < minB) minB = b; if (b > maxB) maxB = b;
      }
      const ranges = [maxR - minR, maxG - minG, maxB - minB];
      const axes = [0, 1, 2].sort((a, c) => ranges[c] - ranges[a]);
      return { items, n, sr, sg, sb, axis: axes[0], range: ranges[axes[0]] };
    };
    const boxes = [makeBox(entries)];
    while (boxes.length < 256) {
      let bi = -1; let best = -1;
      boxes.forEach((b, i) => {
        if (b.items.length < 2) return;
        const score = b.range * Math.sqrt(b.n);
        if (score > best) { best = score; bi = i; }
      });
      if (bi < 0) break;
      const box = boxes[bi];
      const axis = box.axis;
      box.items.sort((a, c) => {
        const va = axis === 0 ? a.r / a.n : axis === 1 ? a.g / a.n : a.b / a.n;
        const vc = axis === 0 ? c.r / c.n : axis === 1 ? c.g / c.n : c.b / c.n;
        return va - vc;
      });
      const half = box.n / 2;
      let acc = 0; let cut = 0;
      for (let i = 0; i < box.items.length; i += 1) {
        acc += box.items[i].n; cut = i + 1;
        if (acc >= half) break;
      }
      if (cut <= 0 || cut >= box.items.length) cut = Math.floor(box.items.length / 2);
      boxes.splice(bi, 1, makeBox(box.items.slice(0, cut)), makeBox(box.items.slice(cut)));
    }
    const pal = new Uint8Array(768);
    boxes.forEach((b, i) => {
      pal[i * 3] = Math.round(b.sr / b.n);
      pal[i * 3 + 1] = Math.round(b.sg / b.n);
      pal[i * 3 + 2] = Math.round(b.sb / b.n);
    });
    for (let i = boxes.length; i < 256; i += 1) {
      const src = (boxes.length - 1) * 3;
      pal[i * 3] = pal[src]; pal[i * 3 + 1] = pal[src + 1]; pal[i * 3 + 2] = pal[src + 2];
    }
    return pal;
  }

  // 32×32×32 颜色查表（5 bit/通道）→ 最近调色板索引，逐像素 O(1) 量化。
  function paletteLookup(pal) {
    const lut = new Uint8Array(32768);
    for (let key = 0; key < 32768; key += 1) {
      const r = ((key >> 10) & 31) * 8 + 4;
      const g = ((key >> 5) & 31) * 8 + 4;
      const b = (key & 31) * 8 + 4;
      let best = 0; let bestD = Infinity;
      for (let c = 0; c < 256; c += 1) {
        const dr = r - pal[c * 3];
        const dg = g - pal[c * 3 + 1];
        const db = b - pal[c * 3 + 2];
        const d = dr * dr + dg * dg + db * db;
        if (d < bestD) { bestD = d; best = c; if (!d) break; }
      }
      lut[key] = best;
    }
    return lut;
  }

  function buildGif(width, height, frames, delayCs, palette) {
    const b = [];
    'GIF89a'.split('').forEach((c) => b.push(c.charCodeAt(0)));
    gifU16(b, width);
    gifU16(b, height);
    b.push(0xF7, 0, 0); // 全局色表 256 色
    const pal = palette || (() => {
      const p = new Uint8Array(768);
      for (let i = 0; i < 256; i += 1) {
        const r6 = Math.floor(i / 36);
        const g6 = Math.floor((i % 36) / 6);
        const b6 = i % 6;
        p[i * 3] = r6 * 51; p[i * 3 + 1] = g6 * 51; p[i * 3 + 2] = b6 * 51;
      }
      return p;
    })();
    for (let i = 0; i < 256; i += 1) {
      b.push(pal[i * 3], pal[i * 3 + 1], pal[i * 3 + 2]);
    }
    b.push(0x21, 0xFF, 0x0B);
    'NETSCAPE2.0'.split('').forEach((c) => b.push(c.charCodeAt(0)));
    b.push(0x03, 0x01, 0x00, 0x00, 0x00); // 无限循环
    frames.forEach((indices) => {
      b.push(0x21, 0xF9, 0x04, 0x04, delayCs & 255, (delayCs >> 8) & 255, 0, 0);
      b.push(0x2C);
      gifU16(b, 0); gifU16(b, 0); gifU16(b, width); gifU16(b, height);
      b.push(0x00);
      b.push(8);
      const data = lzwEncode(indices, 8);
      for (let p = 0; p < data.length; p += 255) {
        const chunk = data.slice(p, p + 255);
        b.push(chunk.length);
        chunk.forEach((v) => b.push(v));
      }
      b.push(0);
    });
    b.push(0x3B);
    return new Uint8Array(b);
  }

  class MaxfieldMap {
    constructor(canvas, tooltip, scaleText, scaleLine) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.tooltip = tooltip;
      this.scaleText = scaleText;
      this.scaleLine = scaleLine;
      this.dpr = window.devicePixelRatio || 1;
      this.portals = [];
      this.result = null;
      this.center = { lon: 0, lat: 0 };
      this.planeZoom = 18;
      this.view = { cx: 0, cy: 0, k: 0.5 };
      this.layers = { tiles: true, fields: true, links: true, portals: true, layers: false };
      this.layerProbe = null;
      this.routePaths = [];
      this.itinPaths = [];
      this.itinWaypoints = [];   // 当前选中探员的途经点（平面坐标）
      this.itinAvoid = [];       // 禁行点（平面坐标）
      this.itinDrag = null;      // 拖动途经点 {agent, index}
      this.onItinChanged = null; // 途经点变化回调
      this.selMode = false;
      this.selShape = null;      // 已完成的选区：rect / poly / circle（平面米坐标）
      this.selShapeType = 'rect'; // 当前绘制方式
      this.selDraft = null;      // 正在绘制的选区
      this.selDrag = null;       // 正在拖动的顶点 / 整体平移
      this.selHistory = [];      // 选区撤销栈（快照）
      this.selected = new Set();
      this.onSelection = null;
      this.onVertexPick = null;
      // 绘制工具：自定义 link（仅 portal↔portal，自动吸附）
      this.drawMode = false;
      this.drawEdges = [];       // [[portalIndexA, portalIndexB], ...]
      this.drawPending = null;   // 第一段点击的 portal 下标
      this.drawSnap = null;      // 当前鼠标吸附到的 portal
      this.onDrawChange = null;
      this.hideUnused = true;
      try {
        const hu = localStorage.getItem('maxfield.hideUnused');
        if (hu != null) this.hideUnused = hu !== '0';
      } catch (e) { /* ignore */ }
      this._usedSet = new Set();
      this.tileCache = new Map();
      this.tileProvider = 0;
      this.tileFailures = 0;
      this.tilesOff = false;
      try {
        const saved = Number(window.localStorage.getItem('maxfield.basemap'));
        if (Number.isInteger(saved) && saved >= 0 && saved < TILE_PROVIDERS.length) this.tileProvider = saved;
      } catch (err) { /* ignore */ }
      this.dirty = true;
      this.w = 1;
      this.h = 1;
      this.forcedTileZoom = null;
      this.exporting = false;
      this.hover = null;
      this.hoverLink = null;
      this.drag = null;
      this.moved = false;
      this.step = { on: false, i: 0, timer: null, agent: 'all' };

      this.resize();
      if (window.ResizeObserver) {
        this.resizeObserver = new ResizeObserver(() => this.resize());
        this.resizeObserver.observe(canvas.parentElement);
      } else {
        window.addEventListener('resize', () => this.resize());
      }
      this.bind();
      requestAnimationFrame(this.loop.bind(this));
    }

    resize() {
      const rect = this.canvas.getBoundingClientRect();
      const w = Math.max(1, Math.round(rect.width));
      const h = Math.max(1, Math.round(rect.height));
      if (w === this.w && h === this.h && this.canvas.width) return;
      this.w = w;
      this.h = h;
      this.canvas.width = Math.round(w * this.dpr);
      this.canvas.height = Math.round(h * this.dpr);
      this.dirty = true;
    }

    bind() {
      const c = this.canvas;
      c.addEventListener('pointerdown', (ev) => {
        if (ev.button !== 0) return;
        if (this.drawMode) {
          ev.preventDefault();
          const p = this.portalAt(ev.offsetX, ev.offsetY, true, 22);
          if (!p) {
            this.drawPending = null;
            this.dirty = true;
            return;
          }
          if (this.drawPending == null) {
            this.drawPending = p.i;
          } else if (this.drawPending !== p.i) {
            this.drawEdges.push([this.drawPending, p.i]);
            this.drawPending = null;
          }
          this.drawSnap = p;
          if (this.onDrawChange) this.onDrawChange();
          this.dirty = true;
          return;
        }
        if (this.layers.layers && this.result) {
          const w = this.unproject(ev.offsetX, ev.offsetY);
          this.layerProbe = { x: w.x, y: w.y, depth: this.countFieldDepthAt(w.x, w.y) };
          this.dirty = true;
          ev.preventDefault();
          return;
        }
        if (!this.selMode && state.itin
            && (state.itin.editing || state.itin.avoidMode)) {
          if (state.itin.editing) {
            const hit = this.itinHandleAt(ev.offsetX, ev.offsetY);
            if (hit >= 0) {
              ev.preventDefault();
              c.setPointerCapture(ev.pointerId);
              const w = this.unproject(ev.offsetX, ev.offsetY);
              this.itinDrag = {
                index: hit,
                start: [w.x, w.y],
                orig: this.itinWaypoints[hit].slice(),
              };
              this.itinWaypoints = this.itinWaypoints.map((p) => p.slice());
              return;
            }
            if (this.onItinAddWaypoint) {
              ev.preventDefault();
              const w = this.unproject(ev.offsetX, ev.offsetY);
              this.onItinAddWaypoint([w.x, w.y]);
              return;
            }
          } else if (this.onItinAvoidPoint) {
            ev.preventDefault();
            const w = this.unproject(ev.offsetX, ev.offsetY);
            this.onItinAvoidPoint([w.x, w.y]);
            return;
          }
        }
        if (this.selMode) {
          ev.preventDefault();
          c.setPointerCapture(ev.pointerId);
          this.selPointerDown(ev.offsetX, ev.offsetY, ev.altKey);
          return;
        }
        if (ev.altKey && this.onVertexPick) {
          const portal = this.portalAt(ev.offsetX, ev.offsetY);
          if (portal) {
            ev.preventDefault();
            this.onVertexPick(portal.name);
            return;
          }
        }
        c.setPointerCapture(ev.pointerId);
        this.drag = { x: ev.offsetX, y: ev.offsetY, cx: this.view.cx, cy: this.view.cy };
        this.moved = false;
        c.classList.add('dragging');
      });
      c.addEventListener('pointermove', (ev) => {
        if (this.drawMode) {
          this.drawSnap = this.portalAt(ev.offsetX, ev.offsetY, true, 22);
          this.dirty = true;
          return;
        }
        if (this.itinDrag) {
          this.itinPointerMove(ev.offsetX, ev.offsetY);
          return;
        }
        if (this.selMode && (this.selDrag || this.selDraft)) {
          this.selPointerMove(ev.offsetX, ev.offsetY);
          return;
        }
        if (this.drag) {
          const dx = ev.offsetX - this.drag.x;
          const dy = ev.offsetY - this.drag.y;
          if (Math.abs(dx) + Math.abs(dy) > 3) this.moved = true;
          this.view.cx = this.drag.cx - dx / this.view.k;
          this.view.cy = this.drag.cy + dy / this.view.k;
          this.dirty = true;
          this.hideTooltip();
        } else {
          this.updateHover(ev.offsetX, ev.offsetY);
        }
      });
      const end = (ev) => {
        if (this.drawMode) return;
        if (this.itinDrag) {
          const index = this.itinPointerUp();
          if (this.onItinWaypointMoved) this.onItinWaypointMoved(index);
          try { c.releasePointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
          return;
        }
        if (this.selMode) {
          this.selPointerUp(ev.offsetX, ev.offsetY);
          try { c.releasePointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
          return;
        }
        if (!this.drag) return;
        this.drag = null;
        this.moved = false;
        c.classList.remove('dragging');
        try { c.releasePointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
      };
      c.addEventListener('pointerup', end);
      c.addEventListener('pointercancel', end);
      c.addEventListener('pointerleave', () => {
        this.hideTooltip();
        if (this.drawMode) { this.drawSnap = null; this.dirty = true; return; }
        if (!this.drag) this.hover = null;
      });
      c.addEventListener('wheel', (ev) => {
        ev.preventDefault();
        const factor = Math.exp(-ev.deltaY * 0.0016);
        this.zoomAt(ev.offsetX, ev.offsetY, factor);
      }, { passive: false });
      c.addEventListener('dblclick', (ev) => {
        if (this.selMode && this.selDraft && this.selDraft.type === 'poly') {
          this.selClosePoly();
          return;
        }
        if (this.selMode && this.selShape && this.selShape.type === 'poly') {
          this.selInsertVertex(ev.offsetX, ev.offsetY);
          return;
        }
        this.zoomAt(ev.offsetX, ev.offsetY, 1.6);
      });
      c.addEventListener('contextmenu', (ev) => {
        if (!state.itin || !state.itin.editing) return;
        const hit = this.itinHandleAt(ev.offsetX, ev.offsetY);
        if (hit >= 0 && this.onItinRemoveWaypoint) {
          ev.preventDefault();
          this.onItinRemoveWaypoint(hit);
        }
      });
    }

    // ---------- 选区（目标 7：矩形 / 多边形 / 圆形，可拖顶点编辑） ----------
    selPointerDown(sx, sy, altKey) {
      const w = this.unproject(sx, sy);
      const pocket = [w.x, w.y];
      // 1) 拖已有选区的顶点
      const hit = this.selHitHandle(sx, sy);
      if (hit >= 0) {
        // Alt+点击多边形顶点 = 删除顶点（至少保留 3 个）
        if (altKey && this.selShape && this.selShape.type === 'poly'
            && this.selShape.pts.length > 3) {
          this.selPushHistory();
          this.selShape.pts.splice(hit, 1);
          this.selRebuild();
          return;
        }
        this.selPushHistory();
        this.selDrag = { kind: 'handle', index: hit };
        this.dirty = true;
        return;
      }
      // 2) 点在选区内部：整体平移
      if (this.selShape && this.selContains(pocket[0], pocket[1])) {
        this.selPushHistory();
        this.selDrag = {
          kind: 'move',
          start: pocket,
          orig: JSON.parse(JSON.stringify(this.selShape)),
        };
        return;
      }
      // 3) 多边形绘制中：继续加点 / 回到起点闭合
      if (this.selDraft && this.selDraft.type === 'poly') {
        const pts = this.selDraft.pts;
        if (pts.length >= 3) {
          const [fx, fy] = this.project(pts[0][0], pts[0][1]);
          if (Math.hypot(fx - sx, fy - sy) <= 10) this.selClosePoly();
          else pts.push(pocket);
        } else {
          pts.push(pocket);
        }
        this.dirty = true;
        return;
      }
      // 3) 已有闭合选区且点在内部：不做替换（避免误清空），需要新选区请先「清空」
      if (this.selShape && this.selContains(pocket[0], pocket[1])) return;
      // 4) 开始画新选区（替换旧选区）
      this.selShape = null;
      if (this.selShapeType === 'poly') {
        this.selected.clear();
        if (this.onSelection) this.onSelection(0);
        this.selDraft = { type: 'poly', pts: [pocket] };
      } else if (this.selShapeType === 'circle') {
        this.selDraft = { type: 'circle', c: pocket, r: 0 };
      } else {
        this.selDraft = { type: 'rect', a: pocket, b: pocket };
      }
      this.dirty = true;
    }

    selPointerMove(sx, sy) {
      const w = this.unproject(sx, sy);
      const pt = [w.x, w.y];
      if (this.selDrag && this.selDrag.kind === 'handle') {
        this.selEditHandle(this.selDrag.index, pt);
        this.selRebuild();
        return;
      }
      if (this.selDrag && this.selDrag.kind === 'move') {
        const dx = pt[0] - this.selDrag.start[0];
        const dy = pt[1] - this.selDrag.start[1];
        this.selShape = translateShape(this.selDrag.orig, dx, dy);
        this.selRebuild();
        return;
      }
      const d = this.selDraft;
      if (!d) return;
      if (d.type === 'rect') d.b = pt;
      else if (d.type === 'circle') d.r = Math.hypot(pt[0] - d.c[0], pt[1] - d.c[1]);
      this.dirty = true;
    }

    selPointerUp() {
      if (this.selDrag) {
        this.selDrag = null;
        if (this.selShape) this.selSave();
        return;
      }
      const d = this.selDraft;
      if (!d) return;
      if (d.type === 'rect') {
        const w = Math.abs(d.b[0] - d.a[0]);
        const h = Math.abs(d.b[1] - d.a[1]);
        if (w < 2 && h < 2) {
          // 单击：单选/取消单个 portal
          const [sx, sy] = this.project(d.a[0], d.a[1]);
          const portal = this.portalAt(sx, sy);
          if (portal) this.toggleSelected(portal);
          this.selDraft = null;
          this.dirty = true;
          if (this.onSelection) this.onSelection(this.selected.size);
          return;
        }
        this.selShape = { type: 'rect', a: d.a, b: d.b };
        this.selDraft = null;
      } else if (d.type === 'circle') {
        if (d.r > 2) this.selShape = { type: 'circle', c: d.c, r: d.r };
        this.selDraft = null;
      }
      this.selRebuild();
      if (this.selShape) this.selSave();
    }

    selClosePoly() {
      if (!this.selDraft || this.selDraft.type !== 'poly') return;
      if (this.selDraft.pts.length >= 3) {
        this.selShape = { type: 'poly', pts: this.selDraft.pts.slice() };
        this.selDraft = null;
        this.selRebuild();
        this.selSave();
      }
    }

    // 双击多边形边：在最近的边上插入顶点
    selInsertVertex(sx, sy) {
      const s = this.selShape;
      if (!s || s.type !== 'poly') return;
      const w = this.unproject(sx, sy);
      const pt = [w.x, w.y];
      let best = null;
      let bestD = 12;
      const n = s.pts.length;
      for (let i = 0; i < n; i += 1) {
        const a = s.pts[i];
        const b = s.pts[(i + 1) % n];
        const [ax, ay] = this.project(a[0], a[1]);
        const [bx, by] = this.project(b[0], b[1]);
        const vx = bx - ax;
        const vy = by - ay;
        const len2 = vx * vx + vy * vy;
        if (!len2) continue;
        const t = clamp(((sx - ax) * vx + (sy - ay) * vy) / len2, 0, 1);
        const px = ax + t * vx;
        const py = ay + t * vy;
        const d = Math.hypot(px - sx, py - sy);
        if (d < bestD) {
          bestD = d;
          best = { insertAt: i + 1, pt };
        }
      }
      if (best) {
        this.selPushHistory();
        this.selShape.pts.splice(best.insertAt, 0, best.pt);
        this.selRebuild();
        this.selSave();
      }
    }

    // 撤销栈：整体平移/拖顶点/增删顶点前压入快照
    selPushHistory() {
      if (!this.selShape) return;
      this.selHistory.push(JSON.stringify(this.selShape));
      if (this.selHistory.length > 30) this.selHistory.shift();
    }

    selUndo() {
      if (!this.selHistory.length) {
        showNotice('没有可撤销的选区操作。');
        return;
      }
      const last = this.selHistory.pop();
      this.selShape = JSON.parse(last);
      this.selRebuild();
      this.selSave();
    }

    // 选区持久化：localStorage + URL #sel=（base64 JSON，便于分享/刷新恢复）
    selShapeLL() {
      const s = this.selShape;
      if (!s) return null;
      const ll = (p) => {
        const q = this.planeToLonLat(p[0], p[1]);
        return [+q.lon.toFixed(7), +q.lat.toFixed(7)];
      };
      if (s.type === 'rect') return { type: 'rect', a: ll(s.a), b: ll(s.b) };
      if (s.type === 'poly') return { type: 'poly', pts: s.pts.map(ll) };
      return { type: 'circle', c: ll(s.c), r: +s.r.toFixed(1) };
    }

    selSetShapeLL(data) {
      if (!data || !data.type) return false;
      const pl = (p) => this.lonLatToPlane(Number(p[0]), Number(p[1]));
      if (data.type === 'rect' && data.a && data.b) {
        this.selShape = { type: 'rect', a: pl(data.a), b: pl(data.b) };
      } else if (data.type === 'poly' && Array.isArray(data.pts) && data.pts.length >= 3) {
        this.selShape = { type: 'poly', pts: data.pts.map(pl) };
      } else if (data.type === 'circle' && data.c) {
        this.selShape = { type: 'circle', c: pl(data.c), r: Number(data.r) || 0 };
      } else {
        return false;
      }
      this.selRebuild();
      return true;
    }

    selSave() {
      try {
        const data = this.selShapeLL();
        if (data) localStorage.setItem('maxfield.sel', JSON.stringify(data));
        else localStorage.removeItem('maxfield.sel');
      } catch (e) { /* ignore */ }
    }

    selLoad() {
      if (this.selShape) return false;
      // 1) URL #sel=（分享链接优先）
      try {
        const m = /#sel=([A-Za-z0-9+/=]+)/.exec(location.hash || '');
        if (m) {
          const data = JSON.parse(decodeURIComponent(escape(atob(m[1]))));
          if (this.selSetShapeLL(data)) {
            showNotice('已从链接恢复选区。');
            return true;
          }
        }
      } catch (e) { /* ignore */ }
      // 2) localStorage 本机记忆
      try {
        const raw = localStorage.getItem('maxfield.sel');
        if (raw && this.selSetShapeLL(JSON.parse(raw))) return true;
      } catch (e) { /* ignore */ }
      return false;
    }

    selShare() {
      const data = this.selShapeLL();
      if (!data) {
        showNotice('先画一个选区，再复制选区链接。');
        return;
      }
      const encoded = btoa(unescape(encodeURIComponent(JSON.stringify(data))));
      const url = `${location.origin}${location.pathname}#sel=${encoded}`;
      try { location.hash = 'sel=' + encoded; } catch (e) { /* ignore */ }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(
          () => showNotice('选区链接已复制；打开链接会恢复该选区。'),
          () => showNotice('选区已写入地址栏 #，复制地址即可分享。'),
        );
      } else {
        showNotice('选区已写入地址栏 #，复制地址即可分享。');
      }
    }

    selHandles() {
      const s = this.selShape;
      if (!s) return [];
      if (s.type === 'rect') {
        return [s.a, [s.b[0], s.a[1]], s.b, [s.a[0], s.b[1]]];
      }
      if (s.type === 'poly') return s.pts;
      if (s.type === 'circle') return [[s.c[0] + s.r, s.c[1]], s.c];
      return [];
    }

    selHitHandle(sx, sy) {
      const handles = this.selHandles();
      for (let i = 0; i < handles.length; i += 1) {
        const [hx, hy] = this.project(handles[i][0], handles[i][1]);
        if (Math.hypot(hx - sx, hy - sy) <= 9) return i;
      }
      return -1;
    }

    selEditHandle(i, pt) {
      const s = this.selShape;
      if (!s) return;
      if (s.type === 'rect') {
        if (i === 0) s.a = pt;
        else if (i === 1) { s.b[0] = pt[0]; s.a[1] = pt[1]; }
        else if (i === 2) s.b = pt;
        else { s.a[0] = pt[0]; s.b[1] = pt[1]; }
      } else if (s.type === 'poly') {
        s.pts[i] = pt;
      } else if (s.type === 'circle') {
        if (i === 0) s.r = Math.max(2, Math.hypot(pt[0] - s.c[0], pt[1] - s.c[1]));
        else s.c = pt;
      }
    }

    selContains(x, y) {
      const s = this.selShape;
      if (!s) return false;
      if (s.type === 'rect') {
        const x0 = Math.min(s.a[0], s.b[0]);
        const x1 = Math.max(s.a[0], s.b[0]);
        const y0 = Math.min(s.a[1], s.b[1]);
        const y1 = Math.max(s.a[1], s.b[1]);
        return x >= x0 && x <= x1 && y >= y0 && y <= y1;
      }
      if (s.type === 'poly') return pointInPolygon(x, y, s.pts);
      if (s.type === 'circle') return Math.hypot(x - s.c[0], y - s.c[1]) <= s.r;
      return false;
    }

    selRebuild() {
      this.selected = new Set();
      if (this.selShape) {
        this.portals.forEach((p) => {
          if (this.selContains(p.x, p.y)) this.selected.add(p.i);
        });
      }
      this.dirty = true;
      if (this.onSelection) this.onSelection(this.selected.size);
    }

    zoomAt(sx, sy, factor) {
      const world = this.unproject(sx, sy);
      this.view.k = clamp(this.view.k * factor, 1e-5, 40);
      this.view.cx = world.x - (sx - this.w / 2) / this.view.k;
      this.view.cy = world.y + (sy - this.h / 2) / this.view.k;
      this.dirty = true;
      this.updateScale();
    }

    project(x, y) {
      return [
        (x - this.view.cx) * this.view.k + this.w / 2,
        -(y - this.view.cy) * this.view.k + this.h / 2,
      ];
    }

    /** 结果生成并开启「隐藏未使用 portal」时，判断该 portal 是否可见。 */
    isPortalHidden(p) {
      if (!this.hideUnused || !this.result || !this._usedSet.size) return false;
      return !this._usedSet.has(p.i);
    }

    portalAt(sx, sy, includeHidden = false, radius = 14) {
      if (!this.portals || !this.portals.length) return null;
      let best = null;
      let bestD = radius * radius;
      for (const p of this.portals) {
        if (p.x === undefined || p.y === undefined) continue;
        if (!includeHidden && this.isPortalHidden(p)) continue;
        const [px, py] = this.project(p.x, p.y);
        const d = (px - sx) ** 2 + (py - sy) ** 2;
        if (d < bestD) { bestD = d; best = p; }
      }
      return best;
    }

    clearDraw(silent) {
      this.drawEdges = [];
      this.drawPending = null;
      this.drawSnap = null;
      this.dirty = true;
      if (!silent && this.onDrawChange) this.onDrawChange();
    }

    unproject(sx, sy) {
      return {
        x: this.view.cx + (sx - this.w / 2) / this.view.k,
        y: this.view.cy - (sy - this.h / 2) / this.view.k,
      };
    }

    setData(portals, result, keepView) {
      this.result = result || null;
      this.hoverLink = null;
      if (result && result.portals && result.portals.length) {
        const map = (result.meta && result.meta.map) || {};
        if (Array.isArray(map.center) && map.center.length === 2) {
          this.center = { lon: map.center[0], lat: map.center[1] };
        }
        this.planeZoom = Number.isInteger(map.zoom) ? map.zoom : 18;
        this.portals = result.portals.map((p) => ({
          x: p.x, y: p.y, lat: p.lat, lon: p.lon, name: p.name,
      keys: p.keys, sbul: p.sbul, more_keys: p.more_keys, in_degree: p.in_degree, i: p.i,
        }));
        this._usedSet = new Set();
        (result.links || []).forEach((l) => {
          this._usedSet.add(l.o);
          this._usedSet.add(l.d);
        });
        (result.fields || []).forEach((f) => {
          (f.vertices || []).forEach((i) => this._usedSet.add(i));
        });
      } else if (portals && portals.length) {
        let lon = 0;
        let lat = 0;
        portals.forEach((p) => { lon += p.lon; lat += p.lat; });
        lon /= portals.length;
        lat /= portals.length;
        this.center = { lon, lat };
        this.planeZoom = 18;
        this.portals = portals.map((p) => {
          const xy = this.lonLatToPlane(p.lon, p.lat);
          return {
            x: xy[0], y: xy[1], lat: p.lat, lon: p.lon, name: p.name,
            keys: p.keys, sbul: p.sbul, more_keys: p.more_keys, in_degree: 0, i: p.i,
          };
        });
        this._usedSet = new Set();
      } else {
        this.portals = [];
        this.result = null;
        this.planeZoom = 18;
        this._usedSet = new Set();
      }
      // 结果里记录了本次规划使用的已有 link，回显时同步到绘制层。
      if (result) {
        this.drawEdges = Array.isArray(result.existing_links)
          ? result.existing_links
              .filter((l) => l && Number.isInteger(l.o)
                && Number.isInteger(l.d) && l.o !== l.d)
              .map((l) => [l.o, l.d])
          : [];
        if (this.onDrawChange) this.onDrawChange();
      }
      this.drawPending = null;
      this.drawSnap = null;
      this.step.on = false;
      this.step.i = 0;
      this.step.agent = 'all';
      this.stopStepPlay();
      this.updateStepUI();
      if (!keepView) this.fit();
      this.updateScale();
      // 切换方案时 keepView=true，仍需立即重绘地图上的 portal/link/field。
      this.dirty = true;
    }

    fit() {
      if (!this.portals.length) {
        this.view.cx = 0;
        this.view.cy = 0;
        this.view.k = 0.5;
        this.dirty = true;
        return;
      }
      let minx = Infinity; let maxx = -Infinity;
      let miny = Infinity; let maxy = -Infinity;
      const list = this.hideUnused && this.result && this._usedSet.size
        ? this.portals.filter((p) => this._usedSet.has(p.i))
        : this.portals;
      (list.length ? list : this.portals).forEach((p) => {
        minx = Math.min(minx, p.x); maxx = Math.max(maxx, p.x);
        miny = Math.min(miny, p.y); maxy = Math.max(maxy, p.y);
      });
      const pad = 0.15;
      const dx = Math.max(maxx - minx, 1) * (1 + 2 * pad);
      const dy = Math.max(maxy - miny, 1) * (1 + 2 * pad);
      this.view.cx = (minx + maxx) / 2;
      this.view.cy = (miny + maxy) / 2;
      this.view.k = Math.min(this.w / dx, this.h / dy);
      this.view.k = clamp(this.view.k, 1e-5, 40);
      this.dirty = true;
    }

    // -------------------------------------------------------------- tiles
    // 后端把 portal 投影成「Web-Mercator 像素」：x = 256/(2π)(lon_rad+π)，
    // y = 256/(2π)(π - ln(tan(π/4 + lat/2)))，再乘 2^zoom，并把数据中心放在
    // 像素 (320, 320)（见 server/maxfield/geometry.py 的 web_mercator_proj 与
    // server/planbuild.py 输出的 meta.map = {center, zoom}）。所以瓦片角点也
    // 必须换算到同一个 zoom 下的 Mercator 像素，不能按等距平面去画，否则底图
    // 和 portal 会差一个 1/cos(lat) 的缩放与原点偏移。
    mercX(lon, zoom) {
      return (lon + 180) / 360 * 256 * Math.pow(2, zoom);
    }

    mercY(lat, zoom) {
      const s = Math.sin(clamp(lat, -85.05112878, 85.05112878) * Math.PI / 180);
      return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI))
        * 256 * Math.pow(2, zoom);
    }

    // 经纬度 → 平面像素（与后端 plan.portals_mer 同一坐标系，中心在 320,320）
    lonLatToPlane(lon, lat) {
      const z = this.planeZoom;
      const wpx = 256 * Math.pow(2, z);
      const cx = (this.center.lon + 180) / 360 * wpx;
      const cy = this.mercY(this.center.lat, z);
      return [this.mercX(lon, z) - cx + 320, cy - this.mercY(lat, z) + 320];
    }

    // 平面像素 → 经纬度（用于按屏幕范围裁剪瓦片）
    planeToLonLat(px, py) {
      const z = this.planeZoom;
      const wpx = 256 * Math.pow(2, z);
      const cx = (this.center.lon + 180) / 360 * wpx;
      const cy = this.mercY(this.center.lat, z);
      const X = px - 320 + cx;
      const Y = cy - (py - 320);
      const lon = X / wpx * 360 - 180;
      const lat = Math.atan(Math.sinh(Math.PI - 2 * Math.PI * Y / wpx)) * 180 / Math.PI;
      return { lon, lat };
    }

    tileZoom() {
      if (this.forcedTileZoom != null) return this.forcedTileZoom;
      // 屏幕上一个瓦片约 256px：k * 256 * 2^(planeZoom - z) ≈ 256
      const z = this.planeZoom + Math.log2(Math.max(this.view.k, 1e-6));
      return clamp(Math.round(z), 2, 19);
    }

    tileUrl(z, x, y) {
      return TILE_PROVIDERS[this.tileProvider].url(z, x, y);
    }

    setTileProvider(index, manual) {
      if (index < 0 || index >= TILE_PROVIDERS.length) return;
      const provider = TILE_PROVIDERS[index];
      this.tileProvider = index;
      this.tileCache.clear();
      this.tileFailures = 0;
      this.tilesOff = false;
      this.layers.tiles = true;
      const btn = $('#tiles-toggle');
      if (btn) btn.classList.add('active');
      const sel = $('#basemap');
      if (sel) sel.value = String(index);
      try { window.localStorage.setItem('maxfield.basemap', String(index)); } catch (err) { /* ignore */ }
      this.updateAttribution();
      if (manual) this.flashLegend(`底图已切换为 ${provider.name}`);
      this.dirty = true;
    }

    updateAttribution() {
      const el = $('#map-attribution');
      if (!el) return;
      const show = this.layers.tiles && !this.tilesOff;
      el.textContent = show ? TILE_PROVIDERS[this.tileProvider].attribution : '';
      el.hidden = !show;
    }

    tileImage(z, x, y) {
      const key = this.tileProvider + '/' + z + '/' + x + '/' + y;
      if (this.tileCache.has(key)) return this.tileCache.get(key);
      const img = new Image();
      img.onload = () => { this.tileFailures = 0; this.dirty = true; };
      img.onerror = () => {
        this.tileFailures += 1;
        if (this.tileFailures < 3) return;
        // 当前底图连续失败多次：尝试下一个来源（OSM 403 / 网络限制 / CDN 不可达都能兜住）。
        if (this.tileProvider < TILE_PROVIDERS.length - 1) {
          const failed = TILE_PROVIDERS[this.tileProvider];
          this.setTileProvider(this.tileProvider + 1, false);
          this.flashLegend(`底图 ${failed.name} 加载失败（403 常见于使用政策/网络限制），已自动切换为 ${TILE_PROVIDERS[this.tileProvider].name}`);
        } else if (!this.tilesOff) {
          this.tilesOff = true;
          this.layers.tiles = false;
          const btn = $('#tiles-toggle');
          if (btn) btn.classList.remove('active');
          this.updateAttribution();
          this.flashLegend('全部底图源都不可用，已切换为离线网格');
          this.dirty = true;
        }
      };
      img.src = this.tileUrl(z, x, y);
      this.tileCache.set(key, img);
      if (this.tileCache.size > 400) {
        const first = this.tileCache.keys().next().value;
        this.tileCache.delete(first);
      }
      return img;
    }

    drawTiles() {
      if (!this.layers.tiles || this.tilesOff) return;
      // 没有数据时不画底图（否则中心是 (0,0)，会去请求几内亚湾的瓦片）。
      if (!this.portals.length) return;
      const z = this.tileZoom();
      const size = Math.pow(2, z);
      const latToTileY = (lat) => this.mercY(lat, z) / 256;
      const lonToTileX = (lon) => (lon + 180) / 360 * size;
      // 屏幕四角 → 平面像素 → 经纬度 → 瓦片编号
      const tl = this.unproject(0, 0);
      const br = this.unproject(this.w, this.h);
      const ll0 = this.planeToLonLat(tl.x, tl.y);
      const ll1 = this.planeToLonLat(br.x, br.y);
      const x0 = Math.floor(lonToTileX(ll0.lon));
      const x1 = Math.floor(lonToTileX(ll1.lon));
      const y0 = Math.floor(latToTileY(ll0.lat));
      const y1 = Math.floor(latToTileY(ll1.lat));
      const invLat = (t) => {
        const n = Math.PI - 2 * Math.PI * t;
        return Math.atan(Math.sinh(n)) * 180 / Math.PI;
      };
      let drawn = 0;
      for (let tx = x0; tx <= x1; tx += 1) {
        if (tx < 0 || tx >= size) continue;
        for (let ty = y0; ty <= y1; ty += 1) {
          if (ty < 0 || ty >= size) continue;
          const img = this.tileImage(z, tx, ty);
          if (!img.complete || !img.naturalWidth) continue;
          const west = tx / size * 360 - 180;
          const east = (tx + 1) / size * 360 - 180;
          const north = invLat(ty / size);
          const south = invLat((ty + 1) / size);
          const [px0, py0] = this.lonLatToPlane(west, north);
          const [px1, py1] = this.lonLatToPlane(east, south);
          const [sx, sy] = this.project(px0, py0);
          const [ex, ey] = this.project(px1, py1);
          if (ex <= 0 || ey <= 0 || sx >= this.w || sy >= this.h) continue;
          this.ctx.drawImage(img, sx, sy, ex - sx, ey - sy);
          drawn += 1;
        }
      }
      if (drawn) {
        this.ctx.fillStyle = canvasTheme().tileDim;
        this.ctx.fillRect(0, 0, this.w, this.h);
      }
    }

    // -------------------------------------------------------------- drawing
    loop() {
      // 导出 GIF 期间地图暂时借用 this.ctx 画到离屏画布，动画循环不能同时重绘，
      // 否则会在瓦片预加载完成前用普通 <img> 瓦片污染导出画布。
      if (this.dirty && !this.exporting) {
        this.dirty = false;
        this.draw();
      }
      requestAnimationFrame(this.loop.bind(this));
    }

    draw() {
      const ctx = this.ctx;
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      ctx.clearRect(0, 0, this.w, this.h);
      ctx.fillStyle = canvasTheme().bg;
      ctx.fillRect(0, 0, this.w, this.h);
      this.drawTiles();
      this.drawGrid();
      if (this.result) {
        if (this.step.on) {
          this.drawSteps(this.result);
        } else {
          if (this.layers.fields) this.drawFields(this.result);
          if (this.layers.links) {
            this.drawLinks(this.result, null, this.hoverLink);
          } else if (this.hoverLink != null) {
            // Links 图层关闭时仍显示 hover 的单条高亮。
            this.drawLinks(this.result, null, this.hoverLink, true);
          }
          this.drawRoutes();
          this.drawItineraries();
        }
      }
      this.drawDrawn();
      if (this.layers.portals) this.drawPortals();
      this.drawDrawOverlay();
      this.drawLayerProbe();
      this.drawSelection();
      this.updateScale();
      this.updateLegend();
      this.updateAttribution();
    }

    niceStep(target) {
      const pow = Math.pow(10, Math.floor(Math.log10(Math.max(target, 1e-6))));
      const candidates = [1, 2, 5, 10].map((m) => m * pow);
      let best = candidates[0];
      candidates.forEach((c) => { if (Math.abs(c - target) < Math.abs(best - target)) best = c; });
      return best;
    }

    drawGrid() {
      const ctx = this.ctx;
      const mpp = 1 / this.view.k;
      const step = this.niceStep(mpp * 110);
      const tl = this.unproject(0, 0);
      const br = this.unproject(this.w, this.h);
      const x0 = Math.ceil(tl.x / step) * step;
      const x1 = br.x;
      const y0 = Math.ceil(br.y / step) * step;
      const y1 = tl.y;
      ctx.save();
      ctx.strokeStyle = canvasTheme().grid;
      ctx.fillStyle = canvasTheme().axis;
      ctx.lineWidth = 1;
      ctx.font = '10px ui-monospace, Consolas, monospace';
      for (let x = x0; x <= x1; x += step) {
        const [sx] = this.project(x, 0);
        ctx.beginPath();
        ctx.moveTo(Math.round(sx) + 0.5, 0);
        ctx.lineTo(Math.round(sx) + 0.5, this.h);
        ctx.stroke();
        ctx.fillText(fmtMeters(x), Math.round(sx) + 3, this.h - 5);
      }
      for (let y = y0; y <= y1; y += step) {
        const [, sy] = this.project(0, y);
        ctx.beginPath();
        ctx.moveTo(0, Math.round(sy) + 0.5);
        ctx.lineTo(this.w, Math.round(sy) + 0.5);
        ctx.stroke();
        ctx.fillText(fmtMeters(y), 4, Math.round(sy) - 3);
      }
      ctx.restore();
    }

    fieldColor(t) {
      return paletteField(t);
    }

    linkColor(t) {
      return paletteLink(t);
    }

    drawFields(result, maxOrder, highlightOrder) {
      const ctx = this.ctx;
      const light = canvasTheme() === CANVAS.light;
      const n = Math.max(1, result.fields.length - 1);
      const limit = maxOrder == null ? Infinity : maxOrder;
      const layerMode = this.layers.layers && maxOrder == null;
      const list = layerMode
        ? result.fields.slice().sort((a, b) => (a.depth || 0) - (b.depth || 0)
          || a.order - b.order)
        : result.fields;
      ctx.save();
      list.forEach((fld) => {
        if (fld.order > limit) return;
        const pts = fld.vertices.map((vi) => this.portals[vi]).filter(Boolean);
        if (pts.length < 3) return;
        const depth = fld.depth || 0;
        const color = layerMode
          ? LAYER_COLORS[depth % LAYER_COLORS.length]
          : this.fieldColor(fld.order / n);
        const current = highlightOrder != null && fld.order === highlightOrder;
        ctx.beginPath();
        pts.forEach((p, i) => {
          const [sx, sy] = this.project(p.x, p.y);
          if (i === 0) ctx.moveTo(sx, sy); else ctx.lineTo(sx, sy);
        });
        ctx.closePath();
        const fillBase = light ? (layerMode ? 0.34 : 0.30) : (layerMode ? 0.32 : 0.26);
        ctx.fillStyle = hexAlpha(color, current ? (light ? 0.46 : 0.42) : fillBase);
        ctx.fill();
        ctx.strokeStyle = hexAlpha(color, current ? 1 : (light ? 0.95 : 0.85));
        ctx.lineWidth = current ? 2.6 : (light ? 1.35 : 1.1);
        if (current) {
          ctx.shadowColor = color;
          ctx.shadowBlur = 10;
        }
        ctx.stroke();
        ctx.shadowBlur = 0;
      });
      ctx.restore();
    }

    drawLinks(result, maxOrder, highlightOrder, onlyCurrent) {
      const ctx = this.ctx;
      const light = canvasTheme() === CANVAS.light;
      const n = Math.max(1, result.links.length - 1);
      const limit = maxOrder == null ? Infinity : maxOrder;
      const ordered = highlightOrder != null
        ? result.links.slice().sort((a, b) => Number(a.order === highlightOrder)
          - Number(b.order === highlightOrder))
        : result.links;
      ctx.save();
      ctx.lineCap = 'round';
      ordered.forEach((link) => {
        if (link.order > limit) return;
        const current = highlightOrder != null && link.order === highlightOrder;
        if (onlyCurrent && !current) return;
        const a = this.portals[link.o];
        const b = this.portals[link.d];
        if (!a || !b) return;
        const [x1, y1] = this.project(a.x, a.y);
        const [x2, y2] = this.project(b.x, b.y);
        if (link.violation) {
          ctx.strokeStyle = 'rgba(255, 70, 90, 0.95)';
          ctx.lineWidth = 3.4;
          ctx.setLineDash([7, 4]);
          ctx.shadowColor = 'rgba(255, 70, 90, 0.9)';
          ctx.shadowBlur = 10;
        } else {
          if (current) {
            ctx.save();
            ctx.strokeStyle = light ? 'rgba(255, 255, 255, .95)' : 'rgba(8, 10, 16, .85)';
            ctx.lineWidth = light ? 7.4 : 6.8;
            ctx.setLineDash([]);
            ctx.beginPath();
            ctx.moveTo(x1, y1);
            ctx.lineTo(x2, y2);
            ctx.stroke();
            ctx.restore();
          }
          ctx.strokeStyle = this.linkColor(link.order / n);
          ctx.lineWidth = current ? 4.4 : (light ? 2.2 : 1.9);
          ctx.setLineDash([]);
          ctx.shadowColor = current ? ctx.strokeStyle : 'rgba(0, 0, 0, 0)';
          ctx.shadowBlur = current ? 12 : 0;
        }
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        if (current) {
          ctx.shadowBlur = 0;
          [a, b].forEach((p) => {
            if (!p) return;
            const [px, py] = this.project(p.x, p.y);
            ctx.beginPath();
            ctx.arc(px, py, 9, 0, Math.PI * 2);
            ctx.strokeStyle = canvasTheme().stepRing;
            ctx.lineWidth = 2;
            ctx.stroke();
          });
        }
      });
      ctx.restore();
    }

    /** 任务清单 hover：按 link 顺序高亮对应 link（null 取消）。 */
    setHoverLink(order) {
      const next = Number.isInteger(order) ? order : null;
      if (this.hoverLink === next) return;
      this.hoverLink = next;
      this.dirty = true;
    }

    /** 叠加路网路线（OSRM 返回的折线）。paths: 平面坐标数组。 */
    drawRoutes() {
      if (!this.routePaths.length) return;
      const ctx = this.ctx;
      ctx.save();
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      this.routePaths.forEach((path) => {
        if (!path || path.length < 2) return;
        ctx.beginPath();
        path.forEach(([x, y], idx) => {
          const [sx, sy] = this.project(x, y);
          if (idx === 0) ctx.moveTo(sx, sy);
          else ctx.lineTo(sx, sy);
        });
        ctx.strokeStyle = canvasTheme().routeHalo;
        ctx.lineWidth = 5.2;
        ctx.stroke();
        ctx.strokeStyle = canvasTheme().route;
        ctx.lineWidth = 2.2;
        ctx.stroke();
      });
      ctx.restore();
    }

    setRoutes(paths) {
      this.routePaths = Array.isArray(paths) ? paths : [];
      this.dirty = true;
    }

    /** 行程路线：每个探员一条连续折线（不同颜色）+ 起点/终点/途经点/禁行点。 */
    drawItineraries() {
      if (!this.itinPaths.length) return;
      const ctx = this.ctx;
      ctx.save();
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      this.itinPaths.forEach((item) => {
        const path = item && item.geometry;
        if (!path || path.length < 2) return;
        ctx.beginPath();
        path.forEach(([x, y], idx) => {
          const [sx, sy] = this.project(x, y);
          if (idx === 0) ctx.moveTo(sx, sy);
          else ctx.lineTo(sx, sy);
        });
        ctx.strokeStyle = canvasTheme().itinHalo;
        ctx.lineWidth = 6;
        ctx.stroke();
        ctx.strokeStyle = item.color || canvasTheme().itin;
        ctx.lineWidth = 3;
        ctx.stroke();
        // 起点 / 终点圆点
        const ends = [[path[0], 'start'], [path[path.length - 1], 'end']];
        ends.forEach(([pt]) => {
          const [sx, sy] = this.project(pt[0], pt[1]);
          ctx.beginPath();
          ctx.arc(sx, sy, 6, 0, Math.PI * 2);
          ctx.fillStyle = item.color || canvasTheme().itinEnd;
          ctx.fill();
          ctx.strokeStyle = canvasTheme().itinEndEdge;
          ctx.lineWidth = 1.5;
          ctx.stroke();
        });
      });
      // 途经点（仅当前编辑的探员）
      if (this.itinWaypoints.length) {
        this.itinWaypoints.forEach(([x, y], idx) => {
          const [sx, sy] = this.project(x, y);
          ctx.beginPath();
          ctx.arc(sx, sy, 6, 0, Math.PI * 2);
          ctx.fillStyle = canvasTheme().waypoint;
          ctx.fill();
          ctx.strokeStyle = canvasTheme().waypointEdge;
          ctx.lineWidth = 2;
          ctx.stroke();
          ctx.fillStyle = canvasTheme().waypointText;
          ctx.font = '700 11px ui-monospace, Consolas, monospace';
          ctx.textAlign = 'center';
          ctx.fillText(String(idx + 1), sx, sy - 12);
        });
      }
      // 禁行点（红色 ×）
      if (this.itinAvoid.length) {
        this.itinAvoid.forEach(([x, y]) => {
          const [sx, sy] = this.project(x, y);
          ctx.strokeStyle = 'rgba(255, 77, 109, 0.95)';
          ctx.lineWidth = 2.6;
          ctx.beginPath();
          ctx.moveTo(sx - 6, sy - 6);
          ctx.lineTo(sx + 6, sy + 6);
          ctx.moveTo(sx + 6, sy - 6);
          ctx.lineTo(sx - 6, sy + 6);
          ctx.stroke();
        });
      }
      ctx.restore();
    }

    setItineraries(items) {
      this.itinPaths = Array.isArray(items) ? items : [];
      this.itinWaypoints = [];
      this.itinPaths.forEach((item) => {
        if (item && item.selected) {
          this.itinWaypoints = item.waypoints || [];
        }
      });
      this.dirty = true;
    }

    setItinAvoid(points) {
      this.itinAvoid = Array.isArray(points) ? points : [];
      this.dirty = true;
    }

    /** 当前编辑探员命中哪个途经点（屏幕坐标，≤10px）。 */
    itinHandleAt(sx, sy) {
      for (let i = 0; i < this.itinWaypoints.length; i += 1) {
        const [x, y] = this.itinWaypoints[i];
        const [px, py] = this.project(x, y);
        if (Math.hypot(px - sx, py - sy) <= 10) return i;
      }
      return -1;
    }

    itinPointerDown(sx, sy) {
      const hit = this.itinHandleAt(sx, sy);
      const w = this.unproject(sx, sy);
      if (hit >= 0) {
        this.itinDrag = { index: hit, start: [w.x, w.y],
          orig: this.itinWaypoints[hit].slice() };
        this.itinWaypoints = this.itinWaypoints.map((p) => p.slice());
        return 'drag';
      }
      return 'add';
    }

    itinPointerMove(sx, sy) {
      if (!this.itinDrag) return;
      const w = this.unproject(sx, sy);
      const p = this.itinWaypoints[this.itinDrag.index];
      if (!p) return;
      p[0] = this.itinDrag.orig[0] + (w.x - this.itinDrag.start[0]);
      p[1] = this.itinDrag.orig[1] + (w.y - this.itinDrag.start[1]);
      this.dirty = true;
    }

    itinPointerUp() {
      if (!this.itinDrag) return null;
      const index = this.itinDrag.index;
      this.itinDrag = null;
      return index;
    }

    /**
     * 步骤模式：只显示已完成的 link / field；当前步高亮当前 link 与两端 portal，
     * 并标出执行该步的探员位置。
     */
    drawSteps(result) {
      const k = this.step.i;
      const assignments = result.assignments || [];
      if (this.layers.fields) this.drawFields(result, k, k);
      if (this.layers.links) this.drawLinks(result, k, k);
      const ass = assignments[k];
      if (!ass) return;
      const ctx = this.ctx;
      const origin = this.portals[ass.o];
      if (!origin) return;
      const [sx, sy] = this.project(origin.x, origin.y);
      ctx.save();
      ctx.beginPath();
      ctx.arc(sx, sy, 12, 0, Math.PI * 2);
      ctx.strokeStyle = canvasTheme().stepRing;
      ctx.lineWidth = 2;
      ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = canvasTheme().stepText;
      ctx.font = 'bold 11px ui-monospace, Consolas, monospace';
      ctx.fillText('A' + (ass.agent + 1), sx + 14, sy - 10);
      ctx.restore();
    }

    stopStepPlay() {
      if (this.step.timer) {
        clearInterval(this.step.timer);
        this.step.timer = null;
      }
      const btn = document.querySelector('[data-step="play"]');
      if (btn) btn.textContent = '▶';
    }

    stepTotal() {
      return (this.result && this.result.assignments) ? this.result.assignments.length : 0;
    }

    /** 按当前「探员筛选」返回步骤序号列表（元素是 assignments 的全局下标）。 */
    stepSeq() {
      const assignments = (this.result && this.result.assignments) || [];
      if (this.step.agent === 'all' || this.step.agent == null) {
        return assignments.map((_, i) => i);
      }
      const ag = Number(this.step.agent);
      const seq = [];
      assignments.forEach((a, i) => { if (Number(a.agent) === ag) seq.push(i); });
      return seq;
    }

    stepPos() {
      const seq = this.stepSeq();
      const pos = seq.indexOf(this.step.i);
      return pos >= 0 ? pos : 0;
    }

    setStepAgent(value) {
      this.stopStepPlay();
      this.step.agent = value == null ? 'all' : String(value);
      const seq = this.stepSeq();
      if (seq.length && !seq.includes(this.step.i)) this.step.i = seq[0];
      if (!seq.length) this.step.i = 0;
      this.updateStepUI();
      this.dirty = true;
    }

    stepToggle() {
      if (!this.result || !this.stepTotal()) return;
      this.step.on = !this.step.on;
      const seq = this.stepSeq();
      if (seq.length && !seq.includes(this.step.i)) this.step.i = seq[0];
      this.step.i = Math.max(0, Math.min(this.step.i, this.stepTotal() - 1));
      if (!this.step.on) this.stopStepPlay();
      this.updateStepUI();
      this.dirty = true;
    }

    stepSet(i) {
      if (!this.result) return;
      const total = this.stepTotal();
      this.step.on = true;
      this.step.i = clamp(i, 0, Math.max(0, total - 1));
      this.updateStepUI();
      this.dirty = true;
    }

    stepNext() {
      const seq = this.stepSeq();
      if (!seq.length) return;
      const pos = seq.indexOf(this.step.i);
      if (pos < 0) this.stepSet(seq[0]);
      else if (pos < seq.length - 1) this.stepSet(seq[pos + 1]);
    }

    stepPrev() {
      const seq = this.stepSeq();
      if (!seq.length) return;
      const pos = seq.indexOf(this.step.i);
      if (pos < 0) this.stepSet(seq[0]);
      else if (pos > 0) this.stepSet(seq[pos - 1]);
    }

    stepPlayToggle() {
      if (!this.result) return;
      this.step.on = true;
      if (this.step.timer) {
        this.stopStepPlay();
        this.updateStepUI();
        return;
      }
      const speed = parseInt((document.getElementById('step-speed') || {}).value || '400', 10);
      const btn = document.querySelector('[data-step="play"]');
      if (btn) btn.textContent = '⏸';
      this.step.timer = setInterval(() => {
        const seq = this.stepSeq();
        const pos = seq.indexOf(this.step.i);
        if (!seq.length || pos >= seq.length - 1) {
          this.stopStepPlay();
          this.updateStepUI();
          return;
        }
        this.stepNext();
      }, speed);
      this.updateStepUI();
    }

    stepExit() {
      this.stopStepPlay();
      this.step.on = false;
      this.step.i = 0;
      this.updateStepUI();
      this.dirty = true;
    }

    updateStepUI() {
      const bar = document.getElementById('step-bar');
      const toggle = document.getElementById('step-toggle');
      const info = document.getElementById('step-info');
      const label = document.getElementById('step-label');
      const gifBtn = document.getElementById('gif-btn');
      const agentSel = document.getElementById('step-agent');
      const total = this.stepTotal();
      const active = this.step.on && total > 0;
      if (toggle) toggle.classList.toggle('active', active);
      if (bar) bar.hidden = !active;
      if (info) info.hidden = !active;
      const seq = this.stepSeq();
      const pos = seq.indexOf(this.step.i);
      if (agentSel) {
        const agents = Array.from(new Set(((this.result && this.result.assignments) || [])
          .map((a) => Number(a.agent)))).sort((a, b) => a - b);
        const sig = agents.join(',');
        if (this._stepAgentSig !== sig) {
          this._stepAgentSig = sig;
          agentSel.innerHTML = '<option value="all">全部探员</option>'
            + agents.map((a) => `<option value="${a}">探员 ${a + 1}</option>`).join('');
        }
        if (this.step.agent !== 'all' && !agents.includes(Number(this.step.agent))) {
          this.step.agent = 'all';
        }
        agentSel.value = String(this.step.agent);
      }
      if (label) {
        if (!active) label.textContent = `0 / ${total}`;
        else if (this.step.agent === 'all') label.textContent = `${this.step.i + 1} / ${total}`;
        else label.textContent = `${pos >= 0 ? pos + 1 : 1} / ${seq.length} · 探员 ${Number(this.step.agent) + 1}`;
      }
      if (gifBtn) gifBtn.disabled = !(total > 0);
      if (info && active) {
        const ass = (this.result.assignments || [])[this.step.i];
        if (ass) {
          const a = ass.o; const b = ass.d;
          const link = (this.result.links || []).find((l) => l.order === this.step.i);
          const len = link ? fmtMeters(link.length_m) : '';
          info.textContent = `步骤 ${this.step.i + 1}/${total} · A${ass.agent + 1}：${a} → ${b}${len ? ' · ' + len : ''}`
            + (this.step.agent !== 'all' ? `（该探员第 ${pos >= 0 ? pos + 1 : 1}/${seq.length} 步）` : '');
        }
      }
    }

    /**
     * 浏览器内导出 GIF：按施工次序取帧，最近邻缩放到指定宽度，调色板量化后编码。
     * opts = { frames: 10..400, width: 200..1200 px, delay: 100..2000 ms/帧 }
     */
    async exportGif(progress, opts = {}) {
      const result = this.result;
      if (!result || !this.stepTotal()) throw new Error('没有可导出的步骤数据');
      const total = this.stepTotal();
      const framesWanted = clamp(parseInt(opts.frames, 10) || 120, 10, 400);
      const width = clamp(parseInt(opts.width, 10) || 640, 200, 1200);
      const delay = clamp(parseInt(opts.delay, 10) || 400, 100, 2000);
      const count = Math.min(framesWanted, total);
      const indices = [];
      for (let i = 0; i < count; i += 1) {
        indices.push(Math.round(i * (total - 1) / Math.max(1, count - 1)));
      }
      const saved = {
        on: this.step.on,
        i: this.step.i,
        tiles: this.layers.tiles,
        dpr: this.dpr,
        cx: this.view.cx,
        cy: this.view.cy,
        k: this.view.k,
      };
      const savedTileState = {
        provider: this.tileProvider,
        cache: this.tileCache,
        tilesOff: this.tilesOff,
      };
      const savedExporting = this.exporting;
      const savedCtx = this.ctx;
      this.exporting = true;
      try {
      this.stopStepPlay();
      this.step.on = true;
      // 导出前把整张方案自动缩放到视口内，避免当前缩放/平移导致画面被裁掉。
      this.fit();
      // 导出时换一块干净画布，并改用 CORS 方式加载的 OSM 官方底图瓦片：
      // 普通 <img> 瓦片跨域会污染 canvas，导致 getImageData 抛 SecurityError。
      this.tileProvider = 0;
      this.tilesOff = false;
      this.layers.tiles = true;
      const exportCache = new Map();
      this.tileCache = exportCache;
      const scale = width / Math.max(1, this.w);
      const height = Math.max(120, Math.round(this.h * scale));
      const exportCanvas = document.createElement('canvas');
      exportCanvas.width = width;
      exportCanvas.height = height;
      this.ctx = exportCanvas.getContext('2d', { willReadFrequently: true });
      // 矢量层按输出像素 1:1 渲染（不再先画在小画布再放大），文字/线条更清晰。
      this.dpr = scale;
        // 底图比屏幕瓦片至少高一级（2× 像素密度），避免放大后糊成一片；
        // 同时保证导出瓦片 URL 不与屏幕上普通 <img> 加载的瓦片相同，避免
        // 浏览器把非 CORS 缓存图复用到 CORS 请求上导致 canvas 被污染。
        const screenTileZ = this.tileZoom();
        const baseRaw = this.planeZoom + Math.log2(Math.max(this.view.k, 1e-6));
        this.forcedTileZoom = clamp(
          Math.max(
            screenTileZ + 1,
            Math.round(baseRaw + Math.log2(Math.max(scale, 0.1))) + 1,
          ), 2, 19,
        );
      // 预载当前视口的 OSM 官方瓦片（crossOrigin=anonymous，服务器返回 ACAO:*）。
      // 失败/超时的瓦片也写入 exportCache（naturalWidth=0 会被 drawTiles 跳过），
      // 避免 drawTiles 为缺失的瓦片再创建不带 CORS 的 <img>。
      if (this.portals.length) {
        const z = this.forcedTileZoom;
        const size = Math.pow(2, z);
        const latToTileY = (lat) => this.mercY(lat, z) / 256;
        const lonToTileX = (lon) => (lon + 180) / 360 * size;
        const tl = this.unproject(0, 0);
        const br = this.unproject(this.w, this.h);
        const ll0 = this.planeToLonLat(tl.x, tl.y);
        const ll1 = this.planeToLonLat(br.x, br.y);
        const x0 = Math.floor(lonToTileX(ll0.lon));
        const x1 = Math.floor(lonToTileX(ll1.lon));
        const y0 = Math.floor(latToTileY(ll0.lat));
        const y1 = Math.floor(latToTileY(ll1.lat));
          const jobs = [];
          const bust = this.forcedTileZoom === screenTileZ ? '?maxfield-gif=1' : '';
          const loadTile = (tx, ty) => new Promise((resolve) => {
          const key = '0/' + z + '/' + tx + '/' + ty;
          const img = new Image();
          img.crossOrigin = 'anonymous';
          let done = false;
          const finish = () => {
            if (done) return;
            done = true;
            exportCache.set(key, img);
            resolve();
          };
          img.onload = finish;
          img.onerror = finish;
          setTimeout(finish, 8000);
            img.src = `https://tile.openstreetmap.org/${z}/${tx}/${ty}.png${bust}`;
        });
        for (let tx = x0; tx <= x1; tx += 1) {
          if (tx < 0 || tx >= size) continue;
          for (let ty = y0; ty <= y1; ty += 1) {
            if (ty < 0 || ty >= size) continue;
            jobs.push(loadTile(tx, ty));
          }
        }
        if (jobs.length) await Promise.all(jobs);
      }
      const hasTiles = Array.from(exportCache.values()).some((im) => im && im.naturalWidth > 0);
      const drawAttr = () => {
        if (!hasTiles) return;
        // OSM 要求署名：把署名直接烧进 GIF 每帧右下角（像素坐标）。
        const ctx = this.ctx;
        ctx.save();
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        const attr = '© OpenStreetMap contributors';
        const fs = Math.max(9, Math.round(width / 80));
        ctx.font = `${fs}px system-ui, -apple-system, "Segoe UI", sans-serif`;
        const tw = ctx.measureText(attr).width;
        const x = Math.max(2, width - tw - 7);
        const y = height - fs - 4;
        ctx.fillStyle = 'rgba(255,255,255,0.78)';
        ctx.fillRect(x - 2, y - 1, tw + 5, fs + 3);
        ctx.fillStyle = '#1d2232';
        ctx.fillText(attr, x, y + fs - 1);
        ctx.restore();
      };
      // 取几张代表帧（首/中/尾）采样颜色，生成自适应调色板；避免只从一张帧
      // 取色丢掉施工过程中高亮/不同步骤的颜色。
      const samplePts = [];
      const totalPx = width * height;
      const stepPx = Math.max(1, Math.ceil((totalPx * 5) / 90000));
      const seen = new Set();
      const paletteFrames = [0, 0.25, 0.5, 0.75, 1].map((f) => Math.min(count - 1, Math.round(f * (count - 1))));
      for (const si of paletteFrames) {
        if (seen.has(si)) continue;
        seen.add(si);
        this.step.i = indices[si];
        this.draw();
        drawAttr();
        const img = this.ctx.getImageData(0, 0, width, height).data;
        for (let p = 0; p < totalPx; p += stepPx) {
          const q = p * 4;
          samplePts.push(img[q], img[q + 1], img[q + 2]);
        }
      }
      const palette = adaptivePalette(samplePts);
      const lut = paletteLookup(palette);
      const frames = [];
        for (let n = 0; n < indices.length; n += 1) {
          this.step.i = indices[n];
          this.draw();
          drawAttr();
          const img = this.ctx.getImageData(0, 0, width, height).data;
          const idx = new Uint8Array(width * height);
          for (let p = 0, q = 0; p < idx.length; p += 1, q += 4) {
            const key = ((img[q] >> 3) << 10) | ((img[q + 1] >> 3) << 5) | (img[q + 2] >> 3);
            idx[p] = lut[key];
          }
          frames.push(idx);
          if (progress) progress((n + 1) / indices.length);
          // 让出主线程，避免长任务卡死
          await new Promise((resolve) => setTimeout(resolve, 0));
        }
      return buildGif(width, height, frames, Math.max(2, Math.round(delay / 10)), palette);
      } finally {
        this.ctx = savedCtx;
        this.dpr = saved.dpr;
        this.forcedTileZoom = null;
        this.exporting = savedExporting;
        this.view.cx = saved.cx;
        this.view.cy = saved.cy;
        this.view.k = saved.k;
        this.step.on = saved.on;
        this.step.i = saved.i;
        this.layers.tiles = saved.tiles;
        this.tileProvider = savedTileState.provider;
        this.tileCache = savedTileState.cache;
        this.tilesOff = savedTileState.tilesOff;
        this.updateAttribution();
        this.dirty = true;
      }
    }

    toggleSelected(p) {
      if (this.selected.has(p.i)) this.selected.delete(p.i);
      else this.selected.add(p.i);
    }

    drawSelection() {
      if (!this.selMode) return;
      const ctx = this.ctx;
      const stroke = canvasTheme().selStroke;
      const drawShape = (s, alpha, dashed) => {
        if (!s) return;
        ctx.save();
        ctx.beginPath();
        if (s.type === 'circle') {
          const [cx, cy] = this.project(s.c[0], s.c[1]);
          ctx.arc(cx, cy, Math.max(1, s.r * this.view.k), 0, Math.PI * 2);
        } else {
          const pts = s.type === 'rect'
            ? [[s.a[0], s.a[1]], [s.b[0], s.a[1]], [s.b[0], s.b[1]], [s.a[0], s.b[1]]]
            : s.pts;
          pts.forEach((p, i) => {
            const [px, py] = this.project(p[0], p[1]);
            if (i === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
          });
          ctx.closePath();
        }
        // 约 40% 透明度填充（目标 7 需求），描边保持不透明
        ctx.fillStyle = canvasTheme().selFill + alpha + ')';
        ctx.fill();
        ctx.setLineDash(dashed ? [7, 5] : []);
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.restore();
      };
      drawShape(this.selShape, 0.4, false);
      drawShape(this.selDraft, 0.16, true);
      // 顶点手柄（可拖动）
      ctx.save();
      this.selHandles().forEach((h) => {
        const [hx, hy] = this.project(h[0], h[1]);
        ctx.beginPath();
        ctx.arc(hx, hy, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = '#fff';
        ctx.fill();
        ctx.strokeStyle = canvasTheme().selStroke;
        ctx.lineWidth = 1.6;
        ctx.stroke();
      });
      ctx.restore();
    }

    drawPortals() {
      const ctx = this.ctx;
      const outgoing = new Set();
      if (this.result && this.result.ownership) {
        (this.result.ownership.outgoing || []).forEach((i) => outgoing.add(i));
      }
      ctx.save();
      ctx.font = '10px ui-monospace, Consolas, monospace';
      this.portals.forEach((p) => {
        if (this.isPortalHidden(p)) return;
        const [sx, sy] = this.project(p.x, p.y);
        if (sx < -40 || sy < -40 || sx > this.w + 40 || sy > this.h + 40) return;
        const hull = outgoing.has(p.i);
        const hovered = this.hover && this.hover.i === p.i;
        ctx.beginPath();
        ctx.arc(sx, sy, hull ? 6 : 4.2, 0, Math.PI * 2);
        ctx.fillStyle = hull ? canvasTheme().portalOut : canvasTheme().portal;
        ctx.shadowColor = hull ? canvasTheme().portalOutHalo : canvasTheme().portalHalo;
        ctx.shadowBlur = hovered ? 16 : 6;
        ctx.fill();
        ctx.shadowBlur = 0;
        ctx.lineWidth = 1.1;
        ctx.strokeStyle = hovered ? canvasTheme().portalEdgeHover : canvasTheme().portalEdge;
        ctx.stroke();
        if (this.selected.has(p.i)) {
          ctx.beginPath();
          ctx.arc(sx, sy, 9, 0, Math.PI * 2);
          ctx.strokeStyle = canvasTheme().selected;
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }
        if (this.portals.length <= 120 || this._usedSet.size <= 120) {
          ctx.fillStyle = canvasTheme().portalLabel;
          ctx.fillText(String(p.i), sx + 6, sy - 6);
        }
      });
      ctx.restore();
    }

    /** 绘制工具：自定 link 折线（仅 portal↔portal）。 */
    drawDrawn() {
      if (!this.drawMode && !this.drawEdges.length) return;
      const ctx = this.ctx;
      ctx.save();
      ctx.lineWidth = 2.6;
      ctx.lineCap = 'round';
      ctx.strokeStyle = 'rgba(255, 196, 54, 0.95)';
      ctx.shadowColor = 'rgba(255, 196, 54, 0.55)';
      ctx.shadowBlur = 6;
      this.drawEdges.forEach(([a, b]) => {
        const pa = this.portals[a];
        const pb = this.portals[b];
        if (!pa || !pb) return;
        const [x1, y1] = this.project(pa.x, pa.y);
        const [x2, y2] = this.project(pb.x, pb.y);
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
      });
      ctx.restore();
    }

    /** 绘制工具：起点光圈、吸附光圈（画在最上层，隐藏 portal 也能看见吸附）。 */
    drawDrawOverlay() {
      if (!this.drawMode) return;
      const ctx = this.ctx;
      ctx.save();
      const ring = (p, color) => {
        if (!p) return;
        const [sx, sy] = this.project(p.x, p.y);
        ctx.beginPath();
        ctx.arc(sx, sy, 13, 0, Math.PI * 2);
        ctx.strokeStyle = color;
        ctx.lineWidth = 2.2;
        ctx.setLineDash([5, 3]);
        ctx.stroke();
        ctx.setLineDash([]);
      };
      const pa = this.drawPending != null ? this.portals[this.drawPending] : null;
      ring(pa, 'rgba(255, 196, 54, 0.95)');
      ring(this.drawSnap, 'rgba(109, 211, 255, 0.95)');
      ctx.restore();
    }

    updateScale() {
      if (!this.scaleText) return;
      const target = 90 / this.view.k;
      const step = this.niceStep(target);
      const px = step * this.view.k;
      this.scaleText.textContent = step >= 1000 ? fmtMeters(step) : fmtMeters(step);
      if (this.scaleLine) this.scaleLine.style.width = Math.round(px) + 'px';
    }

    updateLegend() {
      const legend = $('#map-legend');
      if (!legend) return;
      if (!this.result) { legend.hidden = true; return; }
      legend.hidden = false;
      const r = this.result.stats;
      const swatches = (label) => {
        const cells = PALETTE.map((c, i) =>
          `<span class="swatch" style="background:${c}" title="第 ${i + 1} 档"></span>`).join('');
        return `<div style="margin-top:6px">${label}</div><div class="legend-swatches">${cells}</div>`;
      };
      const layerMode = this.layers.layers;
      const layerSwatches = LAYER_COLORS.map((c, i) =>
        `<span class="swatch" style="background:${c}" title="第 ${i + 1} 层${i === LAYER_COLORS.length - 1 ? '及以上' : ''}"></span>`).join('');
      legend.innerHTML = layerMode ? `
        <div>Field 层数（浅 → 深，共 ${LAYER_COLORS.length} 档）</div>
        <div class="legend-swatches">${layerSwatches}</div>
        <div style="margin-top:4px;color:var(--muted)">点击地图任意位置显示该处层数</div>
        <div style="margin-top:6px">
          <span class="chip out">粉</span>
          <span class="chip in">青</span> Portals
        </div>
      ` : `
        ${swatches('Field 建造顺序（左早 → 右晚）')}
        ${swatches('Links 建造顺序（左早 → 右晚）')}
        <div style="margin-top:6px">
          <span class="chip out">粉</span>
          <span class="chip in">青</span> Portals
        </div>
        ${r.under_field_violations ? `<div style="margin-top:6px;color:var(--err)">红虚线 = Field 内超长 link</div>` : ''}
      `;
    }

    flashLegend(text) {
      const legend = $('#map-legend');
      if (!legend) return;
      legend.hidden = false;
      legend.textContent = text;
      setTimeout(() => { legend.hidden = !this.result; this.dirty = true; }, 3200);
    }

    updateHover(sx, sy) {
      let best = null;
      let bestD = 12 * 12;
      this.portals.forEach((p) => {
        if (this.isPortalHidden(p)) return;
        const [px, py] = this.project(p.x, p.y);
        const d = (px - sx) * (px - sx) + (py - sy) * (py - sy);
        if (d < bestD) { bestD = d; best = p; }
      });
      this.hover = best;
      this.dirty = true;
      if (!best) { this.hideTooltip(); return; }
      const [px, py] = this.project(best.x, best.y);
      const tip = this.tooltip;
      tip.hidden = false;
      tip.style.left = Math.min(this.w - 190, Math.max(6, px + 12)) + 'px';
      tip.style.top = Math.min(this.h - 70, Math.max(6, py - 10)) + 'px';
      const links = (this.result && this.result.links) || [];
      const linksIn = links.filter((l) => l.d === best.i).length;
      const linksOut = links.filter((l) => l.o === best.i).length;
      tip.innerHTML = `<b>${esc(best.name)}</b><br>
        <span class="k">keys</span> ${fmtInt(best.keys)} ·
        <span class="k">in-degree</span> ${fmtInt(best.in_degree)} ${best.sbul ? '· SBUL' : ''}${best.more_keys ? ' · MoreKeys' : ''}
        <br>
        <span class="k">links in</span> ${fmtInt(linksIn)} ·
        <span class="k">links out</span> ${fmtInt(linksOut)}<br>
        <span class="k">${best.lat.toFixed(6)}, ${best.lon.toFixed(6)}</span>`;
    }

    countFieldDepthAt(x, y) {
      const fields = (this.result && this.result.fields) || [];
      const portals = (this.result && this.result.portals) || [];
      let depth = 0;
      for (const fld of fields) {
        const idx = fld.vertices || [];
        if (idx.length !== 3) continue;
        const a = portals[idx[0]], b = portals[idx[1]], c = portals[idx[2]];
        if (!a || !b || !c) continue;
        if (pointInTriangle(x, y, a.x, a.y, b.x, b.y, c.x, c.y)) depth += 1;
      }
      return depth;
    }

    drawLayerProbe() {
      if (!this.layerProbe || !this.layers.layers) return;
      const ctx = this.ctx;
      const [sx, sy] = this.project(this.layerProbe.x, this.layerProbe.y);
      ctx.save();
      ctx.beginPath();
      ctx.arc(sx, sy, 6, 0, Math.PI * 2);
      ctx.fillStyle = canvasTheme().probeFill;
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = canvasTheme().probeStroke;
      ctx.stroke();
      const label = this.layerProbe.depth + ' 层';
      ctx.font = '600 12px system-ui, sans-serif';
      const tw = ctx.measureText(label).width;
      ctx.fillStyle = canvasTheme().probeBg;
      ctx.fillRect(sx + 10, sy - 16, tw + 10, 20);
      ctx.fillStyle = canvasTheme().probeText;
      ctx.fillText(label, sx + 15, sy - 2);
      ctx.restore();
    }

    hideTooltip() {
      if (this.tooltip) this.tooltip.hidden = true;
    }
  }

  // ================================================================== UI
  const map = new MaxfieldMap(
    $('#map'), $('#map-tooltip'), $('#scale-text'), $('#scale-line'));
  // 便于调试/自动化测试检查坐标换算（不影响正常使用）。
  window.app = { map };

  // 地图 Alt+点击：快速把 portal 加进/移出「指定顶点」（最多 3 个）。
  map.onVertexPick = (name) => {
    const el = $('#start-vertices');
    if (!el) return;
    const names = el.value.split(/[,，、;]/).map((x) => x.trim()).filter(Boolean);
    const at = names.indexOf(name);
    if (at >= 0) names.splice(at, 1);
    else {
      names.push(name);
      if (names.length > 3) names.splice(0, names.length - 3);
    }
    el.value = names.join(', ');
    showNotice('已选顶点：' + (names.join('、') || '（空）') +
      (names.length > 3 ? '' : '（Alt+点击可取消，最多 3 个）'));
    el.dispatchEvent(new Event('input', { bubbles: true }));
  };

  // ------------------------------------------------------------------ boot
  function wireDelayTips() {
    // [data-tip]：悬停 2 秒后显示说明（fixed 定位，跨面板）。
    let layer = null;
    let timer = null;
    const hide = () => {
      clearTimeout(timer);
      timer = null;
      if (layer) { layer.remove(); layer = null; }
    };
    document.querySelectorAll('[data-tip]').forEach((el) => {
      el.addEventListener('mouseenter', () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          hide();
          layer = document.createElement('div');
          layer.className = 'delay-tip';
          layer.textContent = el.getAttribute('data-tip');
          document.body.appendChild(layer);
          const r = el.getBoundingClientRect();
          const pad = 10;
          const width = layer.offsetWidth;
          let left = r.left;
          if (left + width > window.innerWidth - pad) {
            left = window.innerWidth - pad - width;
          }
          layer.style.left = Math.max(pad, left) + 'px';
          layer.style.top = (r.bottom + 8) + 'px';
        }, 2000);
      });
      el.addEventListener('mouseleave', hide);
      el.addEventListener('click', hide);
    });
  }

  function wireSidebars() {
    const left = $('#left-sidebar');
    const right = $('#right-sidebar');
    if (!left || !right) return;
    const leftBtn = $('#left-handle');
    const rightBtn = $('#right-handle');
    const leftClose = $('#left-close');
    const rightClose = $('#right-close');
    const mq = window.matchMedia ? window.matchMedia('(max-width: 900px)') : null;
    const isSmall = () => !!(mq && mq.matches);
    const small = isSmall();
    const stored = (key) => {
      try {
        const v = localStorage.getItem(key);
        return v == null ? null : v === '1';
      } catch (e) { return null; }
    };
    const state = {
      left: stored('maxfield.leftOpen'),
      right: stored('maxfield.rightOpen'),
    };
    if (state.left == null) state.left = !small;
    if (state.right == null) state.right = !small;
    const apply = () => {
      document.body.classList.toggle('left-open', state.left);
      document.body.classList.toggle('right-open', state.right);
      left.inert = !state.left;
      right.inert = !state.right;
      left.setAttribute('aria-hidden', state.left ? 'false' : 'true');
      right.setAttribute('aria-hidden', state.right ? 'false' : 'true');
      if (leftBtn) leftBtn.setAttribute('aria-expanded', state.left ? 'true' : 'false');
      if (rightBtn) rightBtn.setAttribute('aria-expanded', state.right ? 'true' : 'false');
    };
    const set = (side, open) => {
      state[side] = open;
      const other = side === 'left' ? 'right' : 'left';
      if (open && isSmall()) state[other] = false;
      try {
        localStorage.setItem(side === 'left' ? 'maxfield.leftOpen' : 'maxfield.rightOpen', open ? '1' : '0');
        if (open && isSmall()) localStorage.setItem(other === 'left' ? 'maxfield.leftOpen' : 'maxfield.rightOpen', '0');
      } catch (e) { /* ignore */ }
      apply();
      const target = open
        ? (side === 'left' ? leftClose : rightClose)
        : (side === 'left' ? leftBtn : rightBtn);
      if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
    };
    if (leftBtn) leftBtn.addEventListener('click', () => set('left', true));
    if (rightBtn) rightBtn.addEventListener('click', () => set('right', true));
    if (leftClose) leftClose.addEventListener('click', () => set('left', false));
    if (rightClose) rightClose.addEventListener('click', () => set('right', false));
    if (mq && mq.addEventListener) {
      mq.addEventListener('change', (e) => {
        if (!e.matches || !state.left || !state.right) return;
        state.right = false;
        try { localStorage.setItem('maxfield.rightOpen', '0'); } catch (err) { /* ignore */ }
        apply();
      });
    }
    apply();
  }

  async function boot() {
    wireForm();
    wireSidebars();
    wireDelayTips();
    wireImport();
    wireTips();
    wireTabs();
    wireMapButtons();
    wireBasemap();
    wireSteps();
    wireSelection();
    wireDraw();
    wireGifDialog();
    wireSettings();
    wireReuseDialogs();
    wireReplaceDialog();
    const iitcApplied = await wireIitcImport();
    applyTheme(themePref());
    setInterval(() => { if (themePref() === 'auto') applyTheme('auto'); }, 60000);
    restoreForm();
    try {
      const kh = JSON.parse(localStorage.getItem('maxfield.keyHave') || '{}');
      state.keyHave = (kh && typeof kh === 'object' && !Array.isArray(kh)) ? kh : {};
    } catch (e) { state.keyHave = {}; }
    updatePortalCount();
    updateEmptyHint();
    const badge = $('#portal-count');
    if (badge) {
      badge.addEventListener('click', () => {
        const box = $('#portal-warnings');
        if (box && state.portalWarnings.length) box.hidden = !box.hidden;
      });
    }
    map.resize();
    try {
      const cfg = await api('/api/config');
      state.config = cfg;
      const verBackend = $('#version-backend');
      const verMaxfield = $('#version-maxfield');
      if (verBackend) verBackend.textContent = `后端 v${cfg.version}`;
      if (verMaxfield) verMaxfield.textContent = `Maxfield ${cfg.maxfield_version}`;
      applyConfigLimits(cfg);
      applyAssistantConfig(cfg.assistant);
    } catch (err) {
      showError('无法连接后端：' + err.message);
    }
    refreshHistory();
    let restored = false;
    // 如果是带 ?iitc=<id> 打开的页面，刚导入的 portal 列表应保持为空结果视图，
    // 不能再自动恢复上一次任务的结果盖上来。
    if (!iitcApplied) {
      const last = localStorage.getItem('maxfield.lastJob');
      if (last) {
        try {
          const job = await api('/api/jobs/' + encodeURIComponent(last));
          if (job.state === 'done') {
            await loadJob(last);
            restored = true;
          } else if (job.state === 'running' || job.state === 'queued') {
            attachJob(job);
            restored = true;
          }
        } catch (err) { /* stale id: fall through to latest */ }
      }
      // 没有可恢复的任务时，自动打开最近一次成功的结果。
      if (!restored) await loadLatest();
    }
  }

  function applyConfigLimits(cfg) {
    const limits = cfg.limits || {};
    Object.entries(limits).forEach(([key, lim]) => {
      const input = $('#' + key);
      if (input) {
        input.min = lim.min;
        input.max = lim.max;
        input.dataset.min = lim.min;
        input.dataset.max = lim.max;
      }
    });
    if (!localStorage.getItem('maxfield.form')) {
      setParamInputs(cfg.defaults);
    }
  }

  function setParamInputs(defaults) {
    if (!defaults) return;
    ['num_agents', 'num_field_iterations', 'num_cpus', 'max_route_solutions',
      'max_route_runtime', 'walk_pace', 'max_sbul'].forEach((key) => {
      if (defaults[key] != null && $('#' + key)) $('#' + key).value = defaults[key];
    });
    if (defaults.under_field_limit != null) {
      $('#under_field_limit').value = defaults.under_field_limit;
      syncPresetFromLimit(defaults.under_field_limit);
    }
    if (defaults.output_csv != null) $('#output_csv').checked = !!defaults.output_csv;
    if (defaults.images != null) $('#images').checked = !!defaults.images;
    if (defaults.step_plots != null) $('#step_plots').checked = !!defaults.step_plots;
    if (defaults.mode && $('#mode')) { $('#mode').value = defaults.mode; syncModeInputs(); }
    if (defaults.layers != null && $('#layers')) $('#layers').value = defaults.layers;
    if (defaults.agent_strategy && $('#agent_strategy')) {
      $('#agent_strategy').value = defaults.agent_strategy;
    }
    if (defaults.path_first != null && $('#path_first')) {
      $('#path_first').checked = !!defaults.path_first;
    }
  }

  function syncPresetFromLimit(value) {
    const sel = $('#under_field_preset');
    const num = Number(value);
    if (num === 2000) sel.value = '2000';
    else if (num === 500) sel.value = '500';
    else if (num === 0) sel.value = '0';
    else sel.value = 'custom';
  }

  function wireMapButtons() {
    $$('[data-map]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const action = btn.dataset.map;
        if (action === 'zoom-in') map.zoomAt(map.w / 2, map.h / 2, 1.5);
        else if (action === 'zoom-out') map.zoomAt(map.w / 2, map.h / 2, 1 / 1.5);
        else if (action === 'fit') map.fit();
        else if (action === 'toggle-tiles') {
          if (map.tilesOff) { map.tilesOff = false; map.tileFailures = 0; }
          map.layers.tiles = !map.layers.tiles;
          btn.classList.toggle('active', map.layers.tiles);
          map.updateAttribution();
          map.dirty = true;
        } else if (action === 'toggle-fields') {
          map.layers.fields = !map.layers.fields;
          btn.classList.toggle('active', map.layers.fields);
          map.dirty = true;
        } else if (action === 'toggle-links') {
          map.layers.links = !map.layers.links;
          btn.classList.toggle('active', map.layers.links);
          map.dirty = true;
        } else if (action === 'toggle-portals') {
          map.layers.portals = !map.layers.portals;
          btn.classList.toggle('active', map.layers.portals);
          map.dirty = true;
        } else if (action === 'toggle-layers') {
          map.layers.layers = !map.layers.layers;
          btn.classList.toggle('active', map.layers.layers);
          map.updateLegend();
          map.dirty = true;
        }
        map.dirty = true;
      });
    });
  }

  // 分区（目标 7 升级）：地图上矩形/多边形/圆形圈选 portal，写入左侧
  // 「区域软约束」；区域名可改，加入/移除都直接改分区行。
  function wireSelection() {
    const btn = $('#sel-toggle');
    const panel = $('#sel-panel');
    if (!btn || !panel) return;
    const typeSel = $('#sel-type');
    const hint = $('#sel-hint');
    const hints = {
      rect: '矩形：按住左键拖出矩形；单击可单选/取消 Po，选中的 Po 会加入分区。',
      poly: '多边形：逐点单击添加顶点，回到起点或双击闭合；闭合后拖白点改顶点。',
      circle: '圆形：按住拖拽，圆心到光标距离为半径；闭合后拖白点改半径/圆心。',
    };
    const sync = () => {
      btn.classList.toggle('active', map.selMode);
      panel.hidden = !map.selMode;
      if (typeSel) typeSel.value = map.selShapeType;
      if (hint) hint.textContent = hints[map.selShapeType] || hints.rect;
      const nameEl = $('#sel-zone-name');
      if (nameEl && !nameEl.value.trim()) nameEl.value = '分区A';
      updateSelCount();
    };
    const clearShape = () => {
      map.selected.clear();
      map.selShape = null;
      map.selDraft = null;
      map.selHistory = [];
      map.selSave();
      map.dirty = true;
      updateSelCount();
    };
    const toggle = (on) => {
      map.selMode = (on === undefined) ? !map.selMode : !!on;
      if (!map.selMode) clearShape();
      else if (!map.selShape && !map.selDraft) map.selLoad();
      map.dirty = true;
      sync();
    };
    btn.addEventListener('click', () => {
      toggle();
      if (map.selMode) {
        showNotice('分区模式：' + (hints[map.selShapeType] || hints.rect)
          + ' 选好后点「加入分区」。');
      }
    });
    if (typeSel) {
      typeSel.addEventListener('change', () => {
        map.selShapeType = typeSel.value;
        clearShape();
        map.dirty = true;
        sync();
      });
    }
    const close = $('#sel-close');
    if (close) close.addEventListener('click', () => toggle(false));
    map.onSelection = () => updateSelCount();
    const undo = $('#sel-undo');
    if (undo) undo.addEventListener('click', () => map.selUndo());
    const share = $('#sel-share');
    if (share) share.addEventListener('click', () => map.selShare());
    document.addEventListener('keydown', (ev) => {
      if (!map.selMode) return;
      const tag = (ev.target && ev.target.tagName) || '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'z') {
        ev.preventDefault();
        map.selUndo();
      }
    });
    const clear = $('#sel-clear');
    if (clear) clear.addEventListener('click', () => { clearShape(); sync(); });
    ['sel-keep', 'sel-exclude', 'sel-invert'].forEach((id) => {
      const el = $('#' + id);
      if (el) el.addEventListener('click', () => applySelection(
        id === 'sel-keep' ? 'keep' : (id === 'sel-exclude' ? 'exclude' : 'invert')));
    });
    const replaceBtn = $('#sel-replace');
    if (replaceBtn) replaceBtn.addEventListener('click', () => openReplaceModal());
    sync();
  }

  // 绘制工具（需求 5）：点击两个 portal 画自定 link，只支持 portal↔portal。
  function wireDraw() {
    const btn = $('#draw-toggle');
    const panel = $('#draw-panel');
    if (!btn || !panel) return;
    const countEl = $('#draw-count');
    const namesEl = $('#draw-names');
    const portalName = (i) => (map.portals[i] && map.portals[i].name) || ('#' + i);
    const update = () => {
      if (countEl) countEl.textContent = `已绘制 ${map.drawEdges.length} 条`;
      if (!namesEl) return;
      if (!map.drawEdges.length) {
        namesEl.textContent = map.drawPending != null
          ? `起点：${portalName(map.drawPending)}，再点另一个 portal 完成`
          : '点击地图上的 portal 开始，再点另一个 portal 画一条已有 link；生成时会优先围绕这些 link 规划并复用；鼠标自动吸附。';
        return;
      }
      const recent = map.drawEdges.slice(-3).map(([a, b]) =>
        `${portalName(a)} ↔ ${portalName(b)}`);
      namesEl.textContent = recent.join('；')
        + (map.drawEdges.length > 3 ? ` … 共 ${map.drawEdges.length} 条` : '')
        + (map.drawPending != null ? `；起点：${portalName(map.drawPending)}` : '');
    };
    map.onDrawChange = () => { update(); saveForm(); };
    const setMode = (on) => {
      map.drawMode = !!on;
      btn.classList.toggle('active', map.drawMode);
      panel.hidden = !map.drawMode;
      map.canvas.classList.toggle('drawing', map.drawMode);
      if (map.drawMode) {
        // 绘制与分区互斥，避免点击语义冲突
        map.selMode = false;
        map.selDraft = null;
        const sp = $('#sel-panel');
        if (sp) sp.hidden = true;
        const sb = $('#sel-toggle');
        if (sb) sb.classList.remove('active');
        map.hideTooltip();
      } else {
        map.drawPending = null;
        map.drawSnap = null;
      }
      map.dirty = true;
      update();
    };
    btn.addEventListener('click', () => setMode(!map.drawMode));
    const close = $('#draw-close');
    if (close) close.addEventListener('click', () => setMode(false));
    const clear = $('#draw-clear');
    if (clear) clear.addEventListener('click', () => map.clearDraw());
    const undo = $('#draw-undo');
    if (undo) undo.addEventListener('click', () => {
      if (!map.drawEdges.length) return;
      map.drawEdges.pop();
      map.dirty = true;
      if (map.onDrawChange) map.onDrawChange();
    });
    window.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && map.drawMode) {
        if (map.drawPending != null) {
          map.drawPending = null;
          map.dirty = true;
          update();
        } else {
          setMode(false);
        }
      }
    });
    update();
  }

  function updateSelCount() {
    const el = $('#sel-count');
    if (el) el.textContent = `已选 ${map.selected.size} 个 portal`;
    const names = $('#sel-names');
    if (!names) return;
    const list = Array.from(map.selected).map((i) => {
      const p = map.portals.find((q) => q.i === i);
      return p ? p.name : String(i + 1);
    });
    names.textContent = list.length ? list.slice(0, 40).join('、')
      + (list.length > 40 ? ' …' : '') : '未选中任何 portal';
  }

  function selectedNames() {
    const names = new Set();
    map.selected.forEach((i) => {
      const portal = map.portals.find((p) => p.i === i);
      if (portal) names.add(portal.name);
    });
    return names;
  }

  function zoneName() {
    const el = $('#sel-zone-name');
    const v = el ? el.value.trim() : '';
    return v || '分区A';
  }

  function zoneLines(text) {
    return String(text || '').split('\n').filter((l) => l.trim());
  }

  function addSelectedToZone() {
    const names = selectedNames();
    if (!names.size) {
      showError('请先在地图上选择 portal');
      return;
    }
    const zonesEl = $('#zones');
    if (!zonesEl) {
      showError('页面缺少「区域软约束」输入框');
      return;
    }
    const name = zoneName();
    const lines = zoneLines(zonesEl.value);
    const members = new Map();
    const order = [];
    lines.forEach((l) => {
      const p = l.indexOf(':');
      if (p <= 0) return;
      const z = l.slice(0, p).trim();
      if (!z || members.has(z)) return;
      order.push(z);
      members.set(z, l.slice(p + 1).split(/[,，、]/).map((s) => s.trim()).filter(Boolean));
    });
    // 一个 Po 只属于一个分区：加入新分区时从其他分区移出
    members.forEach((arr, z) => {
      if (z === name) return;
      const rest = arr.filter((n) => !names.has(n));
      if (rest.length) members.set(z, rest);
      else members.delete(z);
    });
    const cur = members.get(name) || [];
    names.forEach((n) => { if (!cur.includes(n)) cur.push(n); });
    members.set(name, cur);
    const out = [];
    order.forEach((z) => { if (members.has(z)) out.push(`${z}: ${members.get(z).join(', ')}`); });
    if (!order.includes(name)) out.push(`${name}: ${cur.join(', ')}`);
    zonesEl.value = out.join('\n');
    zonesEl.dispatchEvent(new Event('input', { bubbles: true }));
    showNotice(`已加入分区「${name}」：${names.size} 个 portal（一个 Po 只属于一个分区，区域是软约束）。`);
  }

  function removeSelectedFromZone() {
    const names = selectedNames();
    if (!names.size) {
      showError('请先在地图上选择 portal');
      return;
    }
    const zonesEl = $('#zones');
    if (!zonesEl) return;
    const name = zoneName();
    const lines = zoneLines(zonesEl.value);
    const idx = lines.findIndex((l) => {
      const p = l.indexOf(':');
      return p > 0 && l.slice(0, p).trim() === name;
    });
    if (idx < 0) {
      showError(`区域软约束里还没有分区「${name}」`);
      return;
    }
    const rest = lines[idx].slice(lines[idx].indexOf(':') + 1)
      .split(/[,，、]/).map((s) => s.trim()).filter(Boolean)
      .filter((n) => !names.has(n));
    if (rest.length) lines[idx] = `${name}: ${rest.join(', ')}`;
    else lines.splice(idx, 1);
    zonesEl.value = lines.join('\n');
    zonesEl.dispatchEvent(new Event('input', { bubbles: true }));
    showNotice(rest.length
      ? `已从分区「${name}」移除 ${names.size} 个 portal。`
      : `分区「${name}」已空，分区行已移除。`);
  }

  function applySelection(kind) {
    if (kind === 'invert') {
      const flipped = new Set();
      map.portals.forEach((p) => {
        if (!map.selected.has(p.i)) flipped.add(p.i);
      });
      map.selected = flipped;
      map.dirty = true;
      updateSelCount();
      showNotice(`已反选：当前 ${flipped.size} 个 portal。`);
      return;
    }
    if (kind === 'keep') {
      addSelectedToZone();
      return;
    }
    if (kind === 'exclude') {
      removeSelectedFromZone();
    }
  }

  function wireBasemap() {
    const sel = $('#basemap');
    if (!sel) return;
    sel.value = String(map.tileProvider);
    sel.addEventListener('change', () => map.setTileProvider(Number(sel.value), true));
  }

  function wireSteps() {
    const toggle = $('#step-toggle');
    if (toggle) toggle.addEventListener('click', () => map.stepToggle());
    $$('[data-step]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const action = btn.dataset.step;
        if (action === 'prev') map.stepPrev();
        else if (action === 'next') map.stepNext();
        else if (action === 'play') map.stepPlayToggle();
      });
    });
    const speed = $('#step-speed');
    if (speed) {
      speed.value = window.localStorage.getItem('maxfield.stepspeed') || '400';
      speed.addEventListener('change', () => {
        try { window.localStorage.setItem('maxfield.stepspeed', speed.value); } catch (e) { /* ignore */ }
        if (map.step.timer) { map.stopStepPlay(); map.stepPlayToggle(); }
      });
    }
    const exit = $('#step-exit');
    if (exit) exit.addEventListener('click', () => map.stepExit());
    const agentSel = $('#step-agent');
    if (agentSel) {
      agentSel.addEventListener('change', () => map.setStepAgent(agentSel.value));
    }
    const gif = $('#gif-btn');
    if (gif) gif.addEventListener('click', () => openGifDialog());
    window.addEventListener('keydown', (ev) => {
      if (!map.step.on) return;
      if (ev.key === 'ArrowRight') { map.stepNext(); ev.preventDefault(); }
      else if (ev.key === 'ArrowLeft') { map.stepPrev(); ev.preventDefault(); }
      else if (ev.key === ' ') { map.stepPlayToggle(); ev.preventDefault(); }
    });
  }

  function gifFrameEstimate() {
    const total = map.stepTotal();
    const el = $('#gif-frames');
    const want = parseInt((el || {}).value || '120', 10) || 120;
    return Math.min(Math.max(10, want), Math.max(1, total));
  }

  function updateGifEstimate() {
    const el = $('#gif-estimate');
    if (!el) return;
    const total = map.stepTotal();
    if (!total) {
      el.textContent = '当前没有可导出的任务';
      return;
    }
    el.textContent = `共 ${total} 步 → 采样 ${gifFrameEstimate()} 帧`;
  }

  function openGifDialog() {
    if (!map.stepTotal()) {
      showError('还没有可导出的任务：先完成一次计算，或打开历史任务。');
      return;
    }
    const modal = $('#gif-modal');
    if (!modal) return;
    updateGifEstimate();
    modal.hidden = false;
    const first = $('#gif-frames');
    if (first) first.focus();
  }

  function closeGifDialog() {
    const modal = $('#gif-modal');
    if (modal) modal.hidden = true;
  }

  async function runGifExport() {
    closeGifDialog();
    const gif = $('#gif-btn');
    const label = gif ? gif.textContent : '';
    if (gif) { gif.disabled = true; gif.textContent = 'GIF 0%'; }
    try {
      const opts = {
        frames: parseInt(($('#gif-frames') || {}).value || '120', 10) || 120,
        width: parseInt(($('#gif-width') || {}).value || '480', 10) || 480,
        delay: parseInt(($('#gif-delay') || {}).value || '400', 10) || 400,
      };
      const bytes = await map.exportGif((p) => {
        if (gif) gif.textContent = 'GIF ' + Math.round(p * 100) + '%';
      }, opts);
      const blob = new Blob([bytes], { type: 'image/gif' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      const now = new Date();
      const p2 = (n) => String(n).padStart(2, '0');
      const stamp = `${now.getFullYear()}${p2(now.getMonth() + 1)}${p2(now.getDate())}${p2(now.getHours())}${p2(now.getMinutes())}`;
      a.href = url;
      a.download = `maxfield_steps_${stamp}.gif`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 8000);
      showNotice('分帧图已生成并开始下载');
    } catch (err) {
      showError('GIF 生成失败：' + (err && err.message ? err.message : err));
    } finally {
      if (gif) {
        gif.textContent = label;
        gif.disabled = !(map.stepTotal() > 0);
      }
      map.updateStepUI();
    }
  }

  function wireGifDialog() {
    const modal = $('#gif-modal');
    if (!modal) return;
    ['#gif-close', '#gif-cancel'].forEach((sel) => {
      const el = $(sel);
      if (el) el.addEventListener('click', closeGifDialog);
    });
    modal.addEventListener('click', (ev) => {
      if (ev.target === modal) closeGifDialog();
    });
    const frames = $('#gif-frames');
    if (frames) frames.addEventListener('input', updateGifEstimate);
    const go = $('#gif-go');
    if (go) go.addEventListener('click', runGifExport);
  }

  function wireTabs() {
    $$('.tabs button').forEach((btn) => {
      btn.addEventListener('click', () => {
        $$('.tabs button').forEach((b) => b.classList.remove('active'));
        $$('.tab-pane').forEach((p) => p.classList.remove('active'));
        btn.classList.add('active');
        $('#tab-' + btn.dataset.tab).classList.add('active');
      });
    });
  }

  // ------------------------------------------------------------------ form
  function collectParams() {
    const num = (id) => Number($('#' + id).value);
    return {
      num_agents: num('num_agents'),
      num_solutions: num('num_solutions'),
      max_sbul: num('max_sbul'),
      no_time_limit: $('#no_time_limit') ? $('#no_time_limit').checked : false,
      num_field_iterations: num('num_field_iterations'),
      num_cpus: num('num_cpus'),
      max_route_solutions: num('max_route_solutions'),
      max_route_runtime: num('max_route_runtime'),
      under_field_limit: num('under_field_limit'),
      walk_pace: num('walk_pace'),
      output_csv: $('#output_csv').checked,
      images: $('#images').checked,
      step_plots: $('#step_plots').checked,
      path_first: $('#path_first') ? $('#path_first').checked : true,
      mode: $('#mode').value || 'maximize',
      layers: $('#layers').value === 'max' ? 'max' : (Number($('#layers').value) || 3),
      agent_strategy: $('#agent_strategy') ? $('#agent_strategy').value : 'simultaneous',
      zones_text: $('#zones') ? $('#zones').value.trim() : '',
      zones_blocked_text: $('#zones-blocked') ? $('#zones-blocked').value.trim() : '',
      start_vertices: $('#start-vertices') ? $('#start-vertices').value.trim() : '',
      existing_links: (map.drawEdges || []).map(([a, b]) => [Number(a), Number(b)]),
    };
  }

  function saveForm() {
    localStorage.setItem('maxfield.portals', $('#portals').value);
    localStorage.setItem('maxfield.form', JSON.stringify(collectParams()));
    if ($('#hide_unused')) {
      localStorage.setItem('maxfield.hideUnused', $('#hide_unused').checked ? '1' : '0');
    }
  }

  function syncModeInputs() {
    // 竹笋层数（3–7 / 最大）仅竹笋模式显示；其它模式不显示。
    const mode = $('#mode').value || 'maximize';
    const wrap = $('#layers-wrap');
    if (wrap) wrap.hidden = mode !== 'bamboo';
    // 竹笋是确定性几何求解，不跑启发式迭代。
    const it = $('#num_field_iterations');
    if (it) {
      it.disabled = mode === 'bamboo';
      it.title = mode === 'bamboo'
        ? '竹笋为确定性几何求解，不使用迭代次数'
        : '';
    }
  }

  function restoreForm() {
    const text = localStorage.getItem('maxfield.portals');
    if (text) $('#portals').value = text;
    const form = localStorage.getItem('maxfield.form');
    let savedExisting = null;
    if (form) {
      try {
        const p = JSON.parse(form);
        ['num_agents', 'num_field_iterations', 'num_cpus',
          'max_route_solutions', 'max_route_runtime', 'under_field_limit',
          'num_solutions',
          'walk_pace', 'max_sbul']
          .forEach((key) => { if (p[key] != null) $('#' + key).value = p[key]; });
        ['output_csv', 'images', 'step_plots', 'path_first', 'no_time_limit'].forEach((key) => {
          if (p[key] != null) $('#' + key).checked = !!p[key];
        });
        if (p.mode && $('#mode')) $('#mode').value = p.mode;
        if (p.layers != null && $('#layers')) $('#layers').value = p.layers;
        // 旧版默认是 route；首次升级到同时行动时迁移一次，之后保留用户选择。
        if (p.agent_strategy === 'route'
          && !localStorage.getItem('maxfield.strategyMigrated')) {
          p.agent_strategy = 'simultaneous';
        }
        localStorage.setItem('maxfield.strategyMigrated', '1');
        if (p.agent_strategy && $('#agent_strategy')) {
          $('#agent_strategy').value = p.agent_strategy;
        }
        if (p.zones_text != null && $('#zones')) $('#zones').value = p.zones_text;
    if (p.zones_blocked_text != null && $('#zones-blocked')) {
      $('#zones-blocked').value = p.zones_blocked_text;
    }
        if (p.start_vertices && $('#start-vertices')) {
          $('#start-vertices').value = p.start_vertices;
        }
        if (Array.isArray(p.existing_links)) savedExisting = p.existing_links;
        syncPresetFromLimit($('#under_field_limit').value);
        syncModeInputs();
      } catch (e) { /* ignore */ }
    }
    const hideUnused = localStorage.getItem('maxfield.hideUnused');
    if ($('#hide_unused')) {
      $('#hide_unused').checked = hideUnused == null ? true : hideUnused !== '0';
    }
    map.hideUnused = $('#hide_unused') ? $('#hide_unused').checked : true;
    const parsed = parsePortals($('#portals').value);
    state.portals = parsed.portals;
    updatePortalCount(parsed.warnings);
    updateEmptyHint();
    map.setData(parsed.portals, null);
    if (savedExisting) {
      const n = parsed.portals.length;
      map.drawEdges = savedExisting
        .filter((l) => Array.isArray(l) && l.length === 2
          && Number.isInteger(l[0]) && Number.isInteger(l[1])
          && l[0] >= 0 && l[1] >= 0 && l[0] < n && l[1] < n
          && l[0] !== l[1])
        .map((l) => [l[0], l[1]]);
      if (map.onDrawChange) map.onDrawChange();
    }
  }

  function wireForm() {
    $('#portals').addEventListener('input', () => {
      applyPortalText($('#portals').value);
    });
    ['num_agents', 'num_field_iterations', 'num_cpus', 'max_route_solutions',
      'max_route_runtime', 'under_field_limit', 'walk_pace', 'num_solutions',
      'max_sbul'].forEach((id) => {
      $('#' + id).addEventListener('input', () => {
        if (id === 'under_field_limit') syncPresetFromLimit($('#' + id).value);
        saveForm();
      });
    });
    ['output_csv', 'images', 'step_plots', 'no_time_limit', 'hide_unused'].forEach((id) => {
      $('#' + id).addEventListener('change', saveForm);
    });
    if ($('#hide_unused')) {
      $('#hide_unused').addEventListener('change', () => {
        map.hideUnused = $('#hide_unused').checked;
        map.hideTooltip();
        map.dirty = true;
      });
    }
    ['mode', 'layers', 'agent_strategy'].forEach((id) => {
      const el = $('#' + id);
      if (!el) return;
      el.addEventListener('change', () => {
        syncModeInputs();
        saveForm();
      });
    });
    syncModeInputs();
    if ($('#zones')) $('#zones').addEventListener('input', saveForm);
    if ($('#zones-blocked')) $('#zones-blocked').addEventListener('input', saveForm);
    if ($('#gates')) $('#gates').addEventListener('input', saveForm);
    if ($('#start-vertices')) {
      $('#start-vertices').addEventListener('input', saveForm);
    }
    $('#under_field_preset').addEventListener('change', () => {
      const v = $('#under_field_preset').value;
      if (v !== 'custom') $('#under_field_limit').value = v;
      else $('#under_field_limit').focus();
      saveForm();
    });
    $('#plan-form').addEventListener('submit', (ev) => {
      ev.preventDefault();
      submitPlan();
    });
    $('#cancel-btn').addEventListener('click', cancelJob);
    $('#fill-example').addEventListener('click', fillExample);
    $('#clear-portals').addEventListener('click', () => {
      applyPortalText('');
    });
    if ($('#ai-btn')) $('#ai-btn').addEventListener('click', aiGenerate);
    if ($('#ai-input')) {
      $('#ai-input').addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
          ev.preventDefault();
          aiGenerate();
        }
      });
    }
  }

  // ------------------------------------------------------------ AI assistant
  function applyAssistantConfig(info) {
    const btn = $('#ai-btn');
    if (!btn) return;
    const configured = !!(info && info.configured);
    btn.disabled = !configured;
    btn.title = TM(configured
      ? '用大模型解析需求并填入参数（' + info.model + '）'
      : '未配置大模型：点击右上角 ⚙ 设置');
  }

  // ---------------------------------------------------------------- settings
  function wireSettings() {
    const modal = $('#settings-modal');
    if (!modal) return;
    $('#settings-btn').addEventListener('click', openSettings);
    $('#settings-close').addEventListener('click', () => { modal.hidden = true; });
    $('#settings-cancel').addEventListener('click', () => { modal.hidden = true; });
    modal.addEventListener('click', (ev) => { if (ev.target === modal) modal.hidden = true; });
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && !modal.hidden) modal.hidden = true;
    });
    $('#settings-save').addEventListener('click', saveSettings);
    $('#settings-clear').addEventListener('click', clearSettings);
    const reportBtn = $('#settings-report');
    if (reportBtn) reportBtn.addEventListener('click', reportError);
  }

  async function reportError() {
    const btn = $('#settings-report');
    const statusEl = $('#report-status');
    const rawError = () => {
      if (state.lastError) return state.lastError;
      const box = $('#error-box');
      if (box && !box.hidden && !box.classList.contains('notice')) return box.textContent || '';
      return '';
    };
    let params = {};
    try { params = collectParams(); } catch (e) { params = { _collect_error: String(e && e.message || e) }; }
    let jobSummary = null;
    if (state.job) {
      jobSummary = {
        id: state.job.id,
        state: state.job.state,
        progress: state.job.progress,
        message: state.job.message,
        error: state.job.error,
        params: state.job.params,
      };
    }
    const payload = {
      job_id: state.jobId || '',
      error: rawError(),
      portals_text: ($('#portals') && $('#portals').value) || '',
      params,
      client: {
        user_agent: navigator.userAgent || '',
        language: navigator.language || '',
        url: location.href,
        time: new Date().toISOString(),
        screen: { width: window.screen.width, height: window.screen.height },
        page_version: (state.config && state.config.version) || '',
        active_tab: (document.querySelector('.tabs button.active') || {}).dataset
          ? document.querySelector('.tabs button.active').dataset.tab : '',
        job: jobSummary,
        last_error: state.lastError || '',
        client_errors: state.clientErrors.slice(-20),
      },
    };
    if (btn) btn.disabled = true;
    if (statusEl) statusEl.textContent = TM('正在上传报告…');
    try {
      const res = await api('/api/report-error', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (statusEl) {
        statusEl.textContent = TM('已上传：' + (res.report_id || '') + '（' +
          Math.max(1, Math.round((res.bytes || 0) / 1024)) + ' KB，服务器文件 ' + (res.file || '') + '）');
      }
    } catch (err) {
      if (statusEl) statusEl.textContent = TM('上传失败：' + err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function updateSettingsStatus(info) {
    info = info || {};
    const keyHint = $('#set-key-hint');
    const status = $('#set-status');
    if (keyHint) {
      keyHint.textContent = TM(info.has_key ? '已保存 Key（留空保持不变）' : '尚未保存 Key');
    }
    if (!status) return;
    const parts = [info.configured ? '当前已接入' : '当前未接入'];
    if (info.configured && info.model) parts.push('模型：' + info.model);
    if (info.source === 'env') parts.push('· 来自服务端环境变量（保存后会覆盖为页面设置）');
    if (info.base_url) parts.push('· ' + info.base_url);
    status.textContent = TM(parts.join(' '));
  }

  async function openSettings() {
    const modal = $('#settings-modal');
    try {
      const res = await api('/api/assistant/config');
      const info = res.assistant || {};
      $('#set-base-url').value = info.base_url || '';
      $('#set-model').value = info.model || '';
      $('#set-timeout').value = info.timeout || 30;
      const themeEl = $('#set-theme');
      if (themeEl) themeEl.value = themePref();
      $('#set-key').value = '';
      updateSettingsStatus(info);
      modal.hidden = false;
      $('#set-base-url').focus();
    } catch (err) {
      showError('读取设置失败：' + err.message);
    }
  }

  async function saveSettings() {
    const btn = $('#settings-save');
    btn.disabled = true;
    try {
      const res = await api('/api/assistant/config', {
        method: 'POST',
        body: JSON.stringify({
          base_url: $('#set-base-url').value.trim(),
          api_key: $('#set-key').value.trim(),
          model: $('#set-model').value.trim(),
          timeout: Number($('#set-timeout').value || 30),
        }),
      });
      updateSettingsStatus(res.assistant || {});
      applyAssistantConfig(res.assistant || {});
      const themeEl = $('#set-theme');
      if (themeEl) applyTheme(themeEl.value || 'auto');
      $('#set-key').value = '';
      $('#settings-modal').hidden = true;
    } catch (err) {
      showError('保存设置失败：' + err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function clearSettings() {
    if (!window.confirm(T('清除服务器上保存的大模型配置？（环境变量配置仍会生效）'))) return;
    try {
      const res = await api('/api/assistant/config', { method: 'DELETE' });
      updateSettingsStatus(res.assistant || {});
      applyAssistantConfig(res.assistant || {});
      $('#set-key').value = '';
    } catch (err) {
      showError('清除设置失败：' + err.message);
    }
  }

  function applyAssistantParams(params) {
    const applied = [];
    const fieldId = { zones_text: 'zones', zones_blocked_text: 'zones-blocked',
      start_vertices: 'start-vertices' };
    Object.entries(params || {}).forEach(([key, value]) => {
      const el = $('#' + (fieldId[key] || key));
      if (!el) return;
      if (el.type === 'checkbox') el.checked = !!value;
      else el.value = value;
      applied.push(key);
    });
    if (params && params.under_field_limit != null) {
      syncPresetFromLimit(params.under_field_limit);
    }
    if (params && (params.mode || params.layers != null)) syncModeInputs();
    saveForm();
    return applied;
  }

  async function aiGenerate() {
    const input = $('#ai-input');
    const btn = $('#ai-btn');
    const explain = $('#ai-explain');
    const text = (input.value || '').trim();
    if (!text) { input.focus(); return; }
    btn.disabled = true;
    explain.hidden = false;
    explain.textContent = TM('正在解析…');
    try {
      const res = await api('/api/assistant', {
        method: 'POST',
        body: JSON.stringify({ text }),
      });
      const applied = applyAssistantParams(res.params || {});
      const parts = [];
      if (res.explain) parts.push(res.explain);
      if (applied.length) {
        const shown = applied.map((key) => {
          const el = $('#' + key);
          const val = !el ? ''
            : el.type === 'checkbox' ? (el.checked ? '开' : '关')
              : el.value;
          return key + '=' + val;
        });
        parts.push('已填入：' + shown.join('、'));
      } else {
        parts.push('没有可应用的参数');
      }
      if (res.model) parts.push('模型：' + res.model);
      explain.textContent = parts.join(' ｜ ');
    } catch (err) {
      explain.textContent = TM('解析失败：' + err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function fillExample() {
    try {
      const res = await fetch('/static/example.txt');
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const text = await res.text();
      applyPortalText(text);
    } catch (err) {
      showError('无法加载示例：' + err.message);
    }
  }

  function applyPortalText(text) {
    $('#portals').value = text;
    const parsed = parsePortals(text);
    state.portals = parsed.portals;
    updatePortalCount(parsed.warnings);
    updateEmptyHint();
    // portal 列表变了，旧的绘制下标不再可信，清空绘制，避免 link 指到别的 portal。
    map.clearDraw(true);
    map.setData(parsed.portals, null);
    if (map.onDrawChange) map.onDrawChange();
    saveForm();
  }

  async function applyIitcImport(imp) {
    const text = imp && imp.portals_text ? String(imp.portals_text) : '';
    if (!text.trim()) throw new Error('empty import');
    // 新的 IITC 上传代表一次全新的 portal 列表：停止旧任务轮询并清掉旧结果视图，
    // 否则主界面会继续显示上一次运行的结果。
    stopPolling();
    state.job = null;
    state.jobId = null;
    applyPortalText(text);
    setRunning(false);
    resetTaskView(state.portals);
    const pw = $('#progress-wrap');
    if (pw) pw.hidden = true;
    const logWrap = $('#log-wrap');
    if (logWrap) logWrap.hidden = true;
    hideError();
    const n = Number(imp.count) || state.portals.length;
    showNotice(TM('已从 IITC 导入') + ' [' + n + '] ' + TM('个 portal'));
  }

  async function wireIitcImport() {
    let applied = false;
    // Start from the current latest id so an ordinary page load does not
    // unexpectedly replace the form with an older upload.
    try {
      const latest = await api('/api/iitc/import/latest');
      state.iitcLastId = Number(latest.id) || 0;
    } catch (err) {
      state.iitcLastId = 0;
    }
    // A userscript may open the page with ?iitc=<id>.
    try {
      const params = new URLSearchParams(location.search);
      const raw = params.get('iitc');
      if (raw) {
        const id = parseInt(raw, 10);
        if (Number.isFinite(id) && id > 0) {
          const data = await api('/api/iitc/import/' + id);
          if (data && data.import) {
            await applyIitcImport(data.import);
            state.iitcLastId = Math.max(state.iitcLastId, id);
            applied = true;
          }
        }
        params.delete('iitc');
        const qs = params.toString();
        history.replaceState(null, '', location.pathname + (qs ? '?' + qs : '') + location.hash);
      }
    } catch (err) {
      showError(TM('IITC 导入加载失败：') + err.message);
    }
    const poll = async () => {
      if (document.hidden) return;
      try {
        const data = await api('/api/iitc/import/latest?after=' +
          encodeURIComponent(state.iitcLastId));
        if (data && data.import && Number(data.id) > state.iitcLastId) {
          state.iitcLastId = Number(data.id) || state.iitcLastId;
          try {
            await applyIitcImport(data.import);
          } catch (err) {
            showError(TM('IITC 导入加载失败：') + err.message);
          }
        } else if (data && Number(data.id) < state.iitcLastId) {
          state.iitcLastId = Number(data.id) || 0;
        }
      } catch (err) { /* keep polling after transient errors */ }
    };
    setInterval(poll, 2000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    return applied;
  }

  // ------------------------------------------------------------------ history reuse / replace
  let reusePayload = null;
  let replaceSelection = null;

  function applyRequestParams(params) {
    const fieldId = { zones_text: 'zones', zones_blocked_text: 'zones-blocked',
      start_vertices: 'start-vertices' };
    const numericFields = new Set(['num_agents', 'num_field_iterations', 'num_cpus',
      'max_route_solutions', 'max_route_runtime', 'under_field_limit', 'walk_pace',
      'num_solutions', 'max_sbul']);
    const checkboxFields = new Set(['output_csv', 'images', 'step_plots', 'path_first',
      'no_time_limit']);
    Object.entries(params || {}).forEach(([key, value]) => {
      if (key === 'existing_links' || key === 'bamboo_time_limit' || key === 'build_segments') return;
      const id = fieldId[key] || key;
      const el = $('#' + id);
      if (!el) return;
      if (checkboxFields.has(key)) { el.checked = !!value; return; }
      if (key === 'layers') {
        const v = (value === 'max' || value === 'auto' || value === 'maximum')
          ? 'max' : String(Number(value) || 3);
        if (Array.from(el.options).some((o) => o.value === v)) el.value = v;
        return;
      }
      if (key === 'mode' || key === 'agent_strategy') {
        const v = String(value || '');
        if (Array.from(el.options).some((o) => o.value === v)) el.value = v;
        return;
      }
      if (numericFields.has(key)) {
        const n = Number(value);
        if (isFinite(n)) el.value = n;
        return;
      }
      el.value = value == null ? '' : String(value);
    });
    syncPresetFromLimit($('#under_field_limit').value);
    syncModeInputs();
  }

  async function applyReferencePayload(payload, opts) {
    const req = payload || {};
    const portalsText = req.portals || '';
    const parsed = parsePortals(portalsText);
    if (!parsed.portals.length) {
      showError('该历史任务没有可复用的 portal 数据');
      return false;
    }
    stopPolling();
    state.job = null;
    state.jobId = null;
    localStorage.removeItem('maxfield.lastJob');
    setRunning(false);
    hideError();
    $('#portals').value = portalsText;
    applyRequestParams(req.params || {});
    state.portals = parsed.portals;
    updatePortalCount(parsed.warnings);
    updateEmptyHint();
    resetTaskView(parsed.portals);
    const clearSel = $('#sel-clear');
    if (clearSel) clearSel.click();
    if (map.selMode && !(opts && opts.select)) {
      const selBtn = $('#sel-toggle');
      if (selBtn) selBtn.click();
    }
    const n = parsed.portals.length;
    const rawLinks = (req.params && Array.isArray(req.params.existing_links))
      ? req.params.existing_links : [];
    map.drawEdges = rawLinks.filter((pair) => Array.isArray(pair) && pair.length === 2
        && Number.isInteger(pair[0]) && Number.isInteger(pair[1])
        && pair[0] >= 0 && pair[1] >= 0 && pair[0] < n && pair[1] < n
        && pair[0] !== pair[1])
      .map((pair) => [pair[0], pair[1]]);
    map.dirty = true;
    if (map.onDrawChange) map.onDrawChange();
    saveForm();
    if (opts && opts.select) {
      const selBtn = $('#sel-toggle');
      if (selBtn && !map.selMode) selBtn.click();
      showNotice(`已载入历史任务 ${req.job_id || ''}。请在地图上圈选要替换的 Po，再点「替换选中 Po」。`);
    } else if (opts && opts.run) {
      await submitPlan();
    } else {
      showNotice(`已引用历史任务 ${req.job_id || ''}：${parsed.portals.length} 个 Po，参数已载入，可修改后重新计算。`);
    }
    return true;
  }

  async function openReuseDialog(jobId) {
    const modal = $('#reuse-modal');
    if (!modal) return;
    let payload;
    try {
      payload = await api('/api/jobs/' + encodeURIComponent(jobId) + '/request');
    } catch (err) {
      showError('读取历史任务失败：' + (err.message === 'HTTP 404'
        ? '该任务没有保存的请求数据' : err.message));
      return;
    }
    reusePayload = payload;
    const req = payload || {};
    const params = req.params || {};
    const info = $('#reuse-info');
    if (info) {
      const n = parsePortals(req.portals || '').portals.length || req.num_portals || 0;
      info.textContent = `任务 ${jobId}：${modeLabel(params.mode || 'maximize')} ｜ PO ${n} 个`
        + ` ｜ 探员 ${params.num_agents || 1} 人 ｜ 方案 ${params.num_solutions || 1}`;
    }
    const agents = $('#reuse-agents');
    if (agents) agents.value = Math.max(1, Math.min(40, Number(params.num_agents) || 1));
    modal.hidden = false;
    if (agents) agents.focus();
  }

  function closeReuseDialog() {
    const modal = $('#reuse-modal');
    if (modal) modal.hidden = true;
    reusePayload = null;
  }

  async function reuseApply(opts) {
    if (!reusePayload) return;
    const agentsEl = $('#reuse-agents');
    if (agentsEl) {
      const n = Number(agentsEl.value);
      if (!Number.isInteger(n) || n < 1 || n > 40) {
        showError('探员数量需为 1–40 的整数');
        return;
      }
      reusePayload.params = Object.assign({}, reusePayload.params || {}, { num_agents: n });
    }
    const payload = reusePayload;
    closeReuseDialog();
    await applyReferencePayload(payload, opts);
  }

  function wireReuseDialogs() {
    const modal = $('#reuse-modal');
    if (!modal) return;
    ['#reuse-close', '#reuse-cancel'].forEach((sel) => {
      const el = $(sel);
      if (el) el.addEventListener('click', closeReuseDialog);
    });
    modal.addEventListener('click', (ev) => { if (ev.target === modal) closeReuseDialog(); });
    const draft = $('#reuse-draft');
    if (draft) draft.addEventListener('click', () => reuseApply({}));
    const select = $('#reuse-select');
    if (select) select.addEventListener('click', () => reuseApply({ select: true }));
    const run = $('#reuse-run');
    if (run) run.addEventListener('click', () => reuseApply({ run: true }));
  }

  function openReplaceModal() {
    const modal = $('#replace-modal');
    if (!modal) return;
    const selected = Array.from(map.selected || []).sort((a, b) => a - b);
    if (!selected.length) {
      showError('请先用「分区」工具圈选要替换的 Po，再点「替换选中 Po」');
      return;
    }
    replaceSelection = new Set(selected);
    const names = selected.map((i) => {
      const p = (map.portals || []).find((item) => item.i === i);
      return (p && p.name) || ('#' + i);
    });
    const info = $('#replace-info');
    if (info) {
      info.textContent = `将替换已选 ${selected.length} 个 Po：${names.slice(0, 8).join('、')}`
        + (names.length > 8 ? ' 等' : '');
    }
    $('#replace-text').value = '';
    $('#replace-file').value = '';
    modal.hidden = false;
    $('#replace-text').focus();
  }

  async function replaceSelectedPortals() {
    if (!replaceSelection || !replaceSelection.size) {
      showError('没有选中要替换的 Po');
      return;
    }
    const text = ($('#replace-text').value || '').trim();
    if (!text) {
      showError('请粘贴或上传要替换成的 Po 列表');
      return;
    }
    let data;
    try {
      const fd = new FormData();
      fd.append('file', new Blob([text], { type: 'text/plain;charset=utf-8' }), 'replace.txt');
      const res = await fetch('/api/import?min_portals=1', { method: 'POST', body: fd });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || ('HTTP ' + res.status));
      data = body;
    } catch (err) {
      showError('替换 Po 解析失败：' + err.message);
      return;
    }
    const replacementLines = String(data.portals_text || '')
      .split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!replacementLines.length) {
      showError('没有解析出可替换的 Po');
      return;
    }
    const currentText = $('#portals').value || '';
    const parsed = parsePortals(currentText);
    const removeLines = new Set();
    parsed.portals.forEach((p) => {
      if (replaceSelection.has(p.i)) removeLines.add(p.sourceLine);
    });
    const lines = currentText.split(/\r?\n/);
    const kept = lines.filter((_, idx) => !removeLines.has(idx));
    while (kept.length && !kept[kept.length - 1].trim()) kept.pop();
    const merged = kept.join('\n');
    const combined = (merged ? merged + '\n' : '') + replacementLines.join('\n');
    const hadDraw = (map.drawEdges || []).length;
    const replacedCount = replaceSelection.size;
    const parsedNow = parsePortals(combined);
    $('#portals').value = combined;
    state.portals = parsedNow.portals;
    updatePortalCount(parsedNow.warnings);
    updateEmptyHint();
    map.clearDraw(true);
    map.setData(parsedNow.portals, null);
    if (map.onDrawChange) map.onDrawChange();
    saveForm();
    const modal = $('#replace-modal');
    if (modal) modal.hidden = true;
    replaceSelection = null;
    const clearSel = $('#sel-clear');
    if (clearSel) clearSel.click();
    showNotice(`已替换 ${replacedCount} 个 Po 为 ${data.count} 个新 Po，当前共 `
      + `${parsedNow.portals.length} 个。`
      + (hadDraw ? '原有绘制 link 已清空（下标已变化），请按需重画。' : '')
      + '修改后可点「开始计算」。');
  }

  function wireReplaceDialog() {
    const modal = $('#replace-modal');
    if (!modal) return;
    const close = () => { modal.hidden = true; replaceSelection = null; };
    ['#replace-close', '#replace-cancel'].forEach((sel) => {
      const el = $(sel);
      if (el) el.addEventListener('click', close);
    });
    modal.addEventListener('click', (ev) => { if (ev.target === modal) close(); });
    const fileInput = $('#replace-file');
    if (fileInput) {
      fileInput.addEventListener('change', async () => {
        const file = fileInput.files && fileInput.files[0];
        if (!file) return;
        try {
          const fd = new FormData();
          fd.append('file', file);
          const res = await fetch('/api/import?min_portals=1', { method: 'POST', body: fd });
          const body = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(body.detail || ('HTTP ' + res.status));
          $('#replace-text').value = body.portals_text || '';
          showNotice(`已读取替换文件，共 ${body.count} 个 Po（可再编辑后替换）`);
        } catch (err) {
          showError('读取替换文件失败：' + err.message);
        } finally {
          fileInput.value = '';
        }
      });
    }
    const go = $('#replace-go');
    if (go) go.addEventListener('click', replaceSelectedPortals);
  }

  // ------------------------------------------------------------------ CSV import
  function wireImport() {
    const input = $('#portal-file');
    const field = $('#portal-field');
    if (!input || !field) return;
    $('#import-btn').addEventListener('click', () => input.click());
    input.addEventListener('change', () => {
      const file = input.files && input.files[0];
      input.value = '';
      if (file) importCsvFile(file);
    });
    ['dragenter', 'dragover'].forEach((name) => {
      field.addEventListener(name, (ev) => {
        ev.preventDefault();
        field.classList.add('drag');
      });
    });
    ['dragleave', 'drop'].forEach((name) => {
      field.addEventListener(name, (ev) => {
        ev.preventDefault();
        field.classList.remove('drag');
      });
    });
    field.addEventListener('drop', (ev) => {
      const file = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
      if (file) importCsvFile(file);
    });
  }

  // ------------------------------------------------------------------ tips
  // 参数名后的「!」提示：浮层挂在 <body> 下并 fixed 定位，能跨面板显示且永远在最上层。
  function wireTips() {
    const layer = document.createElement('div');
    layer.id = 'tip-layer';
    layer.hidden = true;
    document.body.appendChild(layer);

    function show(tip) {
      const body = tip.querySelector('.tip-body');
      if (!body) return;
      layer.innerHTML = body.innerHTML;
      layer.hidden = false;
      const r = tip.getBoundingClientRect();
      const pad = 12;
      const w = layer.offsetWidth;
      const h = layer.offsetHeight;
      let left = r.left;
      if (left + w > window.innerWidth - pad) left = window.innerWidth - pad - w;
      if (left < pad) left = pad;
      let top = r.bottom + 8;
      if (top + h > window.innerHeight - pad) top = Math.max(pad, r.top - h - 8);
      layer.style.left = left + 'px';
      layer.style.top = top + 'px';
    }

    function hide() { layer.hidden = true; }

    $$('.tip').forEach((tip) => {
      tip.addEventListener('mouseenter', () => show(tip));
      tip.addEventListener('mouseleave', hide);
      tip.addEventListener('focus', () => show(tip));
      tip.addEventListener('blur', hide);
    });
    window.addEventListener('resize', hide);
    window.addEventListener('scroll', hide, true);
  }

  async function importCsvFile(file) {
    if (file.size > 2 * 1024 * 1024) {
      showError('文件太大：CSV 上限 2 MB');
      return;
    }
    if (!/\.(csv|txt)$/i.test(file.name)) {
      showError('请选择 .csv 或 .txt 文件');
      return;
    }
    const btn = $('#import-btn');
    hideError();
    const oldLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = '导入中…';
    try {
      const form = new FormData();
      form.append('file', file, file.name);
      const res = await fetch('/api/import', { method: 'POST', body: form });
      const raw = await res.text();
      let data = null;
      try { data = raw ? JSON.parse(raw) : null; } catch (e) { data = { detail: raw }; }
      if (!res.ok) {
        throw new Error((data && data.detail) || ('HTTP ' + res.status));
      }
      applyPortalText(data.portals_text || '');
      const extra = data.warnings || [];
      if (extra.length) setPortalWarnings(extra);
    } catch (err) {
      showError('导入失败：' + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = oldLabel;
    }
  }

  function setPortalWarnings(warnings) {
    state.portalWarnings = warnings || [];
    const box = $('#portal-warnings');
    if (!box) return;
    if (!state.portalWarnings.length) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    box.innerHTML = `<div class="warn-head row between">
        <span>提醒（${state.portalWarnings.length}）</span>
        <button type="button" class="link-btn" id="warn-close">收起</button>
      </div>
      <ul class="warnings">${state.portalWarnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>`;
    box.hidden = false;
    const close = $('#warn-close');
    if (close) close.addEventListener('click', () => { box.hidden = true; });
  }

  function updatePortalCount(warnings) {
    const badge = $('#portal-count');
    const n = state.portals.length;
    badge.textContent = `${n} 个 portal`;
    badge.classList.toggle('err', n > 0 && n < 3);
    setPortalWarnings(warnings);
    if (warnings && warnings.length) {
      badge.textContent += ` · ${warnings.length} 条提醒`;
      badge.classList.add('clickable');
      badge.title = '点击查看提醒详情';
    } else {
      badge.classList.remove('clickable');
      badge.title = '';
    }
    updateModeEstimate();
  }

  // --------------------------------------------- geometry balance estimate
  // Heuristic, computed locally on import/paste: pick the largest-area
  // triangle among the portals' convex hull, split the plane by the three
  // rays from its centroid, and score how balanced the portal counts are.
  function convexHull(points) {
    const pts = points.map((p) => [p.lon, p.lat])
      .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cross = (o, a, b) =>
      (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const lower = [];
    for (const p of pts) {
      while (lower.length >= 2 &&
        cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) {
        lower.pop();
      }
      lower.push(p);
    }
    const upper = [];
    for (let i = pts.length - 1; i >= 0; i -= 1) {
      const p = pts[i];
      while (upper.length >= 2 &&
        cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) {
        upper.pop();
      }
      upper.push(p);
    }
    lower.pop();
    upper.pop();
    return lower.concat(upper);
  }

  function maxAreaTriangle(points) {
    let pts = points;
    if (pts.length > 90) {
      const step = Math.ceil(pts.length / 90);
      pts = pts.filter((_, i) => i % step === 0);
    }
    let best = null;
    let bestArea = 0;
    for (let i = 0; i < pts.length - 2; i += 1) {
      for (let j = i + 1; j < pts.length - 1; j += 1) {
        for (let k = j + 1; k < pts.length; k += 1) {
          const area = Math.abs(
            (pts[j][0] - pts[i][0]) * (pts[k][1] - pts[i][1]) -
            (pts[k][0] - pts[i][0]) * (pts[j][1] - pts[i][1]));
          if (area > bestArea) {
            bestArea = area;
            best = [pts[i], pts[j], pts[k]];
          }
        }
      }
    }
    return best;
  }

  function estimateGeometry(portals) {
    if (!portals || portals.length < 3) return null;
    const hull = convexHull(portals);
    const tri = maxAreaTriangle(hull.length >= 3 ? hull : portals);
    if (!tri) return null;
    const [a, b, c] = tri;
    const cx = (a[0] + b[0] + c[0]) / 3;
    const cy = (a[1] + b[1] + c[1]) / 3;
    const verts = [[a[0], a[1]], [b[0], b[1]], [c[0], c[1]]];
    const baseAngle = Math.atan2(verts[0][1] - cy, verts[0][0] - cx);
    const norm = (value) => {
      let x = value - baseAngle;
      while (x < 0) x += Math.PI * 2;
      while (x >= Math.PI * 2) x -= Math.PI * 2;
      return x;
    };
    const bounds = verts.map(
      (p) => norm(Math.atan2(p[1] - cy, p[0] - cx))).sort(
      (x, y) => x - y);
    const counts = [0, 0, 0];
    for (const p of portals) {
      const v = norm(Math.atan2(p.lat - cy, p.lon - cx));
      let sector = 2;
      for (let s = 0; s < 2; s += 1) {
        if (v < bounds[s + 1]) { sector = s; break; }
      }
      counts[sector] += 1;
    }
    const n = portals.length;
    const mean = n / 3;
    const variance = counts.reduce(
      (sum, value) => sum + (value - mean) ** 2, 0) / 3;
    const std = Math.sqrt(variance);
    const cv = mean > 0 ? std / mean : 0;
    const score = Math.max(0, Math.min(1, 1 - cv / Math.SQRT2));
    const pct = Math.round(score * 100);
    const level = pct >= 70 ? '高' : (pct >= 40 ? '中' : '低');
    const nameOf = (lon, lat) => {
      const hit = portals.find(
        (p) => Math.abs(p.lon - lon) < 1e-9 && Math.abs(p.lat - lat) < 1e-9);
      return hit ? hit.name : `${lon.toFixed(5)},${lat.toFixed(5)}`;
    };
    return {
      pct, level, counts, std, n,
      vertices: verts.map((p) => nameOf(p[0], p[1])),
    };
  }

  function maxBambooLayer(n) {
    const need = { 3: 7, 4: 16, 5: 43, 6: 124, 7: 367 };
    let best = 0;
    for (const layer of [3, 4, 5, 6, 7]) {
      if (n >= need[layer]) best = layer;
    }
    return best;
  }

  function recommendMode(est) {
    // 均衡度越高，越推荐嵌套更深的模式；仅提示，不改当前下拉框。
    if (est.pct >= 80 && est.n >= 7) return '竹笋（完全多重）';
    if (est.pct >= 60) return '三顶点多重';
    if (est.pct >= 40) return '双顶点多重';
    return '单顶点多重';
  }

  function updateModeEstimate() {
    const box = $('#mode-est');
    if (!box) return;
    const est = estimateGeometry(state.portals);
    if (!est) { box.hidden = true; return; }
    box.hidden = false;
    const dot = $('#est-dot');
    dot.classList.toggle('mid', est.level === '中');
    dot.classList.toggle('low', est.level === '低');
    const maxLayer = maxBambooLayer(est.n);
    $('#est-text').textContent =
      `几何均衡度 ${est.pct}%（${est.level}） · 三区 ${est.counts.join(' / ')} 个 Po · 标准差 ${est.std.toFixed(1)}`
      + (maxLayer ? ` · 竹笋可支撑 ${maxLayer} 重` : '');
    const recoEl = $('#est-reco');
    if (recoEl) {
      recoEl.hidden = false;
      recoEl.textContent = `推荐：${recommendMode(est)}`;
    }
    box.title = `最外三角形顶点：${est.vertices.join('、')}；三区 Po 数量标准差越小越均衡（几何启发式，仅供参考）`;
  }

  function updateEmptyHint() {
    const el = $('#map-empty');
    if (!el) return;
    // 提示条位于地图下方；导入 Po（或已有结果）后不再显示。
    el.hidden = Boolean(state.result) || state.portals.length > 0;
    el.textContent = '在左侧粘贴或上传 portal 列表，然后点击「开始计算」';
  }

  // ------------------------------------------------------------------ jobs
  function resetTaskView(portals) {
    // 开始新任务时清掉上一个任务的内容，恢复初始视图：
    // 地图只留 portal，任务清单/钥匙/输出文件/JSON 显示占位。
    state.result = null;
    state.solutions = null;
    state.solutionIndex = 0;
    const solBar = $('#solution-bar');
    if (solBar) {
      solBar.hidden = true;
      solBar.innerHTML = '';
    }
    state.files = [];
    state.activeAgent = 0;
    map.setData(portals && portals.length ? portals : [], null);
    const statsPane = $('#tab-stats');
    if (statsPane) {
      statsPane.innerHTML = '<p class="muted pad">还没有结果。填写参数并开始计算后，这里会显示 AP、link / field 数量与校验信息。</p>';
    }
    const placeholder = (text) =>
      `<p class="muted small" style="padding:10px">${text}</p>`;
    $('#tab-route').innerHTML = placeholder('任务清单将在计算完成后生成。');
    $('#tab-keys').innerHTML = placeholder('钥匙与准备将在计算完成后生成。');
    $('#tab-files').innerHTML = placeholder('暂无输出文件。');
    $('#tab-json').innerHTML = placeholder('结果 JSON 将在计算完成后生成。');
    updateEmptyHint();
  }

  async function submitPlan() {
    const parsed = parsePortals($('#portals').value);
    if (parsed.portals.length < 3) {
      showError('至少需要 3 个 portal（当前解析出 ' + parsed.portals.length + ' 个）');
      return;
    }
    const params = collectParams();
    if (!(params.num_agents >= 1)) { showError('探员数量至少为 1'); return; }
    if (!(params.walk_pace >= 5 && params.walk_pace <= 60)) {
      showError('步行配速需在 5–60 分钟/公里之间');
      return;
    }
    // 指定顶点的数量按模式校验（单顶点/扇区 1、双顶点 1–2、三顶点 1–3、最大化/竹笋 3）。
    const svCount = countStartVertexNames(params.start_vertices, parsed.portals);
    const svLimits = { single: [1, 1], sector: [1, 1], dual: [1, 2], triple: [1, 3], bamboo: [3, 3], maximize: [3, 3] };
    const svLabel = { single: '单顶点多重', sector: '扇区多重（单锚点）', dual: '双顶点多重', triple: '三顶点多重', bamboo: '竹笋', maximize: '最大化模式' };
    if (svCount) {
      const lim = svLimits[params.mode] || [3, 3];
      if (svCount < lim[0] || svCount > lim[1]) {
        const need = lim[0] === lim[1] ? `恰好 ${lim[0]} 个` : `${lim[0]}–${lim[1]} 个`;
        showError(`${svLabel[params.mode] || '该模式'}下「指定顶点」需要 ${need} portal 名（当前 ${svCount} 个）`);
        return;
      }
    }
    setRunning(true);
    hideError();
    try {
      const data = await api('/api/plan', {
        method: 'POST',
        body: JSON.stringify({ portals: $('#portals').value, params }),
      });
      state.result = null;
      state.files = [];
      resetTaskView(parsed.portals);
      attachJob(data.job);
      localStorage.setItem('maxfield.lastJob', data.job_id);
      refreshHistory();
    } catch (err) {
      setRunning(false);
      showError('提交失败：' + err.message);
    }
  }

  function attachJob(job) {
    state.job = job;
    state.jobId = job.id;
    localStorage.setItem('maxfield.lastJob', job.id);
    setRunning(true);
    hideError();
    if (job.state === 'done') {
      finishJob(job);
    } else if (job.state === 'failed') {
      finishFailed(job);
    } else {
      updateProgress(job);
      startPolling(job.id);
    }
  }

  function startPolling(jobId) {
    stopPolling();
    state.pollTimer = setInterval(() => pollJob(jobId), 1500);
    pollJob(jobId);
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function pollJob(jobId) {
    if (jobId !== state.jobId) {
      // 用户已切换到别的任务：不要再把这个任务的结果盖到界面上。
      stopPolling();
      return;
    }
    try {
      const job = await api('/api/jobs/' + encodeURIComponent(jobId) + '?log=1');
      if (jobId !== state.jobId) return;
      state.job = job;
      updateProgress(job);
      if (job.state === 'done') {
        stopPolling();
        finishJob(job);
      } else if (job.state === 'failed' || job.state === 'canceled') {
        stopPolling();
        finishFailed(job);
      }
    } catch (err) {
      if (jobId !== state.jobId) return;
      stopPolling();
      setRunning(false);
      showError('查询任务状态失败：' + err.message);
    }
  }

  function updateProgress(job) {
    $('#progress-wrap').hidden = false;
    const pct = Math.round((job.progress || 0) * 100);
    $('#progress-fill').style.width = pct + '%';
    $('#progress-pct').textContent = pct + '%';
    $('#progress-msg').textContent = job.message || job.state || '';
    const logWrap = $('#log-wrap');
    if (job.log && job.log.length) {
      logWrap.hidden = false;
      $('#job-log').textContent = job.log.join('\n');
      $('#log-count').textContent = `(${job.log.length} 行)`;
      const pre = $('#job-log');
      pre.scrollTop = pre.scrollHeight;
    }
    if (job.state === 'running' || job.state === 'queued') {
      $('#run-btn').textContent = '计算中…';
      renderRunningStats(job);
    }
  }

  // 结果出来前，概况页显示进度占位，避免「啥也没有」。
  function renderRunningStats(job) {
    const pane = $('#tab-stats');
    let grid = pane.querySelector('.stat-grid.running');
    if (!grid) {
      pane.innerHTML = '<div class="stat-grid running"></div>';
      grid = pane.querySelector('.stat-grid.running');
    }
    const pct = Math.round((job.progress || 0) * 100);
    const msg = String(job.message || job.state || '').replace(/\s+/g, ' ');
    const started = job.started_at ? new Date(job.started_at).getTime() : Date.now();
    const elapsed = Math.max(0, Math.round((Date.now() - started) / 1000));
    const used = job.started_at
      ? `${Math.floor(elapsed / 60)} 分 ${String(elapsed % 60).padStart(2, '0')} 秒`
      : '—';
    // 预计剩余时间按「已用时间 / 当前进度」线性外推；进度过低时不给数字，
    // 避免开始阶段的 0% 造成荒诞的预计完成时间。
    const frac = Math.min(1, Math.max(0, Number(job.progress) || 0));
    const eta = { text: '—', sub: '按已用时间与当前进度推算（仅供参考）' };
    const now = Date.now();
    // 后端 worker 上报的 heartbeat_at 是 Unix 秒（浮点），旧版本界面按毫秒
    // 交给 Date 解析会得到 1970 年的时间，从而显示成十几亿秒无心跳。
    let hbAt = 0;
    if (job.heartbeat_at) {
      const n = Number(job.heartbeat_at);
      if (Number.isFinite(n)) {
        hbAt = n < 1e12 ? n * 1000 : n;
      } else {
        const parsed = new Date(job.heartbeat_at).getTime();
        if (Number.isFinite(parsed)) hbAt = parsed;
      }
    }
    const hbAge = hbAt ? Math.max(0, Math.round((now - hbAt) / 1000)) : null;
    const noLimit = job.timeout === 0 || !!(job.params && job.params.no_time_limit);
    if (state.eta.jobId !== job.id) {
      state.eta = { jobId: job.id, frac, changedAt: now, stalled: false,
        finishAt: null };
    } else if (frac !== state.eta.frac) {
      state.eta.frac = frac;
      state.eta.changedAt = now;
      state.eta.stalled = false;
    } else if (now - state.eta.changedAt > 20000) {
      state.eta.stalled = true;
    }
    // 预计剩余时间只减不增：进度暂时不动时 elapsed 会继续变大，
    // 若每次都用 elapsed/frac 重算，显示会一步步「涨回去」。改为记录
    // 预计完成时刻（finishAt），每次只用更早的估算更新它。
    if (job.started_at && frac > 0.01) {
      const remain = Math.max(0, elapsed * (1 - frac) / frac);
      const finish = now + remain * 1000;
      if (state.eta.finishAt == null || finish < state.eta.finishAt) {
        state.eta.finishAt = finish;
      }
    }
    if (state.eta.finishAt != null) {
      const remainMs = state.eta.finishAt - now;
      if (remainMs <= 0) {
        eta.text = '即将完成';
      } else {
        const remain = remainMs / 1000;
        eta.text = remain >= 60
          ? `${Math.floor(remain / 60)} 分 ${Math.round(remain % 60)} 秒`
          : `${Math.ceil(remain)} 秒`;
      }
      const doneAt = new Date(state.eta.finishAt);
      eta.sub = remainMs <= 0
        ? '预计完成时间已到，正在收尾'
        : `预计完成 ${doneAt.toLocaleTimeString(uiLocale(), { hour12: false })}（本机时间）`;
    }
    if (job.state === 'queued') {
      eta.sub = '排队中，开始计算后估算';
    } else if (state.eta.stalled) {
      eta.sub = '进度超过 20 秒未更新，等待计算进程…';
    }
    let hbText = '—';
    let hbSub = '等待计算进程上报心跳';
    if (job.state === 'running') {
      if (hbAge == null) {
        hbText = '等待中';
        hbSub = '尚未收到计算进程心跳';
      } else if (hbAge <= 15) {
        hbText = `活跃 · ${hbAge}s 前`;
        hbSub = noLimit ? '无时间上限模式：进程仍在运行，不会自动终止' : '计算进程仍在运行';
      } else {
        hbText = `已 ${hbAge}s 无心跳`;
        hbSub = noLimit
          ? '无时间上限模式：进程仍在运行（可能正在大步骤计算，心跳间隔较长）'
          : `超过 15 秒没有心跳；${job.timeout ? `任务上限 ${Math.round(job.timeout)} 秒` : '任务不会自动超时'}`;
      }
    }
    const cards = [
      { k: '状态', v: job.state === 'queued' ? '排队中' : '计算中', cls: 'hot',
        d: job.state === 'queued' ? '等待空闲的计算进程'
          : (noLimit ? '无时间上限模式，进程持续运行' : '结果完成后自动刷新') },
      { k: '进度', v: pct + '%', d: msg || '生成 field 方案中' },
      { k: '已用时', v: used, d: '多进程生成阶段完成后进度会快速推进' },
      { k: '活跃心跳', v: hbText, d: hbSub },
      { k: '预计剩余时间', v: eta.text, d: eta.sub },
      { k: '任务', v: job.id, d: '在下方进度条可查看实时状态' },
    ];
    grid.innerHTML = cards.map((c) => `
      <div class="stat ${c.cls || ''}">
        <div class="k">${esc(c.k)}</div>
        <div class="v">${esc(c.v)}</div>
        ${c.d ? `<div class="k" style="margin-top:4px">${esc(c.d)}</div>` : ''}
      </div>`).join('');
  }

  async function finishJob(job) {
    updateProgress(job);
    setRunning(false);
    $('#progress-msg').textContent = '完成';
    try {
      if (!job.log || !job.log.length) {
        try {
          job = await api('/api/jobs/' + encodeURIComponent(job.id) + '?log=1');
          state.job = job;
          updateProgress(job);
        } catch (e) { /* 忽略：拿不到日志不影响结果展示 */ }
      }
      const result = await api('/api/jobs/' + encodeURIComponent(job.id) + '/result');
      if (state.jobId !== job.id) return;
      await loadResult(result);
      refreshHistory();
    } catch (err) {
      showError('获取结果失败：' + err.message);
      resetTaskView(state.portals);
      renderFailureStats(job, '计算失败');
      $('#progress-msg').textContent = '计算失败';
    }
  }

  function finishFailed(job) {
    setRunning(false);
    const canceled = job.state === 'canceled';
    $('#progress-msg').textContent = canceled ? '已取消' : '计算失败';
    showError((job.state === 'canceled' ? '任务已取消' : '计算失败') + (job.error ? '：' + job.error : ''));
    renderFailureStats(job, canceled ? '已取消' : '计算失败');
    if (job.log && job.log.length) {
      $('#log-wrap').hidden = false;
      $('#job-log').textContent = job.log.join('\n');
    }
    refreshHistory();
  }

  // 任务失败、结果获取失败或没有结果时，在右侧概况区明确显示红色「计算失败」。
  function renderFailureStats(job, label) {
    const pane = $('#tab-stats');
    if (!pane) return;
    const title = label || '计算失败';
    const cls = title === '已取消' ? 'warn' : 'bad';
    const jobId = (job && job.id) || state.jobId || '';
    const reason = (job && job.error) ? String(job.error) : '';
    const cards = [
      { k: '状态', v: title, cls, d: '未生成可用的计算结果' },
      { k: '任务', v: jobId || '—' },
    ];
    const reasonHtml = reason
      ? `<div class="stat ${cls === 'bad' ? 'bad' : 'warn'}" style="grid-column:1/-1">
           <div class="k">失败原因</div>
           <div class="stat-reason">${esc(reason)}</div>
         </div>`
      : '';
    pane.innerHTML = `<div class="stat-grid failed">`
      + cards.map((c) => `
        <div class="stat ${c.cls}">
          <div class="k">${esc(c.k)}</div>
          <div class="v">${esc(c.v)}</div>
          ${c.d ? `<div class="k" style="margin-top:4px">${esc(c.d)}</div>` : ''}
        </div>`).join('')
      + reasonHtml + `</div>`;
  }

  async function cancelJob() {
    if (!state.jobId) return;
    try {
      const job = await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/cancel', { method: 'POST' });
      state.job = job;
      if (job.state === 'canceled' || job.state === 'failed') {
        stopPolling();
        finishFailed(job);
      } else {
        $('#progress-msg').textContent = '正在取消…';
      }
    } catch (err) {
      showError('取消失败：' + err.message);
    }
  }

  async function loadResult(result) {
    const sols = (result && Array.isArray(result.solutions) && result.solutions.length > 1)
      ? result.solutions : null;
    state.solutions = sols;
    state.solutionIndex = 0;
    if (sols) result = sols[0];
    state.result = result;
    const portals = result.portals.map((p) => ({
      i: p.i, lat: p.lat, lon: p.lon, keys: p.keys, sbul: p.sbul,
      more_keys: p.more_keys, name: p.name,
    }));
    state.portals = portals;
    map.setData(portals, result);
    map.fit();
    updateEmptyHint();
    renderSolutionBar();
    renderStats(result);
    state.activeAgent = 0;
    renderRoute(result);
    renderKeys(result);
    renderJson(result);
    await refreshFiles();
  }

  function renderSolutionBar() {
    const bar = $('#solution-bar');
    if (!bar) return;
    const sols = state.solutions;
    if (!sols || sols.length < 2) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    bar.hidden = false;
    bar.innerHTML = `<span class="sol-title">方案切换（共 ${sols.length} 套，可分别查看/导出）</span>`
      + sols.map((s, i) => {
        const st = (s.stats) || {};
        return `<button type="button" class="sol-btn${i === state.solutionIndex ? ' active' : ''}" data-sol="${i}"
          title="AP ${fmtInt(st.ap || 0)} · 使用 ${fmtInt(st.used_portals || 0)} 个 PO · link ${fmtInt(st.num_links || 0)} · field ${fmtInt(st.num_fields || 0)}">`
          + `方案 ${i + 1}</button>`;
      }).join('');
    $$('.sol-btn', bar).forEach((btn) => {
      btn.addEventListener('click', () => selectSolution(Number(btn.dataset.sol)));
    });
  }

  function selectSolution(index) {
    const sols = state.solutions;
    if (!sols || !sols.length) return;
    const i = Math.max(0, Math.min(sols.length - 1, Number(index) || 0));
    if (i === state.solutionIndex) return;
    state.solutionIndex = i;
    const result = sols[i];
    state.result = result;
    const portals = result.portals.map((p) => ({
      i: p.i, lat: p.lat, lon: p.lon, keys: p.keys, sbul: p.sbul,
      more_keys: p.more_keys, name: p.name,
    }));
    state.portals = portals;
    map.setData(portals, result, true);
    renderSolutionBar();
    renderStats(result);
    state.activeAgent = 0;
    renderRoute(result);
    renderKeys(result);
    renderJson(result);
    refreshFiles();
  }

  // ------------------------------------------------------------------ render: stats
  function renderStats(result) {
    const s = result.stats;
    const pane = $('#tab-stats');
    const area = result.fields.reduce((acc, f) => acc + (f.area_m2 || 0), 0);
    const usedPortals = s.used_portals || s.num_portals;
    const perPortal = usedPortals ? Math.round(s.ap / usedPortals) : 0;
    const cards = [
      { k: '总 AP', v: fmtInt(s.ap), cls: 'hot',
        d: `portal ${fmtInt(s.ap_portals)} · link ${fmtInt(s.ap_links)} · field ${fmtInt(s.ap_fields)}` },
      { k: 'link 数', v: fmtInt(s.num_links), d: '每条 link 313 AP' },
      { k: 'field 数', v: fmtInt(s.num_fields), d: '每个 field 1250 AP' },
      { k: 'AP / portal', v: fmtInt(perPortal),
        d: s.used_portals
          ? `使用 ${fmtInt(s.used_portals)} / 输入 ${fmtInt(s.num_portals)} 个 portal · 越高越好`
          : '越高越好' },
      { k: s.agent_strategy === 'simultaneous' ? '全员步行' : '单 agent 总长',
        v: (((s.total_walk_m != null ? s.total_walk_m : s.single_agent_length_m) || 0) / 1000).toFixed(2), u: 'km',
        d: s.agent_strategy === 'simultaneous'
          ? `所有探员步行距离之和（配速 ${s.walk_pace != null ? s.walk_pace : (result.meta.params.walk_pace || 15)} 分钟/公里）`
          : '走完全程的步行距离（起点间距离）' },
      { k: '建造耗时', v: fmtClock(s.build_time_s), d: '含并行探员的模拟耗时' },
      { k: '总等待', v: fmtClock(s.total_wait_s || 0),
        d: '同时行动时因依赖未满足而显式等待的累计秒数' },
      { k: '探员数', v: fmtInt(s.num_agents),
        d: s.num_agents > 1
          ? (s.agent_strategy === 'round_robin'
            ? '轮流协作：队伍一起走，一人一步'
            : s.agent_strategy === 'simultaneous'
              ? '同时行动：全部 link 并行调度，求最短总工期'
              : '按路线分段：每名探员负责连续一段')
          : '同时施工的探员' },
      { k: '最多需 key', v: fmtInt(s.max_keys), d: '单个 portal 最多需要的 key' },
      { k: 'SBUL 总数', v: s.sbul_total != null ? fmtInt(s.sbul_total) : '—',
        d: '理论所需 SBUL 总数（每 portal 最多 4 个，出度 8/16/24/32/40）' },
      { k: 'Field 下 link', v: fmtInt(s.under_field_links), cls: s.under_field_violations ? 'bad' : 'ok',
        d: `超过 ${fmtMeters(result.meta.params.under_field_limit || 0)} 的 ${fmtInt(s.under_field_violations)} 条` },
      ...(s.existing_links ? [{ k: '已有 link', v: fmtInt(s.existing_links),
        d: `优先复用，其中 ${fmtInt(s.existing_links_reused || 0)} 条进入 field` }] : []),
      { k: '跨区 link', v: s.cross_zone_links ? fmtInt(s.cross_zone_links) : '—',
        cls: s.cross_zone_links ? 'warn' : '',
        d: s.cross_zone_links ? '允许串区：优先同区，允许跨区' : '未填区域时为 —' },
      { k: '禁止串区移动', v: s.zone_crossings ? fmtInt(s.zone_crossings) : '—',
        cls: s.zone_crossings ? 'warn' : '',
        d: s.zone_crossings
          ? '施工顺序在禁止串区区域间移动，仅提示'
          : '未填禁止串区时为 —' },
      { k: '生成模式',
        v: modeLabel(s.mode),
        d: s.mode === 'bamboo'
          ? '完全多重（竹笋）：外层三角形内递归中心点细分，均匀覆盖 N 层 field'
          : (s.mode === 'maximize' ? '随机搜索，AP 优先' : '多重启发式模板') },
      { k: '嵌套层数', v: s.layers ? fmtInt(s.layers) : '—', d: 'field 嵌套的最大层数' },
      { k: '建场段数', v: s.build_segments ? fmtInt(s.build_segments) : '—',
        d: '按位置把 field 分成若干段；段内依次建场，段间只走路' },
      { k: '回头路', v: fmtInt(s.backtrack_links || 0),
        cls: s.backtrack_links ? 'warn' : 'ok',
        d: s.backtrack_links ? '同一探员连续 A→B 后 B→A' : '未发现连续反向 link' },
      { k: '预计 MUs', v: fmtInt(Math.round(area / 1e6 * 2000)),
        d: '按每层 field 分别计 MU 后累加（2000 人/km² × 面积）' },
    ];
    pane.innerHTML = `<div class="stat-grid">${cards.map((c) => `
      <div class="stat ${c.cls || ''}">
        <div class="k">${esc(c.k)}</div>
        <div class="v">${c.v}${c.u ? ` <small>${c.u}</small>` : ''}</div>
        ${c.d ? `<div class="k" style="margin-top:4px">${esc(c.d)}</div>` : ''}
      </div>`).join('')}</div>`;

    // warnings
    if (result.warnings && result.warnings.length) {
      pane.innerHTML += `<h3 class="block">提醒</h3><ul class="warnings">${result.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>`;
    }

    // violations
    const bad = (result.links || []).filter((l) => l.violation);
    if (bad.length) {
      pane.innerHTML += `<h3 class="block">Field 内超长 link（${bad.length}）</h3>
        <table class="grid"><thead><tr><th>顺序</th><th>link</th><th>长度</th><th>被此面覆盖</th></tr></thead><tbody>
        ${bad.map((l) => `<tr class="violation"><td>#${l.order + 1}</td>
          <td>${l.o} → ${l.d}</td><td>${fmtMeters(l.length_m)}</td>
          <td>${Array.isArray(l.covered_by) ? l.covered_by.map((f) => 'face ' + f).join(', ') : (l.covered_by == null ? '-' : 'face ' + l.covered_by)}</td></tr>`).join('')}
        </tbody></table>`;
    } else {
      pane.innerHTML += `<p class="muted small" style="margin-top:12px">✔ 没有 link 违反「Field 下 Link 上限」（${fmtMeters(result.meta.params.under_field_limit || 0)}；0 = 未检测）。</p>`;
    }

    // key summary（与「钥匙与准备」共用 state.keyHave，两边联动）
    pane.innerHTML += `<div id="key-summary">${keySummaryHtml(result)}</div>`;
    bindKeyHaveInputs($('#key-summary'));
  }

  function keySummaryHtml(result) {
    const need = result.key_prep.map((k) => ({
      k, have: keyHaveOf(k), rem: keyRemainingOf(k),
    })).filter((it) => it.rem > 0).sort((a, b) => b.rem - a.rem);
    let html = `<h3 class="block">按 portal 的 key 需求（缺口）</h3>`;
    if (!need.length) {
      return html + `<p class="muted small">现有 key 已足够，无需额外准备。</p>`;
    }
    html += `<div class="table-wrap"><table class="grid key-table key-table-gap">
      <colgroup><col><col class="c-num"><col class="c-have"><col class="c-rem"></colgroup>
      <thead><tr><th>po名</th><th>需要</th><th>现有</th><th>待准备</th></tr></thead><tbody>
      ${need.map(({ k, have, rem }) => `<tr><td class="key-po-name" title="${esc(k.name)}">${esc(k.name)}</td><td>${fmtInt(k.needed)}</td>
        <td><input type="number" class="key-have-input" data-portal="${esc(k.name)}" min="0" step="1" value="${esc(String(have))}" title="可手动输入现有 key（与「钥匙与准备」联动，仅本地显示）"></td>
        <td style="color:var(--warn)">${fmtInt(rem)}</td></tr>`).join('')}
      </tbody></table></div>`;
    return html;
  }

  // ------------------------------------------------------------------ render: route
  function renderRoute(result) {
    const pane = $('#tab-route');
    if (map) map.setHoverLink(null);
    const byAgent = new Map();
    result.assignments.forEach((a) => {
      if (!byAgent.has(a.agent)) byAgent.set(a.agent, []);
      byAgent.get(a.agent).push(a);
    });
    const agents = Array.from(byAgent.keys()).sort((a, b) => a - b);
    if (!agents.length) {
      pane.innerHTML = '<p class="muted pad">没有探员分配。</p>';
      return;
    }
    if (!byAgent.has(state.activeAgent)) state.activeAgent = agents[0];
    const list = byAgent.get(state.activeAgent) || [];
    const nameOf = (i) => (result.portals[i] && result.portals[i].name) || ('#' + i);
    pane.innerHTML = `
      <div class="agent-pick">${agents.map((a) => `<button data-agent="${a}" class="${a === state.activeAgent ? 'active' : ''}">探员 ${a + 1}（${byAgent.get(a).length} link）</button>`).join('')}</div>
      <ol class="route">${list.map((a) => `
        <li data-order="${a.order}" tabindex="0">
          <span class="n">#${a.order + 1}</span>
          <span class="paths">${esc(nameOf(a.o))} <span class="arrow">→</span> ${esc(nameOf(a.d))}
            <span class="muted"> · ${fmtMeters(result.links[a.order] ? result.links[a.order].length_m : 0)}</span>
            ${a.walk_m ? `<span class="walk"> · 步行 ${fmtMeters(a.walk_m)}</span>` : ''}
            ${a.wait_s > 0.5 ? `<span class="walk"> · 等待 ${fmtClock(a.wait_s)}</span>` : ''}
          </span>
          <span class="meta">出发 ${fmtClock(a.arrive)}<br>完成 ${fmtClock(a.depart)}</span>
        </li>`).join('')}</ol>
      <p class="muted small">时间相对计划开始；步行距离 = 从上一个 link 起点走到本 link 起点（玩家投完 link 仍站在起点）；等待 = 因 link 依赖未满足在原地等待的时间（计入出发时刻）。同时行动模式下各探员并行施工、按最短工期排程。</p>`;
    $$('[data-agent]', pane).forEach((btn) => {
      btn.addEventListener('click', () => {
        state.activeAgent = Number(btn.dataset.agent);
        renderRoute(result);
      });
    });
    $$('li[data-order]', pane).forEach((li) => {
      const order = Number(li.dataset.order);
      const enter = () => map.setHoverLink(order);
      const leave = () => { if (map.hoverLink === order) map.setHoverLink(null); };
      li.addEventListener('mouseenter', enter);
      li.addEventListener('mouseleave', leave);
      li.addEventListener('focus', enter);
      li.addEventListener('blur', leave);
    });
  }

  // ------------------------------------------------------------------ render: keys
  function keyHaveOf(k) {
    const v = state.keyHave[k.name];
    if (v === undefined || v === null || v === '' || !Number.isFinite(Number(v))) return k.have;
    return Math.max(0, Math.round(Number(v)));
  }

  function keyRemainingOf(k) {
    return k.more_keys ? 0 : Math.max(0, k.needed - keyHaveOf(k));
  }

  function bindKeyHaveInputs(root) {
    $$('.key-have-input', root).forEach((inp) => {
      inp.addEventListener('change', () => {
        const name = inp.dataset.portal || '';
        const raw = String(inp.value || '').trim();
        if (raw === '') delete state.keyHave[name];
        else {
          const v = Number(raw);
          if (Number.isFinite(v)) state.keyHave[name] = Math.max(0, Math.round(v));
        }
        try { localStorage.setItem('maxfield.keyHave', JSON.stringify(state.keyHave)); } catch (e) { /* ignore */ }
        syncKeyViews();
      });
    });
  }

  function syncKeyViews() {
    const result = state.result;
    if (!result) return;
    const summary = $('#key-summary');
    if (summary) {
      summary.innerHTML = keySummaryHtml(result);
      bindKeyHaveInputs(summary);
    }
    const pane = $('#tab-keys');
    const top = pane ? pane.scrollTop : 0;
    renderKeys(result);
    if (pane) pane.scrollTop = top;
  }

  function renderKeys(result) {
    const pane = $('#tab-keys');
    const nameOf = (i) => (result.portals[i] && result.portals[i].name) || ('#' + i);
    const chips = (ids, cls) => ids.length
      ? `<div class="chips">${ids.map((i) => `<span class="chip ${cls}">${esc(nameOf(i))}</span>`).join('')}</div>`
      : '<p class="muted small">无</p>';
    const numAgents = Math.max(1, (result.stats && result.stats.num_agents) || result.agent_keys.length || 1);
    const perAgent = [];
    for (let a = 0; a < numAgents; a++) {
      const m = new Map();
      (result.agent_keys[a] || []).forEach((it) => m.set(it.portal, it.needed));
      perAgent.push(m);
    }
    const agentHeads = Array.from({ length: numAgents }, (_, a) => `<th>探员 ${a + 1}</th>`).join('');
    const sort = state.keySort || { key: 'default', dir: 1 };
    const indexed = result.key_prep.map((k, idx) => ({ k, idx, have: keyHaveOf(k), rem: keyRemainingOf(k) }));
    if (sort.key && sort.key !== 'default') {
      const dir = sort.dir < 0 ? -1 : 1;
      const val = (it) => {
        if (sort.key === 'portal') return String(it.k.name || '').localeCompare(String(it.k.name || ''), uiLocale());
        if (sort.key === 'sb') return Number(it.k.sbul_used || 0);
        if (sort.key === 'needed') return Number(it.k.needed || 0);
        if (sort.key === 'have') return Number(it.have || 0);
        if (sort.key === 'remaining') return Number(it.rem || 0);
        return 0;
      };
      indexed.sort((a, b) => {
        const va = val(a); const vb = val(b);
        let cmp = 0;
        if (typeof va === 'string') cmp = va < vb ? -1 : (va > vb ? 1 : 0);
        else cmp = va - vb;
        if (cmp === 0) cmp = a.idx - b.idx;
        return cmp * dir;
      });
    }
    const rows = indexed.map(({ k, have, rem }) => {
      const cells = perAgent.map((m) => {
        const n = m.get(k.portal) || 0;
        return `<td class="${n ? 'k-keys' : 'muted'}">${n ? fmtInt(n) : '—'}</td>`;
      }).join('');
      return `<tr><td class="key-po-name" title="${esc(k.name)}">${esc(k.name)}</td>`
        + `<td class="${k.sbul_used ? 'k-keys' : 'muted'}" title="出度 ${k.out_degree || 0}：${k.sbul_used ? `需 ${k.sbul_used} 个 SBUL` : '8 出度内，不需要 SBUL'}">${fmtInt(k.sbul_used || 0)}</td>`
        + `<td>${fmtInt(k.needed)}</td>`
        + `<td><input type="number" class="key-have-input" data-portal="${esc(k.name)}" min="0" step="1" value="${esc(String(have))}" title="可手动输入现有 key（仅本地显示）"></td>`
        + `<td class="key-rem" data-remaining="${esc(k.name)}">${rem ? `<span class="warn">${fmtInt(rem)}</span>` : '<span class="muted">0</span>'}</td>${cells}</tr>`;
    }).join('');
    const totals = perAgent.map((m) => {
      let sum = 0;
      m.forEach((v) => { sum += v; });
      return `<td>${fmtInt(sum)}</td>`;
    }).join('');
    const sbulTotal = fmtInt(result.key_prep.reduce(
      (sum, k) => sum + (k.sbul_used || 0), 0));
    const cols = `<colgroup><col><col class="c-num"><col class="c-num"><col class="c-have"><col class="c-rem">${'<col class="c-num">'.repeat(numAgents)}</colgroup>`;
    let html = `
      <h3 class="block">key 准备（按 portal，多人协作按探员分列）</h3>
      <div class="key-sort">
        <label>排序
          <select id="key-sort-key">
            <option value="default">默认</option>
            <option value="portal">portal</option>
            <option value="sb">SBUL</option>
            <option value="needed">需要 key</option>
            <option value="have">现有 key</option>
            <option value="remaining">待准备 key</option>
          </select>
        </label>
        <button type="button" id="key-sort-dir" class="ghost">${sort.dir < 0 ? '倒序 ↓' : '正序 ↑'}</button>
        <span class="muted small">「现有」列可直接输入 key 数量，与「概况」联动</span>
      </div>
      <div class="table-wrap"><table class="grid key-table key-table-prep">
        ${cols}
        <thead><tr><th>po名</th><th title="理论所需 SBUL 数量（每 portal 最多 4 个）">SBUL</th><th>需要</th><th>现有</th><th>待准备</th>${agentHeads}</tr></thead>
        <tbody>${rows}
          <tr class="total-row"><td>合计</td><td>${sbulTotal}</td><td></td><td></td><td></td>${totals}</tr>
        </tbody>
      </table></div>
      <p class="muted small">SBUL = 该 portal 理论所需 SBUL 数量（每 portal 最多 4 个）：出度 1–8 不用，9–16 需 1 个，17–24 需 2 个，25–32 需 3 个，33–40 需 4 个。设计阶段统一按理论最大值 40 出度计算。</p>
      <p class="muted small">「现有」列可手动输入 key 数量（保存在本机浏览器），与「概况」联动并据此重新计算「待准备」；不会修改输入的 portal 列表或计算方案。</p>
      <h3 class="block">各探员负责携带的 key</h3>`;
    if (!result.agent_keys.length) html += '<p class="muted small">无</p>';
    result.agent_keys.forEach((items, idx) => {
      html += `<p class="small" style="margin:8px 0 4px">探员 ${idx + 1}</p>`;
      if (!items.length) {
        html += '<p class="muted small">无</p>';
      } else {
        html += `<div class="chips">${items.map((it) => `<span class="chip key">${esc(it.name)} ×${it.needed}</span>`).join('')}</div>`;
      }
    });
    pane.innerHTML = html;
    const sortSel = $('#key-sort-key');
    if (sortSel) {
      sortSel.value = sort.key || 'default';
      sortSel.addEventListener('change', () => {
        state.keySort.key = sortSel.value;
        renderKeys(state.result);
      });
    }
    const dirBtn = $('#key-sort-dir');
    if (dirBtn) {
      dirBtn.addEventListener('click', () => {
        state.keySort.dir = (state.keySort.dir < 0 ? 1 : -1);
        renderKeys(state.result);
      });
    }
    bindKeyHaveInputs(pane);
  }

  // ------------------------------------------------------------------ render: files / json
  async function refreshFiles() {
    const pane = $('#tab-files');
    if (!state.jobId) {
      pane.innerHTML = '<p class="muted pad">还没有输出文件。</p>';
      return;
    }
    try {
      const data = await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/files');
      state.files = data.files || [];
    } catch (err) {
      state.files = [];
    }
    if (!state.files.length) {
      pane.innerHTML = `<p class="muted pad">没有生成文件。可在参数中勾选「生成 TXT / CSV」「生成 PNG 地图」「生成分帧图」。</p>
        <p><a class="link-btn" href="/api/jobs/${encodeURIComponent(state.jobId)}/result" download="maxfield-plan.json">下载计划 JSON</a></p>`;
      return;
    }
    pane.innerHTML = `<ul class="file-list">${state.files.map((f) => `
      <li><a href="${esc(f.url)}" target="_blank" rel="noopener">${esc(f.name)}</a>
        <span class="size">${fmtSize(f.size)}</span></li>`).join('')}</ul>
      <p class="muted small" style="margin-top:10px">文件保存在服务器任务目录中，可直接下载。</p>`;
  }

  function renderJson(result) {
    const pane = $('#tab-json');
    const text = JSON.stringify(result, null, 2);
    pane.innerHTML = `<div class="json-bar">
        <button type="button" class="copy-btn" id="copy-json">复制</button>
        <button type="button" class="copy-btn" id="export-json">导出 JSON</button>
        <button type="button" class="copy-btn" id="import-json">导入 JSON</button>
        <input type="file" id="json-file" accept="application/json,.json" hidden>
      </div>
      <pre class="json">${esc(text)}</pre>`;
    $('#copy-json').addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(text);
        $('#copy-json').textContent = '已复制';
        setTimeout(() => { $('#copy-json').textContent = '复制'; }, 1500);
      } catch (e) {
        showError('复制失败：' + e.message);
      }
    });
    $('#export-json').addEventListener('click', () => {
      const blob = new Blob([text], { type: 'application/json;charset=utf-8' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'maxfield-plan-' + (result.meta.started_at || 'plan') + '.json';
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    });
    $('#import-json').addEventListener('click', () => $('#json-file').click());
    $('#json-file').addEventListener('change', async (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      try {
        const textIn = await file.text();
        const data = JSON.parse(textIn);
        loadImportedResult(data);
      } catch (err) {
        showError('导入 JSON 失败：' + err.message);
      }
    });
  }

  async function loadImportedResult(result) {
    if (!result || !Array.isArray(result.portals) || !result.stats) {
      showError('导入失败：不是本工具导出的任务 JSON（缺少 portals / stats）。');
      return;
    }
    const sols = (result && Array.isArray(result.solutions) && result.solutions.length > 1)
      ? result.solutions : null;
    state.solutions = sols;
    state.solutionIndex = 0;
    if (sols) result = sols[0];
    state.result = result;
    state.job = null;
    state.jobId = null;
    stopPolling();
    map.setData(result.portals, Object.assign({}, result, { fields: result.fields || [] }));
    map.fit();
    updateEmptyHint();
    renderSolutionBar();
    renderStats(result);
    renderRoute(result);
    renderKeys(result);
    renderJson(result);
    $('#progress-wrap').hidden = false;
    $('#progress-fill').style.width = '100%';
    $('#progress-pct').textContent = '100%';
    $('#progress-msg').textContent = '已导入';
    setRunning(false);
    hideError();
    showNotice('已导入 JSON：仅在本页展示，未写入服务器。');
  }

  // ------------------------------------------------------------------ history
  async function refreshHistory() {
    const ul = $('#history');
    let data;
    try {
      data = await api('/api/jobs?limit=12');
    } catch (err) {
      return;
    }
    const jobs = data.jobs || [];
    if (!jobs.length) {
      ul.innerHTML = '<li class="muted">暂无任务</li>';
      return;
    }
    ul.innerHTML = jobs.map((job) => {
      const st = job.state;
      const label = st === 'done' ? '✔ 完成' : st === 'failed' ? '✖ 失败'
        : st === 'canceled' ? '◼ 已取消' : st === 'running' ? '⏳ 计算中' : '… 排队';
      const s = job.stats || {};
      const mode = (job.params && job.params.mode) || s.mode || 'maximize';
      const line2 = s.ap
        ? T(`${modeLabel(mode)} · ${fmtInt(s.ap)} AP · ${fmtInt(s.num_links)} link · ${fmtInt(s.num_fields)} field`)
        : modeLabel(mode);
      return `<li data-job="${esc(job.id)}" data-state="${esc(st)}">
        <div class="meta"><span><span class="job-state">${esc(label)}</span> · ${esc(job.id)}</span>
          <span class="meta-right"><span>${esc(fmtTime(job.created_at))}</span>
            <button type="button" class="job-ref" data-ref="${esc(job.id)}" title="引用此任务的 Po 和参数继续修改（拆分多人 / 替换部分 Po）">引用</button>
            <button type="button" class="job-trash" data-del="${esc(job.id)}" title="删除任务">🗑</button>
          </span>
        </div>
        ${line2 ? `<div class="line2">${line2}</div>` : ''}
      </li>`;
    }).join('');
    $$('#history li[data-job]').forEach((li) => {
      li.addEventListener('click', () => loadJob(li.dataset.job));
      const ref = li.querySelector('.job-ref');
      if (ref) {
        ref.addEventListener('click', (ev) => {
          ev.stopPropagation();
          openReuseDialog(ref.getAttribute('data-ref'));
        });
      }
      const del = li.querySelector('.job-trash');
      if (del) {
        del.addEventListener('click', async (ev) => {
          ev.stopPropagation();
          const jobId = del.getAttribute('data-del');
          try {
            await api('/api/jobs/' + encodeURIComponent(jobId), { method: 'DELETE' });
          } catch (err) {
            showError('删除任务失败：' + err.message);
            return;
          }
          if (state.jobId === jobId) {
            state.jobId = null;
            state.job = null;
            resetTaskView(state.portals);
          }
          refreshHistory();
        });
      }
    });
  }

  async function loadLatest() {
    try {
      const data = await api('/api/jobs?limit=20');
      const jobs = data.jobs || [];
      if (!jobs.length) return;
      const latest = jobs[0];
      // 最近的任务可能还在跑：先接上它（显示进度并轮询），否则刷新后
      // 既看不到进度，跑完了也不会自动出现结果。
      if (latest.state === 'running' || latest.state === 'queued') {
        await loadJob(latest.id);
      } else if (latest.state === 'done') {
        await loadJob(latest.id);
      } else {
        // 最近任务是失败/取消：也要把错误与后端日志带出来，方便排查。
        await loadJob(latest.id);
      }
    } catch (err) { /* 没有历史任务就算了 */ }
  }

  async function loadJob(jobId) {
    try {
      const job = await api('/api/jobs/' + encodeURIComponent(jobId) + '?log=1');
      if (job.state === 'done') {
        stopPolling();
        state.jobId = job.id;
        state.job = job;
        localStorage.setItem('maxfield.lastJob', job.id);
        const result = await api('/api/jobs/' + encodeURIComponent(jobId) + '/result');
        await loadResult(result);
        $('#progress-wrap').hidden = false;
        $('#progress-fill').style.width = '100%';
        $('#progress-pct').textContent = '100%';
        $('#progress-msg').textContent = '完成';
        setRunning(false);
        hideError();
        refreshHistory();
      } else if (job.state === 'running' || job.state === 'queued') {
        stopPolling();
        state.jobId = job.id;
        state.job = job;
        let portals = [];
        try {
          const req = await api('/api/jobs/' + encodeURIComponent(jobId) + '/request');
          portals = parsePortals(req.portals || '').portals || [];
        } catch (e) { portals = []; }
        if (state.jobId !== job.id) return;
        resetTaskView(portals);
        attachJob(job);
      } else {
        stopPolling();
        setRunning(false);
        let portals = [];
        try {
          const req = await api('/api/jobs/' + encodeURIComponent(jobId) + '/request');
          portals = parsePortals(req.portals || '').portals || [];
        } catch (e) { portals = []; }
        resetTaskView(portals);
        renderFailureStats(job, job.state === 'canceled' ? '已取消' : '计算失败');
        const pct = Math.round((job.progress || 0) * 100);
        $('#progress-wrap').hidden = false;
        $('#progress-fill').style.width = pct + '%';
        $('#progress-pct').textContent = pct + '%';
        $('#progress-msg').textContent = job.state === 'canceled' ? '已取消' : '计算失败';
        showError('任务 ' + jobId + ' ' + (job.state === 'canceled' ? '已取消' : '失败') +
          (job.error ? '：' + job.error : ''));
        if (job.log && job.log.length) {
          $('#log-wrap').hidden = false;
          $('#job-log').textContent = job.log.join('\n');
          $('#log-count').textContent = `(${job.log.length} 行)`;
        }
        state.job = job;
        state.jobId = job.id;
      }
    } catch (err) {
      showError('加载任务失败：' + err.message);
    }
  }

  // ------------------------------------------------------------------ misc
  function setRunning(running) {
    $('#run-btn').disabled = running;
    $('#run-btn').textContent = running ? '计算中…' : '开始计算';
    $('#cancel-btn').hidden = !running;
    $('#progress-wrap').hidden = !running && !state.result ? true : $('#progress-wrap').hidden;
    if (!running) {
      $('#run-btn').disabled = false;
      $('#cancel-btn').hidden = true;
    }
  }

  function showError(msg) {
    state.lastError = String(msg);
    const box = $('#error-box');
    box.classList.remove('notice');
    box.hidden = false;
    box.textContent = TM(String(msg));
  }

  function showNotice(msg) {
    const box = $('#error-box');
    box.classList.add('notice');
    box.hidden = false;
    box.textContent = TM(String(msg));
    clearTimeout(showNotice._t);
    showNotice._t = setTimeout(() => {
      box.hidden = true;
      box.textContent = '';
      box.classList.remove('notice');
    }, 9000);
  }

  function hideError() {
    const box = $('#error-box');
    box.hidden = true;
    box.textContent = '';
  }

  // ------------------------------------------------------------------ go
  document.addEventListener('i18nchange', () => { refreshHistory(); });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
