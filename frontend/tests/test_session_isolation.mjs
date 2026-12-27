import assert from 'node:assert/strict';
import {
  captureSessionSnapshot,
  clearAuthStorage,
  createAuthSession,
  getCurrentUser,
  getStoredToken,
  isSessionCurrent,
  loadSessionPreferences,
  saveSessionPreferences,
  storeAuthToken,
  storeUserProfile,
} from '../src/utils/sessionAuth.js';

function createStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: (k) => { map.delete(k); },
    clear: () => { map.clear(); },
    keys: () => Array.from(map.keys()),
  };
}

globalThis.localStorage = createStorage();
globalThis.sessionStorage = createStorage();

// Keep unrelated device preference untouched while purging legacy auth keys
globalThis.localStorage.setItem('theme', 'light');
globalThis.localStorage.setItem('userEmail', 'stale@example.com');
globalThis.localStorage.setItem('rememberMe', 'true');

// 1. Account A logs in with profile + phone + preferences
const snapA = createAuthSession({
  token: 'tok-A',
  email: ' A@Example.com ',
  full_name: 'Alice',
  phone: '9999999999',
  bio: 'Alice bio',
});
assert.equal(getStoredToken(), 'tok-A');
assert.equal(isSessionCurrent(snapA), true);
assert.equal(globalThis.localStorage.getItem('theme'), 'light');
assert.equal(globalThis.localStorage.getItem('userEmail'), null);
assert.equal(globalThis.localStorage.getItem('rememberMe'), null);

assert.equal(saveSessionPreferences({
  fullName: 'Alice',
  email: 'a@example.com',
  phone: '9999999999',
  bio: 'Alice private bio',
  theme: 'light',
  refreshInterval: '30',
  density: 'compact',
}, snapA), true);

const rawPrefsA = loadSessionPreferences();
assert.equal('fullName' in rawPrefsA, false);
assert.equal('email' in rawPrefsA, false);
assert.equal('phone' in rawPrefsA, false);
assert.equal('bio' in rawPrefsA, false);
assert.equal(rawPrefsA.theme, 'light');
assert.equal(rawPrefsA.density, 'compact');
assert.deepEqual(globalThis.localStorage.keys(), ['theme']);

// 2. Account A logs out; Account B logs in with empty phone/bio
assert.equal(clearAuthStorage(snapA), true);
assert.equal(getStoredToken(), '');
assert.equal(getCurrentUser(), null);
assert.deepEqual(loadSessionPreferences(), {});

const snapB = createAuthSession({
  token: 'tok-B',
  email: 'b@example.com',
  full_name: 'Bob',
  phone: '',
  bio: '',
});
assert.equal(isSessionCurrent(snapB), true);
assert.equal(isSessionCurrent(snapA), false);
assert.deepEqual(getCurrentUser(), {
  email: 'b@example.com',
  full_name: 'Bob',
  phone: '',
  bio: '',
});
assert.deepEqual(loadSessionPreferences(), {});

// 3. Delayed profile/preference writes from Account A cannot overwrite Account B
assert.equal(saveSessionPreferences({ theme: 'dark', density: 'compact' }, snapA), false);
assert.equal(storeUserProfile({ email: 'a@example.com', full_name: 'Alice', phone: '999', bio: 'Alice' }, snapA), false);
assert.equal(getCurrentUser().email, 'b@example.com');
assert.equal(getCurrentUser().full_name, 'Bob');
assert.equal(getCurrentUser().phone, '');
assert.equal(getCurrentUser().bio, '');
assert.deepEqual(loadSessionPreferences(), {});

// 4. Delayed 401 from Account A cannot clear Account B's active session
assert.equal(clearAuthStorage(snapA), false);
assert.equal(getStoredToken(), 'tok-B');
assert.equal(getCurrentUser().email, 'b@example.com');

// 5. storeAuthToken compatibility creates a fresh tab-scoped session
storeAuthToken('tok-C');
const snapC = captureSessionSnapshot();
assert.equal(isSessionCurrent(snapB), false);
assert.equal(isSessionCurrent(snapC), true);
assert.equal(getStoredToken(), 'tok-C');
assert.equal(getCurrentUser().phone, '');
assert.equal(getCurrentUser().bio, '');
assert.deepEqual(globalThis.localStorage.keys(), ['theme']);

console.log('SESSION_ISOLATION_TESTS_PASSED=5');
