import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const sessionUrl = pathToFileURL(path.resolve(import.meta.dirname, '../src/utils/sessionAuth.js')).href;
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'depin-twotab-tests-'));

function loadWithMockEnv(relSrcPath, outName) {
  const srcPath = path.resolve(import.meta.dirname, relSrcPath);
  let code = fs.readFileSync(srcPath, 'utf8');
  code = code.replaceAll("from './sessionAuth'", `from '${sessionUrl}'`);
  code = code.replaceAll(
    'import.meta.env',
    '({ VITE_API_URL: "http://mock.local", VITE_AUTH_URL: "http://mock.local" })'
  );
  const out = path.join(tmpDir, outName);
  fs.writeFileSync(out, code, 'utf8');
  return pathToFileURL(out).href;
}

function createStorage(initial = {}) {
  const map = new Map(Object.entries(initial).map(([k, v]) => [k, String(v)]));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: (k) => { map.delete(k); },
    clear: () => { map.clear(); },
    keys: () => Array.from(map.keys()),
  };
}

function withTab(tabSessionStorage, fn) {
  globalThis.sessionStorage = tabSessionStorage;
  return fn();
}

try {
  const apiUrl = loadWithMockEnv('../src/utils/api.js', 'api_shim.mjs');
  const authApiUrl = loadWithMockEnv('../src/utils/authApi.js', 'authApi_shim.mjs');

  // Shared localStorage pre-seeded with legacy mixed-scope keys + unrelated device theme
  const sharedLocalStorage = createStorage({
    theme: 'light',
    token: 'legacy-token',
    isAuthenticated: 'true',
    userEmail: 'legacy@example.com',
    userName: 'Legacy User',
    userPhone: '0000000000',
    savedEmail: 'legacy@example.com',
    rememberMe: 'true',
    sessionEpoch: '7',
    'iot-settings': JSON.stringify({ density: 'spacious', ownerEmail: 'legacy@example.com' }),
    depin_recent_frames: '[]',
    security_unlocked: 'true',
  });
  const tabAStorage = createStorage();
  const tabBStorage = createStorage();
  const freshTabStorage = createStorage();

  globalThis.localStorage = sharedLocalStorage;
  globalThis.window = { location: { hostname: 'localhost', href: '/settings' } };

  const sessionAuth = await import(sessionUrl);
  const { authenticatedFetch } = await import(apiUrl);
  const { authFetch } = await import(authApiUrl);

  // 1. Legacy localStorage keys are never recovered as an active authenticated session
  withTab(tabAStorage, () => {
    assert.equal(sessionAuth.getStoredToken(), '');
    assert.equal(sessionAuth.getCurrentUser(), null);
    assert.deepEqual(sessionAuth.loadSessionPreferences(), {});
  });

  // 2. Account A signs into Tab A; legacy auth keys purged while non-personal theme stays
  const snapA = withTab(tabAStorage, () => {
    const snap = sessionAuth.createAuthSession({
      token: 'tok-A',
      email: 'a@example.com',
      full_name: 'Alice',
      phone: '9999999999',
      bio: 'Alice bio',
    });
    sessionAuth.saveSessionPreferences({ density: 'compact', refreshInterval: '30', theme: 'dark' }, snap);
    return snap;
  });
  assert.deepEqual(sharedLocalStorage.keys(), ['theme']);
  assert.equal(sharedLocalStorage.getItem('theme'), 'light');

  // 3. Account B signs into Tab B with empty phone/bio
  const snapB = withTab(tabBStorage, () => sessionAuth.createAuthSession({
    token: 'tok-B',
    email: 'b@example.com',
    full_name: 'Bob',
    phone: '',
    bio: '',
  }));

  // 4. Reopening/remounting Settings in Tab A reads ONLY Account A's token, identity, and preferences
  withTab(tabAStorage, () => {
    const remountSnapA = sessionAuth.captureSessionSnapshot();
    const userA = sessionAuth.getCurrentUser();
    const prefsA = sessionAuth.loadSessionPreferences();
    assert.equal(remountSnapA.token, 'tok-A');
    assert.equal(remountSnapA.email, 'a@example.com');
    assert.deepEqual(userA, {
      email: 'a@example.com',
      full_name: 'Alice',
      phone: '9999999999',
      bio: 'Alice bio',
    });
    assert.deepEqual(prefsA, { density: 'compact', refreshInterval: '30', theme: 'dark' });
  });

  // 5. Reopening/remounting Settings in Tab B reads ONLY Account B's token, identity, and empty prefs
  withTab(tabBStorage, () => {
    const remountSnapB = sessionAuth.captureSessionSnapshot();
    const userB = sessionAuth.getCurrentUser();
    const prefsB = sessionAuth.loadSessionPreferences();
    assert.equal(remountSnapB.token, 'tok-B');
    assert.equal(remountSnapB.email, 'b@example.com');
    assert.deepEqual(userB, {
      email: 'b@example.com',
      full_name: 'Bob',
      phone: '',
      bio: '',
    });
    assert.deepEqual(prefsB, {});
  });

  // 6. Delayed profile response belonging to Tab A cannot modify Tab B
  let resolveAProfile;
  globalThis.fetch = () => new Promise((res) => { resolveAProfile = res; });
  const pendingAProfile = withTab(tabAStorage, () => authFetch('/profile', { sessionSnapshot: snapA }));
  // Tab B stays active when Tab A's response resolves
  globalThis.sessionStorage = tabBStorage;
  resolveAProfile({ status: 200, ok: true, json: async () => ({ profile: { email: 'a@example.com', full_name: 'Alice', phone: '999' } }) });
  assert.equal(await pendingAProfile, null);
  assert.equal(sessionAuth.storeUserProfile({ email: 'a@example.com', full_name: 'Alice', phone: '999' }, snapA), false);
  assert.equal(sessionAuth.getCurrentUser().email, 'b@example.com');
  assert.equal(sessionAuth.getCurrentUser().full_name, 'Bob');
  assert.equal(sessionAuth.getCurrentUser().phone, '');

  // 7. Delayed 401 belonging to Tab A cannot erase Tab B's session
  let resolveA401;
  globalThis.fetch = () => new Promise((res) => { resolveA401 = res; });
  const pendingA401 = withTab(tabAStorage, () => authenticatedFetch('/api/dashboard', { sessionSnapshot: snapA }));
  globalThis.sessionStorage = tabBStorage;
  resolveA401({ status: 401, ok: false });
  assert.equal(await pendingA401, null);
  assert.equal(sessionAuth.getStoredToken(), 'tok-B');
  assert.equal(globalThis.window.location.href, '/settings');

  // 8. Logout in Tab A does not corrupt or clear Tab B
  withTab(tabAStorage, () => {
    assert.equal(sessionAuth.clearAuthStorage(snapA), true);
    assert.equal(sessionAuth.getStoredToken(), '');
    assert.equal(sessionAuth.getCurrentUser(), null);
  });
  withTab(tabBStorage, () => {
    assert.equal(sessionAuth.getStoredToken(), 'tok-B');
    assert.equal(sessionAuth.getCurrentUser().email, 'b@example.com');
    assert.equal(sessionAuth.getCurrentUser().full_name, 'Bob');
  });

  // 9. Opening a new browser tab has no persisted login (Remember Me disabled)
  withTab(freshTabStorage, () => {
    assert.equal(sessionAuth.getStoredToken(), '');
    assert.equal(sessionAuth.getCurrentUser(), null);
  });

  // 10. Stale form submission after account switch inside Tab B aborts before fetch
  let fetchCalls = 0;
  globalThis.fetch = async () => { fetchCalls += 1; return { status: 200, ok: true }; };
  withTab(tabBStorage, () => {
    sessionAuth.createAuthSession({ token: 'tok-C', email: 'c@example.com', full_name: 'Carol', phone: '', bio: '' });
  });
  await assert.rejects(
    () => withTab(tabBStorage, () => authFetch('/profile', { method: 'POST', sessionSnapshot: snapB, body: '{}' })),
    (err) => err && err.code === 'STALE_SESSION'
  );
  assert.equal(fetchCalls, 0);

  // Shared localStorage remains clean of all auth/profile/preference state
  assert.deepEqual(sharedLocalStorage.keys(), ['theme']);
  assert.equal(sharedLocalStorage.getItem('theme'), 'light');

  console.log('TWO_TAB_ISOLATION_TESTS_PASSED=10');
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
