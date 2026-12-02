import threading
import unittest

from monitor_worker import MonitorWorker


class MonitorWorkerTests(unittest.TestCase):
    def test_cycle_is_bounded_and_preserves_cursor(self):
        class Monitor:
            cursor = ''
            calls = 0
            def run_once(self):
                self.calls += 1
                self.cursor = str(self.calls) if self.calls < 4 else ''
                return {'unavailable': 0}
        monitor = Monitor()
        worker = MonitorWorker(monitor, max_batches=2)
        worker.run_cycle()
        self.assertEqual((monitor.calls, monitor.cursor), (2, '2'))
        worker.run_cycle()
        self.assertEqual((monitor.calls, monitor.cursor), (4, ''))

    def test_worker_stops_and_does_not_restart(self):
        ran = threading.Event()
        class Monitor:
            cursor = ''
            def run_once(self):
                ran.set()
                return {'unavailable': 0}
        worker = MonitorWorker(Monitor(), interval=60)
        worker.start()
        self.assertTrue(ran.wait(2))
        self.assertTrue(worker.stop(2))
        with self.assertRaises(RuntimeError):
            worker.start()

    def test_cycle_failures_are_reported_and_do_not_kill_worker(self):
        attempted, retried = threading.Event(), threading.Event()
        class Monitor:
            cursor = ''
            def run_once(self):
                if attempted.is_set():
                    retried.set()
                    return {'unavailable': 0}
                else:
                    attempted.set()
                    raise RuntimeError('failed')
        worker = MonitorWorker(Monitor(), interval=.01)
        with self.assertLogs(level='ERROR'):
            worker.start()
            try:
                self.assertTrue(retried.wait(2))
            finally:
                self.assertTrue(worker.stop(2))


if __name__ == '__main__':
    unittest.main()
