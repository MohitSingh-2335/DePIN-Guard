---
title: DePIN-Guard MaintenanceMSP Consortium Peer
colorFrom: blue
colorTo: indigo
sdk: gradio
app_file: app.py
pinned: false
---

# DePIN-Guard MaintenanceMSP Consortium Validator Node

Independent Org 2 (`MaintenanceMSP`) validator and append-only audit ledger backing **DePIN-Guard**.

## Capabilities
- **Protocol:** Execute -> Endorse -> Order -> Commit across `ManufacturerMSP` (Render + MongoDB Atlas) and `MaintenanceMSP` (Hugging Face Space + Neon PostgreSQL).
- **Cryptographic Proof:** Verifies `ManufacturerMSP` Ed25519 proposals, checks duplicate `record_id` in SQL `world_state`, signs with `MAINTENANCE_PRIVATE_KEY`, and commits chained SHA-256 blocks.
- **API Endpoints:**
  - `GET /health`
  - `GET /api/public-key`
  - `GET /api/network-status`
  - `GET /api/blocks`
  - `GET /api/verify`
  - `POST /api/endorse-and-commit`
  - `POST /api/reset`
