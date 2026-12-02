import test from 'node:test';
import assert from 'node:assert/strict';
import { createClient } from '@supabase/supabase-js';

test('Supabase client enrollment, challenge and removal match the MFA UI contract', async () => {
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');
  const token = aal => `${encode({ alg: 'none' })}.${encode({ sub: 'test-user', aal })}.${Buffer.from('test').toString('base64url')}`;
  const user = () => ({ id: 'test-user', aud: 'authenticated', role: 'authenticated', factors });
  let factors = [];
  const session = aal => ({
    access_token: token(aal), refresh_token: 'test-refresh', token_type: 'bearer',
    expires_in: 3600, expires_at: Math.floor(Date.now() / 1000) + 3600, user: user(),
  });
  const storage = new Map([['mfa-test', JSON.stringify(session('aal1'))]]);
  const calls = [];
  const fetch = async (input, options) => {
    const path = new URL(input).pathname;
    const method = options.method || 'GET';
    calls.push([method, path]);
    let data;
    if (path === '/auth/v1/user') data = user();
    else if (method === 'POST' && path === '/auth/v1/factors') {
      assert.equal(JSON.parse(options.body).factor_type, 'totp');
      factors = [{ id: 'factor', status: 'unverified', factor_type: 'totp' }];
      data = { id: 'factor', type: 'totp', totp: { secret: 'test-secret', qr_code: '<svg/>' } };
    } else if (path === '/auth/v1/factors/factor/challenge') data = { id: 'challenge' };
    else if (path === '/auth/v1/factors/factor/verify') {
      assert.deepEqual(JSON.parse(options.body), { challenge_id: 'challenge', code: '123456' });
      factors = [{ id: 'factor', status: 'verified', factor_type: 'totp' }];
      data = session('aal2');
    } else if (method === 'DELETE' && path === '/auth/v1/factors/factor') {
      factors = [];
      data = { id: 'factor' };
    } else throw new Error(`Unexpected request: ${method} ${path}`);
    return new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  const supabase = createClient('https://project.supabase.co', 'publishable-key', {
    auth: {
      storageKey: 'mfa-test', autoRefreshToken: false, detectSessionInUrl: false,
      storage: {
        getItem: key => storage.get(key) ?? null,
        setItem: (key, value) => storage.set(key, value),
        removeItem: key => storage.delete(key),
      },
    },
    global: { fetch },
  });
  const enrollment = await supabase.auth.mfa.enroll({ factorType: 'totp', friendlyName: 'Pryvate authenticator' });
  assert.equal(enrollment.error, null);
  assert.match(enrollment.data.totp.qr_code, /^data:image\/svg\+xml/);
  assert.equal((await supabase.auth.mfa.listFactors()).data.all[0].status, 'unverified');
  const verified = await supabase.auth.mfa.challengeAndVerify({ factorId: 'factor', code: '123456' });
  assert.equal(verified.error, null);
  assert.equal((await supabase.auth.mfa.getAuthenticatorAssuranceLevel(token('aal1'))).data.nextLevel, 'aal2');
  assert.equal((await supabase.auth.mfa.getAuthenticatorAssuranceLevel(token('aal2'))).data.currentLevel, 'aal2');
  assert.equal((await supabase.auth.mfa.unenroll({ factorId: 'factor' })).error, null);
  assert.deepEqual((await supabase.auth.mfa.listFactors()).data.all, []);
  assert.ok(calls.some(([method, path]) => method === 'POST' && path.endsWith('/verify')));
});
