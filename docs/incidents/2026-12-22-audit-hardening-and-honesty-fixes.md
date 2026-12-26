# Audit Hardening, Naming Cleanup & Database Migration (`2026-12-22`)

- **Date:** 2026-12-22
- **Status:** Merged (`fce5705`, PR #2) and verified live across Render, Vercel Org 2, MongoDB Atlas, Neon PostgreSQL, and Frontend
- **Scope:** Auth/RBAC, HMAC/WebSocket/CORS security, AI artifact parity, MongoDB unique index, Neon PostgreSQL triggers, UI honesty, path renames, and documentation

## Problem
A full read-only audit of `main` (`7ebda71`) found security, ML validity, database, and UI-honesty gaps:
1. Self-signup users could call `/api/data/reset` and `/api/data/export`; refresh tokens were accepted as access tokens; auth routes lacked rate limits; missing signing/API keys derived dev keys outside dev mode; bare `load_dotenv()` walked up parent directories.
2. Telemetry HMAC covered only a subset of fields and bypassed verification on the internal feeder; `/ws/live` allowed unauthenticated connections; default CORS regex allowed `*.vercel.app` and `*.onrender.com` with credentials.
3. `backend/ai_engine.py` fell back to hardcoded scaler/threshold values if files were missing and used a different out-of-bounds penalty formula than training; `docs/reports/ai_evaluation.md` listed wrong parameter counts (`67,206` instead of `20,160`) and lacked a majority-class baseline; `data/plc_industrial_control_dataset (1).csv` had no timestamp column.
4. UI pages showed hardcoded sensor fallbacks, fake `100.0%` uptime on failure, static `6/6` STRIDE / `"All Systems Secure"` labels, broken `/terms` link, and unverified `"SHA-256 Verified"` / `"Ledger Anchored (100%)"` labels.
5. Misleading paths (`deployment/hf-fabric-space/`, `backend/fabric_manager.py`, `validate_retrained_model.py`, `train.py`, `(1)` CSV suffix) and an unused Hugging Face sync workflow remained in the repo.
6. Pre-merge DB checks caught two migration issues: MongoDB `blockchain_blocks` had an existing non-unique `index_-1` (would trigger `IndexOptionsConflict`), and Neon `ledger_blocks` still had legacy `DO INSTEAD NOTHING` rules shadowing new row triggers.

## Root Cause
Iterative college capstone additions mixed dev fallbacks with production startup paths, bypassed strict schema/auth boundaries on helper paths, and retained earlier Hugging Face / Hyperledger Fabric naming after moving Org 2 to Vercel + Neon PostgreSQL.

## Fix & Result (Before vs After)

| Area | Before (`7ebda71`) | After (`fce5705`) |
|---|---|---|
| **Auth & RBAC** | Any signed-in user could reset/export; refresh tokens worked on API/WS; no login/signup rate limit | `admin` role required on reset/export; `type="access"` enforced on HTTP and `/ws/live`; `10/min` auth limits; fail-closed keys outside `APP_ENV=dev` |
| **HMAC & CORS** | Partial fields signed; feeder unsigned; wildcard `*.vercel.app` / `*.onrender.com` regex | Canonical full 6-channel HMAC on manual and feeder paths; explicit `CORS_ALLOWED_ORIGINS` allowlist in code |
| **ML & Data** | Silent fallback scaler/threshold; mismatched penalty formula; `67,206` doc typo; no baseline | Loud `FileNotFoundError`/`ValueError` on missing/bad artifacts; `scaler_params.json` export; aligned penalty (`bound_dev * threshold * 2.0`); `20,160` LSTM / `146` GNN params; `78.72%` vs `78.55%` majority baseline documented |
| **Databases** | Non-unique MongoDB `index_-1`; Neon silent `RULE`s (`prevent_block_update/delete`), `0` triggers | `0` duplicates verified; `index_-1` replaced with `unique: True` (`34` blocks); Org 2 drops legacy rules and creates `trg_prevent_ledger_update` / `trg_prevent_ledger_delete` |
| **Tests & Lint** | `17 passed, 6 warnings`; ESLint `rules: {}` | `34 passed, 2 warnings` (local + GitHub Actions CI on PR #2); ESLint baseline rules active, `npm run lint && npm run build` exit `0` |
| **Paths & Docs** | `hf-fabric-space/`, `fabric_manager.py`, `(1)` CSV, no architecture/data card | Renamed to `org2-audit-peer/`, `org2_peer_client.py`, `plc_industrial_control_dataset.csv`, `evaluate_models.py`, `train_lstm.py`; added `docs/architecture.md` and `docs/data-card.md` |

## Verification & Known Limitations
- **Offline / CI (`fce5705`):** GitHub Actions `CI Pipeline` (`verify`) passed on PR #2 (`34 passed, 2 warnings`, `evaluate_models.py` exit `0`, frontend lint + build exit `0`).
- **Live Post-Merge Check (`2026-12-22T08:28Z`):**
  - Root cause of initial stale Render deploy: Render still held `MAINTENANCE_PRIVATE_KEY` (Org 2's private key) instead of `MAINTENANCE_PUBLIC_KEY` (Org 2's public key). Replaced with `MAINTENANCE_PUBLIC_KEY` and redeployed.
  - Render `/api/health`: `200`; `/api/public/stats`: `200` (`scans: 1526, threats: 372, blocks: 35`); `/api/dashboard` and `/api/history` unauth: `401`.
  - Render CORS: `https://evil.vercel.app` -> `ACAO=None`; `https://attacker.onrender.com` -> `ACAO=None`; `https://frontend-zeta-seven-1vermysdae.vercel.app` -> `ACAO` matched.
  - Render `/api/security/status`: `200` (`controls_active` / `stride_mitigated` removed; `auth_rate_limit: "10/min"`).
  - Render `/api/history?limit=1&offset=0`: `200` (`offset` and `limit` present).
  - Render `/ws/live` without token: rejected with HTTP `403`.
  - Render `/api/blockchain/verify`: `200` (`verified: true`, `dual_signed_blocks: 34`, `cross_peer_status: "SYNCED"`, `remote_blocks: 35`).
  - Vercel Org 2 `/health` and `/api/verify`: `200` (`neon_postgresql`, `env_key`, `db_queried: false`, `checked_blocks: 35`, `issues: []`).
  - Neon PostgreSQL: `PG_RULES: []`, `PG_TRIGGERS: ['trg_prevent_ledger_delete', 'trg_prevent_ledger_update']`.
  - Frontend root: `200`.
- **Known Limitations:** Live authenticated browser negative tests (e.g., ordinary user `403` on reset/export, refresh token `401`) remain quick manual checks; PostgreSQL row triggers do not block `TRUNCATE`; `DeviceGCN` remains in the 5-minute backend scheduler until a separate cleanup PR; `docs/screenshots/` still shows pre-`v1.4.0` UI labels until recaptured.

## Post-Publication Correction (`2026-12-26`)
- Historical line 11 above recorded `data/plc_industrial_control_dataset (1).csv` as having "no timestamp column" because none was named `timestamp`. Direct inspection during ML Phase 1 confirmed it contains ISO-8601 `process_time` (`2026-01-01T06:00:00+07:00` to `2026-01-15T03:19:48+07:00`, exact `12.0s` cadence), which is 8 months earlier and `2.5x` faster than `sensor_data.csv` (naive `Sep 2026`, `30.0s`). Both CSVs are synthetic/simulated Kaggle datasets rather than directly measured production telemetry (correcting earlier commit-message wording from Nov 2026). Original historical metrics and text above are preserved intact.
