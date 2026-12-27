import { useEffect, useState, useCallback } from 'react';
import Layout from '../components/layout/Layout';
import PaginationBar from '../components/PaginationBar';
import { authenticatedFetch, getRefreshIntervalMs, formatUtcTimestamp } from '../utils/api';
import './FraudReport.css';

export default function FraudReport() {
  const [alerts, setAlerts] = useState([]);
  const [summaryStats, setSummaryStats] = useState(null);
  const [isRecentSubset, setIsRecentSubset] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [filter, setFilter] = useState('all');
  const [selectedAlert, setSelected] = useState(null);
  const [currentPage, setCurrentPage] = useState(1);
  const itemsPerPage = 12;

  const fetchAlerts = useCallback(async (isInitial = false) => {
    if (isInitial) setLoading(true);
    try {
      const res = await authenticatedFetch('/api/fraud-alerts');
      if (!res || !res.ok) throw new Error(`API error: ${res?.status}`);
      const data = await res.json();
      const alertsData = Array.isArray(data) ? data : (data.alerts || []);
      const alertList = Array.isArray(alertsData) ? alertsData : [];
      setAlerts(alertList);
      if (data.stats) {
        setSummaryStats(data.stats);
      }
      setIsRecentSubset(Boolean(data.is_recent_subset));
      setError(null);
    } catch {
      setError('Could not load anomaly alerts. Is the backend running?');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchAlerts(true);
    const intervalMs = getRefreshIntervalMs(6000);
    if (!intervalMs) return undefined;
    const interval = setInterval(() => fetchAlerts(false), intervalMs);
    return () => clearInterval(interval);
  }, [fetchAlerts]);

  const getConfidenceRatio = (confidence) => {
    let c = parseFloat(confidence || 0);
    if (c > 1.0) c = c / 100.0;
    return c;
  };

  const getConfidenceColor = (confidence) => {
    const c = getConfidenceRatio(confidence);
    if (c > 0.8) return '#ef4444';
    if (c > 0.6) return '#f59e0b';
    return '#22c55e';
  };

  const getSeverityBadge = (severity) => {
    const s = String(severity || 'medium').toLowerCase();
    return ['critical', 'high', 'medium', 'low'].includes(s) ? s : 'medium';
  };

  const getTypeBadge = (type) => {
    const t = type?.toLowerCase() || '';
    let badgeClass = 'badge-normal';
    const label = type?.replace(/_/g, ' ') || 'Anomaly Excursion';
    if (t.includes('anomaly') || t.includes('cluster') || t.includes('excursion')) badgeClass = 'badge-danger';
    else if (t.includes('intrusion') || t.includes('tamper') || t.includes('frequency')) badgeClass = 'badge-warning';

    return (
      <span className={`status-badge ${badgeClass}`}>
        {label}
      </span>
    );
  };

  // Filter strictly by authoritative severity field (no overlapping ratio rules)
  const filtered = alerts.filter(a => {
    if (filter === 'all') return true;
    return getSeverityBadge(a.severity) === filter;
  });

  // Canonical sensor_data anomaly totals (manual user reports excluded)
  const totalAlertsCount = summaryStats?.total_alerts ?? alerts.length;
  const criticalCount = summaryStats?.critical_alerts ?? alerts.filter(a => ['critical', 'high'].includes(getSeverityBadge(a.severity))).length;
  const pendingCount = summaryStats?.pending_alerts;
  const totalBlocksCount = summaryStats?.total_blocks;
  const totalPages = Math.max(1, Math.ceil(filtered.length / itemsPerPage));
  const safePage = Math.min(currentPage, totalPages);
  const pagedAlerts = filtered.slice((safePage - 1) * itemsPerPage, safePage * itemsPerPage);

  return (
    <Layout>
      <div className="fraud-container">

        {/* Header */}
        <div className="fraud-header">
          <div>
            <h1 className="fraud-title">Sensor Anomaly Alerts</h1>
            <p className="fraud-subtitle">Observed sensor deviations from the LSTM autoencoder (manual user reports are tracked separately and excluded from these totals)</p>
            {totalAlertsCount > 0 && (
              <div className="fraud-alert-badge">
                <span className="fraud-alert-dot" />
                {totalAlertsCount.toLocaleString()} sensor anomalies in DB{isRecentSubset ? ` (showing ${alerts.length} most recent)` : ''}
              </div>
            )}
          </div>
          <button
            className={`fraud-refresh-btn ${loading ? 'spinning' : ''}`}
            onClick={() => fetchAlerts(true)}
          >
            Refresh Data
          </button>
        </div>

        {/* ── Stats (100% Connected to MongoDB Canonical Stats) ── */}
        <div className="fraud-stats">
          <div className="fraud-stat-card">
            <div className="fraud-stat-num">{Number(totalAlertsCount).toLocaleString()}</div>
            <div className="fraud-stat-lbl">Total Anomaly Ingests</div>
          </div>
          <div className="fraud-stat-card">
            <div className="fraud-stat-num" style={{ color: '#ef4444' }}>{Number(criticalCount).toLocaleString()}</div>
            <div className="fraud-stat-lbl">Critical / High Severity</div>
          </div>
          <div className="fraud-stat-card">
            <div className="fraud-stat-num" style={{ color: '#38bdf8' }}>
              {pendingCount != null ? Number(pendingCount).toLocaleString() : '—'}
            </div>
            <div className="fraud-stat-lbl">Pending Alerts</div>
          </div>
          <div className="fraud-stat-card">
            <div className="fraud-stat-num" style={{ color: '#10b981' }}>
              {totalBlocksCount != null ? Number(totalBlocksCount).toLocaleString() : '—'}
            </div>
            <div className="fraud-stat-lbl">Audit Log Blocks</div>
          </div>
        </div>

        {/* ── Loading / Error / Empty ── */}
        {loading && alerts.length === 0 ? (
          <div className="fraud-loading">
            <div className="fraud-spinner" />
            <p>Syncing anomaly alerts from MongoDB...</p>
          </div>
        ) : error ? (
          <div className="fraud-error"><p>Notice: {error}</p></div>
        ) : alerts.length === 0 ? (
          <div className="fraud-empty">
            <div className="check-icon">[OK]</div>
            <h3>System Secure</h3>
            <p>No suspicious patterns detected in recent blocks.</p>
          </div>
        ) : (
          <div className="fraud-table-container">

            {/* ── Panel header + filter ── */}
            <div className="fraud-panel-header">
              <span className="fraud-panel-title">
                Recent Anomaly Log
                <span className="fraud-panel-badge">{filtered.length} matching filter of {alerts.length} loaded</span>
              </span>
              <div className="fraud-filter-row">
                {['all', 'critical', 'high', 'medium', 'low'].map(f => (
                  <button
                    key={f}
                    className={`fraud-filter-btn ${filter === f ? 'active' : ''}`}
                    onClick={() => { setFilter(f); setCurrentPage(1); }}
                  >
                    {f.charAt(0).toUpperCase() + f.slice(1)}
                  </button>
                ))}
              </div>
            </div>

            {/* ── Table ── */}
            {filtered.length === 0 ? (
              <div className="fraud-empty" style={{ padding: '3rem' }}>
                <p style={{ color: '#64748b' }}>No alerts match this filter.</p>
              </div>
            ) : (
              <>
              <div className="fraud-table-scroll">
                <table className="fraud-table">
                  <thead>
                    <tr>
                      <th>Detection Type &amp; Observation</th>
                      <th>Target Asset</th>
                      <th>Heuristic Score</th>
                      <th>Time Detected</th>
                      <th>Severity</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pagedAlerts.map((alert, i) => {
                      const rawConf = parseFloat(alert.confidence || 0);
                      const confRatio = rawConf > 1.0 ? rawConf / 100.0 : rawConf;
                      const confPercent = (confRatio * 100.0).toFixed(1);
                      const effectiveSev = getSeverityBadge(alert.severity);
                      return (
                        <tr
                          key={alert.id || i}
                          className={effectiveSev === 'critical' || effectiveSev === 'high' ? 'row-high' : ''}
                        >
                          <td>
                            <div style={{ display: 'flex', flexDirection: 'column', gap: '3px' }}>
                              {getTypeBadge(alert.type)}
                              {alert.message && (
                                <span style={{ fontSize: '0.72rem', color: '#94a3b8', maxWidth: '300px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={alert.message}>
                                  {alert.message.split('|')[0].trim()}
                                </span>
                              )}
                            </div>
                          </td>
                          <td>
                            <code className="asset-id">{alert.asset_id}</code>
                          </td>
                          <td>
                            <div className="confidence-cell">
                              <div className="conf-bar-bg">
                                <div
                                  className="conf-bar-fill"
                                  style={{
                                    width: `${confRatio * 100}%`,
                                    background: getConfidenceColor(confRatio),
                                  }}
                                />
                              </div>
                              <span style={{ color: getConfidenceColor(confRatio) }}>
                                {confPercent}%
                              </span>
                            </div>
                          </td>
                          <td className="timestamp">{formatUtcTimestamp(alert.timestamp)}</td>
                          <td>
                            <span className={`risk-badge risk-${effectiveSev}`}>
                              {effectiveSev.toUpperCase()}
                            </span>
                          </td>
                          <td>
                            <button
                              className="row-action-btn"
                              title="Inspect Cryptographic Telemetry Audit"
                              onClick={() => setSelected(alert)}
                            >
                              Inspect
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <PaginationBar
                currentPage={safePage}
                totalItems={filtered.length}
                itemsPerPage={itemsPerPage}
                noun="alerts"
                totalInDb={totalAlertsCount}
                onPageChange={setCurrentPage}
              />
            </>
            )}
          </div>
        )}

        {/* ── Detail Modal ── */}
        {selectedAlert && (
          <div className="modal-overlay" onClick={() => setSelected(null)}>
            <div className="fraud-modal" onClick={e => e.stopPropagation()}>
              <div className="fraud-modal-header">
                <h2>Alert Details</h2>
                <button className="fraud-modal-close" onClick={() => setSelected(null)}>×</button>
              </div>
              <div className="fraud-modal-body">

                <div className="fraud-modal-section">
                  <div className="fraud-modal-section-title">Detection Info</div>
                  <div className="fraud-detail-grid">
                    <div className="fraud-detail-item">
                      <span className="fraud-detail-label">Type</span>
                      <span className="fraud-detail-value">
                        {getTypeBadge(selectedAlert.type)}
                      </span>
                    </div>
                    <div className="fraud-detail-item">
                      <span className="fraud-detail-label">Asset ID</span>
                      <span className="fraud-detail-value" style={{ fontFamily: 'monospace', color: '#0ea5e9' }}>
                        {selectedAlert.asset_id}
                      </span>
                    </div>
                    <div className="fraud-detail-item">
                      <span className="fraud-detail-label">Heuristic Score</span>
                      <span className="fraud-detail-value" style={{ color: getConfidenceColor(selectedAlert.confidence) }}>
                        {(getConfidenceRatio(selectedAlert.confidence) * 100).toFixed(1)}% (not probability)
                      </span>
                    </div>
                    <div className="fraud-detail-item">
                      <span className="fraud-detail-label">Severity</span>
                      <span className="fraud-detail-value">
                        {getSeverityBadge(selectedAlert.severity).toUpperCase()}
                      </span>
                    </div>
                    <div className="fraud-detail-item">
                      <span className="fraud-detail-label">Time Detected</span>
                      <span className="fraud-detail-value">{formatUtcTimestamp(selectedAlert.timestamp)}</span>
                    </div>
                    <div className="fraud-detail-item">
                      <span className="fraud-detail-label">Status</span>
                      <span className="fraud-detail-value" style={{ color: selectedAlert.resolved ? '#10b981' : '#f59e0b' }}>
                        {selectedAlert.resolved ? 'Resolved' : 'Open'}
                      </span>
                    </div>
                  </div>
                </div>

                {selectedAlert.message && (
                  <div className="fraud-modal-section">
                    <div className="fraud-modal-section-title">Diagnostic Telemetry &amp; Sensor Rationale</div>
                    <p style={{ color: '#cbd5e1', lineHeight: 1.5 }}>{selectedAlert.message}</p>
                    <div style={{ marginTop: '8px', padding: '8px 10px', background: 'rgba(15,23,42,0.6)', borderRadius: '6px', fontSize: '0.74rem', color: '#94a3b8' }}>
                      Check the Signed Audit-Log Explorer to verify block anchoring and Ed25519 signature status.
                    </div>
                  </div>
                )}

                <div className="fraud-modal-section">
                  <div className="fraud-modal-section-title">Suggested Action</div>
                  <p>
                    {selectedAlert.recommendation ||
                      'Review the observed readings with authorized personnel and check sensor calibration; the model does not determine physical root cause.'}
                  </p>
                </div>

              </div>
            </div>
          </div>
        )}

      </div>
    </Layout>
  );
}