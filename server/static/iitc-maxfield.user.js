// ==UserScript==
// @name         IITC: Update to Maxfield
// @namespace    https://github.com/hahahaozi/Ingress-Maxfield-Restart
// @version      1.3.2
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
  var STORE_LANG = 'iitc-maxfield.lang';
  var EARTH_RADIUS_M = 6371008.8;
  var MAX_PORTALS = 5000;
  var REFRESH_TIMEOUT_MS = 90000;
  var I18N = {"zh-CN":{"title":"Update to Maxfield","close":"关闭","desc":"读取 Draw tools 最后绘制的 Polygon / Circle，以及当前页面已加载的所有 portal。","list_label":"Maxfield 列表（可手动复制粘贴）","options":"Maxfield 地址与选项","base_label":"Maxfield 地址","open_after":"上传后打开 Maxfield","open_hint":"如果 Maxfield 页面已经打开，它会在约 2 秒内自动接收并填入 portal。未勾选“上传后打开”时不会新开标签页。","copy_me":"复制 Multi Export 格式","copy":"复制 Maxfield 列表","send":"上传到 Maxfield","link_title":"读取 Draw tools 最后绘制的 Polygon/Circle 内的 portal 并上传到 Ingress Maxfield","shape_circle":"圆形 · 半径 {0} m","shape_polygon":"多边形 · {0} 个顶点","found":"范围内找到 {0} 个 portal","too_many":"portal 数量超过 Maxfield 上限 {0}，请缩小绘制区域后重试。","no_portals":"请缩小地图、确保当前视野内的 portal 已全部加载后重试。","err_no_drawtools":"未找到 Draw Tools 插件。请确认已启用 IITC 的 Draw tools。","err_no_shape":"没有找到已绘制的 Polygon 或 Circle。请先用 Draw tools 绘制区域（取最后绘制的一个）。","err_bad_storage":"读取 Draw Tools 数据失败，请重新绘制或刷新页面后重试。","err_read":"读取绘制区域失败：{0}","read_failed":"读取失败","copied_max":"已复制 Maxfield 列表（{0} 个 portal）","copied_me":"已复制 Multi Export 格式（{0} 个 portal）","uploading":"正在上传 {0} 个 portal 到 {1} …","uploaded":"已上传 {0} 个 portal（导入 #{1}）。","rejected_part":" 忽略无效项 {0} 个。","open_view":"打开 Maxfield 查看 → {0}","timeout":"请求超时","upload_failed":"上传失败：{0}。\n请检查 Maxfield 是否已启动、地址是否正确。\nhttps 的 IITC 页面需要可访问的 https 地址或本机地址；地址为 127.0.0.1/localhost 时，请在浏览器弹窗中允许访问本地网络（http 远程地址会被浏览器拦截）。\n也可以点“复制 Maxfield 列表”手动粘贴。"},"zh-TW":{"title":"Update to Maxfield","close":"關閉","desc":"讀取 Draw tools 最後繪製的 Polygon / Circle，以及當前頁面已載入的所有 portal。","list_label":"Maxfield 列表（可手動複製貼上）","options":"Maxfield 地址與選項","base_label":"Maxfield 地址","open_after":"上傳後開啟 Maxfield","open_hint":"如果 Maxfield 頁面已經開啟，它會在約 2 秒內自動接收並填入 portal。未勾選“上傳後開啟”時不會新開標籤頁。","copy_me":"複製 Multi Export 格式","copy":"複製 Maxfield 列表","send":"上傳到 Maxfield","link_title":"讀取 Draw tools 最後繪製的 Polygon/Circle 內的 portal 並上傳到 Ingress Maxfield","shape_circle":"圓形 · 半徑 {0} m","shape_polygon":"多邊形 · {0} 個頂點","found":"範圍內找到 {0} 個 portal","too_many":"portal 數量超過 Maxfield 上限 {0}，請縮小繪製區域後重試。","no_portals":"請縮小地圖、確保當前視野內的 portal 已全部載入後重試。","err_no_drawtools":"未找到 Draw Tools 外掛。請確認已啟用 IITC 的 Draw tools。","err_no_shape":"沒有找到已繪製的 Polygon 或 Circle。請先用 Draw tools 繪製區域（取最後繪製的一個）。","err_bad_storage":"讀取 Draw Tools 資料失敗，請重新繪製或重新整理頁面後重試。","err_read":"讀取繪製區域失敗：{0}","read_failed":"讀取失敗","copied_max":"已複製 Maxfield 列表（{0} 個 portal）","copied_me":"已複製 Multi Export 格式（{0} 個 portal）","uploading":"正在上傳 {0} 個 portal 到 {1} …","uploaded":"已上傳 {0} 個 portal（匯入 #{1}）。","rejected_part":" 忽略無效項 {0} 個。","open_view":"開啟 Maxfield 檢視 → {0}","timeout":"請求超時","upload_failed":"上傳失敗：{0}。\n請檢查 Maxfield 是否已啟動、地址是否正確。\nhttps 的 IITC 頁面需要可訪問的 https 地址或本機地址；地址為 127.0.0.1/localhost 時，請在瀏覽器彈窗中允許訪問本地網路（http 遠端地址會被瀏覽器攔截）。\n也可以點“複製 Maxfield 列表”手動貼上。"},"en":{"title":"Update to Maxfield","close":"Close","desc":"Reads the last Polygon / Circle drawn with Draw tools, and portals already loaded on this page.","list_label":"Maxfield list (copy/paste manually)","options":"Maxfield URL & options","base_label":"Maxfield URL","open_after":"Open Maxfield after upload","open_hint":"If the Maxfield page is already open, it receives and fills the portals automatically within about 2 seconds. Leaving this unchecked opens no new tab.","copy_me":"Copy Multi Export format","copy":"Copy Maxfield list","send":"Upload to Maxfield","link_title":"Collect portals inside the last Draw tools Polygon/Circle and upload them to Ingress Maxfield","shape_circle":"Circle · radius {0} m","shape_polygon":"Polygon · {0} vertices","found":"Portals found in area: {0}","too_many":"Portal count exceeds the Maxfield limit of {0}; shrink the drawn area and try again.","no_portals":"Zoom in and make sure all portals in the current view are loaded, then try again.","err_no_drawtools":"Draw Tools plugin not found. Make sure IITC Draw tools is enabled.","err_no_shape":"No drawn Polygon or Circle found. Draw an area with Draw tools first (the last drawn one is used).","err_bad_storage":"Failed to read Draw Tools data. Redraw or reload the page and try again.","err_read":"Failed to read drawn area: {0}","read_failed":"Read failed","copied_max":"Copied Maxfield list ({0} portals)","copied_me":"Copied Multi Export format ({0} portals)","uploading":"Uploading {0} portals to {1} …","uploaded":"Uploaded {0} portals (import #{1}).","rejected_part":" Ignored {0} invalid item(s).","open_view":"Open Maxfield → {0}","timeout":"Request timed out","upload_failed":"Upload failed: {0}.\nCheck that Maxfield is running and the URL is correct.\nAn https IITC page needs an accessible https URL or a local address; for 127.0.0.1/localhost allow local network access in the browser prompt (remote http URLs are blocked by the browser).\nYou can also click “Copy Maxfield list” and paste it manually."},"ja":{"title":"Update to Maxfield","close":"閉じる","desc":"Draw tools で最後に描いた Polygon / Circle と、このページに読み込まれている Portal を取得します。","list_label":"Maxfield リスト（手動でコピー＆ペースト可）","options":"Maxfield アドレスとオプション","base_label":"Maxfield アドレス","open_after":"アップロード後に Maxfield を開く","open_hint":"Maxfield ページが既に開いている場合、約 2 秒以内に自動で受け取り Portal を入力します。チェックしない場合は新しいタブを開きません。","copy_me":"Multi Export 形式をコピー","copy":"Maxfield リストをコピー","send":"Maxfield にアップロード","link_title":"Draw tools で最後に描いた Polygon/Circle 内の Portal を取得し Ingress Maxfield にアップロード","shape_circle":"円 · 半径 {0} m","shape_polygon":"多角形 · {0} 頂点","found":"範囲内に {0} 個の Portal が見つかりました","too_many":"Portal 数が Maxfield の上限 {0} を超えています。描画範囲を小さくして再試行してください。","no_portals":"地図を拡大し、現在の表示範囲の Portal がすべて読み込まれてから再試行してください。","err_no_drawtools":"Draw Tools プラグインが見つかりません。IITC の Draw tools が有効か確認してください。","err_no_shape":"描画された Polygon または Circle が見つかりません。先に Draw tools で範囲を描いてください（最後に描いたものを使用）。","err_bad_storage":"Draw Tools データを読み込めませんでした。描き直すかページを再読み込みして再試行してください。","err_read":"描画範囲の読み込みに失敗しました：{0}","read_failed":"読み込み失敗","copied_max":"Maxfield リストをコピーしました（{0} 個の Portal）","copied_me":"Multi Export 形式をコピーしました（{0} 個の Portal）","uploading":"{0} 個の Portal を {1} にアップロード中 …","uploaded":"{0} 個の Portal をアップロードしました（インポート #{1}）。","rejected_part":" 無効な {0} 件を無視しました。","open_view":"Maxfield を開いて見る → {0}","timeout":"リクエストがタイムアウトしました","upload_failed":"アップロードに失敗しました：{0}。\nMaxfield が起動しているか、アドレスが正しいか確認してください。\nhttps の IITC ページでは、アクセス可能な https アドレスまたはローカルアドレスが必要です。127.0.0.1/localhost の場合はブラウザの確認でローカルネットワークへのアクセスを許可してください（http のリモートアドレスはブラウザにブロックされます）。\n「Maxfield リストをコピー」から手動で貼り付けることもできます。"}};
  I18N['zh-CN'].lang_label = '界面语言';
  I18N['zh-CN'].refresh = '刷新区域';
  I18N['zh-TW'].lang_label = '介面語言';
  I18N['zh-TW'].refresh = '重新整理區域';
  I18N['en'].lang_label = 'Language';
  I18N['en'].refresh = 'Refresh area';
  I18N['ja'].lang_label = '表示言語';
  I18N['ja'].refresh = 'エリアを更新';
  I18N['zh-CN'].refresh_running = '正在按高细节刷新区域 Portal 数据…';
  I18N['zh-CN'].refresh_timeout = '区域刷新等待超时（已等 {0} 秒）；已读取当前已加载的 {1} 个 portal，后续加载完成会自动更新。';
  I18N['zh-CN'].refresh_unavailable = '当前 IITC 不支持主动刷新地图数据，请手动移动或缩放地图后重试。';
  I18N['zh-CN'].refresh_failed = '刷新区域失败：{0}';
  I18N['zh-TW'].refresh_running = '正在依高細節重新整理區域 Portal 資料…';
  I18N['zh-TW'].refresh_timeout = '區域重新整理逾時（已等 {0} 秒）；已讀取目前已載入的 {1} 個 portal，之後載入完成會自動更新。';
  I18N['zh-TW'].refresh_unavailable = '目前 IITC 不支援主動重新整理地圖資料，請手動移動或縮放地圖後重試。';
  I18N['zh-TW'].refresh_failed = '重新整理區域失敗：{0}';
  I18N['en'].refresh_running = 'Refreshing area portal data at high detail…';
  I18N['en'].refresh_timeout = 'Area refresh timed out after {0}s; read the {1} portal(s) currently loaded — it will update automatically when loading finishes.';
  I18N['en'].refresh_unavailable = 'This IITC build cannot refresh map data directly. Move or zoom the map and try again.';
  I18N['en'].refresh_failed = 'Area refresh failed: {0}';
  I18N['ja'].refresh_running = 'エリアの Portal データを高精細で更新中…';
  I18N['ja'].refresh_timeout = 'エリア更新が {0} 秒でタイムアウトしました。現在読み込まれている {1} 個の Portal を取得済みで、読み込み完了後に自動更新します。';
  I18N['ja'].refresh_unavailable = 'この IITC ではマップデータを直接更新できません。地図を移動またはズームしてから再試行してください。';
  I18N['ja'].refresh_failed = 'エリア更新に失敗しました：{0}';
  I18N['zh-CN'].refresh_progress = '正在按高细节刷新区域 Portal 数据…已等待 {0} 秒，已读取 {1} 个 portal。';
  I18N['zh-TW'].refresh_progress = '正在依高細節重新整理區域 Portal 資料…已等待 {0} 秒，已讀取 {1} 個 portal。';
  I18N['en'].refresh_progress = 'Refreshing area portal data at high detail… {0}s elapsed, {1} portal(s) read so far.';
  I18N['ja'].refresh_progress = 'エリアの Portal データを高精細で更新中…経過 {0} 秒、{1} 個の Portal を読み込み済み。';
  var LANGS = [['zh-CN', '简体中文'], ['zh-TW', '繁體中文'], ['en', 'English'], ['ja', '日本語']];
  function detectLang() {
    var stored = '';
    try { stored = String(window.localStorage.getItem(STORE_LANG) || ''); } catch (err) {}
    if (I18N[stored]) return stored;
    var tag = '';
    try { tag = String(navigator.language || ''); } catch (err) {}
    try {
      if (navigator.languages && navigator.languages.length) tag = String(navigator.languages[0] || tag);
    } catch (err) {}
    tag = tag.toLowerCase();
    if (/(^|-)ja(-|$)/.test(tag)) return 'ja';
    if (/(^|-)(hant|tw|hk|mo)(-|$)/.test(tag)) return 'zh-TW';
    if (/(^|-)zh(-|$)/.test(tag)) return 'zh-CN';
    if (/(^|-)en(-|$)/.test(tag)) return 'en';
    return 'en';
  }
  var LANG = detectLang();
  function t(key, a, b, c) {
    var table = I18N[LANG] || I18N.en;
    var value = table[key];
    if (value === undefined) value = I18N['zh-CN'][key];
    if (value === undefined) value = key;
    return String(value)
      .replace(/\{0\}/g, a === undefined ? '' : String(a))
      .replace(/\{1\}/g, b === undefined ? '' : String(b))
      .replace(/\{2\}/g, c === undefined ? '' : String(c));
  }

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
    var centerFn = typeof layer.getLatLng === 'function' ? layer.getLatLng : null;
    var radius = typeof layer.getRadius === 'function'
      ? layer.getRadius()
      : (layer._mRadius !== undefined ? layer._mRadius
        : (layer.options && layer.options.radius !== undefined ? layer.options.radius : undefined));
    if (centerFn && radius !== undefined) {
      var center = toLatLng(centerFn.call(layer));
      radius = Number(radius);
      if (center && isFinite(radius) && radius > 0) {
        return { type: 'circle', center: center, radius: radius, source: 'memory' };
      }
    }
    if (typeof layer.getLatLngs === 'function') {
      var isPolygon = false;
      if (window.L && window.L.Polygon && layer instanceof window.L.Polygon) isPolygon = true;
      var raw = null;
      try { raw = layer.getLatLngs(); } catch (err) { raw = null; }
      // Some DrawTools / Leaflet builds return nested rings even when instanceof fails.
      if (!isPolygon && Array.isArray(raw) && raw.length && Array.isArray(raw[0])) isPolygon = true;
      if (!isPolygon) return null;
      var ring = outerRing(raw);
      return ring ? { type: 'polygon', ring: ring, source: 'memory' } : null;
    }
    return null;
  }
  function shapeFromStorageItem(item) {
    if (!item || typeof item !== 'object') return null;
    var type = String(item.type || '').toLowerCase();
    if (type === 'circle') {
      var center = toLatLng(item.latLng || item.latlng);
      var radius = Number(item.radius);
      if (center && isFinite(radius) && radius > 0) {
        return { type: 'circle', center: center, radius: radius, source: 'storage' };
      }
      return null;
    }
    if (type === 'polygon') {
      var ring = outerRing(item.latLngs || item.latlngs);
      return ring ? { type: 'polygon', ring: ring, source: 'storage' } : null;
    }
    return null;
  }
  function storageShapes(raw) {
    var items = null;
    try { items = JSON.parse(raw); } catch (err) { return { error: 'bad_storage' }; }
    if (!Array.isArray(items)) return { error: 'no_shape' };
    for (var i = items.length - 1; i >= 0; i--) {
      var shape = shapeFromStorageItem(items[i]);
      if (shape) return shape;
    }
    return { error: 'no_shape' };
  }
  function getDrawShape() {
    var dt = window.plugin && window.plugin.drawTools;
    if (dt) {
      var layers = null;
      try {
        if (Array.isArray(dt.drawnItems)) {
          layers = dt.drawnItems;
        } else if (dt.drawnItems && typeof dt.drawnItems.getLayers === 'function') {
          layers = dt.drawnItems.getLayers();
        } else if (dt.drawnItems && typeof dt.drawnItems.eachLayer === 'function') {
          layers = [];
          dt.drawnItems.eachLayer(function (layer) { layers.push(layer); });
        } else if (dt.drawnItems && dt.drawnItems._layers && typeof dt.drawnItems._layers === 'object') {
          layers = [];
          var keys = Object.keys(dt.drawnItems._layers);
          for (var k = 0; k < keys.length; k++) layers.push(dt.drawnItems._layers[keys[k]]);
        }
      } catch (err) { layers = null; }
      if (Array.isArray(layers)) {
        // The LAST drawn polygon/circle wins (markers and polylines are skipped).
        for (var li = layers.length - 1; li >= 0; li--) {
          var shape = shapeFromLayer(layers[li]);
          if (shape) return shape;
        }
      }
    }
    // Fallback for pages where DrawTools has not booted its in-memory layers yet,
    // or when an MPE project uses another localStorage key.
    var keysToTry = [];
    function addKey(value) {
      if (value && keysToTry.indexOf(value) < 0) keysToTry.push(value);
    }
    if (dt) addKey(dt.KEY_STORAGE);
    addKey('plugin-draw-tools-layer');
    try {
      for (var si = 0; si < window.localStorage.length; si++) {
        var lk = window.localStorage.key(si) || '';
        if (lk !== 'iitc-mf-style' && lk.toLowerCase().indexOf('draw-tools') >= 0 &&
            lk.indexOf('iitc-maxfield') !== 0) addKey(lk);
      }
    } catch (err) { /* ignore */ }
    var sawBad = false;
    for (var ki = 0; ki < keysToTry.length; ki++) {
      var raw = null;
      try { raw = window.localStorage.getItem(keysToTry[ki]); } catch (err) { raw = null; }
      if (!raw) continue;
      var found = storageShapes(raw);
      if (!found.error) return found;
      if (found.error === 'bad_storage') sawBad = true;
    }
    if (!dt) return { error: 'no_drawtools' };
    return { error: sawBad ? 'bad_storage' : 'no_shape' };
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
      return t('shape_circle', Math.round(shape.radius));
    }
    return t('shape_polygon', shape.ring.length);
  }
  var SHAPE_ERRORS = {
    no_drawtools: 'err_no_drawtools',
    no_shape: 'err_no_shape',
    bad_storage: 'err_bad_storage'
  };

  function injectCss() {
    if (document.getElementById('iitc-mf-style')) return;
    var style = document.createElement('style');
    style.id = 'iitc-mf-style';
    style.textContent = [
      '.iitc-mf-root{font:12px/1.5 Verdana,Arial,sans-serif;color:#dcdcdc}',
      '.iitc-mf-root .iitc-mf-head{display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:#0c0c0c;border-bottom:1px solid #55555f}',
      '.iitc-mf-root .iitc-mf-head b{font-size:14px;color:#ffce00;letter-spacing:.1px}',
      '.iitc-mf-root .iitc-mf-x{background:none;border:0;color:#aaa;font-size:20px;line-height:1;cursor:pointer;padding:0 4px}',
      '.iitc-mf-root .iitc-mf-x:hover{color:#fff}',
      '.iitc-mf-root .iitc-mf-body{padding:10px 12px}',
      '.iitc-mf-root .iitc-mf-status{padding:6px 8px;border:1px solid #55555f;background:#0c0f12;color:#d6d6d6;margin-bottom:8px;white-space:pre-wrap}',
      '.iitc-mf-root .iitc-mf-status.ok{border-color:#4a8f5a;background:#10241a;color:#b6ecc6}',
      '.iitc-mf-root .iitc-mf-status.err{border-color:#a04a4a;background:#2a1414;color:#ffb8b8}',
      '.iitc-mf-root .iitc-mf-status.info{border-color:#4f5d70;background:#10161e;color:#cdd8e6}',
      '.iitc-mf-root label.iitc-mf-line{display:block;margin:8px 0;color:#d0d0d0}',
      '.iitc-mf-root label.iitc-mf-inline{display:flex;align-items:center;gap:6px;margin:8px 0;color:#d0d0d0}',
      '.iitc-mf-root input[type=text]{width:100%;box-sizing:border-box;margin-top:4px;background:#0c0f12;border:1px solid #666;color:#e0e0e0;border-radius:0;padding:5px 6px;font:inherit}',
      '.iitc-mf-root textarea{width:100%;box-sizing:border-box;height:120px;resize:vertical;background:#0c0f12;border:1px solid #666;color:#d0d0d0;border-radius:0;padding:6px;font:12px/1.45 Consolas,monospace;white-space:pre;margin-top:4px}',
      '.iitc-mf-root details{margin:8px 0 4px;border:1px solid #444;padding:5px 8px;background:#11151a}',
      '.iitc-mf-root summary{cursor:pointer;color:#ffce00}',
      '.iitc-mf-root .iitc-mf-foot{display:flex;flex-wrap:wrap;gap:6px;justify-content:flex-end;padding:8px 12px;border-top:1px solid #55555f}',
      '.iitc-mf-root button.iitc-mf-btn{background:#2b2b2b;color:#e6e6e6;border:1px solid #666;border-radius:2px;padding:5px 10px;font:inherit;cursor:pointer}',
      '.iitc-mf-root button.iitc-mf-btn:hover{background:#3a3a3a;border-color:#999}',
      '.iitc-mf-root button.iitc-mf-btn:disabled{opacity:.45;cursor:not-allowed}',
      '.iitc-mf-root button.iitc-mf-primary{border-color:#ffce00;color:#ffce00;background:#262418}',
      '.iitc-mf-root button.iitc-mf-primary:hover{background:#33301e}',
      '.iitc-mf-root a.iitc-mf-openlink{color:#ffce00;word-break:break-all}',
      '.iitc-mf-root .iitc-mf-small{font-size:11px;color:#9a9a9a;margin-top:4px}',
      '.iitc-mf-root .iitc-mf-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px}',
      '.iitc-mf-root .iitc-mf-bar label{display:flex;align-items:center;gap:6px;color:#d0d0d0}',
      '.iitc-mf-root select{background:#0c0f12;border:1px solid #666;color:#e0e0e0;border-radius:0;padding:4px 6px;font:inherit}',
      '#iitc-mf-modal{position:fixed;inset:0;z-index:20000;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center}',
      '#iitc-mf-modal .iitc-mf-box{width:min(560px,calc(100vw - 32px));max-height:calc(100vh - 40px);overflow:auto;background:#161a1f;border:1px solid #666;box-shadow:0 8px 30px rgba(0,0,0,.6)}'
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
      if (showStatus) renderCollectStatus(res);
      return res;
    }
    var text = maxfieldText(res.portals);
    if (textarea) textarea.value = text;
    var tooMany = res.portals.length > MAX_PORTALS;
    var canSend = res.portals.length > 0 && !tooMany;
    if (send) send.disabled = !canSend;
    if (copyMax) copyMax.disabled = false;
    if (copyMe) copyMe.disabled = false;
    if (showStatus) renderCollectStatus(res);
    return res;
  }
  function renderCollectStatus(res) {
    if (!res) return;
    if (!res.ok) {
      var err = SHAPE_ERRORS[res.error] ? t(SHAPE_ERRORS[res.error]) : t('err_read', res.error);
      setStatus(err, 'err');
      return;
    }
    var tooMany = res.portals.length > MAX_PORTALS;
    var canSend = res.portals.length > 0 && !tooMany;
    var msg = shapeLabel(res.shape) + '\n' + t('found', res.portals.length);
    if (tooMany) {
      msg += '\n' + t('too_many', MAX_PORTALS);
    } else if (!res.portals.length) {
      msg += '\n' + t('no_portals');
    }
    setStatus(msg, canSend ? 'info' : 'err');
  }
  var refreshTimer = null;
  function scheduleDialogRefresh() {
    if (!P._dialogOpen) return;
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(function () {
      refreshTimer = null;
      if (P._dialogOpen) refreshDialog(true);
    }, 80);
  }
  // "Refresh area" must request fresh portal data, not just re-read window.portals.
  // Like the classic Show All Portals plugin, temporarily force the map data zoom
  // to 17 while the request runs, so low map zoom levels still fetch portal detail.
  function restoreDataZoom() {
    var saved = P._zoomOverride;
    if (!saved) return;
    P._zoomOverride = null;
    try {
      if (saved.legacy !== undefined && window.getDataZoomForMapZoom === saved.wrapper) {
        window.getDataZoomForMapZoom = saved.legacy;
      }
    } catch (err) { /* ignore */ }
    try {
      var tiles = window.IITC && window.IITC.map && window.IITC.map.tiles;
      if (saved.tiles !== undefined && tiles && tiles.getDataZoomForMapZoom === saved.wrapper) {
        tiles.getDataZoomForMapZoom = saved.tiles;
      }
    } catch (err) { /* ignore */ }
  }
  function forceHighDataZoom() {
    if (P._zoomOverride) return true;
    var wrapper = function () { return 17; };
    var saved = { wrapper: wrapper };
    try {
      if (typeof window.getDataZoomForMapZoom === 'function') {
        var legacy = window.getDataZoomForMapZoom;
        window.getDataZoomForMapZoom = wrapper;
        saved.legacy = legacy;
      }
    } catch (err) { /* ignore */ }
    try {
      var tiles = window.IITC && window.IITC.map && window.IITC.map.tiles;
      if (tiles && typeof tiles.getDataZoomForMapZoom === 'function') {
        var original = tiles.getDataZoomForMapZoom;
        tiles.getDataZoomForMapZoom = wrapper;
        saved.tiles = original;
      }
    } catch (err) { /* ignore */ }
    if (saved.legacy === undefined && saved.tiles === undefined) return false;
    P._zoomOverride = saved;
    return true;
  }
  function finishAreaRefresh() {
    if (P._refreshTimer) {
      clearTimeout(P._refreshTimer);
      P._refreshTimer = null;
    }
    if (P._refreshTick) {
      clearInterval(P._refreshTick);
      P._refreshTick = null;
    }
    P._refreshing = false;
    restoreDataZoom();
    var btn = document.getElementById('iitc-mf-refresh');
    if (btn) btn.disabled = false;
    refreshDialog(true);
  }
  function refreshProgressStatus() {
    var elapsed = Math.max(0, Math.round((Date.now() - (P._refreshStartedAt || Date.now())) / 1000));
    var count = (P.lastCollect && P.lastCollect.ok) ? P.lastCollect.portals.length : 0;
    setStatus(t('refresh_progress', elapsed, count), 'info');
  }
  function updateRefreshProgress() {
    if (!P._refreshing) return;
    if (P._dialogOpen) {
      refreshDialog(false);
      refreshProgressStatus();
    }
  }
  function onMapDataRefreshEnd() {
    if (P._refreshing) {
      finishAreaRefresh();
      return;
    }
    scheduleDialogRefresh();
  }
  var refreshEventBound = false;
  function bindMapEvents() {
    if (refreshEventBound) return;
    try {
      if (typeof window.addHook === 'function') {
        window.addHook('mapDataRefreshEnd', onMapDataRefreshEnd);
        refreshEventBound = true;
      } else if (window.IITC && window.IITC.hooks && typeof window.IITC.hooks.on === 'function') {
        window.IITC.hooks.on('mapDataRefreshEnd', onMapDataRefreshEnd);
        refreshEventBound = true;
      }
    } catch (err) { /* ignore */ }
  }
  function requestAreaRefresh() {
    if (P._refreshing) return;
    bindMapEvents();
    var target = null;
    try {
      if (window.mapDataRequest && typeof window.mapDataRequest.refresh === 'function') {
        target = window.mapDataRequest;
      } else if (window.requests && typeof window.requests.refresh === 'function') {
        target = window.requests;
      }
    } catch (err) { target = null; }
    if (!target) {
      refreshDialog(true);
      setStatus(t('refresh_unavailable'), 'err');
      return;
    }
    P._refreshing = true;
    P._refreshStartedAt = Date.now();
    var btn = document.getElementById('iitc-mf-refresh');
    if (btn) btn.disabled = true;
    forceHighDataZoom();
    setStatus(t('refresh_running'), 'info');
    P._refreshTick = setInterval(updateRefreshProgress, 1000);
    var timeoutMs = P._refreshTimeoutMs || REFRESH_TIMEOUT_MS;
    P._refreshTimer = setTimeout(function () {
      P._refreshTimer = null;
      if (!P._refreshing) return;
      var elapsed = Math.max(0, Math.round((Date.now() - (P._refreshStartedAt || Date.now())) / 1000));
      finishAreaRefresh();
      if (P.lastCollect && P.lastCollect.ok) {
        var res = P.lastCollect;
        setStatus(shapeLabel(res.shape) + '\n' + t('found', res.portals.length) +
          '\n' + t('refresh_timeout', elapsed, res.portals.length), 'info');
      }
    }, timeoutMs);
    try {
      target.refresh();
    } catch (err) {
      finishAreaRefresh();
      if (P.lastCollect && P.lastCollect.ok) {
        var r = P.lastCollect;
        setStatus(shapeLabel(r.shape) + '\n' + t('found', r.portals.length) +
          '\n' + t('refresh_failed', (err && err.message) || String(err)), 'err');
      }
    }
  }
  var drawEvents = { hook: false, iitc: false, map: false, tries: 0 };
  function bindDrawToolsEvents() {
    bindMapEvents();
    try {
      if (!drawEvents.hook && typeof window.addHook === 'function') {
        window.addHook('pluginDrawTools', scheduleDialogRefresh);
        drawEvents.hook = true;
      }
    } catch (err) { /* ignore */ }
    try {
      if (!drawEvents.iitc && window.IITC && window.IITC.hooks &&
          typeof window.IITC.hooks.on === 'function') {
        window.IITC.hooks.on('pluginDrawTools', scheduleDialogRefresh);
        drawEvents.iitc = true;
      }
    } catch (err) { /* ignore */ }
    try {
      if (!drawEvents.map && window.map && typeof window.map.on === 'function') {
        window.map.on('draw:created draw:edited draw:deleted', scheduleDialogRefresh);
        drawEvents.map = true;
      }
    } catch (err) { /* ignore */ }
    if ((!drawEvents.map || (!drawEvents.hook && !drawEvents.iitc)) && drawEvents.tries++ < 30) {
      setTimeout(bindDrawToolsEvents, 1000);
    }
  }
  function langOptionsMarkup() {
    var out = [];
    for (var i = 0; i < LANGS.length; i++) {
      out.push('<option value="' + esc(LANGS[i][0]) + '"' +
        (LANGS[i][0] === LANG ? ' selected' : '') + '>' + esc(LANGS[i][1]) + '</option>');
    }
    return out.join('');
  }
  function syncToolboxLink() {
    var link = document.getElementById('iitc-mf-update-link');
    if (!link) return;
    link.textContent = t('title');
    link.title = t('link_title');
  }
  function updateDialogLanguage() {
    var root = (P._dialogRef && P._dialogRef[0]) ? P._dialogRef[0] : null;
    var scopes = [root, document];
    for (var s = 0; s < scopes.length; s++) {
      var scope = scopes[s];
      if (!scope || !scope.querySelectorAll) continue;
      var nodes = scope.querySelectorAll('[data-i18n]');
      for (var i = 0; i < nodes.length; i++) {
        var key = nodes[i].getAttribute('data-i18n');
        if (key && Object.prototype.hasOwnProperty.call(I18N[LANG], key)) {
          nodes[i].textContent = t(key);
        }
      }
    }
    syncToolboxLink();
    var titleEl = document.getElementById('iitc-mf-title');
    if (titleEl) titleEl.textContent = t('title');
    var modal = document.getElementById('iitc-mf-modal');
    if (modal) modal.setAttribute('aria-label', t('title'));
    var closeEl = document.getElementById('iitc-mf-close');
    if (closeEl) closeEl.setAttribute('aria-label', t('close'));
    try {
      if (P._dialogRef && typeof P._dialogRef.dialog === 'function' &&
          P._dialogRef[0] && P._dialogRef[0].nodeType === 1) {
        P._dialogRef.dialog('option', 'title', t('title'));
      }
    } catch (err) { /* ignore */ }
    var openLink = document.querySelector('#iitc-mf-open-url a');
    if (openLink) openLink.textContent = t('open_view', openLink.getAttribute('href') || '');
    if (P._refreshing) refreshProgressStatus();
    else if (P.lastCollect) renderCollectStatus(P.lastCollect);
  }
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }
  function bodyMarkup() {
    return [
      '<div class="iitc-mf-body">',
      '  <div class="iitc-mf-bar">',
      '    <label><span data-i18n="lang_label">' + esc(t('lang_label')) + '</span> <select id="iitc-mf-lang">' + langOptionsMarkup() + '</select></label>',
      '    <button type="button" class="iitc-mf-btn" id="iitc-mf-refresh"><span data-i18n="refresh">' + esc(t('refresh')) + '</span></button>',
      '  </div>',
      '  <div class="iitc-mf-status info" id="iitc-mf-status"></div>',
      '  <div class="iitc-mf-small" data-i18n="desc">' + esc(t('desc')) + '</div>',
      '  <label class="iitc-mf-line"><span data-i18n="list_label">' + esc(t('list_label')) + '</span><textarea id="iitc-mf-text" readonly></textarea></label>',
      '  <details><summary data-i18n="options">' + esc(t('options')) + '</summary>',
      '    <label class="iitc-mf-line"><span data-i18n="base_label">' + esc(t('base_label')) + '</span><input type="text" id="iitc-mf-base" spellcheck="false"></label>',
      '    <label class="iitc-mf-inline"><input type="checkbox" id="iitc-mf-open"> <span data-i18n="open_after">' + esc(t('open_after')) + '</span></label>',
      '    <div class="iitc-mf-small" data-i18n="open_hint">' + esc(t('open_hint')) + '</div>',
      '  </details>',
      '</div>'
    ].join('\n');
  }
  function buttonsMarkup() {
    return [
      '<div class="iitc-mf-foot">',
      '  <button type="button" class="iitc-mf-btn" id="iitc-mf-copy-me"><span data-i18n="copy_me">' + esc(t('copy_me')) + '</span></button>',
      '  <button type="button" class="iitc-mf-btn" id="iitc-mf-copy"><span data-i18n="copy">' + esc(t('copy')) + '</span></button>',
      '  <button type="button" class="iitc-mf-btn iitc-mf-primary" id="iitc-mf-send"><span data-i18n="send">' + esc(t('send')) + '</span></button>',
      '</div>'
    ].join('\n');
  }
  function closeDialog() {
    if (!P._closeDialog) return;
    var fn = P._closeDialog;
    P._closeDialog = null;
    try { fn(); } catch (err) { /* ignore */ }
  }
  function openDialog() {
    injectCss();
    closeDialog();
    var useNative = typeof window.dialog === 'function' && (window.jQuery || window.$);
    var container = null;
    if (useNative) {
      var html = '<div class="iitc-mf-root">' + bodyMarkup() + buttonsMarkup() + '</div>';
      var $content = null;
      var nativeClose = function () {
        if (P._dialogRef === $content) {
          P._dialogRef = null;
          P._dialogOpen = false;
        }
        if (P._closeDialog === nativeClose) P._closeDialog = null;
      };
      $content = window.dialog({
        id: 'iitc-mf-dialog',
        title: t('title'),
        html: html,
        width: 560,
        dialogClass: 'iitc-mf-dialog',
        // IITC's window.dialog owns the jQuery UI close handler and removes the
        // dialog DOM. Overriding `close` here would leave the old DOM (and its
        // duplicate element IDs) behind, so re-opening would bind to stale nodes.
        closeCallback: nativeClose
      });
      container = ($content && $content[0]) ? $content[0] : document.body;
      P._dialogRef = $content;
      P._closeDialog = function () {
        try { if ($content) $content.dialog('close'); } catch (err) {
          try { if ($content) $content.closest('.ui-dialog').remove(); } catch (err2) { /* ignore */ }
        }
      };
    } else {
      var old = document.getElementById('iitc-mf-modal');
      if (old) old.parentNode.removeChild(old);
      var modal = document.createElement('div');
      modal.id = 'iitc-mf-modal';
      modal.innerHTML =
        '<div class="iitc-mf-box iitc-mf-root" role="dialog" aria-modal="true" aria-label="' + esc(t('title')) + '">' +
        '<div class="iitc-mf-head"><b id="iitc-mf-title">' + esc(t('title')) + '</b>' +
        '<button type="button" class="iitc-mf-x" id="iitc-mf-close" aria-label="' + esc(t('close')) + '">×</button></div>' +
        bodyMarkup() + buttonsMarkup() + '</div>';
      document.body.appendChild(modal);
      container = modal;
      var onKey = function (e) { if (e.key === 'Escape') closeFallback(); };
      var closeFallback = function () {
        if (modal.parentNode) modal.parentNode.removeChild(modal);
        document.removeEventListener('keydown', onKey);
        if (P._dialogRef === modal) {
          P._dialogRef = null;
          P._dialogOpen = false;
        }
        if (P._closeDialog === closeFallback) P._closeDialog = null;
      };
      P._closeDialog = closeFallback;
      P._dialogRef = modal;
      document.addEventListener('keydown', onKey);
      document.getElementById('iitc-mf-close').addEventListener('click', closeFallback);
      modal.addEventListener('click', function (e) { if (e.target === modal) closeFallback(); });
    }
    P._dialogOpen = true;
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
    var langSel = document.getElementById('iitc-mf-lang');
    langSel.addEventListener('change', function () {
      var value = baseInput.value.trim();
      if (!/^https?:\/\//i.test(value)) value = 'http://' + value;
      setStore(STORE_BASE, value.replace(/\/+$/, '') || DEFAULT_BASE);
      setStore(STORE_OPEN, openCheck.checked ? '1' : '0');
      var next = String(langSel.value || '');
      if (!I18N[next]) next = 'zh-CN';
      LANG = next;
      setStore(STORE_LANG, LANG);
      updateDialogLanguage();
    });
    document.getElementById('iitc-mf-refresh').addEventListener('click', function () {
      requestAreaRefresh();
    });
    document.getElementById('iitc-mf-copy').addEventListener('click', function () {
      var res = refreshDialog(false);
      if (!res.ok) {
        setStatus(SHAPE_ERRORS[res.error] ? t(SHAPE_ERRORS[res.error]) : t('err_read', res.error), 'err');
        return;
      }
      copyText(maxfieldText(res.portals)).then(function () {
        setStatus(t('copied_max', res.portals.length), 'ok');
      });
    });
    document.getElementById('iitc-mf-copy-me').addEventListener('click', function () {
      var res = refreshDialog(false);
      if (!res.ok) {
        setStatus(SHAPE_ERRORS[res.error] ? t(SHAPE_ERRORS[res.error]) : t('err_read', res.error), 'err');
        return;
      }
      copyText(multiExportText(res.portals)).then(function () {
        setStatus(t('copied_me', res.portals.length), 'ok');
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
      setStatus(t('uploading', res.portals.length, base), 'info');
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
        var text = t('uploaded', body.count, body.id);
        if (body.rejected) text += t('rejected_part', body.rejected);
        setStatus(text, 'ok');
        var oldLink = document.getElementById('iitc-mf-open-url');
        if (oldLink && oldLink.parentNode) oldLink.parentNode.removeChild(oldLink);
        var wrap = document.createElement('p');
        wrap.id = 'iitc-mf-open-url';
        wrap.className = 'iitc-mf-small';
        var a = document.createElement('a');
        a.className = 'iitc-mf-openlink';
        a.href = url;
        a.target = '_blank';
        a.rel = 'noopener';
        a.textContent = t('open_view', url);
        wrap.appendChild(a);
        var bodyEl = (container || document).querySelector('.iitc-mf-body');
        if (bodyEl) bodyEl.appendChild(wrap);
        if (openCheck.checked && typeof window.open === 'function') window.open(url, '_blank', 'noopener');
      }).catch(function (err) {
        if (timer) clearTimeout(timer);
        var reason = err && err.name === 'AbortError' ? t('timeout') : (err && err.message) || String(err);
        setStatus(t('upload_failed', reason), 'err');
      }).then(function () {
        var btn = document.getElementById('iitc-mf-send');
        if (btn) btn.disabled = false;
      });
    });
    refreshDialog(true);
    bindDrawToolsEvents();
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
    link.textContent = t('title');
    link.title = t('link_title');
    link.addEventListener('click', function (e) {
      e.preventDefault();
      openDialog();
    });
    toolbox.appendChild(link);
    syncToolboxLink();
  }
  function setup() {
    injectCss();
    addToolboxLink();
    bindDrawToolsEvents();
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
