const SESSION_KEY = 'depin_auth_session';

const LEGACY_KEYS = [
  'token',
  'isAuthenticated',
  'userEmail',
  'userName',
  'userPhone',
  'savedEmail',
  'rememberMe',
  'sessionEpoch',
  'iot-settings',
  'depin_recent_frames',
  'security_unlocked',
];

const PREFERENCE_KEYS = [
  'emailNotifications',
  'smsNotifications',
  'alertNotifications',
  'autoRefresh',
  'refreshInterval',
  'dataRetention',
  'theme',
  'language',
  'density',
];

const generateSessionId = () => {
  if (typeof globalThis.crypto?.randomUUID === 'function') {
    return globalThis.crypto.randomUUID();
  }
  return `sess-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
};

const purgeLegacyAuthKeys = () => {
  // Remove obsolete split-scope auth keys without clearing unrelated device settings (e.g. theme)
  for (const key of LEGACY_KEYS) {
    try { localStorage.removeItem(key); } catch { /* ignore storage errors */ }
  }
  try { sessionStorage.removeItem('token'); } catch { /* ignore storage errors */ }
  try { sessionStorage.removeItem('depin_recent_frames'); } catch { /* ignore storage errors */ }
};

const readTabSession = () => {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return null;
    if (typeof parsed.token !== 'string' || !parsed.token) return null;
    if (typeof parsed.sessionId !== 'string' || !parsed.sessionId) return null;
    return {
      sessionId: parsed.sessionId,
      token: parsed.token,
      email: String(parsed.email || '').trim().toLowerCase(),
      full_name: parsed.full_name ? String(parsed.full_name) : '',
      phone: parsed.phone ? String(parsed.phone) : '',
      bio: parsed.bio ? String(parsed.bio) : '',
      role: String(parsed.role || 'user').trim().toLowerCase() || 'user',
      preferences: (parsed.preferences && typeof parsed.preferences === 'object') ? parsed.preferences : {},
    };
  } catch {
    return null;
  }
};

const writeTabSession = (session) => {
  sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
};

export const getStoredToken = () => readTabSession()?.token || '';

export const getCurrentUser = () => {
  const s = readTabSession();
  if (!s) return null;
  return {
    email: s.email,
    full_name: s.full_name,
    phone: s.phone,
    bio: s.bio,
  };
};

export const captureSessionSnapshot = () => {
  const s = readTabSession();
  if (!s) return { sessionId: '', token: '', email: '' };
  return {
    sessionId: s.sessionId,
    token: s.token,
    email: s.email,
  };
};

export const isSessionCurrent = (snapshot) => {
  if (!snapshot || !snapshot.token || !snapshot.sessionId) return false;
  const s = readTabSession();
  if (!s) return false;
  return s.sessionId === snapshot.sessionId && s.token === snapshot.token;
};

export const createAuthSession = ({ token, email = '', full_name = '', phone = '', bio = '', role = 'user' } = {}) => {
  if (!token) return null;
  purgeLegacyAuthKeys();
  const normalizedEmail = String(email || '').trim().toLowerCase();
  const session = {
    sessionId: generateSessionId(),
    token: String(token),
    email: normalizedEmail,
    full_name: full_name ? String(full_name) : '',
    phone: phone ? String(phone) : '',
    bio: bio ? String(bio) : '',
    role: String(role || 'user').trim().toLowerCase() || 'user',
    preferences: {},
  };
  writeTabSession(session);
  return {
    sessionId: session.sessionId,
    token: session.token,
    email: session.email,
  };
};

export const isDemoSession = () => readTabSession()?.role === 'demo';

export const storeAuthToken = (token) => {
  createAuthSession({ token });
};

export const clearAuthStorage = (expectedSnapshot = null) => {
  if (expectedSnapshot && !isSessionCurrent(expectedSnapshot)) {
    return false;
  }
  try { sessionStorage.removeItem(SESSION_KEY); } catch { /* ignore storage errors */ }
  purgeLegacyAuthKeys();
  return true;
};

export const storeUserProfile = (profile = {}, expectedSnapshot = null) => {
  const s = readTabSession();
  if (!s) return false;
  if (expectedSnapshot && (s.sessionId !== expectedSnapshot.sessionId || s.token !== expectedSnapshot.token)) {
    return false;
  }
  const updated = { ...s };
  if ('email' in profile && profile.email) {
    updated.email = String(profile.email).trim().toLowerCase();
  }
  if ('full_name' in profile) {
    updated.full_name = profile.full_name ? String(profile.full_name) : '';
  }
  if ('phone' in profile) {
    updated.phone = profile.phone ? String(profile.phone) : '';
  }
  if ('bio' in profile) {
    updated.bio = profile.bio ? String(profile.bio) : '';
  }
  writeTabSession(updated);
  return true;
};

export const saveSessionPreferences = (settings = {}, expectedSnapshot = null) => {
  const s = readTabSession();
  if (!s) return false;
  if (expectedSnapshot && (s.sessionId !== expectedSnapshot.sessionId || s.token !== expectedSnapshot.token)) {
    return false;
  }
  const prefs = {};
  for (const key of PREFERENCE_KEYS) {
    if (key in settings && settings[key] !== undefined) {
      prefs[key] = settings[key];
    }
  }
  writeTabSession({ ...s, preferences: prefs });
  return true;
};

export const loadSessionPreferences = () => {
  const s = readTabSession();
  if (!s || !s.preferences) return {};
  const clean = {};
  for (const key of PREFERENCE_KEYS) {
    if (key in s.preferences) {
      clean[key] = s.preferences[key];
    }
  }
  return clean;
};
