import re, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import build_public


class PublicBuildTests(unittest.TestCase):
    def setUp(self): self.html = build_public.build()
    def test_no_pip_features_or_endpoints(self):
        visible = re.sub(r'<style>.*?</style>', '', self.html, flags=re.S)
        for bad in ('/api/', 'pipRequest', 'fetch(', 'XMLHttpRequest', 'pip-', 'Ollama', 'Tavily', 'Mailcow', 'SSH'):
            self.assertNotIn(bad, visible)
        self.assertIsNone(re.search(r'\bPip\b', visible))
    def test_csp_blocks_network_and_framing(self):
        self.assertIn("default-src 'none'", self.html); self.assertIn("frame-ancestors 'none'", self.html)
        self.assertNotIn('connect-src', self.html)
    def test_draft_builder_and_anchors_survive(self):
        for needle in ('id="request-form"', 'id="builder"', 'id="faq"', 'id="how"', "addEventListener('submit'"):
            self.assertIn(needle, self.html)
        for target in re.findall(r'href="#([a-z]+)"', self.html): self.assertIn(f'id="{target}"', self.html)
    def test_no_external_resources(self):
        self.assertEqual(re.findall(r'(?:src|href)="(https?://[^"]+)"', self.html),
                         ['https://app.pryvate.me/?signup=1', 'https://app.pryvate.me/?signup=1',
                          'https://crystal-kitsune-studios.com'])
    def test_privacy_policy_is_linked_and_copied(self):
        self.assertIn('href="/privacy.html"', self.html)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'public'
            with patch.object(build_public, 'OUT', output):
                build_public.main()
            policy = (output / 'privacy.html').read_text('utf-8')
            self.assertIn('do not use your personal information', policy)
            self.assertIn('Tavily', policy)
            self.assertIn('privacy@pryvate.me', policy)
if __name__ == '__main__': unittest.main()
