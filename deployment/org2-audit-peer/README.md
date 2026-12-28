# Org 2 audit peer

This FastAPI service represents MaintenanceMSP in DePIN-Guard's two-service signed log. It receives an Org 1 proposal, verifies the manufacturer signature, appends its own block and returns an endorsement. It stores digests and proposal metadata. It never reads raw sensor CSVs or runs inference. The MSP and channel names reflect the project's history. The peer runs custom Python and SQL, without a Hyperledger Fabric network.

[Application deployment](../../docs/deployment.md) · [Ledger flow and failure states](../../docs/architecture.md#persistence-and-ledger-eligibility) · [Peer source](app.py)

## Service configuration

Use `deployment/org2-audit-peer` as the Vercel Python project root. [vercel.json](vercel.json) installs [requirements.txt](requirements.txt) with `pip install -r requirements.txt`. The ASGI entry point is `app:app`. Supply variables to the peer process separately. This module does not load the application root's dotenv file.

| Setting | Responsibility |
|---|---|
| `APP_ENV=production` | Require an explicit maintenance signing identity. Development can derive a predictable test identity. |
| `MAINTENANCE_PRIVATE_KEY` | Org 2's 32-byte Ed25519 seed as 64 hex characters. Keep it only here. Supply the matching public key to Org 1 as `MAINTENANCE_PUBLIC_KEY`. |
| `MANUFACTURER_PUBLIC_KEY` | Pin the raw Ed25519 public key for Org 1 in hex. Obtain it through the trusted configuration channel. Missing pin outside development returns 503 on endorsement and verification. |
| `ORG2_DATABASE_URL` | Neon PostgreSQL connection for the restricted runtime writer. Confirm the driver and reported backend before accepting writes. |
| `ORG2_SKIP_DDL=true` | Use the pre-provisioned schema. Keep schema management separate from runtime credentials. |
| `ALLOW_PRODUCTION_RESET=false` | Deny reset before opening a database connection. `DEPIN_API_KEY` is the shared server-side credential checked by the exceptional reset path when enabled. It does not authorize an endorsement. |

`_use_postgres` requires both the URL and the `psycopg2` import. If either is absent the service selects `sqlite_fallback` at `ORG2_SQLITE_PATH` or a temporary file. A failing PostgreSQL connection does not switch a configured driver to SQLite. SQLite is suitable only for isolated development. Serverless instances cannot rely on one shared durable file.

## Schema and append guarantees

1. Provision `public.ledger_blocks` with primary key `block_index`, unique `block_hash`, Genesis at index 0 and the remaining columns in `init_db`. Provision `public.world_state` keyed by `record_id`. This second insert records the device, score, digest and block reference and prevents duplicate record IDs.
2. Confirm that `trg_prevent_ledger_update` and `trg_prevent_ledger_delete` are enabled on `ledger_blocks` and invoke the rejecting trigger function. These are row triggers. They do not block `TRUNCATE`.
3. Use the non-owner `depin_org2_writer` with schema access and only `SELECT` and `INSERT` on both tables. Verify effective grants including inherited privileges, no `TRUNCATE`, and the expected row-level security configuration (disabled in the documented deployment). Keep owner credentials out of the service.
4. With DDL skipped, `_ensure_db` calls `init_db` on first database use per process. It checks Genesis presence, reads `world_state` and queries PostgreSQL for both trigger **names**. It does not check enabled state, function bodies or effective grants. The lightweight health route can succeed before these checks run.

`endorse_and_commit` checks nonempty fields, the manufacturer's pin and signature, and the record ID derived from device and timestamp. Within one PostgreSQL transaction, `pg_advisory_xact_lock` serializes participating writers. The peer checks `world_state`, reads the last index and hash, signs the proposal with the next index and previous hash, computes a SHA-256 block hash and inserts both rows.

The remote transaction can commit before Org 1 validates the response or saves its own copy. Preserve both ledgers on timeout or disagreement. A duplicate response cannot establish whether the original operation succeeded locally. Authorization, key custody and database privileges remain part of the trust model.

## Routes and checks

| Route | Meaning |
|---|---|
| GET `/` and `/api/public-key` | Service description and public identity. Compare keys against trusted pins. |
| GET `/health` | Lightweight process check using a cached summary if available. `db_queried=false` is expected. |
| GET `/health?live=true` and `/api/network-status` | Query the database. Confirm `neon_postgresql`, expected block count, key mode, pin presence, DDL skip and disabled reset across these responses. |
| GET `/api/blocks` | Public block metadata, 50 newest by default. Supports `order=asc`, inclusive `min_index` and `limit` up to 5,000. |
| GET `/api/verify` | Recheck the peer's chain, digests and signatures. Without a limit it pages through the full ledger. An explicit limit accepts 1–50,000. A truncated check cannot pass. Inspect checked range, totals and issues. Org 1 performs the separate [cross-check](../../docs/architecture.md#local-and-cross-peer-verification). |
| POST `/api/endorse-and-commit` | Valid signed Org 1 proposal required. Key or signature rejection returns 403, inconsistent record ID 422 and duplicate record ID 409. |
| POST `/api/reset` | Disabled by default (403). Never use a reset to test readiness or repair disagreement. |

For the dated owner procedure and deployment evidence, see the [23 December runbook](../../docs/incidents/2026-12-23-pr3-security-and-ledger-hardening.md#4-org-2-least-privilege-neon-sql--break-glass-reset-runbook) and [26 December operations verification](../../docs/incidents/2026-12-26-production-ops-and-least-privilege-verification.md).
