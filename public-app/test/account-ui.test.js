import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { filterEntries, nextStep } from '../src/checklist-view.js';
import { countStatuses, checklistStats } from '../src/checklist-stats.js';
import { rejectImplicitCallback } from '../src/auth-callback.js';
import { spokeoListingUrl } from '../src/urls.js';
import zxcvbn from 'zxcvbn';

function setup(search = '', initialEntries = [], options = {}) {
  const elements = new Map();
  const rows = initialEntries.map(entry => ({ ...entry }));
  class Element {
    constructor(id) { this.id = id; this.value = ''; this.textContent = ''; this.hidden = false; this.handlers = {}; this.children = []; this.attributes = {}; this.button = { disabled: false }; }
    addEventListener(name, fn) { this.handlers[name] = fn; }
    querySelector() { return this.button; }
    querySelectorAll() { return []; }
    replaceChildren(...children) { this.children = children; }
    append(...children) { this.children.push(...children); }
    remove() { this.removed = true; }
    scrollIntoView() { this.scrolledIntoView = true; }
    focus() { this.focused = true; }
    reset() {
      if (this.id === 'account-password-form') {
        document.getElementById('account-password').value = '';
        document.getElementById('account-password-confirm').value = '';
      }
      if (this.id === 'account-delete-form') {
        document.getElementById('account-delete-password').value = '';
        document.getElementById('account-delete-confirm').value = '';
      }
      if (this.id === 'profile-form') {
        for (const id of ['profile-names', 'profile-locations', 'profile-addresses', 'profile-birthday', 'profile-phone']) document.getElementById(id).value = '';
        document.getElementById('profile-consent').checked = false;
      }
      if (this.id === 'shared-form') {
        document.getElementById('shared-consent').checked = false;
        document.getElementById('shared-name').value = '';
        document.getElementById('shared-place').value = '';
        document.getElementById('shared-state').value = '';
      }
      if (this.id === 'search-form') {
        for (const id of ['search-name', 'search-place', 'search-state', 'search-state-other', 'search-address', 'search-birthday', 'search-phone']) document.getElementById(id).value = '';
        for (const id of ['search-consent', 'search-sensitive-consent']) document.getElementById(id).checked = false;
        document.getElementById('search-broker').value = 'brokers';
      }
      if (this.id === 'signup-onboarding-form') {
        for (const id of ['onboarding-name', 'onboarding-city', 'onboarding-state', 'onboarding-state-other']) document.getElementById(id).value = '';
      }
    }
    setAttribute(name, value) { this.attributes[name] = value; }
    removeAttribute(name) { delete this.attributes[name]; }
  }
  const document = {
    getElementById(id) { if (!elements.has(id)) elements.set(id, new Element(id)); return elements.get(id); },
    createElement(tag) { return new Element(tag); },
    createTextNode(value) { return value; },
    head: { append(script) { if (options.loadScript) script.onload(); } },
  };
  const calls = [];
  const gettingStartedRows = options.gettingStartedRows || [];
  let gettingStartedError = null;
  let clientOptions;
  let authChange;
  let updateError = null;
  let activeUser = null;
  const mfa = options.mfa || {
    async getAuthenticatorAssuranceLevel() { return { data: { currentLevel: 'aal1', nextLevel: 'aal1' }, error: null }; },
    async listFactors() { return { data: { all: [] }, error: null }; },
  };
  const supabase = {
    auth: {
      mfa,
      onAuthStateChange(fn) { authChange = fn; },
      async getSession() { return { data: { session: activeUser ? { user: activeUser, access_token: 'session-token' } : null }, error: null }; },
      async signUp(credentials) { calls.push(['signup', credentials]); return { error: null }; },
      async signInWithPassword(credentials) { calls.push(['signin', credentials]); return { error: null }; },
      async signOut(options) { calls.push(['signout', options]); return { error: null }; },
      async updateUser(credentials) { calls.push(['update', credentials]); return { error: updateError }; },
    },
    from(table) {
      if (table === 'pryvate_getting_started') {
        return {
          select() {
            return { async eq(_column, userId) {
              if (options.gettingStartedRead) return options.gettingStartedRead(userId);
              return { data: gettingStartedRows.filter(row => row.user_id === userId).map(row => ({ ...row })), error: null };
            } };
          },
          async upsert(value) {
            if (gettingStartedError) return { error: gettingStartedError };
            const existing = gettingStartedRows.find(row => row.user_id === value.user_id && row.step === value.step);
            if (existing) existing.completed = value.completed;
            else gettingStartedRows.push({ ...value });
            return { error: null };
          },
        };
      }
      let action, values, id;
      return {
        select() { return this; }, order() { return this; },
        async limit() { return { data: rows.map(row => ({ ...row })), error: null }; },
        update(value) { action = 'update'; values = value; return this; },
        delete() { action = 'delete'; return this; },
        eq(_, value) { id = value; return this; },
        async maybeSingle() {
          const index = rows.findIndex(row => row.id === id);
          if (index < 0) return { data: null, error: null };
          if (action === 'update') Object.assign(rows[index], values);
          if (action === 'delete') rows.splice(index, 1);
          return { data: { id }, error: null };
        },
        async insert(value) { rows.push({ id: 'new', status: 'not started', ...value }); return { error: null }; },
      };
    },
  };
  const location = { search, hash: options.hash || '', pathname: '/', origin: 'https://app.example',
    get href() { return this.origin + this.pathname + this.search + this.hash; },
    assign(value) { this.destination = value; } };
  const storage = new Map(Object.entries(options.storage || {}));
  const sessionStorage = { getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key) };
  const localData = new Map(Object.entries(options.localStorage || {}));
  const localStorage = { getItem: key => localData.get(key) ?? null, setItem: (key, value) => localData.set(key, value),
    removeItem: key => localData.delete(key) };
  const history = { replaceState(_state, _title, value) {
    const updated = new URL(value, location.origin);
    location.pathname = updated.pathname; location.search = updated.search; location.hash = updated.hash;
  } };
  let hashChange;
  const window = { turnstile: options.turnstile, addEventListener(name, fn) { if (name === 'hashchange') hashChange = fn; } };
  const source = readFileSync(new URL('../src/main.js', import.meta.url), 'utf8')
    .replace(/^import .*;\n/gm, '')
    .replace("import('zxcvbn')", 'loadPasswordEstimator()')
    .replaceAll('import.meta.env.', 'env.');
  vm.runInNewContext(source, {
    document, window, location, history, sessionStorage, localStorage, URL, URLSearchParams,
    setTimeout: options.setTimeout || (fn => fn()), clearTimeout: () => {},
    fetch: (path, request) => {
      if (path === '/api/features' && !options.featureFetch) {
        return Promise.resolve({ ok: true, headers: { get: () => 'application/json' },
          async json() { return { shared_mailbox: true, connected_mail: true }; } });
      }
      return (options.fetch || (() => { throw new Error('Unexpected request'); }))(path, request);
    },
    env: { VITE_SUPABASE_URL: 'https://example.test', VITE_SUPABASE_PUBLISHABLE_KEY: 'public',
      VITE_TURNSTILE_SITE_KEY: options.turnstileKey },
    createClient: (_url, _key, settings) => {
      if (settings.auth?.persistSession === false && options.deletionClient) return options.deletionClient;
      clientOptions = settings;
      return supabase;
    }, safeUrl: value => value, spokeoListingUrl,
    countStatuses, checklistStats, filterEntries, nextStep, rejectImplicitCallback, confirm: () => true,
    loadPasswordEstimator: options.loadPasswordEstimator || (() => Promise.resolve({ default: zxcvbn })),
  });
  const get = id => document.getElementById(id);
  return {
    get, calls, rows, gettingStartedRows, location, storage, localData, clientOptions,
    async authChange(event, session) {
      activeUser = session?.user || null;
      authChange(event, session && { access_token: 'session-token', ...session });
      await new Promise(resolve => setImmediate(resolve));
    },
    setHash(hash) { location.hash = hash; hashChange(); },
    setUpdateError(error) { updateError = error; },
    setGettingStartedError(error) { gettingStartedError = error; },
    async submit(id) { await get(id).handlers.submit({ preventDefault() {}, currentTarget: get(id) }); await new Promise(resolve => setImmediate(resolve)); },
  };
}

test('account deletion requires confirmation and uses a separate fresh session', async () => {
  const user = { id: 'alice', email: 'person@example.test' };
  const calls = [];
  const deletionClient = { auth: {
    async signInWithPassword(credentials) { calls.push(['signin', credentials]); return { data: { user }, error: null }; },
    async getSession() { return { data: { session: { user, access_token: 'fresh-token' } }, error: null }; },
    mfa: { async listFactors() { return { data: { all: [] }, error: null }; } },
  } };
  const ui = setup('', [], {
    deletionClient, featureFetch: true,
    fetch: async (path, request) => {
      if (path === '/api/features') return { ok: true, headers: { get: () => 'application/json' },
        async json() { return { account_deletion: true }; } };
      calls.push([path, request]);
      return { ok: true, headers: { get: () => 'application/json' }, async json() { return { deleted: true }; } };
    },
  });
  await ui.authChange('SIGNED_IN', { user });
  assert.equal(ui.get('account-delete-card').hidden, false);
  ui.get('account-delete-password').value = 'password';
  ui.get('account-delete-confirm').value = 'wrong';
  await ui.submit('account-delete-form');
  assert.equal(calls.length, 0);
  ui.get('account-delete-confirm').value = 'DELETE';
  await ui.submit('account-delete-form');
  assert.equal(calls[0][0], 'signin');
  assert.equal(calls[1][0], '/api/account/delete');
  assert.equal(calls[1][1].headers.Authorization, 'Bearer fresh-token');
  assert.deepEqual(JSON.parse(calls[1][1].body), { confirm: 'DELETE' });
  assert.equal(ui.get('account-delete-password').value, '');
  assert.equal(ui.get('auth-status').textContent, 'Your account was deleted.');
});

