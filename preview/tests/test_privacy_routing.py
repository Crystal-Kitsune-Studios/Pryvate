import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import privacy_routing


class RoutingTests(unittest.TestCase):
    def test_requires_an_explicit_valid_state_and_known_broker(self):
        for state in (None, '', 'California', 'XX', 'ca'):
            with self.subTest(state=state), self.assertRaises(ValueError):
                privacy_routing.route(state, 'whitepages')
        with self.assertRaises(ValueError):
            privacy_routing.route('CA', 'unknown')

    def test_california_guidance_and_suppression_do_not_assert_a_deadline(self):
        ca = privacy_routing.route('CA', 'whitepages', today=date(2026, 12, 5))
        self.assertEqual(ca['route'], 'CA_DELETE_ACT')
        self.assertEqual(ca['url'], 'https://consumer.drop.privacy.ca.gov/')
        self.assertIn('does not submit', ca['guidance'])
        self.assertIn('California Consumer Privacy Act', ca['legal_email']['law'])
        self.assertIn('45 days', ca['legal_email']['deadline'])
        self.assertNotIn('legal_email', privacy_routing.route('CA', 'spokeo', today=date(2026, 12, 5)))
        self.assertNotIn('legal_email', privacy_routing.route('CA', 'whitepages', today=date(2027, 7, 1)))
        result = privacy_routing.route('IL', 'spokeo', today=date(2026, 12, 5))
        self.assertEqual(result['route'], 'SUPPRESSION_FLOW')
        self.assertEqual(result['url'], 'https://www.spokeo.com/optout')

    def test_explicit_broker_wide_policy_takes_precedence(self):
        policy = dict(privacy_routing.POLICIES['spokeo'], honors_all_states=True)
        with patch.dict(privacy_routing.POLICIES, {'spokeo': policy}):
            self.assertEqual(privacy_routing.route('CA', 'spokeo', today=date(2026, 12, 5))['route'],
                             'STANDARD_REQUEST')

    def test_limited_and_expired_data_require_review(self):
        for state in ('IA', 'UT', 'FL', 'MN'):
            self.assertEqual(privacy_routing.route(state, 'whitepages', today=date(2026, 12, 5))['route'],
                             'APPLICABILITY_REVIEW')
        self.assertEqual(privacy_routing.route('LA', 'whitepages', today=date(2026, 12, 5))['route'],
                         'SUPPRESSION_FLOW')
        self.assertEqual(privacy_routing.route('LA', 'whitepages', today=date(2027, 1, 1))['route'],
                         'APPLICABILITY_REVIEW')
        self.assertEqual(privacy_routing.route('IL', 'whitepages', today=date(2027, 7, 1))['route'],
                         'APPLICABILITY_REVIEW')

    def test_unavailable_or_invalid_config_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'states.json'
            path.write_text(json.dumps({'last_verified': 'not-a-date'}))
            with self.assertRaises(ValueError):
                privacy_routing.route('IL', 'whitepages', config_path=path)


if __name__ == '__main__':
    unittest.main()
