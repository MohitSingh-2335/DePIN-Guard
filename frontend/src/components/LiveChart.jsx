import { useEffect, useRef, useState, useCallback } from 'react';
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  ReferenceLine,
  CartesianGrid,
} from 'recharts';
import { authenticatedFetch, formatUtcTimestamp } from '../utils/api';
import { getStoredToken } from '../utils/sessionAuth';
import './LiveChart.css';

const MAX_POINTS = 20;
const PREVIEW_COUNT = 5;
const toFiniteOrNull = (val) => {
  if (val === null || val === undefined || val === '') return null;
  const num = Number(val);
  return Number.isFinite(num) ? num : null;
};
// Disabled by default because browser WebSocket APIs cannot send Authorization headers
// and reusable access tokens must not be passed in URL query parameters.
const WS_LIVE_ENABLED = import.meta.env.VITE_ENABLE_WS_AUTH_HEADER === 'true';

const getWsUrl = () => {
  const apiUrl = (import.meta.env.VITE_API_URL || '').trim().replace(/\/$/, '');
  if (!apiUrl) {
    if (
      typeof window !== 'undefined' &&
      window.location.hostname &&
      !window.location.hostname.includes('localhost') &&
      !window.location.hostname.includes('127.0.0.1')
    ) {
      return 'wss://depin-guard-backend-nsvs.onrender.com/ws/live';
    }
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}/ws/live`;
  }
  return apiUrl.replace(/^https/, 'wss').replace(/^http/, 'ws') + '/ws/live';
};

const CustomStreamTooltip = ({ active, payload }) => {
  if (!active || !payload || !payload.length) return null;
  const item = payload[0]?.payload;
  if (!item) return null;

  return (
    <div className="stream-tooltip">
      <div className="tooltip-header">
        <span className="tooltip-node">{item.device_id || 'Industrial Node'}</span>
        <span className={`tooltip-status ${item.is_anomaly ? 'anomaly' : 'normal'}`}>
          {item.is_anomaly ? 'CRITICAL ALERT' : 'NOMINAL'}
        </span>
      </div>
      <div className="tooltip-body">
        <div><strong>Machine:</strong> {item.machine_name || item.device_id}</div>
        <div><strong>Temperature:</strong> {item.temperature != null ? `${Number(item.temperature).toFixed(2)} °C` : '—'}</div>
        <div><strong>Vibration:</strong> {item.vibration != null ? `${Number(item.vibration).toFixed(2)} mm/s` : '—'}</div>
        <div><strong>Energy:</strong> {item.power_usage != null ? `${Number(item.power_usage).toFixed(2)} kWh` : '—'}</div>
        <div><strong>Pressure:</strong> {item.pressure != null ? `${Number(item.pressure).toFixed(1)} bar` : '—'}</div>
        {item.loss != null && (
          <div><strong>Anomaly Score:</strong> {Number(item.loss).toFixed(4)} / {Number(item.threshold ?? 0.163046).toFixed(4)}{item.confidence != null ? ` (heuristic ${Number(item.confidence).toFixed(1)}%)` : ''}</div>
        )}
        <div><strong>Timestamp:</strong> {item.time_label || 'Recorded'}</div>
      </div>
    </div>
  );
};

export default function LiveChart({ onConnect, onData, initialData = [] }) {
  const [data, setData] = useState([]);
  const [streamMode, setStreamMode] = useState(WS_LIVE_ENABLED ? 'connecting' : 'http');
  const [expanded, setExpanded] = useState(false);
  const [chartMetric, setChartMetric] = useState('temp');
  const [selectedDevice, setSelectedDevice] = useState('all');

  const wsRef = useRef(null);
  const lastPacketTimeRef = useRef(0);
  const lastSeenKeyRef = useRef('');
  const retryTimeoutRef = useRef(null);
  const pollIntervalRef = useRef(null);
  const hasSeededRef = useRef(false);
  const isComponentMounted = useRef(true);

  // Store parent callbacks in refs so WebSocket and poll effects never reconnect on parent re-renders
  const onConnectRef = useRef(onConnect);
  const onDataRef = useRef(onData);
  useEffect(() => {
    onConnectRef.current = onConnect;
    onDataRef.current = onData;
  }, [onConnect, onData]);

  const ingestTelemetry = useCallback((rawItem) => {
    if (!rawItem || typeof rawItem !== 'object') return;

    const devId = rawItem.device_id || rawItem.device || 'Node-Edge';
    const rawTs = rawItem.timestamp || '';
    const uniqueKey = String(rawItem.id || `${devId}:${rawTs}:${rawItem.temperature ?? rawItem.temp}`);
    if (uniqueKey && lastSeenKeyRef.current === uniqueKey) {
      return;
    }
    lastSeenKeyRef.current = uniqueKey;
    lastPacketTimeRef.current = Date.now();

    const timeLabel = rawTs
      ? formatUtcTimestamp(rawTs, false)
      : new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

    const normalized = {
      id: rawItem.id || uniqueKey,
      device_id: devId,
      machine_name: rawItem.machine_name || devId,
      temperature: toFiniteOrNull(rawItem.temperature) ?? toFiniteOrNull(rawItem.temp) ?? toFiniteOrNull(rawItem.value),
      vibration: toFiniteOrNull(rawItem.vibration) ?? toFiniteOrNull(rawItem.vib),
      power_usage: toFiniteOrNull(rawItem.power_usage) ?? toFiniteOrNull(rawItem.pwr),
      pressure: toFiniteOrNull(rawItem.pressure),
      current_avg: toFiniteOrNull(rawItem.current_avg),
      voltage_avg: toFiniteOrNull(rawItem.voltage_avg),
      loss: rawItem.loss,
      threshold: rawItem.threshold ?? 0.163046,
      confidence: rawItem.confidence,
      is_anomaly: Boolean(rawItem.is_anomaly || rawItem.status === 'critical' || rawItem.anomaly === 1),
      status: rawItem.status || (rawItem.is_anomaly ? 'critical' : 'normal'),
      status_short: rawItem.status_short,
      timestamp: rawTs || new Date().toISOString(),
      time_label: timeLabel,
      total_scans: rawItem.total_scans,
      anomalies: rawItem.anomalies,
    };

    setData((prev) => [...prev.slice(-(MAX_POINTS - 1)), normalized]);
    onDataRef.current?.(normalized);
  }, []);

  // Seed once with initial MongoDB history from Dashboard, merging any early polled frame
  useEffect(() => {
    if (!hasSeededRef.current && initialData && initialData.length > 0) {
      hasSeededRef.current = true;
      const seeded = [...initialData]
        .slice(0, MAX_POINTS)
        .reverse()
        .map((r, i) => ({
          id: r.id || `seed-${i}`,
          device_id: r.device || `Device-${String(i).padStart(3, '0')}`,
          machine_name: r.machine_name || r.device || 'Machine',
          temperature: toFiniteOrNull(r.temp) ?? toFiniteOrNull(r.value),
          vibration: toFiniteOrNull(r.vib),
          power_usage: toFiniteOrNull(r.pwr),
          pressure: toFiniteOrNull(r.pressure),
          current_avg: toFiniteOrNull(r.current_avg),
          voltage_avg: toFiniteOrNull(r.voltage_avg),
          loss: r.loss,
          threshold: r.threshold ?? 0.163046,
          confidence: r.confidence,
          is_anomaly: r.status === 'critical' || r.anomaly === 1,
          status: r.status || 'normal',
          status_short: r.status_short,
          timestamp: r.timestamp || '',
          time_label: r.timestamp ? formatUtcTimestamp(r.timestamp, false) : r.time || 'Synced',
        }));

      const itemKey = (item) => String(item.id || `${item.device_id}:${item.timestamp}:${item.temperature}`);
      setData((prev) => {
        const merged = [];
        const seen = new Set();
        for (const item of [...seeded, ...prev]) {
          const key = itemKey(item);
          if (!seen.has(key)) {
            seen.add(key);
            merged.push(item);
          }
        }
        const trimmed = merged.slice(-MAX_POINTS);
        if (trimmed.length > 0 && !lastSeenKeyRef.current) {
          lastSeenKeyRef.current = itemKey(trimmed[trimmed.length - 1]);
        }
        return trimmed;
      });
    }
  }, [initialData]);

  // Clear any legacy cached cross-session frame storage from older builds
  useEffect(() => {
    localStorage.removeItem('depin_recent_frames');
    sessionStorage.removeItem('depin_recent_frames');
  }, []);

  // Authenticated HTTP polling fallback (plus optional preserved header-auth WebSocket)
  useEffect(() => {
    isComponentMounted.current = true;

    const fetchLatestHistory = async () => {
      if (!getStoredToken()) {
        setData([]);
        return;
      }
      try {
        const res = await authenticatedFetch('/api/history?limit=1');
        if (!isComponentMounted.current || !res || !res.ok) return;
        const json = await res.json();
        const list = json.history || [];
        if (list.length > 0) {
          setStreamMode('http');
          ingestTelemetry({
            ...list[0],
            total_scans: json.total_scans,
            anomalies: json.total_anomalies,
          });
          onConnectRef.current?.();
        }
      } catch {
        // Keep retrying quietly
      }
    };

    const connectWs = () => {
      if (!WS_LIVE_ENABLED) return;
      try {
        if (!getStoredToken()) return;
        const url = getWsUrl();
        const ws = new WebSocket(url);

        ws.onopen = () => {
          if (!isComponentMounted.current) return;
          setStreamMode('ws');
          onConnectRef.current?.();
        };

        ws.onmessage = (event) => {
          if (!isComponentMounted.current) return;
          try {
            const parsed = JSON.parse(event.data);
            if (parsed && typeof parsed === 'object') {
              setStreamMode('ws');
              ingestTelemetry(parsed);
            }
          } catch {
            // Ignore non-JSON frames
          }
        };

        ws.onclose = () => {
          if (!isComponentMounted.current) return;
          retryTimeoutRef.current = setTimeout(connectWs, 5000);
        };

        wsRef.current = ws;
      } catch {
        // Fallback handled by pollIntervalRef
      }
    };

    if (WS_LIVE_ENABLED) {
      connectWs();
    } else {
      fetchLatestHistory();
    }

    pollIntervalRef.current = setInterval(async () => {
      const timeSinceLast = Date.now() - lastPacketTimeRef.current;
      if (timeSinceLast > 5500) {
        await fetchLatestHistory();
      }
    }, 6000);

    return () => {
      isComponentMounted.current = false;
      if (retryTimeoutRef.current) clearTimeout(retryTimeoutRef.current);
      if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
      if (wsRef.current) wsRef.current.close();
      hasSeededRef.current = false;
      setData([]);
    };
  }, [ingestTelemetry]);

  const deviceOptions = Array.from(new Set(data.map((d) => d.device_id))).sort();
  const chartData = selectedDevice === 'all'
    ? data
    : data.filter((d) => d.device_id === selectedDevice);
  const reversed = [...chartData].reverse();
  const visibleRows = expanded ? reversed : reversed.slice(0, PREVIEW_COUNT);
  const hiddenCount = reversed.length - PREVIEW_COUNT;

  const validTemps = chartData.filter((d) => d.temperature != null);
  const currentMeanTemp = validTemps.length > 0
    ? (validTemps.reduce((acc, d) => acc + d.temperature, 0) / validTemps.length).toFixed(2)
    : '—';

  const validVibs = chartData.filter((d) => d.vibration != null);
  const currentPeakVib = validVibs.length > 0
    ? Math.max(...validVibs.map((d) => d.vibration)).toFixed(2)
    : '—';

  return (
    <div className="live-scada-container">
      {/* ── Header ── */}
      <div className="scada-header">
        <div className="scada-title-group">
          <div className="scada-title">
            <span className="scada-accent-bar" />
            <h3>Replayed Simulated Telemetry Stream</h3>
          </div>
          <p className="scada-subtitle">
            Simulated 6-channel replay (joined CSV demo), single LSTM autoencoder scoring, and optional audit log
          </p>
        </div>

        <div className="scada-controls">
          <div className="stream-badge-wrapper">
            <span className={`scada-live-pill ${streamMode}`}>
              <span className="live-radar-dot" />
              {streamMode === 'ws'
                ? 'WebSocket Live (5.0s)'
                : streamMode === 'http'
                ? 'Auth Poll Sync (6.0s)'
                : 'Syncing Stream...'}
            </span>
          </div>

          <select
            aria-label="Filter stream by device"
            value={selectedDevice}
            onChange={(e) => setSelectedDevice(e.target.value)}
            style={{
              background: 'rgba(15,23,42,0.8)',
              color: '#e2e8f0',
              border: '1px solid rgba(148,163,184,0.3)',
              borderRadius: '6px',
              padding: '5px 8px',
              fontSize: '0.76rem',
            }}
          >
            <option value="all">Fleet Arrival Stream (Mixed Devices)</option>
            {deviceOptions.map((devId) => (
              <option key={devId} value={devId}>{devId} Only</option>
            ))}
          </select>

          <div className="chart-metric-selector">
            <button
              className={`metric-tab ${chartMetric === 'temp' ? 'active' : ''}`}
              onClick={() => setChartMetric('temp')}
            >
              Thermal (°C)
            </button>
            <button
              className={`metric-tab ${chartMetric === 'vib' ? 'active' : ''}`}
              onClick={() => setChartMetric('vib')}
            >
              Vibration (mm/s)
            </button>
            <button
              className={`metric-tab ${chartMetric === 'dual' ? 'active' : ''}`}
              onClick={() => setChartMetric('dual')}
            >
              Dual Channel
            </button>
          </div>
        </div>
      </div>

      {/* ── Key Telemetry Quick Ticker ── */}
      <div className="scada-metrics-strip">
        <div className="strip-item">
          <span className="strip-label">Mean Fleet Temp</span>
          <span className="strip-value cyan">{currentMeanTemp} °C</span>
          <span className="strip-note">Nominal 20.9–24.9 °C</span>
        </div>
        <div className="strip-item">
          <span className="strip-label">Peak Vibration</span>
          <span className="strip-value amber">{currentPeakVib} mm/s</span>
          <span className="strip-note">Nominal &le; 3.08 mm/s</span>
        </div>
        <div className="strip-item">
          <span className="strip-label">Replay Interval</span>
          <span className="strip-value emerald">1 / 5.0 s</span>
          <span className="strip-note">Active View (Idle-Aware)</span>
        </div>
        <div className="strip-item">
          <span className="strip-label">Recent Frame Buffer</span>
          <span className="strip-value purple">{chartData.length} / {MAX_POINTS}</span>
          <span className="strip-note">{selectedDevice === 'all' ? 'Mixed Fleet Arrival' : selectedDevice}</span>
        </div>
      </div>

      {/* ── Oscilloscope Waveform Area Chart ── */}
      <div className="scada-chart-card">
        <div className="chart-card-top">
          <span className="chart-card-label">
            {selectedDevice === 'all'
              ? `Fleet Arrival Stream — Mixed Simulated Devices (Last ${chartData.length} Packets, not one continuous machine)`
              : `${selectedDevice} Rolling Observations (Last ${chartData.length} Packets)`}
          </span>
          <div className="chart-legend-row">
            {(chartMetric === 'temp' || chartMetric === 'dual') && (
              <span className="legend-item"><span className="legend-color cyan" /> Temperature (°C)</span>
            )}
            {(chartMetric === 'vib' || chartMetric === 'dual') && (
              <span className="legend-item"><span className="legend-color amber" /> Vibration (mm/s)</span>
            )}
            <span className="legend-item"><span className="legend-color red" /> Ref Temp (25.0 °C)</span>
          </div>
        </div>

        <div className="waveform-chart-wrapper">
          {chartData.length === 0 ? (
            <div className="chart-loading-placeholder">
              <div className="loading-spinner" />
              <span>Synchronizing replayed telemetry...</span>
            </div>
          ) : (
            <ResponsiveContainer width="100%" height={220}>
              <AreaChart data={chartData} margin={{ top: 12, right: 18, left: -10, bottom: 0 }}>
                <defs>
                  <linearGradient id="tempGradient" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#38bdf8" stopOpacity={0.4} />
                    <stop offset="95%" stopColor="#38bdf8" stopOpacity={0.0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.05)" vertical={false} />
                <XAxis
                  dataKey="time_label"
                  stroke="rgba(148,163,184,0.6)"
                  tick={{ fontSize: 10, fill: '#64748b' }}
                  tickLine={false}
                  axisLine={{ stroke: 'rgba(255,255,255,0.08)' }}
                />
                <YAxis
                  yAxisId="temp"
                  stroke="rgba(148,163,184,0.6)"
                  tick={{ fontSize: 10, fill: '#64748b' }}
                  tickLine={false}
                  axisLine={{ stroke: 'rgba(255,255,255,0.08)' }}
                  domain={chartMetric === 'vib' ? [0, 5.5] : ['dataMin - 1', 'dataMax + 1']}
                />
                {chartMetric === 'dual' && (
                  <YAxis
                    yAxisId="vib"
                    orientation="right"
                    stroke="rgba(245,158,11,0.6)"
                    tick={{ fontSize: 10, fill: '#f59e0b' }}
                    tickLine={false}
                    axisLine={{ stroke: 'rgba(245,158,11,0.2)' }}
                    domain={[0, 5.5]}
                  />
                )}
                <Tooltip content={<CustomStreamTooltip />} />
                {chartMetric !== 'vib' && (
                  <ReferenceLine yAxisId="temp" y={25.0} stroke="#ef4444" strokeDasharray="4 4" strokeOpacity={0.7} />
                )}

                {(chartMetric === 'temp' || chartMetric === 'dual') && (
                  <Area
                    yAxisId="temp"
                    type="monotone"
                    dataKey="temperature"
                    stroke="#38bdf8"
                    strokeWidth={2.5}
                    fillOpacity={1}
                    fill="url(#tempGradient)"
                    isAnimationActive={false}
                  />
                )}
                {(chartMetric === 'vib' || chartMetric === 'dual') && (
                  <Line
                    yAxisId={chartMetric === 'dual' ? 'vib' : 'temp'}
                    type="monotone"
                    dataKey="vibration"
                    stroke="#f59e0b"
                    strokeWidth={2}
                    dot={false}
                    isAnimationActive={false}
                  />
                )}
              </AreaChart>
            </ResponsiveContainer>
          )}
        </div>
      </div>

      {/* ── Replayed Packet Feed Table ── */}
      <div className="scada-table-card">
        <div className="table-card-top">
          <span className="table-card-title">Recent Packet Arrival Feed</span>
          <span className="table-card-count">{chartData.length} recent recorded frames</span>
        </div>

        {chartData.length === 0 ? (
          <p className="scada-empty-text">Awaiting next telemetry cycle...</p>
        ) : (
          <>
            <div className="scada-table-wrapper">
              <table className="scada-table">
                <thead>
                  <tr>
                    <th>Timestamp</th>
                    <th>Node ID</th>
                    <th>Equipment Label</th>
                    <th>Thermal (°C)</th>
                    <th>Vibration (mm/s)</th>
                    <th>Energy (kWh)</th>
                    <th>Pressure</th>
                    <th>Model Score</th>
                    <th>Recording State</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleRows.map((row, idx) => {
                    const isAlert = row.is_anomaly || row.status === 'critical';
                    const isTempExcursion = row.temperature != null && (row.temperature > 25.0 || row.temperature < 20.5);
                    const isVibExcursion = row.vibration != null && row.vibration > 3.10;
                    return (
                      <tr key={row.id || idx} className={isAlert ? 'scada-row-alert' : 'scada-row-nominal'}>
                        <td className="time-cell">{row.time_label}</td>
                        <td className="node-cell">
                          <span className="node-id-badge">{row.device_id}</span>
                        </td>
                        <td className="machine-cell">{row.machine_name}</td>
                        <td className={`numeric-cell ${isTempExcursion ? 'val-critical' : 'val-normal'}`}>
                          {row.temperature != null ? `${Number(row.temperature).toFixed(2)} °C` : '—'}
                        </td>
                        <td className={`numeric-cell ${isVibExcursion ? 'val-critical' : 'val-normal'}`}>
                          {row.vibration != null ? `${Number(row.vibration).toFixed(2)} mm/s` : '—'}
                        </td>
                        <td className="numeric-cell">
                          {row.power_usage != null ? `${Number(row.power_usage).toFixed(2)} kWh` : '—'}
                        </td>
                        <td className="numeric-cell">
                          {row.pressure != null ? `${Number(row.pressure).toFixed(1)} bar` : '—'}
                        </td>
                        <td>
                          <span className={`ai-badge ${isAlert ? 'critical' : 'optimal'}`}>
                            {isAlert
                              ? `Anomaly (${row.loss != null ? Number(row.loss).toFixed(3) : 'flag'})`
                              : 'Within cutoff'}
                          </span>
                        </td>
                        <td className="provenance-cell">
                          <span
                            className="sha-pill"
                            title={isAlert ? 'Check Signed Audit-Log Explorer for batch anchoring and peer status' : 'Routine reading recorded outside the anomaly audit chain'}
                          >
                            {isAlert ? 'Alert Logged' : 'Recorded'}
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {hiddenCount > 0 && (
              <button
                className="scada-expand-btn"
                onClick={() => setExpanded((p) => !p)}
              >
                {expanded ? '▲ Collapse Feed' : `▼ View ${hiddenCount} More Recent Records`}
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}