test('account deletion requires a fresh authenticator challenge', async () => {
  const user = { id: 'alice', email: 'person@example.test' };
  let validCode = false, requests = 0;
  const deletionClient = { auth: {
    async signInWithPassword() { return { data: { user }, error: null }; },
    async getSession() { return { data: { session: { user, access_token: 'fresh-mfa-token' } }, error: null }; },
    mfa: {
      async listFactors() { return { data: { all: [{ id: 'factor', status: 'verified', factor_type: 'totp' }] }, error: null }; },
      async challengeAndVerify() { return { error: validCode ? null : new Error('bad code') }; },
    },
  } };
  const ui = setup('', [], { deletionClient, featureFetch: true, fetch: async path => {
    if (path !== '/api/features') requests++;
    return { ok: true, headers: { get: () => 'application/json' },
      async json() { return path === '/api/features' ? { account_deletion: true } : { deleted: true }; } };
  } });
  await ui.authChange('SIGNED_IN', { user });
  ui.get('account-delete-password').value = 'password';
  ui.get('account-delete-confirm').value = 'DELETE';
  await ui.submit('account-delete-form');
  assert.equal(ui.get('account-delete-mfa-form').hidden, false);
  assert.equal(requests, 0);
  ui.get('account-delete-code').value = '123456';
  await ui.submit('account-delete-mfa-form');
  assert.equal(requests, 0);
  assert.match(ui.get('account-delete-status').textContent, /verification failed/i);
  validCode = true;
  ui.get('account-delete-code').value = '654321';
  await ui.submit('account-delete-mfa-form');
  assert.equal(requests, 1);
});

test('account deletion stays hidden when the service is disabled', async () => {
  const ui = setup();
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  assert.equal(ui.get('account-delete-card').hidden, true);
});

test('deletion renders its own CAPTCHA when account settings open', async () => {
  const user = { id: 'alice', email: 'person@example.test' };
  const widgets = new Map(), credentials = [];
  const turnstile = {
    render(selector, config) { widgets.set(selector, config); return widgets.size; },
    reset() {},
  };
  const deletionClient = { auth: {
    async signInWithPassword(value) { credentials.push(value); return { data: { user }, error: null }; },
    async getSession() { return { data: { session: { user, access_token: 'fresh' } }, error: null }; },
    mfa: { async listFactors() { return { data: { all: [] }, error: null }; } },
  } };
  const ui = setup('', [], { deletionClient, turnstile, turnstileKey: 'sitekey', loadScript: true,
    featureFetch: true, fetch: async path => ({ ok: true, headers: { get: () => 'application/json' },
      async json() { return path === '/api/features' ? { account_deletion: true } : { deleted: true }; } }) });
  await ui.authChange('SIGNED_IN', { user });
  assert.equal(widgets.has('#account-delete-captcha'), false);
  ui.setHash('#account');
  assert.equal(widgets.has('#account-delete-captcha'), true);
  ui.get('account-delete-password').value = 'password';
  ui.get('account-delete-confirm').value = 'DELETE';
  await ui.submit('account-delete-form');
  assert.equal(credentials.length, 0);
  widgets.get('#account-delete-captcha').callback('captcha-token');
  await ui.submit('account-delete-form');
  assert.equal(credentials[0].options.captchaToken, 'captcha-token');
});

test('a late deletion sign-in cannot delete a switched account', async () => {
  const user = { id: 'alice', email: 'person@example.test' };
  let resolveSignin, requests = 0;
  const deletionClient = { auth: {
    signInWithPassword() { return new Promise(resolve => { resolveSignin = resolve; }); },
  } };
  const ui = setup('', [], { deletionClient, featureFetch: true, fetch: async path => {
    if (path !== '/api/features') requests++;
    return { ok: true, headers: { get: () => 'application/json' },
      async json() { return { account_deletion: true }; } };
  } });
  await ui.authChange('SIGNED_IN', { user });
  ui.get('account-delete-password').value = 'password';
  ui.get('account-delete-confirm').value = 'DELETE';
  const pending = ui.submit('account-delete-form');
  await ui.authChange('SIGNED_IN', { user: { id: 'other', email: 'other@example.test' } });
  resolveSignin({ data: { user }, error: null });
  await pending;
  assert.equal(requests, 0);
  assert.equal(ui.get('account-delete-password').value, '');
});

test('an uncertain deletion response does not claim success', async () => {
  const user = { id: 'alice', email: 'person@example.test' };
  const deletionClient = { auth: {
    async signInWithPassword() { return { data: { user }, error: null }; },
    async getSession() { return { data: { session: { user, access_token: 'fresh-token' } }, error: null }; },
    mfa: { async listFactors() { return { data: { all: [] }, error: null }; } },
  } };
  const ui = setup('', [], { deletionClient, featureFetch: true, fetch: async path => {
    if (path === '/api/features') return { ok: true, headers: { get: () => 'application/json' },
      async json() { return { account_deletion: true }; } };
    throw new Error('connection lost');
  } });
  await ui.authChange('SIGNED_IN', { user });
  ui.get('account-delete-password').value = 'password';
  ui.get('account-delete-confirm').value = 'DELETE';
  await ui.submit('account-delete-form');
  assert.match(ui.get('account-delete-status').textContent, /could not be confirmed.*support/i);
  assert.equal(ui.calls.some(call => call[0] === 'signout'), false);
});

test('signup link selects signup and the toggle returns to sign in', async () => {
  const ui = setup('?signup=1');
  assert.equal(ui.get('auth-submit').textContent, 'Create account');
  assert.equal(ui.get('password').autocomplete, 'new-password');
  ui.get('email').value = 'person@example.test';
  ui.get('password').value = 'example-password';
  ui.get('password-confirm').value = 'different';
  await ui.submit('auth-form');
  assert.equal(ui.calls.length, 0);
  assert.match(ui.get('auth-status').textContent, /do not match/);
  ui.get('password-confirm').value = 'example-password';
  await ui.submit('auth-form');
  assert.equal(ui.calls[0][0], 'signup');
  assert.equal(ui.get('auth-title').textContent, 'Verify your email');
  assert.equal(ui.get('signup-verification').hidden, false);
  ui.get('verification-signin').handlers.click();
  assert.equal(ui.get('auth-submit').textContent, 'Sign in');
  ui.get('password').value = 'example-password';
  await ui.submit('auth-form');
  assert.equal(ui.calls[1][0], 'signin');
});

test('signup strength estimate stays local, identifies common passwords and clears when switching modes', async () => {
  const ui = setup('?signup=1');
  ui.get('password').value = 'Password123!';
  await ui.get('password').handlers.input();
  assert.equal(ui.get('password-strength').hidden, false);
  assert.ok(['Very weak', 'Weak'].includes(ui.get('password-strength-status').textContent));
  assert.equal(ui.calls.length, 0);
  ui.get('signup').handlers.click();
  assert.equal(ui.get('password-strength').hidden, true);
  assert.equal(ui.get('password-strength-status').textContent, '');
});

test('a late password estimate cannot restore a cleared password', async () => {
  let resolveEstimator;
  const ui = setup('?signup=1', [], {
    loadPasswordEstimator: () => new Promise(resolve => { resolveEstimator = resolve; }),
  });
  ui.get('password').value = 'Password123!';
  const pending = ui.get('password').handlers.input();
  ui.get('password').value = '';
  await ui.get('password').handlers.input();
  resolveEstimator({ default: zxcvbn });
  await pending;
  assert.equal(ui.get('password-strength').hidden, true);
  assert.equal(ui.get('password-strength-status').textContent, '');
});

test('signup onboarding is account-bound and prepares a search without sending it', async () => {
  const ui = setup('', [], { localStorage: { 'pryvate-signup-onboarding': 'person@example.test' } });
  await ui.authChange('SIGNED_IN', { user: { id: 'other', email: 'other@example.test' } });
  assert.equal(ui.get('signup-onboarding').hidden, true);
  await ui.authChange('SIGNED_IN', { user: { id: 'person', email: 'person@example.test' } });
  assert.equal(ui.get('signup-onboarding').hidden, false);
  ui.get('onboarding-name').value = 'Example Person';
  ui.get('onboarding-city').value = 'Example City';
  ui.get('onboarding-state').value = 'IL';
  await ui.submit('signup-onboarding-form');
  assert.equal(ui.get('search-name').value, 'Example Person');
  assert.equal(ui.get('search-place').value, 'Example City');
  assert.equal(ui.get('search-state').value, 'IL');
  assert.equal(ui.get('search-tool').open, true);
  assert.equal(ui.get('signup-onboarding').hidden, true);
  assert.equal(ui.localData.has('pryvate-signup-onboarding'), false);
  assert.equal(ui.calls.length, 0);
});

test('state dropdown transfers other locations through onboarding and search', async () => {
  let sent;
  const ui = setup('', [], { fetch: async (_path, request) => {
    sent = JSON.parse(request.body);
    return { ok: true, headers: { get: () => 'application/json' }, async json() { return { results: [] }; } };
  } });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('onboarding-name').value = 'Jane Doe';
  ui.get('onboarding-city').value = 'Toronto';
  ui.get('onboarding-state').value = 'other';
  ui.get('onboarding-state').handlers.change();
  assert.equal(ui.get('onboarding-state-other-label').hidden, false);
  ui.get('onboarding-state-other').value = 'Ontario';
  await ui.submit('signup-onboarding-form');
  assert.equal(ui.get('search-state').value, 'other');
  assert.equal(ui.get('search-state-other').value, 'Ontario');
  assert.equal(ui.get('search-state-other-label').hidden, false);
  ui.get('search-broker').value = 'web';
  ui.get('search-consent').checked = true;
  await ui.submit('search-form');
  assert.equal(sent.place, 'Toronto Ontario');
  assert.equal(ui.get('search-state-other').value, '');
  assert.equal(ui.get('search-state-other-label').hidden, true);
});

