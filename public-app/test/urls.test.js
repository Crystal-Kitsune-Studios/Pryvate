import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { safeUrl, spokeoListingUrl } from '../src/urls.js';

test('only accepts HTTPS links without credentials or unusual ports', () => {
  for (const value of ['javascript:alert(1)', 'http://example.test', 'https://user@example.test', 'https://example.test:444/', 'not a URL']) {
    assert.equal(safeUrl(value), null);
  }
});

test('removes query strings and fragments before storing or opening links', () => {
  assert.equal(safeUrl('https://example.test/profile?id=secret#fragment'), 'https://example.test/profile');
});

test('Spokeo handoff accepts only profile URLs on the official host', () => {
  assert.equal(spokeoListingUrl('https://www.spokeo.com/Jane-Example/Chicago/IL/p12345678?tracking=1#fragment'),
    'https://www.spokeo.com/Jane-Example/Chicago/IL/p12345678');
  for (const value of [
    'https://spokeo.com.evil.example/a/b/c/p123',
    'https://user@spokeo.com/a/b/c/p123',
    'http://spokeo.com/a/b/c/p123',
    'https://spokeo.com:444/a/b/c/p123',
    'https://spokeo.com/optout',
    '',
  ]) assert.equal(spokeoListingUrl(value), null);
});
