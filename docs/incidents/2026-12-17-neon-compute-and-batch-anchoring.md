# Incident Note: Neon Compute Quota Exhaustion & Batched Consortium Anchoring (`2026-12-17`)

- **Date:** 2026-12-17
- **Status:** Code & Tests Verified Locally (Ready for Push & Live Check)
- **Scope:** [backend/main.py](../../backend/main.py), [backend/ledger.py](../../backend/ledger.py), [backend/database.py](../../backend/database.py), [backend/org2_peer_client.py](../../backend/org2_peer_client.py), [backend/routes/stream.py](../../backend/routes/stream.py), [deployment/org2-audit-peer/app.py](../../deployment/org2-audit-peer/app.py), [frontend/src/pages/BlockchainPage.jsx](../../frontend/src/pages/BlockchainPage.jsx)

## Problem
Neon triggered an 80% monthly compute usage alert (`100 CU-hours/month` Free Plan limit). Inspection showed `depin_ledger_org2` (DePIN-Guard Org 2) and `neondb` (Mudra) shared one Neon Free Plan project (`54 MB`, `67,808` committed transactions, and `33,722` blocks committed every 24–49 seconds since Dec 8), preventing Neon's 5-minute auto-suspend from firing.

## Root Cause
1. **Shared Project Budget:** DePIN-Guard Org 2 and Mudra shared a single `100 CU-hours/month` budget and auto-suspend timer.
2. **24/7 Simulator Commits:** `autonomous_feeder_loop()` in [backend/main.py](../../backend/main.py) replayed `300` dataset rows (`76` anomalies = `25.3%`) every `5.0s` around the clock, committing to Neon every ~20–49 seconds (`~180 CU-hours/month` at `0.25 CU` even in an isolated project).
3. **Database Queries on `/health`:** UptimeRobot 5-minute pings to Render `/health` called Org 2 `GET /health` ([deployment/org2-audit-peer/app.py](../../deployment/org2-audit-peer/app.py)), which ran two SQL queries on `ledger_blocks` every 5 minutes and reset Neon's auto-suspend timer even with no writes.

## Fix & Result (Before vs After)

| Area | Before (2026-12-17 Audit) | After |
|---|---|---|
| **Neon Isolation** | Shared Neon project with Mudra (`depin_ledger_org2` + `neondb`) | Dedicated Neon Free Plan project for Org 2 (`ORG2_DATABASE_URL` updated to isolated `neondb`); old DB dropped from Mudra project |
| **Org 2 `/health`** | Queried `ledger_blocks` on every `/health` ping (`15s` client TTL) | `GET /health` skips DB queries (`db_queried: false`, `300s` client TTL); `/health?live=true`, `/api/blocks`, `/api/verify`, and `/api/network-status` keep live SQL |
| **Feeder Cadence** | Fixed `5.0s` loop 24/7 even with zero visitors | `5.0s` while dashboard/WebSocket viewers are active; `3600.0s` idle loop waking on non-health traffic via `asyncio.Event` |
| **Ledger Anchoring** | Every 5s anomaly triggered a Neon commit (`33,722` blocks / 9 days) | `LEDGER_ANCHOR_COOLDOWN_SECONDS=1800.0` (30 min) on background feeder while explicit `/api/process_data` anchors immediately; pending `fraud_alerts` hashes (`anchored=False`) bundle via `make_batch_digest()` into the next block (`tx_count` summed for `transactions`) |

## Verification & Known Limitations
- **Verified Locally (`py_compile` + `pytest tests/ -v` -> `17 passed` in `27.91s`):** Confirmed `GET /health` executes zero DB calls, `anchor_ledger=False` preserves 1:1 Org 1/Org 2 sync (`SYNCED`), subsequent commits bundle pending hashes into `batch_hashes` / `tx_count`, and `verify_chain()` catches tampering inside `batch_hashes` (`TAMPERED`).
- **Frontend Check (`npm run build` + `npm run lint`):** Vite compiled `770` modules with zero ESLint errors after showing batch alert counts on [BlockchainPage.jsx](../../frontend/src/pages/BlockchainPage.jsx).
- **Known Limitations:** Idle-aware throttling and 30-minute batching were verified locally after the batching edit (`17 passed`); deploying the final batching commits updates live Render/Vercel behavior (`Total Committed Blocks` stays low while `Anchored Transactions` counts every bundled anomaly).