test('state menus include all states, DC, territories and an other option', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  for (const id of ['onboarding-state', 'search-state']) {
    const menu = html.match(new RegExp(`<select id="${id}">([\\s\\S]*?)</select>`))[1];
    const values = [...menu.matchAll(/<option value="([^"]+)"/g)].map(match => match[1]);
    assert.equal(values.length, 57);
    assert.equal(new Set(values).size, values.length);
    for (const value of ['IL', 'WI', 'DC', 'PR', 'GU', 'other']) assert.ok(values.includes(value));
  }
});

test('changing the state dropdown clears the old custom location', async () => {
  const ui = setup();
  ui.get('search-state').value = 'other';
  ui.get('search-state').handlers.change();
  ui.get('search-state-other').value = 'Ontario';
  ui.get('search-state').value = 'IL';
  ui.get('search-state').handlers.change();
  assert.equal(ui.get('search-state-other').value, '');
  assert.equal(ui.get('search-state-other-label').hidden, true);
});

test('signup onboarding can be skipped without saving search details', async () => {
  const ui = setup('', [], { localStorage: { 'pryvate-signup-onboarding': 'person@example.test' } });
  await ui.authChange('SIGNED_IN', { user: { id: 'person', email: 'person@example.test' } });
  ui.get('onboarding-name').value = 'Example Person';
  ui.get('onboarding-skip').handlers.click();
  assert.equal(ui.get('onboarding-name').value, '');
  assert.equal(ui.get('search-name').value, '');
  assert.equal(ui.localData.has('pryvate-signup-onboarding'), false);
});
test('combined search keeps partial results and reports a failed scope', async () => {
    const calls = [];
    const ui = setup('', [], {
      fetch: async (path, request) => {
        const body = JSON.parse(request.body);
        calls.push([body.broker, body.broker_group]);
        if (body.broker === 'brokers' && body.broker_group === 2) {
          return { ok: false, headers: { get: () => 'application/json' },
            async json() { return { error: 'Search unavailable' }; } };
        }
        return { ok: true, headers: { get: () => 'application/json' },
          async json() { return { broker_group: body.broker_group, results: [{ title: 'Possible match', url: 'https://example.test/person', snippet: '' }] }; } };
      },
    });
    await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
    ui.get('search-name').value = 'Example Person';
    ui.get('search-broker').value = 'both';
    ui.get('search-consent').checked = true;
    await ui.submit('search-form');
    assert.deepEqual(calls, [['web', undefined], ...Array.from({ length: 6 }, (_, index) => ['brokers', index])]);
    assert.equal(ui.get('search-other-results').children.length, 0);
    assert.match(ui.get('search-status').textContent, /Broker group 3: Search unavailable/);
    assert.match(ui.get('search-status').textContent, /incomplete/);
});

test('broker groups can return more than 20 results and stop when rate limited', async () => {
 const calls = [];
 const ui = setup('', [], {
   fetch: async (_path, request) => {
     const body = JSON.parse(request.body);
     calls.push(body.broker_group);
     if (body.broker_group === 2) return {
       ok: false, status: 429, headers: { get: () => 'application/json' },
       async json() { return { error: 'Daily Pip limit reached.' }; },
     };
     return { ok: true, headers: { get: () => 'application/json' },
       async json() { return { broker_group: body.broker_group, results: Array.from({ length: 20 }, (_, i) => ({
         title: 'Possible match', url: `https://example.test/${body.broker_group}/${i}`, snippet: '',
       })) }; } };
   },
 });
 await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
 ui.get('search-name').value = 'Example Person';
 ui.get('search-broker').value = 'brokers';
 ui.get('search-consent').checked = true;
 await ui.submit('search-form');
 assert.deepEqual(calls, [0, 1, 2]);
 assert.equal(ui.get('search-other-results').children.length, 0);
 assert.match(ui.get('search-status').textContent, /40 results without the name hidden/);
 assert.match(ui.get('search-status').textContent, /Broker group 3: Daily Pip limit reached/);
 assert.match(ui.get('search-status').textContent, /Remaining groups were not searched/);
});

