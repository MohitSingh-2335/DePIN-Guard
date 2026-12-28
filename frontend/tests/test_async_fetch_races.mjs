import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const sessionUrl = pathToFileURL(path.resolve(import.meta.dirname, '../src/utils/sessionAuth.js')).href;
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'depin-async-tests-'));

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

function createStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: (k) => { map.delete(k); },
    clear: () => { map.clear(); },
  };
}

try {
  const apiUrl = loadWithMockEnv('../src/utils/api.js', 'api_shim.mjs');
  const authApiUrl = loadWithMockEnv('../src/utils/authApi.js', 'authApi_shim.mjs');

  globalThis.localStorage = createStorage();
  globalThis.sessionStorage = createStorage();
  globalThis.window = { location: { hostname: 'localhost', href: '/settings' } };

  const sessionAuth = await import(sessionUrl);
  const { authenticatedFetch } = await import(apiUrl);
  const { authFetch } = await import(authApiUrl);

  // 1. Delayed 401 from Account A must not clear Account B's newer session or redirect
  sessionAuth.createAuthSession({ token: 'tok-A', email: 'a@example.com', full_name: 'Alice', phone: '999' });
  let resolveA401;
  globalThis.fetch = () => new Promise((res) => { resolveA401 = res; });
  const pA401 = authenticatedFetch('/api/dashboard');
  sessionAuth.createAuthSession({ token: 'tok-B', email: 'b@example.com', full_name: 'Bob', phone: '' });
  resolveA401({ status: 401, ok: false });
  assert.equal(await pA401, null);
  assert.equal(sessionAuth.getStoredToken(), 'tok-B');
  assert.equal(globalThis.window.location.href, '/settings');

  // 2. Delayed 200 from Account B must return null once Account C is active
  const snapB = sessionAuth.captureSessionSnapshot();
  let resolveB200;
  globalThis.fetch = () => new Promise((res) => { resolveB200 = res; });
  const pB200 = authenticatedFetch('/api/dashboard');
  sessionAuth.createAuthSession({ token: 'tok-C', email: 'c@example.com', full_name: 'Carol', phone: '' });
  resolveB200({ status: 200, ok: true, json: async () => ({ secret: 'from-B' }) });
  assert.equal(await pB200, null);

  // 3. Stale request using Account B snapshot after Account C logged in must abort before fetch
  let fetchCalls = 0;
  globalThis.fetch = async () => { fetchCalls += 1; return { status: 200, ok: true }; };
  await assert.rejects(
    () => authFetch('/profile', { method: 'POST', sessionSnapshot: snapB, body: '{}' }),
    (err) => err && err.code === 'STALE_SESSION'
  );
  assert.equal(fetchCalls, 0);

  // 4. Delayed 200 from authFetch with snapshot returns null when session changed mid-flight
  const snapC = sessionAuth.captureSessionSnapshot();
  let resolveC200;
  globalThis.fetch = () => new Promise((res) => { resolveC200 = res; });
  const pC200 = authFetch('/profile', { sessionSnapshot: snapC });
  sessionAuth.clearAuthStorage(snapC);
  resolveC200({ status: 200, ok: true });
  assert.equal(await pC200, null);

  // 5. Real 401 on current session clears storage and redirects to /login
  sessionAuth.createAuthSession({ token: 'tok-D', email: 'd@example.com', full_name: 'Dan', phone: '' });
  globalThis.fetch = async () => ({ status: 401, ok: false });
  assert.equal(await authenticatedFetch('/api/dashboard'), null);
  assert.equal(sessionAuth.getStoredToken(), '');
  assert.equal(globalThis.window.location.href, '/login');

  console.log('ASYNC_FETCH_RACE_TESTS_PASSED=5');
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
