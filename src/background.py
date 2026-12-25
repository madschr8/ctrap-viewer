"""Run slow work (saving over the network, track analysis) in a thread, so the window never waits."""

import sys
import threading
import time
import traceback

from PyQt5 import QtCore


class Worker(QtCore.QObject):
    """One thread that runs jobs one at a time. A new job replaces a waiting job with the same key,
    so many quick changes cost only one save / analysis."""
    done = QtCore.pyqtSignal(object, object, object)      # key, result, exception or None

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cond = threading.Condition()
        self._jobs = {}              # key -> [prio, due, latest, retry, fn]
        self._running = None         # key of the job being run
        self._hurry = 0              # > 0: someone waits, ignore the delays
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, key, fn, delay=0.0, max_delay=10.0, prio=0, retry=0.0):
        """Run fn() after `delay` s without a newer job of this key (but at most max_delay s after the
        first one). Among jobs that are due the lowest prio runs first. retry: seconds until a failed
        job is tried again (0 = never)."""
        now = time.monotonic()
        with self._cond:
            old = self._jobs.get(key)
            latest = old[2] if old else now + max_delay
            self._jobs[key] = [prio, min(now + delay, latest), latest, retry, fn]
            self._cond.notify_all()

    def clear(self):
        """Forget the waiting jobs."""
        with self._cond:
            self._jobs.clear()
            self._cond.notify_all()

    def pending(self, test=lambda key: True):
        """True if a job whose key passes the test is waiting or running."""
        with self._cond:
            return any(test(k) for k in [*self._jobs, *([self._running] if self._running is not None else [])])

    def wait(self):
        """Run all waiting jobs now and return when they are finished."""
        with self._cond:
            self._hurry += 1
            self._cond.notify_all()
            self._cond.wait_for(lambda: not self._jobs and self._running is None)
            self._hurry -= 1

    def _next(self):
        """Wait for a job that is due; returns (key, job)."""
        while True:
            now = time.monotonic()
            ready = [k for k, j in self._jobs.items() if self._hurry or j[1] <= now]
            if ready:
                key = min(ready, key=lambda k: self._jobs[k][:2])
                self._running = key
                return key, self._jobs.pop(key)
            self._cond.wait(min((j[1] for j in self._jobs.values()), default=now + 3600) - now)

    def _loop(self):
        while True:
            with self._cond:
                key, job = self._next()
            res = err = None
            try:
                res = job[4]()
            except Exception as e:
                err = e
                traceback.print_exc(file=sys.stderr)
            try:
                self.done.emit(key, res, err)
            except RuntimeError:         # the window is gone (quitting)
                pass
            with self._cond:
                self._running = None
                if err is not None and job[3] and not self._hurry and key not in self._jobs:
                    t = time.monotonic() + job[3]
                    self._jobs[key] = [job[0], t, t, job[3], job[4]]
                self._cond.notify_all()