test('broker search waits for the account rate limit and resumes the same group', async () => {
  const calls = [], delays = [];
  let limited = false;
  const ui = setup('', [], {
    setTimeout: (fn, delay) => { if (delay) delays.push(delay); fn(); },
    fetch: async (_path, request) => {
      const { broker_group } = JSON.parse(request.body);
      calls.push(broker_group);
      if (broker_group === 1 && !limited) {
        limited = true;
        return { ok: false, status: 429, headers: { get: () => 'application/json' },
          async json() { return { error: 'Too many requests; please wait a minute.', retry_after_seconds: 61 }; } };
      }
      return { ok: true, headers: { get: () => 'application/json' },
        async json() { return { broker_group, results: [{ title: 'Match', url: `https://example.test/${broker_group}`, snippet: '' }] }; } };
    },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('search-name').value = 'Test Person';
  ui.get('search-broker').value = 'brokers';
  ui.get('search-consent').checked = true;
  await ui.submit('search-form');
  assert.deepEqual(calls, [0, 1, 1, 2, 3, 4, 5]);
  assert.deepEqual(delays, [61000]);
  assert.equal(ui.get('search-other-results').children.length, 0);
  assert.match(ui.get('search-status').textContent, /6 results without the name hidden/);
});

test('broker search stops after two account rate-limit retries', async () => {
  let calls = 0;
  const ui = setup('', [], {
    fetch: async () => {
      calls++;
      return { ok: false, status: 429, headers: { get: () => 'application/json' },
        async json() { return { error: 'Too many requests; please wait a minute.', retry_after_seconds: 61 }; } };
    },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('search-name').value = 'Test Person';
  ui.get('search-broker').value = 'brokers';
  ui.get('search-consent').checked = true;
  await ui.submit('search-form');
  assert.equal(calls, 3);
  assert.match(ui.get('search-status').textContent, /Remaining groups were not searched/);
});

test('broker search does not resume after the user signs out while waiting', async () => {
  let calls = 0, resume;
  const ui = setup('', [], {
    setTimeout: (fn, delay) => { if (delay === 61000) resume = fn; else fn(); },
    fetch: async () => {
      calls++;
      return { ok: false, status: 429, headers: { get: () => 'application/json' },
        async json() { return { error: 'Too many requests; please wait a minute.', retry_after_seconds: 61 }; } };
    },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('search-name').value = 'Test Person';
  ui.get('search-broker').value = 'brokers';
  ui.get('search-consent').checked = true;
  const searching = ui.submit('search-form');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(typeof resume, 'function');
  await ui.authChange('SIGNED_OUT', null);
  resume();
  await searching;
  assert.equal(calls, 1);
});

test('broker search displays results from all six groups', async () => {
 const calls = [];
 const ui = setup('', [], {
   fetch: async (_path, request) => {
     const body = JSON.parse(request.body);
     calls.push(body.broker_group);
     return { ok: true, headers: { get: () => 'application/json' },
       async json() { return { broker_group: body.broker_group, results: Array.from({ length: 20 }, (_, i) => ({
         title: 'Possible match', url: `https://example.test/${body.broker_group}/${i}`, snippet: '',
       })) }; } };
   },
 });
 await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
 ui.get('search-name').value = 'Example Person';
 ui.get('search-broker').value = 'brokers';
 ui.get('search-consent').checked = true;
 await ui.submit('search-form');
 assert.deepEqual(calls, [0, 1, 2, 3, 4, 5]);
 assert.equal(ui.get('search-other-results').children.length, 0);
 assert.match(ui.get('search-status').textContent, /120 results without the name hidden/);
});

test('broker search stops if the server does not support groups', async () => {
 let calls = 0;
 const ui = setup('', [], {
   fetch: async () => {
     calls++;
     return { ok: true, headers: { get: () => 'application/json' },
       async json() { return { results: [] }; } };
   },
 });
 await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
 ui.get('search-name').value = 'Example Person';
 ui.get('search-broker').value = 'brokers';
 ui.get('search-consent').checked = true;
 await ui.submit('search-form');
 assert.equal(calls, 1);
 assert.match(ui.get('search-status').textContent, /Grouped broker search is unavailable/);
});

test('existing users can reopen onboarding and save account-specific getting-started progress', async () => {
  const rows = [{ user_id: 'a', step: 'privacy', completed: true }];
  const ui = setup('', [], { gettingStartedRows: rows });
  await ui.authChange('SIGNED_IN', { user: { id: 'a', email: 'a@example.test' } });
  assert.equal(ui.get('getting-started-privacy').checked, true);
  assert.equal(ui.get('getting-started-search').checked, false);
  ui.get('getting-started-onboarding').handlers.click();
  assert.equal(ui.get('signup-onboarding').hidden, false);
  assert.equal(ui.get('onboarding-name').focused, true);
  const search = ui.get('getting-started-search');
  search.checked = true;
  await search.handlers.change();
  assert.equal(rows.find(row => row.user_id === 'a' && row.step === 'search').completed, true);
  await ui.authChange('SIGNED_IN', { user: { id: 'b', email: 'b@example.test' } });
  assert.equal(ui.get('getting-started-privacy').checked, false);
  assert.equal(ui.get('getting-started-search').checked, false);
  await ui.authChange('SIGNED_IN', { user: { id: 'a', email: 'a@example.test' } });
  assert.equal(ui.get('getting-started-search').checked, true);
});

test('getting-started write failures revert the checkbox and report the failure', async () => {
  const ui = setup();
  await ui.authChange('SIGNED_IN', { user: { id: 'a', email: 'a@example.test' } });
  ui.setGettingStartedError({ message: 'unavailable' });
  const checkbox = ui.get('getting-started-entry');
  checkbox.checked = true;
  await checkbox.handlers.change();
  assert.equal(checkbox.checked, false);
  assert.equal(checkbox.disabled, false);
  assert.match(ui.get('getting-started-status').textContent, /could not save/i);
  assert.equal(ui.gettingStartedRows.length, 0);
});

test('getting-started read failures disable editing and offer retry', async () => {
  let fail = true;
  const ui = setup('', [], {
    gettingStartedRead: async () => fail ? { data: null, error: { message: 'unavailable' } } : { data: [], error: null },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'a', email: 'a@example.test' } });
  assert.equal(ui.get('getting-started-entry').disabled, true);
  assert.equal(ui.get('getting-started-retry').hidden, false);
  fail = false;
  ui.get('getting-started-retry').handlers.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('getting-started-entry').disabled, false);
  assert.equal(ui.get('getting-started-retry').hidden, true);
});

test('a late progress read cannot expose another account’s checklist', async () => {
  let resolveA;
  const ui = setup('', [], {
    gettingStartedRead: userId => userId === 'a'
      ? new Promise(resolve => { resolveA = resolve; })
      : Promise.resolve({ data: [], error: null }),
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'a', email: 'a@example.test' } });
  await ui.authChange('SIGNED_IN', { user: { id: 'b', email: 'b@example.test' } });
  resolveA({ data: [{ step: 'privacy', completed: true }], error: null });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('getting-started-privacy').checked, false);
  assert.equal(ui.get('getting-started-privacy').disabled, false);
});

test('combined search deduplicates results from both scopes', async () => {
  const ui = setup('', [], {
    fetch: async (_path, request) => ({ ok: true, headers: { get: () => 'application/json' },
      async json() {
        const { broker: scope, broker_group } = JSON.parse(request.body);
        return { broker_group, results: [
          { title: 'Same match', url: 'https://example.test/person', snippet: '' },
          { title: scope, url: `https://${scope}.example.test/person`, snippet: '' },
        ] };
      } }),
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('search-name').value = 'Example Person';
  ui.get('search-broker').value = 'both';
  ui.get('search-consent').checked = true;
  await ui.submit('search-form');
  assert.equal(ui.get('search-other-results').children.length, 0);
  assert.match(ui.get('search-status').textContent, /3 results without the name hidden/);
});

test('search keeps name-related links and hides unrelated pages', async () => {
  const ui = setup('', [], {
    fetch: async () => ({ ok: true, headers: { get: () => 'application/json' },
      async json() { return { results: [
        { title: 'Who lives on Maple Ave', url: 'https://spokeo.com/street', snippet: 'Jane Doe and others', broker_domain: 'spokeo.com' },
        { title: 'Jane M. Doe in Example City', url: 'https://example.test/person/1', snippet: '' },
        { title: 'Person listing', url: 'https://example.test/person/jane-doe', snippet: '' },
        { title: 'Jane Doreen', url: 'https://example.test/person/other', snippet: '' },
      ] }; } }),
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('search-name').value = 'Jane Doe';
  ui.get('search-broker').value = 'web';
  ui.get('search-consent').checked = true;
  await ui.submit('search-form');
  assert.equal(ui.get('search-results').children.length, 2);
  assert.equal(ui.get('search-mentions-results').children.length, 1);
  assert.equal(ui.get('search-other-results').children.length, 0);
  assert.equal(ui.get('search-mentions').hidden, false);
  assert.equal(ui.get('search-other').hidden, true);
  assert.equal(ui.get('search-mentions-results').children[0].children.some(child => child.textContent === 'Review in checklist'), false);
  assert.match(ui.get('search-status').textContent, /2 results with the name.*1 with the name in a snippet; 1 result without the name hidden/);
  assert.match(ui.get('search-mentions-summary').textContent, /1 result mentioning/);
  await ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('search-results').children.length, 0);
  assert.equal(ui.get('search-mentions-results').children.length, 0);
  assert.equal(ui.get('search-other-results').children.length, 0);
  assert.equal(ui.get('search-mentions').hidden, true);
  assert.equal(ui.get('search-other').hidden, true);
});


test('manual search keeps extra details local and never shows a shared-address relative as a match', async () => {
  let sent;
  const ui = setup('', [], {
    fetch: async (_path, request) => {
      sent = JSON.parse(request.body);
      return { ok: true, headers: { get: () => 'application/json' }, async json() { return { results: [
        { title: 'Alex Example', url: 'https://spokeo.com/Alex-Example', snippet: '123 Maple Street', broker_domain: 'spokeo.com' },
        { title: 'Sam Example', url: 'https://spokeo.com/Sam-Example', snippet: '123 Maple Street', broker_domain: 'spokeo.com' },
      ] }; } };
    },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('search-name').value = 'Alex Example';
  ui.get('search-address').value = '123 Maple Street';
  ui.get('search-birthday').value = '1990-01-02';
  ui.get('search-phone').value = '555-0100';
  ui.get('search-broker').value = 'web';
  ui.get('search-consent').checked = true;
  await ui.submit('search-form');
  assert.equal('address' in sent, false);
  assert.equal('birthday' in sent, false);
  assert.equal('phone' in sent, false);
  assert.equal(ui.get('search-results').children.length, 1);
  assert.ok(ui.get('search-results').children[0].children.some(child => /extra detail.*does not verify identity/i.test(child.textContent)));
  assert.equal(ui.get('search-other-results').children.length, 0);
  assert.match(ui.get('search-status').textContent, /1 result without the name hidden/);
});

test('breach results and entered address are cleared on sign-out', async () => {
  const ui = setup('', [], {
    featureFetch: true,
    fetch: async path => ({ ok: true, headers: { get: () => 'application/json' },
      async json() {
        if (path === '/api/features') return { breach_monitoring: true };
        if (path === '/api/breach/list') return { worker_available: true, addresses: [
          { id: 'id', email: 'person@example.test', status: 'pending', breaches: [] },
        ] };
        throw new Error('Unexpected request');
      } }),
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  await ui.get('breach-refresh').handlers.click();
  assert.equal(ui.get('breach-results').children.length, 1);
  ui.get('breach-email').value = 'person@example.test';
  await ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('breach-results').children.length, 0);
  assert.equal(ui.get('breach-email').value, '');
  assert.equal(ui.get('breach-card').hidden, true);
});

test('public search requires consent and distinguishes listed brokers from other sites', async () => {
  const calls = [];
  const ui = setup('', [], {
    fetch: async (path, request) => {
      calls.push([path, JSON.parse(request.body)]);
      return { ok: true, headers: { get: () => 'application/json' },
        async json() { return { results: [
          { title: 'Other site', url: 'https://linkedin.com/person', snippet: 'Unverified', broker_domain: null },
          { title: 'Example Person listing', url: 'https://www.spokeo.com/person', snippet: 'Unverified', broker_domain: 'spokeo.com' },
          { title: 'Lookalike', url: 'https://spokeo.com.evil.test/person', snippet: '', broker_domain: 'spokeo.com' },
        ] }; } };
    },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  ui.get('search-name').value = 'Example Person';
  ui.get('search-place').value = 'Example City';
  ui.get('search-state').value = 'CA';
  ui.get('search-address').value = '123 Example St';
  ui.get('search-birthday').value = '1990-01-02';
  ui.get('search-phone').value = '555-0100';
  ui.get('search-broker').value = 'web';
  ui.get('search-consent').checked = true;
  await ui.submit('search-form');
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], '/api/search');
  assert.equal(calls[0][1].broker, 'web');
  assert.equal(calls[0][1].place, 'Example City CA');
  assert.equal('address' in calls[0][1], false);
  assert.equal('birthday' in calls[0][1], false);
  assert.equal('phone' in calls[0][1], false);
  assert.equal(ui.get('search-name').value, '');
  assert.equal(ui.get('search-phone').value, '');
  assert.equal(ui.get('search-consent').checked, false);
  assert.equal(ui.get('search-other-results').children.length, 0);
  const brokerRow = ui.get('search-results').children[0];
  assert.ok(brokerRow.children.some(child => child.textContent.includes('Site on our broker search list')));
  brokerRow.children.find(child => child.textContent === 'Review in checklist').handlers.click();
  assert.equal(ui.get('broker').value, 'Spokeo');
  assert.equal(ui.get('listing').value, 'https://www.spokeo.com/person');
  assert.equal(ui.get('optout').value, '');
  assert.equal(ui.rows.length, 0);
  assert.match(ui.get('entries-status').textContent, /Verify/);
});

test('unsolicited token links are removed before the PKCE client starts', () => {
  const ui = setup('?signup=1', [], { hash: '#access_token=attacker&refresh_token=attacker&type=recovery' });
  assert.equal(ui.location.hash, '');
  assert.equal(ui.location.search, '?signup=1');
  assert.equal(ui.clientOptions.auth.flowType, 'pkce');
  assert.equal(ui.clientOptions.auth.detectSessionInUrl, true);
  assert.match(ui.get('auth-status').textContent, /no longer supported/);
});

test('a callback without a matching verifier gives recovery guidance and clears the code', () => {
  const ui = setup('?code=unverified&sb_flow_id=flow');
  ui.authChange('INITIAL_SESSION', null);
  assert.equal(ui.location.search, '');
  assert.match(ui.get('auth-status').textContent, /same browser and device/);
});

test('enrolled users must complete the authenticator challenge before the dashboard or recovery opens', async () => {
  let level = 'aal1';
  let ui;
  const calls = [];
  const mfa = {
    async getAuthenticatorAssuranceLevel() { return { data: { currentLevel: level, nextLevel: 'aal2' }, error: null }; },
    async listFactors() { return { data: { all: [{ id: 'factor', status: 'verified', factor_type: 'totp' }] }, error: null }; },
    async challengeAndVerify(values) {
      calls.push(values);
      if (values.code === '000000') return { error: { message: 'invalid' } };
      level = 'aal2';
      await ui.authChange('MFA_CHALLENGE_VERIFIED', { user: { id: 'alice' } });
      return { error: null };
    },
  };
  ui = setup('', [], { mfa });
  await ui.authChange('PASSWORD_RECOVERY', { user: { id: 'alice' } });
  assert.equal(ui.get('recovery').hidden, true);
  assert.equal(ui.get('private').hidden, true);
  assert.equal(ui.get('mfa-auth').hidden, false);
  ui.get('mfa-challenge-code').value = '000000';
  await ui.submit('mfa-challenge-form');
  assert.match(ui.get('mfa-auth-status').textContent, /failed/i);
  assert.equal(ui.get('recovery').hidden, true);
  ui.get('mfa-challenge-code').value = '123456';
  await ui.submit('mfa-challenge-form');
  assert.equal(calls[1].factorId, 'factor');
  assert.equal(ui.get('mfa-auth').hidden, true);
  assert.equal(ui.get('recovery').hidden, false);
  assert.equal(ui.get('mfa-challenge-code').value, '');
});

test('authenticator setup and removal require verification and clear the setup secret', async () => {
  let factors = [];
  let ui;
  const mfa = {
    async getAuthenticatorAssuranceLevel() { return { data: { currentLevel: 'aal1', nextLevel: 'aal1' }, error: null }; },
    async listFactors() { return { data: { all: factors }, error: null }; },
    async enroll() {
      factors = [{ id: 'new-factor', status: 'unverified', factor_type: 'totp' }];
      return { data: { id: 'new-factor', totp: { secret: 'private-test-key', qr_code: 'data:image/svg+xml;utf-8,<svg/>' } }, error: null };
    },
    async challengeAndVerify({ factorId, code }) {
      assert.equal(factorId, 'new-factor');
      assert.equal(code, '123456');
      factors = [{ id: 'new-factor', status: 'verified', factor_type: 'totp' }];
      return { error: null };
    },
    async unenroll({ factorId }) {
      assert.equal(factorId, 'new-factor');
      factors = [];
      return { error: null };
    },
  };
  ui = setup('', [], { mfa, hash: '#account' });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  assert.equal(ui.get('mfa-enable').hidden, false);
  await ui.get('mfa-enable').handlers.click({ currentTarget: ui.get('mfa-enable') });
  assert.equal(ui.get('mfa-enrollment').hidden, false);
  assert.equal(ui.get('mfa-secret').textContent, 'private-test-key');
  ui.get('mfa-enroll-code').value = '123456';
  await ui.submit('mfa-enroll-form');
  assert.equal(ui.get('mfa-secret').textContent, '');
  assert.equal(ui.get('mfa-enabled').hidden, false);
  await ui.get('mfa-disable').handlers.click({ currentTarget: ui.get('mfa-disable') });
  assert.equal(ui.get('mfa-enable').hidden, false);
});

test('security check errors and stale checks cannot reveal an account', async () => {
  let complete;
  const mfa = {
    getAuthenticatorAssuranceLevel() { return new Promise(resolve => { complete = resolve; }); },
    async listFactors() { return { data: { all: [] }, error: null }; },
  };
  const ui = setup('', [], { mfa });
  const pending = ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  assert.equal(ui.get('private').hidden, true);
  await ui.authChange('SIGNED_OUT', null);
  complete({ data: { currentLevel: 'aal1', nextLevel: 'aal1' }, error: null });
  await pending;
  assert.equal(ui.get('private').hidden, true);
  const failure = setup('', [], { mfa: { ...mfa, async getAuthenticatorAssuranceLevel() { throw new Error('offline'); } } });
  await failure.authChange('SIGNED_IN', { user: { id: 'alice' } });
  assert.equal(failure.get('private').hidden, true);
  assert.equal(failure.get('mfa-retry').hidden, false);
});

test('legacy tokens without an assurance claim are treated as AAL1', async () => {
  const mfa = {
    async getAuthenticatorAssuranceLevel() { return { data: { currentLevel: null, nextLevel: null }, error: null }; },
    async listFactors() { return { data: { all: [] }, error: null }; },
  };
  const ui = setup('', [], { mfa });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  assert.equal(ui.get('private').hidden, false);

  mfa.getAuthenticatorAssuranceLevel = async () => ({ data: { currentLevel: null, nextLevel: 'aal2' }, error: null });
  mfa.listFactors = async () => ({ data: { all: [{ id: 'factor', status: 'verified', factor_type: 'totp' }] }, error: null });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  assert.equal(ui.get('private').hidden, true);
  assert.equal(ui.get('mfa-auth').hidden, false);
});

test('shared mailbox requests require review and confirmation before sending', async () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  assert.ok(html.indexOf('id="private"') < html.indexOf('id="shared-form"'));
  assert.ok(html.indexOf('id="shared-form"') < html.indexOf('id="pip-tools"'));
  assert.match(html, /href="#pip-requests"[^>]*>Requests<\/a>/);
  assert.match(html, /To request Spokeo assistance by email/);
  assert.match(html, /nothing is sent until you select Confirm and send/);
  const calls = [];
  let state = null;
  let ui;
  const draft = { from: 'pip@pryvate.me', to: 'privacyrequest@whitepages.com', subject: 'Privacy request', body: 'Private request' };
  const fetch = async (path, request) => {
    calls.push([path, JSON.parse(request.body)]);
    let data;
    if (path === '/api/shared/list') data = { requests: state ? [{ id: 'request', broker: 'whitepages', checklist_id: 'entry', state, due_at: '2026-01-15', ...(state === 'waiting' ? { listing_hint: 'not_found', listing_checked_at: '2026-01-04' } : {}) }] : [], monitor_available: true, listing_monitor_available: true };
    if (path === '/api/shared/prepare') { state = 'prepared'; data = { id: 'request', draft }; }
    if (path === '/api/shared/send') {
      state = 'waiting';
      ui.rows[0].status = 'submitted';
      data = { message: 'Mailcow accepted the request.', checklist_updated: true };
    }
    if (path === '/api/shared/reply') data = { replies: [{ from: 'Whitepages', subject: 'Reply', date: 'Mon, 01 Jan 2026 00:00:00 +0000',
      body: '<script>not executable</script>Reply text', truncated: false, attachments_omitted: true }] };
    if (path === '/api/shared/state-rejection') data = { routing: { guidance: 'State-based rejection recorded.',
      url: 'https://www.whitepages.com/privacy/consumer-rights' } };
    return { ok: true, headers: { get: () => 'application/json' }, async json() { return data; } };
  };
  ui = setup('', [{ id: 'entry', broker: 'Whitepages', listing_url: 'https://whitepages.com/name/Example/Place', status: 'not started', optout_url: 'https://whitepages.com/' }], { fetch });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('private').hidden, false);
  ui.setHash('#account');
  assert.equal(ui.get('private').hidden, true);
  ui.setHash('#pip-requests');
  assert.equal(ui.get('private').hidden, false);
  assert.equal(ui.get('pip-requests').scrolledIntoView, true);
  await ui.get('shared-show').handlers.click();
  ui.get('shared-entry').value = 'entry';
  ui.get('shared-name').value = 'Jane Example';
  ui.get('shared-consent').checked = true;
  await ui.submit('shared-form');
  assert.equal(calls.at(-1)[0], '/api/shared/prepare');
  assert.equal(calls.at(-1)[1].consent, true);
  assert.match(ui.get('shared-preview').textContent, /Private request/);
  assert.equal(calls.some(([path]) => path === '/api/shared/send'), false);
  await ui.get('shared-send').handlers.click();
  assert.deepEqual(calls.find(([path]) => path === '/api/shared/send')[1], { id: 'request', confirm: true });
  assert.match(ui.get('shared-status').textContent, /accepted/);
  assert.match(ui.get('shared-requests').children[0].children[0].textContent, /removal is not verified/);
  const controls = ui.get('entries').children[0].children.find(child => child.className === 'entry-controls');
  assert.equal(controls.children[0].value, 'submitted');
  assert.equal(ui.get('shared-send').hidden, true);
  state = 'review';
  await ui.get('shared-show').handlers.click();
  const request = ui.get('shared-requests').children[0];
  const viewReply = request.children.find(child => child.textContent === 'View reply');
  assert.ok(viewReply);
  await viewReply.handlers.click();
  const replyPanel = request.children.find(child => child.id === 'div');
  assert.ok(replyPanel);
  assert.match(replyPanel.children.find(child => child.id === 'pre').textContent, /<script>not executable<\/script>/);
  assert.equal(replyPanel.children.some(child => /Attachments were omitted/.test(child.textContent)), true);
  const recordRejection = replyPanel.children.find(child => child.textContent === 'Record state-based rejection');
  const stateLabel = replyPanel.children.find(child => /State where you lived/.test(child.textContent));
  assert.equal(stateLabel.children[0].value, '');
  stateLabel.children[0].value = ' ca ';
  await recordRejection.handlers.click();
  assert.deepEqual(calls.at(-1), ['/api/shared/state-rejection', { id: 'request', confirm: true, state: 'CA' }]);
  assert.match(ui.get('shared-status').textContent, /No email was sent/);
  await viewReply.handlers.click();
  assert.equal(replyPanel.hidden, true);
  ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('shared-preview').textContent, '');
  assert.equal(ui.get('shared-requests').children.length, 0);
});

test('Spokeo handoff requires review and leaves submission and verification to the user', async () => {
  const ui = setup('', [
    { id: 'entry', broker: 'Spokeo', listing_url: 'https://www.spokeo.com/Jane-Example/Chicago/IL/p12345678?tracking=1',
      status: 'not started', optout_url: 'https://www.spokeo.com/optout' },
    { id: 'invalid', broker: 'Spokeo', listing_url: 'https://spokeo.com.evil.example/a/b/c/p123',
      status: 'not started', optout_url: 'https://www.spokeo.com/optout' },
  ]);
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  const entries = ui.get('entries').children;
  const review = entries[0].children.find(child => child.className === 'spokeo-review');
  assert.ok(review);
  const listing = review.children.find(child => child.textContent === 'Review listing on Spokeo');
  assert.equal(listing.href, 'https://www.spokeo.com/Jane-Example/Chicago/IL/p12345678');
  assert.equal(listing.rel, 'noopener noreferrer');
  assert.match(review.children.find(child => child.textContent.startsWith('After opening')).textContent, /CAPTCHA.*confirmation email/);
  const label = review.children.find(child => child.className === 'check');
  const consent = label.children[0];
  const formLink = review.children.find(child => child.textContent === 'Continue to Spokeo’s official form');
  assert.equal(formLink.hidden, true);
  assert.equal(formLink.href, 'https://www.spokeo.com/optout');
  assert.equal(formLink.rel, 'noopener noreferrer');
  consent.checked = true;
  consent.handlers.change();
  assert.equal(formLink.hidden, false);
  consent.checked = false;
  consent.handlers.change();
  assert.equal(formLink.hidden, true);
  assert.equal(ui.rows[0].status, 'not started');
  assert.equal(entries[1].children.some(child => child.className === 'spokeo-review'), false);
  assert.match(entries[1].children.at(-1).textContent, /valid Spokeo profile URL/);
  await ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('entries').children.length, 0);
});

test('shared mailbox offers supported entries with listings only', async () => {
  const entries = [
    { id: 'spokeo', broker: 'Spokeo', listing_url: 'https://spokeo.com/a/b/c/p123', status: 'not started', optout_url: 'https://spokeo.com/optout' },
    { id: 'whitepages', broker: 'Whitepages', listing_url: 'https://whitepages.com/name/Example/Place', status: 'not started', optout_url: 'https://whitepages.com/' },
    { id: 'other', broker: 'PeopleFinders', listing_url: 'https://peoplefinders.com/a', status: 'not started', optout_url: 'https://peoplefinders.com/' },
    { id: 'missing', broker: 'Spokeo', listing_url: '', status: 'not started', optout_url: 'https://spokeo.com/optout' },
  ];
  const fetch = async () => ({ ok: true, headers: { get: () => 'application/json' },
    async json() { return { requests: [], monitor_available: true, listing_monitor_available: true }; } });
  const ui = setup('', entries, { fetch });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  await ui.get('shared-show').handlers.click();
  assert.deepEqual(ui.get('shared-entry').children.slice(1).map(option => option.value), ['spokeo', 'whitepages']);
});

test('experimental controls follow authenticated capabilities and fail closed', async () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  for (const id of ['shared-nav', 'profile-card', 'weekly-card', 'pip-requests', 'connected-mail-card']) {
    assert.match(html, new RegExp(`<[^>]+id="${id}"[^>]*\\bhidden\\b`));
  }
  let resolveFeatures;
  const fetch = () => new Promise(resolve => { resolveFeatures = resolve; });
  const response = data => ({ ok: true, headers: { get: () => 'application/json' }, async json() { return data; } });
  const ui = setup('', [], { fetch, featureFetch: true });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('profile-card').hidden, true);
  resolveFeatures(response({ shared_mailbox: false, connected_mail: true }));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('profile-card').hidden, true);
  assert.equal(ui.get('pip-requests').hidden, true);
  assert.equal(ui.get('connected-mail-card').hidden, false);
  await ui.authChange('SIGNED_IN', { user: { id: 'bob', email: 'other@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('connected-mail-card').hidden, true);
  ui.authChange('SIGNED_OUT', null);
  resolveFeatures(response({ shared_mailbox: true, connected_mail: true }));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('profile-card').hidden, true);
  assert.equal(ui.get('connected-mail-card').hidden, true);
});

test('unavailable capability checks leave experimental controls hidden', async () => {
  const ui = setup('', [], { featureFetch: true, fetch: async () => { throw new Error('offline'); } });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('profile-card').hidden, true);
  assert.equal(ui.get('connected-mail-card').hidden, true);
  assert.match(ui.get('features-status').textContent, /temporarily unavailable/);
});

test('private Spokeo requests require review and clear private details on sign-out', async () => {
  const requests = [];
  const id = 'a'.repeat(32), rev = 'b'.repeat(32);
  const listing = 'https://www.spokeo.com/Example/City/CA/p12345678';
  let state = null;
  const ui = setup('', [], {
    featureFetch: true,
    setTimeout: (fn, delay) => delay ? 1 : fn(),
    fetch: async (path, request) => {
      const body = JSON.parse(request.body);
      requests.push([path, body]);
      const result = path === '/api/features' ? { private_browser: true }
        : path === '/api/private-browser/list' ? { jobs: state ? [{ id, state }] : [] }
          : path === '/api/private-browser/create' ? (state = 'review', { id, revision: rev })
            : path === '/api/private-browser/preview' ? { id, revision: rev, listing, email: 'person@example.test' }
              : path === '/api/private-browser/review' ? (state = 'ready', { state }) : {};
      return { ok: true, headers: { get: () => 'application/json' }, async json() { return result; } };
    },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('private-browser').hidden, false);
  ui.get('private-browser-listing').value = listing;
  ui.get('private-browser-email').value = 'person@example.test';
  ui.get('private-browser-verified').checked = true;
  ui.get('private-browser-authorized').checked = true;
  await ui.submit('private-browser-form');
  assert.match(ui.get('private-browser-preview').textContent, /person@example.test/);
  assert.equal(requests.filter(([path]) => path === '/api/private-browser/review').length, 0);
  await ui.get('private-browser-approve').handlers.click();
  assert.deepEqual(requests.find(([path]) => path === '/api/private-browser/review')[1],
    { id, revision: rev, approve: true });
  await ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('private-browser').hidden, true);
  assert.equal(ui.get('private-browser-preview').textContent, '');
});

test('browser assistance is owner-session gated and clears the view on sign-out', async () => {
  const requests = [];
  const frame = { id: 'session', sequence: 1, image: '/9j/', reason: 'challenge' };
  const ui = setup('', [], {
    featureFetch: true, setTimeout: (fn, delay) => delay ? 1 : fn(),
    fetch(path, request) {
      requests.push([path, JSON.parse(request.body)]);
      const result = path === '/api/features' ? { private_browser: true, private_takeover: true }
        : path === '/api/private-browser/list' ? { jobs: [{ id: 'job', state: 'running' }] }
          : path === '/api/private-browser/takeover' ? frame : {};
      return Promise.resolve({ ok: true, headers: { get: () => 'application/json' },
        async json() { return result; } });
    }
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'owner' } });
  await new Promise(resolve => setImmediate(resolve));
  const row = ui.get('private-browser-list').children[0];
  await row.children[0].handlers.click();
  assert.equal(ui.get('private-takeover').hidden, false);
  assert.equal(ui.get('private-takeover-image').src, 'data:image/jpeg;base64,/9j/');
  await ui.get('private-takeover-cancel').handlers.click();
  assert.deepEqual(requests.find(([path, body]) => path === '/api/private-browser/takeover' && body.action)[1],
    { id: 'job', session: 'session', sequence: 1, action: { type: 'cancel' } });
  assert.equal(ui.get('private-takeover').hidden, true);
  await ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('private-takeover-text').value, '');
});

