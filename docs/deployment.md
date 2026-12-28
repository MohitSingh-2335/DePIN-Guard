# Hosted deployment and operations

This is the operating model for a shared demonstration. For a disposable run with no hosted services, use [native reproduction](reproduction.md). The [architecture](architecture.md) explains request and ledger behavior. Hosting dashboards, secret values, DNS, database permissions and deployment IDs live outside Git.

## Service roots and commands

| Service | Project root | Build or install | Runtime |
|---|---|---|---|
| Org 1 on Render | Repository root | `python -m pip install -r backend/requirements.txt` | `cd backend && uvicorn main:app --host 0.0.0.0 --port $PORT` |
| Org 2 on Vercel, optional | `deployment/org2-audit-peer` | `pip install -r requirements.txt` per [peer config](../deployment/org2-audit-peer/vercel.json) | Vercel Python serves `app:app` and writes Neon PostgreSQL |
| UI on Vercel, root build | Repository root | [Root config](../vercel.json) uses `cd frontend && npm install --include=dev` then `cd frontend && npm run build` | Publish `frontend/dist` |
| UI with a frontend-only project root | `frontend` | Configure `npm ci` and `npm run build` in the project | Publish `dist` with [frontend rewrites](../frontend/vercel.json) |

Choose the UI row that matches the configured Vercel root. Verify the actual dashboard settings before release. The Render process needs the sibling `ai-service/`, `iot/` and `data/` files from the same revision. Never run training in a deploy command.

**Keep one Render instance and one Uvicorn worker.** Check `WEB_CONCURRENCY` as well as the launch command. The feeder, activity clock, cooldown, model windows, replay cache, rate limits and async anchor lock are process-local. Even with MongoDB, a restart can change the next score. Overlapping deployments can start competing feeders. Free-tier cold starts and suspended compute can delay requests.

## Configuration by owner

[.env.example](../.env.example) is a local template. Set hosted values per service and per environment. Keep preview data, keys and destinations separate from production.

### Org 1 server

| Variables | Required behavior |
|---|---|
| `APP_ENV`, `ALLOW_PUBLIC_SIGNUP`, `ALLOW_PRODUCTION_RESET` | Set `production`, `false` and `false` respectively. Only approved existing accounts can sign in. Security self-tests run only in development. |
| `JWT_SECRET_KEY`, `DEPIN_API_KEY` | Independent secrets for account tokens and signed ingestion. Only trusted server and sender processes receive the ingestion secret. |
| `MONGODB_URI` | Use the authorized Atlas connection. Confirm database network access, TLS and appropriate permissions for `depin_guard`. The database name is selected in [database.py](../backend/database.py). |
| `MANUFACTURER_PRIVATE_KEY` | Org 1 Ed25519 private seed, 32 bytes encoded as 64 hex characters. The matching public key goes to Org 2. A development-derived identity is unsuitable for deployment. |
| `FABRIC_GATEWAY_URL`, `MAINTENANCE_PUBLIC_KEY` | For dual signing use the peer HTTPS base origin and independently pinned Org 2 public key. Without a gateway the backend writes a local chain. With a gateway outside development a missing pin fails startup. |
| `CORS_ALLOWED_ORIGINS`, `CORS_ALLOWED_ORIGIN_REGEX` | Supply exact approved UI origins separated by commas, including scheme and port if needed. Leave the regex empty. An empty list selects built-in defaults. |
| `AUTONOMOUS_FEEDER`, `FEEDER_INTERVAL_SECONDS`, `FEEDER_IDLE_INTERVAL_SECONDS`, `FEEDER_ACTIVE_WINDOW_SECONDS` | Built-in replay defaults to enabled, 5 s active, 3,600 s idle and a 300 s activity window. Use a single sender. |
| `LEDGER_ANCHOR_COOLDOWN_SECONDS`, `SENSOR_PAYLOAD_MAX_AGE_SECONDS`, `TELEMETRY_REPLAY_CACHE_SIZE` | Defaults are 1,800 s between eligible feeder anchors, 300 s freshness tolerance and 10,000 cached payloads. |
| `FABRIC_GATEWAY_TIMEOUT`, `FABRIC_STATUS_CACHE_SECONDS` | Defaults are 6 s for peer requests and 300 s for status reuse. These legacy environment names refer to the custom HTTP peer. |

