import { createClient } from '@supabase/supabase-js';
import { safeUrl, spokeoListingUrl } from './urls.js';
import { countStatuses, checklistStats } from './checklist-stats.js';
import { filterEntries, nextStep } from './checklist-view.js';
import { rejectImplicitCallback } from './auth-callback.js';
import './style.css';

const $ = id => document.getElementById(id);
const url = import.meta.env.VITE_SUPABASE_URL;
const key = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY;
const turnstileKey = import.meta.env.VITE_TURNSTILE_SITE_KEY;
const statuses = ['not started', 'submitted', 'removed', 'reappeared'];
let currentUser = null;
let revision = 0;
let recovering = false;
let viewRecovering = false;
let loadEntries = () => {};
let loadGettingStarted = () => {};
let loadFeatures = () => {};
let showDeletionCaptcha = () => {};
let loadBrowserJobs = () => {};
let browserJobTimer = null;
let privateJobTimer = null;
let privateBrowserDraft = null;
let privateTakeoverEnabled = false;
let privateTakeover = null;
let privateTakeoverTimer = null;
let lastSearch = null;
let dashboardCounts = null;
let checklistEntries = null;
let loadSequence = 0;
let gettingStartedSequence = 0;
const gettingStartedSteps = ['privacy', 'search', 'entry'];
let mailReadSequence = 0;
let sharedReadSequence = 0;
let sharedDraftId = null;
let profileSequence = 0;
let weeklySequence = 0;
let breachSequence = 0;
let featureSequence = 0;
let deletionClient = null;
const pendingEntries = new Set();
const dateDrafts = new Map();
let signupMode = new URLSearchParams(location.search).get('signup') === '1';
const onboardingKey = 'pryvate-signup-onboarding';
let mailCallback = null;
if (location.hash.startsWith('#mail-callback?')) {
  mailCallback = new URLSearchParams(location.hash.slice('#mail-callback?'.length));
  history.replaceState(null, '', location.pathname + location.search + '#account');
}
let handleMailCallback = () => {};

function message(id, text) { $(id).textContent = text; }
function syncOtherState(prefix) {
  const other = $(`${prefix}-state`).value === 'other';
  $(`${prefix}-state-other-label`).hidden = !other;
  if (!other) $(`${prefix}-state-other`).value = '';
}
function stateValue(prefix) {
  return $(`${prefix}-state`).value === 'other'
    ? $(`${prefix}-state-other`).value.trim() : $(`${prefix}-state`).value;
}
for (const prefix of ['onboarding', 'search']) {
  $(`${prefix}-state`).addEventListener('change', () => syncOtherState(prefix));
}