test('browser assistance waits for a new frame before accepting another action', async () => {
  const timers = [], requests = [];
  let sequence = 1;
  const ui = setup('', [], {
    featureFetch: true, setTimeout: (fn, delay) => { if (delay) timers.push({ fn, delay }); else fn(); },
    fetch(path, request) {
      const body = JSON.parse(request.body);
      requests.push([path, body]);
      const result = path === '/api/features' ? { private_browser: true, private_takeover: true }
        : path === '/api/private-browser/list' ? { jobs: [{ id: 'job', state: 'running' }] }
          : path === '/api/private-browser/takeover'
            ? { id: 'session', sequence, image: '/9j/', reason: 'challenge' } : {};
      return Promise.resolve({ ok: true, headers: { get: () => 'application/json' },
        async json() { return result; } });
    }
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'owner' } });
  await ui.get('private-browser-list').children[0].children[0].handlers.click();
  await ui.get('private-takeover-refresh').handlers.click();
  const poll = timers.filter(timer => timer.delay === 2000).at(-1);
  assert.ok(poll);
  await poll.fn();
  await ui.get('private-takeover-refresh').handlers.click();
  assert.equal(requests.filter(([path, body]) => path.endsWith('/takeover') && body.action).length, 1);
  sequence = 2;
  await timers.filter(timer => timer.delay === 2000).at(-1).fn();
  await ui.get('private-takeover-refresh').handlers.click();
  assert.equal(requests.filter(([path, body]) => path.endsWith('/takeover') && body.action).length, 2);
});

