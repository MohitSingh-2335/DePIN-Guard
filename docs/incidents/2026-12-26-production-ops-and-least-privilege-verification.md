# Production Ops Closure: Render Single-Worker & Org 2 Least-Privilege Neon Rollout

**Date:** `2026-12-26`  
**Repository Baseline:** `main @ b587023fcdad8543a0c914084afa359cc9c8394a` (PR #3 merged; CI `#51351482264` green)  
**Verdict:** PR #3 core production operational closure is **COMPLETE — LIVE VERIFIED** (this is not a full application security certification, and deferred items remain open below).

## 1. Render Backend Verification (`depin-guard-backend`)
- Live URL: `https://depin-guard-backend-nsvs.onrender.com`
- Dashboard Start Command verified unchanged:
  ```bash
  cd backend && uvicorn main:app --host 0.0.0.0 --port $PORT
  ```
- Explicit `--workers` flag: absent. `WEB_CONCURRENCY`: absent. Instance count: `1` (effective Uvicorn workers: `1`).
- Matches current single-worker assumptions for process-local state, replay TTL cache (`DG-03`), and asyncio anchoring lock. Process-local state does not persist across restarts or share across multiple workers/instances.

## 2. Original Neon Database State & Least-Privilege Role Creation
- Database `neondb` contained `public.ledger_blocks` and `public.world_state`, both owned by `neondb_owner` (the only original role).
- Row triggers present on `public.ledger_blocks` (`tgenabled = 'O'`, enabled): `trg_prevent_ledger_delete` (`BEFORE DELETE`) and `trg_prevent_ledger_update` (`BEFORE UPDATE`), both calling `prevent_ledger_mutation()`. No triggers exist on `world_state`.
- Because PostgreSQL row triggers do **not** block `TRUNCATE` and owners can alter triggers, the restricted runtime role was created as `neondb_owner`:
  ```sql
  BEGIN;
  CREATE ROLE depin_org2_writer LOGIN;
  GRANT CONNECT ON DATABASE neondb TO depin_org2_writer;
  GRANT USAGE ON SCHEMA public TO depin_org2_writer;
  GRANT SELECT, INSERT ON TABLE public.ledger_blocks, public.world_state TO depin_org2_writer;
  COMMIT;
  ```
- `neondb_owner` was retained for administrative migrations and break-glass maintenance. No existing records, tables, or triggers were modified.

### Verified Effective Permissions (`public.ledger_blocks` and `public.world_state`)
| Permission | Result |
| --- | --- |
| Login | `true` |
| `SELECT` / `INSERT` | `true` / `true` |
| `UPDATE` / `DELETE` / `TRUNCATE` | `false` / `false` / `false` |
| Superuser / Create DB / Create role | `false` / `false` / `false` |
| Bypass RLS / `CREATE` in `public` | `false` / `false` |
| Additional role memberships | None |

### Password Initialization Issue & Resolution (Redacted)
- Neon Console initially returned `cannot update password for role without password` because the SQL-created role had no password yet.
- Resolved by setting a temporary password via `ALTER ROLE depin_org2_writer WITH PASSWORD '<REDACTED_TEMPORARY_PASSWORD>';`, immediately resetting it in Neon Console, and storing the final DSN (`postgresql://depin_org2_writer:<REDACTED>@<REDACTED_HOST>/neondb?sslmode=require`) privately outside the repository.

## 3. Code Compatibility & Pre-Deployment Neon Verification
- Code audit of `deployment/org2-audit-peer/app.py` confirmed that with `ORG2_SKIP_DDL=true` and `ALLOW_PRODUCTION_RESET=false`, permitted paths require only `SELECT`, `INSERT`, `pg_catalog` reads (`pg_trigger`, `pg_class`), `hashtext`, and transaction-scoped `pg_advisory_xact_lock`. No `ON CONFLICT DO UPDATE`, sequences, `INSERT ... RETURNING`, or code edits were required. Genesis `#0` must already exist (`ORG2_SKIP_DDL=true` fails fast on empty DBs), and `POST /api/reset` returns HTTP `403` before opening any DB connection.
- Read-only `neondb_owner` catalog check baseline: `can_connect: true`, `can_use_public_schema: true`, `can_advisory_lock: true`, `can_hashtext: true`, `has_genesis: true`, `total_ledger_blocks: 64`, `total_world_state_records: 63`, `rls_enabled_tables: 0`, `sequence_dependent_columns: 0`, `foreign_key_constraints: 0`, `enabled_protection_triggers: 2`.
- Actual restricted-role `psycopg2` read-only connection test output:
  ```text
  Connected role: depin_org2_writer
  Database: neondb
  Search path: "$user", public
  Accessible schemas: ['pg_catalog', 'public']
  Ledger blocks: 64
  World-state records: 63
  Triggers visible to role: [('trg_prevent_ledger_delete', 'O'), ('trg_prevent_ledger_update', 'O')]
  RLS status: [('ledger_blocks', False, False), ('world_state', False, False)]
  Identity/default columns: []
  advisory_lock_exec, hashtext_exec, has_genesis: (True, True, True)
  pg_advisory_xact_lock(hashtext(...)) call: OK
  Connection successful
  ```
- *Test gap note:* Automated `ORG2_SKIP_DDL=true` tests in `tests/test_consortium_ledger.py` currently exercise SQLite only, not PostgreSQL.

## 4. Vercel Org 2 Configuration Changes (`depin-guard-org2`)
- Live URL: `https://depin-guard-org2-mohit-singhs-projects-390800f1.vercel.app`
- Updated env vars (redeployed to Ready; no code edits):
  - `ORG2_DATABASE_URL`: private `depin_org2_writer` DSN (`sslmode=require`)
  - `ORG2_SKIP_DDL`: `true`
  - `ALLOW_PRODUCTION_RESET`: `false`
- Left unchanged: `MAINTENANCE_PRIVATE_KEY`, `MANUFACTURER_PUBLIC_KEY`, `DEPIN_API_KEY`, Render env vars, and Frontend env vars.

## 5. Post-Deployment Live Verification (Sanitized)
- **`GET /api/network-status` (Org 2):** `storage_backend: "neon_postgresql"`, `key_mode: "env_key"`, `mfr_key_pinned: true`, `reset_enabled: false`, `skip_ddl: true`, `total_committed_blocks: 64`, `latest_block_hash: "c1090b0abe4ef14e5a6861f5772d5885eca806504702871e066589038e577926"`. *(Note: `contract_spec` cites archived Go chaincode; live system is a two-service Ed25519 + SHA-256 audit log inspired by Fabric, not a live Fabric network.)*
- **`GET /health?live=true` (Org 2, `2026-12-26T07:55:23.472693+00:00`):** `status: "healthy"`, `db_queried: true`, `stats_source: "database"`, `total_blocks: 64`, matching hash.
- **`GET /api/verify` (Org 2):** `verified: true`, `status: "VERIFIED"`, `checked_blocks: 64`, `total_blocks: 64`, `truncated: false`, `verified_from_index: 0`, `verified_to_index: 63`, `issues: []`.
- **Authenticated `GET /api/blockchain/verify` (Render, `2026-12-26T08:00:55.505082+00:00`, public key omitted):**
  - `verified: true`, `local_integrity_verified: true`, `org2_configured: true`, `org2_reachable: true`, `consortium_verified: true`, `status: "VERIFIED"`, `cross_peer_status: "SYNCED"`, `truncated: false`.
  - `verified_range: { from_index: 0, to_index: 64 }`, `checked_blocks: 65`, `remote_blocks: 65`, `dual_signed_blocks: 64`, `cross_peer_matched: 64`, `org1_only_blocks: 0`, `legacy_unsigned_blocks: 0`, `issues: []`.
  - `gateway_status`: `ready: true`, `mode: "consortium_2org"`, `storage_backend: "neon_postgresql"`, `remote_blocks: 65`, `db_queried: true`, `checks.gateway: true`.
  - A new block (`#64`) appeared after deployment and passed dual-org verification (note: database server audit logs were not separately queried to inspect the session identity for block `#64`).

## 6. Safe Admin & Rollback Procedure
- Do not grant `UPDATE`, `DELETE`, `TRUNCATE`, `CREATE`, `REFERENCES`, `TRIGGER`, `BYPASSRLS`, or elevated membership to `depin_org2_writer`.
- For rollback, restore `ORG2_DATABASE_URL` to `neondb_owner` and redeploy `depin-guard-org2` while keeping `ALLOW_PRODUCTION_RESET=false`. Existing records and signatures remain untouched. For break-glass resets, follow [2026-12-23 PR #3 Hardening Runbook](2026-12-23-pr3-security-and-ledger-hardening.md#4-org-2-least-privilege-neon-sql--break-glass-reset-runbook).

## 7. Security Framing, Deferred Items & Known Limitations
- **What this proves:** Layered defense using app authorization, Ed25519 signatures, SHA-256 hash chaining, row triggers, and least-privilege runtime DB credentials (`SELECT, INSERT` only). It does **not** prove absolute immutability (the runtime role can still insert), distributed consensus, or live Hyperledger Fabric execution.
- **Deferred deployment/auth checks:** `--proxy-headers` / trustworthy client IP (`PR #5`), cleaning up the duplicate `ORG2_DATABASE_URL` entry in local `.env`, authenticated ordinary-user `403` live probes, post-migration Org 2 `/api/reset` negative probe (avoid invoking destructive reset on production without a safe test setup), and Vercel active root-directory confirmation.
- **Reliability limitations:** Process-local replay cache resets on restart and assumes 1 worker/instance; `record_id` uses `now_iso` (retries are non-idempotent); no automated reconciliation for `PARTIAL_SYNC` / `ORG1_ONLY` or partial reset failure; no automated PostgreSQL integration tests yet.
- **ML & resume limitations (unchanged):** PyTorch Geometric is not used (`DeviceGCN` is pure PyTorch over consecutive time-stream pseudo-nodes; runtime retirement planned in PR #4). LSTM holdout recall is `17.96%` / F1 `26.59%` with severe underfitting, `45.37%` gap-bridging training windows, and positional SCADA/PLC joining; a simple range rule outperforms the current LSTM diagnostically. GNN metric difference (`89.52%` vs `89.61%`) is caused by rounding (`3 / 3,465` predictions), and GNN scaler fitting overlaps `30` test rows. Redesign dataset validity and evaluation before retraining or citing ML metrics as strong field results.
