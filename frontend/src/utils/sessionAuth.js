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

export const getStoredToken = () => (
  localStorage.getItem('token') || sessionStorage.getItem('token') || ''
);

export const getSessionEpoch = () => localStorage.getItem('sessionEpoch') || '0';

const bumpSessionEpoch = () => {
  const next = String((parseInt(getSessionEpoch(), 10) || 0) + 1);
  localStorage.setItem('sessionEpoch', next);
  return next;
};

export const captureSessionSnapshot = () => ({
  token: getStoredToken(),
  email: (localStorage.getItem('userEmail') || '').trim().toLowerCase(),
  epoch: getSessionEpoch(),
});

export const isSessionCurrent = (snapshot) => {
  if (!snapshot || !snapshot.token) return false;
  if (snapshot.token !== getStoredToken()) return false;
  if (snapshot.epoch !== getSessionEpoch()) return false;
  if (snapshot.email) {
    const currentEmail = (localStorage.getItem('userEmail') || '').trim().toLowerCase();
    if (currentEmail && currentEmail !== snapshot.email) return false;
  }
  return true;
};

export const storeAuthToken = (token, rememberMe) => {
  bumpSessionEpoch();
  if (rememberMe) {
    localStorage.setItem('token', token);
    sessionStorage.removeItem('token');
  } else {
    sessionStorage.setItem('token', token);
    localStorage.removeItem('token');
  }
};

export const clearAuthStorage = (expectedSnapshot = null) => {
  if (expectedSnapshot && !isSessionCurrent(expectedSnapshot)) {
    return false;
  }
  bumpSessionEpoch();
  localStorage.removeItem('token');
  localStorage.removeItem('isAuthenticated');
  localStorage.removeItem('userEmail');
  localStorage.removeItem('userName');
  localStorage.removeItem('userPhone');
  localStorage.removeItem('savedEmail');
  localStorage.removeItem('rememberMe');
  localStorage.removeItem('iot-settings');
  localStorage.removeItem('depin_recent_frames');
  localStorage.removeItem('security_unlocked');
  sessionStorage.removeItem('token');
  sessionStorage.removeItem('depin_recent_frames');
  return true;
};

export const storeUserProfile = (profile = {}, expectedSnapshot = null) => {
  if (expectedSnapshot && !isSessionCurrent(expectedSnapshot)) {
    return false;
  }
  if (profile.email) {
    const normalizedEmail = String(profile.email).trim().toLowerCase();
    localStorage.setItem('userEmail', normalizedEmail);
    localStorage.setItem('savedEmail', normalizedEmail);
  }
  if (profile.full_name) {
    localStorage.setItem('userName', String(profile.full_name));
  } else if ('full_name' in profile) {
    localStorage.removeItem('userName');
  }
  if (profile.phone) {
    localStorage.setItem('userPhone', String(profile.phone));
  } else if ('phone' in profile) {
    localStorage.removeItem('userPhone');
  }
  return true;
};

export const saveSessionPreferences = (settings = {}, expectedSnapshot = null) => {
  if (expectedSnapshot && !isSessionCurrent(expectedSnapshot)) {
    return false;
  }
  const ownerEmail = (expectedSnapshot?.email || localStorage.getItem('userEmail') || '').trim().toLowerCase();
  const prefs = { ownerEmail };
  for (const key of PREFERENCE_KEYS) {
    if (key in settings && settings[key] !== undefined) {
      prefs[key] = settings[key];
    }
  }
  localStorage.setItem('iot-settings', JSON.stringify(prefs));
  return true;
};

export const loadSessionPreferences = () => {
  try {
    const raw = localStorage.getItem('iot-settings');
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return {};
    const currentEmail = (localStorage.getItem('userEmail') || '').trim().toLowerCase();
    const ownerEmail = String(parsed.ownerEmail || '').trim().toLowerCase();
    if (!ownerEmail || !currentEmail || ownerEmail !== currentEmail) {
      return {};
    }
    const clean = {};
    for (const key of PREFERENCE_KEYS) {
      if (key in parsed) {
        clean[key] = parsed[key];
      }
    }
    return clean;
  } catch {
    return {};
  }
};