for (const json of [true, false]) {
  test(`browser assistance backs off on ${json ? 'API' : 'edge'} rate limits`, async () => {
    const timers = [], requests = [];
    const ui = setup('', [], {
      featureFetch: true, setTimeout: (fn, delay) => { if (delay) timers.push({ fn, delay }); else fn(); },
      fetch(path, request) {
        const body = JSON.parse(request.body);
        requests.push([path, body]);
        if (path.endsWith('/takeover') && body.action) {
          return Promise.resolve({ ok: false, status: 429,
            headers: { get: () => json ? 'application/json' : 'text/html' },
            async json() { return { error: 'Too many requests' }; } });
        }
        const result = path === '/api/features' ? { private_browser: true, private_takeover: true }
          : path === '/api/private-browser/list' ? { jobs: [{ id: 'job', state: 'running' }] }
            : { id: 'session', sequence: 1, image: '/9j/', reason: 'challenge' };
        return Promise.resolve({ ok: true, headers: { get: () => 'application/json' },
          async json() { return result; } });
      }
    });
    await ui.authChange('SIGNED_IN', { user: { id: 'owner' } });
    await ui.get('private-browser-list').children[0].children[0].handlers.click();
    const before = timers.length;
    await ui.get('private-takeover-refresh').handlers.click();
    assert.equal(timers.slice(before).at(-1).delay, 15000);
    assert.match(ui.get('private-takeover-status').textContent, /Waiting before checking/);
    await ui.get('private-takeover-refresh').handlers.click();
    assert.equal(requests.filter(([path, body]) => path.endsWith('/takeover') && body.action).length, 1);
  });
}

