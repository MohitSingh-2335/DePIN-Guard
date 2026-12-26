# DePIN-Guard MaintenanceMSP Consortium Validator Node

Independent Org 2 (`MaintenanceMSP`) FastAPI validator and append-only audit ledger backing **DePIN-Guard** (deployed cleanly on Vercel Python Serverless + Neon PostgreSQL).

## Capabilities
- **Protocol:** Two-service Ed25519 + SHA-256 append-only audit log inspired by Hyperledger Fabric's endorsement flow (`ManufacturerMSP` on Render + MongoDB Atlas, `MaintenanceMSP` on Vercel + Neon PostgreSQL). Not a live Hyperledger Fabric network.
- **Cryptographic Proof:** Verifies pinned `MANUFACTURER_PUBLIC_KEY` Ed25519 proposals, enforces `record_id` consistency and duplicate detection in SQL `world_state` (`409`), counter-signs with `MAINTENANCE_PRIVATE_KEY`, serializes appends with transaction-scoped `pg_advisory_xact_lock`, and commits chained SHA-256 blocks.
- **Runtime Hardening Env Vars:**
  - `ORG2_SKIP_DDL=true`: skips all startup DDL/trigger creation and verifies Genesis `#0`, `world_state`, and enabled row triggers (`trg_prevent_ledger_update`, `trg_prevent_ledger_delete`) using read-only catalog checks. Required when running under least-privilege role `depin_org2_writer` (`SELECT, INSERT` only on `public.ledger_blocks, public.world_state`).
  - `ALLOW_PRODUCTION_RESET=false`: rejects `POST /api/reset` with HTTP `403` before opening any database connection. For break-glass maintenance resets, see [2026-12-23 PR #3 Hardening Runbook](../../docs/incidents/2026-12-23-pr3-security-and-ledger-hardening.md) and [2026-12-26 Production Ops Closure](../../docs/incidents/2026-12-26-production-ops-and-least-privilege-verification.md).
- **API Endpoints:**
  - `GET /`
  - `GET /health`
  - `GET /api/public-key`
  - `GET /api/network-status`
  - `GET /api/blocks`
  - `GET /api/verify`
  - `POST /api/endorse-and-commit`
  - `POST /api/reset`
