"""Bounded periodic monitoring; the caller owns the worker's lifecycle."""

import logging
import threading


class MonitorWorker:
    def __init__(self, monitor, interval=300, max_batches=10, logger=None, cleanup=None):
        if interval <= 0 or not isinstance(max_batches, int) or max_batches < 1:
            raise ValueError('Invalid monitoring schedule.')
        self.monitor = monitor
        self.cleanup = cleanup
        self.interval = interval
        self.max_batches = max_batches
        self.log = logger or logging.getLogger(__name__)
        self.stop_event = threading.Event()
        self.thread = None
        self.healthy = False

    def run_cycle(self):
        healthy = True
        for task in (self.cleanup, self.monitor):
            if not task:
                continue
            for _ in range(self.max_batches):
                if self.stop_event.is_set():
                    break
                result = task.run_once()
                healthy = healthy and result.get('unavailable', 0) == 0
                if not task.cursor:
                    break
        self.healthy = healthy

    def _run(self):
        while not self.stop_event.is_set():
            try:
                self.run_cycle()
            except Exception:
                self.healthy = False
                self.log.error('Follow-up monitor cycle failed; request details omitted.')
            if self.stop_event.wait(self.interval):
                break

    def start(self):
        if self.thread is not None:
            raise RuntimeError('Follow-up monitor already started.')
        self.thread = threading.Thread(target=self._run, name='followup-monitor', daemon=True)
        self.thread.start()

    def stop(self, timeout=None):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout)
            return not self.thread.is_alive()
        return True