test('mock browser queue is capability-gated and submits an owner review decision', async () => {
  const requests = [];
  let jobs = [{ id: 'a'.repeat(32), state: 'awaiting_review', outcome: null, created_at: 1 }];
  const ui = setup('', [], {
    featureFetch: true,
    setTimeout: (fn, delay) => delay ? 1 : fn(),
    fetch: async (path, request) => {
      requests.push([path, request]);
      const body = JSON.parse(request.body);
      const result = path === '/api/features' ? { browser_queue: true }
        : path === '/api/browser-jobs/list' ? { jobs }
          : path === '/api/browser-jobs/review' ? { state: body.approve ? 'approved' : 'rejected' }
            : { error: 'Unexpected request' };
      return { ok: true, headers: { get: () => 'application/json' }, async json() { return result; } };
    }
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'user-id', email: 'person@example.test' } });
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(ui.get('browser-jobs').hidden, false);
  assert.ok(ui.get('browser-jobs-list').children.length, JSON.stringify(requests.map(([path]) => path)));
  assert.match(ui.get('browser-jobs-list').children[0].textContent, /Ready for your review/);
  const approve = ui.get('browser-jobs-list').children[0].children[0].children[0];
  await approve.handlers.click({ currentTarget: approve });
  const decision = requests.find(([path]) => path === '/api/browser-jobs/review');
  assert.equal(decision[1].body, JSON.stringify({ id: 'a'.repeat(32), approve: true }));
});

test('terminal mock runs can be dismissed but active runs cannot', async () => {
  const requests = [];
  let jobs = [
    { id: 'a'.repeat(32), state: 'completed', outcome: 'mock_request_received', created_at: 1 },
    { id: 'b'.repeat(32), state: 'running', outcome: null, created_at: 2 },
  ];
  const ui = setup('', [], {
    featureFetch: true,
    setTimeout: (fn, delay) => delay ? 1 : fn(),
    fetch: async (path, request) => {
      requests.push([path, request]);
      const body = JSON.parse(request.body);
      const result = path === '/api/features' ? { browser_queue: true }
        : path === '/api/browser-jobs/list' ? { jobs }
          : path === '/api/browser-jobs/dismiss'
            ? (jobs = jobs.filter(job => job.id !== body.id), { dismissed: true })
            : { error: 'Unexpected request' };
      return { ok: true, headers: { get: () => 'application/json' }, async json() { return result; } };
    }
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'user-id', email: 'person@example.test' } });
  await new Promise(resolve => setTimeout(resolve, 10));
  const rows = ui.get('browser-jobs-list').children;
  assert.match(rows[0].textContent, /Mock request received/);
  assert.equal(rows[0].children[0].textContent, 'Dismiss');
  assert.match(rows[1].textContent, /Pip is running/);
  assert.equal(rows[1].children.length, 0);
  await rows[0].children[0].handlers.click();
  assert.deepEqual(JSON.parse(requests.find(([path]) => path === '/api/browser-jobs/dismiss')[1].body), { id: 'a'.repeat(32) });
  assert.equal(ui.get('browser-jobs-list').children.length, 1);
  assert.match(ui.get('browser-jobs-list').children[0].textContent, /Pip is running/);
});

test('matching profile can be saved, used for a consented search, and deleted', async () => {
  const calls = [];
  let saved = null;
  const fetch = async (path, request) => {
    const body = JSON.parse(request.body);
    calls.push([path, body]);
    let data;
    if (path === '/api/shared/profile/save') { saved = body.profile; data = { message: 'Matching profile saved.' }; }
    if (path === '/api/shared/profile/get') data = { profile: saved };
    if (path === '/api/shared/profile/delete') { saved = null; data = { message: 'Matching profile deleted.' }; }
    return { ok: true, headers: { get: () => 'application/json' }, async json() { return data; } };
  };
  const ui = setup('', [], { fetch });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  ui.get('profile-names').value = 'Example Person\nFormer Name';
  ui.get('profile-locations').value = 'Example City';
  ui.get('profile-addresses').value = '123 Private Street';
  ui.get('profile-consent').checked = true;
  await ui.submit('profile-form');
  assert.equal(calls[0][0], '/api/shared/profile/save');
  assert.equal(calls[0][1].consent, true);
  assert.deepEqual(calls[0][1].profile.addresses, ['123 Private Street']);
  ui.get('profile-names').value = '';
  await ui.get('profile-show').handlers.click();
  assert.equal(ui.get('profile-names').value, 'Example Person\nFormer Name');
  ui.get('profile-search').handlers.click();
  assert.equal(ui.get('search-name').value, 'Example Person');
  assert.equal(ui.get('search-place').value, 'Example City');
  assert.equal(ui.get('search-consent').checked, false);
  assert.equal(calls.length, 2);
  await ui.get('profile-delete').handlers.click();
  assert.equal(saved, null);
  assert.equal(ui.get('profile-addresses').value, '');
  ui.get('profile-names').value = 'Private Name';
  ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('profile-names').value, '');
});

test('weekly search requires separate consent and clears results on stop and sign-out', async () => {
  const calls = [];
  let enabled = false;
  const ui = setup('', [], {
    featureFetch: true,
    fetch: async (path, request) => {
      const body = JSON.parse(request.body);
      calls.push([path, body]);
      let data;
      if (path === '/api/features') data = { shared_mailbox: true, weekly_search: true };
      if (path === '/api/shared/weekly/enable') { enabled = true; data = {}; }
      if (path === '/api/shared/weekly/disable') { enabled = false; data = {}; }
      if (path === '/api/shared/weekly/get') data = {
        enabled, worker_available: true, next_at: '2026-01-08', status: 'complete',
        results: enabled ? [{ title: 'Possible listing', url: 'https://example.test/listing', snippet: 'Check it' }] : [],
      };
      return { ok: true, headers: { get: () => 'application/json' }, async json() { return data; } };
    },
  });

  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  ui.get('profile-names').value = 'Example Person';
  ui.get('profile-birthday').value = '1980-03-04';
  await ui.get('weekly-enable').handlers.click();
  assert.equal(calls.some(([path]) => path.endsWith('/enable')), false);
  ui.get('weekly-consent').checked = true;
  await ui.get('weekly-enable').handlers.click();
  const sent = calls.find(([path]) => path.endsWith('/enable'))[1];
  assert.equal(sent.consent, true);
  assert.equal(sent.profile.birthday, '1980-03-04');
  assert.equal(ui.get('weekly-results').children.length, 1);
  await ui.get('weekly-disable').handlers.click();
  assert.equal(ui.get('weekly-results').children.length, 0);
  await ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('profile-birthday').value, '');
  assert.equal(ui.get('weekly-card').hidden, true);
});

test('supported checklist entries lead to a fresh request review, not a send', async () => {
  const entries = [{ id: 'listing-1', broker: 'Whitepages', listing_url: 'https://whitepages.com/name/example',
    optout_url: 'https://whitepages.com/privacy', status: 'not started' }];
  const ui = setup('', entries);
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  ui.get('shared-consent').checked = true;
  const button = ui.get('entries').children[0].children.find(child => child.textContent === 'Review request with Pip');
  button.handlers.click();
  assert.equal(ui.get('shared-entry').value, 'listing-1');
  assert.equal(ui.get('shared-consent').checked, false);
  assert.equal(ui.get('shared-send').hidden, true);
  assert.match(ui.get('shared-status').textContent, /Confirm this listing/);
});

test('suppression routing opens a manual handoff and never prepares an email', async () => {
  const calls = [];
  const ui = setup('', [], {
    fetch: async (path, request) => {
      calls.push([path, JSON.parse(request.body)]);
      return { ok: true, headers: { get: () => 'application/json' }, async json() {
        return { routing: { route: 'SUPPRESSION_FLOW', guidance: 'Use the official process.',
          url: 'https://www.spokeo.com/optout' } };
      } };
    },
  });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  ui.get('shared-state').value = 'il';
  ui.get('shared-consent').checked = true;
  await ui.submit('shared-form');
  assert.equal(calls[0][1].state, 'IL');
  assert.equal(ui.get('shared-send').hidden, true);
  assert.match(ui.get('shared-status').textContent, /No email was prepared/);
  assert.equal(ui.get('shared-routing').children[1].href, 'https://www.spokeo.com/optout');
});

test('connecting a mailbox requires consent and binds authorization to the signed-in user', async () => {
  const calls = [];
  const fetch = async (path, request) => {
    calls.push([path, JSON.parse(request.body)]);
    const data = path === '/api/mail/list' ? { providers: ['google'], mailboxes: [] }
      : { provider: 'google', state: 'state', url: 'https://accounts.example/authorize' };
    return { ok: true, headers: { get: () => 'application/json' }, async json() { return data; } };
  };
  const ui = setup('', [], { fetch });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await ui.get('mail-manage').handlers.click();
  const button = ui.get('mail-google');
  await button.handlers.click({ currentTarget: button });
  assert.match(ui.get('mail-connect-status').textContent, /consent/);
  assert.equal(calls.length, 1);
  ui.get('mail-connect-consent').checked = true;
  await button.handlers.click({ currentTarget: button });
  assert.deepEqual(calls[1], ['/api/mail/start', { provider: 'google', consent: true }]);
  assert.equal(JSON.parse(ui.storage.get('pryvate-mail-oauth')).user, 'alice');
  assert.equal(ui.location.destination, 'https://accounts.example/authorize');
});

