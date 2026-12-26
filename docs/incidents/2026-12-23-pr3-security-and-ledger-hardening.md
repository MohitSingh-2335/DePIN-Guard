# Incident and Hardening Report: PR #3 Security, Identity, and Consortium Ledger Boundaries

**Date:** 2026-12-23  
**Scope:** PR #3 (`pr3/security-ledger`) — Backend API trust boundaries, HMAC freshness/replay checks, Ed25519 consortium verification, concurrency locking, and coordinated reset controls.

## 1. Problem
A full code audit found several security and integrity gaps across Org 1 (`backend/`) and Org 2 (`deployment/org2-audit-peer/`):
1. `verify_chain()` could treat chains containing unsigned legacy blocks or missing Org 2 blocks as verified depending on block mix, and compared public keys without hex normalization.
2. `org2_peer_client.py` trusted Org 2 block hashes and ascending slices without recomputing `merkle_root`, `block_hash`, or checking `record_id`, while Org 2 `/api/verify` did not enforce a pinned `MANUFACTURER_PUBLIC_KEY`.
3. `DEPIN_API_KEY` had broad privileges on admin and user routes alongside JWT routes, `POST /report-fraud` allowed forged `reported_by` claims, and `POST /fraud-alerts/{alert_id}/resolve` did not restrict access to Admins.
4. Telemetry ingestion accepted unvalidated device IDs and `NaN` JSON payloads, relied on a `3600s` freshness window without replay tracking, trusted client-supplied display labels, and lacked concurrency locks between Org 2 commit and MongoDB insert.
5. `POST /api/data/reset` wiped MongoDB without coordinating Org 2 preflight/reset first, and Org 2 ran startup DDL with table-owner privileges on every boot.

## 2. Root Cause
Early prototype helpers grew around shared API-key fallbacks, unserialized async handlers, and best-effort ledger checks without strict negative-path tests.

## 3. Fixes Implemented
- **Fail-Closed Ledger & Cross-Peer Pinning (`backend/ledger.py`, `backend/org2_peer_client.py`, `backend/main.py`, `deployment/org2-audit-peer/app.py`):** Legacy unsigned non-genesis blocks (`mfr_signature == ""`) always return `verified=False` (`LEGACY_UNSIGNED` / `PARTIALLY_UNSIGNED`). Both peers normalize public keys, verify `record_id` (`make_record_id`), recompute `merkle_root` and `block_hash`, paginate ascending slices, and fail closed (`verified=False`) on `OFFLINE`, `NO_SHARED_BLOCKS`, `PARTIAL_SYNC`, `PARTIAL_RANGE`, or hash mismatch when Org 2 is configured.
- **Role & Route Split (`backend/routes/auth.py`, `backend/routes/fraud.py`, `backend/routes/security.py`, `backend/main.py`):** Scoped `X-API-Key` strictly to `POST /api/process_data` and `/api/process-data` (`require_ingest_or_admin`). User/dashboard/fraud routes require Bearer JWT (`require_user_jwt`), and `/api/data/reset`, `/api/data/export`, and `/api/fraud-alerts/{alert_id}/resolve` require `role == "admin"` (`require_admin_jwt`). Removed legacy `/submit-data` and `verify_token`.
- **Input Bounds, Freshness, Replay Cache & Concurrency (`backend/main.py`):** Tightened `SENSOR_PAYLOAD_MAX_AGE_SECONDS` default to `300`, restricted ingestion to `Device-000`..`Device-032`, server-derived `machine_name` and `status_short`, blocked non-finite JSON floats (`422`), added a bounded in-memory TTL replay cache (`OrderedDict`) keyed by `(device_id, timestamp, signature)`, and serialized anchoring with an asyncio lock + Org 2 `pg_advisory_xact_lock` while committing MongoDB before updating memory.

## 4. Org 2 Least-Privilege Neon SQL & Break-Glass Reset Runbook
In `deployment/org2-audit-peer/app.py`, row triggers (`trg_prevent_ledger_update`, `trg_prevent_ledger_delete` on `ledger_blocks`) block `UPDATE` and `DELETE`, **but PostgreSQL row triggers do NOT block `TRUNCATE`** (which only table owners or `TRUNCATE` grantees can run). Keep normal runtime traffic least-privileged:

```sql
-- Run once as the schema/table owner after initial table & trigger creation:
CREATE ROLE depin_org2_writer WITH LOGIN PASSWORD '<STRONG_GENERATED_PASSWORD>';
GRANT USAGE ON SCHEMA public TO depin_org2_writer;
GRANT SELECT, INSERT ON TABLE ledger_blocks, world_state TO depin_org2_writer;
REVOKE TRUNCATE, UPDATE, DELETE, REFERENCES, TRIGGER ON TABLE ledger_blocks, world_state FROM depin_org2_writer;
```

Set **`ORG2_SKIP_DDL=true`** and **`ALLOW_PRODUCTION_RESET=false`** on the deployed Org 2 service when `ORG2_DATABASE_URL` uses `depin_org2_writer`. Startup then verifies Genesis block `#0`, `world_state`, and both row triggers without executing DDL.

**Coordinated Break-Glass Reset Procedure (Maintenance Only):**
1. Temporarily point Org 2 `ORG2_DATABASE_URL` to the owner credential (since `TRUNCATE` fails under `depin_org2_writer`).
2. Temporarily set `ALLOW_PRODUCTION_RESET=true` on **both** Org 2 (Vercel) and Org 1 (Render). If Org 2 returns `reset_enabled=false`, Org 1 `POST /api/data/reset` aborts with HTTP `409` before touching MongoDB.
3. Call `POST /api/data/reset` with an **Admin Bearer JWT**.
4. Immediately revert `ALLOW_PRODUCTION_RESET=false` on both services and restore `ORG2_DATABASE_URL` to `depin_org2_writer` (`ORG2_SKIP_DDL=true`).

## 5. Known Constraints & Pending Live Checks
- **Single-Writer Replay Cache (`DG-03`):** The ingestion TTL replay cache is process-local. Render must run with `--workers 1`; multi-worker deployments would need shared Redis/MongoDB nonce storage.
- **Public Showcase Signup (`DG-07`):** `ALLOW_PUBLIC_SIGNUP=true` remains enabled for the single-facility public demo; role-gated routes restrict admin actions, while showcase disclosure updates belong to PR #5/#6.
- **Pending Live Checks After Push/Deploy:** Core operational checks (`Render` single worker, `depin_org2_writer` Neon role, `ORG2_SKIP_DDL=true`, `ALLOW_PRODUCTION_RESET=false`, and live `65/65` dual-org sync) were completed and verified on `2026-12-26` — see [2026-12-26 Production Ops Closure](2026-12-26-production-ops-and-least-privilege-verification.md). Deferred items remain `--proxy-headers` (PR #5), authenticated ordinary-user `403` probes, duplicate local `.env` cleanup, and Vercel root-directory confirmation.
