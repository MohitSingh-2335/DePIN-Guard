# Incident & Architecture Note: 2-Org Ed25519 Consortium Ledger and Startup Hydration Fix

- **Date:** 2026-12-08
- **Status:** Resolved & Verified Live (Render + MongoDB Atlas + Vercel Org 2 + Neon PostgreSQL)
- **Scope:** `backend/ledger.py`, `backend/fabric_manager.py`, `backend/main.py`, `backend/database.py`, `deployment/hf-fabric-space/app.py`, `frontend/src/pages/BlockchainPage.jsx`

## Problem
1. **Live Collection Count Drift & Startup Deletion:** Inspecting live MongoDB Atlas collections on Dec 6 showed `204,554` `sensor_data` rows (`12,888` anomalies) against `66,129` `fraud_alerts` and `66,130` `blockchain_blocks` (`53,241` orphaned anomaly alerts/blocks), while [backend/database.py](../../backend/database.py) masked the mismatch with `min(anomalies + 1, raw_blocks)`.
2. **Broken Peer Gateway & Single-Org Ledger:** The Hugging Face Space (`deployment/hf-fabric-space/app.py`) previously returned `HTTP 404` and later locked free-tier CPU/Docker behind PRO (`ZeroGPU` rejected CPU-only FastAPI endpoints), leaving Org 1 without an independent peer.

## Root Cause & Architecture Trade-Off
- `_hydrate_system_state()` in [backend/main.py](../../backend/main.py) previously ran `sensor_data.delete_many(...)` on anomalies whose scalar readings fell inside normal bounds (removing LSTM multivariate pattern-drift anomalies) without deleting paired alerts or blocks.
- Running full Hyperledger Fabric (`peer`, `orderer`, CouchDB, Docker-in-Docker) is unsupported on free PaaS containers. Instead of trusting a single MongoDB writer or dropping dual-organization verification, we modeled Fabric's `Execute -> Endorse -> Order -> Commit` flow using standard Ed25519 cryptography across two isolated hosts and databases (`blockchain/chaincode-go/chaincode/smartcontract.go` record schema).

## Fix & Implementation
- **Removed Destructive Startup Deletes:** Deleted the startup `delete_many` logic in `_hydrate_system_state()` and removed the `min(...)` block count clamp in [backend/database.py](../../backend/database.py).
- **Org 1 (`ManufacturerMSP` — Render + MongoDB Atlas):** [backend/ledger.py](../../backend/ledger.py) builds deterministic `record_id = sha256(device_id:timestamp)`, `merkle_root`, and Ed25519-signed anomaly proposals (`mfr_signature`), anchoring locally if Org 2 sleeps.
- **Org 2 (`MaintenanceMSP` — Vercel FastAPI + Neon PostgreSQL):** [deployment/hf-fabric-space/app.py](../../deployment/hf-fabric-space/app.py) serves stateless FastAPI endpoints (`/`, `/health`, `/api/public-key`, `/api/network-status`, `/api/endorse-and-commit`, `/api/blocks`, `/api/verify`, `/api/reset`) with Neon PostgreSQL append-only rules (`prevent_block_update`, `prevent_block_delete`) and SQLite offline fallback. It verifies Org 1's signature, rejects duplicate `record_id` keys in `world_state` (`409`), and counter-signs (`mnt_signature`).
- **Verification & UI:** Added `GET /api/blockchain/verify` (walking Genesis `#0` -> latest block and comparing hashes against Org 2) plus a **Verify Ledger Integrity** banner and signature inspection rows in [BlockchainPage.jsx](../../frontend/src/pages/BlockchainPage.jsx).

## Verification & Known Limitations
- **Before (2026-12-06 Live Audit):** `204,554` `sensor_data` rows (`12,888` anomalies) vs `66,129` `fraud_alerts` / `66,130` `blockchain_blocks` (`53,241` orphaned alerts/blocks), plus `HTTP 404` on Hugging Face `/health` and `/api/blocks`.
- **After (`pytest tests/ -v` -> `16 passed` in `10.27s`):** Startup anomaly deletion removed; 2-org ledger catches score, `prev_hash`, and Ed25519 signature tampering (`status="TAMPERED"`), duplicate `record_id` (`409`), forged Org 1 proposals (`403`), and cross-peer hash divergence (`cross_peer_status="MISMATCH"`).
- **Frontend Check (`vite build` + `eslint`):** Production bundle compiled (`770` modules) with zero ESLint errors after UI verification and pagination updates.
- **Live Verification (`2026-12-08` Post-Reset):** Render `/health` reports `ready: true, mode: "consortium_2org"` with `remote_blocks: 5`; Vercel Org 2 `/api/verify` reports `verified: true, status: "VERIFIED", storage_backend: "neon_postgresql", checked_blocks: 5` matching `/api/public/stats` (`blocks: 5`).
- **Known Limitations:** Uses Ed25519 + HTTPS across two hosts rather than Raft PBFT ordering or Fabric Go binary execution; requires one clean `/api/data/reset` when rotating Org 1/Org 2 signing keys.
