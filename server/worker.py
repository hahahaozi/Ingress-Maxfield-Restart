#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - worker.py

Subprocess entry point: run plan jobs in isolation.

Usage::

    python -m server.worker <job-directory>
    python -m server.worker --serve

The job directory must contain ``request.json`` with the keys used by
:func:`server.planbuild.run`.  Progress is reported on stdout as
``@@P <fraction> <message>`` lines; the final result is written to
``plan.json`` and the worker's own outcome to ``worker_status.json``.

``worker_status.json`` is deliberately a *separate* file from
``status.json``: the job manager owns ``status.json`` and rewrites it on
every progress update, so using the same name would race (the manager's
last progress write would clobber the worker's final status and the job
would be reported as failed).

``--serve`` starts a long-lived worker: it reads job directories from
stdin (one per line), reuses a warm :class:`server.iterpool.IterPool`
across jobs (so imports, spawned processes and the picked Plan are not
recreated for every job), and prints ``@@DONE`` after each job.  The job
manager uses this mode to keep worker processes warm between jobs.
"""

import json
import os
import sys
import threading
import time
import traceback


_OUT_LOCK = threading.Lock()


def _emit(line):
    """Write one protocol line (thread-safe: heartbeat vs progress)."""
    with _OUT_LOCK:
        sys.stdout.write(line + '\n')
        sys.stdout.flush()


def _write_json_atomic(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fout:
        json.dump(data, fout, ensure_ascii=False)
    os.replace(tmp, path)


def run_job(jobdir, pool=None):
    """Run one job directory; returns True on success."""
    request_path = os.path.join(jobdir, 'request.json')
    with open(request_path, 'r', encoding='utf-8-sig') as fin:
        request = json.load(fin)
    #
    # Imported here so a bad import fails inside the job (status.json is
    # still written) instead of breaking the server.
    #
    from . import planbuild

    def progress(frac, msg):
        try:
            frac = max(0.0, min(1.0, float(frac)))
        except (TypeError, ValueError):
            frac = 0.0
        _emit('@@P {0:.4f} {1}'.format(frac, msg))

    stop_heartbeat = threading.Event()

    def _heartbeat():
        # Large plans can spend minutes inside one solver call without
        # emitting progress; a periodic heartbeat keeps the job visibly
        # alive and records activity for the manager/UI.
        while not stop_heartbeat.wait(3.0):
            _emit('@@H {0:.3f}'.format(time.time()))

    beat_thread = threading.Thread(
        target=_heartbeat, name='maxfield-heartbeat', daemon=True)
    beat_thread.start()

    status = {'ok': False, 'error': 'unknown error'}
    try:
        result = planbuild.run_multi(
            request['portals'],
            request.get('params', {}),
            progress=progress,
            outdir=jobdir,
            started_at=request.get('started_at'),
            pool=pool)
        _write_json_atomic(os.path.join(jobdir, 'plan.json'), result)
        status = {
            'ok': True,
            'stats': result['stats'],
            'warnings': result['warnings'],
        }
        progress(1.0, 'done')
    except Exception as err:  # noqa: BLE001 - report everything
        traceback.print_exc()
        status = {
            'ok': False,
            'error': str(err),
            'traceback': traceback.format_exc()[-6000:],
            'warnings': [],
        }
    finally:
        stop_heartbeat.set()
        beat_thread.join(timeout=1.0)
    _write_json_atomic(os.path.join(jobdir, 'worker_status.json'), status)
    return bool(status['ok'])


def _serve(argv):
    """Long-lived worker: read job dirs from stdin, reuse one pool."""
    pool = None
    try:
        from .iterpool import IterPool
        size = int(os.environ.get('MAXFIELD_POOL_SIZE') or
                   os.cpu_count() or 1)
        pool = IterPool(size).start()
        print('@@READY {0}'.format(pool.size), flush=True)
    except Exception:  # noqa: BLE001 - fall back to per-job mp.Pool
        traceback.print_exc()
        pool = None
        print('@@READY 0', flush=True)
    for line in sys.stdin:
        jobdir = line.strip()
        if not jobdir:
            continue
        try:
            run_job(os.path.abspath(jobdir), pool=pool)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        print('@@DONE', flush=True)
    if pool is not None:
        pool.close()
    return 0


def main(argv=None):
    argv = argv or sys.argv[1:]
    if argv and argv[0] == '--serve':
        return _serve(argv[1:])
    if len(argv) != 1:
        print("usage: python -m server.worker <job-directory>",
              file=sys.stderr)
        return 2
    jobdir = os.path.abspath(argv[0])
    ok = run_job(jobdir, pool=None)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
