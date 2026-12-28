import { useEffect, useState } from 'react';
import Layout from '../components/layout/Layout';
import { authenticatedFetch } from '../utils/api';
import "./SecurityPage.css";

const SecurityPage = () => {
  const [attackLog, setAttackLog] = useState([]);
  const [running, setRunning] = useState(false);
  const [rateStats, setRateStats] = useState({ total: 0, blocked: 0 });
  const [lastCheckPassed, setLastCheckPassed] = useState(null);
  const [attackTestEnabled, setAttackTestEnabled] = useState(false);
  const [statusLoaded, setStatusLoaded] = useState(false);

  useEffect(() => {
    let active = true;
    const loadSecurityStatus = async () => {
      try {
        const res = await authenticatedFetch('/api/security/status');
        if (!active || !res || !res.ok) return;
        const data = await res.json();
        setAttackTestEnabled(Boolean(data.attack_test_enabled));
        setStatusLoaded(true);
      } catch {
        // Leave self-test disabled when status cannot be confirmed
      }
    };
    loadSecurityStatus();
    return () => { active = false; };
  }, []);

  const securityControls = [
    { tag: 'JWT', name: 'JWT Authentication', desc: 'Access tokens with 1-hour expiry', status: 'configured', detail: 'HS256 signed access tokens (type="access") checked against account version & ID' },
    { tag: 'Hash', name: 'bcrypt Hashing', desc: 'Passwords hashed before persistence', status: 'configured', detail: 'Cost factor 12 - Salted hash in MongoDB (72 UTF-8 byte max)' },
    { tag: 'HMAC', name: 'HMAC-SHA256 Signatures', desc: 'Canonical telemetry payload integrity check', status: 'configured', detail: 'Constant-time hmac.compare_digest across all 6 channels + timestamp' },
    { tag: 'Rate', name: 'Rate Limiting', desc: '60/min ingest, 10/min login/signup', status: 'configured', detail: 'SlowAPI in-process window using connection address (proxy forwarding headers not trusted)' },
    { tag: 'Input', name: 'Schema Validation', desc: 'Pydantic v2 rejects malformed JSON', status: 'configured', detail: 'Strict numeric & timestamp parsing (HTTP 422)' },
    { tag: 'Audit', name: 'Signed Audit Log', desc: 'Anomalies signed across two services when peer is enabled', status: 'configured', detail: 'Custom Ed25519 + SHA-256 hash chain (Org 1 MongoDB + optional Org 2 PostgreSQL)' },
  ];

  const strideTable = [
    { threat: 'Spoofing', category: 'Identity', control: 'JWT Bearer (access only) + Edge HMAC-SHA256' },
    { threat: 'Tampering', category: 'Data Integrity', control: 'Custom Ed25519 + SHA-256 hash chain (two services when configured)' },
    { threat: 'Repudiation', category: 'Audit Logging', control: 'Request log & signed block timestamps (not legal-grade non-repudiation)' },
    { threat: 'Info Disclosure', category: 'Confidentiality', control: 'HTTPS transport, bcrypt & CORS allowlist' },
    { threat: 'Denial of Service', category: 'Availability', control: 'SlowAPI rate limiters (in-process connection address only)' },
    { threat: 'Elevation of Privilege', category: 'Authorization', control: 'Role checks (admin) on reset/export/resolve routes' },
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
        const blockedCount = results.filter(r => r.status === 'BLOCKED' || r.status === 'DETECTED_BY_AI').length;
        setRateStats({
          total: results.length,
          blocked: blockedCount
        });
        setLastCheckPassed(results.length > 0 && blockedCount === results.length);
      } else {
        setLastCheckPassed(false);
        throw new Error(`Server returned HTTP ${res?.status || 'network error'}`);
      }
    } catch (err) {
      setLastCheckPassed(false);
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
            <div className="security-overall-badge">
              <span className="badge-dot" style={{ background: lastCheckPassed === true ? '#22c55e' : lastCheckPassed === false ? '#ef4444' : '#f59e0b' }} />
              {lastCheckPassed === true
                ? `Last Check: ${rateStats.blocked}/${rateStats.total} Passed`
                : lastCheckPassed === false
                ? 'Last Check: Issues Detected'
                : 'Not Verified Yet — Run Checks Below'}
            </div>
          </div>
        </div>

        <div className="security-stats">
          <div className="sec-stat-card"><div className="sec-stat-num">{securityControls.length}</div><div className="sec-stat-lbl">Controls Configured</div></div>
          <div className="sec-stat-card"><div className="sec-stat-num" style={{ color: lastCheckPassed === true ? '#22c55e' : lastCheckPassed === false ? '#ef4444' : '#94a3b8' }}>{rateStats.total > 0 ? `${rateStats.blocked}/${rateStats.total}` : '—'}</div><div className="sec-stat-lbl">Last Check Result</div></div>
          <div className="sec-stat-card"><div className="sec-stat-num" style={{ color: '#0ea5e9' }}>4</div><div className="sec-stat-lbl">Checkable Layers</div></div>
          <div className="sec-stat-card"><div className="sec-stat-num" style={{ color: '#f59e0b' }}>60/min</div><div className="sec-stat-lbl">Ingest Limit</div></div>
        </div>

        <div className="sec-section">
          <h2 className="sec-section-title">Configured Security Controls</h2>
          <div className="controls-grid">
            {securityControls.map((ctrl, i) => (
              <div className="control-card" key={i}>
                <div className="control-header">
                  <span className="control-icon" style={{ fontWeight: 'bold', color: '#0ea5e9' }}>[{ctrl.tag}]</span>
                  <div className="control-status active">Configured</div>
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
                    <td><span className="mitigated-badge">Mapped</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="sec-section">
          <div className="attack-header">
            <div>
              <h2 className="sec-section-title">Development Defense Self-Test</h2>
              <p className="attack-subtitle">
                {attackTestEnabled
                  ? 'Local-dev isolated checks against HMAC-SHA256, SlowAPI 60/min window, Pydantic v2, and an isolated copy of the LSTM detector.'
                  : statusLoaded
                  ? 'Disabled in public production. Run locally with APP_ENV=dev to exercise isolated defense examples.'
                  : 'Checking whether self-test controls are enabled on this environment...'}
              </p>
            </div>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <button className={`run-attack-btn ${running ? 'running' : ''}`} onClick={() => runAttackSimulation('all')} disabled={running || !attackTestEnabled}>
                {running ? "Testing..." : "Run All 4 Checks"}
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('bruteforce')} disabled={running || !attackTestEnabled}>
                Bruteforce
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('flood')} disabled={running || !attackTestEnabled}>
                Flood
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('malformed')} disabled={running || !attackTestEnabled}>
                Malformed
              </button>
              <button className="lock-btn" style={{ padding: '8px 12px', fontSize: '12px' }} onClick={() => runAttackSimulation('slowite')} disabled={running || !attackTestEnabled}>
                Synthetic Spike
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
            {attackLog.length === 0 && !running && (
              <p className="attack-empty">
                {attackTestEnabled
                  ? 'Ready to run isolated self-test checks against forged payloads, burst limits, malformed inputs, and a synthetic spike.'
                  : 'Public self-test execution is disabled on this deployment.'}
              </p>
            )}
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
              <div className="attack-summary">All executed runtime checks behaved as expected (this covers the 4 tested checks, not a full penetration test).</div>
            )}
          </div>
        </div>
      </div>
    </Layout>
  );
};

export default SecurityPage;