test('mailbox callback is removed from the URL and requires the initiating user', async () => {
  const calls = [];
  const fetch = async (path, request) => {
    calls.push([path, JSON.parse(request.body)]);
    return { ok: true, headers: { get: () => 'application/json' },
      async json() { return path === '/api/mail/list' ? { providers: ['google'], mailboxes: [] } : {}; } };
  };
  const storage = { 'pryvate-mail-oauth': JSON.stringify({ user: 'alice', provider: 'google', state: 'state' }) };
  const hash = '#mail-callback?provider=google&state=state&code=code';
  const ui = setup('', [], { fetch, storage, hash });
  assert.equal(ui.location.hash, '#account');
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls[0][0], '/api/mail/finish');
  assert.equal(ui.storage.has('pryvate-mail-oauth'), false);
  assert.match(ui.get('mail-connect-status').textContent, /automatic sending is not available/);
  const wrongUser = setup('', [], { fetch, storage, hash });
  await wrongUser.authChange('SIGNED_IN', { user: { id: 'bob', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(wrongUser.get('mail-connect-status').textContent, /account changed/);
  assert.equal(calls.filter(([path]) => path === '/api/mail/finish').length, 1);
});

test('a user links a selected sent conversation to a checklist entry without enabling sending', async () => {
  const calls = [];
  const fetch = async (path, request) => {
    calls.push([path, JSON.parse(request.body)]);
    const data = {
      '/api/mail/list': { providers: ['google'], mailboxes: [{ id: 'mailbox', provider: 'google', address: 'person@example.test' }] },
      '/api/mail/recent': { messages: [{ id: 'message', subject: 'Request', recipients: ['broker@example.test'], sent_at: '2026-01-01T12:00:00+00:00' }] },
      '/api/mail/link': { id: 'link', due_at: '2026-01-15T12:00:00+00:00' },
    }[path];
    return { ok: true, headers: { get: () => 'application/json' }, async json() { return data; } };
  };
  const ui = setup('', [{ id: 'entry', broker: 'Example', status: 'submitted', optout_url: 'https://example.test' }], { fetch });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  await ui.get('mail-manage').handlers.click();
  const recent = ui.get('mail-connections').children[0].children[1];
  await recent.handlers.click();
  ui.get('mail-link-entry').value = 'entry';
  const link = ui.get('mail-recent').children[0].children[0];
  await link.handlers.click();
  assert.deepEqual(calls.at(-1), ['/api/mail/link', { mailbox_id: 'mailbox', message_id: 'message',
    checklist_id: 'entry', mode: 'reminder', consent: true }]);
  assert.match(ui.get('mail-connect-status').textContent, /No notifications or monitoring yet/);
});

test('checking a linked conversation is explicit and reports a later message', async () => {
  const calls = [];
  let later = false;
  const fetch = async (path, request) => {
    calls.push([path, JSON.parse(request.body)]);
    const data = path === '/api/mail/linked'
      ? { links: [{ id: 'link', checklist_id: 'entry', state: 'pending', due_at: '2026-01-15T12:00:00+00:00' }] }
      : { later_message: later };
    return { ok: true, headers: { get: () => 'application/json' }, async json() { return data; } };
  };
  const ui = setup('', [{ id: 'entry', broker: 'Example', status: 'submitted', optout_url: 'https://example.test' }], { fetch });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  await ui.get('mail-links-show').handlers.click();
  const row = ui.get('mail-links').children[0];
  const check = row.children[1];
  await check.handlers.click();
  assert.deepEqual(calls.at(-1), ['/api/mail/check', { id: 'link' }]);
  assert.match(ui.get('mail-connect-status').textContent, /Automatic monitoring is not enabled/);
  later = true;
  await check.handlers.click();
  assert.equal(row.removed, true);
  assert.match(ui.get('mail-connect-status').textContent, /later message was found/);
});

test('automatic monitoring requires explicit per-link opt-in and can be stopped', async () => {
  const calls = [];
  const fetch = async (path, request) => {
    const body = JSON.parse(request.body);
    calls.push([path, body]);
    const data = path === '/api/mail/linked'
      ? { monitor_available: true, links: [{ id: 'link', checklist_id: 'entry', state: 'pending', due_at: '2026-01-15T12:00:00+00:00' }] }
      : path === '/api/mail/check' ? { later_message: false } : { monitor_enabled: body.enabled };
    return { ok: true, headers: { get: () => 'application/json' }, async json() { return data; } };
  };
  const ui = setup('', [{ id: 'entry', broker: 'Example', status: 'submitted', optout_url: 'https://example.test' }], { fetch });
  await ui.authChange('SIGNED_IN', { user: { id: 'alice', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  await ui.get('mail-links-show').handlers.click();
  const toggle = ui.get('mail-links').children[0].children[2];
  await toggle.handlers.click();
  assert.deepEqual(calls.at(-1), ['/api/mail/monitor', { id: 'link', enabled: true, consent: true }]);
  assert.equal(toggle.textContent, 'Stop monitoring');
  await ui.get('mail-links').children[0].children[1].handlers.click();
  assert.match(ui.get('mail-connect-status').textContent, /Automatic monitoring remains enabled/);
  await toggle.handlers.click();
  assert.deepEqual(calls.at(-1), ['/api/mail/monitor', { id: 'link', enabled: false, consent: false }]);
});

test('checklist filters and follow-up dates update the saved row and next step', async () => {
  const ui = setup('', [
    { id: 'a', broker: 'Example One', status: 'submitted', optout_url: 'https://example.test', follow_up_date: null },
    { id: 'b', broker: 'Other', status: 'not started', optout_url: 'https://example.test', follow_up_date: null },
  ]);
  await ui.authChange('SIGNED_IN', { user: { id: 'one', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(ui.get('next-step-detail').textContent, /Other/);
  ui.get('checklist-search').value = 'example';
  ui.get('checklist-search').handlers.input();
  const list = ui.get('entries');
  assert.equal(list.children.length, 1);
  const controls = list.children[0].children.at(-1);
  const date = controls.children[1].children[1];
  date.value = '2000-01-01';
  date.handlers.input();
  await controls.children[2].handlers.click();
  assert.equal(ui.rows[0].follow_up_date, '2000-01-01');
  assert.match(ui.get('next-step-detail').textContent, /Example One/);
  const updatedControls = list.children[0].children.at(-1);
  const updatedDate = updatedControls.children[1].children[1];
  updatedDate.value = '';
  updatedDate.handlers.input();
  await updatedControls.children[2].handlers.click();
  assert.equal(ui.rows[0].follow_up_date, null);
  assert.match(ui.get('next-step-detail').textContent, /Other/);
  ui.get('checklist-filter').value = 'removed';
  ui.get('checklist-filter').handlers.change();
  assert.match(list.children[0].textContent, /No brokers match/);
  ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('entries').children.length, 0);
  assert.equal(ui.get('checklist-search').value, '');
});

test('adding a checklist entry saves the optional follow-up date', async () => {
  const ui = setup();
  await ui.authChange('SIGNED_IN', { user: { id: 'one', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  ui.get('broker').value = 'Example';
  ui.get('optout').value = 'https://example.test/optout';
  ui.get('follow-up').value = '2026-12-01';
  await ui.submit('entry-form');
  assert.equal(ui.rows[0].follow_up_date, '2026-12-01');
});

test('progress chart follows status changes and clears on sign-out', async () => {
  const ui = setup('', [
    { id: 'a', broker: 'One', status: 'submitted', optout_url: 'https://example.test' },
    { id: 'b', broker: 'Two', status: 'not started', optout_url: 'https://example.test' },
  ]);
  await ui.authChange('SIGNED_IN', { user: { id: 'one', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('progress-chart').hidden, false);
  assert.equal(ui.get('progress-submitted').max, 2);
  assert.equal(ui.get('progress-submitted').value, 1);
  assert.equal(ui.get('progress-count-removed').textContent, '0');
  ui.get('checklist-search').value = 'One';
  ui.get('checklist-search').handlers.input();
  assert.equal(ui.get('progress-submitted').max, 2);
  const status = ui.get('entries').children[0].children.at(-1).children[0];
  status.value = 'removed';
  await status.handlers.change();
  assert.equal(ui.get('progress-submitted').value, 0);
  assert.equal(ui.get('progress-removed').value, 1);
  assert.equal(ui.get('progress-count-removed').textContent, '1');
  ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('progress-chart').hidden, true);
  assert.equal(ui.get('progress-removed').value, 0);
});

test('empty checklist shows guidance instead of an empty progress chart', async () => {
  const ui = setup();
  await ui.authChange('SIGNED_IN', { user: { id: 'one', email: 'person@example.test' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get('progress-chart').hidden, true);
  assert.match(ui.get('progress-message').textContent, /Add a broker/);
});

test('account settings validate passwords, report errors, and clear on sign-out', async () => {
  const ui = setup();
  await ui.authChange('SIGNED_IN', { user: { id: 'one', email: 'person@example.test' } });
  ui.setHash('#account');
  assert.equal(ui.get('account').hidden, false);
  assert.equal(ui.get('private').hidden, true);
  assert.equal(ui.get('account-email').textContent, 'person@example.test');
  assert.equal(ui.get('account-id').textContent, 'one');
  ui.get('account-password').value = 'example-password';
  ui.get('account-password-confirm').value = 'different-password';
  await ui.submit('account-password-form');
  assert.equal(ui.calls.length, 0);
  assert.match(ui.get('account-status').textContent, /do not match/);
  ui.get('account-password-confirm').value = 'example-password';
  ui.setUpdateError({ message: 'Please reauthenticate' });
  await ui.submit('account-password-form');
  assert.match(ui.get('account-status').textContent, /reauthenticate/);
  ui.setUpdateError(null);
  await ui.submit('account-password-form');
  assert.equal(ui.get('account-status').textContent, 'Password updated.');
  assert.equal(ui.get('account-password').value, '');
  ui.authChange('SIGNED_OUT', null);
  assert.equal(ui.get('account').hidden, true);
  assert.equal(ui.get('account-email').textContent, '');
  assert.equal(ui.get('account-id').textContent, '');
  assert.equal(ui.get('account-status').textContent, '');
});
