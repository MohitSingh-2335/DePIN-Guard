import { useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import './AuthPages.css';
import { authFetch } from '../utils/authApi';
import { createAuthSession } from '../utils/sessionAuth';

const LoginPage = () => {
  const navigate = useNavigate();
  const [formData, setFormData] = useState({ email: '', password: '' });
  const [isLoading, setIsLoading] = useState(false);
  const [demoLoading, setDemoLoading] = useState(false);
  const [error, setError] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [fieldErrors, setFieldErrors] = useState({});

  const isValidEmail = (email) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email);

  const handleChange = (e) => {
    const { name, value, type, checked } = e.target;
    setFormData(prev => ({ ...prev, [name]: type === 'checkbox' ? checked : value }));
    if (fieldErrors[name]) setFieldErrors(prev => ({ ...prev, [name]: '' }));
    if (error) setError('');
  };

  const validate = () => {
    const errors = {};
    if (!formData.email) errors.email = 'Email is required.';
    else if (!isValidEmail(formData.email)) errors.email = 'Please enter a valid email address.';
    if (!formData.password) errors.password = 'Password is required.';
    else if (formData.password.length < 8) errors.password = 'Password must be at least 8 characters.';
    else if (new Blob([formData.password]).size > 72) errors.password = 'Password must not exceed 72 UTF-8 bytes.';
    return errors;
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    const errors = validate();
    if (Object.keys(errors).length > 0) { setFieldErrors(errors); return; }

    setIsLoading(true);
    setError('');

    try {
      const normalizedEmail = formData.email.trim().toLowerCase();
      // Auth request goes through Vite proxy (/login -> auth-service)
      const response = await authFetch('/login', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          email: normalizedEmail,
          password: formData.password,
        }),
      });

      if (!response.ok) {
        const errData = await response.json().catch(() => ({}));
        throw new Error(errData.detail || 'Invalid credentials');
      }

      const data = await response.json();
      createAuthSession({
        token: data.access_token,
        email: data.user_email || normalizedEmail,
        full_name: data.full_name || normalizedEmail,
        phone: data.phone || '',
        bio: data.bio || '',
        role: data.role || 'user',
      });

      navigate('/dashboard');

    } catch (err) {
      setError(err.message || 'Login failed. Please try again.');
    } finally {
      setIsLoading(false);
    }
  };

  const handleDemoLogin = async () => {
    setDemoLoading(true);
    setError('');
    try {
      const response = await authFetch('/demo-login', { method: 'POST' });
      if (!response.ok) {
        const errData = await response.json().catch(() => ({}));
        throw new Error(errData.detail || 'Read-only demo is currently unavailable.');
      }
      const data = await response.json();
      createAuthSession({
        token: data.access_token,
        email: data.user_email,
        full_name: data.full_name || 'Demo Reviewer',
        role: data.role || 'demo',
      });
      navigate('/dashboard');
    } catch (err) {
      setError(err.message || 'Could not start demo session.');
    } finally {
      setDemoLoading(false);
    }
  };

  return (
    <div className="auth-container">
      <div className="auth-background">
        <div className="grid-overlay" />
        <div className="floating-particles">
          {[...Array(15)].map((_, i) => (
            <div key={i} className="particle" style={{
              left: `${Math.random() * 100}%`,
              animationDelay: `${Math.random() * 5}s`,
              animationDuration: `${15 + Math.random() * 10}s`
            }} />
          ))}
        </div>
      </div>

      <div className="auth-wrapper">
        <div className="auth-card">
          <div className="auth-header">
            <div className="logo-container">
              <svg className="logo-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M12 2L2 7L12 12L22 7L12 2Z" strokeLinecap="round" strokeLinejoin="round" />
                <path d="M2 17L12 22L22 17" strokeLinecap="round" strokeLinejoin="round" />
                <path d="M2 12L12 17L22 12" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              <div className="brand-name-tag">DePIN-Guard</div>
            </div>
            <h1 className="auth-title">Welcome Back</h1>
            <p className="auth-subtitle">
              Login to monitor your <span className="highlight-text">IoT devices</span>,
              view <span className="highlight-text">AI anomaly alerts</span>, and check your
              <span className="highlight-text"> blockchain audit trail</span>.
            </p>
          </div>

          <form onSubmit={handleSubmit} className="auth-form" noValidate>
            {error && <div className="error-message">{error}</div>}

            <div className="form-group">
              <label className="form-label">Email Address</label>
              <input
                type="email" name="email"
                value={formData.email} onChange={handleChange}
                placeholder="your@email.com"
                className={`form-input ${fieldErrors.email ? 'input-error' : ''}`}
              />
              {fieldErrors.email && <span className="field-error">{fieldErrors.email}</span>}
            </div>

            <div className="form-group">
              <label className="form-label">Password</label>
              <div className="input-wrapper">
                <input
                  type={showPassword ? 'text' : 'password'}
                  name="password"
                  value={formData.password} onChange={handleChange}
                  placeholder="Enter your password"
                  className={`form-input ${fieldErrors.password ? 'input-error' : ''}`}
                />
                <button type="button" className="password-toggle-icon" onClick={() => setShowPassword(!showPassword)}>
                  {showPassword ? 'Hide' : 'Show'}
                </button>
              </div>
              {fieldErrors.password && <span className="field-error">{fieldErrors.password}</span>}
            </div>

            <div className="form-options">
              <span style={{ fontSize: '0.78rem', color: '#94a3b8' }}>
                Tab-scoped session only (Remember Me is disabled; login clears when this tab closes).
              </span>
            </div>

            <button type="submit" className="submit-button" disabled={isLoading || demoLoading}>
              {isLoading ? 'Signing in...' : 'Login to Dashboard'}
            </button>
            <button
              type="button"
              className="submit-button"
              onClick={handleDemoLogin}
              disabled={isLoading || demoLoading}
              style={{ marginTop: '0.6rem', background: 'rgba(14, 165, 233, 0.16)', border: '1px solid rgba(56, 189, 248, 0.4)', color: '#e0f2fe' }}
            >
              {demoLoading ? 'Waking up server...' : 'View Read-Only Demo'}
            </button>
          </form>

          <div className="auth-footer">
            <p className="footer-text" style={{ marginTop: '0.5rem' }}>
              <Link to="/" className="footer-link">← Back to Home</Link>
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};

export default LoginPage;