let passwordEstimator = null;
async function updatePasswordStrength() {
  const password = $('password').value;
  const email = $('email').value.trim();
  $('password-strength').hidden = !signupMode || !password;
  if (!signupMode || !password) {
    $('password-strength-bar').value = 0;
    message('password-strength-status', '');
    return;
  }
  $('password-strength-bar').value = 0;
  message('password-strength-status', 'Checking…');
  try {
    passwordEstimator ||= import('zxcvbn').then(module => module.default);
    const estimate = await passwordEstimator;
    if (!signupMode || $('password').value !== password || $('email').value.trim() !== email) return;
    const result = estimate(password, email ? [email, email.split('@')[0]] : []);
    $('password-strength-bar').value = result.score + 1;
    message('password-strength-status', ['Very weak', 'Weak', 'Fair', 'Good', 'Strong'][result.score]);
  } catch {
    passwordEstimator = null;
    if (!signupMode || $('password').value !== password || $('email').value.trim() !== email) return;
    $('password-strength-bar').value = 0;
    message('password-strength-status', 'Password strength estimate unavailable.');
  }
}
function setAuthMode(signup) {
  signupMode = signup;
  message('auth-title', signup ? 'Create your account' : 'Welcome to Pryvate');
  message('auth-description', signup ? 'Create an account to keep your privacy checklist in one place.' : 'Sign in to access your privacy dashboard.');
  message('auth-submit', signup ? 'Create account' : 'Sign in');
  message('signup', signup ? 'Already have an account? Sign in' : 'Create account');
  $('password').autocomplete = signup ? 'new-password' : 'current-password';
  $('password-confirm-label').hidden = !signup;
  $('password-confirm').required = signup;
  $('password-confirm').value = '';
  $('auth-form').hidden = false;
  $('signup-verification').hidden = true;
  $('reset').hidden = signup;
  message('auth-status', '');
  updatePasswordStrength();
}
function setAccountView() {
  const active = !!currentUser && !recovering;
  const account = active && location.hash === '#account';
  const fromAccount = !$('account').hidden;
  $('private').hidden = !active || account;
  $('account').hidden = !account;
  if (account && !$('account-delete-card').hidden) showDeletionCaptcha();
  if (active && fromAccount && !account) {
    const target = { '#checklist': 'checklist', '#pip-requests': 'pip-requests', '#pip-tools': 'pip-tools' }[location.hash];
    if (target) $(target).scrollIntoView();
  }
  $('dashboard-nav').querySelectorAll('a').forEach(a => {
    if ((account && a.hash === '#account') || (!account && a.hash === location.hash)) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
}
function renderStats(counts) {
  const stats = checklistStats(counts);
  for (const name of ['total', 'attention', 'submitted', 'removed']) {
    message(`stat-${name}`, stats === null ? '—' : String(stats[name]));
  }
  $('progress-chart').hidden = !stats || stats.total === 0;
  message('progress-message', !stats ? 'Your checklist progress is unavailable until it loads.' : stats.total === 0 ? 'Add a broker to see your progress here.' : '');
  for (const [status, id] of [['not started', 'not-started'], ['submitted', 'submitted'], ['removed', 'removed'], ['reappeared', 'reappeared']]) {
    const count = counts?.[status] || 0;
    const bar = $(`progress-${id}`);
    bar.max = stats?.total || 1;
    bar.value = count;
    message(`progress-count-${id}`, String(count));
  }
}
function setView(user) {
  const identityChanged = currentUser?.id !== user?.id;
  if (identityChanged || viewRecovering !== recovering) { revision++; pendingEntries.clear(); }
  viewRecovering = recovering;
  if (identityChanged) {
    lastSearch = null; dashboardCounts = null;
    $('signup-onboarding-form').reset();
    dateDrafts.clear();
    $('checklist-search').value = '';
    $('checklist-filter').value = 'all';
    $('account-password-form').reset();
    message('account-status', '');
    deletionClient = null;
    $('account-delete-form').reset();
    $('account-delete-code').value = '';
    $('account-delete-form').hidden = false;
    $('account-delete-mfa-form').hidden = true;
    $('account-delete-card').hidden = true;
    message('account-delete-status', '');
    message('mail-connect-status', '');
    mailReadSequence++;
    $('mail-connections').replaceChildren();
    $('mail-recent').replaceChildren();
    $('mail-links').replaceChildren();
    $('mail-link-entry').replaceChildren();
    sharedReadSequence++;
    profileSequence++;
    weeklySequence++;
    breachSequence++;
    featureSequence++;
    if (browserJobTimer) clearTimeout(browserJobTimer);
    browserJobTimer = null;
    if (privateJobTimer) clearTimeout(privateJobTimer);
    privateJobTimer = null;
    privateBrowserDraft = null;
    privateTakeoverEnabled = false;
    privateTakeover = null;
    if (privateTakeoverTimer) clearTimeout(privateTakeoverTimer);
    privateTakeoverTimer = null;
    $('private-takeover').hidden = true;
    $('private-takeover-image').removeAttribute('src');
    $('private-takeover-text').value = '';
    $('private-browser').hidden = true;
    $('private-browser-form').reset();
    $('private-browser-list').replaceChildren();
    $('private-browser-review').hidden = true;
    message('private-browser-preview', '');
    message('private-browser-status', '');
    $('browser-jobs').hidden = true;
    $('browser-jobs-list').replaceChildren();
    message('browser-jobs-status', '');
    for (const id of ['shared-nav', 'profile-card', 'weekly-card', 'breach-card', 'pip-requests', 'connected-mail-card']) $(id).hidden = true;
    message('features-status', '');
    sharedDraftId = null;
    $('shared-form').reset();
    $('shared-entry').replaceChildren();
    $('shared-requests').replaceChildren();
    message('shared-preview', ''); message('shared-status', '');
    $('shared-routing').replaceChildren();
    $('profile-form').reset();
    for (const id of ['profile-names', 'profile-locations', 'profile-addresses', 'profile-birthday', 'profile-phone']) $(id).value = '';
    $('profile-consent').checked = false;
    $('weekly-consent').checked = false;
    $('weekly-results').replaceChildren(); message('weekly-status', '');
    $('breach-form').reset(); $('breach-email').value = ''; $('breach-consent').checked = false;
    $('breach-results').replaceChildren(); message('breach-status', '');
    for (const id of ['weekly-enable', 'weekly-disable', 'weekly-refresh']) $(id).disabled = false;
    for (const id of ['profile-show', 'profile-save', 'profile-delete', 'profile-search']) $(id).disabled = false;
    message('profile-status', '');
    $('shared-send').hidden = true;
    $('mail-google').hidden = true; $('mail-microsoft').hidden = true;
    $('mail-connect-consent').checked = false;
    for (const id of ['search-form', 'mail-form', 'ask-form']) $(id).reset();
    syncOtherState('search');
    for (const id of ['search-status', 'mail-status', 'mail-result', 'ask-status', 'ask-result']) message(id, '');
    $('search-results').replaceChildren();
    $('search-mentions-results').replaceChildren();
    $('search-mentions').hidden = true;
    $('search-mentions').open = false;
    $('search-other-results').replaceChildren();
    $('search-other').hidden = true;
    $('search-other').open = false;
  }
  currentUser = user;
  gettingStartedSequence++;
  for (const step of gettingStartedSteps) {
    $(`getting-started-${step}`).checked = false;
    $(`getting-started-${step}`).disabled = true;
  }
  $('getting-started-retry').hidden = true;
  message('getting-started-status', user && !recovering ? 'Loading your progress…' : '');
  $('signup-onboarding').hidden = !user || recovering || localStorage.getItem(onboardingKey) !== user.email?.trim().toLowerCase();
  message('account-email', user?.email || '');
  message('account-id', user?.id || '');
  $('auth').hidden = !!user || recovering;
  setAccountView();
  $('recovery').hidden = !recovering;
  $('signout').hidden = !user;
  $('dashboard-nav').hidden = !user || recovering;
  $('landing-intro').hidden = !!user && !recovering;
  $('entries').replaceChildren();
  $('entry-form').reset();
  checklistEntries = null;
  loadSequence++;
  message('next-step-title', 'Getting your checklist ready');
  message('next-step-detail', user && !recovering ? 'Loading your next step…' : '');
  dashboardCounts = null;
  renderStats(null);
  message('entries-status', '');
  if (user && !recovering) { loadEntries(revision); loadGettingStarted(revision); loadFeatures(revision); handleMailCallback(); }
}
setAuthMode(signupMode);
window.addEventListener('hashchange', setAccountView);
function text(tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}
function link(label, value) {
  const href = safeUrl(value);
  if (!href) return text('span', `${label}: invalid URL`);
  const a = text('a', label);
  a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer';
  return a;
}

if (!url || !key) {
  message('auth-status', 'Account setup is incomplete. Contact the site administrator.');
  $('auth-form').hidden = true;
} else {
  const rejectedCallback = rejectImplicitCallback(location.href);
  if (rejectedCallback !== null) {
    history.replaceState(null, '', rejectedCallback);
    message('auth-status', 'This sign-in link is no longer supported. Request a new link in this browser.');
  }
  const supabase = createClient(url, key, {
    auth: { flowType: 'pkce', detectSessionInUrl: true }
  });
  let captchaToken = null;
  let captchaWidget = null;
  let deletionCaptchaToken = null;
  let deletionCaptchaWidget = null;
  let authBusy = false;
  let authRevision = 0;
  let enrollmentId = null;

  function clearEnrollment() {
    enrollmentId = null;
    $('mfa-enrollment').hidden = true;
    $('mfa-qr').removeAttribute('src');
    message('mfa-secret', '');
    $('mfa-enroll-code').value = '';
  }
  function showFactors(id, factors) {
    $(id).replaceChildren();
    factors.forEach((factor, index) => {
      const option = text('option', factor.friendly_name || `Authenticator ${index + 1}`);
      option.value = factor.id;
      $(id).append(option);
    });
    if (factors.length) $(id).value = factors[0].id;
  }
  async function refreshMfaSettings(viewRevision) {
    $('mfa-enable').hidden = true;
    $('mfa-enabled').hidden = true;
    message('mfa-settings-status', 'Checking two-factor authentication…');
    try {
      const { data, error } = await supabase.auth.mfa.listFactors();
      if (viewRevision !== revision) return;
      if (error || !data || !Array.isArray(data.all)) throw new Error('Factor lookup failed');
      const verified = data.all.filter(factor => factor.status === 'verified');
      if (verified.some(factor => factor.factor_type !== 'totp')) {
        return message('mfa-settings-status', 'This account has an unsupported authentication factor. Contact support before changing it.');
      }
      showFactors('mfa-settings-factor', verified);
      $('mfa-enabled').hidden = !verified.length;
      $('mfa-enable').hidden = !!verified.length;
      message('mfa-settings-status', verified.length ? 'Two-factor authentication is enabled.' : 'Two-factor authentication is not enabled.');
    } catch {
      if (viewRevision === revision) message('mfa-settings-status', 'Could not check two-factor authentication. Reload and try again.');
    }
  }
  async function checkMfa(session, checkRevision) {
    if (!session?.user) {
      $('mfa-auth').hidden = true;
      setView(null);
      return;
    }
    $('auth').hidden = true;
    $('recovery').hidden = true;
    $('mfa-auth').hidden = false;
    $('mfa-challenge-form').hidden = true;
    $('mfa-retry').hidden = true;
    message('mfa-auth-status', 'Checking account security…');
    try {
      if (typeof session.access_token !== 'string' || !session.access_token) throw new Error('Missing access token');
      const { data, error } = await supabase.auth.mfa.getAuthenticatorAssuranceLevel(session.access_token);
      if (checkRevision !== authRevision) return;
      if (error || !data || ![null, 'aal1', 'aal2'].includes(data.currentLevel) ||
          ![null, 'aal1', 'aal2'].includes(data.nextLevel)) throw new Error('Assurance check failed');
      const currentLevel = data.currentLevel || 'aal1';
      const nextLevel = data.nextLevel || 'aal1';
      if (currentLevel === 'aal1' && nextLevel === 'aal2') {
        const factors = await supabase.auth.mfa.listFactors();
        if (checkRevision !== authRevision) return;
        if (factors.error || !Array.isArray(factors.data?.all)) throw new Error('Factor lookup failed');
        const totp = factors.data.all.filter(factor => factor.status === 'verified' && factor.factor_type === 'totp');
        if (!totp.length) throw new Error('No supported verified factor');
        showFactors('mfa-challenge-factor', totp);
        $('mfa-challenge-form').hidden = false;
        message('mfa-auth-status', '');
        return;
      }
      $('mfa-auth').hidden = true;
      setView(session.user);
      if (!recovering) refreshMfaSettings(revision);
    } catch {
      if (checkRevision !== authRevision) return;
      $('mfa-retry').hidden = false;
      message('mfa-auth-status', 'Could not verify account security. Try again or sign out.');
    }
  }
  $('mfa-retry').addEventListener('click', async () => {
    const checkRevision = ++authRevision;
    try {
      const { data, error } = await supabase.auth.getSession();
      if (checkRevision !== authRevision) return;
      if (error) throw error;
      await checkMfa(data.session, checkRevision);
    } catch {
      if (checkRevision === authRevision) message('mfa-auth-status', 'Could not verify account security. Try again or sign out.');
    }
  });
  $('mfa-signout').addEventListener('click', async () => {
    const { error } = await supabase.auth.signOut();
    if (error) message('mfa-auth-status', `Could not sign out: ${error.message}`);
  });
  $('mfa-challenge-form').addEventListener('submit', async event => {
    event.preventDefault();
    const checkRevision = authRevision;
    const button = event.currentTarget.querySelector('button');
    button.disabled = true;
    message('mfa-auth-status', 'Verifying…');
    try {
      const { error } = await supabase.auth.mfa.challengeAndVerify({
        factorId: $('mfa-challenge-factor').value, code: $('mfa-challenge-code').value.trim(),
      });
      if (checkRevision !== authRevision) return;
      $('mfa-challenge-code').value = '';
      if (error) return message('mfa-auth-status', 'Verification failed. Check your code and try again.');
      message('mfa-auth-status', 'Verified. Opening your account…');
    } catch {
      if (checkRevision === authRevision) message('mfa-auth-status', 'Verification is unavailable. Try again.');
    } finally { button.disabled = false; }
  });
  $('mfa-enable').addEventListener('click', async event => {
    const viewRevision = revision;
    event.currentTarget.disabled = true;
    message('mfa-settings-status', 'Preparing authenticator setup…');
    try {
      const factors = await supabase.auth.mfa.listFactors();
      if (viewRevision !== revision) return;
      if (factors.error || !Array.isArray(factors.data?.all)) throw new Error('Factor lookup failed');
      if (factors.data.all.some(factor => factor.status === 'verified')) {
        await refreshMfaSettings(viewRevision);
        return;
      }
      for (const factor of factors.data.all.filter(factor => factor.status === 'unverified' && factor.factor_type === 'totp')) {
        const { error } = await supabase.auth.mfa.unenroll({ factorId: factor.id });
        if (viewRevision !== revision) return;
        if (error) throw error;
      }
      const { data, error } = await supabase.auth.mfa.enroll({ factorType: 'totp', friendlyName: 'Pryvate authenticator' });
      if (viewRevision !== revision) return;
      if (error || !data?.id || !data.totp?.secret || !data.totp.qr_code?.startsWith('data:image/svg+xml')) throw new Error('Enrollment failed');
      enrollmentId = data.id;
      $('mfa-qr').src = data.totp.qr_code;
      message('mfa-secret', data.totp.secret);
      $('mfa-enrollment').hidden = false;
      $('mfa-enable').hidden = true;
      message('mfa-settings-status', 'Confirm the code to finish setup.');
    } catch {
      if (viewRevision === revision) message('mfa-settings-status', 'Could not start authenticator setup. Try again.');
    } finally { event.currentTarget.disabled = false; }
  });
  $('mfa-enroll-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (!enrollmentId) return;
    const viewRevision = revision;
    const button = event.currentTarget.querySelector('button');
    button.disabled = true;
    try {
      const { error } = await supabase.auth.mfa.challengeAndVerify({
        factorId: enrollmentId, code: $('mfa-enroll-code').value.trim(),
      });
      $('mfa-enroll-code').value = '';
      if (viewRevision !== revision) return;
      if (error) return message('mfa-settings-status', 'Verification failed. Check your code and try again.');
      clearEnrollment();
      await refreshMfaSettings(viewRevision);
    } catch {
      if (viewRevision === revision) message('mfa-settings-status', 'Verification is unavailable. Try again.');
    } finally { button.disabled = false; }
  });
  $('mfa-cancel').addEventListener('click', async event => {
    if (!enrollmentId) return;
    const viewRevision = revision;
    event.currentTarget.disabled = true;
    try {
      const { error } = await supabase.auth.mfa.unenroll({ factorId: enrollmentId });
      if (viewRevision !== revision) return;
      if (error) throw error;
      clearEnrollment();
      await refreshMfaSettings(viewRevision);
    } catch {
      if (viewRevision === revision) message('mfa-settings-status', 'Could not cancel setup. Try again.');
    } finally { event.currentTarget.disabled = false; }
  });
  $('mfa-disable').addEventListener('click', async event => {
    if (!confirm('Remove this authenticator? Your account will no longer require it when signing in.')) return;
    const viewRevision = revision;
    event.currentTarget.disabled = true;
    try {
      const { error } = await supabase.auth.mfa.unenroll({ factorId: $('mfa-settings-factor').value });
      if (viewRevision !== revision) return;
      if (error) throw error;
      await refreshMfaSettings(viewRevision);
    } catch {
      if (viewRevision === revision) message('mfa-settings-status', 'Could not remove the authenticator. Try again.');
    } finally { event.currentTarget.disabled = false; }
  });
  if (turnstileKey) {
    const script = document.createElement('script');
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
    script.async = true;
    script.onload = () => {
      captchaWidget = window.turnstile.render('#auth-captcha', {
        sitekey: turnstileKey,
        callback: token => { captchaToken = token; message('auth-status', ''); },
        'expired-callback': () => { captchaToken = null; },
        'error-callback': () => { captchaToken = null; message('auth-status', 'Security verification failed. Please reload and try again.'); }
      });
      if (!$('account').hidden && !$('account-delete-card').hidden) showDeletionCaptcha();
    };
    script.onerror = () => message('auth-status', 'Could not load security verification. Please reload and try again.');
    document.head.append(script);
  }
  showDeletionCaptcha = () => {
    if (!turnstileKey || deletionCaptchaWidget !== null || !window.turnstile) return;
    deletionCaptchaWidget = window.turnstile.render('#account-delete-captcha', {
      sitekey: turnstileKey,
      callback: token => { deletionCaptchaToken = token; message('account-delete-status', ''); },
      'expired-callback': () => { deletionCaptchaToken = null; },
      'error-callback': () => { deletionCaptchaToken = null; message('account-delete-status', 'Security verification failed. Reload and try again.'); },
    });
  };
  async function authRequest(action) {
    if (authBusy) return;
    if (turnstileKey && !captchaToken) return message('auth-status', 'Complete the security verification first.');
    authBusy = true;
    const buttons = $('auth-form').querySelectorAll('button');
    buttons.forEach(button => { button.disabled = true; });
    try {
      await action(captchaToken);
    } catch {
      message('auth-status', 'Authentication is temporarily unavailable. Please try again.');
    } finally {
      captchaToken = null;
      if (captchaWidget !== null) window.turnstile.reset(captchaWidget);
      authBusy = false;
      buttons.forEach(button => { button.disabled = false; });
    }
  }
  loadGettingStarted = async viewRevision => {
    const userId = currentUser.id, sequence = ++gettingStartedSequence;
    for (const step of gettingStartedSteps) $(`getting-started-${step}`).disabled = true;
    $('getting-started-retry').hidden = true;
    message('getting-started-status', 'Loading your progress…');
    try {
      const { data, error } = await supabase.from('pryvate_getting_started')
        .select('step, completed').eq('user_id', userId);
      if (viewRevision !== revision || sequence !== gettingStartedSequence) return;
      if (error) throw error;
      for (const step of gettingStartedSteps) {
        $(`getting-started-${step}`).checked = data.some(row => row.step === step && row.completed === true);
        $(`getting-started-${step}`).disabled = false;
      }
      message('getting-started-status', '');
    } catch {
      if (viewRevision !== revision || sequence !== gettingStartedSequence) return;
      message('getting-started-status', 'Could not load your progress. Try again.');
      $('getting-started-retry').hidden = false;
    }
  };
  $('getting-started-retry').addEventListener('click', () => {
    if (currentUser && !recovering) loadGettingStarted(revision);
  });
  for (const step of gettingStartedSteps) {
    const checkbox = $(`getting-started-${step}`);
    checkbox.addEventListener('change', async () => {
      if (!currentUser || recovering || checkbox.disabled) return;
      const userId = currentUser.id, viewRevision = revision, completed = checkbox.checked;
      checkbox.disabled = true;
      message('getting-started-status', 'Saving progress…');
      try {
        const { error } = await supabase.from('pryvate_getting_started')
          .upsert({ user_id: userId, step, completed }, { onConflict: 'user_id,step' });
        if (viewRevision !== revision) return;
        if (error) throw error;
        message('getting-started-status', 'Progress saved.');
      } catch {
        if (viewRevision !== revision) return;
        checkbox.checked = !completed;
        message('getting-started-status', 'Could not save your progress. Try again.');
      } finally {
        if (viewRevision === revision) checkbox.disabled = false;
      }
    });
  }
  $('getting-started-onboarding').addEventListener('click', () => {
    if (!currentUser || recovering) return;
    $('signup-onboarding').hidden = false;
    $('signup-onboarding').scrollIntoView();
    $('onboarding-name').focus();
  });
  function renderEntries() {
    if (!checklistEntries) return;
    dashboardCounts = countStatuses(checklistEntries);
    renderStats(dashboardCounts);
    const step = nextStep(checklistEntries);
    message('next-step-title', step.title);
    message('next-step-detail', step.detail);
    const list = $('entries'); list.replaceChildren();
    const filtered = filterEntries(checklistEntries, $('checklist-search').value, $('checklist-filter').value || 'all');
    if (!checklistEntries.length) list.append(text('li', 'Your checklist is empty. Add a broker above to get started.'));
    else if (!filtered.length) list.append(text('li', 'No brokers match these filters.'));
    for (const entry of filtered) {
      const item = document.createElement('li');
      item.append(text('strong', entry.broker), document.createTextNode(' · '), link('Official opt-out', entry.optout_url));
      if (entry.listing_url) item.append(document.createTextNode(' · '), link('Listing', entry.listing_url));
      const controls = document.createElement('div'); controls.className = 'entry-controls';
      const select = document.createElement('select'); select.setAttribute('aria-label', `Status for ${entry.broker}`);
      for (const status of statuses) { const option = text('option', status); option.value = status; select.append(option); }
      select.value = entry.status;
      const dateLabel = document.createElement('label');
      dateLabel.append(text('span', 'Follow-up date'));
      const date = document.createElement('input'); date.type = 'date'; date.value = dateDrafts.get(entry.id) ?? entry.follow_up_date ?? '';
      date.setAttribute('aria-label', `Follow-up date for ${entry.broker}`);
      date.addEventListener('input', () => dateDrafts.set(entry.id, date.value));
      dateLabel.append(date);
      const save = text('button', 'Save date'); save.type = 'button'; save.className = 'secondary';
      const remove = text('button', 'Remove'); remove.type = 'button'; remove.className = 'secondary';
      const setBusy = busy => { for (const control of [select, date, save, remove]) control.disabled = busy; };
      setBusy(pendingEntries.has(entry.id));
      async function updateEntry(values, success) {
        if (pendingEntries.has(entry.id)) return;
        const viewRevision = revision;
        pendingEntries.add(entry.id);
        setBusy(true);
        try {
          const { data: updated, error } = await supabase.from('pryvate_checklist').update({ ...values, updated_at: new Date().toISOString() }).eq('id', entry.id).select('id').maybeSingle();
          if (viewRevision !== revision) return;
          if (error || !updated) {
            select.value = entry.status;
            return message('entries-status', `Could not update: ${error?.message || 'Entry is no longer available.'}`);
          }
          const current = checklistEntries?.find(item => item.id === entry.id);
          if (current) Object.assign(current, values);
          if ('follow_up_date' in values) dateDrafts.delete(entry.id);
          message('entries-status', success);
        } catch {
          if (viewRevision === revision) { select.value = entry.status; message('entries-status', 'Could not update your checklist. Please try again.'); }
        } finally {
          if (viewRevision === revision) { pendingEntries.delete(entry.id); renderEntries(); }
        }
      }
      select.addEventListener('change', () => updateEntry({ status: select.value }, 'Status updated.'));
      save.addEventListener('click', () => updateEntry({ follow_up_date: date.value || null }, 'Follow-up date saved.'));
      remove.addEventListener('click', async () => {
        if (pendingEntries.has(entry.id)) return;
        if (!confirm(`Remove ${entry.broker} from your checklist?`)) return;
        const viewRevision = revision;
        pendingEntries.add(entry.id);
        setBusy(true);
        try {
          const { data: deleted, error } = await supabase.from('pryvate_checklist').delete().eq('id', entry.id).select('id').maybeSingle();
          if (viewRevision !== revision) return;
          if (error || !deleted) return message('entries-status', `Could not remove: ${error?.message || 'Entry is no longer available.'}`);
          checklistEntries = checklistEntries.filter(item => item.id !== entry.id);
          populateSharedEntries();
          dateDrafts.delete(entry.id);
          message('entries-status', 'Entry removed.');
        } catch {
          if (viewRevision === revision) message('entries-status', 'Could not remove the entry. Please try again.');
        } finally {
          if (viewRevision === revision) { pendingEntries.delete(entry.id); renderEntries(); }
        }
      });
      controls.append(select, dateLabel, save, remove); item.append(controls);
      if (!$('pip-requests').hidden && entry.listing_url &&
          ['whitepages', 'spokeo'].includes(entry.broker.trim().toLowerCase())) {
        const request = text('button', 'Review request with Pip');
        request.type = 'button'; request.className = 'secondary';
        request.addEventListener('click', () => {
          $('shared-form').reset();
          $('shared-entry').value = entry.id;
          sharedDraftId = null; $('shared-send').hidden = true; message('shared-preview', '');
          $('shared-routing').replaceChildren();
          message('shared-status', 'Confirm this listing is yours and review authorization before preparing a request.');
          $('pip-requests').scrollIntoView();
        });
        item.append(request);
      }
      if (entry.broker.trim().toLowerCase() === 'spokeo') {
        const listingUrl = spokeoListingUrl(entry.listing_url);
        if (listingUrl) {
          const review = document.createElement('details');
          review.className = 'spokeo-review';
          review.append(text('summary', 'Review Spokeo opt-out'));
          review.append(text('p', 'Open the listing and confirm it is yours. Spokeo requires this profile URL and an email address you can access.'));
          review.append(link('Review listing on Spokeo', listingUrl));
          review.append(text('p', `Profile URL to enter on the form: ${listingUrl}`));
          review.append(text('p', 'After opening the official form, enter this URL and your email. Complete any CAPTCHA, submit the form yourself, and open Spokeo’s confirmation email. Pryvate cannot open confirmation links from its shared inbox.'));
          const consentLabel = document.createElement('label');
          consentLabel.className = 'check';
          const consent = document.createElement('input'); consent.type = 'checkbox';
          consentLabel.append(consent, document.createTextNode(' I reviewed this listing and am authorized to request its removal.'));
          const formLink = link('Continue to Spokeo’s official form', 'https://www.spokeo.com/optout');
          formLink.hidden = true;
          consent.addEventListener('change', () => { formLink.hidden = !consent.checked; });
          review.append(consentLabel, formLink);
          review.append(text('p', 'Opening the form does not submit a request or update your checklist. After completing Spokeo’s steps, update the status yourself; removal is not confirmed.'));
          item.append(review);
        } else {
          item.append(text('p', 'Add a valid Spokeo profile URL to your checklist to review its opt-out.'));
        }
      }
      list.append(item);
    }
  }
  for (const id of ['checklist-search', 'checklist-filter']) $(id).addEventListener(id === 'checklist-search' ? 'input' : 'change', renderEntries);
  $('next-step-link').addEventListener('click', () => {
    $('checklist-search').value = ''; $('checklist-filter').value = 'all'; renderEntries();
  });
  $('suggested-questions').addEventListener('click', event => {
    const button = event.target.closest('button[data-question]');
    if (!button) return;
    $('question').value = button.dataset.question;
    $('question').focus();
  });
  loadEntries = async function (viewRevision) {
    const sequence = ++loadSequence;
    message('entries-status', 'Loading your checklist…');
    let data, error;
    try {
      ({ data, error } = await supabase.from('pryvate_checklist').select('*').order('created_at', { ascending: false }).limit(200));
    } catch {
      error = { message: 'Please try again.' };
    }
    if (viewRevision !== revision || sequence !== loadSequence) return;
    if (error) {
      checklistEntries = null; dashboardCounts = null; renderStats(null);
      message('next-step-title', 'Checklist unavailable');
      message('next-step-detail', 'Please try again later.');
      return message('entries-status', `Could not load checklist: ${error.message}`);
    }
    checklistEntries = data;
    renderEntries();
    populateSharedEntries();
    message('entries-status', data.length === 200 ? 'Showing the most recent 200 entries.' : '');
  }
  $('auth-form').addEventListener('submit', event => {
    event.preventDefault();
    if (signupMode && $('password').value !== $('password-confirm').value) {
      message('auth-status', 'Passwords do not match.');
      return;
    }
    authRequest(async token => {
      const creating = signupMode;
      message('auth-status', creating ? 'Creating account…' : 'Signing in…');
      const credentials = { email: $('email').value.trim(), password: $('password').value };
      if (creating) localStorage.setItem(onboardingKey, credentials.email.toLowerCase());
      let result;
      try {
        result = creating
          ? await supabase.auth.signUp({ ...credentials, options: { emailRedirectTo: location.origin + '/', captchaToken: token || undefined } })
          : await supabase.auth.signInWithPassword({ ...credentials, options: { captchaToken: token || undefined } });
      } catch (error) {
        if (creating) localStorage.removeItem(onboardingKey);
        throw error;
      }
      const { error } = result;
      $('password').value = '';
      $('password-confirm').value = '';
      updatePasswordStrength();
      if (error && creating) localStorage.removeItem(onboardingKey);
      if (!error && creating) {
        message('auth-title', 'Verify your email');
        message('auth-description', '');
        $('auth-form').hidden = true;
        $('signup-verification').hidden = false;
      }
      message('auth-status', error ? error.message : '');
    });
  });
  $('auth-form').addEventListener('input', () => message('auth-status', ''));
  $('password').addEventListener('input', updatePasswordStrength);
  $('email').addEventListener('input', updatePasswordStrength);
  $('signup').addEventListener('click', () => setAuthMode(!signupMode));
  $('verification-signin').addEventListener('click', () => setAuthMode(false));
  $('signup-onboarding-form').addEventListener('submit', event => {
    event.preventDefault();
    $('search-name').value = $('onboarding-name').value.trim();
    $('search-place').value = $('onboarding-city').value.trim();
    $('search-state').value = $('onboarding-state').value;
    $('search-state-other').value = $('onboarding-state-other').value.trim();
    syncOtherState('search');
    $('signup-onboarding-form').reset();
    syncOtherState('onboarding');
    localStorage.removeItem(onboardingKey);
    $('signup-onboarding').hidden = true;
    $('search-tool').open = true;
    $('search-tool').scrollIntoView();
    $('search-name').focus();
  });
  $('onboarding-skip').addEventListener('click', () => {
    $('signup-onboarding-form').reset();
    syncOtherState('onboarding');
    localStorage.removeItem(onboardingKey);
    $('signup-onboarding').hidden = true;
  });
  $('reset').addEventListener('click', () => {
    message('auth-status', '');
    if (!$('email').reportValidity()) return;
    authRequest(async token => {
      const { error } = await supabase.auth.resetPasswordForEmail($('email').value.trim(), { redirectTo: location.origin + '/', captchaToken: token || undefined });
      message('auth-status', error ? error.message : 'If the account exists, open the reset link in this same browser.');
    });
  });
  $('recovery-form').addEventListener('submit', async event => {
    event.preventDefault();
    const { error } = await supabase.auth.updateUser({ password: $('new-password').value });
    $('new-password').value = '';
    if (error) return message('recovery-status', error.message);
    recovering = false; message('recovery-status', ''); setView(currentUser);
  });
  $('signout').addEventListener('click', async () => {
    const { error } = await supabase.auth.signOut();
    if (error) message($('account').hidden ? 'entries-status' : 'account-status', `Could not sign out: ${error.message}`);
  });
  $('account-password-form').addEventListener('submit', async event => {
    event.preventDefault();
    if ($('account-password').value !== $('account-password-confirm').value) {
      return message('account-status', 'Passwords do not match.');
    }
    const viewRevision = revision;
    const button = event.currentTarget.querySelector('button');
    button.disabled = true;
    message('account-status', 'Updating password…');
    try {
      const { error } = await supabase.auth.updateUser({ password: $('account-password').value });
      if (viewRevision !== revision) return;
      if (error) return message('account-status', `Could not update password: ${error.message}`);
      $('account-password-form').reset();
      message('account-status', 'Password updated.');
    } catch {
      if (viewRevision === revision) message('account-status', 'Could not update password. Please try again.');
    } finally { button.disabled = false; }
  });
  function resetDeletionForm() {
    deletionClient = null;
    $('account-delete-password').value = '';
    $('account-delete-confirm').value = '';
    $('account-delete-code').value = '';
    $('account-delete-form').hidden = false;
    $('account-delete-mfa-form').hidden = true;
  }
  async function submitDeletion(client, userId, viewRevision) {
    const active = await supabase.auth.getSession();
    const fresh = await client.auth.getSession();
    if (viewRevision !== revision || active.error || fresh.error ||
        active.data.session?.user?.id !== userId || fresh.data.session?.user?.id !== userId) {
      throw new Error('Your session changed. Please start again.');
    }
    let response, result;
    try {
      response = await fetch('/api/account/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${fresh.data.session.access_token}` },
        body: JSON.stringify({ confirm: 'DELETE' }),
      });
      if (!response.headers.get('content-type')?.toLowerCase().includes('application/json')) throw new Error();
      result = await response.json();
    } catch {
      throw new Error('Deletion could not be confirmed. Contact support before trying again.');
    }
    if (!response.ok || result.deleted !== true) {
      throw new Error(response.status >= 500
        ? 'Deletion could not be confirmed. Contact support before trying again.'
        : result.error || 'Deletion could not be completed.');
    }
    if (viewRevision !== revision || currentUser?.id !== userId) return;
    let signOutFailed = false;
    try {
      const { error } = await supabase.auth.signOut({ scope: 'local' });
      signOutFailed = !!error;
    } catch { signOutFailed = true; }
    setView(null);
    message('auth-status', signOutFailed
      ? 'Your account was deleted. Clear this site’s browser data to remove the local session.'
      : 'Your account was deleted.');
  }
  $('account-delete-form').addEventListener('submit', async event => {
    event.preventDefault();
    if ($('account-delete-confirm').value !== 'DELETE') {
      return message('account-delete-status', 'Type DELETE to confirm.');
    }
    if (turnstileKey && !deletionCaptchaToken) {
      showDeletionCaptcha();
      if (deletionCaptchaWidget !== null) window.turnstile.reset(deletionCaptchaWidget);
      return message('account-delete-status', 'Complete the security verification first.');
    }
    const viewRevision = revision, user = currentUser;
    if (!user?.email) return message('account-delete-status', 'Sign in again before deleting your account.');
    const button = event.currentTarget.querySelector('button');
    button.disabled = true;
    message('account-delete-status', 'Verifying your password…');
    try {
      const client = createClient(url, key, {
        auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false,
          storageKey: 'pryvate-delete-reauth' },
      });
      const result = await client.auth.signInWithPassword({
        email: user.email, password: $('account-delete-password').value,
        options: { captchaToken: deletionCaptchaToken || undefined },
      });
      $('account-delete-password').value = '';
      if (viewRevision !== revision) return;
      if (result.error || result.data?.user?.id !== user.id) throw new Error('Password verification failed.');
      const factors = await client.auth.mfa.listFactors();
      if (viewRevision !== revision) return;
      if (factors.error || !Array.isArray(factors.data?.all)) throw new Error('Could not verify account security.');
      const verified = factors.data.all.filter(factor => factor.status === 'verified');
      if (verified.some(factor => factor.factor_type !== 'totp')) {
        throw new Error('This account has an unsupported authentication factor. Contact support.');
      }
      if (verified.length) {
        deletionClient = client;
        showFactors('account-delete-factor', verified);
        $('account-delete-form').hidden = true;
        $('account-delete-mfa-form').hidden = false;
        message('account-delete-status', 'Enter your authenticator code to confirm deletion.');
      } else {
        await submitDeletion(client, user.id, viewRevision);
      }
    } catch (error) {
      if (viewRevision === revision) message('account-delete-status', error.message || 'Deletion is unavailable.');
    } finally {
      $('account-delete-password').value = '';
      deletionCaptchaToken = null;
      if (deletionCaptchaWidget !== null) window.turnstile.reset(deletionCaptchaWidget);
      button.disabled = false;
    }
  });
  $('account-delete-mfa-form').addEventListener('submit', async event => {
    event.preventDefault();
    const client = deletionClient, user = currentUser, viewRevision = revision;
    if (!client || !user) return message('account-delete-status', 'Start deletion again.');
    const button = event.currentTarget.querySelector('button');
    button.disabled = true;
    try {
      const { error } = await client.auth.mfa.challengeAndVerify({
        factorId: $('account-delete-factor').value, code: $('account-delete-code').value.trim(),
      });
      $('account-delete-code').value = '';
      if (viewRevision !== revision) return;
      if (error) throw new Error('Authenticator verification failed. Check your code and try again.');
      await submitDeletion(client, user.id, viewRevision);
    } catch (error) {
      if (viewRevision === revision) message('account-delete-status', error.message || 'Deletion is unavailable.');
    } finally { button.disabled = false; }
  });
  $('account-delete-cancel').addEventListener('click', () => {
    resetDeletionForm();
    message('account-delete-status', 'Deletion cancelled.');
  });
  $('entry-form').addEventListener('submit', async event => {
    event.preventDefault();
    const optout = safeUrl($('optout').value), listing = $('listing').value.trim();
    if (!optout || (listing && !safeUrl(listing))) return message('entries-status', 'Use HTTPS URLs without credentials.');
    const broker = $('broker').value.trim();
    if (!broker) return message('entries-status', 'Enter a broker name.');
    const viewRevision = revision;
    const button = event.currentTarget.querySelector('button'); button.disabled = true;
    try {
      const { error } = await supabase.from('pryvate_checklist').insert({ broker, optout_url: optout, listing_url: listing ? safeUrl(listing) : '', follow_up_date: $('follow-up').value || null });
      if (viewRevision !== revision) return;
      if (error) return message('entries-status', `Could not add broker: ${error.message}`);
      $('entry-form').reset(); loadEntries(viewRevision);
    } catch {
      if (viewRevision === revision) message('entries-status', 'Could not add broker. Please try again.');
    } finally { button.disabled = false; }
  });
  async function pipRequest(path, body) {
    const { data: { session }, error } = await supabase.auth.getSession();
    if (error || !session) throw new Error('Sign in to use Pip.');
    const requestRevision = revision;
    async function send(endpoint, payload) {
      const { data: { session: active }, error: sessionError } = await supabase.auth.getSession();
      if (sessionError || !active || active.user.id !== session.user.id || revision !== requestRevision) {
        throw new Error('Your session changed. Please try again.');
      }
      const response = await fetch(endpoint, { method: 'POST', headers: {
        'Content-Type': 'application/json', 'Authorization': `Bearer ${active.access_token}`
      }, body: JSON.stringify(payload) });
      if (!response.headers.get('content-type')?.toLowerCase().includes('application/json')) {
        const failure = new Error(response.status === 429 ? 'Too many requests; please wait.' : 'Pip is temporarily unavailable.');
        failure.status = response.status;
        throw failure;
      }
      const result = await response.json();
      if (!response.ok) {
        const failure = new Error(result.error || 'Pip could not complete the request.');
        failure.status = response.status;
        if (response.status === 429 && Number.isInteger(result.retry_after_seconds)
            && result.retry_after_seconds >= 1 && result.retry_after_seconds <= 61) {
          failure.retryAfterSeconds = result.retry_after_seconds;
        }
        throw failure;
      }
      return result;
    }
    let result = await send(path, body);
    if (!result.job) return result;
    const id = result.job;
    for (let i = 0; i < 28; i++) {
      await new Promise(resolve => setTimeout(resolve, 10000));
      result = await send('/api/job', { id });
      if (!result.pending) return result;
    }
    throw new Error('Pip took too long. Please try again.');
  }
  const browserJobLabels = {
    queued: 'Waiting for Pulsar',
    running: 'Pip is running the local mock',
    awaiting_review: 'Ready for your review',
    approved: 'Approved; completing the local mock',
    rejected: 'Declined; nothing submitted',
    completed: 'Mock request received; removal is not confirmed',
    failed: 'Mock run failed; no broker was contacted'
  };
  loadBrowserJobs = async function (viewRevision) {
    try {
      const { jobs } = await pipRequest('/api/browser-jobs/list', {});
      if (viewRevision !== revision || !Array.isArray(jobs)) return;
      const list = $('browser-jobs-list');
      list.replaceChildren();
      for (const job of jobs) {
        const item = text('li', `${browserJobLabels[job.state] || 'Status unavailable'} · ${job.id}`);
        if (job.state === 'awaiting_review') {
          const actions = document.createElement('div');
          actions.className = 'actions';
          for (const [approve, label] of [[true, 'Approve mock submission'], [false, 'Reject']]) {
            const button = text('button', label);
            button.type = 'button';
            button.className = approve ? '' : 'secondary';
            button.addEventListener('click', async () => {
              if (approve && !confirm('Approve submission to the local mock page only? No broker website will be contacted.')) return;
              button.disabled = true;
              try {
                await pipRequest('/api/browser-jobs/review', { id: job.id, approve });
                if (viewRevision === revision) await loadBrowserJobs(viewRevision);
              } catch (error) {
                if (viewRevision === revision) message('browser-jobs-status', error.message);
              } finally { button.disabled = false; }
            });
            actions.append(button);
          }
          item.append(actions);
        }
        if (['rejected', 'completed', 'failed'].includes(job.state)) {
          const dismiss = text('button', 'Dismiss'); dismiss.type = 'button'; dismiss.className = 'secondary';
          dismiss.addEventListener('click', async () => {
            dismiss.disabled = true;
            try {
              await pipRequest('/api/browser-jobs/dismiss', { id: job.id });
              if (viewRevision === revision) await loadBrowserJobs(viewRevision);
            } catch (error) {
              if (viewRevision === revision) message('browser-jobs-status', error.message);
            } finally { dismiss.disabled = false; }
          });
          item.append(dismiss);
        }
        list.append(item);
      }
      if (!jobs.length) list.append(text('li', 'No mock runs yet.'));
      message('browser-jobs-status', '');
      if (browserJobTimer) clearTimeout(browserJobTimer);
      browserJobTimer = jobs.some(job => ['queued', 'running', 'awaiting_review', 'approved'].includes(job.state))
        ? setTimeout(() => loadBrowserJobs(revision), 20000) : null;
    } catch (error) {
      if (viewRevision === revision) message('browser-jobs-status', error.message);
      if (browserJobTimer) clearTimeout(browserJobTimer);
      browserJobTimer = null;
    }
  };
  $('browser-job-start').addEventListener('click', async event => {
    const button = event.currentTarget;
    button.disabled = true;
    message('browser-jobs-status', 'Adding a local mock run…');
    try {
      await pipRequest('/api/browser-jobs/create', {});
      if (currentUser) await loadBrowserJobs(revision);
    } catch (error) { message('browser-jobs-status', error.message); }
    finally { button.disabled = false; }
  });
  $('browser-job-refresh').addEventListener('click', () => loadBrowserJobs(revision));
  const privateJobLabels = {
    review: 'Waiting for your review',
    ready: 'Approved; waiting for the worker',
    running: 'Pip is attempting the Spokeo form',
    rejected: 'Rejected; nothing submitted',
    awaiting_email: 'Spokeo reported a confirmation email was sent; open it to continue',
    challenge_required: 'An additional CAPTCHA challenge needs your attention; no request was submitted',
    uncertain: 'Submission status is uncertain. Check your email and Spokeo before trying again',
    failed: 'The request did not complete. Spokeo may have blocked access; removal is not confirmed',
  };
  async function loadPrivateBrowserJobs(viewRevision) {
    try {
      const { jobs } = await pipRequest('/api/private-browser/list', {});
      if (viewRevision !== revision || !Array.isArray(jobs)) return;
      const list = $('private-browser-list');
      list.replaceChildren();
      for (const job of jobs) {
        const row = text('li', `${privateJobLabels[job.state] || 'Status unavailable'} · ${job.id}`);
        if (job.state === 'review') {
          const button = text('button', 'Review request'); button.type = 'button';
          button.addEventListener('click', async () => {
            button.disabled = true;
            try {
              const draft = await pipRequest('/api/private-browser/preview', { id: job.id });
              if (viewRevision !== revision) return;
              privateBrowserDraft = { id: draft.id, revision: draft.revision };
              message('private-browser-preview', `Spokeo listing: ${draft.listing}\nConfirmation email: ${draft.email}`);
              $('private-browser-review').hidden = false;
            } catch (error) {
              if (viewRevision === revision) message('private-browser-status', error.message);
            } finally { button.disabled = false; }
          });
          row.append(button);
        }
        if (job.state === 'running' && privateTakeoverEnabled) {
          const button = text('button', 'Open browser assistance'); button.type = 'button';
          button.addEventListener('click', () => openPrivateTakeover(job.id, viewRevision));
          row.append(button);
        }
        list.append(row);
      }
      if (!jobs.length) list.append(text('li', 'No private browser requests yet.'));
      if (privateJobTimer) clearTimeout(privateJobTimer);
      privateJobTimer = !privateTakeover && jobs.some(job => ['ready', 'running'].includes(job.state))
        ? setTimeout(() => loadPrivateBrowserJobs(revision), 20000) : null;
    } catch (error) {
      if (viewRevision === revision) message('private-browser-status', error.message);
      if (privateJobTimer) clearTimeout(privateJobTimer);
      privateJobTimer = null;
    }
  }
  $('private-browser-form').addEventListener('submit', async event => {
    event.preventDefault();
    const listing = spokeoListingUrl($('private-browser-listing').value.trim());
    const email = $('private-browser-email').value.trim();
    if (!listing || !email || !$('private-browser-verified').checked || !$('private-browser-authorized').checked) {
      return message('private-browser-status', 'Enter a valid listing and email, and confirm both statements.');
    }
    const viewRevision = revision, button = event.currentTarget.querySelector('button');
    button.disabled = true;
    try {
      const job = await pipRequest('/api/private-browser/create',
        { listing, email, verified: true, authorized: true });
      if (viewRevision !== revision) return;
      const draft = await pipRequest('/api/private-browser/preview', { id: job.id });
      if (viewRevision !== revision) return;
      privateBrowserDraft = { id: draft.id, revision: draft.revision };
      message('private-browser-preview', `Spokeo listing: ${draft.listing}\nConfirmation email: ${draft.email}`);
      $('private-browser-review').hidden = false;
      $('private-browser-form').reset();
      message('private-browser-status', 'Review the exact request before approving.');
      await loadPrivateBrowserJobs(viewRevision);
    } catch (error) {
      if (viewRevision === revision) message('private-browser-status', error.message);
    } finally { button.disabled = false; }
  });
  for (const [id, approve] of [['private-browser-approve', true], ['private-browser-reject', false]]) {
    $(id).addEventListener('click', async () => {
      if (!privateBrowserDraft) return;
      if (approve && !confirm('Submit this reviewed listing and email to Spokeo?')) return;
      const viewRevision = revision, draft = privateBrowserDraft;
      $('private-browser-approve').disabled = true;
      $('private-browser-reject').disabled = true;
      try {
        await pipRequest('/api/private-browser/review', { ...draft, approve });
        if (viewRevision !== revision) return;
        privateBrowserDraft = null;
        $('private-browser-review').hidden = true;
        message('private-browser-preview', '');
        message('private-browser-status', approve ? 'Approved. Pip will attempt the request.' : 'Rejected; nothing submitted.');
        await loadPrivateBrowserJobs(viewRevision);
      } catch (error) {
        if (viewRevision === revision) message('private-browser-status', error.message);
      } finally {
        $('private-browser-approve').disabled = false;
        $('private-browser-reject').disabled = false;
      }
    });
  }
  $('private-browser-refresh').addEventListener('click', () => loadPrivateBrowserJobs(revision));
  async function openPrivateTakeover(jobId, viewRevision) {
    if (privateJobTimer) clearTimeout(privateJobTimer);
    if (privateTakeoverTimer) clearTimeout(privateTakeoverTimer);
    privateTakeover = { jobId, viewRevision, frame: null, busy: false };
    $('private-takeover').hidden = false;
    $('private-takeover-image').removeAttribute('src');
    await refreshPrivateTakeover(privateTakeover);
  }
  async function refreshPrivateTakeover(state) {
    if (privateTakeover !== state || revision !== state.viewRevision) return;
    try {
      const frame = await pipRequest('/api/private-browser/takeover', { id: state.jobId });
      if (privateTakeover !== state || revision !== state.viewRevision) return;
      if (state.busy && frame.id === state.frame?.id && frame.sequence === state.frame?.sequence) {
        privateTakeoverTimer = setTimeout(() => refreshPrivateTakeover(state), 2000);
        return;
      }
      state.frame = frame;
      state.busy = false;
      $('private-takeover-image').src = `data:image/jpeg;base64,${frame.image}`;
      message('private-takeover-status', frame.reason === 'blocked'
        ? 'The site denied access. You can inspect the page, but Pip cannot override the denial.'
        : 'Complete the challenge, then select Done.');
    } catch (error) {
      if (privateTakeover !== state || revision !== state.viewRevision) return;
      state.busy = false;
      state.frame = null;
      $('private-takeover-image').removeAttribute('src');
      message('private-takeover-status', error.message);
    }
    if (privateTakeover === state) {
      privateTakeoverTimer = setTimeout(() => refreshPrivateTakeover(state), state.busy ? 2000 : 15000);
    }
  }
  async function privateTakeoverAction(action) {
    const state = privateTakeover;
    if (!state?.frame || state.busy) return;
    state.busy = true;
    if (privateTakeoverTimer) clearTimeout(privateTakeoverTimer);
    try {
      await pipRequest('/api/private-browser/takeover', {
        id: state.jobId, session: state.frame.id, sequence: state.frame.sequence, action
      });
      if (privateTakeover !== state || revision !== state.viewRevision) return;
      if (action.type === 'continue' || action.type === 'cancel') {
        privateTakeover = null;
        $('private-takeover').hidden = true;
        $('private-takeover-image').removeAttribute('src');
        $('private-takeover-text').value = '';
        loadPrivateBrowserJobs(revision);
        return;
      }
      message('private-takeover-status', 'Waiting for the browser to update…');
    } catch (error) {
      if (privateTakeover !== state || revision !== state.viewRevision) return;
      state.busy = false;
      if (error.status === 429) {
        state.frame = null;
        $('private-takeover-image').removeAttribute('src');
        message('private-takeover-status', 'Too many requests. Waiting before checking the browser again.');
        privateTakeoverTimer = setTimeout(() => refreshPrivateTakeover(state), 15000);
        return;
      }
      message('private-takeover-status', error.message);
    }
    if (privateTakeover === state) {
      privateTakeoverTimer = setTimeout(() => refreshPrivateTakeover(state), 2000);
    }
  }
  $('private-takeover-image').addEventListener('click', event => {
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = Math.floor((event.clientX - bounds.left) * 1024 / bounds.width);
    const y = Math.floor((event.clientY - bounds.top) * 768 / bounds.height);
    if (x >= 0 && x < 1024 && y >= 0 && y < 768) privateTakeoverAction({ type: 'click', x, y });
  });
  $('private-takeover-refresh').addEventListener('click', () => privateTakeoverAction({ type: 'refresh' }));
  for (const [id, direction] of [['private-takeover-up', 'up'], ['private-takeover-down', 'down']]) {
    $(id).addEventListener('click', () => privateTakeoverAction({ type: 'scroll', direction }));
  }
  for (const [id, key] of [['private-takeover-tab', 'Tab'], ['private-takeover-backspace', 'Backspace'], ['private-takeover-enter', 'Enter']]) {
    $(id).addEventListener('click', () => privateTakeoverAction({ type: 'key', key }));
  }
  $('private-takeover-type').addEventListener('click', () => {
    const input = $('private-takeover-text');
    if (input.value && privateTakeover?.frame && !privateTakeover.busy) {
      privateTakeoverAction({ type: 'text', text: input.value });
      input.value = '';
    }
  });
  $('private-takeover-continue').addEventListener('click', () => privateTakeoverAction({ type: 'continue' }));
  $('private-takeover-cancel').addEventListener('click', () => privateTakeoverAction({ type: 'cancel' }));
  $('private-takeover-close').addEventListener('click', () => {
    privateTakeover = null;
    if (privateTakeoverTimer) clearTimeout(privateTakeoverTimer);
    $('private-takeover').hidden = true;
    $('private-takeover-image').removeAttribute('src');
    $('private-takeover-text').value = '';
    loadPrivateBrowserJobs(revision);
  });
  loadFeatures = async function (viewRevision) {
    const sequence = ++featureSequence;
    try {
      const features = await pipRequest('/api/features', {});
      if (viewRevision !== revision || sequence !== featureSequence) return;
      $('account-delete-card').hidden = features.account_deletion !== true;
      if (!$('account').hidden && !$('account-delete-card').hidden) showDeletionCaptcha();
      for (const id of ['shared-nav', 'profile-card', 'pip-requests']) $(id).hidden = features.shared_mailbox !== true;
      $('connected-mail-card').hidden = features.connected_mail !== true;
      $('weekly-card').hidden = features.weekly_search !== true;
      $('breach-card').hidden = features.breach_monitoring !== true;
      $('browser-jobs').hidden = features.browser_queue !== true;
      $('private-browser').hidden = features.private_browser !== true;
      privateTakeoverEnabled = features.private_takeover === true;
      renderEntries();
      message('features-status', '');
      if (features.browser_queue === true) loadBrowserJobs(viewRevision);
      if (features.private_browser === true) loadPrivateBrowserJobs(viewRevision);
      if (features.weekly_search === true) loadWeekly(viewRevision);
      if (features.breach_monitoring === true) loadBreaches(viewRevision);
    } catch {
      if (viewRevision === revision && sequence === featureSequence) {
        $('account-delete-card').hidden = true;
        for (const id of ['shared-nav', 'profile-card', 'weekly-card', 'breach-card', 'pip-requests', 'connected-mail-card']) $(id).hidden = true;
        $('browser-jobs').hidden = true;
        $('private-browser').hidden = true;
        renderEntries();
        message('features-status', 'Optional features are temporarily unavailable. Refresh to try again.');
      }
    }
  };
  async function loadBreaches(viewRevision) {
    const sequence = ++breachSequence;
    try {
      const state = await pipRequest('/api/breach/list', {});
      if (viewRevision !== revision || sequence !== breachSequence) return;
      const list = $('breach-results');
      list.replaceChildren();
      message('breach-status', state.worker_available ? '' : 'Monitoring worker is unavailable.');
      for (const address of state.addresses) {
        const item = document.createElement('li');
        item.append(text('h3', address.email));
        item.append(text('p', address.status === 'pending' ? 'Email verification required.' :
          `Last check: ${address.last_at ? address.last_at.slice(0, 10) : 'not yet checked'} (${address.status}).`));
        if (address.status === 'pending') {
          const code = document.createElement('input');
          code.type = 'text'; code.inputMode = 'numeric'; code.maxLength = 8;
          code.placeholder = '8-digit code'; code.setAttribute('aria-label', `Verification code for ${address.email}`);
          const verify = text('button', 'Verify and enable monitoring'); verify.type = 'button';
          verify.addEventListener('click', async () => {
            verify.disabled = true;
            try {
              await pipRequest('/api/breach/confirm', { id: address.id, code: code.value.trim() });
              if (viewRevision === revision) await loadBreaches(viewRevision);
            } catch (error) { if (viewRevision === revision) message('breach-status', error.message); }
            finally { verify.disabled = false; code.value = ''; }
          });
          item.append(code, verify);
        }
        for (const breach of address.breaches) {
          const row = document.createElement('div');
          row.append(text('p', `${breach.title}${breach.date ? ` · ${breach.date}` : ''}${breach.resolved ? ' · Reviewed' : ' · Needs review'}`));
          if (breach.data_classes.length) row.append(text('p', `Data types: ${breach.data_classes.join(', ')}`));
          const toggle = text('button', breach.resolved ? 'Mark needs review' : 'Mark reviewed');
          toggle.type = 'button'; toggle.className = 'secondary';
          toggle.addEventListener('click', async () => {
            toggle.disabled = true;
            try {
              await pipRequest('/api/breach/resolve', { id: address.id, name: breach.name, resolved: !breach.resolved });
              if (viewRevision === revision) await loadBreaches(viewRevision);
            } catch (error) { if (viewRevision === revision) message('breach-status', error.message); }
            finally { toggle.disabled = false; }
          });
          row.append(toggle); item.append(row);
        }
        const remove = text('button', 'Stop and delete this address'); remove.type = 'button'; remove.className = 'secondary';
        remove.addEventListener('click', async () => {
          if (!confirm('Stop monitoring this address and delete its saved results? Backups and HIBP may retain copies.')) return;
          remove.disabled = true;
          try {
            await pipRequest('/api/breach/remove', { id: address.id });
            if (viewRevision === revision) await loadBreaches(viewRevision);
          } catch (error) { if (viewRevision === revision) message('breach-status', error.message); }
          finally { remove.disabled = false; }
        });
        item.append(remove); list.append(item);
      }
    } catch (error) { if (viewRevision === revision && sequence === breachSequence) message('breach-status', error.message); }
  }
  $('breach-form').addEventListener('submit', async event => {
    event.preventDefault();
    const viewRevision = revision;
    if (!$('breach-consent').checked) return message('breach-status', 'Consent is required for recurring checks.');
    $('breach-add').disabled = true;
    try {
      await pipRequest('/api/breach/start', { email: $('breach-email').value, consent: true });
      if (viewRevision !== revision) return;
      $('breach-email').value = ''; $('breach-consent').checked = false;
      await loadBreaches(viewRevision);
      if (viewRevision === revision) message('breach-status', 'Verification email sent. Enter the code below.');
    } catch (error) {
      if (viewRevision === revision) {
        await loadBreaches(viewRevision);
        if (viewRevision === revision) message('breach-status', error.message);
      }
    }
    finally { $('breach-add').disabled = false; }
  });
  $('breach-refresh').addEventListener('click', () => loadBreaches(revision));
  function showSharedDraft(id, draft) {
    sharedDraftId = id;
    message('shared-preview', `From: ${draft.from}\nTo: ${draft.to}\nSubject: ${draft.subject}\n\n${draft.body}`);
    $('shared-send').hidden = false;
  }
  function profileValues(id) {
    return $(id).value.split('\n').map(value => value.trim()).filter(Boolean);
  }
  function currentProfile() {
    return { names: profileValues('profile-names'), locations: profileValues('profile-locations'),
      addresses: profileValues('profile-addresses'), birthday: $('profile-birthday').value,
      phone: $('profile-phone').value.trim() };
  }
  function profileBusy(busy) {
    for (const id of ['profile-show', 'profile-save', 'profile-delete', 'profile-search']) $(id).disabled = busy;
  }
  $('profile-show').addEventListener('click', async () => {
    const viewRevision = revision, sequence = ++profileSequence;
    profileBusy(true);
    try {
      const { profile } = await pipRequest('/api/shared/profile/get', {});
      if (viewRevision !== revision || sequence !== profileSequence) return;
      for (const field of ['names', 'locations', 'addresses']) $(`profile-${field}`).value = (profile?.[field] || []).join('\n');
      for (const field of ['birthday', 'phone']) $(`profile-${field}`).value = profile?.[field] || '';
      $('profile-consent').checked = false;
      message('profile-status', profile ? 'Profile loaded.' : 'No profile saved yet.');
    } catch (error) { if (viewRevision === revision && sequence === profileSequence) message('profile-status', error.message); }
    finally { if (sequence === profileSequence) profileBusy(false); }
  });
  $('profile-form').addEventListener('submit', async event => {
    event.preventDefault();
    const viewRevision = revision, sequence = ++profileSequence;
    profileBusy(true);
    try {
      const profile = currentProfile();
      const result = await pipRequest('/api/shared/profile/save', { profile, consent: $('profile-consent').checked === true });
      if (viewRevision === revision && sequence === profileSequence) message('profile-status', result.message);
    } catch (error) { if (viewRevision === revision && sequence === profileSequence) message('profile-status', error.message); }
    finally { if (sequence === profileSequence) profileBusy(false); }
  });
  $('profile-delete').addEventListener('click', async () => {
    if (!confirm('Delete your matching profile and stop weekly searches? Older backups may retain copies.')) return;
    const viewRevision = revision, sequence = ++profileSequence;
    profileBusy(true);
    try {
      const result = await pipRequest('/api/shared/profile/delete', {});
      if (viewRevision !== revision || sequence !== profileSequence) return;
      $('profile-form').reset();
      $('weekly-consent').checked = false;
      if (!$('weekly-card').hidden) await loadWeekly(viewRevision);
      message('profile-status', result.message);
    } catch (error) { if (viewRevision === revision && sequence === profileSequence) message('profile-status', error.message); }
    finally { if (sequence === profileSequence) profileBusy(false); }
  });
  $('profile-search').addEventListener('click', () => {
    const name = profileValues('profile-names')[0];
    if (!name) return message('profile-status', 'Enter a name first.');
    $('search-name').value = name;
    $('search-place').value = profileValues('profile-locations')[0] || '';
    $('search-tool').open = true;
    location.hash = '#pip-tools';
    $('search-name').focus();
    message('profile-status', 'Review the search and consent before sending it to Tavily. Addresses are not included.');
  });
  async function loadWeekly(viewRevision) {
    const sequence = ++weeklySequence;
    try {
      const state = await pipRequest('/api/shared/weekly/get', {});
      if (viewRevision !== revision || sequence !== weeklySequence) return;
      const list = $('weekly-results'); list.replaceChildren();
      for (const result of state.results) appendSearchResult(list, result);
      const details = state.enabled
        ? `Next search: ${state.next_at.slice(0, 10)}. Last attempt: ${state.status}.`
        : 'Weekly searches are off.';
      message('weekly-status', `${details}${state.worker_available ? '' : ' Search worker is unavailable.'}`);
    } catch (error) {
      if (viewRevision === revision && sequence === weeklySequence) message('weekly-status', error.message);
    }
  }
  function weeklyBusy(busy) {
    for (const id of ['weekly-enable', 'weekly-disable', 'weekly-refresh']) $(id).disabled = busy;
  }
  $('weekly-enable').addEventListener('click', async () => {
    const viewRevision = revision;
    if ($('weekly-consent').checked !== true) return message('weekly-status', 'Consent is required for recurring searches.');
    weeklyBusy(true);
    try {
      await pipRequest('/api/shared/weekly/enable', { consent: true, profile: currentProfile() });
      if (viewRevision !== revision) return;
      $('weekly-consent').checked = false;
      await loadWeekly(viewRevision);
    } catch (error) { if (viewRevision === revision) message('weekly-status', error.message); }
    finally { if (viewRevision === revision) weeklyBusy(false); }
  });
  $('weekly-disable').addEventListener('click', async () => {
    const viewRevision = revision;
    weeklyBusy(true);
    try {
      await pipRequest('/api/shared/weekly/disable', {});
      if (viewRevision !== revision) return;
      $('weekly-consent').checked = false;
      await loadWeekly(viewRevision);
    } catch (error) { if (viewRevision === revision) message('weekly-status', error.message); }
    finally { if (viewRevision === revision) weeklyBusy(false); }
  });
  $('weekly-refresh').addEventListener('click', () => loadWeekly(revision));
  function populateSharedEntries() {
    const choices = $('shared-entry'); choices.replaceChildren();
    const placeholder = text('option', 'Select a Whitepages or Spokeo entry'); placeholder.value = ''; choices.append(placeholder);
    for (const entry of checklistEntries || []) {
      if (!['whitepages', 'spokeo'].includes(entry.broker.trim().toLowerCase()) || !entry.listing_url) continue;
      const option = text('option', `${entry.broker} — ${entry.listing_url}`); option.value = entry.id; choices.append(option);
    }
  }
  async function loadShared(viewRevision) {
    const sequence = ++sharedReadSequence;
    const result = await pipRequest('/api/shared/list', {});
    if (viewRevision !== revision || sequence !== sharedReadSequence) return;
    const list = $('shared-requests'); list.replaceChildren();
    for (const request of result.requests) {
      const labels = {
        prepared: 'Ready to review', initial_sending: 'Sending', waiting: `Waiting; follow-up after ${request.due_at?.slice(0, 10)}`,
        followup_sending: 'Sending follow-up', followup_sent: 'Follow-up sent; monitoring continues',
        review: 'Reply needs review; contact privacy@pryvate.me', uncertain: 'Delivery uncertain; contact privacy@pryvate.me',
        cancelled: 'Cancelled'
      };
      const item = text('li', `${request.broker}: ${labels[request.state] || 'Status unavailable'} (request ${request.id}) `);
      const hints = {
        page_found: 'Listing URL returned a page; verify it yourself.',
        not_found: 'Listing URL returned not found; removal is not verified.',
        page_returned: 'Listing URL returned a page after a not-found response; possible reappearance, verify it yourself.',
        unknown: 'Listing check was inconclusive.'
      };
      if (request.listing_hint && hints[request.listing_hint]) {
        item.append(text('p', `${hints[request.listing_hint]} Checked ${request.listing_checked_at?.slice(0, 10) || 'recently'}.`));
      }
      if (request.state === 'prepared') {
        const preview = text('button', 'Review draft'); preview.type = 'button'; preview.className = 'secondary';
        preview.addEventListener('click', async () => {
          preview.disabled = true;
          try {
            const data = await pipRequest('/api/shared/preview', { id: request.id });
            if (viewRevision === revision && sequence === sharedReadSequence) showSharedDraft(request.id, data.draft);
          } catch (error) { if (viewRevision === revision) message('shared-status', error.message); }
          finally { preview.disabled = false; }
        });
        item.append(preview);
      }
      if (request.state === 'review') {
        const viewReply = text('button', 'View reply'); viewReply.type = 'button'; viewReply.className = 'secondary';
        let replyPanel = null;
        viewReply.addEventListener('click', async () => {
          if (replyPanel) {
            replyPanel.hidden = !replyPanel.hidden;
            viewReply.textContent = replyPanel.hidden ? 'View reply' : 'Hide reply';
            return;
          }
          viewReply.disabled = true;
          try {
            const data = await pipRequest('/api/shared/reply', { id: request.id });
            if (viewRevision !== revision || sequence !== sharedReadSequence) return;
            if (!Array.isArray(data.replies) || !data.replies.length
                || data.replies.some(reply => !reply || typeof reply.from !== 'string'
                  || typeof reply.subject !== 'string' || typeof reply.body !== 'string')) {
              throw new Error('Reply view returned an invalid response.');
            }
            replyPanel = document.createElement('div');
            replyPanel.className = 'shared-replies';
            replyPanel.append(text('p', 'Unverified email content. Links are not clickable and attachments are not opened.'));
            for (const reply of data.replies) {
              const details = text('p', `From: ${reply.from}\nSubject: ${reply.subject}${reply.date ? `\nDate: ${reply.date}` : ''}`);
              const body = text('pre', reply.body);
              replyPanel.append(details, body);
              if (reply.truncated) replyPanel.append(text('p', 'Reply text was shortened for display.'));
              if (reply.attachments_omitted) replyPanel.append(text('p', 'Attachments were omitted.'));
            }
            const stateLabel = text('label', 'State where you lived when the request was made (required for older requests)');
            const stateInput = document.createElement('input');
            stateInput.type = 'text'; stateInput.maxLength = 2; stateInput.placeholder = 'e.g. CA';
            stateLabel.append(stateInput);
            replyPanel.append(stateLabel);
            const rejected = text('button', 'Record state-based rejection');
            rejected.type = 'button'; rejected.className = 'secondary';
            rejected.addEventListener('click', async () => {
              if (!confirm('After reviewing the reply, confirm that it rejected this request because of your state? Future requests to this broker for that state will use its opt-out process.')) return;
              rejected.disabled = true;
              try {
                const result = await pipRequest('/api/shared/state-rejection', {
                  id: request.id, confirm: true, state: stateInput.value.trim().toUpperCase() || null
                });
                if (viewRevision !== revision || sequence !== sharedReadSequence) return;
                replyPanel.append(text('p', result.routing.guidance), link('Open official privacy process', result.routing.url));
                message('shared-status', 'Rejection recorded. No email was sent.');
              } catch (error) {
                if (viewRevision === revision) message('shared-status', error.message);
                rejected.disabled = false;
              }
            });
            replyPanel.append(rejected);
            item.append(replyPanel);
            viewReply.textContent = 'Hide reply';
          } catch (error) {
            if (viewRevision === revision) message('shared-status', error.message);
          } finally { viewReply.disabled = false; }
        });
        item.append(viewReply);
      }
      if (['prepared', 'waiting', 'followup_sent', 'review'].includes(request.state)) {
        const cancel = text('button', 'Cancel'); cancel.type = 'button'; cancel.className = 'secondary';
        cancel.addEventListener('click', async () => {
          if (!confirm('Cancel this request and stop any future monitoring and follow-up? Emails already sent cannot be recalled.')) return;
          cancel.disabled = true;
          try {
            await pipRequest('/api/shared/cancel', { id: request.id });
            if (viewRevision !== revision) return;
            if (sharedDraftId === request.id) { sharedDraftId = null; $('shared-send').hidden = true; message('shared-preview', ''); }
            await loadShared(viewRevision);
            if (viewRevision === revision) message('shared-status', 'Request cancelled.');
          } catch (error) { if (viewRevision === revision) message('shared-status', error.message); }
          finally { cancel.disabled = false; }
        });
        item.append(cancel);
      }
      list.append(item);
    }
    if (!result.requests.length) list.append(text('li', 'No shared-mailbox requests.'));
    message('shared-status', result.monitor_available && result.listing_monitor_available
      ? 'Pip is monitoring active requests and listing URLs.'
      : 'Monitoring is unavailable; new sends are disabled.');
  }
  $('shared-show').addEventListener('click', async () => {
    const viewRevision = revision;
    try { await loadShared(viewRevision); }
    catch (error) { if (viewRevision === revision) message('shared-status', error.message); }
  });
  $('shared-form').addEventListener('submit', async event => {
    event.preventDefault();
    const viewRevision = revision;
    const button = event.currentTarget.querySelector('button'); button.disabled = true;
    sharedDraftId = null; $('shared-send').hidden = true; message('shared-preview', '');
    $('shared-routing').replaceChildren();
    try {
      const data = await pipRequest('/api/shared/prepare', { checklist_id: $('shared-entry').value,
        name: $('shared-name').value, place: $('shared-place').value, state: $('shared-state').value.trim().toUpperCase(),
        verified: $('shared-consent').checked === true,
        consent: $('shared-consent').checked === true });
      if (viewRevision !== revision) return;
      if (data.routing) {
        $('shared-routing').append(text('p', data.routing.guidance));
        if (data.routing.url) $('shared-routing').append(link('Open official privacy process', data.routing.url));
        if (data.routing.route === 'SUPPRESSION_FLOW') {
          message('shared-status', 'No email was prepared or sent. Complete the broker’s process yourself.');
          return;
        }
      }
      showSharedDraft(data.id, data.draft);
      message('shared-status', 'Review the request before sending. Pip will monitor replies and may send one follow-up.');
    } catch (error) { if (viewRevision === revision) message('shared-status', error.message); }
    finally { button.disabled = false; }
  });
  $('shared-send').addEventListener('click', async () => {
    if (!sharedDraftId || !confirm('Send this request and authorize one automatic follow-up after 14 days?')) return;
    const viewRevision = revision, id = sharedDraftId;
    sharedDraftId = null; $('shared-send').hidden = true;
    message('shared-preview', ''); message('shared-status', 'Sending request…');
    try {
      const data = await pipRequest('/api/shared/send', { id, confirm: true });
      if (viewRevision !== revision) return;
      if (data.checklist_updated === true) await loadEntries(viewRevision);
      let refreshFailed = false;
      try { await loadShared(viewRevision); }
      catch { refreshFailed = true; }
      if (viewRevision === revision) {
        message('shared-status', refreshFailed
          ? `${data.message} Pip’s request status could not be refreshed.` : data.message);
      }
    } catch {
      if (viewRevision === revision) message('shared-status', 'Sending may have failed or completed. Show Pip’s requests and check the status before trying again.');
    }
  });
  async function loadMailConnections(viewRevision) {
    const data = await pipRequest('/api/mail/list', {});
    if (viewRevision !== revision) return;
    for (const provider of ['google', 'microsoft']) {
      $(`mail-${provider}`).hidden = !data.providers.includes(provider);
    }
    const list = $('mail-connections'); list.replaceChildren();
    for (const mailbox of data.mailboxes) {
      const item = document.createElement('li');
      item.append(text('span', `${mailbox.provider === 'google' ? 'Gmail' : 'Outlook'}: ${mailbox.address} `));
      const recent = text('button', 'Show recent sent messages'); recent.type = 'button'; recent.className = 'secondary';
      recent.addEventListener('click', async () => {
        const sequence = ++mailReadSequence;
        recent.disabled = true;
        const messages = $('mail-recent'); messages.replaceChildren();
        const choices = $('mail-link-entry'); choices.replaceChildren();
        const placeholder = text('option', 'Select a checklist entry'); placeholder.value = ''; choices.append(placeholder);
        for (const entry of checklistEntries || []) {
          const option = text('option', entry.broker); option.value = entry.id; choices.append(option);
        }
        message('mail-connect-status', 'Loading sent messages…');
        try {
          const result = await pipRequest('/api/mail/recent', { mailbox_id: mailbox.id });
          if (viewRevision !== revision || sequence !== mailReadSequence) return;
          for (const entry of result.messages) {
            const item = text('li', `${entry.subject || '(No subject)'} · ${entry.recipients.join(', ') || 'No recipient'} · ${entry.sent_at} `);
            const link = text('button', 'Link to checklist'); link.type = 'button'; link.className = 'secondary';
            link.addEventListener('click', async () => {
              const checklistId = choices.value;
              if (!checklistId) return message('mail-connect-status', 'Select a checklist entry first.');
              if (!confirm('Link this sent conversation to the selected entry? No email or notification will be sent.')) return;
              link.disabled = true;
              try {
                const linked = await pipRequest('/api/mail/link', { mailbox_id: mailbox.id, message_id: entry.id,
                  checklist_id: checklistId, mode: 'reminder', consent: true });
                if (viewRevision === revision && sequence === mailReadSequence) {
                  message('mail-connect-status', `Conversation linked. Reminder date: ${linked.due_at.slice(0, 10)}. No notifications or monitoring yet.`);
                }
              } catch (error) {
                if (viewRevision === revision && sequence === mailReadSequence) message('mail-connect-status', error.message);
              } finally { link.disabled = false; }
            });
            item.append(link); messages.append(item);
          }
          if (!result.messages.length) messages.append(text('li', 'No recent sent messages.'));
          message('mail-connect-status', 'Showing up to 10 recent sent messages. Linking does not enable monitoring or notifications yet.');
        } catch (error) {
          if (viewRevision === revision && sequence === mailReadSequence) message('mail-connect-status', error.message);
        } finally { recent.disabled = false; }
      });
      const disconnect = text('button', 'Disconnect'); disconnect.type = 'button'; disconnect.className = 'secondary';
      disconnect.addEventListener('click', async () => {
        if (!confirm('Disconnect this mailbox from Pryvate? Google access will be revoked when possible.')) return;
        mailReadSequence++;
        $('mail-recent').replaceChildren();
        disconnect.disabled = true;
        try {
          const result = await pipRequest('/api/mail/disconnect', { provider: mailbox.provider });
          if (viewRevision !== revision) return;
          await loadMailConnections(viewRevision);
          if (viewRevision === revision) message('mail-connect-status', result.revoked
            ? 'Disconnected from Pryvate and revoked Google access.'
            : 'Disconnected from Pryvate. Revoke Pryvate’s access in your email provider’s security settings too.');
        } catch (error) {
          if (viewRevision === revision) message('mail-connect-status', error.message);
        } finally { disconnect.disabled = false; }
      });
      item.append(recent, disconnect); list.append(item);
    }
    if (!data.mailboxes.length) list.append(text('li', 'No connected mailboxes.'));
  }
  $('mail-manage').addEventListener('click', async () => {
    const viewRevision = revision;
    try { await loadMailConnections(viewRevision); if (viewRevision === revision) message('mail-connect-status', ''); }
    catch (error) { if (viewRevision === revision) message('mail-connect-status', error.message); }
  });
  $('mail-links-show').addEventListener('click', async () => {
    const viewRevision = revision;
    try {
      const data = await pipRequest('/api/mail/linked', {});
      if (viewRevision !== revision) return;
      const list = $('mail-links'); list.replaceChildren();
      if (!data.links.length) list.append(text('li', 'No conversation links.'));
      for (const item of data.links) {
        const name = checklistEntries?.find(entry => entry.id === item.checklist_id)?.broker || 'Checklist entry';
        const row = document.createElement('li');
        const label = text('span', '');
        let monitoring = !!item.monitor_enabled;
        const updateLabel = () => { label.textContent = `${name} · ${item.state} · ${item.due_at.slice(0, 10)} · monitoring ${monitoring ? 'on' : 'off'} `; };
        updateLabel();
        row.append(label);
        if (item.state === 'pending') {
          const check = text('button', 'Check for newer messages'); check.type = 'button'; check.className = 'secondary';
          check.addEventListener('click', async () => {
            check.disabled = true;
            try {
              const result = await pipRequest('/api/mail/check', { id: item.id });
              if (viewRevision !== revision) return;
              if (result.later_message) {
                row.remove();
                message('mail-connect-status', 'A later message was found; the reminder was stopped.');
              } else {
                message('mail-connect-status', monitoring
                  ? 'No later message was found. Automatic monitoring remains enabled.'
                  : 'No later message was found. Automatic monitoring is not enabled.');
              }
            } catch (error) {
              if (viewRevision === revision) message('mail-connect-status', error.message);
            } finally { check.disabled = false; }
          });
          const cancel = text('button', 'Cancel link'); cancel.type = 'button'; cancel.className = 'secondary';
          cancel.addEventListener('click', async () => {
            cancel.disabled = true;
            try {
              await pipRequest('/api/mail/unlink', { id: item.id });
              if (viewRevision === revision) { row.remove(); message('mail-connect-status', 'Conversation link cancelled.'); }
            } catch (error) {
              if (viewRevision === revision) message('mail-connect-status', error.message);
            } finally { cancel.disabled = false; }
          });
          row.append(check);
          if (data.monitor_available || monitoring) {
            const toggle = text('button', monitoring ? 'Stop monitoring' : 'Enable monitoring');
            toggle.type = 'button'; toggle.className = 'secondary';
            toggle.addEventListener('click', async () => {
              const enabled = !monitoring;
              if (enabled && !confirm('Allow Pryvate to periodically check this conversation for later messages? No email will be sent.')) return;
              toggle.disabled = true;
              try {
                const result = await pipRequest('/api/mail/monitor', { id: item.id, enabled, consent: enabled });
                if (viewRevision !== revision) return;
                monitoring = result.monitor_enabled;
                toggle.textContent = monitoring ? 'Stop monitoring' : 'Enable monitoring';
                updateLabel();
                message('mail-connect-status', monitoring ? 'Automatic monitoring enabled.' : 'Automatic monitoring stopped.');
              } catch (error) {
                if (viewRevision === revision) message('mail-connect-status', error.message);
              } finally { toggle.disabled = false; }
            });
            row.append(toggle);
          }
          row.append(cancel);
        }
        list.append(row);
      }
    } catch (error) { if (viewRevision === revision) message('mail-connect-status', error.message); }
  });
  for (const provider of ['google', 'microsoft']) {
    $(`mail-${provider}`).addEventListener('click', async event => {
      if (!$('mail-connect-consent').checked) return message('mail-connect-status', 'Please confirm your consent first.');
      const viewRevision = revision; event.currentTarget.disabled = true;
      try {
        const data = await pipRequest('/api/mail/start', { provider, consent: true });
        if (viewRevision !== revision) return;
        sessionStorage.setItem('pryvate-mail-oauth', JSON.stringify({ state: data.state, provider, user: currentUser.id }));
        location.assign(data.url);
      } catch (error) {
        if (viewRevision === revision) message('mail-connect-status', error.message);
      } finally { event.currentTarget.disabled = false; }
    });
  }
  handleMailCallback = async function () {
    if (!mailCallback) return;
    const callback = mailCallback; mailCallback = null;
    const viewRevision = revision;
    let pending;
    try { pending = JSON.parse(sessionStorage.getItem('pryvate-mail-oauth') || 'null'); }
    catch { pending = null; }
    sessionStorage.removeItem('pryvate-mail-oauth');
    if (!pending || pending.user !== currentUser.id || pending.state !== callback.get('state')
        || pending.provider !== callback.get('provider') || !callback.get('code')) {
      return message('mail-connect-status', 'Mailbox authorization was cancelled or your account changed. Please start again.');
    }
    message('mail-connect-status', 'Connecting your mailbox…');
    try {
      await pipRequest('/api/mail/finish', { provider: pending.provider, state: pending.state, code: callback.get('code') });
      if (viewRevision !== revision) return;
      await loadMailConnections(viewRevision);
      if (viewRevision === revision) message('mail-connect-status', 'Mailbox connected. Link a sent conversation to your checklist; automatic sending is not available.');
    } catch (error) {
      if (viewRevision === revision) message('mail-connect-status', error.message);
    }
  };
  function searchTextHasName(value, name) {
    const words = value => String(value || '').normalize('NFKC').toLocaleLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
    const wanted = words(name);
    if (!wanted.length) return false;
    const tokens = words(value);
    if (wanted.length === 1) return tokens.includes(wanted[0]);
    return tokens.some((token, index) => {
      if (token !== wanted[0]) return false;
      for (let gap = 0; gap <= 2; gap++) {
        if (tokens[index + gap + 1] !== wanted[wanted.length - 1]) continue;
        const middle = tokens.slice(index + 1, index + gap + 1);
        if (middle.every(part => part.length === 1 || wanted.slice(1, -1).includes(part))) return true;
      }
      return false;
    });
  }
  function searchResultHasName(result, name) {
    const href = safeUrl(result.url);
    let path = href ? new URL(href).pathname : '';
    try { path = decodeURIComponent(path); } catch (error) {
      if (!(error instanceof URIError)) throw error;
    }
    return [result.title, path].some(value => searchTextHasName(value, name));
  }
  function searchHasDetail(result, details) {
    const tokens = value => String(value || '').normalize('NFKC').toLocaleLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
    const textFields = [result.title, result.snippet];
    return details.some(detail => {
      const wanted = tokens(detail);
      if (!wanted.length) return false;
      return textFields.some(field => {
        const words = tokens(field);
        return words.some((_, i) => wanted.every((part, offset) => words[i + offset] === part));
      });
    });
  }
  function appendSearchResult(list, result, nameInTitleOrLink, details = []) {
    const item = document.createElement('li');
    const href = safeUrl(result.url);
    item.append(link(result.title, result.url), text('p', result.snippet));
    if (searchHasDetail(result, details)) item.append(text('p', 'An extra detail appears in this result. This does not verify identity.'));
    if (href) {
      const host = new URL(href).hostname;
      const domain = result.broker_domain;
      const listed = typeof domain === 'string' && (host === domain || host.endsWith(`.${domain}`));
      item.append(text('p', `Website: ${host}`));
      item.append(text('p', listed ? 'Site on our broker search list — verify this is a listing' : 'Other public-web result — not identified as a listed broker'));
      if (!listed || !nameInTitleOrLink) {
        list.append(item);
        return;
      }
      const review = text('button', 'Review in checklist');
      review.type = 'button'; review.className = 'secondary';
      review.addEventListener('click', () => {
        $('broker').value = ({ 'spokeo.com': 'Spokeo', 'www.spokeo.com': 'Spokeo',
          'whitepages.com': 'Whitepages', 'www.whitepages.com': 'Whitepages' })[host] || host;
        $('listing').value = href;
        $('optout').value = '';
        $('checklist').scrollIntoView();
        message('entries-status', 'Verify this is your listing and enter the broker’s official opt-out page before adding it.');
      });
      item.append(review);
    }
    list.append(item);
  }
  $('search-form').addEventListener('submit', async event => {
    event.preventDefault(); const viewRevision = revision; lastSearch = null; $('search-results').replaceChildren();
    $('search-mentions-results').replaceChildren(); $('search-mentions').hidden = true; $('search-mentions').open = false;
    $('search-other-results').replaceChildren(); $('search-other').hidden = true; $('search-other').open = false;
    const button = event.currentTarget.querySelector('button'); button.disabled = true;
    // Use name and location for discovery. Address and other details stay in the browser
    // for tentative comparison, so shared-address pages cannot drive the provider query.
    const localDetails = [$('search-address').value, $('search-birthday').value, $('search-phone').value];
    const body = { name: $('search-name').value, place: [$('search-place').value, stateValue('search')].filter(Boolean).join(' '),
      broker: $('search-broker').value, provider: 'tavily', consent: $('search-consent').checked, review: true };
    event.currentTarget.reset();
    syncOtherState('search');
    message('search-status', 'Searching Tavily…');
    try {
      const scopes = body.broker === 'both' ? ['web', 'brokers'] : [body.broker];
      const searches = scopes.flatMap(scope => scope === 'brokers'
        ? Array.from({ length: 6 }, (_, index) => ({ scope, group: index }))
        : [{ scope }]);
      const results = [], seen = new Set(), failures = [];
      let rateLimitRetries = 0;
      for (const [index, search] of searches.entries()) {
        if (viewRevision !== revision) return;
        const { scope, group } = search;
        if (searches.length > 1) message('search-status', `Searching Tavily (${index + 1} of ${searches.length})…`);
        try {
          let data;
          while (true) {
            try {
              data = await pipRequest('/api/search', {
                ...body, broker: scope, ...(group === undefined ? {} : { broker_group: group }),
              });
              break;
            } catch (error) {
              if (!error.retryAfterSeconds || rateLimitRetries >= 2) throw error;
              rateLimitRetries++;
              message('search-status', `Pip is rate-limited. Waiting ${error.retryAfterSeconds} seconds before resuming search (${index + 1} of ${searches.length})…`);
              await new Promise(resolve => setTimeout(resolve, error.retryAfterSeconds * 1000));
              if (viewRevision !== revision) return;
              message('search-status', `Resuming search (${index + 1} of ${searches.length})…`);
            }
          }
          if (viewRevision !== revision) return;
          if (group !== undefined && data.broker_group !== group) {
            failures.push('Grouped broker search is unavailable; remaining groups were not searched.');
            break;
          }
          if (!Array.isArray(data.results)) throw new Error('Search returned invalid results.');
          for (const result of data.results) {
            if (!seen.has(result.url)) { seen.add(result.url); results.push(result); }
          }
        } catch (error) {
          if (viewRevision !== revision) return;
          failures.push(`${scope === 'web' ? 'Public web' : scope === 'brokers' ? `Broker group ${group + 1}` : 'Search'}: ${error.message}`);
          if (error.status === 429) {
            if (index + 1 < searches.length) failures.push('Remaining groups were not searched.');
            break;
          }
        }
      }
      if (body.broker !== 'web' && body.broker !== 'both' && body.broker !== 'brokers'
          && !localDetails.some(detail => detail.trim()) && failures.length === 0) {
        lastSearch = { name: body.name, place: body.place, broker: body.broker,
          results: results.slice(0, 10).map(({ title, snippet }) => ({ title, snippet })) };
      }
      let named = 0, mentions = 0, other = 0;
      for (const result of results) {
        if (searchResultHasName(result, body.name)) {
          named++; appendSearchResult($('search-results'), result, true, localDetails);
        } else if (searchTextHasName(result.snippet, body.name)) {
          mentions++; appendSearchResult($('search-mentions-results'), result, false, localDetails);
        } else {
          other++;
        }
      }
      if (mentions) {
        message('search-mentions-summary', `${mentions} result${mentions === 1 ? '' : 's'} mentioning the name in a snippet`);
        $('search-mentions').hidden = false;
      }
      const noMatches = !named && !mentions && !failures.length
        ? ' No matching name appeared in the returned text. Try another name variation or one broker; another search uses credits.' : '';
      message('search-status', `${named} result${named === 1 ? '' : 's'} with the name in the title or link; ${mentions} with the name in a snippet; ${other} result${other === 1 ? '' : 's'} without the name hidden. Search is incomplete; verify each result independently.${failures.length ? ` Failed: ${failures.join('; ')}` : ''}${noMatches}`);
    } finally { button.disabled = false; }
  });
  $('mail-form').addEventListener('submit', async event => {
    event.preventDefault(); const viewRevision = revision; const button = event.currentTarget.querySelector('button'); button.disabled = true;
    message('mail-result', ''); message('mail-status', 'Reviewing…');
    try {
      const data = await pipRequest('/api/email', { message: $('mail-text').value, ai: $('mail-ai').checked });
      if (viewRevision !== revision) return;
      message('mail-result', data.report + (data.ai ? `\n\nLocal AI explanation (not a verdict):\n${data.ai}` : ''));
      message('mail-status', data.warning || 'Review finished. Indicators and AI can miss scams.');
    } catch (error) { if (viewRevision === revision) message('mail-status', error.message); } finally { button.disabled = false; }
  });
  $('ask-form').addEventListener('submit', async event => {
    event.preventDefault();
    if ($('ask-search').checked && !lastSearch) return message('ask-status', 'Search first, or uncheck search context.');
    if ($('ask-dashboard').checked && dashboardCounts === null) return message('ask-status', 'Load your checklist first, or uncheck dashboard context.');
    const viewRevision = revision; const button = event.currentTarget.querySelector('button'); button.disabled = true;
    message('ask-result', ''); message('ask-status', 'Asking Pip…');
    let question = $('question').value;
    if ($('ask-dashboard').checked) question += `\n\nMy checklist status counts: ${JSON.stringify(dashboardCounts)}`;
    if (question.length > 2000) { button.disabled = false; return message('ask-status', 'Question plus context must be at most 2,000 characters.'); }
    try {
      const data = await pipRequest('/api/ask', { question, search: $('ask-search').checked ? lastSearch : null });
      if (viewRevision !== revision) return;
      message('ask-result', data.answer); message('ask-status', 'Advice only. Verify important details independently.');
    } catch (error) { if (viewRevision === revision) message('ask-status', error.message); } finally { button.disabled = false; }
  });
  supabase.auth.onAuthStateChange((event, session) => {
    if (event === 'PASSWORD_RECOVERY') recovering = true;
    if (event === 'SIGNED_OUT') recovering = false;
    const checkRevision = ++authRevision;
    clearEnrollment();
    $('mfa-challenge-code').value = '';
    setView(null);
    if (session?.user) {
      $('auth').hidden = true;
      $('recovery').hidden = true;
      $('mfa-auth').hidden = false;
      $('mfa-challenge-form').hidden = true;
      message('mfa-auth-status', 'Checking account security…');
    }
    setTimeout(() => {
      if (checkRevision !== authRevision) return;
      checkMfa(session, checkRevision);
      if (event === 'INITIAL_SESSION') {
        const callback = new URL(location.href);
        if (callback.searchParams.has('code')) {
          callback.searchParams.delete('code');
          callback.searchParams.delete('sb_flow_id');
          history.replaceState(null, '', callback.pathname + callback.search + callback.hash);
          const target = session?.user ? ($('account').hidden ? 'entries-status' : 'account-status') : 'auth-status';
          message(target, 'This link could not be verified. Request a new link and open it in the same browser and device.');
        }
      }
    }, 0);
  });
}
