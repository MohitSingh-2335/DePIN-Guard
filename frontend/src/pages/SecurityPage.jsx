import { useState, useEffect } from 'react';
import Layout from '../components/layout/Layout';
import { authenticatedFetch, BACKEND_URL } from '../utils/api';
import "./SecurityPage.css";

const SecurityPage = () => {
  const [currentUser, setCurrentUser] = useState('');
  const [attackLog, setAttackLog] = useState([]);
  const [running, setRunning] = useState(false);
  const [rateStats, setRateStats] = useState({ total: 0, blocked: 0 });

  useEffect(() => {
    const userEmail = localStorage.getItem('userEmail') || localStorage.getItem('userName') || 'Operator';
    setCurrentUser(userEmail);
  }, []);

  const securityControls = [
    { tag: 'JWT', name: 'JWT Authentication', desc: 'Bearer tokens with 1-hour expiry', status: 'active', detail: 'HS256 signed tokens validated by FastAPI' },
    { tag: 'Hash', name: 'bcrypt Hashing', desc: 'Passwords hashed before persistence', status: 'active', detail: 'Cost factor 12 - Salted hash in MongoDB' },
    { tag: 'HMAC', name: 'HMAC-SHA256 Signatures', desc: 'Edge telemetry payload integrity check', status: 'active', detail: 'Constant-time hmac.compare_digest + 24h window' },
    { tag: 'Rate', name: 'Rate Limiting', desc: '60 requests/min threshold per IP', status: 'active', detail: 'SlowAPI moving window - Returns HTTP 429' },
    { tag: 'Input', name: 'Schema Validation', desc: 'Pydantic v2 rejects malformed JSON', status: 'active', detail: 'Strict numeric & timestamp parsing (HTTP 422)' },
    { tag: 'Audit', name: 'Audit & Hash-Chain', desc: 'Requests logged and anomalies SHA-256 chained', status: 'active', detail: 'Method, path, latency + Merkle hash chain' },
  ];

  const strideTable = [
    { threat: 'Spoofing', category: 'Identity', control: 'JWT Bearer + Edge HMAC-SHA256' },
    { threat: 'Tampering', category: 'Data Integrity', control: 'SHA-256 hash chain + HF Fabric gateway' },
    { threat: 'Repudiation', category: 'Non-Repudiation', control: 'Audit log middleware & block timestamps' },
    { threat: 'Info Disclosure', category: 'Confidentiality', control: 'HTTPS transport, bcrypt & CORS allowlist' },
    { threat: 'Denial of Service', category: 'Availability', control: 'SlowAPI 60/min limiter' },
    { threat: 'Elevation of Privilege', category: 'Authorization', control: 'Verified Bearer JWT required on dashboard routes' },
  ];

  const runAttackSimulation = async (attackType = 'all') => {
    setRunning(true);
    setAttackLog([]);
    setRateStats({ total: 0, blocked: 0 });

    try {
      const res = await authenticatedFetch('/api/security/test-attack', {
        method: 'POST',
        body: JSON.stringify({ attack_type: attackType })
      });

      if (res && res.ok) {
        const data = await res.json();
        const results = data.results || [];
        setAttackLog(results.map(r => ({
          type: r.name,
          result: r.status,
          detail: `${r.defense_layer} | ${r.detail} (${r.latency_ms}ms)`,
          time: new Date().toLocaleTimeString(),
          isSuccess: r.status === 'BLOCKED' || r.status === 'DETECTED_BY_AI'
        })));
        setRateStats({
          total: results.length,
          blocked: results.filter(r => r.status === 'BLOCKED' || r.status === 'DETECTED_BY_AI').length
        });
      } else {
        throw new Error(`Server returned HTTP ${res?.status || 'network error'}`);
      }
    } catch (err) {
      setAttackLog([{
        type: 'Security Challenge Execution',
        result: 'ERROR',
        detail: `Failed to execute live attack test: ${err.message}`,
        time: new Date().toLocaleTimeString(),
        isSuccess: false
      }]);
    }
    setRunning(false);
  };

  return (
    <Layout>
      <div className="security-container">
        <div className="page-header">
          <div>
            <h1 className="page-title">Security Dashboard</h1>
            <p className="page-subtitle">Defense-in-depth security controls and runtime diagnostics</p>
          </div>
          <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
            <div className="security-overall-badge"><span className="badge-dot" /> All Systems Secure</div>
          </div>
        </div>

        <div className="security-stats">
          <div className="sec-stat-card"><div className="sec-stat-num">{securityControls.length}</div><div className="sec-stat-lbl">Controls Active</div></div>
          <div className="sec-stat-card"><div className="sec-stat-num" style={{ color: '#22c55e' }}>6/6</div><div className="sec-stat-lbl">STRIDE Mitigated</div></div>
          <div className="sec-stat-card"><div className="sec-stat-num" style={{ color: '#0ea5e9' }}>4</div><div className="sec-stat-lbl">Defense Layers</div></div>
          <div className="sec-stat-card"><div className="sec-stat-num" style={{ color: '#f59e0b' }}>60/min</div><div className="sec-stat-lbl">Rate Limit</div></div>
        </div>

        <div className="sec-section">
          <h2 className="sec-section-title">Active Security Controls</h2>
          <div className="controls-grid">
            {securityControls.map((ctrl, i) => (
              <div className="control-card" key={i}>
                <div className="control-header">
                  <span className="control-icon" style={{ fontWeight: 'bold', color: '#0ea5e9' }}>[{ctrl.tag}]</span>
                  <div className="control-status active">Active</div>
                </div>
                <h3 className="control-name">{ctrl.name}</h3>
                <p className="control-desc">{ctrl.desc}</p>
                <div className="control-detail">{ctrl.detail}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="sec-section">
          <h2 className="sec-section-title">STRIDE Threat Model</h2>
          <div className="stride-table-wrap">
            <table className="stride-table">
              <thead>
                <tr><th>Threat</th><th>Category</th><th>Control Applied</th><th>Status</th></tr>
              </thead>
              <tbody>
                {strideTable.map((row, i) => (
                  <tr key={i}>
                    <td className="threat-name">{row.threat}</td>
                    <td className="threat-cat">{row.category}</td>
                    <td className="threat-ctrl">{row.control}</td>
                    <td><span className="mitigated-badge">Mitigated</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="sec-section">
          <div className="attack-header">
            <div>
              <h2 className="sec-section-title">Live Defense Verification</h2>
              <p className="attack-subtitle">Runs real checks against HMAC-SHA256, SlowAPI 60/min rate limit &amp; replay window, Pydantic v2, and LSTM Autoencoder</p>
            </div>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <button className={`run-attack-btn ${running ? 'running' : ''}`} onClick={() => runAttackSimulation('all')} disabled={running}>
                {running ? "Testing..." : "Run All 4 Attacks"}
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('bruteforce')} disabled={running}>
                Bruteforce
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('flood')} disabled={running}>
                Flood
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('malformed')} disabled={running}>
                Malformed
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('slowite')} disabled={running}>
                SlowITE Tampering
              </button>
            </div>
          </div>

          {(attackLog.length > 0 || running) && (
            <div className="attack-progress">
              <div className="attack-progress-bar">
                <div className="attack-progress-fill" style={{ width: `${Math.min(100, (attackLog.length / (rateStats.total || 4)) * 100)}%` }} />
              </div>
              <span>{rateStats.blocked}/{rateStats.total || attackLog.length} defenses successful</span>
            </div>
          )}

          <div className="attack-log">
            {attackLog.length === 0 && !running && <p className="attack-empty">Ready to test live API defense layers against forged payloads, burst floods, malformed inputs, and sensor tampering.</p>}
            {attackLog.map((log, i) => (
              <div className="attack-entry" key={i}>
                <div className="attack-info">
                  <div className="attack-type">{log.type}</div>
                  <div className="attack-detail">{log.detail}</div>
                </div>
                <span className={`attack-result ${log.isSuccess ? 'blocked' : 'allowed'}`} style={{
                  backgroundColor: log.result === 'DETECTED_BY_AI' ? 'rgba(168, 85, 247, 0.2)' : undefined,
                  color: log.result === 'DETECTED_BY_AI' ? '#c084fc' : undefined,
                  borderColor: log.result === 'DETECTED_BY_AI' ? '#a855f7' : undefined
                }}>
                  {log.result}
                </span>
              </div>
            ))}
            {attackLog.length > 0 && rateStats.blocked === attackLog.length && !running && (
              <div className="attack-summary">Defense in depth verified: All attack vectors blocked or detected by AI.</div>
            )}
          </div>
        </div>
      </div>
    </Layout>
  );
};

export default SecurityPage;
