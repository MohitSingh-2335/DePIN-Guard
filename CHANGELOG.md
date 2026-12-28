# Changelog

Notable milestones and fixes for `DePIN-Guard`. Small formatting and chore edits live only in Git history.

---

## PR #6 · Documentation and CI · Unreleased

Prepared on 28 December 2026 from `394a78d`. This entry covers the documentation candidate before merge.

- Reworked the [README](README.md) around a simulated pump alert and the limits of its audit evidence. Updated the [architecture and source map](docs/architecture.md), [data card](docs/data-card.md), [model evaluation](docs/reports/ai_evaluation.md) and [peer guide](deployment/org2-audit-peer/README.md). Appended a correction to the [22 December incident](docs/incidents/2026-12-22-audit-hardening-and-honesty-fixes.md) about the PLC clock.
- Added [native reproduction](docs/reproduction.md), [hosted deployment](docs/deployment.md) and [ten local captures](docs/screenshots/current/README.md) from `e5bf371`. The walkthrough used RAM. Durable local MongoDB, restart recovery and Docker startup remain unverified. The screenshots demonstrate local ledger integrity only.
- Linked the [separately published research](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/README.md) at `95510c1`. The corrected synthetic comparison remains outside the application. The proposed relational GNN has no implementation.
- Added the three existing Node suites after `npm ci` in [GitHub Actions](.github/workflows/ci.yml). Local checks passed 58 Python tests with AI dependencies and 20 Node scenarios, plus compilation, lint and build. The backend-only environment can skip scaler parity. Hosted verification belongs to the PR run.

Application source, dependencies, model and data artifacts and historical media are unchanged. Existing dependency advisories and UI issues, including misleading dashboard badges in volatile mode, remain open.

---

