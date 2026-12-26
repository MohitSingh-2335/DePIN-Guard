# DePIN-Guard Architecture & Code Map

This document explains how the current system works, which pieces are live versus offline experiments, and where each responsibility lives in the repository.

## 1. Runtime vs Offline Components

| Component | Status | Role | Key Path |
|---|---|---|---|
| **React + Vite Dashboard** | Live (Vercel) | Operator UI for telemetry, alerts, history pagination, audit-log verification, and settings | `frontend/` |
| **FastAPI Backend (Org 1)** | Live (Render free tier) | Auth, RBAC, telemetry ingestion, LSTM scoring, WebSocket streaming, Org 1 audit-log writer | `backend/main.py` |
| **6-Channel LSTM Autoencoder** | Live (CPU, `20,160` params) | Scores 30-step sliding windows against threshold `0.163046`; uses exported `MinMaxScaler` JSON (no runtime `scikit-learn`) | `backend/ai_engine.py`, `ai-service/scaler_params.json` |
| **MongoDB Atlas M0** | Live | Stores `sensor_data`, `fraud_alerts`, `blockchain_blocks` (unique index on `index`), and `users` | `backend/database.py` |
| **Org 2 Peer Service** | Live (Vercel + Neon PostgreSQL) | Independent Ed25519 endorser and append-only PostgreSQL audit-log peer | `deployment/org2-audit-peer/app.py` |
| **Standalone IoT Streamer** | Optional CLI | Replays CSV datasets with HMAC-SHA256 signing against backend API | `iot/data_ingestor.py` |
| **DeviceGCN (`146` params)** | Offline experiment only (retired from backend runtime in PR #4) | Pure-PyTorch 2-layer GCN on 33-row snapshots (does not use `torch-geometric`); preserved in `ai-service/` for offline demo & future validated redesign ([AI Evaluation](reports/ai_evaluation.md)) | `ai-service/gnn_model.py`, `ai-service/train_gnn.py` |
| **Hyperledger Fabric Go Chaincode** | Reference only (not deployed) | Historical capstone smart contract and network YAML configs; not executed on free-tier hosting | `blockchain/` |

## 2. Data & Request Flows

1. **Telemetry Ingestion (Manual & Autonomous Feeder):**
   - Both `POST /api/process_data` and the internal `autonomous_feeder_loop()` pass through `_verify_sensor_payload()` in `backend/main.py`.
   - Canonical JSON HMAC-SHA256 covers all 6 channels (`temperature`, `vibration`, `power_usage`, `pressure`, `current_avg`, `voltage_avg`), `device_id`, and `timestamp`, plus freshness window check.
   - `iot/data_ingestor.py` uses the exact same canonical format.
2. **Scoring & Persistence:**
   - `AnomalyDetector.predict()` (`backend/ai_engine.py`) loads `lstm_autoencoder.pth`, `scaler_params.json`, and `threshold.txt` at startup and raises `FileNotFoundError` / `ValueError` if missing or malformed.
   - Out-of-bounds penalty matches `ai-service/train_lstm.py` and `ai-service/evaluate_models.py`: `step_mse + (bound_dev * threshold * 2.0)`.
   - Readings and anomaly records persist to MongoDB `sensor_data` and `fraud_alerts`. HTTP request logs go to stdout via Python `logging`.
   - `GET /api/history` and `GET /api/history/all` support `limit` and `offset` pagination (capped at `250` per request).
3. **Authentication & Authorization:**
   - Self-signup (`POST /api/signup`, `10/min`) always assigns `role: "user"` (ignores client-supplied roles).
   - Login (`POST /api/login`, `10/min`) returns `access` (60 min) and `refresh` (24 h) `HS256` JWTs.
   - Protected HTTP routes and WebSocket `/ws/live?token=...` require `type == "access"`; refresh tokens are rejected (`401`).
   - Destructive/export/resolution endpoints (`POST /api/data/reset`, `GET /api/data/export`, `POST /api/fraud-alerts/{alert_id}/resolve`) require an **Admin JWT only** (`role == "admin"`). `X-API-Key` (`DEPIN_API_KEY`) is scoped strictly to edge telemetry ingestion (`POST /api/process_data`, `POST /api/process-data`). `POST /api/data/reset` also defaults to deny (`403`) unless `ALLOW_PRODUCTION_RESET=true` on both peers.
   - Browser security: explicit `CORS_ALLOWED_ORIGINS` allowlist (`CORS_ALLOWED_ORIGIN_REGEX` blank by default; wildcard `*.vercel.app` / `*.onrender.com` removed).
   - Rate limits run via `slowapi` in-process memory (`60/min` ingest, `10/min` auth/admin).
4. **Two-Service Signed Audit Log (Org 1 + Org 2):**
   - This is **not** Hyperledger Fabric or a Merkle tree — it is a two-service Ed25519 + SHA-256 append-only hash-chain audit log.
   - When anomalies anchor (immediate on `/api/process_data`; batched every `1800s` cooldown on the background feeder), Org 1 (`backend/ledger.py`) computes `record_id`, `batch_hashes` digest (`make_batch_digest`), canonical payload digest (`merkle_root` field kept for backward compatibility), and Ed25519 `mfr_signature`.
   - Org 1 calls Org 2 via `backend/org2_peer_client.py`. Org 2 (`deployment/org2-audit-peer/app.py`) verifies the pinned `MANUFACTURER_PUBLIC_KEY`, checks duplicate `record_id` (`409`), counter-signs (`mnt_signature`), and writes to Neon PostgreSQL (`ledger_blocks` + `world_state`).
   - PostgreSQL `BEFORE UPDATE OR DELETE` triggers raise an exception to block row edits/deletes. Because row triggers do **not** block `TRUNCATE`, production Org 2 runs under least-privilege role `depin_org2_writer` (`SELECT, INSERT` only; `TRUNCATE: false`) with `ORG2_SKIP_DDL=true` and `ALLOW_PRODUCTION_RESET=false`. `POST /api/reset` rejects requests with HTTP `403` before connecting when `ALLOW_PRODUCTION_RESET=false` (and requires owner credentials temporarily for break-glass resets). See [2026-12-26 Production Ops Closure](incidents/2026-12-26-production-ops-and-least-privilege-verification.md).
   - If Org 2 is unreachable, Org 1 stores an Org 1 signed block (`pending_org2_endorsement`) so degraded state stays explicit.
   - Both services recompute hash continuity, payload digests, and Ed25519 signatures on `/api/blockchain/verify` and `/api/verify`.
   - Outside `APP_ENV=dev`, missing `MANUFACTURER_PRIVATE_KEY`, `MAINTENANCE_PRIVATE_KEY`, `MANUFACTURER_PUBLIC_KEY`, `MAINTENANCE_PUBLIC_KEY`, or `DEPIN_API_KEY` fail closed.

## 3. Repository Code Map

- `ai-service/` — Offline training (`train_lstm.py`, `train_gnn.py`), evaluation (`evaluate_models.py`), `requirements.txt` (CPU PyTorch + training extras), and saved artifacts (`lstm_autoencoder.pth`, `gnn_model.pth`, `scaler.save`, `scaler_params.json`, `threshold.txt`, `metrics.json`).
- `backend/` — FastAPI server (`main.py`), `ai_engine.py`, `database.py`, `ledger.py`, `org2_peer_client.py`, `Dockerfile`, `requirements.txt`, and routes (`auth.py`, `fraud.py`, `security.py`, `stream.py`).
- `deployment/org2-audit-peer/` — Vercel Python FastAPI peer (`app.py`, `requirements.txt`, `vercel.json`, `README.md`).
- `frontend/` — React 18 + Vite app, `eslint.config.js`, pages (`LandingPage`, `LoginPage`, `SignupPage`, `DashboardPage`, `AIAnalysisPage`, `BlockchainPage`, `FraudReport`, `HistoryPage`, `SecurityPage`, `SettingsPage`), and shared components (`LiveChart`, `IoTAlertCard`, `PaginationBar`, `Layout`, `Footer`).
- `iot/` — `data_ingestor.py`, `Dockerfile`, `requirements.txt`.
- `data/` — `sensor_data.csv` and `plc_industrial_control_dataset.csv` (see [`docs/data-card.md`](data-card.md)).
- `blockchain/` — Reference-only Hyperledger Fabric Go chaincode and YAML files (not deployed).
- `tests/` — Offline pytest suite (`conftest.py`, `test_ai_engine.py`, `test_api_security.py`, `test_consortium_ledger.py`, `test_data_ingestor.py`).
- `docs/` — `architecture.md`, `data-card.md`, `reports/ai_evaluation.md`, incident notes (`docs/incidents/`), and UI screenshots (`docs/screenshots/`).

## 4. Deployment Topology & Rollout Checklist (Staged, Free Tier)

Required environment-variable **names** (never commit or paste values):
- **Render (Org 1 backend):** `MONGODB_URI`, `JWT_SECRET_KEY`, `DEPIN_API_KEY`, `MANUFACTURER_PRIVATE_KEY`, `MAINTENANCE_PUBLIC_KEY`, `FABRIC_GATEWAY_URL`, `CORS_ALLOWED_ORIGINS` (clear any wildcard `CORS_ALLOWED_ORIGIN_REGEX`), `APP_ENV` (leave unset or `production`).
- **Vercel (`depin-guard-org2`, Root Directory `deployment/org2-audit-peer`):** `ORG2_DATABASE_URL` (`depin_org2_writer` role with `SELECT, INSERT` only in production), `ORG2_SKIP_DDL=true`, `ALLOW_PRODUCTION_RESET=false`, `MAINTENANCE_PRIVATE_KEY`, `MANUFACTURER_PUBLIC_KEY`, `DEPIN_API_KEY`, `APP_ENV` (leave unset or `production`).
- **Vercel (Frontend):** `VITE_API_URL`, `VITE_AUTH_URL` (never put `DEPIN_API_KEY` in frontend env vars).

Safe rollout order (do not treat free-tier deploys as zero-downtime):
1. Record current deployment IDs, domains, Root Directories, and env-var names.
2. Check MongoDB Atlas `blockchain_blocks` has no duplicate `index` values before unique index creation runs.
3. Provision least-privilege runtime role (`depin_org2_writer` with `SELECT, INSERT` only), verify RLS disabled, triggers enabled (`trg_prevent_ledger_update`, `trg_prevent_ledger_delete`), and Genesis `#0` present (verified live on `2026-12-26`).
4. Update `depin-guard-org2` Vercel Root Directory from `deployment/hf-fabric-space` to `deployment/org2-audit-peer` and preview-deploy.
5. Deploy Org 2, verify `/health`, `/api/verify`, and invalid-signature rejection (`403`).
6. Deploy Render backend, verify CORS, `/api/health`, `/api/blockchain/verify`, and env checks.
7. Deploy frontend last and run live negative tests (non-admin `403` on reset/export, refresh token `401`, unauthenticated WS rejected, tampered payload `403`).
