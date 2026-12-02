import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { safeUrl } from '../src/urls.js';

test('only accepts HTTPS links without credentials or unusual ports', () => {
  for (const value of ['javascript:alert(1)', 'http://example.test', 'https://user@example.test', 'https://example.test:444/', 'not a URL']) {
    assert.equal(safeUrl(value), null);
  }
});

test('removes query strings and fragments before storing or opening links', () => {
  assert.equal(safeUrl('https://example.test/profile?id=secret#fragment'), 'https://example.test/profile');
});
