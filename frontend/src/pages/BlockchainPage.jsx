import { useState, useEffect, useCallback } from 'react';
import Layout from '../components/layout/Layout';
import PaginationBar from '../components/PaginationBar';
import { authenticatedFetch, getRefreshIntervalMs, formatUtcTimestamp } from '../utils/api';
import { isDemoSession } from '../utils/sessionAuth';
import './BlockchainPage.css';

const BlockchainPage = () => {
  const [blocks, setBlocks] = useState([]);
  const [stats, setStats] = useState({
    totalBlocks: 1,
    transactions: 1,
    anomaliesAnchored: 0,
    networkStatus: 'Active',
  });
  const [selectedBlock, setSelectedBlock] = useState(null);
  const [loading, setLoading] = useState(true);
  const [verifying, setVerifying] = useState(false);
  const [verifyResult, setVerifyResult] = useState(null);
  const [currentPage, setCurrentPage] = useState(1);
  const itemsPerPage = 10;
  const isDemo = isDemoSession();

  const fetchBlockchainData = useCallback(async () => {
    try {
      const res = await authenticatedFetch('/api/blockchain');
      if (!res || !res.ok) return;

      const data = await res.json();
      if (!data) return;

      setStats({
        totalBlocks: Number(data.total_blocks ?? 1),
        transactions: Number(data.transactions ?? 1),
        anomaliesAnchored: Number(data.anomalies_anchored ?? 0),
        networkStatus: data.net_status ?? 'Active',
        gatewayStatus: data.gateway_status ?? 'local',
      });

      if (data.recent_blocks && Array.isArray(data.recent_blocks)) {
        setBlocks(data.recent_blocks);
      }
    } catch (error) {
      console.error('[Blockchain] Fetch failed:', error.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchBlockchainData();
    const intervalMs = getRefreshIntervalMs(6000);
    if (!intervalMs) return undefined;
    const interval = setInterval(fetchBlockchainData, intervalMs);
    return () => clearInterval(interval);
  }, [fetchBlockchainData]);

  const handleVerifyLedger = async () => {
    if (isDemo) return;
    setVerifying(true);
    try {
      const res = await authenticatedFetch('/api/blockchain/verify');
      if (!res || !res.ok) {
        setVerifyResult({
          verified: false,
          status: 'REQUEST_FAILED',
          issues: [`Verification request returned HTTP ${res ? res.status : 'network error'}`],
        });
        return;
      }
      const data = await res.json();
      setVerifyResult(data);
    } catch (error) {
      setVerifyResult({
        verified: false,
        status: 'REQUEST_FAILED',
        issues: [error.message || 'Verification failed'],
      });
    } finally {
      setVerifying(false);
    }
  };

  const getStatusClass = (status) => {
    const s = status?.toLowerCase() || 'recorded';
    if (s === 'dual_signed' || s === 'consortium_verified' || s === 'pending' || s === 'local_only_org1' || s === 'pending_org2_endorsement' || s === 'mempool') return 'status-pending';
    if (s === 'confirmed' || s === 'success') return 'status-confirmed';
    return 'status-error';
  };

  const formatStatusLabel = (status) => {
    if (!status) return 'Recorded';
    if (status === 'dual_signed' || status === 'consortium_verified') return 'Dual-Signed (2-Org)';
    if (status === 'local_only_org1' || status === 'pending_org2_endorsement') return 'Org 1 Local Only';
    return status;
  };

  const totalPages = Math.max(1, Math.ceil(blocks.length / itemsPerPage));
  const safePage = Math.min(currentPage, totalPages);
  const pagedBlocks = blocks.slice((safePage - 1) * itemsPerPage, safePage * itemsPerPage);

  return (
    <Layout>
      <div className="blockchain-container">
        <div className="page-header">
          <div>
            <h1 className="page-title">Signed Audit-Log Explorer</h1>
            <p className="page-subtitle">Ed25519 + SHA-256 append-only audit log (run Verify Ledger Integrity to check Org 1 and Org 2 sync state)</p>
          </div>
          <div className="blockchain-header-actions">
            <button
              className={`sync-button verify-button${verifying ? ' loading' : ''}`}
              onClick={handleVerifyLedger}
              disabled={verifying || isDemo}
              title={isDemo ? 'Disabled in read-only demo mode' : 'Run live local and cross-peer verification'}
            >
              {verifying ? 'Verifying...' : 'Verify Ledger Integrity'}
            </button>
            <button className="sync-button" onClick={fetchBlockchainData}>
              <svg viewBox="0 0 20 20" fill="currentColor" width="16" style={{ marginRight: '8px' }}>
                <path fillRule="evenodd" d="M4 2a1 1 0 011 1v2.101a7.002 7.002 0 0111.601 2.566 1 1 0 11-1.885.666A5.002 5.002 0 005.999 7H9a1 1 0 010 2H4a1 1 0 01-1-1V3a1 1 0 011-1zm.008 9.057a1 1 0 011.276.61A5.002 5.002 0 0014.001 13H11a1 1 0 110-2h5a1 1 0 011 1v5a1 1 0 11-2 0v-2.101a7.002 7.002 0 01-11.601-2.566 1 1 0 01.61-1.276z" clipRule="evenodd" />
              </svg>
              Sync Network
            </button>
          </div>
        </div>

        {isDemo && (
          <div style={{ color: '#94a3b8', fontSize: '0.85rem', marginBottom: '12px' }}>
            Live cross-peer ledger verification is disabled in read-only demo mode.
          </div>
        )}

        {verifyResult && (
          <div className={`verify-banner ${verifyResult.consortium_verified ? 'verify-ok' : 'verify-fail'}`}>
            <div className="verify-banner-header">
              <strong>
                {verifyResult.consortium_verified
                  ? 'Cross-Peer Consortium Verified'
                  : verifyResult.status === 'ORG1_ONLY' && verifyResult.local_integrity_verified && !verifyResult.truncated
                  ? 'Local Chain Only — Org 2 Not Configured'
                  : 'Verification Incomplete or Failed'} ({verifyResult.status || 'UNKNOWN'})
              </strong>
              <button className="verify-dismiss" onClick={() => setVerifyResult(null)} aria-label="Dismiss verification notice">
                ×
              </button>
            </div>
            <div className="verify-metrics">
              <span>Local Integrity: {verifyResult.local_integrity_verified ? 'Pass' : 'Fail'}</span>
              <span>Checked: {verifyResult.checked_blocks ?? 0}</span>
              {verifyResult.verified_range && (
                <span>Range: {verifyResult.verified_range.from_index ?? '—'}–{verifyResult.verified_range.to_index ?? '—'}{verifyResult.truncated ? ' (Truncated)' : ''}</span>
              )}
              <span>2-Org Signed: {verifyResult.dual_signed_blocks ?? 0}</span>
              <span>Org 1 Only: {verifyResult.org1_only_blocks ?? 0}</span>
              <span>Legacy: {verifyResult.legacy_unsigned_blocks ?? 0}</span>
              {verifyResult.cross_peer_status && (
                <span>Org 2 Cross-Check: {verifyResult.cross_peer_status} ({verifyResult.cross_peer_matched ?? 0} matched)</span>
              )}
            </div>
            {Array.isArray(verifyResult.issues) && verifyResult.issues.length > 0 && (
              <ul className="verify-issues">
                {verifyResult.issues.slice(0, 5).map((issue, idx) => (
                  <li key={idx}>{issue}</li>
                ))}
              </ul>
            )}
          </div>
        )}

        {/* Dynamic Stats Section */}
        <div className="blockchain-stats-grid">
          <div className="stat-card-blockchain">
            <div className="stat-label-blockchain">Total Committed Blocks</div>
            <div className="stat-value-blockchain">
              {loading ? '...' : stats.totalBlocks.toLocaleString()}
            </div>
          </div>
          <div className="stat-card-blockchain">
            <div className="stat-label-blockchain">Anchored Transactions</div>
            <div className="stat-value-blockchain">
              {loading ? '...' : stats.transactions.toLocaleString()}
            </div>
          </div>
          <div className="stat-card-blockchain">
            <div className="stat-label-blockchain">Ledger Health</div>
            <div className="stat-value-blockchain" style={{ color: stats.networkStatus === 'Active' ? '#22c55e' : '#f59e0b' }}>
              {loading ? '...' : stats.networkStatus}
            </div>
          </div>
        </div>

        {/* Blocks List */}
        <div className="blocks-section">
          {loading && blocks.length === 0 ? (
            <div className="loader-container">
              <div className="spinner"></div>
              <p>Fetching latest blocks from MongoDB ledger...</p>
            </div>
          ) : blocks.length === 0 ? (
            <p className="empty-state">No blocks found on the network.</p>
          ) : (
            <>
              <div style={{ color: '#94a3b8', fontSize: '0.82rem', marginBottom: '12px' }}>
                Showing latest {blocks.length} of {stats.totalBlocks.toLocaleString()} blocks
              </div>
              <div className="blocks-list">
                {pagedBlocks.map((block, idx) => (
                  <div key={block.hash || block.id || idx} className="block-card">
                    <div className="block-header">
                      <div className="block-height">Block #{block.index ?? block.id ?? idx}</div>
                      <span className={`block-status ${getStatusClass(block.status)}`}>
                        {formatStatusLabel(block.status)}
                      </span>
                    </div>

                    <div className="block-info-grid">
                      <div className="info-item">
                        <div className="info-label">Current Hash</div>
                        <code className="info-value">
                          {block.hash ? `${block.hash.substring(0, 12)}...${block.hash.slice(-8)}` : '—'}
                        </code>
                      </div>
                      <div className="info-item">
                        <div className="info-label">Previous Hash</div>
                        <code className="info-value">
                          {block.prev_hash ? `${block.prev_hash.substring(0, 12)}...` : '—'}
                        </code>
                      </div>
                      <div className="info-item">
                        <div className="info-label">Timestamp</div>
                        <div className="info-value">{formatUtcTimestamp(block.timestamp)}</div>
                      </div>
                      <div className="info-item">
                        <div className="info-label">Target Node / Validator</div>
                        <div className="info-value">
                          {block.device_id || block.validator || 'Consortium-Orderer'}
                          {(block.tx_count || 1) > 1 ? ` (${block.tx_count} alerts)` : ''}
                        </div>
                      </div>
                    </div>

                    <button
                      className="view-details-button"
                      onClick={() => setSelectedBlock(block)}
                    >
                      View Ledger Details
                    </button>
                  </div>
                ))}
              </div>
              <PaginationBar
                currentPage={safePage}
                totalItems={blocks.length}
                itemsPerPage={itemsPerPage}
                noun="blocks"
                totalInDb={stats.totalBlocks}
                dbLabel="Total in Ledger"
                onPageChange={setCurrentPage}
              />
            </>
          )}
        </div>

        {/* Detail Modal */}
        {selectedBlock && (
          <div className="modal-overlay" onClick={() => setSelectedBlock(null)}>
            <div className="modal-content" onClick={e => e.stopPropagation()}>
              <div className="modal-header">
                <h2>Block Analysis — #{selectedBlock.index ?? selectedBlock.id}</h2>
                <button className="close-btn" onClick={() => setSelectedBlock(null)}>×</button>
              </div>
              <div className="modal-body">
                <div className="detail-row">
                  <span className="detail-key">Full Hash:</span>
                  <code className="detail-val break-all">{selectedBlock.hash}</code>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Parent Hash:</span>
                  <code className="detail-val break-all">{selectedBlock.prev_hash}</code>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Payload Digest:</span>
                  <code className="detail-val break-all">{selectedBlock.merkle_root || '—'}</code>
                </div>
                {selectedBlock.device_id && (
                  <div className="detail-row">
                    <span className="detail-key">Target Device:</span>
                    <span className="detail-val" style={{ color: '#38bdf8', fontWeight: 600 }}>{selectedBlock.device_id}</span>
                  </div>
                )}
                {selectedBlock.anomaly_score !== undefined && (
                  <div className="detail-row">
                    <span className="detail-key">Anomaly Loss Score:</span>
                    <span className="detail-val" style={{ color: '#ef4444', fontWeight: 600 }}>{selectedBlock.anomaly_score}</span>
                  </div>
                )}
                <div className="detail-row">
                  <span className="detail-key">Consortium Org:</span>
                  <span className="detail-val">{selectedBlock.orgMSP || 'ManufacturerMSP'}</span>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Endorser Org:</span>
                  <span className="detail-val">{selectedBlock.endorser_org || (selectedBlock.mnt_signature ? 'MaintenanceMSP' : 'Pending / Org 1 Only')}</span>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Ledger Mode:</span>
                  <span className="detail-val">{selectedBlock.ledger_mode || 'sha256_hash_chain'}</span>
                </div>
                {selectedBlock.record_id && (
                  <div className="detail-row">
                    <span className="detail-key">Record ID:</span>
                    <code className="detail-val break-all">{selectedBlock.record_id}</code>
                  </div>
                )}
                <div className="detail-row">
                  <span className="detail-key">Org 1 Sig (Ed25519):</span>
                  <code className="detail-val break-all">
                    {selectedBlock.mfr_signature ? `${selectedBlock.mfr_signature.slice(0, 32)}...` : 'Legacy / Unsigned'}
                  </code>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Org 2 Sig (Ed25519):</span>
                  <code className="detail-val break-all">
                    {selectedBlock.mnt_signature ? `${selectedBlock.mnt_signature.slice(0, 32)}...` : 'Pending / Not Endorsed'}
                  </code>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Timestamp:</span>
                  <span className="detail-val">{formatUtcTimestamp(selectedBlock.timestamp)}</span>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Transactions:</span>
                  <span className="detail-val">{selectedBlock.transactions || selectedBlock.tx_count || 1} TX</span>
                </div>
                <div className="detail-row">
                  <span className="detail-key">Status:</span>
                  <span className={`detail-val ${getStatusClass(selectedBlock.status)}`}>
                    {selectedBlock.status}
                  </span>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    </Layout>
  );
};

export default BlockchainPage;