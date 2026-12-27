import { useState, useEffect, useCallback } from 'react';
import Layout from '../components/layout/Layout';
import PaginationBar from '../components/PaginationBar';
import { authenticatedFetch, getRefreshIntervalMs, formatUtcTimestamp } from '../utils/api';
import './HistoryPage.css';

const HistoryPage = () => {
  const [historyData, setHistoryData] = useState([]);
  const [totals, setTotals] = useState({ scans: null, anomalies: null, normal: null });
  const [loading, setLoading] = useState(true);
  const [searchTerm, setSearchTerm] = useState('');
  const [filterStatus, setFilterStatus] = useState('all');
  const [currentPage, setCurrentPage] = useState(1);
  const [selectedItem, setSelectedItem] = useState(null);
  const [serverOffset, setServerOffset] = useState(0);
  const serverPageSize = 200;
  const itemsPerPage = 12;

  const fetchHistory = useCallback(async (offset = serverOffset) => {
    try {
      const res = await authenticatedFetch(`/api/history/all?limit=${serverPageSize}&offset=${offset}`);
      if (res?.ok) {
        const data = await res.json();
        if (data && Array.isArray(data.history)) {
          setHistoryData(data.history);
          setTotals({
            scans: data.total_scans ?? data.history.length,
            anomalies: data.total_anomalies ?? data.history.filter(r => r.anomaly === 1 || r.status === 'critical').length,
            normal: data.total_normal ?? Math.max(0, (data.total_scans ?? data.history.length) - (data.total_anomalies ?? 0)),
          });
        }
      }
    } catch (error) {
      console.error('[History] Fetch failed:', error);
    } finally {
      setLoading(false);
    }
  }, [serverOffset]);

  useEffect(() => {
    fetchHistory(serverOffset);
    const intervalMs = getRefreshIntervalMs(6000);
    if (!intervalMs || serverOffset > 0) return undefined;
    const interval = setInterval(() => fetchHistory(0), intervalMs);
    return () => clearInterval(interval);
  }, [fetchHistory, serverOffset]);

  const getStatusClass = (status) => {
    const s = status?.toLowerCase();
    if (s === 'recorded' || s === 'verified' || s === 'normal') return 'status-info';
    if (s === 'critical' || s === 'failed') return 'status-danger';
    if (s === 'pending') return 'status-warning';
    return 'status-info';
  };

  const filteredData = historyData.filter(item => {
    const term = searchTerm.toLowerCase();
    const matchesSearch =
      (item.device ?? '').toLowerCase().includes(term) ||
      (item.machine_name ?? '').toLowerCase().includes(term) ||
      (item.hash ?? '').toLowerCase().includes(term) ||
      (item.id ?? '').toLowerCase().includes(term);
    const matchesFilter =
      filterStatus === 'all' ||
      (filterStatus === 'recorded' && (item.status === 'recorded' || item.status === 'verified' || item.status === 'normal')) ||
      (filterStatus === 'critical' && (item.status === 'critical' || item.anomaly === 1));
    return matchesSearch && matchesFilter;
  });

  const totalPages = Math.max(1, Math.ceil(filteredData.length / itemsPerPage));
  const safePage = Math.min(currentPage, totalPages);
  const currentData = filteredData.slice((safePage - 1) * itemsPerPage, safePage * itemsPerPage);

  const handleExportCSV = () => {
    const headers = ['ID', 'Device', 'Machine', 'Hash', 'Status', 'Temperature_C', 'Vibration_mms', 'Energy_kWh', 'Pressure_bar', 'Loss', 'HeuristicScore', 'Timestamp'];
    const csvRows = filteredData.map(h =>
      `"${h.id}","${h.device}","${h.machine_name || h.device}","${h.hash ?? ''}","${h.status}",${h.temp ?? ''},${h.vib ?? ''},${h.pwr ?? ''},${h.pressure ?? ''},${h.loss ?? ''},${h.confidence ?? ''},"${h.timestamp}"`
    );
    const blob = new Blob([[headers.join(','), ...csvRows].join('\n')], { type: 'text/csv' });
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `depin-audit-log-${new Date().getTime()}.csv`;
    a.click();
  };

  return (
    <Layout>
      <div className="history-container">

        {/* Header & Export */}
        <div className="page-header">
          <div>
            <h1 className="page-title">Telemetry History &amp; Recording Log</h1>
            <p className="page-subtitle">Recorded readings and anomaly flags from MongoDB (see Audit-Log Explorer for chain verification)</p>
          </div>
          <button className="export-button" onClick={handleExportCSV} title="Exports only the currently loaded batch of records">
            Export Loaded CSV ({filteredData.length})
          </button>
        </div>

        {/* Mini Stats Grid (100% Identical to Dashboard & AI Analysis) */}
        <div className="history-stats-grid">
          <div className="stat-card">
            <span className="stat-label">Total Recorded Readings</span>
            <span className="stat-value">
              {totals.scans !== null ? Number(totals.scans).toLocaleString() : historyData.length}
            </span>
          </div>
          <div className="stat-card">
            <span className="stat-label">Flagged Anomaly Readings</span>
            <span className="stat-value text-danger">
              {totals.anomalies !== null ? Number(totals.anomalies).toLocaleString() : historyData.filter(h => h.status === 'critical' || h.anomaly === 1).length}
            </span>
          </div>
          <div className="stat-card">
            <span className="stat-label">Within-Threshold Readings</span>
            <span className="stat-value text-success">
              {totals.normal !== null ? Number(totals.normal).toLocaleString() : historyData.filter(h => h.status === 'recorded' || h.status === 'verified' || h.status === 'normal').length}
            </span>
          </div>
        </div>

        {/* Search and Filters */}
        <div className="controls-section">
          <div className="search-wrapper">
            <input
              type="text"
              placeholder="Search by Node ID, Machine Name, Hash, or Mongo ID..."
              value={searchTerm}
              onChange={(e) => { setSearchTerm(e.target.value); setCurrentPage(1); }}
              className="search-input"
            />
          </div>
          <div className="filter-wrapper">
            <select
              value={filterStatus}
              onChange={(e) => { setFilterStatus(e.target.value); setCurrentPage(1); }}
              className="filter-select"
            >
              <option value="all">All Telemetry Logs ({historyData.length} recent)</option>
              <option value="recorded">Recorded / Within Threshold Only</option>
              <option value="critical">Flagged Anomalies Only</option>
            </select>
          </div>
        </div>

        {/* Activity Table */}
        <div className="table-container">
          {loading ? (
            <div className="loader">Syncing telemetry logs with MongoDB &amp; Ledger...</div>
          ) : filteredData.length === 0 ? (
            <div className="empty-state">No matching activity logs found.</div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>Cryptographic Hash</th>
                  <th>Node Machine</th>
                  <th>Telemetry Readings</th>
                  <th>AI Loss / Conf</th>
                  <th>Audit Status</th>
                  <th>Recorded Time</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {currentData.map((item) => (
                  <tr key={item.id}>
                    <td>
                      {item.hash ? (
                        <code className="id-badge" style={{ fontFamily: 'monospace', fontSize: '0.75rem', color: '#38bdf8' }}>
                          {`${item.hash.slice(0, 14)}...`}
                        </code>
                      ) : (
                        <span style={{ fontSize: '0.72rem', color: '#f59e0b' }}>Missing digest</span>
                      )}
                    </td>
                    <td>
                      <strong className="node-code">{item.device}</strong>
                      {item.machine_name && item.machine_name !== item.device && (
                        <div style={{ fontSize: '0.72rem', color: '#64748b' }}>{item.machine_name}</div>
                      )}
                    </td>
                    <td style={{ fontSize: '0.8rem', color: '#cbd5e1' }}>
                      {item.temp != null ? `${Number(item.temp).toFixed(2)}°C` : '—'} · {item.vib != null ? `${Number(item.vib).toFixed(2)} mm/s` : '—'} · {item.pwr != null ? `${Number(item.pwr).toFixed(2)} kWh` : '—'}{item.pressure != null ? ` · ${Number(item.pressure).toFixed(1)} bar` : ' · — bar'}
                    </td>
                    <td style={{ fontSize: '0.78rem' }}>
                      <span style={{ color: item.loss != null && item.threshold != null && item.loss > item.threshold ? '#ef4444' : '#94a3b8', fontWeight: 600 }}>
                        {item.loss != null ? Number(item.loss).toFixed(4) : 'Unavailable'}
                      </span>
                      {item.confidence ? (
                        <span style={{ color: '#38bdf8', marginLeft: '6px', fontSize: '0.72rem' }}>
                          ({Number(item.confidence).toFixed(1)}%)
                        </span>
                      ) : null}
                    </td>
                    <td>
                      <span className={`status-pill ${getStatusClass(item.status)}`}>
                        {item.status === 'critical' || item.anomaly === 1 ? 'ANOMALY' : 'RECORDED'}
                      </span>
                    </td>
                    <td title={item.timestamp} style={{ fontSize: '0.8rem', color: '#94a3b8' }}>
                      {formatUtcTimestamp(item.timestamp)}
                    </td>
                    <td>
                      <button className="details-link" onClick={() => setSelectedItem(item)}>
                        Inspect Record
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        {/* Pagination Controls */}
        <PaginationBar
          currentPage={safePage}
          totalItems={filteredData.length}
          itemsPerPage={itemsPerPage}
          noun="audit entries"
          totalInDb={totals.scans ?? filteredData.length}
          onPageChange={setCurrentPage}
        />
        {(totals.scans ?? 0) > serverPageSize && (
          <div style={{ display: 'flex', justifyContent: 'center', gap: '10px', marginTop: '10px', fontSize: '0.8rem', color: '#94a3b8', alignItems: 'center' }}>
            <button
              className="details-link"
              disabled={serverOffset === 0}
              onClick={() => { setServerOffset(o => Math.max(0, o - serverPageSize)); setCurrentPage(1); }}
            >
              Newer {serverPageSize}
            </button>
            <span>Window: {serverOffset + 1}–{serverOffset + historyData.length} of {totals.scans}</span>
            <button
              className="details-link"
              disabled={serverOffset + serverPageSize >= (totals.scans ?? 0)}
              onClick={() => { setServerOffset(o => o + serverPageSize); setCurrentPage(1); }}
            >
              Older {serverPageSize}
            </button>
          </div>
        )}

        {/* View Details Popup */}
        {selectedItem && (
          <div className="modal-overlay" onClick={() => setSelectedItem(null)}>
            <div className="details-modal" onClick={e => e.stopPropagation()}>
              <div className="modal-header">
                <h3>Cryptographic Audit Details</h3>
                <button onClick={() => setSelectedItem(null)}>×</button>
              </div>
              <div className="modal-body">
                <p><strong>Device ID:</strong> {selectedItem.device} ({selectedItem.machine_name || selectedItem.device})</p>
                <p><strong>Status:</strong> <span className={`status-pill ${getStatusClass(selectedItem.status)}`}>{selectedItem.status.toUpperCase()}</span></p>
                <p><strong>Payload Digest:</strong><br/>{selectedItem.hash ? <code style={{ wordBreak: 'break-all', color: '#38bdf8', background: 'rgba(56,189,248,0.1)', padding: '4px', borderRadius: '4px' }}>{selectedItem.hash}</code> : <span style={{ color: '#f59e0b' }}>Missing digest in stored record</span>}</p>
                <p><strong>Telemetry Metrics:</strong> Temp: {selectedItem.temp != null ? `${selectedItem.temp}°C` : '—'} | Vibration: {selectedItem.vib != null ? `${selectedItem.vib} mm/s` : '—'} | Energy: {selectedItem.pwr != null ? `${selectedItem.pwr} kWh` : '—'} | Pressure: {selectedItem.pressure != null ? `${selectedItem.pressure} bar` : '—'}</p>
                <p><strong>AI Reconstruction Score:</strong> <span style={{ color: selectedItem.loss != null && selectedItem.threshold != null && selectedItem.loss > selectedItem.threshold ? '#ef4444' : '#22c55e', fontWeight: 600 }}>{selectedItem.loss != null ? Number(selectedItem.loss).toFixed(6) : 'Unavailable'}</span> (Threshold: {selectedItem.threshold != null ? Number(selectedItem.threshold).toFixed(6) : 'Unavailable'})</p>
                <p><strong>Heuristic Severity Score:</strong> <span style={{ color: '#38bdf8', fontWeight: 600 }}>{selectedItem.confidence !== undefined ? `${Number(selectedItem.confidence).toFixed(1)}%` : '—'}</span> (not a probability{selectedItem.severity ? `; severity: ${selectedItem.severity}` : ''})</p>
                <p><strong>AI Inference Engine:</strong> {selectedItem.ai_source}</p>
                {selectedItem.description && <p><strong>Analysis:</strong> {selectedItem.description}</p>}
                <p><strong>Recommendation:</strong> {selectedItem.recommendation || 'Operational parameters nominal.'}</p>
                <p><strong>Local Timestamp:</strong> {formatUtcTimestamp(selectedItem.timestamp)}</p>
                <p><strong>ISO Timestamp (UTC):</strong> {selectedItem.timestamp}</p>
              </div>
            </div>
          </div>
        )}

      </div>
    </Layout>
  );
};

export default HistoryPage;