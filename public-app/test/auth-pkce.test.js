import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createClient } from '@supabase/supabase-js';
import { rejectImplicitCallback } from '../src/auth-callback.js';

const user = id => ({ id, aud: 'authenticated', role: 'authenticated', email: `${id}@example.test` });
const session = id => ({
  access_token: `${id}-access`, refresh_token: `${id}-refresh`, token_type: 'bearer',
  expires_in: 3600, expires_at: Math.floor(Date.now() / 1000) + 3600, user: user(id),
});

function browser(href) {
  const location = new URL(href);
  globalThis.window = {
    location,
    addEventListener() {},
    removeEventListener() {},
    history: { state: null, replaceState(_state, _title, url) { location.href = new URL(url, location.href).href; } },
  };
  globalThis.document = { visibilityState: 'visible' };
  globalThis.BroadcastChannel = undefined;
  return location;
}

function memoryStorage() {
  const data = new Map();
  return {
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value),
    removeItem: key => data.delete(key),
  };
}

function client(storage, key, fetch) {
  return createClient('https://project.supabase.co', 'publishable-key', {
    auth: { flowType: 'pkce', detectSessionInUrl: true, storage, storageKey: key, autoRefreshToken: false },
    global: { fetch },
  });
}

test('real auth client retains an existing session when an attacker supplies implicit tokens', async () => {
  const location = browser('https://app.example/#access_token=attacker&refresh_token=attacker&expires_in=3600&token_type=bearer');
  const storage = memoryStorage();
  storage.setItem('test-existing', JSON.stringify(session('victim')));
  const cleaned = rejectImplicitCallback(location.href);
  window.history.replaceState(null, '', cleaned);
  let requests = 0;
  const supabase = client(storage, 'test-existing', async () => { requests++; throw new Error('Unexpected request'); });
  const { data, error } = await supabase.auth.getSession();
  assert.equal(error, null);
  assert.equal(data.session.user.id, 'victim');
  assert.equal(requests, 0);
  assert.equal(location.hash, '');
});

test('signup and recovery use browser-bound PKCE', async () => {
  for (const flow of ['signup', 'recovery']) {
    const storage = memoryStorage();
    const storageKey = `test-${flow}`;
    browser('https://app.example/');
    let challenge;
    const response = body => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
    const fetch = async (input, options) => {
      const request = new URL(input);
      const body = JSON.parse(options.body);
      if (request.pathname.endsWith('/signup') || request.pathname.endsWith('/recover')) {
        challenge = body.code_challenge;
        assert.equal(body.code_challenge_method, 's256');
        return response(flow === 'signup' ? user('victim') : {});
      }
      assert.equal(request.searchParams.get('grant_type'), 'pkce');
      const actual = createHash('sha256').update(body.code_verifier).digest('base64url');
      if (body.auth_code !== 'valid-code' || actual !== challenge) {
        return new Response(JSON.stringify({ error: 'invalid_grant' }), { status: 400, headers: { 'Content-Type': 'application/json' } });
      }
      return response(session('victim'));
    };
    const initial = client(storage, storageKey, fetch);
    const result = flow === 'signup'
      ? await initial.auth.signUp({ email: 'victim@example.test', password: 'Example-Password1!' })
      : await initial.auth.resetPasswordForEmail('victim@example.test');
    assert.equal(result.error, null);
    assert.ok(challenge);

    browser('https://app.example/?code=valid-code');
    const callback = client(storage, storageKey, fetch);
    const { data, error } = await callback.auth.getSession();
    assert.equal(error, null);
    assert.equal(data.session.user.id, 'victim');
    assert.equal(window.location.search, '');

    const unrelatedStorage = memoryStorage();
    browser('https://app.example/?code=valid-code');
    const unrelated = client(unrelatedStorage, `test-${flow}-other-browser`, fetch);
    assert.equal((await unrelated.auth.getSession()).data.session, null);
  }
});

test('an attacker authorization code cannot replace a stored session', async () => {
  const storage = memoryStorage();
  storage.setItem('test-mismatch', JSON.stringify(session('victim')));
  storage.setItem('test-mismatch-code-verifier', JSON.stringify('victim-verifier'));
  browser('https://app.example/?code=attacker-code');
  let attempts = 0;
  const supabase = client(storage, 'test-mismatch', async (_input, options) => {
    attempts++;
    const body = JSON.parse(options.body);
    assert.equal(body.auth_code, 'attacker-code');
    assert.equal(body.code_verifier, 'victim-verifier');
    return new Response(JSON.stringify({ error: 'invalid_grant' }), {
      status: 400, headers: { 'Content-Type': 'application/json' },
    });
  });
  const { data } = await supabase.auth.getSession();
  assert.equal(attempts, 1);
  assert.equal(data.session.user.id, 'victim');
});
