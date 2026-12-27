import { captureSessionSnapshot, isSessionCurrent } from './sessionAuth';

const getAuthUrl = () => {
  const envUrl = (import.meta.env.VITE_AUTH_URL || import.meta.env.VITE_API_URL || '').trim().replace(/\/$/, '');
  if (envUrl) return envUrl;
  if (typeof window !== 'undefined' && window.location.hostname && !window.location.hostname.includes('localhost') && !window.location.hostname.includes('127.0.0.1')) {
    return 'https://depin-guard-backend-nsvs.onrender.com';
  }
  return '';
};

export const authFetch = async (path, options = {}) => {
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  const authUrl = getAuthUrl();
  const url = path.startsWith('http') ? path : `${authUrl}${cleanPath}`;

  const { sessionSnapshot, ...fetchOptions } = options;
  const snap = sessionSnapshot || captureSessionSnapshot();
  if (sessionSnapshot && !isSessionCurrent(sessionSnapshot)) {
    const err = new Error('Session changed; request cancelled.');
    err.code = 'STALE_SESSION';
    throw err;
  }

  const headers = {
    'Content-Type': 'application/json',
    ...fetchOptions.headers,
  };

  if (snap.token) {
    headers.Authorization = `Bearer ${snap.token}`;
  }

  const response = await fetch(url, { ...fetchOptions, headers });
  if (sessionSnapshot && !isSessionCurrent(sessionSnapshot)) {
    return null;
  }
  return response;
};