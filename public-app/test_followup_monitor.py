import os
import tempfile
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone

from followup_monitor import FollowUpMonitor, OwnershipUnavailable
from followups import FollowUps
from mail_oauth import OAuthError


class FakeMail:
    allowed_users = {'alice'}
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = 0
        self.lock = threading.RLock()
    @contextmanager
    def locked_mailbox(self, *args):
        with self.lock:
            yield
    def check_conversation(self, *args):
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@contextmanager
def guard(result=True):
    if isinstance(result, Exception):
        raise result
    yield result


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = FollowUps(os.path.join(self.directory.name, 'followups.sqlite'))
        self.store.create(id='a', user_id='alice', checklist_id='request', mailbox_id='mailbox',
                          conversation_id='thread', sent_message_id='sent', mode='reminder',
                          sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.store.set_monitoring('alice', 'a', True)

    def test_reply_marks_only_selected_link_as_replied(self):
        monitor = FollowUpMonitor(self.store, FakeMail(True), lambda user, checklist: guard())
        self.assertEqual(monitor.run_once(), {'checked': 1, 'replied': 1, 'unavailable': 0})
        self.assertEqual(self.store.get('alice', 'a')['state'], 'replied')
        self.assertEqual(monitor.run_once()['checked'], 0)

    def test_unknown_ownership_or_provider_failure_stays_pending(self):
        for checker, outcome in [(lambda *_: guard(False), True),
                                 (lambda *_: guard(OwnershipUnavailable()), True),
                                 (lambda *_: guard(), OAuthError('unavailable'))]:
            with self.subTest(outcome=outcome), self.assertLogs(level='WARNING'):
                mail = FakeMail(outcome)
                result = FollowUpMonitor(self.store, mail, checker).run_once()
                self.assertEqual(result['unavailable'], 1)
                self.assertEqual(self.store.get('alice', 'a')['state'], 'pending')
                if outcome is True:
                    self.assertEqual(mail.calls, 0)

    def test_no_reply_keeps_reminder_pending(self):
        monitor = FollowUpMonitor(self.store, FakeMail(False), lambda *_: guard())
        self.assertEqual(monitor.run_once()['checked'], 1)
        self.assertEqual(self.store.get('alice', 'a')['state'], 'pending')

    def test_cursor_wraps_so_pending_records_are_rechecked(self):
        mail = FakeMail(False)
        monitor = FollowUpMonitor(self.store, mail, lambda *_: guard())
        monitor.run_once()
        monitor.run_once()
        monitor.run_once()
        self.assertEqual(mail.calls, 2)

    def test_monitoring_is_opt_in_and_disabling_it_stops_checks(self):
        self.store.set_monitoring('alice', 'a', False)
        mail = FakeMail(False)
        monitor = FollowUpMonitor(self.store, mail, lambda *_: guard())
        monitor.run_once()
        self.assertEqual(mail.calls, 0)
        self.assertFalse(self.store.set_monitoring('other', 'a', True))
        self.store.set_monitoring('alice', 'a', True)
        monitor.run_once()
        self.assertEqual(mail.calls, 1)

    def test_restart_preserves_opt_in_and_cancelled_links_stay_stopped(self):
        restarted = FollowUps(self.store.path)
        mail = FakeMail(False)
        monitor = FollowUpMonitor(restarted, mail, lambda *_: guard())
        monitor.run_once()
        self.assertEqual(mail.calls, 1)
        self.assertTrue(restarted.stop('alice', 'a', replied=False))
        monitor = FollowUpMonitor(FollowUps(self.store.path), mail, lambda *_: guard())
        monitor.run_once()
        self.assertEqual(mail.calls, 1)

    def test_cancellation_waits_for_inflight_check_and_prevents_later_checks(self):
        entered, release, cancelled = threading.Event(), threading.Event(), threading.Event()
        class BlockingMail(FakeMail):
            def check_conversation(self, *args):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('Test read timed out.')
                return super().check_conversation(*args)
        mail = BlockingMail(False)
        monitor = FollowUpMonitor(self.store, mail, lambda *_: guard())
        reader = threading.Thread(target=monitor.run_once)
        reader.start()
        closer = None
        try:
            self.assertTrue(entered.wait(2))
            def cancel():
                self.store.stop('alice', 'a', replied=False)
                cancelled.set()
            closer = threading.Thread(target=cancel)
            closer.start()
            self.assertFalse(cancelled.wait(.1))
        finally:
            release.set()
            reader.join()
            if closer:
                closer.join()
        self.assertTrue(cancelled.is_set())
        monitor.run_once()
        monitor.run_once()
        self.assertEqual(mail.calls, 1)


if __name__ == '__main__':
    unittest.main()
