# Changelog

Notable milestones and fixes for `DePIN-Guard`. Small formatting and chore edits live only in Git history.

---

## [1.2.0] - 2026-12-08

### Added
- Implemented 2-organization Ed25519 + chained SHA-256 consortium ledger between Org 1 (`ManufacturerMSP` in [backend/ledger.py](backend/ledger.py) and [backend/fabric_manager.py](backend/fabric_manager.py)) and Org 2 (`MaintenanceMSP` Vercel FastAPI peer in [deployment/hf-fabric-space/app.py](deployment/hf-fabric-space/app.py)) with append-only Neon PostgreSQL rules and duplicate `record_id` (`409`) protection ([Consortium Ledger & Hydration Incident](docs/incidents/2026-12-08-consortium-ledger-and-hydration-fix.md)).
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
- Updated [ai-service/validate_retrained_model.py](ai-service/validate_retrained_model.py) for the 6-channel model, removed fake contact/MQTT UI cards in `LandingPage.jsx` and `SecurityPage.jsx`, and removed dead scripts (`blockchain_control.py`, `docker/`, `scripts/`).
- Added automated `pytest` suite in [tests/](tests/) and updated CI in [.github/workflows/ci.yml](.github/workflows/ci.yml).

---

## [1.0.0] - 2026-11-16

### Changed
- Consolidated AI inference and authentication into unified FastAPI backend (`backend/main.py`) backed by MongoDB Atlas M0 and Hugging Face Fabric gateway / SHA-256 hash-chain fallback.
- Upgraded LSTM Autoencoder and DeviceGCN to 6 physical sensor channels fused from `sensor_data.csv` and `plc_industrial_control_dataset (1).csv`.
