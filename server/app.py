#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - app.py

FastAPI application: JSON API + static frontend.

Endpoints
---------
GET    /                              the web UI
GET    /api/health                    liveness probe
GET    /api/config                    defaults and limits (for the UI)
GET    /api/version                   server / Maxfield versions
POST   /api/import                    import a CSV portal list
POST   /api/iitc/import               upload portals from the IITC userscript
GET    /api/iitc/import/latest        newest IITC upload (``?after=N``)
GET    /api/iitc/import/{import_id}   one IITC upload
POST   /api/plan                      create a plan job
GET    /api/jobs                      recent jobs
GET    /api/jobs/{job_id}             job status (``?log=1`` for log)
POST   /api/jobs/{job_id}/cancel      cancel a queued/running job
DELETE /api/jobs/{job_id}             delete a finished job
GET    /api/jobs/{job_id}/result      the computed plan (JSON)
GET    /api/jobs/{job_id}/files       generated files
GET    /api/jobs/{job_id}/files/{p}   download one generated file
POST   /api/assistant                 natural language -> parameters
GET    /api/assistant/config          assistant settings (no API key)
POST   /api/assistant/config          save assistant settings
DELETE /api/assistant/config          clear saved assistant settings
"""

import datetime
import json
import mimetypes
import os
import platform
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import csvimport, llm
from .iitc_import import IitcImportError, IitcImportStore
from .jobs import JobManager, _write_json_atomic, sweep_orphan_workers
from .maxfield.maxfield import (PortalParseError, __version__,
                                parse_portal_text)
from .planbuild import (_merge_zones, _parse_existing_links,
                        _parse_start_vertices, _parse_zones)

SERVER_VERSION = '1.7.38'

MAX_PORTALS_TEXT = 1_000_000

# --- error-report hardening (no auth, but bound disk growth and rate) ---
MAX_REPORTS = 200            # 最多保留的错误报告文件数（超出删除最旧的）
REPORT_RATE_WINDOW = 60.0    # 节流窗口（秒）
MAX_REPORTS_PER_WINDOW = 30  # 每个客户端每窗口最多报告数

_report_lock = threading.Lock()
_report_timestamps = {}      # client_key -> list[float]（monotonic 秒）


def _report_rate_limited(client_key: str) -> bool:
    """Return True if this client already exhausted its report budget."""
    now = time.monotonic()
    with _report_lock:
        # 偶发清理长期不活跃的 key，避免内存无限增长
        if len(_report_timestamps) > 10_000:
            cutoff = now - REPORT_RATE_WINDOW
            for key in list(_report_timestamps):
                stamps = [t for t in _report_timestamps[key] if t > cutoff]
                if stamps:
                    _report_timestamps[key] = stamps
                else:
                    del _report_timestamps[key]
        stamps = _report_timestamps.get(client_key)
        if stamps is None:
            _report_timestamps[client_key] = [now]
            return False
        cutoff = now - REPORT_RATE_WINDOW
        stamps = [t for t in stamps if t > cutoff]
        if len(stamps) >= MAX_REPORTS_PER_WINDOW:
            _report_timestamps[client_key] = stamps
            return True
        stamps.append(now)
        _report_timestamps[client_key] = stamps
        return False


def _prune_reports(reports_dir: Path) -> None:
    """Keep at most MAX_REPORTS report files, deleting the oldest first."""
    try:
        files = sorted(reports_dir.glob('*.json'), key=lambda p: p.name)
        for old in files[:-MAX_REPORTS]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass

DEFAULT_PARAMS = {
    'num_agents': 1,
    'num_field_iterations': 1000,
    'num_cpus': 1,
    'max_route_solutions': 1000,
    'max_route_runtime': 60,
    'under_field_limit': 2000,
    'output_csv': True,
    'images': False,
    'step_plots': False,
    'mode': 'maximize',
    'layers': 3,
    'bamboo_time_limit': 120.0,
    'build_segments': 10,
    'path_first': True,
    'agent_strategy': 'simultaneous',
    'walk_pace': 15.0,
    'num_solutions': 1,
    'no_time_limit': False,
    'zones_text': '',
    'zones_blocked_text': '',
    'start_vertices': '',
    'existing_links': [],
    'max_sbul': 0,
}

PARAM_LIMITS = {
    'build_segments': (1, 10, 'int'),
    'num_agents': (1, 40, 'int'),
    'num_field_iterations': (1, 100_000, 'int'),
    'num_cpus': (1, 32, 'int'),
    'max_route_solutions': (1, 100_000, 'int'),
    'max_route_runtime': (1.0, 3600.0, 'float'),
    'under_field_limit': (0.0, 100_000.0, 'float'),
    'walk_pace': (5.0, 60.0, 'float'),
    'bamboo_time_limit': (0.0, 1_000_000_000.0, 'float'),
    'num_solutions': (1, 5, 'int'),
    'max_sbul': (0, 100_000, 'int'),
}

# Generation modes. "maximize" is the classical random-search planner;
# the others bias the recursive field splitter towards single-vertex,
# dual-vertex, triple-vertex ("centroid"), a single-anchor fan-sector
# multilayer mode ("sector") or a homogeneous recursive bamboo
# ("bamboo").
GEN_MODES = ('maximize', 'single', 'sector', 'dual', 'triple', 'bamboo')

UNDER_FIELD_PRESETS = [
    {'label': '2 km（2024 年 1 月后的规则）', 'value': 2000},
    {'label': '500 m（2022 年 4 月之前的老规则）', 'value': 500},
    {'label': '关闭（不限制）', 'value': 0},
]


def _int_param(params, key):
    value = params.get(key, DEFAULT_PARAMS[key])
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(400, '参数 {0} 必须是数值'.format(key))
    if float(value) != int(value):
        raise HTTPException(400, '参数 {0} 必须是数值'.format(key))
    value = int(value)
    minimum, maximum, _ = PARAM_LIMITS[key]
    if not minimum <= value <= maximum:
        raise HTTPException(
            400, '参数 {0} 必须在 {1} 到 {2} 之间'.format(
                key, minimum, maximum))
    return value


def _float_param(params, key):
    value = params.get(key, DEFAULT_PARAMS[key])
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise HTTPException(400, '参数 {0} 必须是数值'.format(key))
    value = float(value)
    minimum, maximum, _ = PARAM_LIMITS[key]
    if not minimum <= value <= maximum:
        raise HTTPException(
            400, '参数 {0} 必须在 {1} 到 {2} 之间'.format(key, minimum, maximum))
    return value


def _bool_param(params, key):
    value = params.get(key, DEFAULT_PARAMS[key])
    if not isinstance(value, bool):
        raise HTTPException(400, '参数 {0} 必须是布尔值'.format(key))
    return value


def _mode_param(params):
    value = params.get('mode', DEFAULT_PARAMS['mode'])
    if value not in GEN_MODES:
        raise HTTPException(
            400, '参数 mode 必须是 {0} 之一'.format(' / '.join(GEN_MODES)))
    return value


def _layers_param(params):
    value = params.get('layers', DEFAULT_PARAMS['layers'])
    if isinstance(value, str) and value.strip().lower() in (
            'max', 'auto', 'maximum'):
        return 'max'
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(
            400, '参数 layers 必须是 3 到 7 的整数，或 max（最大）')
    if float(value) != int(value):
        raise HTTPException(400, '参数 layers 必须是数值')
    value = int(value)
    if not 3 <= value <= 7:
        raise HTTPException(
            400, '参数 layers 必须在 3 到 7 之间（或 max）')
    return value


def _agent_strategy_param(params):
    value = params.get('agent_strategy', DEFAULT_PARAMS['agent_strategy'])
    if value not in ('simultaneous', 'route', 'round_robin'):
        raise HTTPException(
            400, '参数 agent_strategy 必须是 simultaneous、route 或 round_robin')
    return value


def _start_vertices_param(params):
    """Normalise "specify the starting triangle" to a comma string."""
    value = params.get('start_vertices', DEFAULT_PARAMS['start_vertices'])
    if value is None:
        return ''
    if isinstance(value, (list, tuple)):
        value = ', '.join(str(item).strip() for item in value if str(item).strip())
    elif isinstance(value, str):
        value = value.strip()
    else:
        raise HTTPException(
            400, '参数 start_vertices 必须是 1–3 个 portal 名（字符串或数组）')
    if len(value) > 300:
        raise HTTPException(
            400, '参数 start_vertices 过长（最多 300 字符）')
    return value


def _max_sbul_param(params):
    """Usable SBUL total: integer >= 0 (blank = 0, no SBUL allowed)."""
    value = params.get('max_sbul', DEFAULT_PARAMS['max_sbul'])
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0
    if isinstance(value, bool):
        raise HTTPException(400, '参数 max_sbul 必须是非负整数（留空按 0 处理）')
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HTTPException(400, '参数 max_sbul 必须是非负整数（留空按 0 处理）')
    if number != int(number):
        raise HTTPException(400, '参数 max_sbul 必须是非负整数（留空按 0 处理）')
    integer = int(number)
    minimum, maximum, _ = PARAM_LIMITS['max_sbul']
    if not minimum <= integer <= maximum:
        raise HTTPException(
            400, '参数 max_sbul 必须在 {0} 到 {1} 之间（留空按 0 处理）'.format(
                minimum, maximum))
    return integer


def _validate_request(body):
    if not isinstance(body, dict):
        raise HTTPException(400, '请求体必须是 JSON 对象')
    portals_text = body.get('portals')
    if not isinstance(portals_text, str) or not portals_text.strip():
        raise HTTPException(400, 'portals 不能为空')
    if len(portals_text) > MAX_PORTALS_TEXT:
        raise HTTPException(
            400, 'portals 文本过长（上限 {0} 字符）'.format(MAX_PORTALS_TEXT))
    params = body.get('params') or {}
    if not isinstance(params, dict):
        raise HTTPException(400, 'params 必须是 JSON 对象')
    zones_text = str(params.get('zones_text') or '').strip()[:20000]
    zones_blocked_text = str(
        params.get('zones_blocked_text') or '').strip()[:20000]
    start_vertices = _start_vertices_param(params)
    clean_params = {
        'num_agents': _int_param(params, 'num_agents'),
        'num_field_iterations': _int_param(params, 'num_field_iterations'),
        'num_cpus': _int_param(params, 'num_cpus'),
        'max_route_solutions': _int_param(params, 'max_route_solutions'),
        'max_route_runtime': _float_param(params, 'max_route_runtime'),
        'under_field_limit': _float_param(params, 'under_field_limit'),
        'output_csv': _bool_param(params, 'output_csv'),
        'images': _bool_param(params, 'images'),
        'step_plots': _bool_param(params, 'step_plots'),
        'mode': _mode_param(params),
        'layers': _layers_param(params),
        'bamboo_time_limit': _float_param(params, 'bamboo_time_limit'),
        'build_segments': _int_param(params, 'build_segments'),
        'path_first': _bool_param(params, 'path_first'),
        'agent_strategy': _agent_strategy_param(params),
        'walk_pace': _float_param(params, 'walk_pace'),
        'num_solutions': _int_param(params, 'num_solutions'),
        'no_time_limit': _bool_param(params, 'no_time_limit'),
        'zones_text': zones_text,
        'zones_blocked_text': zones_blocked_text,
        'start_vertices': start_vertices,
        'existing_links': params.get('existing_links') or [],
        'max_sbul': _max_sbul_param(params),
    }
    try:
        portals, _warnings = parse_portal_text(portals_text)
    except PortalParseError as err:
        raise HTTPException(400, 'portal 解析失败：{0}'.format(err))
    if len(portals) > 5000:
        raise HTTPException(400, 'portal 数量过多（上限 5000）')
    if not 3 <= len(portals) <= 5000:
        raise HTTPException(
            400, '至少需要 3 个 portal，当前只解析到 {0} 个'
            .format(len(portals)))
    try:
        zone_of, zones = _parse_zones(zones_text, portals)
        blocked_of, blocked_zones = _parse_zones(zones_blocked_text, portals)
        _merge_zones(zone_of, zones, blocked_of, blocked_zones, portals)
    except ValueError as err:
        raise HTTPException(400, '区域约束有误：{0}'.format(err))
    try:
        _parse_start_vertices(start_vertices, portals,
                              str(clean_params.get('mode') or 'maximize'))
    except ValueError as err:
        raise HTTPException(400, '指定顶点有误：{0}'.format(err))
    try:
        clean_params['existing_links'] = [
            list(pair) for pair in _parse_existing_links(
                clean_params.get('existing_links'), portals)]
    except ValueError as err:
        raise HTTPException(400, '已有 link 有误：{0}'.format(err))
    started_at = datetime.datetime.now().astimezone().isoformat(
        timespec='seconds')
    return {
        'portals': portals_text,
        'params': clean_params,
        'num_portals': len(portals),
        'started_at': started_at,
    }


def _assistant_params(params):
    """
    Validate the subset of parameters proposed by the LLM assistant.

    Only the keys the model actually returned are kept, already
    normalised (int/float/bool) and range-checked, so the front end can
    apply them without re-validating.
    """
    if not isinstance(params, dict):
        raise HTTPException(400, '模型返回的参数格式无效')
    clean = {}
    if 'num_agents' in params:
        clean['num_agents'] = _int_param(params, 'num_agents')
    if 'num_field_iterations' in params:
        clean['num_field_iterations'] = _int_param(
            params, 'num_field_iterations')
    if 'num_cpus' in params:
        clean['num_cpus'] = _int_param(params, 'num_cpus')
    if 'max_sbul' in params:
        clean['max_sbul'] = _max_sbul_param(params)
    if 'max_route_solutions' in params:
        clean['max_route_solutions'] = _int_param(
            params, 'max_route_solutions')
    if 'max_route_runtime' in params:
        clean['max_route_runtime'] = _float_param(params, 'max_route_runtime')
    if 'under_field_limit' in params:
        clean['under_field_limit'] = _float_param(params, 'under_field_limit')
    if 'output_csv' in params:
        clean['output_csv'] = _bool_param(params, 'output_csv')
    if 'images' in params:
        clean['images'] = _bool_param(params, 'images')
    if 'step_plots' in params:
        clean['step_plots'] = _bool_param(params, 'step_plots')
    if 'mode' in params:
        clean['mode'] = _mode_param(params)
    if 'layers' in params:
        clean['layers'] = _layers_param(params)
    if 'agent_strategy' in params:
        clean['agent_strategy'] = _agent_strategy_param(params)
    if 'walk_pace' in params:
        clean['walk_pace'] = _float_param(params, 'walk_pace')
    if 'num_solutions' in params:
        clean['num_solutions'] = _int_param(params, 'num_solutions')
    if 'no_time_limit' in params:
        clean['no_time_limit'] = _bool_param(params, 'no_time_limit')
    if 'path_first' in params:
        clean['path_first'] = _bool_param(params, 'path_first')
    if 'zones_text' in params:
        value = params['zones_text']
        if not isinstance(value, str):
            raise HTTPException(400, '参数 zones_text 必须是字符串')
        clean['zones_text'] = value.strip()[:20000]
    if 'zones_blocked_text' in params:
        value = params['zones_blocked_text']
        if not isinstance(value, str):
            raise HTTPException(400, '参数 zones_blocked_text 必须是字符串')
        clean['zones_blocked_text'] = value.strip()[:20000]
    if 'start_vertices' in params:
        clean['start_vertices'] = _start_vertices_param(params)
    return clean


def _log_assistant(text, params, explain):
    """Append one assistant exchange to data/assistant_log.jsonl (best effort)."""
    path = Path(llm._data_dir()) / 'assistant_log.jsonl'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            os.replace(path, path.with_suffix('.jsonl.old'))
        record = {
            'ts': datetime.datetime.now().astimezone().isoformat(
                timespec='seconds'),
            'text': str(text)[:2000],
            'params': params,
            'explain': str(explain)[:500],
        }
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


def create_app(project_root=None):
    root = Path(project_root or os.environ.get('MAXFIELD_ROOT') or
                Path(__file__).resolve().parent.parent).resolve()
    def _sweep_orphans_async():
        # PowerShell 枚举进程需 0.5~2s，放到后台线程避免阻塞服务启动。
        # 清理逻辑只杀「非本进程后代」的残留 worker（用 os.getpid()
        # 判定，serve.py 与单测宿主都正确），与本进程新派生的 worker
        # 无竞态。
        try:
            swept = sweep_orphan_workers()
            if swept:
                print('[maxfield] swept {0} orphan worker tree(s)'.
                      format(swept))
        except Exception:
            pass

    threading.Thread(target=_sweep_orphans_async, daemon=True,
                     name='maxfield-sweep').start()
    manager = JobManager(root)
    iitc_store = IitcImportStore(manager.data_dir)
    if os.environ.get('MAXFIELD_PREWARM', '1') not in ('0', 'false', 'False'):
        manager.prestart()
    static_dir = root / 'server' / 'static'

    app = FastAPI(title='Ingress Maxfield', version=SERVER_VERSION)
    app.state.manager = manager
    app.state.project_root = root
    app.state.iitc_store = iitc_store

    @app.middleware('http')
    async def iitc_cors(request, call_next):
        """Allow the IITC userscript (intel.ingress.com) to talk to this API."""
        if not request.url.path.startswith('/api/iitc/'):
            return await call_next(request)
        headers = {
            'Access-Control-Allow-Origin': '*',
            'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
            'Access-Control-Allow-Headers': 'Content-Type',
            'Access-Control-Max-Age': '86400',
        }
        if request.headers.get('access-control-request-private-network') == 'true':
            headers['Access-Control-Allow-Private-Network'] = 'true'
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)
        response = await call_next(request)
        for key, value in headers.items():
            response.headers[key] = value
        return response

    @app.on_event('shutdown')
    def _shutdown_manager():
        manager.close()

    # 前端缓存策略：
    # - HTML 入口(`/`)始终 no-cache，确保拿到最新版本引用；
    # - 带版本号的三大件(style.css / app.js / i18n.js，靠 `?v=` 缓存失效)
    #   用 immutable 长缓存，浏览器不再每次加载都发条件请求；
    # - 未版本化的静态文件(example.txt / IITC userscript)给短缓存。
    _IMMUTABLE_STATIC = {'style.css', 'app.js', 'i18n.js'}

    @app.middleware('http')
    async def no_cache_frontend(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == '/':
            response.headers['Cache-Control'] = 'no-cache, must-revalidate'
        elif path.startswith('/static/'):
            name = path.rsplit('/', 1)[-1]
            if name in _IMMUTABLE_STATIC:
                response.headers['Cache-Control'] = \
                    'public, max-age=31536000, immutable'
            else:
                response.headers['Cache-Control'] = 'public, max-age=300'
        return response

    @app.get('/api/health')
    def health():
        return {'ok': True, 'version': SERVER_VERSION}

    @app.get('/api/version')
    def version():
        return {'server': SERVER_VERSION, 'maxfield': __version__}

    @app.get('/api/config')
    def config():
        return {
            'version': SERVER_VERSION,
            'maxfield_version': __version__,
            'defaults': dict(DEFAULT_PARAMS),
            'limits': {key: {'min': value[0], 'max': value[1]}
                       for key, value in PARAM_LIMITS.items()},
            'under_field_presets': UNDER_FIELD_PRESETS,
            'max_portals_text': MAX_PORTALS_TEXT,
            'max_portals': 5000,
            'max_jobs': manager.max_workers,
            'job_timeout': manager.timeout,
            'assistant': dict(llm.config()),
        }

    @app.post('/api/import')
    async def import_csv(
        file: UploadFile = File(...),
        min_portals: int = Query(3, ge=1, le=5000),
    ):
        raw = await file.read(csvimport.MAX_CSV_BYTES + 1)
        if len(raw) > csvimport.MAX_CSV_BYTES:
            raise HTTPException(413, '文件过大（最大 2 MB）')
        try:
            return csvimport.parse_portal_csv(
                raw, filename=file.filename or '', min_portals=min_portals)
        except ValueError as err:
            raise HTTPException(422, str(err))

    @app.post('/api/iitc/import')
    def iitc_import(payload: dict):
        """Store a portal upload collected by the IITC userscript."""
        try:
            record = iitc_store.add(payload)
        except IitcImportError as err:
            raise HTTPException(400, str(err))
        return {
            'ok': True,
            'id': record['id'],
            'count': record['count'],
            'rejected': record['rejected'],
            'created_at': record['created_at'],
            'portals_text': record['portals_text'],
        }

    @app.get('/api/iitc/import/latest')
    def iitc_import_latest(after: Optional[int] = Query(None, ge=0)):
        """Return the newest upload, or just ``{id}`` when it is not newer."""
        latest_id, latest = iitc_store.latest_snapshot()
        if latest is None:
            return {'id': latest_id, 'import': None}
        if after is not None and latest_id <= after:
            return {'id': latest_id}
        return {'id': latest_id, 'import': latest}

    @app.get('/api/iitc/import/{import_id}')
    def iitc_import_get(import_id: int):
        record = iitc_store.get(import_id)
        if record is None:
            raise HTTPException(404, 'IITC 导入不存在')
        return {'id': record['id'], 'import': record}

    @app.post('/api/assistant')
    def assistant(body: dict):
        """
        Turn a natural-language request into plan parameters.

        The model only proposes parameters; the user still supplies the
        portals. Requires MAXFIELD_LLM_* environment variables.
        """
        text = str(body.get('text') or '').strip()
        if not text:
            raise HTTPException(400, '请输入需求描述')
        if len(text) > 2000:
            raise HTTPException(400, '需求描述太长（上限 2000 字）')
        try:
            raw_params, explain = llm.extract_params(text)
        except llm.InvalidParams as err:
            raise HTTPException(400, str(err))
        except llm.LLMNotConfigured as err:
            raise HTTPException(503, str(err))
        except llm.LLMError as err:
            raise HTTPException(502, str(err))
        result = {
            'params': _assistant_params(raw_params),
            'explain': explain,
            'model': llm.config()['model'],
        }
        _log_assistant(text, result['params'], explain)
        return result

    @app.get('/api/assistant/config')
    def assistant_config():
        """Current assistant settings; the API key is never echoed back."""
        return {'ok': True, 'assistant': dict(llm.config())}

    @app.post('/api/assistant/config')
    def assistant_config_save(body: dict):
        """Save assistant settings from the gear dialog (server-side store)."""
        if not isinstance(body, dict):
            raise HTTPException(400, '请求格式错误')
        try:
            llm.save_settings(body)
        except llm.SettingsError as err:
            raise HTTPException(400, str(err))
        return {'ok': True, 'assistant': dict(llm.config())}

    @app.delete('/api/assistant/config')
    def assistant_config_clear():
        """Forget saved web settings (environment variables still apply)."""
        llm.clear_settings()
        return {'ok': True, 'assistant': dict(llm.config())}

    @app.post('/api/report-error')
    def report_error(body: dict, request: Request):
        """Save a diagnostic error report (portals, params, job artifacts)."""
        if not isinstance(body, dict):
            raise HTTPException(400, '请求格式错误')
        portals_text = body.get('portals_text') or ''
        if not isinstance(portals_text, str):
            raise HTTPException(400, 'portals_text 必须是字符串')
        if len(portals_text) > 2_000_000:
            raise HTTPException(413, 'portal 列表过大（上限 2 MB）')
        params = body.get('params')
        if params is not None and not isinstance(params, dict):
            raise HTTPException(400, 'params 必须是对象')
        client_key = request.client.host if request.client else 'unknown'
        if _report_rate_limited(client_key):
            raise HTTPException(429, '错误报告过于频繁，请稍后再试')
        now = datetime.datetime.now().astimezone()
        report_id = now.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
        jobs = manager.list(limit=20)
        job_id = str(body.get('job_id') or '').strip()
        if not job_id:
            failed = next((j for j in jobs if j.get('state') == 'failed'), None)
            job_id = failed['id'] if failed else (jobs[0]['id'] if jobs else '')
        job_block = None
        job = manager.get_job(job_id)
        if job is not None:
            artifacts = {}
            for name in ('request.json', 'status.json', 'worker_status.json'):
                path = job.dir / name
                if path.is_file():
                    try:
                        artifacts[name] = path.read_text(encoding='utf-8')
                    except (OSError, UnicodeDecodeError):
                        artifacts[name] = None
            plan = None
            plan_path = job.dir / 'plan.json'
            if plan_path.is_file():
                try:
                    size = plan_path.stat().st_size
                    if size <= 5 * 1024 * 1024:
                        plan = json.loads(plan_path.read_text(encoding='utf-8'))
                    else:
                        plan = {'omitted': True, 'size': size}
                except (OSError, ValueError):
                    plan = None
            job_block = {
                'id': job_id,
                'snapshot': manager.get(job_id, include_log=True),
                'request': artifacts.get('request.json'),
                'status': artifacts.get('status.json'),
                'worker_status': artifacts.get('worker_status.json'),
                'plan': plan,
                'files': manager.files(job_id) or [],
            }
        client = body.get('client')
        report = {
            'report_id': report_id,
            'created_at': now.isoformat(timespec='seconds'),
            'server': {
                'version': SERVER_VERSION,
                'maxfield': __version__,
                'python': platform.python_version(),
                'platform': platform.platform(),
            },
            'client': client if isinstance(client, dict) else {},
            'error': body.get('error'),
            'portals_text': portals_text,
            'params': params or {},
            'job_id': job_id,
            'job': job_block,
            'recent_jobs': jobs,
        }
        reports_dir = manager.data_dir / 'reports'
        reports_dir.mkdir(parents=True, exist_ok=True)
        path = reports_dir / (report_id + '.json')
        _write_json_atomic(str(path), report)
        _prune_reports(reports_dir)
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return {'ok': True, 'report_id': report_id,
                'file': 'data/reports/' + path.name, 'bytes': size}

    @app.post('/api/plan')
    def create_plan(body: dict):
        request = _validate_request(body)
        try:
            job = manager.create(request)
        except RuntimeError as err:
            raise HTTPException(429, str(err))
        return {'job_id': job['id'], 'job': job}

    @app.get('/api/jobs')
    def list_jobs(limit: int = Query(50, ge=1, le=500)):
        return {'jobs': manager.list(limit=limit)}

    @app.get('/api/jobs/{job_id}')
    def get_job(job_id: str, log: Optional[str] = Query(None, alias='log')):
        include_log = str(log).lower() in ('1', 'true', 'yes')
        job = manager.get(job_id, include_log=include_log)
        if job is None:
            raise HTTPException(404, '任务不存在')
        return job

    @app.get('/api/jobs/{job_id}/request')
    def get_job_request(job_id: str):
        payload = manager.request_payload(job_id)
        if payload is None:
            raise HTTPException(404, '任务不存在')
        return payload

    @app.post('/api/jobs/{job_id}/cancel')
    def cancel_job(job_id: str):
        snapshot = manager.cancel(job_id)
        if snapshot is None:
            raise HTTPException(404, '任务不存在')
        return snapshot

    @app.delete('/api/jobs/{job_id}')
    def delete_job(job_id: str):
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(404, '任务不存在')
        if job['state'] in ('queued', 'running'):
            raise HTTPException(409, '任务仍在运行，请先取消')
        deleted = manager.delete(job_id)
        return {'deleted': bool(deleted)}

    @app.get('/api/jobs/{job_id}/result')
    def get_result(job_id: str):
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(404, '任务不存在')
        result = manager.result(job_id)
        if result is None:
            return JSONResponse(
                status_code=404,
                content={'error': 'not_ready', 'state': job['state']})
        return result

    @app.get('/api/jobs/{job_id}/files')
    def get_files(job_id: str):
        job = manager.get(job_id)
        if job is None:
            raise HTTPException(404, '任务不存在')
        files = manager.files(job_id)
        if files is None:
            raise HTTPException(404, '任务不存在')
        return {'files': files}

    @app.get('/api/jobs/{job_id}/files/{relpath:path}')
    def get_file(job_id: str, relpath: str):
        path = manager.file_path(job_id, relpath)
        if path is None:
            raise HTTPException(404, '文件不存在')
        media_type, _ = mimetypes.guess_type(str(path))
        return FileResponse(str(path),
                            media_type=media_type or
                            'application/octet-stream')

    @app.get('/')
    def index():
        index_path = static_dir / 'index.html'
        if not index_path.exists():
            raise HTTPException(500, '前端资源文件不存在')
        return FileResponse(str(index_path), media_type='text/html')

    if static_dir.is_dir():
        app.mount('/static', StaticFiles(directory=str(static_dir)),
                  name='static')

    return app


app = create_app()
