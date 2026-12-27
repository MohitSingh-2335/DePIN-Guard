import { useState, useEffect, useCallback, useRef } from 'react';
import toast from 'react-hot-toast';
import Layout from '../components/layout/Layout';
import { authFetch } from '../utils/authApi';
import { authenticatedFetch, formatUtcTimestamp } from '../utils/api';
import {
  captureSessionSnapshot,
  clearAuthStorage,
  isSessionCurrent,
  loadSessionPreferences,
  saveSessionPreferences,
  storeUserProfile,
} from '../utils/sessionAuth';
import './SettingsPage.css';

const NAV_GROUPS = [
  {
    group: 'Account',
    items: [
      { id: 'profile', label: 'Profile', icon: 'M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z' },
      { id: 'security', label: 'Security', icon: 'M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z' },
      { id: 'notifications', label: 'Notifications', icon: 'M15 17h5l-1.405-1.405A2.032 2.032 0 0118 14.158V11a6.002 6.002 0 00-4-5.659V5a2 2 0 10-4 0v.341C7.67 6.165 6 8.388 6 11v3.159c0 .538-.214 1.055-.595 1.436L4 17h5m6 0v1a3 3 0 11-6 0v-1m6 0H9' },
    ],
  },
  {
    group: 'Preferences',
    items: [
      { id: 'appearance', label: 'Appearance', icon: 'M7 21a4 4 0 01-4-4V5a2 2 0 012-2h4a2 2 0 012 2v12a4 4 0 01-4 4zm0 0h12a2 2 0 002-2v-4a2 2 0 00-2-2h-2.343M11 7.343l1.657-1.657a2 2 0 012.828 0l2.829 2.829a2 2 0 010 2.828l-8.486 8.485M7 17h.01' },
      { id: 'devices', label: 'Devices', icon: 'M9 3H5a2 2 0 00-2 2v4m6-6h10a2 2 0 012 2v4M9 3v18m0 0h10a2 2 0 002-2V9M9 21H5a2 2 0 01-2-2V9m0 0h18' },
    ],
  },
];

const DEFAULT_SETTINGS = {
  fullName: '', email: '', phone: '', bio: '',
  emailNotifications: true,
  smsNotifications: false,
  alertNotifications: true,
  autoRefresh: true,
  refreshInterval: '6',
  dataRetention: '90',
  theme: 'dark',
  language: 'en',
  density: 'comfortable',
};

const detectBrowserDevice = () => {
  if (typeof navigator === 'undefined') return 'Web Browser Session';
  const ua = navigator.userAgent || '';
  const browser = ua.includes('Edg')
    ? 'Microsoft Edge'
    : ua.includes('Chrome')
    ? 'Google Chrome'
    : ua.includes('Firefox')
    ? 'Mozilla Firefox'
    : ua.includes('Safari')
    ? 'Apple Safari'
    : 'Web Browser';
  const os = ua.includes('Win')
    ? 'Windows'
    : ua.includes('Mac')
    ? 'macOS'
    : ua.includes('Linux')
    ? 'Linux'
    : ua.includes('Android')
    ? 'Android'
    : 'OS';
  return `${browser} on ${os}`;
};

const Toggle = ({ checked, onChange, disabled = false }) => (
  <label className={`sp-toggle${disabled ? ' sp-toggle--disabled' : ''}`}>
    <input
      type="checkbox"
      checked={checked}
      disabled={disabled}
      onChange={e => !disabled && onChange(e.target.checked)}
    />
    <span className="sp-toggle-track">
      <span className="sp-toggle-thumb" />
    </span>
  </label>
);

const Field = ({ label, hint, children }) => (
  <div className="sp-field">
    <label className="sp-field-label">
      {label}
      {hint && <span className="sp-field-hint">{hint}</span>}
    </label>
    {children}
  </div>
);

const Icon = ({ d }) => (
  <svg width="16" height="16" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d={d} />
  </svg>
);

