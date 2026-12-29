// ==UserScript==
// @name         IITC: Update to Maxfield
// @namespace    https://github.com/hahahaozi/Ingress-Maxfield-Restart
// @version      1.0.0
// @description  Collect portals inside the last DrawTools polygon/circle and send them to Ingress Maxfield
// @author       Ingress Maxfield
// @match        https://intel.ingress.com/*
// @grant        none
// @run-at       document-end
// ==/UserScript==

/* global L */

function wrapper(plugin_info) {
  'use strict';
  if (!window.plugin) window.plugin = function () {};
  var P = window.plugin.maxfieldIitc = window.plugin.maxfieldIitc || {};
  var DEFAULT_BASE = 'http://127.0.0.1:8010';
  var STORE_BASE = 'iitc-maxfield.baseUrl';
  var STORE_OPEN = 'iitc-maxfield.openAfter';
  var EARTH_RADIUS_M = 6371008.8;
  var MAX_PORTALS = 5000;

  function getStore(key, fallback) {
    try {
      var value = window.localStorage.getItem(key);
      return value === null ? fallback : value;
    } catch (err) { return fallback; }
  }
  function setStore(key, value) {
    try { window.localStorage.setItem(key, value); } catch (err) { /* ignore */ }
  }
  function baseUrl() {
    var raw = String(getStore(STORE_BASE, DEFAULT_BASE) || '').trim();
    if (!raw) raw = DEFAULT_BASE;
    if (!/^https?:\/\//i.test(raw)) raw = 'http://' + raw;
    return raw.replace(/\/+$/, '');
  }
  function toLatLng(value) {
    if (!value) return null;
    var lat = typeof value.lat === 'function' ? value.lat() : value.lat;
    var lng = typeof value.lng === 'function' ? value.lng() : value.lng;
    if (lat === undefined && Array.isArray(value)) { lat = value[0]; lng = value[1]; }
    lat = Number(lat); lng = Number(lng);
    if (!isFinite(lat) || !isFinite(lng) || lat < -90 || lat > 90 ||
        lng < -180 || lng > 180) return null;
    return { lat: lat, lng: lng };
  }
  function outerRing(latLngs) {
    var cur = latLngs;
    var depth = 0;
    while (Array.isArray(cur) && cur.length && depth < 6) {
      if (toLatLng(cur[0])) break;
      cur = cur[0];
      depth++;
    }
    if (!Array.isArray(cur) || cur.length < 3) return null;
    var ring = [];
    for (var i = 0; i < cur.length; i++) {
      var ll = toLatLng(cur[i]);
      if (!ll) return null;
      ring.push(ll);
    }
    return ring.length >= 3 ? ring : null;
  }
  function shapeFromLayer(layer) {
    if (!layer) return null;
    if (typeof layer.getRadius === 'function' && typeof layer.getLatLng === 'function') {
      var center = toLatLng(layer.getLatLng());
      var radius = Number(layer.getRadius());
      if (center && isFinite(radius) && radius > 0) {
        return { type: 'circle', center: center, radius: radius, source: 'memory' };
      }
      return null;
    }
    if (typeof layer.getLatLngs === 'function') {
      var isPolygon = false;
      if (window.L && window.L.Polygon && layer instanceof window.L.Polygon) {
        isPolygon = true;
      }
      if (!isPolygon) return null;
      var ring = outerRing(layer.getLatLngs());
      return ring ? { type: 'polygon', ring: ring, source: 'memory' } : null;
    }
    return null;
  }
  function shapeFromStorageItem(item) {
    if (!item || typeof item !== 'object') return null;
    if (item.type === 'circle') {
      var center = toLatLng(item.latLng || item.latlng);
      var radius = Number(item.radius);
      if (center && isFinite(radius) && radius > 0) {
        return { type: 'circle', center: center, radius: radius, source: 'storage' };
      }
      return null;
    }
    if (item.type === 'polygon') {
      var ring = outerRing(item.latLngs || item.latlngs);
      return ring ? { type: 'polygon', ring: ring, source: 'storage' } : null;
    }
    return null;
  }
  function getDrawShape() {
    var dt = window.plugin && window.plugin.drawTools;
    if (dt) {
      var layers = null;
      try {
        if (dt.drawnItems && typeof dt.drawnItems.getLayers === 'function') {
          layers = dt.drawnItems.getLayers();
        } else if (dt.drawnItems && typeof dt.drawnItems.eachLayer === 'function') {
          layers = [];
          dt.drawnItems.eachLayer(function (layer) { layers.push(layer); });
        }
      } catch (err) { layers = null; }
      if (Array.isArray(layers)) {
        // The LAST drawn polygon/circle wins (markers and polylines are skipped).
        for (var i = layers.length - 1; i >= 0; i--) {
          var shape = shapeFromLayer(layers[i]);
          if (shape) return shape;
        }
      }
    }
    // Fallback for pages where DrawTools has not booted its in-memory layers yet.
    var key = (dt && dt.KEY_STORAGE) || 'plugin-draw-tools-layer';
    var raw = null;
    try { raw = window.localStorage.getItem(key); } catch (err) { raw = null; }
    if (!raw) {
      return { error: dt ? 'no_shape' : 'no_drawtools' };
    }
    var items;
    try { items = JSON.parse(raw); } catch (err) { return { error: 'bad_storage' }; }
    if (!Array.isArray(items)) return { error: 'no_shape' };
    for (var j = items.length - 1; j >= 0; j--) {
      var stored = shapeFromStorageItem(items[j]);
      if (stored) return stored;
    }
    return { error: 'no_shape' };
  }
  function distanceMeters(lat1, lng1, lat2, lng2) {
    var rad = Math.PI / 180;
    var dLat = (lat2 - lat1) * rad;
    var dLng = (lng2 - lng1) * rad;
    var a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos(lat1 * rad) * Math.cos(lat2 * rad) *
      Math.sin(dLng / 2) * Math.sin(dLng / 2);
    return EARTH_RADIUS_M * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }
  function pointInRing(lng, lat, ring) {
    var inside = false;
    for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      var xi = ring[i].lng, yi = ring[i].lat;
      var xj = ring[j].lng, yj = ring[j].lat;
      var intersect = ((yi > lat) !== (yj > lat)) &&
        (lng < (xj - xi) * (lat - yi) / (yj - yi) + xi);
      if (intersect) inside = !inside;
    }
    return inside;
  }
  function pointSegmentMeters(lng, lat, a, b) {
    var cos = Math.cos(lat * Math.PI / 180) || 1;
    var kx = 111320 * cos, ky = 111320;
    var px = (lng - a.lng) * kx, py = (lat - a.lat) * ky;
    var bx = (b.lng - a.lng) * kx, by = (b.lat - a.lat) * ky;
    var len2 = bx * bx + by * by;
    var t = len2 > 0 ? Math.max(0, Math.min(1, (px * bx + py * by) / len2)) : 0;
    var dx = px - t * bx, dy = py - t * by;
    return Math.sqrt(dx * dx + dy * dy);
  }
  function nearRingEdge(lng, lat, ring, tolerance) {
    for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      if (pointSegmentMeters(lng, lat, ring[j], ring[i]) <= tolerance) return true;
    }
    return false;
  }
  function inShape(shape, lat, lng) {
    if (shape.type === 'circle') {
      return distanceMeters(lat, lng, shape.center.lat, shape.center.lng) <= shape.radius + 0.5;
    }
    return pointInRing(lng, lat, shape.ring) || nearRingEdge(lng, lat, shape.ring, 0.5);
  }
  function collect() {
    var shape = getDrawShape();
    if (shape.error) return { ok: false, error: shape.error };
    var portals = [];
    var source = window.portals || {};
    var keyMap = (window.plugin && window.plugin.keys && window.plugin.keys.keys) || {};
    var seen = {};
    var guids = Object.keys(source);
    for (var i = 0; i < guids.length; i++) {
      var guid = guids[i];
      var marker = source[guid];
      if (!marker) continue;
      var ll = null;
      try {
        if (typeof marker.getLatLng === 'function') ll = toLatLng(marker.getLatLng());
        else ll = toLatLng(marker._latlng || marker.latlng);
      } catch (err) { ll = null; }
      if (!ll) continue;
      if (!inShape(shape, ll.lat, ll.lng)) continue;
      var data = (marker.options && marker.options.data) || {};
      var g = String((marker.options && marker.options.guid) || guid);
      if (seen[g]) continue;
      seen[g] = true;
      var keys = Number(keyMap[g]);
      if (!isFinite(keys) || keys < 0) keys = 0;
      portals.push({
        name: String(data.title || (marker.options && marker.options.title) ||
          ('Portal ' + g)).slice(0, 200),
        lat: Math.round(ll.lat * 1e7) / 1e7,
        lon: Math.round(ll.lng * 1e7) / 1e7,
        keys: Math.round(keys),
        guid: g,
        level: Number(data.level) || 0,
        team: data.team || ''
      });
    }
    return { ok: true, shape: shape, portals: portals };
  }
  function safeName(name) {
    var cleaned = String(name == null ? '' : name)
      .replace(/[\r\n]+/g, ' ')
      .replace(/;/g, ',')
      .replace(/#/g, '＃')
      .trim();
    return cleaned || 'Portal';
  }
  function maxfieldText(portals) {
    var lines = [];
    for (var i = 0; i < portals.length; i++) {
      var p = portals[i];
      var line = safeName(p.name) + '; ' + Number(p.lat).toFixed(7) + ',' +
        Number(p.lon).toFixed(7);
      if (p.keys > 0) line += '; ' + p.keys;
      lines.push(line);
    }
    return lines.join('\n');
  }
  function multiExportText(portals) {
    var lines = [];
    for (var i = 0; i < portals.length; i++) {
      var p = portals[i];
      var ll = Number(p.lat).toFixed(7) + ',' + Number(p.lon).toFixed(7);
      lines.push(String(p.name == null ? '' : p.name) + '; ' +
        'https://intel.ingress.com/intel?ll=' + ll + '&z=16&pll=' + ll + '; ' +
        (p.keys || 0));
    }
    return lines.join('\n');
  }
  function shapeLabel(shape) {
    if (!shape) return '';
    if (shape.type === 'circle') {
      return '圆形 · 半径 ' + Math.round(shape.radius) + ' m';
    }
    return '多边形 · ' + shape.ring.length + ' 个顶点';
  }
  var SHAPE_ERRORS = {
    no_drawtools: '未找到 Draw Tools 插件。请确认已启用 IITC 的 Draw tools。',
    no_shape: '没有找到已绘制的 Polygon 或 Circle。请先用 Draw tools 绘制区域（取最后绘制的一个）。',
    bad_storage: '读取 Draw Tools 数据失败，请重新绘制或刷新页面后重试。'
  };

  function injectCss() {
    if (document.getElementById('iitc-mf-style')) return;
    var style = document.createElement('style');
    style.id = 'iitc-mf-style';
    style.textContent = [
      '#iitc-mf-modal{position:fixed;inset:0;z-index:20000;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;font:13px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}',
      '#iitc-mf-modal .iitc-mf-box{width:min(560px,calc(100vw - 32px));max-height:calc(100vh - 40px);overflow:auto;background:#1b1f26;color:#e6e8ee;border:1px solid #3b4353;border-radius:10px;box-shadow:0 18px 60px rgba(0,0,0,.55)}',
      '#iitc-mf-modal .iitc-mf-head{display:flex;align-items:center;justify-content:space-between;padding:12px 16px;border-bottom:1px solid #303746}',
      '#iitc-mf-modal .iitc-mf-head b{font-size:15px;letter-spacing:.2px}',
      '#iitc-mf-modal .iitc-mf-x{background:none;border:0;color:#aab2c5;font-size:22px;line-height:1;cursor:pointer;padding:0 4px}',
      '#iitc-mf-modal .iitc-mf-x:hover{color:#fff}',
      '#iitc-mf-modal .iitc-mf-body{padding:14px 16px}',
      '#iitc-mf-modal .iitc-mf-status{padding:8px 10px;border-radius:6px;background:#232a36;margin-bottom:10px;white-space:pre-wrap}',
      '#iitc-mf-modal .iitc-mf-status.ok{background:#173a2a;color:#b6f0cd}',
      '#iitc-mf-modal .iitc-mf-status.err{background:#432126;color:#ffc2c8}',
      '#iitc-mf-modal .iitc-mf-status.info{background:#1f3348;color:#c6e2ff}',
      '#iitc-mf-modal label.iitc-mf-line{display:block;margin:8px 0;color:#c8cedb}',
      '#iitc-mf-modal label.iitc-mf-inline{display:flex;align-items:center;gap:8px;margin:8px 0;color:#c8cedb}',
      '#iitc-mf-modal input[type=text]{width:100%;box-sizing:border-box;margin-top:4px;background:#11151c;border:1px solid #3b4353;color:#e6e8ee;border-radius:5px;padding:6px 8px;font:inherit}',
      '#iitc-mf-modal textarea{width:100%;box-sizing:border-box;height:120px;resize:vertical;background:#11151c;border:1px solid #3b4353;color:#cfd6e4;border-radius:5px;padding:8px;font:12px/1.45 ui-monospace,Consolas,monospace;white-space:pre;margin-top:4px}',
      '#iitc-mf-modal details{margin:10px 0 4px;border:1px solid #303746;border-radius:6px;padding:6px 10px}',
      '#iitc-mf-modal summary{cursor:pointer;color:#b7c0d4}',
      '#iitc-mf-modal .iitc-mf-foot{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end;padding:12px 16px;border-top:1px solid #303746}',
      '#iitc-mf-modal button.iitc-mf-btn{background:#2a3242;color:#e6e8ee;border:1px solid #46506a;border-radius:6px;padding:7px 12px;font:inherit;cursor:pointer}',
      '#iitc-mf-modal button.iitc-mf-btn:hover{background:#35405a}',
      '#iitc-mf-modal button.iitc-mf-btn:disabled{opacity:.45;cursor:not-allowed}',
      '#iitc-mf-modal button.iitc-mf-primary{background:#5b3df5;border-color:#7a5cff}',
      '#iitc-mf-modal button.iitc-mf-primary:hover{background:#6c50ff}',
      '#iitc-mf-modal a.iitc-mf-openlink{color:#9fc3ff;word-break:break-all}',
      '#iitc-mf-modal .iitc-mf-small{font-size:12px;color:#98a2b6;margin-top:4px}'
    ].join('\n');
    (document.head || document.documentElement).appendChild(style);
  }

  function setStatus(text, kind) {
    var el = document.getElementById('iitc-mf-status');
    if (!el) return;
    el.textContent = text;
    el.className = 'iitc-mf-status' + (kind ? ' ' + kind : '');
  }
  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () { return legacyCopy(text); });
    }
    return Promise.resolve(legacyCopy(text));
  }
  function legacyCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (err) { /* ignore */ }
    document.body.removeChild(ta);
  }
  function refreshDialog(showStatus) {
    var res = collect();
    var textarea = document.getElementById('iitc-mf-text');
    var send = document.getElementById('iitc-mf-send');
    var copyMax = document.getElementById('iitc-mf-copy');
    var copyMe = document.getElementById('iitc-mf-copy-me');
    P.lastCollect = res;
    if (!res.ok) {
      if (textarea) textarea.value = '';
      if (send) send.disabled = true;
      if (copyMax) copyMax.disabled = true;
      if (copyMe) copyMe.disabled = true;
      var err = SHAPE_ERRORS[res.error] || ('读取绘制区域失败：' + res.error);
      if (showStatus) setStatus(err, 'err');
      return res;
    }
    var text = maxfieldText(res.portals);
    if (textarea) textarea.value = text;
    var tooMany = res.portals.length > MAX_PORTALS;
    var canSend = res.portals.length > 0 && !tooMany;
    if (send) send.disabled = !canSend;
    if (copyMax) copyMax.disabled = false;
    if (copyMe) copyMe.disabled = false;
    if (showStatus) {
      var msg = shapeLabel(res.shape) + '\n范围内找到 ' + res.portals.length + ' 个 portal';
      if (tooMany) {
        msg += '\nportal 数量超过 Maxfield 上限 ' + MAX_PORTALS + '，请缩小绘制区域后重试。';
      } else if (!res.portals.length) {
        msg += '\n请缩小地图、确保当前视野内的 portal 已全部加载后重试。';
      }
      setStatus(msg, canSend ? 'info' : 'err');
    }
    return res;
  }
  function openDialog() {
    injectCss();
    var old = document.getElementById('iitc-mf-modal');
    if (old) old.parentNode.removeChild(old);
    var modal = document.createElement('div');
    modal.id = 'iitc-mf-modal';
    modal.innerHTML = [
      '<div class="iitc-mf-box" role="dialog" aria-modal="true" aria-label="Update to Maxfield">',
      '  <div class="iitc-mf-head"><b>Update to Maxfield</b><button type="button" class="iitc-mf-x" id="iitc-mf-close" aria-label="关闭">×</button></div>',
      '  <div class="iitc-mf-body">',
      '    <div class="iitc-mf-status info" id="iitc-mf-status"></div>',
      '    <div class="iitc-mf-small">读取 Draw tools 最后绘制的 Polygon / Circle，以及当前页面已加载的所有 portal。</div>',
      '    <label class="iitc-mf-line">Maxfield 列表（可手动复制粘贴）<textarea id="iitc-mf-text" readonly></textarea></label>',
      '    <details><summary>Maxfield 地址与选项</summary>',
      '      <label class="iitc-mf-line">Maxfield 地址<input type="text" id="iitc-mf-base" spellcheck="false"></label>',
      '      <label class="iitc-mf-inline"><input type="checkbox" id="iitc-mf-open"> 上传后打开 Maxfield</label>',
      '      <div class="iitc-mf-small">如果 Maxfield 页面已经打开，它会在约 2 秒内自动接收并填入 portal。未勾选“上传后打开”时不会新开标签页。</div>',
      '    </details>',
      '  </div>',
      '  <div class="iitc-mf-foot">',
      '    <button type="button" class="iitc-mf-btn" id="iitc-mf-copy-me">复制 Multi Export 格式</button>',
      '    <button type="button" class="iitc-mf-btn" id="iitc-mf-copy">复制 Maxfield 列表</button>',
      '    <button type="button" class="iitc-mf-btn iitc-mf-primary" id="iitc-mf-send">上传到 Maxfield</button>',
      '  </div>',
      '</div>'
    ].join('\n');
    document.body.appendChild(modal);
    var baseInput = document.getElementById('iitc-mf-base');
    var openCheck = document.getElementById('iitc-mf-open');
    baseInput.value = baseUrl();
    openCheck.checked = getStore(STORE_OPEN, '1') === '1';
    baseInput.addEventListener('change', function () {
      var value = baseInput.value.trim();
      if (!/^https?:\/\//i.test(value)) value = 'http://' + value;
      value = value.replace(/\/+$/, '') || DEFAULT_BASE;
      baseInput.value = value;
      setStore(STORE_BASE, value);
    });
    openCheck.addEventListener('change', function () {
      setStore(STORE_OPEN, openCheck.checked ? '1' : '0');
    });
    var close = function () {
      var node = document.getElementById('iitc-mf-modal');
      if (node) node.parentNode.removeChild(node);
      document.removeEventListener('keydown', onKey);
    };
    var onKey = function (e) { if (e.key === 'Escape') close(); };
    document.addEventListener('keydown', onKey);
    document.getElementById('iitc-mf-close').addEventListener('click', close);
    modal.addEventListener('click', function (e) { if (e.target === modal) close(); });
    document.getElementById('iitc-mf-copy').addEventListener('click', function () {
      var res = refreshDialog(false);
      if (!res.ok) { setStatus(SHAPE_ERRORS[res.error] || '读取失败', 'err'); return; }
      copyText(maxfieldText(res.portals)).then(function () {
        setStatus('已复制 Maxfield 列表（' + res.portals.length + ' 个 portal）', 'ok');
      });
    });
    document.getElementById('iitc-mf-copy-me').addEventListener('click', function () {
      var res = refreshDialog(false);
      if (!res.ok) { setStatus(SHAPE_ERRORS[res.error] || '读取失败', 'err'); return; }
      copyText(multiExportText(res.portals)).then(function () {
        setStatus('已复制 Multi Export 格式（' + res.portals.length + ' 个 portal）', 'ok');
      });
    });
    document.getElementById('iitc-mf-send').addEventListener('click', function () {
      this.disabled = true;
      var res = refreshDialog(false);
      if (!res.ok || !res.portals.length) {
        refreshDialog(true);
        return;
      }
      var base = baseUrl();
      var payload = {
        version: 1,
        source: 'iitc-userscript',
        shape: res.shape.type === 'circle'
          ? { type: 'circle', radius: Math.round(res.shape.radius * 100) / 100 }
          : { type: 'polygon' },
        portals: res.portals.map(function (p) {
          return { name: p.name, lat: p.lat, lon: p.lon, keys: p.keys, guid: p.guid,
            level: p.level, team: p.team };
        })
      };
      setStatus('正在上传 ' + res.portals.length + ' 个 portal 到 ' + base + ' …', 'info');
      var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
      var timer = controller ? setTimeout(function () { controller.abort(); }, 20000) : null;
      fetch(base + '/api/iitc/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: controller ? controller.signal : undefined
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) {
          if (!response.ok) {
            var detail = body && (body.detail || body.error);
            throw new Error(typeof detail === 'string' ? detail : ('HTTP ' + response.status));
          }
          return body;
        });
      }).then(function (body) {
        if (timer) clearTimeout(timer);
        var url = base + '/?iitc=' + encodeURIComponent(body.id);
        var text = '已上传 ' + body.count + ' 个 portal（导入 #' + body.id + '）。';
        if (body.rejected) text += ' 忽略无效项 ' + body.rejected + ' 个。';
        setStatus(text, 'ok');
        var oldLink = document.getElementById('iitc-mf-open-url');
        if (oldLink) oldLink.parentNode.removeChild(oldLink);
        var p = document.createElement('p');
        p.id = 'iitc-mf-open-url';
        p.className = 'iitc-mf-small';
        var a = document.createElement('a');
        a.className = 'iitc-mf-openlink';
        a.href = url;
        a.target = '_blank';
        a.rel = 'noopener';
        a.textContent = '打开 Maxfield 查看 → ' + url;
        p.appendChild(a);
        var bodyEl = modal.querySelector('.iitc-mf-body');
        if (bodyEl) bodyEl.appendChild(p);
        if (openCheck.checked) window.open(url, '_blank', 'noopener');
      }).catch(function (err) {
        if (timer) clearTimeout(timer);
        var reason = err && err.name === 'AbortError' ? '请求超时' : (err && err.message) || String(err);
        setStatus('上传失败：' + reason + '。\n请检查 Maxfield 是否已启动、地址是否正确。\n' +
          'https 的 IITC 页面需要可访问的 https 地址或本机地址；地址为 127.0.0.1/localhost 时，' +
          '请在浏览器弹窗中允许访问本地网络（http 远程地址会被浏览器拦截）。\n' +
          '也可以点“复制 Maxfield 列表”手动粘贴。', 'err');
      }).then(function () {
        var btn = document.getElementById('iitc-mf-send');
        if (btn) btn.disabled = false;
      });
    });
    refreshDialog(true);
  }
  function addToolboxLink() {
    var toolbox = document.getElementById('toolbox');
    if (!toolbox) {
      if (!addToolboxLink.tries) addToolboxLink.tries = 0;
      if (addToolboxLink.tries++ < 40) setTimeout(addToolboxLink, 500);
      return;
    }
    if (document.getElementById('iitc-mf-update-link')) return;
    var link = document.createElement('a');
    link.id = 'iitc-mf-update-link';
    link.href = '#';
    link.textContent = 'Update to Maxfield';
    link.title = '读取 Draw tools 最后绘制的 Polygon/Circle 内的 portal 并上传到 Ingress Maxfield';
    link.addEventListener('click', function (e) {
      e.preventDefault();
      openDialog();
    });
    toolbox.appendChild(link);
  }
  function setup() {
    injectCss();
    addToolboxLink();
    P.collect = collect;
    P.maxfieldText = maxfieldText;
    P.multiExportText = multiExportText;
    P.openDialog = openDialog;
    P.getDrawShape = getDrawShape;
    P.baseUrl = baseUrl;
  }
  setup.info = plugin_info;
  if (!window.bootPlugins) window.bootPlugins = [];
  window.bootPlugins.push(setup);
  if (window.iitcLoaded && typeof setup === 'function') setup();
}

(function () {
  var info = {};
  if (typeof GM_info !== 'undefined' && GM_info && GM_info.script) {
    info.script = {
      version: GM_info.script.version,
      name: GM_info.script.name,
      description: GM_info.script.description
    };
  }
  var script = document.createElement('script');
  script.appendChild(document.createTextNode('(' + wrapper.toString() + ')(' +
    JSON.stringify(info) + ');'));
  (document.body || document.head || document.documentElement).appendChild(script);
})();