**Merge update · 28 December 2026.** [PR #6](https://github.com/MohitSingh-2335/DePIN-Guard/pull/6) merged into `main` at [88cf38a](https://github.com/MohitSingh-2335/DePIN-Guard/commit/88cf38a7b28f014cc9da2b5ae501cc37afacd6e0). The [main CI run](https://github.com/MohitSingh-2335/DePIN-Guard/actions/runs/52311603161) passed. Python recorded 57 passes and one optional scaler-parity skip. All 20 Node scenarios passed (5 session isolation, 5 request races, 10 two-tab isolation), along with compilation, frontend build and lint.

## PR #5 · Application correctness · 2026-12-28

Merged [PR #5](https://github.com/MohitSingh-2335/DePIN-Guard/pull/5) at [`394a78d`](https://github.com/MohitSingh-2335/DePIN-Guard/commit/394a78d83df69a022fa07811dd98ff7967e97e61) from `a1c33da`.

- Bound access tokens, identity, profile and preferences to one tab session. Guarded against delayed responses and stale sign-outs. Restricted public signup by default, enforced account revocation and rejected malformed token versions.
- Switched browser monitoring to authenticated HTTP polling, restricted diagnostics to development and redacted public health errors. Distinguished missing readings and scores from valid zeroes, and preview cards from persisted data.
- Aligned alert totals with sensor anomalies. Distinguished pending batches, partial writes and local signatures from live cross-peer verification. Peer and local writes can still diverge.
- Added permanent Node regression suites. Local verification passed 58 Python tests and 20 Node scenarios. Independent Chrome acceptance covered two signed-in tabs. The [merge CI run](https://github.com/MohitSingh-2335/DePIN-Guard/actions/runs/52234032514) passed. PR #6 adds the Node suites to CI.

---

## [1.4.2] - 2026-12-26

### Changed
- Merged PR #4 (`b07da7f`, CI `#51938788089` passing with `41` pytest tests): retired runtime `DeviceGCN` loading and `BackgroundScheduler` (`DG-19`, dropped unused `APScheduler`), reporting `active_models_count: 1` while preserving all offline `ai-service/` GNN files/checkpoint/tests and adding an `OFFLINE RESEARCH ONLY` DeviceGCN section to `AIAnalysisPage.jsx` plus reproducible demo commands and future roadmap in [`docs/reports/ai_evaluation.md`](docs/reports/ai_evaluation.md).
- Loaded `lstm_autoencoder.pth` with `weights_only=True`, corrected `kW` -> `kWh` alert copy (`backend/ai_engine.py`), fixed `docker-compose.yml` double-path `BACKEND_URL` + `iot/data_ingestor.py` URL normalization/3-decimal `current_avg`/`CONTINUOUS_LOOP=false`/bounded backoff, made `run.py` fail fast on timeout or child exit, removed dead `/api/api/*` aliases (`404` verified live), and expanded CI `py_compile` to 16 files.
- Raised Atlas SRV timeouts to `10000ms`, kept `/api/health` lightweight (`200`), switched `/health` to cached Org 2 status with `cache_age_seconds` (zero live Neon pings), added `/ready` (`200` / `503` readiness verified live with `app_env: "production"` and `mongodb_connected: true`), failed closed (`503`) on write/reset paths when production MongoDB is unavailable, and verified live post-merge `/api/ai-analysis` (`active_models_count: 1`, zero `gnn_*` fields) plus `/api/blockchain/verify` (`68/68` `VERIFIED`, `67` dual-signed, `SYNCED`, `cache_age_seconds: 0`, `issues: []`).

---

## [1.4.1] - 2026-12-26

### Security
- Merged PR #3 (`b587023`, CI `#51351482264` passing with `39` pytest tests): fail-closed `verify_chain()` on unsigned legacy blocks, key hex normalization, `record_id` validation and Org 2 `MANUFACTURER_PUBLIC_KEY` pinning, cross-peer hash/merkle recomputation with ascending pagination, `pg_advisory_xact_lock` + asyncio anchor lock, MongoDB-before-RAM commit order, strict `X-API-Key` ingestion-only scoping with Admin-JWT-only reset/export/resolve, `300s` HMAC freshness window + bounded process-local replay cache, `Device-000`..`Device-032` allowlist, server-derived display metadata, non-finite JSON `422` handling, `ORG2_SKIP_DDL` checks, and default-deny coordinated resets ([PR #3 Hardening Report](docs/incidents/2026-12-23-pr3-security-and-ledger-hardening.md)).
- Completed PR #3 core production ops closure ([2026-12-26 Production Ops Closure](docs/incidents/2026-12-26-production-ops-and-least-privilege-verification.md)): confirmed Render single-worker Start Command (`uvicorn main:app --host 0.0.0.0 --port $PORT`, no `WEB_CONCURRENCY`, `1` instance), switched Vercel Org 2 (`depin-guard-org2`) to least-privilege Neon role `depin_org2_writer` (`SELECT, INSERT` only; `UPDATE`/`DELETE`/`TRUNCATE`/`CREATE` false) with `ORG2_SKIP_DDL=true` and `ALLOW_PRODUCTION_RESET=false`, and verified live `65/65` dual-org sync (`64` dual-signed blocks, `0` issues) including a newly committed post-migration block (`#64`).

---

## [1.4.0] - 2026-12-22

### Security
- Full write-up: [2026-12-22 Audit Hardening & Honesty Fixes](docs/incidents/2026-12-22-audit-hardening-and-honesty-fixes.md).
- Enforced `admin` role on `/api/data/reset` and `/api/data/export`, restricted JWT auth to `type="access"` tokens across HTTP and `/ws/live`, added `10/min` auth rate limits, and removed bare ancestor `load_dotenv()` lookups (`backend/routes/auth.py`, `backend/routes/stream.py`, `iot/data_ingestor.py`).
- Required explicit Ed25519/API keys outside `APP_ENV=dev` (`backend/ledger.py`, `backend/main.py`, `deployment/org2-audit-peer/app.py`), tightened CORS to explicit origins (dropping wildcard `*.vercel.app`/`*.onrender.com`), and enforced canonical full-payload HMAC-SHA256 verification on both API and internal feeder paths.
- Replaced Org 2 PostgreSQL no-op `RULE` statements with `BEFORE UPDATE OR DELETE` triggers blocking mutations, added unique MongoDB index on `blockchain_blocks.index` with duplicate-key handling, and verified payload digests (`merkle_root`) on both peers.

### Fixed
- Failed loudly in `backend/ai_engine.py` on missing/invalid model, scaler, or threshold files, exported `scaler_params.json` from `ai-service/train_lstm.py`, aligned serving out-of-bounds penalty formula to `train_lstm.py` (`bound_dev * threshold * 2.0`), and added majority-baseline (`78.55%`) comparison to `ai-service/evaluate_models.py`.
- Removed fake sensor fallbacks, hardcoded uptime/STRIDE/Fabric claims, broken `/terms` link, dead pagination code, and unconnected settings toggles across React pages; added `offset` window pagination to `/api/history` and enabled baseline ESLint rules (`frontend/eslint.config.js`).
- Renamed unclear paths to match what they do: `deployment/hf-fabric-space/` -> `deployment/org2-audit-peer/`, `backend/fabric_manager.py` -> `backend/org2_peer_client.py`, `data/plc_industrial_control_dataset (1).csv` -> `data/plc_industrial_control_dataset.csv`, `ai-service/validate_retrained_model.py` -> `ai-service/evaluate_models.py`, and `ai-service/train.py` -> `ai-service/train_lstm.py`.
- Added `COPY iot/ ./iot/` in `backend/Dockerfile`, cleaned unused dependencies (`pandas` from `iot/requirements.txt`, `torch-geometric`/`flask`/CUDA pin from `ai-service/requirements.txt`), switched HTTP audit logging to stdout `logging`, removed deprecated Pydantic v1 `Config` blocks, deleted unused Hugging Face sync workflow, and added [`docs/data-card.md`](docs/data-card.md) plus corrected model param counts in [`docs/reports/ai_evaluation.md`](docs/reports/ai_evaluation.md).

---

## [1.3.0] - 2026-12-17

### Changed
- Made Org 2 `GET /health` in [deployment/org2-audit-peer/app.py](deployment/org2-audit-peer/app.py) skip SQL queries by default (`db_queried: false`, `GET /health?live=true` for live checks) and raised `ConsortiumClient` status cache TTL in [backend/org2_peer_client.py](backend/org2_peer_client.py) to `300s` so health pings never wake Neon PostgreSQL ([Neon Compute & Batch Anchoring Incident](docs/incidents/2026-12-17-neon-compute-and-batch-anchoring.md)).
- Added idle-aware feeder scheduling (`5s` active / `3600s` idle, waking on dashboard/WebSocket activity) and 30-minute consortium batch anchoring (`LEDGER_ANCHOR_COOLDOWN_SECONDS=1800`) across [backend/main.py](backend/main.py), [backend/ledger.py](backend/ledger.py), [backend/database.py](backend/database.py), [backend/routes/stream.py](backend/routes/stream.py), and [BlockchainPage.jsx](frontend/src/pages/BlockchainPage.jsx) so all pending alerts are hashed together (`make_batch_digest`) and counted in `Anchored Transactions` while Org 2 Neon sleeps between commits (`17` tests in [tests/test_consortium_ledger.py](tests/test_consortium_ledger.py)).

---

## [1.2.0] - 2026-12-08

### Added
- Implemented 2-organization Ed25519 + chained SHA-256 consortium ledger between Org 1 (`ManufacturerMSP` in [backend/ledger.py](backend/ledger.py) and [backend/org2_peer_client.py](backend/org2_peer_client.py)) and Org 2 (`MaintenanceMSP` Vercel FastAPI peer in [deployment/org2-audit-peer/app.py](deployment/org2-audit-peer/app.py)) with append-only Neon PostgreSQL rules and duplicate `record_id` (`409`) protection ([Consortium Ledger & Hydration Incident](docs/incidents/2026-12-08-consortium-ledger-and-hydration-fix.md)).
- Added full hash-chain and cross-peer verification endpoint (`GET /api/blockchain/verify`), integrated **Verify Ledger Integrity** banner, Ed25519 signature fields, and shared `PaginationBar` across [BlockchainPage.jsx](frontend/src/pages/BlockchainPage.jsx), [FraudReport.jsx](frontend/src/pages/FraudReport.jsx), [AIAnalysisPage.jsx](frontend/src/pages/AIAnalysisPage.jsx), and [HistoryPage.jsx](frontend/src/pages/HistoryPage.jsx), plus 4 automated tamper/cross-peer tests in [tests/test_consortium_ledger.py](tests/test_consortium_ledger.py).

### Fixed
- Removed startup `delete_many` purge in [backend/main.py](backend/main.py) (`_hydrate_system_state`) that deleted normal-range pattern-drift anomalies from `sensor_data`, and removed the artificial `min(...)` block count clamp in [backend/database.py](backend/database.py).

---

## [1.1.0] - 2026-12-04

### Security
- Removed hardcoded `DEPIN_API_KEY` fallback and `X-API-Key` header from [frontend/src/utils/api.js](frontend/src/utils/api.js) and build configs; dashboard clients authenticate via JWT Bearer tokens while edge ingestion keeps `DEPIN_API_KEY` + HMAC-SHA256 ([Security & Threshold Incident](docs/incidents/2026-12-04-security-and-threshold-alignment.md)).
- Replaced placeholder credentials in [.env.example](.env.example) and deleted stale `backend/.env.example`.

### Fixed
- Unified anomaly threshold (`0.163046`) and held-out model metrics across [backend/ai_engine.py](backend/ai_engine.py), [backend/main.py](backend/main.py), [backend/routes/fraud.py](backend/routes/fraud.py), and React pages.
- Fixed `TypeError` in `run_gnn_analysis()` (`np.ndarray` -> `torch.Tensor`), replaced hardcoded `99.9` uptime with measured HTTP request health in [backend/database.py](backend/database.py), and wired real SlowAPI + timestamp replay verification into [backend/routes/security.py](backend/routes/security.py).
- Updated [ai-service/evaluate_models.py](ai-service/evaluate_models.py) for the 6-channel model, removed fake contact/MQTT UI cards in `LandingPage.jsx` and `SecurityPage.jsx`, and removed dead scripts (`blockchain_control.py`, `docker/`, `scripts/`).
- Added automated `pytest` suite in [tests/](tests/) and updated CI in [.github/workflows/ci.yml](.github/workflows/ci.yml).

---

## [1.0.0] - 2026-11-16

### Changed
- Consolidated AI inference and authentication into unified FastAPI backend (`backend/main.py`) backed by MongoDB Atlas M0 and Hugging Face Fabric gateway / SHA-256 hash-chain fallback.
- Upgraded LSTM Autoencoder and DeviceGCN to 6 physical sensor channels fused from `sensor_data.csv` and `plc_industrial_control_dataset (1).csv`.
