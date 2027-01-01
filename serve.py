#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - serve.py

Entry point::

    python serve.py            # http://0.0.0.0:8000
    PORT=8080 python serve.py

Environment variables
---------------------
HOST                    bind address (default ``0.0.0.0``)
PORT                    bind port (default ``8000``)
MAXFIELD_DATA           data directory for jobs (default ``./data``)
MAXFIELD_MAX_JOBS       plan jobs running at the same time (default ``1``)
MAXFIELD_JOB_TIMEOUT    per-job timeout in seconds (default ``0`` = no limit)
"""

import os

import uvicorn


def main():
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', '8000'))
    log_level = os.environ.get('LOG_LEVEL', 'info')
    # workers 必须保持 1：create_app() 会创建单例 JobManager（写共享
    # data/ 目录）并派生长驻 worker 子进程；uvicorn 多进程会各自创建一套
    # JobManager + worker 池，在同一份 data/jobs 上互相竞争写坏状态。
    # 并发请求已由 FastAPI 的线程池（sync 端点）承担，无需多 worker。
    uvicorn.run('server.app:app', host=host, port=port,
                log_level=log_level, workers=1)


if __name__ == '__main__':
    main()
