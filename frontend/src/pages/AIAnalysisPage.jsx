import { useState, useEffect, useCallback } from 'react';
import Layout from '../components/layout/Layout';
import PaginationBar from '../components/PaginationBar';
import { authenticatedFetch, getRefreshIntervalMs, formatUtcTimestamp } from '../utils/api';
import './AIAnalysisPage.css';

const AIAnalysisPage = () => {
  const [analysisResults, setAnalysisResults] = useState([]);
  const [aiStats, setAiStats] = useState({
    totalAnalyses: 0,
    anomaliesDetected: 0,
    accuracy: null,
    precision: null,
    recall: null,
    f1: null,
    modelsActive: null,
  });
  const [aiModels, setAiModels] = useState([]);
  const [selectedAnalysis, setSelectedAnalysis] = useState(null);
  const [selectedModel, setSelectedModel] = useState('All Models');
  const [loading, setLoading] = useState(true);
  const [currentPage, setCurrentPage] = useState(1);
  const itemsPerPage = 10;

  const fetchAIData = useCallback(async () => {
    try {
      const res = await authenticatedFetch('/api/ai-analysis');
      if (!res || !res.ok) return;

      const data = await res.json();
      if (!data) return;

      setAiStats({
        totalAnalyses: Number(data.total_analyses ?? 0),
        anomaliesDetected: Number(data.anomalies_found ?? 0),
        accuracy: data.lstm_accuracy ?? data.accuracy ?? null,
        precision: data.lstm_precision ?? null,
        recall: data.lstm_recall ?? null,
        f1: data.lstm_f1 ?? null,
        modelsActive: data.active_models_count ?? null,
      });

      if (data.available_models && Array.isArray(data.available_models)) {
        setAiModels(data.available_models);
      }

      if (data.recent_results && Array.isArray(data.recent_results)) {
        setAnalysisResults(
          data.recent_results.map((rec, i) => ({
            id: rec.id ?? `${rec.device || 'device'}-${rec.timestamp || i}`,
            device: rec.device ?? 'Unknown',
            machine_name: rec.machine_name ?? rec.device ?? 'Unknown',
            type: rec.analysis_type ?? '6-Channel Temporal Reconstruction',
            severity: rec.severity ?? 'high',
            confidence: Math.min(100, Math.max(0, Number(rec.confidence ?? 85.0))),
            loss: rec.loss != null && Number.isFinite(Number(rec.loss)) ? Number(rec.loss) : null,
            threshold: rec.threshold != null && Number.isFinite(Number(rec.threshold)) ? Number(rec.threshold) : null,
            detected: rec.timestamp ?? new Date().toISOString(),
            description: rec.description ?? 'Sensor excursion detected above threshold',
            recommendation: rec.recommendation ?? 'Inspect physical equipment and cooling circuit.',
            aiModel: rec.model_name ?? 'PyTorch 6-Channel Temporal LSTM Autoencoder',
          }))
        );
      }
    } catch (error) {
      console.error('[AIAnalysis] Fetch failed:', error.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchAIData();
    const intervalMs = getRefreshIntervalMs(6000);
    if (!intervalMs) return undefined;
    const interval = setInterval(fetchAIData, intervalMs);
    return () => clearInterval(interval);
  }, [fetchAIData]);

  const filteredResults = selectedModel === 'All Models'
    ? analysisResults
    : analysisResults.filter(a => a.aiModel === selectedModel);
  const totalPages = Math.max(1, Math.ceil(filteredResults.length / itemsPerPage));
  const safePage = Math.min(currentPage, totalPages);
  const pagedResults = filteredResults.slice((safePage - 1) * itemsPerPage, safePage * itemsPerPage);

  const getSeverityColor = (severity) => {
    const s = (severity || '').toLowerCase();
    switch (s) {
      case 'critical':
      case 'high': return { bg: '#ef444420', text: '#ef4444' };
      case 'warning':
      case 'medium': return { bg: '#f59e0b20', text: '#f59e0b' };
      case 'normal':
      case 'low': return { bg: '#22c55e20', text: '#22c55e' };
      default: return { bg: '#6b728020', text: '#6b7280' };
    }
  };

  const getConfidenceRationale = (_confidence, loss, threshold) => {
    const l = Number(loss || 0);
    const t = Number(threshold || 0.163046);
    const ratio = t > 0 ? l / t : 0;
    if (ratio >= 2.0) {
      return {
        tier: 'Score >= 2.0x Threshold',
        color: '#ef4444',
        text: `Heuristic ratio only: anomaly score (${l.toFixed(4)}) is ${ratio.toFixed(2)}x the configured threshold (${t.toFixed(4)}). This is not a calibrated probability or root-cause diagnosis.`,
      };
    }
    if (ratio >= 1.35) {
      return {
        tier: 'Score 1.35x–2.0x Threshold',
        color: '#f59e0b',
        text: `Heuristic ratio only: anomaly score (${l.toFixed(4)}) is ${ratio.toFixed(2)}x the configured threshold (${t.toFixed(4)}). Cause is not inferred automatically.`,
      };
    }
    return {
      tier: 'Score Above Threshold',
      color: '#38bdf8',
      text: `Heuristic ratio only: anomaly score (${l.toFixed(4)}) is above the configured threshold (${t.toFixed(4)}). The model does not classify drift type or physical root cause.`,
    };
  };

  return (
    <Layout>
      <div className="ai-analysis-container">
        <div className="page-header">
          <div>
            <h1 className="page-title">AI Anomaly Detection</h1>
            <p className="page-subtitle">
              Single active 6-channel PyTorch LSTM Autoencoder on replayed simulated telemetry
            </p>
          </div>
          <button className="analyze-button" onClick={fetchAIData}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" width="20">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
            Refresh Analysis
          </button>
        </div>

        {/* Stats Section (100% Identical to Dashboard, History & Fraud Alerts) */}
        <div className="ai-stats-grid">
          {[
            { bg: 'linear-gradient(135deg,#0ea5e9,#0284c7)', value: loading ? '...' : aiStats.totalAnalyses.toLocaleString(), label: 'Total Telemetry Scans (MongoDB)', icon: 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z' },
            { bg: 'linear-gradient(135deg,#ef4444,#dc2626)', value: loading ? '...' : aiStats.anomaliesDetected.toLocaleString(), label: 'Flagged Anomalies (MongoDB)', icon: 'M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z' },
            { bg: 'linear-gradient(135deg,#22c55e,#16a34a)', value: loading || aiStats.accuracy === null ? '...' : `${aiStats.accuracy}%`, label: `Val Acc (Rec ${aiStats.recall ?? '—'}%, F1 ${aiStats.f1 ?? '—'}%)`, icon: 'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z' },
            { bg: 'linear-gradient(135deg,#8b5cf6,#7c3aed)', value: loading || aiStats.modelsActive === null ? '...' : aiStats.modelsActive, label: 'Live Runtime Models', icon: 'M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z' },
          ].map((stat, i) => (
            <div key={i} className="ai-stat-card">
              <div className="ai-stat-icon" style={{ background: stat.bg }}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d={stat.icon} />
                </svg>
              </div>
              <div className="ai-stat-content">
                <div className="ai-stat-value">{stat.value}</div>
                <div className="ai-stat-label">{stat.label}</div>
              </div>
            </div>
          ))}
        </div>

        {/* Results Section */}
        <div className="analysis-section">
          <div className="section-header">
            <h2 className="section-title">Recent Anomaly Evaluations ({pagedResults.length} of {filteredResults.length} loaded)</h2>
            <select
              className="model-filter"
              value={selectedModel}
              onChange={e => { setSelectedModel(e.target.value); setCurrentPage(1); }}
            >
              <option>All Models</option>
              {aiModels.map(m => <option key={m} value={m}>{m}</option>)}
            </select>
          </div>

          {loading && analysisResults.length === 0 ? (
            <p className="status-message">Loading AI analysis from MongoDB...</p>
          ) : filteredResults.length === 0 ? (
            <p className="status-message">No anomaly excursions recorded yet — all 33 machines operating within nominal thresholds.</p>
          ) : (
            <>
              <div className="analysis-list">
                {pagedResults.map((analysis) => (
                <div key={analysis.id} className="analysis-card">
                  <div className="analysis-header">
                    <div className="analysis-device">
                      <div className="device-icon-ai">
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M9 3v2m6-2v2M9 19v2m6-2v2M5 9H3m2 6H3m18-6h-2m2 6h-2M7 19h10a2 2 0 002-2V7a2 2 0 00-2-2H7a2 2 0 00-2 2v10a2 2 0 002 2zM9 9h6v6H9V9z" />
                        </svg>
                      </div>
                      <div>
                        <div className="device-name-ai">
                          {analysis.device} {analysis.machine_name && analysis.machine_name !== analysis.device ? `· ${analysis.machine_name}` : ''}
                        </div>
                        <div className="analysis-type">{analysis.type}</div>
                      </div>
                    </div>
                    <div
                      className="severity-badge"
                      style={{
                        background: getSeverityColor(analysis.severity).bg,
                        color: getSeverityColor(analysis.severity).text,
                      }}
                    >
                      {analysis.severity.toUpperCase()}
                    </div>
                  </div>

                  <div className="confidence-bar-container">
                    <div className="confidence-label">
                      <span>Heuristic Score (Not Probability)</span>
                      <span className="confidence-value">
                        {Number(analysis.confidence).toFixed(1)}%
                        {analysis.loss != null && analysis.threshold != null ? (
                          <span style={{ fontSize: '0.72rem', color: '#94a3b8', fontWeight: 500, marginLeft: '6px' }}>
                            (Score: {Number(analysis.loss).toFixed(4)} / Cutoff: {Number(analysis.threshold).toFixed(4)})
                          </span>
                        ) : (
                          <span style={{ fontSize: '0.72rem', color: '#94a3b8', fontWeight: 500, marginLeft: '6px' }}>
                            (Score unavailable)
                          </span>
                        )}
                      </span>
                    </div>
                    <div className="confidence-bar">
                      <div
                        className="confidence-fill"
                        style={{
                          width: `${analysis.confidence}%`,
                          background:
                            analysis.severity === 'critical' || analysis.severity === 'high'
                              ? '#ef4444'
                              : analysis.severity === 'medium' || analysis.severity === 'warning'
                              ? '#f59e0b'
                              : '#10b981',
                        }}
                      />
                    </div>
                    {analysis.loss != null && analysis.threshold != null && (
                      <div style={{
                        marginTop: '6px',
                        padding: '6px 10px',
                        background: 'rgba(15,23,42,0.5)',
                        borderRadius: '6px',
                        border: '1px solid rgba(255,255,255,0.06)',
                        fontSize: '0.72rem',
                        lineHeight: 1.4,
                        color: '#94a3b8',
                      }}>
                        <strong style={{ color: getConfidenceRationale(analysis.confidence, analysis.loss, analysis.threshold).color }}>
                          Score Rationale ({getConfidenceRationale(analysis.confidence, analysis.loss, analysis.threshold).tier}):
                        </strong>{' '}
                        {getConfidenceRationale(analysis.confidence, analysis.loss, analysis.threshold).text}
                      </div>
                    )}
                  </div>

                  <div className="analysis-description">{analysis.description}</div>
                  <div className="analysis-meta">
                    <div className="meta-item">{formatUtcTimestamp(analysis.detected)}</div>
                    <div className="meta-item">{analysis.aiModel}</div>
                  </div>

                  <button className="view-recommendation-button" onClick={() => setSelectedAnalysis(analysis)}>
                    View Recommendation
                  </button>
                </div>
              ))}
              </div>
              <PaginationBar
                currentPage={safePage}
                totalItems={filteredResults.length}
                itemsPerPage={itemsPerPage}
                noun="evaluations"
                totalInDb={aiStats.anomaliesDetected}
                onPageChange={setCurrentPage}
              />
            </>
          )}
        </div>

        {/* Offline Experimental Research Section (Preserved, Not Active in Runtime) */}
        <div className="analysis-section" style={{ marginTop: '20px' }}>
          <div className="section-header" style={{ flexWrap: 'wrap', gap: '8px' }}>
            <h2 className="section-title">Offline Experimental Model: DeviceGCN (Not Active in Runtime)</h2>
            <span style={{ fontSize: '0.72rem', fontWeight: 600, padding: '4px 10px', borderRadius: '999px', background: 'rgba(148,163,184,0.16)', color: '#cbd5e1', border: '1px solid rgba(148,163,184,0.3)' }}>
              OFFLINE RESEARCH ONLY
            </span>
          </div>
          <div className="analysis-card" style={{ borderColor: 'rgba(148,163,184,0.22)' }}>
            <div className="analysis-description" style={{ marginTop: 0, lineHeight: 1.55 }}>
              <strong>Implementation:</strong> Pure-PyTorch 2-layer Kipf &amp; Welling GCN (<code>DeviceGCN(6, 16, 2)</code>, 146 parameters) in <code>ai-service/gnn_model.py</code>. Does <strong>not</strong> use PyTorch Geometric. Retired from the live backend scheduler in PR #4 and preserved for offline research and demonstration.
            </div>
            <div style={{ marginTop: '10px', fontSize: '0.82rem', color: '#cbd5e1', lineHeight: 1.55 }}>
              <strong>Historical Offline Metrics (3,465 consecutive row-joined timestamps, not live multi-machine detection):</strong>{' '}
              <code>89.52%</code> acc / <code>71.35%</code> F1 (<code>train_gnn.py</code> / <code>metrics.json</code>) and <code>89.61%</code> acc / <code>71.56%</code> F1 (<code>evaluate_models.py</code> rounded inputs; 3 predictions differ). A zero-ML <code>pressure &lt; 19.47</code> check scores <code>85.11%</code> acc / <code>46.58%</code> F1 on the same rows, and the scaler fit overlaps 30 test rows.
            </div>
            <div style={{ marginTop: '10px', fontSize: '0.78rem', color: '#94a3b8' }}>
              <strong>Reproduce offline:</strong> <code>python ai-service/evaluate_models.py</code> &middot; Details: <code>docs/reports/ai_evaluation.md</code>
            </div>
          </div>
        </div>

        {/* Modal Logic */}
        {selectedAnalysis && (
          <div className="modal-overlay" onClick={() => setSelectedAnalysis(null)}>
            <div className="modal-content-ai" onClick={e => e.stopPropagation()}>
              <div className="modal-header-ai">
                <h2>AI Reconstruction Details</h2>
                <button onClick={() => setSelectedAnalysis(null)}>×</button>
              </div>
              <div className="modal-body-ai">
                <p><strong>Device:</strong> {selectedAnalysis.device} ({selectedAnalysis.machine_name})</p>
                <p><strong>Model:</strong> {selectedAnalysis.aiModel}</p>
                <p><strong>Severity:</strong> {selectedAnalysis.severity.toUpperCase()}</p>
                <p><strong>Heuristic Severity Score:</strong> {Number(selectedAnalysis.confidence).toFixed(1)}%</p>
                <div style={{ margin: '8px 0', padding: '10px', background: 'rgba(15,23,42,0.6)', borderRadius: '6px', fontSize: '0.8rem', color: '#cbd5e1', border: '1px solid rgba(255,255,255,0.06)' }}>
                  <strong style={{ color: '#38bdf8' }}>Score Calculation Note:</strong>
                  <p style={{ margin: '4px 0 0', fontSize: '0.76rem', color: '#94a3b8', lineHeight: 1.45 }}>
                    This is a heuristic mapping from the ratio of reconstruction loss to threshold (not a calibrated probability). Precision: {aiStats.precision ?? '—'}%, Recall: {aiStats.recall ?? '—'}%, F1: {aiStats.f1 ?? '—'}% on the held-out 20% validation split.
                  </p>
                </div>
                <p><strong>Penalized anomaly score:</strong> {selectedAnalysis.loss != null ? Number(selectedAnalysis.loss).toFixed(6) : 'Unavailable'} (Threshold: {selectedAnalysis.threshold != null ? Number(selectedAnalysis.threshold).toFixed(6) : 'Unavailable'})</p>
                <p><strong>Detected At:</strong> {formatUtcTimestamp(selectedAnalysis.detected)}</p>
                <p><strong>Recommendation:</strong></p>
                <div className="recommendation-box">{selectedAnalysis.recommendation}</div>
              </div>
            </div>
          </div>
        )}
      </div>
    </Layout>
  );
};

export default AIAnalysisPage;