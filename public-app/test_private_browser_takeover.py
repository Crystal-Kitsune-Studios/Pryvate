import base64
import threading
import unittest
from unittest.mock import patch

from private_browser_takeover import Takeovers


IMAGE = base64.b64encode(b'\xff\xd8\xffsynthetic').decode()


class TakeoverTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Takeovers()

    def test_owner_isolation_and_single_use_actions(self):
        session, sequence = self.sessions.publish('job', 'owner', IMAGE, 'challenge')
        self.assertIsNone(self.sessions.view('job', 'other'))
        self.assertFalse(self.sessions.act('job', 'other', session, sequence, {'type': 'cancel'}))
        self.assertFalse(self.sessions.act('job', 'owner', 'wrong', sequence, {'type': 'cancel'}))
        self.assertTrue(self.sessions.act('job', 'owner', session, sequence, {'type': 'click', 'x': 12, 'y': 5}))
        self.assertFalse(self.sessions.act('job', 'owner', session, sequence, {'type': 'cancel'}))
        self.assertEqual(self.sessions.wait('job', session, sequence, timeout=0),
                         {'type': 'click', 'x': 12, 'y': 5})
        self.assertFalse(self.sessions.act('job', 'owner', session, sequence, {'type': 'cancel'}))
        _, next_sequence = self.sessions.publish('job', 'owner', IMAGE, 'challenge')
        self.assertNotEqual(sequence, next_sequence)
        self.assertFalse(self.sessions.act('job', 'owner', session, sequence, {'type': 'cancel'}))
        self.assertTrue(self.sessions.act('job', 'owner', session, next_sequence, {'type': 'cancel'}))
        self.sessions.close('job')
        self.assertIsNone(self.sessions.view('job', 'owner'))

    def test_expiry_and_limits_fail_closed(self):
        with patch('private_browser_takeover.time.monotonic', return_value=100):
            session, sequence = self.sessions.publish('job', 'owner', IMAGE, 'blocked')
        with patch('private_browser_takeover.time.monotonic', return_value=401):
            self.assertIsNone(self.sessions.view('job', 'owner'))
            self.assertEqual(self.sessions.wait('job', session, sequence, timeout=0), {'type': 'cancel'})
        for image in ('not-base64', base64.b64encode(b'not-jpeg').decode(), 'a' * 500000):
            with self.assertRaises(ValueError):
                self.sessions.publish('job', 'owner', image, 'challenge')
        with self.assertRaises(ValueError):
            self.sessions.act('job', 'owner', session, sequence, {'type': 'click', 'x': True, 'y': 0})

    def test_closed_session_cancels_waiting_worker(self):
        session, sequence = self.sessions.publish('job', 'owner', IMAGE, 'challenge')
        result = []
        worker = threading.Thread(target=lambda: result.append(self.sessions.wait('job', session, sequence, timeout=1)))
        worker.start()
        self.sessions.close('job', session)
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [{'type': 'cancel'}])

    def test_owner_can_request_a_fresh_frame(self):
        session, sequence = self.sessions.publish('job', 'owner', IMAGE, 'challenge')
        self.assertTrue(self.sessions.act('job', 'owner', session, sequence, {'type': 'refresh'}))
        self.assertEqual(self.sessions.wait('job', session, sequence, timeout=0), {'type': 'refresh'})


if __name__ == '__main__':
    unittest.main()
