#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - jobs.py

Tiny file-backed job manager.  Each plan request runs in its own
subprocess (``python -m server.worker``) so a crash, a timeout or a
memory blow-up cannot take the web server down, and so the heavy
numerical work never runs inside the event loop.
"""

import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_JOB_ID_RE = re.compile(r'^[0-9a-z-]{6,40}$')
_SCRATCH_FILES = {'request.json', 'status.json', 'worker_status.json',
                  'plan.json', 'log.txt'}
_JOB_ID_ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789'


def _now():
    return datetime.datetime.now().astimezone().isoformat(
        timespec='seconds')


def _new_job_id():
    """Short task id: ``mmddhhmm-xxxx`` (xxxx=letters+digits)."""
    stamp = time.strftime('%m%d%H%M')
    while True:
        tail = ''.join(secrets.choice(_JOB_ID_ALPHABET) for _ in range(4))
        if any(c.isalpha() for c in tail) and any(c.isdigit() for c in tail):
            return '{0}-{1}'.format(stamp, tail)


def _write_json_atomic(path, data, retries=12):
    """Best-effort atomic JSON write.

    On Windows a concurrent reader of ``status.json`` (every GET of a job
    opens exactly that file) can make ``os.replace`` fail with a sharing
    violation.  Retry briefly instead of losing the status update, and
    fall back to a direct write so a busy reader can never leave a job
    stuck in ``running`` forever.
    """
    tmp = str(path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fout:
        json.dump(data, fout, ensure_ascii=False)
    last_error = None
    for attempt in range(retries):
        try:
            os.replace(tmp, path)
            return
        except OSError as err:  # sharing violation on Windows
            last_error = err
            time.sleep(0.01 * (attempt + 1))
    try:
        with open(path, 'w', encoding='utf-8') as fout:
            json.dump(data, fout, ensure_ascii=False)
        os.remove(tmp)
    except OSError:
        raise last_error


class Job:
    """In-memory view of one job; persisted as ``status.json``."""

    def __init__(self, job_id, jobdir, request):
        self.id = job_id
        self.dir = Path(jobdir)
        self.request = request
        self.state = 'queued'
        self.progress = 0.0
        self.message = 'queued'
        self.stats = None
        self.warnings = []
        self.error = None
        self.traceback = None
        self.created_at = _now()
        self.started_at = None
        self.finished_at = None
        self.log = deque(maxlen=400)
        self.proc = None
        self.cancel_requested = False
        self.kill_reason = None
        self.heartbeat_at = None
        self.timeout = 0.0
        self.lock = threading.Lock()

    def snapshot(self, include_log=False):
        data = {
            'id': self.id,
            'state': self.state,
            'progress': round(float(self.progress), 4),
            'message': self.message,
            'created_at': self.created_at,
            'started_at': self.started_at,
            'finished_at': self.finished_at,
            'params': self.request.get('params', {}),
            'num_portals': self.request.get('num_portals'),
            'stats': self.stats,
            'warnings': list(self.warnings),
            'error': self.error,
            'heartbeat_at': self.heartbeat_at,
            'timeout': self.timeout,
        }
        if include_log:
            data['log'] = list(self.log)
        return data


class _WorkerDaemon:
    """One long-lived ``python -m server.worker --serve`` process.

    Jobs are submitted by writing the job directory to its stdin; the
    worker reuses its warm iteration pool between jobs.
    """

    def __init__(self, proc):
        self.proc = proc

    def submit(self, jobdir):
        self.proc.stdin.write(str(jobdir) + '\n')
        self.proc.stdin.flush()

    def alive(self):
        return self.proc.poll() is None

    def kill(self):
        proc = self.proc
        try:
            if os.name == 'nt':
                subprocess.run(
                    ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, check=False)
            else:
                proc.kill()
        except Exception:  # noqa: BLE001
            pass


class JobManager:
    def __init__(self, project_root, data_dir=None,
                 max_workers=None, timeout=None):
        self.project_root = Path(project_root).resolve()
        self.data_dir = Path(data_dir or os.environ.get(
            'MAXFIELD_DATA', str(self.project_root / 'data')))
        self.jobs_dir = self.data_dir / 'jobs'
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.max_workers = int(
            max_workers or os.environ.get('MAXFIELD_MAX_JOBS', '1'))
        # 默认不限制单任务时长（0 = 关闭）；需要上限时设
        # MAXFIELD_JOB_TIMEOUT 为正数秒数。显式传 timeout=0 也视为关闭，
        # 不会被环境变量覆盖。
        raw = (timeout if timeout is not None
               else os.environ.get('MAXFIELD_JOB_TIMEOUT', '0'))
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 0.0
        self.timeout = value if value > 0 else 0.0
        self.python = sys.executable
        self.daemons = []
        self._daemon_lock = threading.Lock()
        self.jobs = {}
        self.executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix='maxfield-job')
        self._lock = threading.Lock()
        self._load_existing()

    # ------------------------------------------------------------------
    # persistence helpers
    # ------------------------------------------------------------------
    def _job_dir(self, job_id):
        return self.jobs_dir / job_id

    def _load_existing(self):
        for jobdir in sorted(self.jobs_dir.iterdir()):
            if not jobdir.is_dir() or not _JOB_ID_RE.match(jobdir.name):
                continue
            status_path = jobdir / 'status.json'
            request_path = jobdir / 'request.json'
            if not status_path.exists() or not request_path.exists():
                continue
            try:
                with open(status_path, 'r', encoding='utf-8') as fin:
                    status = json.load(fin)
                with open(request_path, 'r', encoding='utf-8') as fin:
                    request = json.load(fin)
            except (OSError, ValueError):
                continue
            job = Job(jobdir.name, jobdir, request)
            if jobdir.joinpath('plan.json').exists():
                job.state = 'done'
                job.progress = 1.0
            else:
                # A job that was running when the server stopped can
                # never finish; mark it failed instead of hanging.
                job.state = 'failed'
                job.error = 'server restarted while this job was running'
            job.message = status.get('message', job.state)
            job.stats = status.get('stats')
            job.warnings = status.get('warnings') or []
            job.created_at = status.get('created_at', job.created_at)
            job.finished_at = status.get('finished_at')
            job.heartbeat_at = status.get('heartbeat_at')
            job.timeout = float(status.get('timeout') or 0.0)
            # 重启后恢复日志（deque 是内存态，log.txt 才是持久化副本）
            log_path = jobdir / 'log.txt'
            if log_path.exists():
                try:
                    with open(log_path, 'r', encoding='utf-8',
                              errors='replace') as fin:
                        for line in fin:
                            job.log.append(line.rstrip('\n'))
                except OSError:
                    pass
            self.jobs[job.id] = job

    def _persist(self, job):
        with job.lock:
            snapshot = job.snapshot()
        _write_json_atomic(job.dir / 'status.json', snapshot)

    def _update(self, job, **fields):
        with job.lock:
            for key, value in fields.items():
                setattr(job, key, value)
            snapshot = job.snapshot()
        try:
            _write_json_atomic(job.dir / 'status.json', snapshot)
        except OSError:
            # A status write must never kill the driver thread; the next
            # progress line (or the final state) persists the job again.
            pass

    def _append_log(self, job, line):
        job.log.append(line)
        try:
            with open(job.dir / 'log.txt', 'a', encoding='utf-8') as fout:
                fout.write(line + '\n')
        except OSError:
            pass

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def create(self, request):
        with self._lock:
            pending = [job for job in self.jobs.values()
                       if job.state in ('queued', 'running')]
            if len(pending) >= max(4, self.max_workers * 2):
                raise RuntimeError(
                    'too many queued jobs; please wait for the current '
                    'ones to finish')
            job_id = _new_job_id()
            jobdir = self._job_dir(job_id)
            while job_id in self.jobs or jobdir.exists():
                job_id = _new_job_id()
                jobdir = self._job_dir(job_id)
            jobdir.mkdir(parents=True)
            _write_json_atomic(jobdir / 'request.json', request)
            job = Job(job_id, jobdir, request)
            job_params = request.get('params') or {}
            job.timeout = 0.0 if job_params.get('no_time_limit') else self.timeout
            self.jobs[job_id] = job
        self._persist(job)
        self.executor.submit(self._run, job)
        return job.snapshot()

    def _run(self, job):
        """Driver wrapper: a crash here must end the job, not wedge it."""
        try:
            self._run_inner(job)
        except Exception as err:  # noqa: BLE001 - last line of defence
            self._update(job, state='failed', finished_at=_now(),
                         error='worker driver crashed: {0}'.format(err),
                         traceback=traceback.format_exc(),
                         message='failed')

    # ------------------------------------------------------------------
    # warm worker daemons (goals "persistent worker pool")
    # ------------------------------------------------------------------
    def _start_daemon(self):
        env = os.environ.copy()
        env['PYTHONUTF8'] = '1'
        env['PYTHONUNBUFFERED'] = '1'
        proc = subprocess.Popen(
            [self.python, '-m', 'server.worker', '--serve'],
            cwd=str(self.project_root),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding='utf-8',
            errors='replace', bufsize=1, env=env,
            start_new_session=(os.name != 'nt'),
            creationflags=(subprocess.CREATE_NO_WINDOW
                           if os.name == 'nt' else 0))
        daemon = _WorkerDaemon(proc)
        deadline = time.time() + 90.0
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            if line.startswith('@@READY'):
                return daemon
        daemon.kill()
        return None

    def _acquire_daemon(self):
        with self._daemon_lock:
            while self.daemons:
                daemon = self.daemons.pop()
                if daemon.alive():
                    return daemon
                daemon.kill()
        try:
            return self._start_daemon()
        except OSError:
            return None

    def _release_daemon(self, daemon):
        if daemon is None or not daemon.alive():
            return
        with self._daemon_lock:
            self.daemons.append(daemon)

    def prestart(self, count=1):
        """Warm worker daemons in the background (best effort)."""
        def _warm():
            try:
                for _ in range(count):
                    daemon = self._start_daemon()
                    self._release_daemon(daemon)
            except Exception:  # noqa: BLE001 - warming is optional
                pass

        threading.Thread(target=_warm, daemon=True,
                         name='maxfield-warm').start()

    def close(self):
        """Stop warm daemons (called on application shutdown/tests)."""
        with self._daemon_lock:
            daemons, self.daemons = self.daemons, []
        for daemon in daemons:
            daemon.kill()
        try:
            self.executor.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            pass

    def _run_inner(self, job):
        self._update(job, state='running', started_at=_now(),
                     message='starting worker', progress=0.01)
        daemon = self._acquire_daemon()
        if daemon is None:
            return self._run_spawn_job(job)
        job.proc = daemon.proc
        try:
            daemon.submit(job.dir)
        except OSError as err:
            daemon.kill()
            self._update(job, state='failed', finished_at=_now(),
                         error='could not reach worker pool: {0}'.
                         format(err), message='failed')
            return
        timeout_timer = None
        if job.timeout > 0:
            timeout_timer = threading.Timer(
                job.timeout, self._kill, args=(job, 'timeout'))
            timeout_timer.daemon = True
            timeout_timer.start()
        finished = False
        try:
            while True:
                line = daemon.proc.stdout.readline()
                if not line:
                    break
                line = line.rstrip()
                if not line:
                    continue
                if line.startswith('@@P '):
                    parts = line[4:].split(' ', 1)
                    try:
                        frac = float(parts[0])
                    except ValueError:
                        frac = job.progress
                    msg = parts[1] if len(parts) > 1 else ''
                    self._update(job, progress=frac, message=msg,
                                 heartbeat_at=time.time())
                elif line.startswith('@@H '):
                    try:
                        beat = float(line[4:].strip())
                    except ValueError:
                        beat = time.time()
                    self._update(job, heartbeat_at=beat)
                elif line == '@@DONE':
                    finished = True
                    break
                else:
                    self._append_log(job, line)
        finally:
            if timeout_timer is not None:
                timeout_timer.cancel()
        if finished and job.kill_reason is None and \
                not job.cancel_requested:
            self._release_daemon(daemon)
        else:
            daemon.kill()
        if job.cancel_requested:
            self._update(job, state='canceled', finished_at=_now(),
                         error='canceled by user', message='canceled')
            return
        if job.kill_reason == 'timeout':
            self._update(job, state='failed', finished_at=_now(),
                         error='job exceeded the time limit ({0:.0f} s)'.
                         format(job.timeout), message='timeout')
            return
        if not finished:
            self._update(job, state='failed', finished_at=_now(),
                         error='worker exited unexpectedly (pool crashed?)',
                         message='failed')
            return
        status = None
        status_path = job.dir / 'worker_status.json'
        if status_path.exists():
            try:
                with open(status_path, 'r', encoding='utf-8') as fin:
                    status = json.load(fin)
            except (OSError, ValueError):
                status = None
        if status is None:
            self._update(job, state='failed', finished_at=_now(),
                         error='worker wrote no status', message='failed')
            return
        if status.get('ok'):
            self._update(job, state='done', finished_at=_now(),
                         progress=1.0, message='done',
                         stats=status.get('stats'),
                         warnings=status.get('warnings') or [])
        else:
            self._update(job, state='failed', finished_at=_now(),
                         error=status.get('error') or 'unknown error',
                         traceback=status.get('traceback'),
                         message='failed')

    def _run_spawn_job(self, job):
        """Fallback: one isolated worker subprocess for this job."""
        self._update(job, state='running', started_at=_now(),
                     message='starting worker', progress=0.01)
        env = os.environ.copy()
        env['PYTHONUTF8'] = '1'
        env['PYTHONUNBUFFERED'] = '1'
        cmd = [self.python, '-m', 'server.worker', str(job.dir)]
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(self.project_root),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding='utf-8', errors='replace',
                bufsize=1, env=env,
                start_new_session=(os.name != 'nt'),
                creationflags=(subprocess.CREATE_NO_WINDOW
                               if os.name == 'nt' else 0))
        except OSError as err:
            self._update(job, state='failed', finished_at=_now(),
                         error='could not start worker: {0}'.format(err))
            return
        job.proc = proc
        timeout_timer = None
        if job.timeout > 0:
            timeout_timer = threading.Timer(
                job.timeout, self._kill, args=(job, 'timeout'))
            timeout_timer.daemon = True
            timeout_timer.start()
        try:
            for line in proc.stdout:
                line = line.rstrip()
                if not line:
                    continue
                if line.startswith('@@P '):
                    parts = line[4:].split(' ', 1)
                    try:
                        frac = float(parts[0])
                    except ValueError:
                        frac = job.progress
                    msg = parts[1] if len(parts) > 1 else ''
                    self._update(job, progress=frac, message=msg,
                                 heartbeat_at=time.time())
                elif line.startswith('@@H '):
                    try:
                        beat = float(line[4:].strip())
                    except ValueError:
                        beat = time.time()
                    self._update(job, heartbeat_at=beat)
                else:
                    self._append_log(job, line)
        finally:
            proc.stdout.close()
            if timeout_timer is not None:
                timeout_timer.cancel()
            returncode = proc.wait()
        if job.cancel_requested:
            self._update(job, state='canceled', finished_at=_now(),
                         error='canceled by user',
                         message='canceled')
            return
        if job.kill_reason == 'timeout':
            self._update(job, state='failed', finished_at=_now(),
                         error='job exceeded the time limit ({0:.0f} s)'.
                         format(job.timeout),
                         message='timeout')
            return
        status = None
        status_path = job.dir / 'worker_status.json'
        if status_path.exists():
            try:
                with open(status_path, 'r', encoding='utf-8') as fin:
                    status = json.load(fin)
            except (OSError, ValueError):
                status = None
        if status is None:
            self._update(
                job, state='failed', finished_at=_now(),
                error='worker exited with code {0} and wrote no status'.
                format(returncode),
                message='failed')
            return
        if status.get('ok'):
            self._update(job, state='done', finished_at=_now(),
                         progress=1.0, message='done',
                         stats=status.get('stats'),
                         warnings=status.get('warnings') or [])
        else:
            self._update(job, state='failed', finished_at=_now(),
                         error=status.get('error') or 'unknown error',
                         traceback=status.get('traceback'),
                         message='failed')

    def _kill(self, job, reason):
        with job.lock:
            job.kill_reason = job.kill_reason or reason
        proc = job.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            if os.name == 'nt':
                subprocess.run(
                    ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, check=False)
            else:
                os.killpg(os.getpgid(proc.pid), 15)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:
                pass

    def cancel(self, job_id):
        job = self.get_job(job_id)
        if job is None:
            return None
        if job.state in ('queued', 'running'):
            job.cancel_requested = True
            self._kill(job, 'canceled')
        return job.snapshot()

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def get_job(self, job_id):
        if not _JOB_ID_RE.match(job_id or ''):
            return None
        return self.jobs.get(job_id)

    def get(self, job_id, include_log=False):
        job = self.get_job(job_id)
        if job is None:
            return None
        return job.snapshot(include_log=include_log)

    def request_payload(self, job_id):
        """Return the submitted request (portals text + params) for reuse."""
        job = self.get_job(job_id)
        if job is None:
            return None
        req = job.request or {}
        return {
            'job_id': job_id,
            'portals': req.get('portals', ''),
            'params': req.get('params') or {},
            'num_portals': req.get('num_portals'),
            'started_at': req.get('started_at'),
        }

    def list(self, limit=50):
        jobs = sorted(self.jobs.values(),
                      key=lambda job: job.created_at, reverse=True)
        return [job.snapshot() for job in jobs[:limit]]

    def result(self, job_id):
        job = self.get_job(job_id)
        if job is None:
            return None
        path = job.dir / 'plan.json'
        if not path.exists():
            return None
        try:
            with open(path, 'r', encoding='utf-8') as fin:
                return json.load(fin)
        except (OSError, ValueError):
            return None

    def result_path(self, job_id):
        job = self.get_job(job_id)
        if job is None:
            return None
        path = job.dir / 'plan.json'
        return path if path.exists() else None

    def files(self, job_id):
        job = self.get_job(job_id)
        if job is None:
            return None
        root = job.dir.resolve()
        files = []
        for path in sorted(root.rglob('*')):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if rel in _SCRATCH_FILES or rel.endswith('.tmp'):
                continue
            if rel == 'frames' or rel.startswith('frames/'):
                pass
            if len(files) >= 300:
                break
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            files.append({'name': rel, 'size': size,
                          'url': '/api/jobs/{0}/files/{1}'.format(
                              job.id, rel)})
        return files

    def file_path(self, job_id, relpath):
        job = self.get_job(job_id)
        if job is None:
            return None
        root = job.dir.resolve()
        try:
            path = (root / relpath).resolve()
        except (OSError, ValueError):
            return None
        if not str(path).startswith(str(root) + os.sep):
            return None
        if not path.is_file():
            return None
        return path

    def delete(self, job_id):
        job = self.get_job(job_id)
        if job is None:
            return False
        if job.state in ('queued', 'running'):
            self.cancel(job_id)
            return False
        with self._lock:
            self.jobs.pop(job_id, None)
        shutil.rmtree(job.dir, ignore_errors=True)
        return True


def sweep_orphan_workers():
    """Windows：清理“上次服务被强杀”后残留的 worker 进程树。

    只看「这个进程是不是当前 serve.py 的后代」：当前 serve.py 的整棵
    进程树（daemon、daemon 派生的 job 进程、IterPool 的 spawn 子进程）
    全部保留；其余带 server.worker 的进程（父进程已死/不属于本服务）
    视为残留，按树杀掉。
    """
    if os.name != 'nt':
        return 0
    if os.environ.get('MAXFIELD_SWEEP_ORPHANS', '1') in ('0', 'false', 'False'):
        return 0
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Select-Object ProcessId,ParentProcessId,CommandLine | "
          "ConvertTo-Json -Compress")
    try:
        out = subprocess.run(['powershell', '-NoProfile', '-Command', ps],
                             capture_output=True, text=True, timeout=30).stdout
        procs = json.loads(out or '[]')
    except Exception:
        return 0
    if isinstance(procs, dict):
        procs = [procs]
    by_pid = {}
    parent_of = {}
    for item in procs:
        try:
            pid = int(item.get('ProcessId'))
            ppid = int(item.get('ParentProcessId') or 0)
        except (TypeError, ValueError):
            continue
        by_pid[pid] = item
        parent_of[pid] = ppid

    def ancestors(pid):
        seen = set()
        while pid and pid not in seen:
            seen.add(pid)
            pid = parent_of.get(pid, 0)
        return seen

    keep = set()
    victims = []
    for pid, item in by_pid.items():
        cmd = item.get('CommandLine') or ''
        if 'server.worker' not in cmd:
            continue
        reach = ancestors(pid)
        root_serve = any(
            'serve.py' in (by_pid.get(a, {}).get('CommandLine') or '')
            for a in reach if a in by_pid)
        if root_serve:
            keep.add(pid)
        else:
            victims.append(pid)
    killed = 0
    for pid in victims:
        if pid in keep:
            continue
        try:
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'],
                           capture_output=True, timeout=20)
            killed += 1
        except Exception:
            pass
    return killed
