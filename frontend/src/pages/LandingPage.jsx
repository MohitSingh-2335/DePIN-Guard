import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { BACKEND_URL } from '../utils/api';
import { createAuthSession } from '../utils/sessionAuth';
import './LandingPage.css';

const FEATURES = [
  { tag: 'Replay', title: 'Simulated Telemetry Replay', desc: '6-channel CSV stream replay across 33 simulated device labels (temperature, vibration, energy in kWh, pressure, current, voltage).' },
  { tag: 'Audit', title: 'Signed Audit Log', desc: 'Anomalies are batch-anchored in an Ed25519 + SHA-256 append-only hash chain (dual-signed only when Org 2 is configured and reachable).' },
  { tag: 'AI', title: 'PyTorch LSTM Autoencoder', desc: 'One active 6-channel LSTM autoencoder scores readings against the 0.163046 threshold (17.96% recall on legacy validation).' },
  { tag: 'Security', title: 'Layered API Security', desc: 'JWT Bearer access tokens, bcrypt hashing, HMAC-SHA256 ingestion signatures, and in-process SlowAPI rate limiting.' },
];

const STEPS = [
  { num: '01', title: 'Telemetry Replays', desc: 'Simulated CSV rows replay signed JSON payloads with HMAC-SHA256 verification and freshness checks.' },
  { num: '02', title: 'Model Scores', desc: 'PyTorch LSTM Autoencoder compares the penalized reconstruction score against the 0.163046 threshold.' },
  { num: '03', title: 'Audit Log Anchors', desc: 'Flagged anomalies are batched into Ed25519 + SHA-256 blocks (local-only or two-service when Org 2 is configured).' },
  { num: '04', title: 'Dashboard Reviews', desc: 'Authenticated HTTP polling displays recent observations for human review (no automated machine control).' },
];

const INDUSTRIES = [
  { tag: 'Mfg', label: 'Manufacturing Concept' },
  { tag: 'Energy', label: 'Energy Monitoring' },
  { tag: 'Logistics', label: 'Supply Chain Logs' },
  { tag: 'Pharma', label: 'Cold Chain Concept' },
  { tag: 'Fluid', label: 'Process Equipment' },
  { tag: 'Infra', label: 'Asset Monitoring' },
];

