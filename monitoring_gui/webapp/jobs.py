"""Shared state of the web server: an in-memory LRU memo and background jobs with progress.

Everybody who opens the page sees the same results: a computation (e.g. the Summary of a
period) runs once, as a job keyed on its inputs; whoever asks for the same key gets the same
job, its progress while it runs and its result afterwards. Jobs run one at a time on their own
thread (they read files and may fill the cache: one is enough load), and can be stopped.
"""
from __future__ import annotations

import collections
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor


class Memo:
    """Thread-safe LRU cache of computed values. Concurrent requests for the same key wait for one
    computation. None results are not kept (e.g. a cache entry not written yet by the daemon)."""

    def __init__(self, maxsize: int):
        self.maxsize = maxsize
        self._d: collections.OrderedDict = collections.OrderedDict()
        self._lock = threading.Lock()
        self._key_locks: dict = {}

    def _hit(self, key):
        if key in self._d:
            self._d.move_to_end(key)
            return True, self._d[key]
        return False, None

    def get(self, key, make):
        with self._lock:
            ok, v = self._hit(key)
            if ok:
                return v
            kl = self._key_locks.setdefault(key, threading.Lock())
        with kl:
            with self._lock:
                ok, v = self._hit(key)
                if ok:
                    return v
            try:
                v = make()                  # an exception goes to the caller and nothing is kept
            except BaseException:
                with self._lock:
                    self._key_locks.pop(key, None)
                raise
            with self._lock:
                if v is not None:
                    self._d[key] = v
                    while len(self._d) > self.maxsize:
                        self._d.popitem(last=False)
                self._key_locks.pop(key, None)
            return v

    def clear(self):
        with self._lock:
            self._d.clear()


class Cancelled(BaseException):
    """Raised by Job.progress once the job was stopped. A BaseException, like KeyboardInterrupt:
    the `except Exception` that keep a long loop going on a bad tone do not swallow it."""


class Job:
    def __init__(self, key, title: str, to_json=None):
        self.id = uuid.uuid4().hex[:12]
        self.key = key
        self.title = title
        self.to_json = to_json          # result (python objects) -> what the page gets (JSON-ready)
        self.json_result = None
        self.state = "queued"           # queued | running | done | error | cancelled
        self.done = 0
        self.total = 0
        self.msg = ""
        self.result = None
        self.error = ""
        self.created = time.time()
        self.finished = None
        self._cancel = threading.Event()

    def progress(self, done: int | None = None, total: int | None = None, msg: str | None = None):
        """Called by the computation; raises Cancelled once stop() was asked."""
        if self._cancel.is_set():
            raise Cancelled()
        if done is not None:
            self.done = done
        if total is not None:
            self.total = total
        if msg is not None:
            self.msg = msg

    def stop(self):
        self._cancel.set()
        if self.state == "queued":
            self.state = "cancelled"
            self.finished = time.time()

    def status(self) -> dict:
        out = {"id": self.id, "title": self.title, "state": self.state, "done": self.done, "total": self.total,
               "msg": self.msg, "error": self.error,
               "elapsed": (self.finished or time.time()) - self.created}
        if self.state == "done":
            out["result"] = self.json_result
        return out


class JobQueue:
    """Jobs keyed on their inputs; one worker thread. Finished jobs are kept (last `keep`) so that the
    same request returns the stored result; a failed or stopped job is redone when asked again."""

    def __init__(self, keep: int = 20, workers: int = 1):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="job")
        self._jobs: collections.OrderedDict = collections.OrderedDict()   # key -> Job
        self._lock = threading.Lock()
        self.keep = keep

    def get(self, key) -> Job | None:
        with self._lock:
            return self._jobs.get(key)

    def by_id(self, job_id: str) -> Job | None:
        with self._lock:
            return next((j for j in self._jobs.values() if j.id == job_id), None)

    def submit(self, key, title: str, fn, to_json=None) -> Job:
        """fn(job) -> result; to_json(result) -> what the page gets (default: the result itself).
        Returns the existing job for `key` unless it failed or was stopped."""
        with self._lock:
            job = self._jobs.get(key)
            if job is not None and job.state in ("queued", "running", "done"):
                self._jobs.move_to_end(key)
                return job
            job = Job(key, title, to_json)
            self._jobs[key] = job
            self._prune()
        self._pool.submit(self._run, job, fn)
        return job

    def _prune(self):
        done = [k for k, j in self._jobs.items() if j.state not in ("queued", "running")]
        for k in done[:max(0, len(done) - self.keep)]:
            del self._jobs[k]

    def forget_finished(self, key):
        """Drop the job of `key` if it is finished, so that the next submit runs it again."""
        with self._lock:
            job = self._jobs.get(key)
            if job is not None and job.state not in ("queued", "running"):
                del self._jobs[key]

    def running(self) -> list[Job]:
        with self._lock:
            return [j for j in self._jobs.values() if j.state in ("queued", "running")]

    @staticmethod
    def _run(job: Job, fn):
        if job.state == "cancelled":
            return
        job.state = "running"
        try:
            job.result = fn(job)
            job.json_result = job.to_json(job.result) if job.to_json else job.result
            job.state = "done"
        except Cancelled:
            job.state = "cancelled"
            job.msg = "stopped"
        except Exception as e:                      # reported on the page, with the traceback in the log
            job.state = "error"
            job.error = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        finally:
            job.finished = time.time()