Before rollout, check for duplicate normalized user emails and block indices. Verify the effective unique indexes on `users.email` and `blockchain_blocks.index` and the query indexes on `sensor_data` and `fraud_alerts`. Startup can log an index failure without stopping the app. Outside development, signup also checks readiness of the unique email index. A connected database alone does not attest to the indexes.

### Org 2 server

Use the [peer configuration and schema checklist](../deployment/org2-audit-peer/README.md#service-configuration) for `MAINTENANCE_PRIVATE_KEY`, `MANUFACTURER_PUBLIC_KEY`, `ORG2_DATABASE_URL`, `DEPIN_API_KEY` and reset controls. Require production mode, pre-provisioned Genesis, a restricted non-owner writer and `ORG2_SKIP_DDL=true`. Check the reported backend. An unexpected SQLite fallback cannot provide shared serverless durability.

Check both public pins through a trusted channel before enabling the gateway. Signing keys remain on their respective servers. Preserve the identity associated with the existing ledger. Changing a pin can invalidate historical signature checks. A period of local-only signing can leave the two chains divergent after the peer returns.

### Browser build

Set `VITE_API_URL` and `VITE_AUTH_URL` to the intended backend origin without an `/api` suffix. Rebuild after changing them. Keep `VITE_ENABLE_WS_AUTH_HEADER` absent or `false`. Browser settings are public. Never include an ingestion key, token secret, database URI or signing key.

[api.js](../frontend/src/utils/api.js) uses the API origin. [authApi.js](../frontend/src/utils/authApi.js) prefers the auth origin, then the API origin. Both have a hard-coded hosted fallback on non-loopback hosts. Both Vercel rewrite files route `/api/*` to a fixed Render destination and other paths to the SPA. Root `/signup`, `/login` and `/profile` calls need a working auth destination. Vite's [development proxies](../frontend/vite.config.js) do not configure Vercel. Inspect actual request hosts for both account and telemetry calls, especially on previews.

## Health and verification

| Check | What a successful response establishes |
|---|---|
| Org 1 `GET /api/health` | Process liveness. No database or peer round trip. |
| Org 1 `GET /health` | Public summary using the stored Mongo connection state and cached peer status. Peer fields are filtered on success and failure. The cache can be old or unprobed. |
| Org 1 `GET /ready` | Outside development, disconnected MongoDB gives 503. Development can give 200 with `degraded=true`. A configured, unavailable or unprobed peer can also cause degradation while the API is ready. |
| Org 2 `GET /health` | Lightweight status. Use `/health?live=true` for a database-backed peer probe and `/api/verify` for the peer chain. |
| Org 1 authenticated `GET /api/blockchain/verify` | Current local checks and a live comparison when configured. Require a complete range and inspect issues, signature counts, `cross_peer_status` and `consortium_verified`. A Genesis-only match supplies no evidence of an endorsed anomaly. |

Do not use live verification as a frequent liveness probe. It can wake the peer database. Inspect the [verification rules](architecture.md#local-and-cross-peer-verification) before interpreting a green local result.

## Rollout and rollback

1. Record the approved revision, prior deployment IDs, service roots, origins, variable names and database state in the private release record. Confirm current CI and the intended access policy. Schedule for possible downtime.
2. Verify Atlas indexes and, for dual signing, prepare Neon and validate the restricted role. Release the peer first. Check its backend, identity, live summary and full ledger range.
3. Release Org 1. Check effective worker count, readiness, CORS and permitted access. Use an authorized test environment for a signed replay and verify the resulting block on both sides. In local-only mode expect the [documented limited result](architecture.md#local-and-cross-peer-verification).
4. Release the frontend last. Check request origins, independent browser sessions, current History, alert details, verification scope and logout. Save sanitized observations with date, environment and revision. Keep credentials, account identifiers and private host details out of evidence.
5. On regression, stop rollout and restore compatible prior deployments and configuration using recorded IDs. Review the UI, backend and peer as a set. Rolling back code cannot reverse committed data. For divergent chains or partial writes, preserve both histories and escalate for owner reconciliation. Keep resets disabled.

See the [dated single-worker and database verification](incidents/2026-12-26-production-ops-and-least-privilege-verification.md) for historical evidence and rollback context. It records a particular deployment. Repeat the checks for a new release.