export default function SettingsPage() {
  const [activeTab, setActiveTab] = useState('profile');
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const [original, setOriginal] = useState(null);
  const [lastLogin, setLastLogin] = useState(null);
  const [isSaving, setIsSaving] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [userRole, setUserRole] = useState('user');
  const [pw, setPw] = useState({ current: '', newPass: '', confirm: '', show: false });
  const [pwMsg, setPwMsg] = useState(null);
  const sessionRef = useRef(captureSessionSnapshot());

  const handleStaleSession = useCallback(() => {
    setSettings(DEFAULT_SETTINGS);
    setOriginal(DEFAULT_SETTINGS);
    setLastLogin(null);
    setUserRole('user');
    window.location.href = '/login';
  }, []);

  useEffect(() => {
    const onStorage = (e) => {
      if (e.key === 'token' || e.key === 'sessionEpoch' || e.key === 'userEmail' || e.key === null) {
        if (!isSessionCurrent(sessionRef.current)) {
          handleStaleSession();
        }
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [handleStaleSession]);

  useEffect(() => {
    let active = true;
    const snap = sessionRef.current;
    const load = async () => {
      if (!isSessionCurrent(snap)) {
        handleStaleSession();
        return;
      }
      const savedPrefs = loadSessionPreferences();
      const email = localStorage.getItem('userEmail') || '';
      const name = localStorage.getItem('userName') || '';

      let profileData = {};
      try {
        const res = await authFetch('/profile', { sessionSnapshot: snap });
        if (!active || !isSessionCurrent(snap)) return;
        if (res && res.status === 401) {
          if (clearAuthStorage(snap)) window.location.href = '/login';
          return;
        }
        if (res && res.ok) {
          const { profile = {} } = await res.json();
          if (!active || !isSessionCurrent(snap)) return;
          profileData = profile;
          storeUserProfile(profile, snap);
          if (profile.last_login) setLastLogin(profile.last_login);
          if (profile.role) setUserRole(String(profile.role).toLowerCase());
        }
      } catch {
        if (!active || !isSessionCurrent(snap)) return;
      }

      if (!active || !isSessionCurrent(snap)) return;
      const remoteSettings = profileData.settings || {};
      const merged = {
        ...DEFAULT_SETTINGS,
        ...savedPrefs,
        emailNotifications: remoteSettings.email_notifications ?? savedPrefs.emailNotifications ?? true,
        smsNotifications: remoteSettings.sms_notifications ?? savedPrefs.smsNotifications ?? false,
        alertNotifications: remoteSettings.alert_notifications ?? savedPrefs.alertNotifications ?? true,
        autoRefresh: remoteSettings.auto_refresh ?? savedPrefs.autoRefresh ?? true,
        refreshInterval: String(remoteSettings.refresh_interval ?? savedPrefs.refreshInterval ?? '6'),
        dataRetention: String(remoteSettings.data_retention ?? savedPrefs.dataRetention ?? '90'),
        theme: remoteSettings.theme ?? savedPrefs.theme ?? 'dark',
        language: remoteSettings.language ?? savedPrefs.language ?? 'en',
        fullName: profileData.full_name ?? name ?? '',
        email: profileData.email ?? email ?? '',
        phone: profileData.phone ?? '',
        bio: profileData.bio ?? '',
      };

      setSettings(merged);
      setOriginal(merged);
      setIsLoading(false);
    };
    load();
    return () => { active = false; };
  }, [handleStaleSession]);

  useEffect(() => {
    const root = document.documentElement;
    if (settings.theme === 'auto') {
      root.removeAttribute('data-theme');
      root.style.colorScheme = 'auto';
    } else {
      root.setAttribute('data-theme', settings.theme);
      root.style.colorScheme = settings.theme;
    }
  }, [settings.theme]);

  useEffect(() => {
    document.documentElement.setAttribute('data-density', settings.density);
  }, [settings.density]);

  const hasChanges = original !== null && JSON.stringify(settings) !== JSON.stringify(original);
  const set = useCallback((k, v) => setSettings(p => ({ ...p, [k]: v })), []);

  const handleSave = async () => {
    const snap = sessionRef.current;
    if (!isSessionCurrent(snap)) {
      toast.error('Session changed. Please sign in again.');
      handleStaleSession();
      return;
    }
    setIsSaving(true);
    try {
      const res = await authFetch('/profile', {
        method: 'POST',
        sessionSnapshot: snap,
        body: JSON.stringify({
          full_name: settings.fullName,
          phone: settings.phone,
          bio: settings.bio,
          email_notifications: settings.emailNotifications,
          sms_notifications: settings.smsNotifications,
          alert_notifications: settings.alertNotifications,
          auto_refresh: settings.autoRefresh,
          refresh_interval: String(settings.refreshInterval),
          data_retention: String(settings.dataRetention),
          theme: settings.theme,
          language: settings.language,
        }),
      });
      if (!res || !isSessionCurrent(snap)) return;
      if (res.status === 401) {
        if (clearAuthStorage(snap)) window.location.href = '/login';
        return;
      }
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'Server rejected profile update');
      }
      const data = await res.json();
      if (!isSessionCurrent(snap)) return;
      saveSessionPreferences(settings, snap);
      storeUserProfile(data.profile || {}, snap);
      setOriginal({ ...settings });
      toast.success('Settings saved to MongoDB.');
    } catch (err) {
      if (err && err.code === 'STALE_SESSION') {
        handleStaleSession();
        return;
      }
      if (isSessionCurrent(snap)) {
        toast.error(err.message || 'Could not save settings to server.');
      }
    } finally {
      if (isSessionCurrent(snap)) {
        setIsSaving(false);
      }
    }
  };

  const handleReset = () => {
    const snap = sessionRef.current;
    if (!isSessionCurrent(snap)) {
      handleStaleSession();
      return;
    }
    if (!window.confirm('Reset all settings to defaults?')) return;
    const def = {
      ...DEFAULT_SETTINGS,
      fullName: localStorage.getItem('userName') || '',
      email: localStorage.getItem('userEmail') || '',
    };
    setSettings(def);
    setOriginal(def);
    saveSessionPreferences(def, snap);
    toast.success('Reset to defaults');
  };

  const handlePasswordChange = async () => {
    const snap = sessionRef.current;
    if (!isSessionCurrent(snap)) {
      handleStaleSession();
      return;
    }
    setPwMsg(null);
    if (!pw.current || !pw.newPass || !pw.confirm)
      return setPwMsg({ text: 'All fields are required.', type: 'error' });
    if (pw.newPass.length < 8)
      return setPwMsg({ text: 'Minimum 8 characters required.', type: 'error' });
    if (new Blob([pw.current]).size > 72 || new Blob([pw.newPass]).size > 72)
      return setPwMsg({ text: 'Password must not exceed 72 UTF-8 bytes.', type: 'error' });
    if (pw.newPass !== pw.confirm)
      return setPwMsg({ text: 'Passwords do not match.', type: 'error' });

    try {
      const res = await authFetch('/api/change-password', {
        method: 'POST',
        sessionSnapshot: snap,
        body: JSON.stringify({
          current_password: pw.current,
          new_password: pw.newPass,
        }),
      });
      if (!res || !isSessionCurrent(snap)) return;
      if (res.status === 401) {
        if (clearAuthStorage(snap)) window.location.href = '/login';
        return;
      }
      const data = await res.json();
      if (!isSessionCurrent(snap)) return;
      if (!res.ok) {
        throw new Error(data.detail || 'Failed to update password');
      }
      clearAuthStorage(snap);
      setPwMsg({ text: 'Password updated. Please sign in again.', type: 'success' });
      setPw({ current: '', newPass: '', confirm: '', show: false });
      toast.success('Password updated. Please sign in again.');
      setTimeout(() => { window.location.href = '/login'; }, 800);
    } catch (err) {
      if (err && err.code === 'STALE_SESSION') {
        handleStaleSession();
        return;
      }
      if (isSessionCurrent(snap)) {
        setPwMsg({ text: err.message || 'Error updating password', type: 'error' });
        toast.error(err.message || 'Password update failed');
      }
    }
  };

  const handleResetDeviceData = async () => {
    const snap = sessionRef.current;
    if (!isSessionCurrent(snap)) {
      handleStaleSession();
      return;
    }
    if (userRole !== 'admin') {
      toast.error('Admin role is required to reset telemetry data.');
      return;
    }
    if (!window.confirm('Reset all MongoDB sensor readings, anomaly alerts, and ledger blocks to zero? This cannot be undone.')) return;
    try {
      const res = await authenticatedFetch('/api/data/reset', { method: 'POST', sessionSnapshot: snap });
      if (!res || !isSessionCurrent(snap)) return;
      if (!res.ok) {
        if (res.status === 403) {
          throw new Error('Forbidden: admin role required to reset telemetry data.');
        }
        throw new Error('Failed to reset telemetry data');
      }
      toast.success('All MongoDB device telemetry and alerts have been reset.');
    } catch (err) {
      if (isSessionCurrent(snap)) {
        toast.error(err.message || 'Could not reset device data');
      }
    }
  };

  const handleDeleteAccount = async () => {
    const snap = sessionRef.current;
    if (!isSessionCurrent(snap)) {
      handleStaleSession();
      return;
    }
    if (!window.confirm('This will permanently delete your account from MongoDB. This CANNOT be undone.')) return;
    const typed = window.prompt('Type DELETE to confirm:');
    if (typed === 'DELETE') {
      try {
        const res = await authFetch('/profile', { method: 'DELETE', sessionSnapshot: snap });
        if (!res || !isSessionCurrent(snap)) return;
        if (res.status === 401) {
          if (clearAuthStorage(snap)) window.location.href = '/login';
          return;
        }
        if (!res.ok) {
          throw new Error('Server failed to delete account.');
        }
      } catch (err) {
        if (err && err.code === 'STALE_SESSION') {
          handleStaleSession();
          return;
        }
        if (isSessionCurrent(snap)) {
          toast.error(err.message || 'Could not delete account while server is unreachable.');
        }
        return;
      }
      if (!clearAuthStorage(snap)) return;
      toast.success('Account deleted. Redirecting…');
      setTimeout(() => { window.location.href = '/login'; }, 1200);
    } else if (typed !== null) {
      toast.error('Incorrect — account NOT deleted.');
    }
  };

  const handleExport = () => {
    const blob = new Blob([JSON.stringify(settings, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = Object.assign(document.createElement('a'), {
      href: url,
      download: `depin-settings-${new Date().toISOString().split('T')[0]}.json`,
    });
    document.body.appendChild(a); a.click();
    document.body.removeChild(a); URL.revokeObjectURL(url);
    toast.success('Settings exported!');
  };

  const handleImport = () => {
    const input = Object.assign(document.createElement('input'), { type: 'file', accept: '.json' });
    input.onchange = e => {
      const file = e.target.files?.[0]; if (!file) return;
      const reader = new FileReader();
      reader.onload = ev => {
        try {
          const parsed = JSON.parse(ev.target.result);
          setSettings(prev => ({ ...prev, ...parsed }));
          toast('Settings imported - click Save changes to apply.');
        } catch { toast.error('Invalid JSON file.'); }
      };
      reader.readAsText(file);
    };
    input.click();
  };

  const initials = settings.fullName
    ? settings.fullName.trim().split(/\s+/).map(w => w[0]).slice(0, 2).join('').toUpperCase()
    : (settings.email?.[0] || 'U').toUpperCase();

  if (isLoading) {
    return (
      <Layout>
        <div className="sp-loading">
          <div className="sp-loading-pulse" />
          <p>Loading settings from MongoDB…</p>
        </div>
      </Layout>
    );
  }

  return (
    <Layout>
      <div className="sp-root">

        {/* ── Sidebar ── */}
        <aside className="sp-sidebar">
          <div className="sp-sidebar-header">
            <div className="sp-avatar-lg">{initials}</div>
            <div className="sp-sidebar-name">{settings.fullName || 'User'}</div>
            <div className="sp-sidebar-email">{settings.email || '—'}</div>
          </div>

          <nav className="sp-nav">
            {NAV_GROUPS.map(({ group, items }) => (
              <div key={group}>
                <p className="sp-nav-label">{group}</p>
                {items.map(({ id, label, icon }) => (
                  <button
                    key={id}
                    className={`sp-nav-item${activeTab === id ? ' active' : ''}`}
                    onClick={() => setActiveTab(id)}
                  >
                    <Icon d={icon} />
                    {label}
                    {hasChanges && activeTab === id && (
                      <span className="sp-nav-dot" title="Unsaved changes" />
                    )}
                  </button>
                ))}
              </div>
            ))}

            <p className="sp-nav-label">Danger</p>
            <button className="sp-nav-item sp-nav-danger" onClick={handleDeleteAccount}>
              <Icon d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
              Delete Account
            </button>
          </nav>
        </aside>

        {/* ── Main ── */}
        <main className="sp-main">

          {/* Topbar */}
          <div className="sp-topbar">
            <div>
              <h1 className="sp-page-title">
                {NAV_GROUPS.flatMap(g => g.items).find(n => n.id === activeTab)?.label ?? 'Settings'}
              </h1>
              <p className="sp-page-sub">Manage your account and MongoDB-persisted preferences</p>
            </div>
            <div className="sp-topbar-actions">
              <button className="sp-btn-ghost" onClick={handleReset}>Reset defaults</button>
              <button
                className={`sp-btn-primary${(!hasChanges || isSaving) ? ' disabled' : ''}`}
                onClick={handleSave}
                disabled={!hasChanges || isSaving}
              >
                {isSaving
                  ? <><span className="sp-spinner" />Saving…</>
                  : hasChanges ? 'Save changes' : 'Saved'
                }
              </button>
            </div>
          </div>

          {/* ═══ PROFILE ═══ */}
          {activeTab === 'profile' && (
            <div className="sp-pane">
              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Personal information</h2>
                  <p>Your name and contact details stored in MongoDB</p>
                </div>
                <div className="sp-avatar-row">
                  <div className="sp-avatar-xl">{initials}</div>
                  <div>
                    <p className="sp-avatar-name">{settings.fullName || 'No name set'}</p>
                    <p className="sp-avatar-hint">{settings.email || 'Authenticated Operator'}</p>
                  </div>
                </div>
                <div className="sp-fields-grid">
                  <Field label="Full name">
                    <input className="sp-input" value={settings.fullName}
                      onChange={e => set('fullName', e.target.value)}
                      placeholder="e.g. Mohit Singh" />
                  </Field>
                  <Field label="Email address" hint="read-only">
                    <input className="sp-input" type="email" value={settings.email}
                      readOnly disabled
                      placeholder="you@example.com" />
                  </Field>
                  <Field label="Phone number">
                    <input className="sp-input" type="tel" value={settings.phone}
                      onChange={e => set('phone', e.target.value)}
                      placeholder="+91 XXXXX XXXXX" />
                  </Field>
                  <Field label="Language">
                    <select className="sp-select" value={settings.language}
                      onChange={e => set('language', e.target.value)}>
                      <option value="en">English</option>
                      <option value="hi">Hindi</option>
                    </select>
                  </Field>
                  <Field label="Bio" hint="optional">
                    <textarea className="sp-textarea" rows={3} value={settings.bio}
                      onChange={e => set('bio', e.target.value)}
                      placeholder="AI Detection Subsystem Lead — DePIN-Guard Capstone" />
                  </Field>
                </div>
              </div>
            </div>
          )}

          {/* ═══ SECURITY ═══ */}
          {activeTab === 'security' && (
            <div className="sp-pane">
              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Change password</h2>
                  <p>Updates your bcrypt password hash directly in MongoDB</p>
                </div>
                <div className="sp-fields-grid sp-fields-single">
                  {[
                    { label: 'Current password', key: 'current', ph: 'Enter current password' },
                    { label: 'New password', key: 'newPass', ph: 'Minimum 8 characters' },
                    { label: 'Confirm new password', key: 'confirm', ph: 'Re-enter new password' },
                  ].map(({ label, key, ph }) => (
                    <Field key={key} label={label}>
                      <input
                        className="sp-input"
                        type={pw.show ? 'text' : 'password'}
                        value={pw[key]}
                        onChange={e => setPw(p => ({ ...p, [key]: e.target.value }))}
                        placeholder={ph}
                      />
                    </Field>
                  ))}
                  <label className="sp-checkbox-row">
                    <input type="checkbox" checked={pw.show}
                      onChange={e => setPw(p => ({ ...p, show: e.target.checked }))} />
                    Show passwords
                  </label>
                  {pwMsg && (
                    <div className={`sp-inline-msg sp-inline-msg--${pwMsg.type}`}>
                      {pwMsg.text}
                    </div>
                  )}
                  <button className="sp-btn-primary sp-btn-full" onClick={handlePasswordChange}>
                    Update password
                  </button>
                </div>
              </div>

              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Active JWT session</h2>
                  <p>Verified browser session currently signed in to your account</p>
                </div>
                <div className="sp-session-row">
                  <span className="sp-session-dot" />
                  <div className="sp-session-info">
                    <p>{detectBrowserDevice()}</p>
                    <span>
                      {settings.email || 'Authenticated Operator'} · {lastLogin ? `Last login: ${formatUtcTimestamp(lastLogin)}` : 'Active now'}
                    </span>
                  </div>
                  <span className="sp-badge-active">Current session</span>
                </div>
              </div>
            </div>
          )}

          {/* ═══ NOTIFICATIONS ═══ */}
          {activeTab === 'notifications' && (
            <div className="sp-pane">
              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Notification preferences</h2>
                  <p>Stored in your profile (external email/SMS delivery is not configured in this deployment)</p>
                </div>
                {[
                  { label: 'Email notifications', desc: 'Preference flag saved in MongoDB', field: 'emailNotifications' },
                  { label: 'SMS notifications', desc: 'Preference flag saved in MongoDB', field: 'smsNotifications' },
                  { label: 'Device alert notifications', desc: 'Master preference flag saved in MongoDB', field: 'alertNotifications' },
                ].map(({ label, desc, field }) => (
                  <div key={field} className="sp-toggle-row">
                    <div>
                      <p className="sp-toggle-label">{label}</p>
                      <p className="sp-toggle-desc">{desc}</p>
                    </div>
                    <Toggle
                      checked={settings[field]}
                      onChange={v => {
                        set(field, v);
                        toast(v ? `${label} enabled` : `${label} disabled`);
                      }}
                    />
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* ═══ APPEARANCE ═══ */}
          {activeTab === 'appearance' && (
            <div className="sp-pane">
              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Theme</h2>
                  <p>Applied instantly — no page reload needed</p>
                </div>
                <div className="sp-theme-grid">
                  {[
                    { value: 'dark', label: 'Dark', desc: 'Easy on the eyes' },
                    { value: 'light', label: 'Light', desc: 'Clean and bright' },
                    { value: 'auto', label: 'System', desc: 'Follows your OS' },
                  ].map(t => (
                    <button
                      key={t.value}
                      className={`sp-theme-option${settings.theme === t.value ? ' active' : ''}`}
                      onClick={() => {
                        set('theme', t.value);
                        toast(`Theme: ${t.label}`);
                      }}
                    >
                      <div className={`sp-theme-preview sp-theme-preview--${t.value}`} />
                      <p>{t.label}</p>
                      <span>{t.desc}</span>
                      {settings.theme === t.value && <span className="sp-theme-check">Active</span>}
                    </button>
                  ))}
                </div>
              </div>

              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Interface density</h2>
                  <p>Stored locally in this browser (controls spacing and padding)</p>
                </div>
                <div className="sp-fields-grid sp-fields-single">
                  <Field label="Density">
                    <select className="sp-select" value={settings.density}
                      onChange={e => {
                        set('density', e.target.value);
                        toast(`Density: ${e.target.value}`);
                      }}>
                      <option value="comfortable">Comfortable</option>
                      <option value="compact">Compact</option>
                      <option value="spacious">Spacious</option>
                    </select>
                  </Field>
                </div>
              </div>
            </div>
          )}

          {/* ═══ DEVICES ═══ */}
          {activeTab === 'devices' && (
            <div className="sp-pane">
              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Data refresh</h2>
                  <p>Controls polling cadence across Dashboard, AI Analysis, History, Fraud Alerts &amp; Blockchain</p>
                </div>
                <div className="sp-toggle-row">
                  <div>
                    <p className="sp-toggle-label">Auto refresh</p>
                    <p className="sp-toggle-desc">Automatically fetch latest device data from MongoDB</p>
                  </div>
                  <Toggle
                    checked={settings.autoRefresh}
                    onChange={v => {
                      set('autoRefresh', v);
                      toast(v ? 'Auto refresh enabled' : 'Auto refresh disabled');
                    }}
                  />
                </div>
                <div className="sp-fields-grid sp-fields-single" style={{ marginTop: '1.25rem' }}>
                  <Field label="Refresh interval" hint={!settings.autoRefresh ? '(auto refresh is off)' : ''}>
                    <select className="sp-select" value={settings.refreshInterval}
                      onChange={e => set('refreshInterval', e.target.value)}
                      disabled={!settings.autoRefresh}>
                      <option value="6">Every 6 seconds (Industrial Live)</option>
                      <option value="10">Every 10 seconds</option>
                      <option value="30">Every 30 seconds</option>
                      <option value="60">Every 1 minute</option>
                    </select>
                  </Field>
                  <Field label="Data retention">
                    <select className="sp-select" value={settings.dataRetention}
                      onChange={e => set('dataRetention', e.target.value)}>
                      <option value="30">30 days</option>
                      <option value="60">60 days</option>
                      <option value="90">90 days</option>
                      <option value="180">180 days</option>
                      <option value="365">1 year</option>
                    </select>
                  </Field>
                </div>
              </div>

              <div className="sp-card">
                <div className="sp-card-head">
                  <h2>Backup &amp; restore</h2>
                  <p>Export settings as JSON or restore from a backup</p>
                </div>
                <div className="sp-export-row">
                  <button className="sp-btn-ghost" onClick={handleExport}>
                    <Icon d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                    Export settings
                  </button>
                  <button className="sp-btn-ghost" onClick={handleImport}>
                    <Icon d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-8l-4-4m0 0L8 8m4-4v12" />
                    Import settings
                  </button>
                </div>
              </div>

              <div className="sp-card sp-card--danger">
                <div className="sp-card-head">
                  <h2 style={{ color: '#ef4444' }}>Danger zone</h2>
                  <p>Irreversible MongoDB operations — proceed with caution</p>
                </div>
                <div className="sp-export-row">
                  <button
                    className="sp-btn-danger"
                    onClick={handleResetDeviceData}
                    disabled={userRole !== 'admin'}
                    title={userRole !== 'admin' ? 'Admin role required to reset telemetry data' : 'Reset all MongoDB telemetry data'}
                  >
                    Reset MongoDB telemetry data{userRole !== 'admin' ? ' (Admin only)' : ''}
                  </button>
                  <button className="sp-btn-danger" onClick={handleDeleteAccount}>
                    Delete account
                  </button>
                </div>
              </div>
            </div>
          )}

        </main>
      </div>
    </Layout>
  );
}