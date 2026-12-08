# Incident Note: Security Key Exposure & Threshold Drift Alignment (`2026-12-04`)

## Problem
Code review uncovered three production discrepancies in `DePIN-Guard`:
1. `frontend/src/utils/api.js` hardcoded the live `DEPIN_API_KEY` as a fallback for `VITE_API_KEY`, exposing privileged `X-API-Key` access in public JavaScript bundles.
2. Backend fallbacks and frontend UI components hardcoded an outdated `0.205` threshold and old `82.4% / 87.65%` accuracy figures instead of the trained `0.163046` model threshold and `metrics.json` numbers.
3. Three broken or misleading runtime paths existed: `run_gnn_analysis()` passed a NumPy array into PyTorch `nn.Linear`, `backend/routes/security.py` returned a static HTTP `429` without probing SlowAPI, and `ai-service/validate_retrained_model.py` still expected 4 features instead of 6.

## Root Cause
- Legacy pre-consolidation constants (`0.205` threshold, `VITE_API_KEY`, `82.4%` metrics, 4-channel validator) remained after migrating to the 6-channel model and JWT Bearer auth (`verify_auth_or_api_key` in `backend/main.py`).
- `AnomalyDetector.get_node_features()` returned `np.ndarray`, while `DeviceGCN.forward()` required `torch.Tensor`.

## Fix & Result (Before vs After)

| Item | Before | After |
|---|---|---|
| Browser Auth (`frontend/src/utils/api.js`) | Sent hardcoded live `DEPIN_API_KEY` fallback | Uses JWT `Authorization: Bearer` only (`DEPIN_API_KEY` kept strictly backend/ingestor-side) |
| Anomaly Threshold Sync | Mixed `0.205`, `0.155716`, and `0.163046` | Unified on `0.163046` (`ai-service/threshold.txt`) across backend and UI |
| GNN Scheduler (`run_gnn_analysis`) | `TypeError` passing `np.ndarray` to `nn.Linear` | Converts to `torch.tensor(..., dtype=torch.float32)` and records `gnn_flagged_nodes` |
| Flood Defense Test (`routes/security.py`) | Checked `if HAS_SLOWAPI` and hardcoded `429` | Probes real `limiter.limiter` 60/min bucket + 48h replay check |
| Uptime Counter (`backend/database.py`) | Hardcoded `99.9` | Computed live from measured HTTP request success ratio (`get_measured_uptime()`) |
| Validation & Unit Tests | Broken 4-ch script; `0` tests in `tests/` | Updated 6-ch validator passes; added `pytest` suite (`12` tests passing) |

## Verification & Known Limitations
- Verified with `pytest tests/ -v`, `python ai-service/validate_retrained_model.py`, `npm run build`, and `npm run lint`.
- **Action Required After Push:** Rotate `DEPIN_API_KEY` on Render and remove `VITE_API_KEY` from Vercel build settings to invalidate the previously exposed key.