const LandingPage = () => {
  const navigate = useNavigate();
  const [stats, setStats]               = useState({ devices: 0, threats: 0, uptime: null });
  const [statsError, setStatsError]     = useState(false);
  const [loading, setLoading]           = useState(true);
  const [demoLoading, setDemoLoading]   = useState(false);
  const [demoError, setDemoError]       = useState('');
  const [menuOpen, setMenuOpen]         = useState(false);

  useEffect(() => {
    const observer = new IntersectionObserver(
      (entries) => entries.forEach(e => { if (e.isIntersecting) e.target.classList.add('lp-visible'); }),
      { threshold: 0.12 }
    );
    document.querySelectorAll('.lp-fade').forEach(el => observer.observe(el));
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const fetchStatsFromAPI = async () => {
      try {
        setLoading(true);
        const res = await fetch(`${BACKEND_URL}/api/public/stats`);
        if (res.ok) {
          const data = await res.json();
          setStatsError(false);
          startCounterAnimation({
            devices: Number(data.devices) || 0,
            threats: Number(data.threats) || 0,
            uptime: data.uptime != null ? Number(data.uptime) : null,
          });
        } else {
          setStatsError(true);
          setStats({ devices: 0, threats: 0, uptime: null });
        }
      } catch {
        setStatsError(true);
        setStats({ devices: 0, threats: 0, uptime: null });
      } finally {
        setLoading(false);
      }
    };
    fetchStatsFromAPI();
  }, []);

  const startCounterAnimation = (target) => {
    const frames = 60;
    let currentFrame = 0;
    const timer = setInterval(() => {
      currentFrame++;
      const easeOut = 1 - Math.pow(1 - currentFrame / frames, 3);
      setStats({
        devices: Math.floor(easeOut * target.devices),
        threats: Math.floor(easeOut * target.threats),
        uptime: target.uptime != null ? (easeOut * target.uptime).toFixed(1) : null,
      });
      if (currentFrame >= frames) clearInterval(timer);
    }, 2000 / frames);
  };

  const handleNavClick = (id) => {
    setMenuOpen(false);
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const handleDemoLogin = async () => {
    setDemoLoading(true);
    setDemoError('');
    try {
      const res = await fetch(`${BACKEND_URL}/api/demo-login`, { method: 'POST' });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || 'Read-only demo is currently unavailable.');
      }
      const data = await res.json();
      createAuthSession({
        token: data.access_token,
        email: data.user_email,
        full_name: data.full_name || 'Demo Reviewer',
        role: data.role || 'demo',
      });
      navigate('/dashboard');
    } catch (err) {
      setDemoError(err.message || 'Could not start demo session.');
    } finally {
      setDemoLoading(false);
    }
  };

  const docsBaseUrl = BACKEND_URL || 'https://depin-guard-backend-nsvs.onrender.com';

  return (
    <div className="lp-root" id="home">

      <div className="lp-bg">
        <div className="lp-grid" />
        <div className="lp-orb lp-orb1" />
        <div className="lp-orb lp-orb2" />
        <div className="lp-orb lp-orb3" />
      </div>

      <nav className="lp-nav">
        <div className="lp-nav-inner">
          <button className="lp-brand" onClick={() => handleNavClick('home')}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="lp-brand-icon">
              <path d="M12 2L2 7l10 5 10-5-10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/>
            </svg>
            DePIN<span className="lp-brand-accent">Guard</span>
          </button>
          <div className="lp-nav-links">
            <button className="lp-nav-link" onClick={() => handleNavClick('features')}>Features</button>
            <button className="lp-nav-link" onClick={() => handleNavClick('how')}>How It Works</button>
            <button className="lp-nav-link" onClick={() => handleNavClick('industries')}>Industries</button>
            <button className="lp-nav-link" onClick={() => handleNavClick('contact')}>Contact</button>
          </div>
          <div className="lp-nav-actions">
            <button className="lp-btn-ghost" onClick={() => navigate('/login')}>Login</button>
            <button className="lp-btn-primary" onClick={handleDemoLogin} disabled={demoLoading}>
              {demoLoading ? 'Waking up server...' : 'View Read-Only Demo'}
            </button>
          </div>
          <button className="lp-hamburger" onClick={() => setMenuOpen(!menuOpen)}>
            <span className={menuOpen ? 'open' : ''}/><span className={menuOpen ? 'open' : ''}/><span className={menuOpen ? 'open' : ''}/>
          </button>
        </div>
        {menuOpen && (
          <div className="lp-mobile-menu">
            <button className="lp-mobile-link" onClick={() => handleNavClick('features')}>Features</button>
            <button className="lp-mobile-link" onClick={() => handleNavClick('how')}>How It Works</button>
            <button className="lp-mobile-link" onClick={() => handleNavClick('industries')}>Industries</button>
            <button className="lp-mobile-link" onClick={() => handleNavClick('contact')}>Contact</button>
            <div className="lp-mobile-actions">
              <button className="lp-btn-ghost" onClick={() => navigate('/login')}>Login</button>
              <button className="lp-btn-primary" onClick={handleDemoLogin} disabled={demoLoading}>
                {demoLoading ? 'Waking up server...' : 'View Read-Only Demo'}
              </button>
            </div>
          </div>
        )}
      </nav>

      <section className="lp-hero" id="hero">
        <div className="lp-hero-inner">
          <div className="lp-hero-badge">
            <span className="lp-badge-dot" /> Capstone Prototype · Simulated Facility Replay
          </div>
          <h1 className="lp-hero-title">
            Simulated Equipment Telemetry<br />
            <span className="lp-hero-gradient">Anomaly Detection &amp; Signed Audit Log</span>
          </h1>
          <p className="lp-hero-desc">
            One PyTorch LSTM autoencoder flags unusual readings for review. A signed audit log records batches of alerts.
            Use the 1-click read-only demo below, or sign in with an authorized account. Public registration is closed.
          </p>
          <div className="lp-hero-btns">
            <button className="lp-btn-cta" onClick={handleDemoLogin} disabled={demoLoading}>
              {demoLoading ? 'Waking up server...' : 'View Read-Only Demo'}
            </button>
            <a className="lp-btn-ghost-hero" href="https://github.com/MohitSingh-2335/DePIN-Guard/blob/main/docs/screenshots/current/README.md">View Screenshots</a>
            <button className="lp-btn-ghost-hero" onClick={() => navigate('/login')}>Sign in to Dashboard</button>
          </div>
          {demoError && <p role="alert" style={{ color: '#fca5a5', marginTop: '0.75rem', fontSize: '0.9rem' }}>{demoError}</p>}
          <div className="lp-stats">
            <div className="lp-stat">
              <div className="lp-stat-num">{loading && stats.devices === 0 ? '...' : `${stats.devices.toLocaleString()}`}</div>
              <div className="lp-stat-lbl">Simulated Labels</div>
            </div>
            <div className="lp-stat-div" />
            <div className="lp-stat">
              <div className="lp-stat-num">{loading && stats.threats === 0 ? '...' : stats.threats.toLocaleString()}</div>
              <div className="lp-stat-lbl">Anomalies Flagged</div>
            </div>
            <div className="lp-stat-div" />
            <div className="lp-stat">
              <div className="lp-stat-num">{loading && stats.uptime === null ? '...' : (statsError || stats.uptime === null ? '—' : `${stats.uptime}%`)}</div>
              <div className="lp-stat-lbl">API Success Rate</div>
            </div>
          </div>
        </div>
      </section>

      <section className="lp-section lp-section-dark" id="features">
        <div className="lp-section-inner">
          <div className="lp-section-eyebrow lp-fade">Core Capabilities</div>
          <h2 className="lp-section-title lp-fade">How the Prototype Monitors Simulated Data</h2>
          <div className="lp-features-grid">
            {FEATURES.map((f, i) => (
              <div className="lp-feature-card lp-fade" key={i} style={{ transitionDelay: `${i * 80}ms` }}>
                <div className="lp-feature-icon-wrap" style={{ fontWeight: 'bold', fontSize: '13px', color: '#38bdf8' }}>[{f.tag}]</div>
                <h3 className="lp-feature-title">{f.title}</h3>
                <p className="lp-feature-desc">{f.desc}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="lp-section" id="how">
        <div className="lp-section-inner">
          <div className="lp-section-eyebrow lp-fade">The Pipeline</div>
          <h2 className="lp-section-title lp-fade">From Replay to Signed Audit Log</h2>
          <div className="lp-steps">
            {STEPS.map((s, i) => (
              <div className="lp-step lp-fade" key={i} style={{ transitionDelay: `${i * 80}ms` }}>
                <div className="lp-step-number">{s.num}</div>
                <div className="lp-step-content">
                  <h4 className="lp-step-title">{s.title}</h4>
                  <p className="lp-step-desc">{s.desc}</p>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="lp-section lp-section-dark" id="industries">
        <div className="lp-section-inner">
          <div className="lp-section-eyebrow lp-fade">Industries</div>
          <h2 className="lp-section-title lp-fade">Example Uses for Simulated Telemetry</h2>
          <div className="lp-industries-grid">
            {INDUSTRIES.map((u, i) => (
              <div className="lp-industry-card lp-fade" key={i} style={{ transitionDelay: `${i * 60}ms` }}>
                <span className="lp-industry-icon" style={{ fontWeight: 'bold', fontSize: '13px', color: '#a78bfa' }}>[{u.tag}]</span>
                <span className="lp-industry-label">{u.label}</span>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="lp-cta-banner lp-fade">
        <div className="lp-cta-banner-inner">
          <h2 className="lp-cta-banner-title">Explore the portfolio prototype</h2>
          <p className="lp-cta-banner-sub">Alerts support human review only. The hosted dashboard requires an authorized account. Public registration is restricted.</p>
          <button className="lp-btn-cta" onClick={() => navigate('/login')}>Sign in to Dashboard</button>
        </div>
      </section>

      <section className="lp-section" id="contact">
        <div className="lp-section-inner lp-contact-inner">
          <div className="lp-section-eyebrow lp-fade">Project Links</div>
          <h2 className="lp-section-title lp-fade">Inspect Source Code &amp; Live API</h2>
          <div className="lp-contact-card lp-fade" style={{ textAlign: 'center', padding: '2rem' }}>
            <p style={{ color: '#94a3b8', marginBottom: '1.5rem', lineHeight: 1.6 }}>
              Built as a final-year B.Tech capstone (CSE IoT &amp; Blockchain, BBDU Lucknow) and maintained by Mohit Singh.
            </p>
            <div style={{ display: 'flex', gap: '12px', justifyContent: 'center', flexWrap: 'wrap' }}>
              <a href="mailto:2335mohitsingh@gmail.com" className="lp-btn-cta" style={{ textDecoration: 'none' }}>Email Author</a>
              <a href="https://github.com/MohitSingh-2335/DePIN-Guard" target="_blank" rel="noreferrer" className="lp-btn-ghost-hero" style={{ textDecoration: 'none' }}>GitHub Repository</a>
              <a href={`${docsBaseUrl}/docs`} target="_blank" rel="noreferrer" className="lp-btn-ghost-hero" style={{ textDecoration: 'none' }}>FastAPI Swagger Docs</a>
            </div>
          </div>
        </div>
      </section>

      <footer className="lp-footer">
        <div className="lp-footer-inner">
          <div className="lp-footer-top">
            <button className="lp-brand" onClick={() => handleNavClick('home')}>
              DePIN<span className="lp-brand-accent">Guard</span>
            </button>
            <div className="lp-footer-nav">
              <button className="lp-footer-link" onClick={() => handleNavClick('features')}>Features</button>
              <a href="https://github.com/MohitSingh-2335/DePIN-Guard#readme" target="_blank" rel="noreferrer" className="lp-footer-link">Docs</a>
              <a href="https://github.com/MohitSingh-2335/DePIN-Guard" target="_blank" rel="noreferrer" className="lp-footer-link">GitHub</a>
            </div>
          </div>

          <div className="lp-footer-links-section">
            <div className="lp-footer-col">
              <h4 className="lp-footer-col-title">Product</h4>
              <button className="lp-footer-link" onClick={() => handleNavClick('features')}>Features</button>
              <button className="lp-footer-link" onClick={() => handleNavClick('how')}>How It Works</button>
              <button className="lp-footer-link" onClick={() => handleNavClick('industries')}>Industries</button>
            </div>
            <div className="lp-footer-col">
              <h4 className="lp-footer-col-title">Resources</h4>
              <a href="https://github.com/MohitSingh-2335/DePIN-Guard" target="_blank" rel="noreferrer" className="lp-footer-link">GitHub</a>
              <a href="https://github.com/MohitSingh-2335/DePIN-Guard#readme" target="_blank" rel="noreferrer" className="lp-footer-link">Documentation</a>
              <a href={`${docsBaseUrl}/docs`} target="_blank" rel="noreferrer" className="lp-footer-link">API Reference</a>
            </div>
            <div className="lp-footer-col">
              <h4 className="lp-footer-col-title">Live Endpoints</h4>
              <a href={`${docsBaseUrl}/health`} target="_blank" rel="noreferrer" className="lp-footer-link">Backend Health</a>
              <button className="lp-footer-link" onClick={() => navigate('/login')}>Dashboard Login</button>
              <a href="mailto:2335mohitsingh@gmail.com" className="lp-footer-link">Contact Author</a>
            </div>
          </div>

          <div className="lp-footer-bottom">
            <p className="lp-footer-copy">2026 DePIN-Guard - BBD University, Lucknow - B.Tech CSE IoT</p>
            <p className="lp-footer-copy">Blockchain - AI - SCADA</p>
          </div>
        </div>
      </footer>

    </div>
  );
};

export default LandingPage;
