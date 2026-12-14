"""常驻的多进程迭代池（目标 10）。

为什么不用 mp.Pool：maxfield 原来的并行实现在每个迭代任务里都
把整个 Plan（图、距离矩阵、数组）pickle 一次，序列化开销吞掉了
并行收益；而且每次 optimize 都重新建池，Windows 上派生子进程
本身也要几秒。

这里的池有两个特点：
- worker 进程常驻，每个 batch 只把 Plan 发给每个 worker 一次，
  之后只传迭代序号，结果按到达顺序返回；
- 可以跨任务复用（worker.py --serve 守护模式里创建一次）。
"""

import multiprocessing as mp
import os
import queue
import time


def _iter_worker(task_q, result_q):
    """worker 进程：收一个 Plan，之后按序号产出 field 方案。"""
    from .maxfield.generator import Generator

    current = None
    token = None
    while True:
        msg = task_q.get()
        if msg is None:
            return
        kind = msg[0]
        if kind == 'plan':
            token, current = msg[1], msg[2]
        elif kind == 'iter':
            run_token, index = msg[1], msg[2]
            if run_token != token or current is None:
                continue
            try:
                fields = Generator(current).generate(index)
            except Exception as err:  # noqa: BLE001 - report, do not die
                result_q.put((run_token, index, None,
                              '{0}: {1}'.format(type(err).__name__, err)))
            else:
                result_q.put((run_token, index, fields, None))


class IterPool:
    """小而够用的常驻进程池（spawn 上下文，Windows 安全）。"""

    def __init__(self, size=None):
        self.size = int(size or os.cpu_count() or 1)
        self._ctx = mp.get_context('spawn')
        self._task_qs = []
        self._result_q = None
        self._procs = []

    # ------------------------------------------------------------------
    def start(self):
        if self._procs:
            return self
        self._result_q = self._ctx.Queue()
        for _ in range(self.size):
            task_q = self._ctx.Queue()
            proc = self._ctx.Process(
                target=_iter_worker,
                args=(task_q, self._result_q),
                daemon=True)
            proc.start()
            self._task_qs.append(task_q)
            self._procs.append(proc)
        return self

    @property
    def alive(self):
        return bool(self._procs) and all(p.is_alive() for p in self._procs)

    def _spawn_worker(self, idx):
        task_q = self._ctx.Queue()
        proc = self._ctx.Process(
            target=_iter_worker,
            args=(task_q, self._result_q),
            daemon=True)
        proc.start()
        self._task_qs[idx] = task_q
        self._procs[idx] = proc
        return proc

    def run_batch(self, plan, total, report=None, limit=None,
                  tag=None, timeout=3600.0, max_respawns=3):
        """把 total 个迭代任务分发到池里，返回 field 列表（按到达顺序）。

        worker 意外退出（被杀、崩溃）时会自动重启该 worker 并把它
        未完成的迭代号补发过去，而不是让整个任务失败。
        """
        if not self._procs:
            self.start()
        workers = self.size if not limit else max(1, min(limit, self.size))
        workers = min(workers, len(self._procs))
        tag = tag or 'run-{0}'.format(int(time.time() * 1000))
        for i in range(workers):
            if not self._procs[i].is_alive():
                self._spawn_worker(i)
            self._task_qs[i].put(('plan', tag, plan))
        for index in range(total):
            self._task_qs[index % workers].put(('iter', tag, index))

        results = []
        received = set()
        pending = [set() for _ in range(workers)]
        for index in range(total):
            pending[index % workers].add(index)
        errors = []
        respawns = [0] * workers
        deadline = time.time() + max(5.0, float(timeout))
        while len(received) < total:
            if time.time() > deadline:
                raise RuntimeError('iteration pool timed out')
            for w in range(workers):
                if self._procs[w].is_alive():
                    continue
                if respawns[w] >= max_respawns:
                    raise RuntimeError(
                        'iteration pool worker died {0} times'.format(
                            respawns[w]))
                respawns[w] += 1
                self._spawn_worker(w)
                self._task_qs[w].put(('plan', tag, plan))
                for idx in sorted(pending[w]):
                    if idx not in received:
                        self._task_qs[w].put(('iter', tag, idx))
            try:
                run_tag, index, fields, err = self._result_q.get(
                    timeout=0.5)
            except queue.Empty:
                continue
            if run_tag != tag or index in received:
                # 其它 batch 的迟到结果 / 重启后的重复结果
                continue
            received.add(index)
            pending[index % workers].discard(index)
            if err:
                errors.append(err)
                continue
            results.append(fields)
            if report is not None:
                report(len(received) / float(total),
                       'generating fields ~{0}/{1}'
                       .format(len(received), total))
        if errors:
            raise RuntimeError('iteration failed: {0}'.format(errors[0]))
        return results

    def close(self):
        for task_q in self._task_qs:
            try:
                task_q.put(None)
            except Exception:  # noqa: BLE001
                pass
        for proc in self._procs:
            try:
                proc.join(timeout=2.0)
                if proc.is_alive():
                    proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        self._task_qs = []
        self._procs = []
