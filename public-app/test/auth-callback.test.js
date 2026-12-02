import test from 'node:test';
import assert from 'node:assert/strict';
import { rejectImplicitCallback } from '../src/auth-callback.js';

test('removes implicit tokens without removing unrelated navigation parameters', () => {
  assert.equal(
    rejectImplicitCallback('https://app.example/?signup=1#access_token=token&refresh_token=secret&type=recovery'),
    '/?signup=1',
  );
  assert.equal(
    rejectImplicitCallback('https://app.example/?access_token=token&refresh_token=secret#account'),
    '/#account',
  );
  assert.equal(
    rejectImplicitCallback('https://app.example/?code=one-time-code&flow_id=abc#account'),
    null,
  );
  assert.equal(rejectImplicitCallback('https://app.example/#mail-callback?state=abc&code=def'), null);
});
