# How DePIN-Guard processes a reading

DePIN-Guard is a shared simulation. Accounts have separate profiles and browser sessions. Signed-in users monitor the same 33 simulated devices, telemetry and audit history. The single active detector is a CPU LSTM autoencoder. Its output is advisory. It cannot establish physical safety, intent or root cause.

[Run locally](reproduction.md) · [Inspect the data](data-card.md) · [Understand the score](reports/ai_evaluation.md) · [Deploy the services](deployment.md)

## System architecture

```mermaid
flowchart LR
  CSV["Two bundled CSVs"] --> Loader["Replay loader"]
  Loader --> Feeder["In-process feeder"]
  Loader --> CLI["Optional CLI sender"]
  CLI -->|Signed HTTP| API["Org 1 FastAPI"]
  UI["React and Vite"] -->|Account requests and HTTP polling| API
  API --> Pipeline["Telemetry pipeline"]
  Feeder --> Pipeline
  Files["Weights, scaler and cutoff"] --> Model["CPU LSTM"]
  Pipeline --> Model
  Model -->|Score and flag| Pipeline
  API <--> Mongo[("MongoDB")]
  Pipeline --> Mongo
  Pipeline -->|Eligible anomaly batch| Writer["Org 1 ledger writer"]
  Writer --> Mongo
  Writer <-->|Proposal and endorsement| Peer["Optional Org 2 FastAPI"]
  Peer --> SQL[("PostgreSQL")]
  API -->|Live cross-check| Peer
```

The feeder, detector, account routes and Org 1 writer share **one Python process**. A second worker would have independent replay cursors, buffers, locks, rate limits and pending state. The optional Org 2 service has a separate signing identity and database. The ledger is a custom two-service Ed25519 and SHA-256 hash chain. [Fabric chaincode and configuration](../blockchain/) are historical reference material. The application does not run a Fabric network, a separate inference server or a DeviceGCN scheduler.

## Startup and ingestion

[main.py](../backend/main.py) constructs the detector and Org 1 identity at import. Missing required secrets, absent serving files, incompatible weights or an invalid cutoff can prevent startup. `lifespan` opens MongoDB and `_setup_system_state` calls `_hydrate_system_state` to recover counters, recent blocks and latest readings. It fills missing cards from a short CSV preview. A `seeded_preview` can influence a device buffer without a new persisted scan. Use History to confirm actual arrivals. The feeder task runs until shutdown or cancellation.

```mermaid
flowchart TD
  HTTP["POST process_data or process-data"] --> Gate{"Ingestion key or admin JWT?"}
  Gate -->|No| Reject["Reject request"]
  Gate -->|Yes| Payload["SensorData"]
  Loop["Built-in signed replay"] --> Payload
  Payload --> Check{"Finite values, signature, time, ID and replay checks"}
  Check -->|Fail| Reject
  Check -->|Pass| Store{"Database available or development mode?"}
  Store -->|No| Unavailable["503"]
  Store -->|Yes| Scale["Scale six channels without clipping"]
  Scale --> Window["Append to device buffer and left-pad to 30"]
  Window --> LSTM["Reconstruct all 30 steps"]
  LSTM --> Score["Last-step error plus range penalty"]
  Score --> Save["Store reading with score and flag"]
  Save --> Views["Update counters, history and latest card after processing"]
```

1. [`load_industrial_datasets`](../iot/data_ingestor.py) builds rows by position from two unrelated clocks. The built-in `autonomous_feeder_loop` and standalone `stream_data` use different slices and cursors. Choose one. The [data card](data-card.md#what-the-running-demo-replays) details those differences.
2. The CLI sends `X-API-Key` and a signed body. An admin access token can satisfy the HTTP gate too. Both HTTP aliases and the internal feeder call `_execute_telemetry_pipeline` and `_verify_sensor_payload`. The internal task skips HTTP authentication and rate limiting.
3. `sign_payload` and `_sensor_signature` use HMAC-SHA256 with `DEPIN_API_KEY` over UTF-8 compact, key-sorted JSON containing `v=1`, `device_id`, six floats and the original timestamp string. `SensorData` defaults missing pressure, current and voltage to 0, 0.12 and 217.5 respectively. Send all six. The server derives names, status and recommendations independently.
4. ISO timestamps without an offset are interpreted as UTC. The default allowed difference is 300 seconds in either direction. IDs run from `Device-000` to `Device-032`. Invalid times return 400, signature, age or ID failures 403, and a repeated device, timestamp and signature tuple 409. Schema errors can return 422. The process caches up to 10,000 tuples by default, with a lifetime of at least 300 seconds. The check runs before inference and writes.
5. [`AnomalyDetector.predict`](../backend/ai_engine.py) uses a device-specific deque and produces the score, cutoff, flag, severity and advisory text. The [scoring rule](reports/ai_evaluation.md#scoring-a-new-arrival) uses only the last step of the reconstruction. The server records current UTC, computes a separate transaction hash using the incoming timestamp and canonical machine name, and writes a sensor document. A failed Mongo sensor insert returns 503. Inference state may already have advanced.

## Accounts and browser sessions

```mermaid
sequenceDiagram
  participant U as Login page
  participant A as Account API
  participant S as Tab sessionStorage
  participant P as Guard, Layout and Settings
  participant F as Fetch wrappers
  U->>A: Submit credentials
  A-->>U: Access token, refresh token and profile fields
  U->>S: Create one session with a fresh ID
  P->>S: Read token, profile and preferences on mount
  P->>F: Request with session context
  F->>A: Bearer access token
  A->>A: Check identity, version and current role
  A-->>F: Response
  F->>S: Compare session ID and token
  alt Session replaced
    F-->>P: Ignore stale response
  else Current protected request returns 401
    F->>S: Clear matching session
    F-->>P: Redirect to login
  else Current response
    F-->>P: Return result
    P->>S: Save profile or preferences for same session
  end
```

- [Signup](../frontend/src/pages/SignupPage.jsx) calls `/signup` and navigates to [Login](../frontend/src/pages/LoginPage.jsx). Login uses `authFetch('/login')` and `createAuthSession`. [sessionAuth.js](../frontend/src/utils/sessionAuth.js) keeps the ID, access token, normalized identity, profile and preferences together under `depin_auth_session` in `sessionStorage`. Remember Me is disabled. Theme may be shared across tabs.
- [App.jsx](../frontend/src/App.jsx) uses `PublicRoute`, `ProtectedRoute` and `SecurityProtectedRoute` to check token usability for navigation. [Layout](../frontend/src/components/layout/Layout.jsx) reads the current tab's user and clears that tab on logout. [Settings](../frontend/src/pages/SettingsPage.jsx) captures a session snapshot, loads `/profile`, rechecks ownership after asynchronous work and saves profile fields and local preferences against that snapshot. An independent login in another tab does not change the source read on remount.
- [api.js](../frontend/src/utils/api.js) supplies `authenticatedFetch` for protected reads. It discards stale responses and clears the matching session on a current 401. [authApi.js](../frontend/src/utils/authApi.js) supplies `authFetch` for account calls. When given a snapshot, it rejects stale outgoing requests and drops stale responses. Account pages handle their own response status. A browser logout clears local state. It does not revoke a copied bearer token on the server.
- [auth.py](../backend/routes/auth.py) normalizes email, hashes passwords with bcrypt (72-byte input ceiling), and issues HS256 access (60 min) and refresh (24 h) tokens. The browser has no automatic renewal flow. `validate_active_access_token` requires an access token, loads the account, compares `aid` and `ver` and uses the stored role. A missing legacy version defaults to zero. Booleans, negative values and non-integers fail with 401. Password changes advance the version. Deletion and account recreation invalidate the old identity.

### HTTP access boundaries

Account routes are mounted both at root and under `/api`. A frontend guard controls navigation. FastAPI dependencies enforce access.

| Caller | Operations | Conditions |
|---|---|---|
| Public | GET `/`, `/api/public/stats`, `/api/health`, `/health` and `/ready` | Landing totals and [probe semantics](deployment.md#health-and-verification) |
| Public account entry | POST `/signup`, `/register`, `/login` | Signup opt-in, new role always `user`. Signup and login limited to 10/minute |
| Active account | GET, POST or DELETE `/profile` and POST `/change-password` | Own account. Password change requires the current password |
| Active account | GET `/api/dashboard`, `/api/history`, `/api/history/all`, `/api/ai-analysis`, `/api/fraud-alerts`, `/api/blockchain`, `/api/blockchain/verify`, `/api/storage/status` and `/api/statistics/summary` | The legacy dependency name `verify_api_key` aliases `require_user_jwt` |
| Active account | POST `/api/report-fraud`, GET `/api/security/status` and POST `/api/security/test-attack` | [Security diagnostics](../backend/routes/security.py) run in development only and can be disabled |
| Admin | GET `/api/data/export`, POST `/api/fraud-alerts/{alert_id}/resolve` and POST `/api/data/reset` | Current admin role required. Reset also needs explicit enablement and peer preflight when configured |
| Ingestion key or admin | POST `/api/process_data` or `/api/process-data` | Signed body always required, 60/minute. The ingestion key grants no dashboard or admin access |

### What refreshes

The [landing page](../frontend/src/pages/LandingPage.jsx) reads public stats. [Dashboard](../frontend/src/pages/DashboardPage.jsx), [History](../frontend/src/pages/HistoryPage.jsx), [AI Analysis](../frontend/src/pages/AIAnalysisPage.jsx), [Anomaly Alerts](../frontend/src/pages/FraudReport.jsx) and [Blockchain](../frontend/src/pages/BlockchainPage.jsx) fetch page data over HTTP. `getRefreshIntervalMs` defaults to 6 s, accepts preferences of at least 5 s and returns null when auto-refresh is off. History fetches 200 rows per server window and displays 12 per page. Both history APIs cap a request at 250. Filtering the loaded window cannot search every stored row.

[LiveChart](../frontend/src/components/LiveChart.jsx) independently checks every 6 s and asks for `/api/history?limit=1` after more than 5.5 s without an update. [stream.py](../backend/routes/stream.py) closes `/ws/live` with code 1008 outside development, rejects query tokens and requires a bearer header in development. Accepted connections are revalidated every five seconds. Browser operation uses polling.

The feeder normally sends every 5 s during the 300 s activity window and every 3,600 s when idle. Requests other than `/`, `/health`, `/ready`, `/api/health` and `/favicon.ico` mark activity and can wake it. Page polling can keep replay active. These intervals describe different clocks.

## Persistence and ledger eligibility

[database.py](../backend/database.py) selects `depin_guard` explicitly. `create_indexes` requests unique email and block index constraints. Check that creation succeeded. `get_canonical_stats` obtains counters from MongoDB or uses the supplied fallback. The displayed uptime is the process's proportion of recorded HTTP responses below 500, initially 100%. It measures neither elapsed availability nor a service guarantee.

| MongoDB collection | Writes and readers |
|---|---|
| `users` | Registration, profile, role, password hash, account ID and token version. Email is unique. |
| `sensor_data` | One accepted observation with channels, score, threshold, flag, server timestamp and hash. Feeds history, latest values, anomaly counts and up to 50 recent AI flags. |
| `fraud_alerts` | Model alerts, pending hashes, resolution and anchor references. [fraud.py](../backend/routes/fraud.py) distinguishes manual `user_report` entries from sensor anomalies. |
| `blockchain_blocks` | Genesis at index 0 and chained batches with a unique `index`. Block count, transaction count and anomaly count have different denominators. |

Without MongoDB, development can use volatile accounts, the latest 100 history entries, counters and a local chain. Recent AI results and Alerts can be empty even when History shows flags. Empty-state wording cannot establish normal operation. Missing legacy scores remain unavailable, including where other metadata is present. Zero is a valid score. Outside development, persistence-dependent writes fail when the database is unavailable.

```mermaid
flowchart TD
  Row["Sensor reading saved or accepted in RAM"] --> Flag{"Flagged?"}
  Flag -->|No| Done["No ledger work"]
  Flag -->|Yes| Alert["Attempt alert write"]
  Alert --> Eligible{"HTTP or feeder cooldown elapsed?"}
  Eligible -->|No| Pending["Pending until an eligible anomaly"]
  Eligible -->|Yes| Batch["Gather distinct pending hashes and current hash"]
  Pending -.-> Batch
  Batch --> Sign["Org 1 signs proposal"]
  Sign --> Remote{"Peer configured and valid commit returned?"}
  Remote -->|Yes| Dual["Org 2 committed first"]
  Remote -->|No| Local["Org 1 signature only"]
  Local --> Block["Save Org 1 block"]
  Dual --> Block
  Block -->|Success| Mark["Mark included alerts anchored"]
  Block -->|Failure| Review["Inspect partial writes and both histories"]
  Mark -->|Failure| Review
```

1. HTTP anomalies are immediately eligible. The first feeder anomaly can anchor. After a successful feeder anchor, later feeder flags wait for another anomaly at least 1,800 seconds later by default. No timer flush is guaranteed. HTTP can collect pending alerts earlier.
2. Under `_get_anchor_lock`, the pipeline reads unanchored alerts, includes distinct hashes and the current hash, and leaves rows without digests pending. Development uses a pending list. [ledger.py](../backend/ledger.py) returns a single hash unchanged or hashes a canonical sorted list via `make_batch_digest`. `merkle_root` is a compatibility name for a digest of device ID, batch digest and score. There is no tree or inclusion proof.
3. `make_record_id` hashes the triggering device ID and server timestamp. `make_proposal_message` binds that ID, device, batch digest, flag, rounded score, cutoff and timestamp. Org 1 signs it. [ConsortiumClient.endorse_and_commit](../backend/org2_peer_client.py) contacts the [peer](../deployment/org2-audit-peer/README.md) if configured. Org 2 checks the proposal, countersigns it with the index and previous hash, and commits SQL first. The client checks the expected position, key, signature, digest and block hash before accepting the result.
4. Org 1 writes a `dual_signed` or `local_only_org1` block, then marks included alert IDs. `ledger_anchored` means a local block was recorded, potentially in RAM. An ingestion response of `consortium_verified` describes this commit only. Use live verification for current history.

| Outcome | Interpretation |
|---|---|
| `not_required` or `pending_batch` | Normal reading or a flag waiting for eligibility |
| `local_only_org1` or `local_only_peer_failed` | Peer absent or peer attempt failed. The latter is partial. A local block carries no promise of later endorsement. |
| `alert_write_failed`, `partial_alert_write_failed` or `partial_flag_update_failed` | A reading may exist without its alert, or a block may exist while alert flags remain pending. Inspect the individual response fields. |
| Local block persistence error (500) | A remote commit may already exist. The services have no shared transaction or automatic reconciliation. Preserve evidence and compare both histories before further action. |

## Local and cross-peer verification

```mermaid
flowchart TD
  Click["Blockchain verification request"] --> Read["Read ascending local blocks"]
  Read --> Audit["Check Genesis, links, digests and signatures"]
  Audit --> Result["Local result, counts, range and issues"]
  Result --> Config{"Org 2 configured?"}
  Config -->|No| Single["Require local integrity and full local range"]
  Config -->|Yes| Probe["Live peer probe and ascending remote blocks"]
  Probe --> Compare["Compare indices and hashes in both directions"]
  Compare --> Both["Require local integrity, SYNCED and full ranges"]
  Single --> UI["Display scope and overall result"]
  Both --> UI
```

[BlockchainPage](../frontend/src/pages/BlockchainPage.jsx) separates the block list from `GET /api/blockchain/verify`. `verify_blockchain_integrity` reads up to 5,000 blocks (also the default). `verify_chain` checks Genesis, consecutive indices, previous hashes, record IDs, available batch hashes, payload digests, pinned keys, Ed25519 signatures and SHA-256 block hashes. Unsigned legacy rows, an empty chain or integrity errors prevent local success. `ORG1_ONLY` and mixed `PARTIAL_ENDORSEMENT` can pass local integrity.

With no peer, `cross_peer_status=UNCONFIGURED` and `consortium_verified=false` even when `verified=true`. With a peer, every remote non-Genesis block needs a matching local index and hash. Every local dual-signed block must exist remotely. Matching complete dual-signed chains with no local-only blocks can be `SYNCED`. Two Genesis-only ledgers can also sync before any anomaly exists.

Inspect `local_integrity_verified`, `cross_peer_status`, `checked_blocks`, the reported range, `truncated` and issues together. `OFFLINE`, `MISMATCH`, `PARTIAL_SYNC` and `NO_SHARED_BLOCKS` cannot prove consortium agreement. Truncation prevents full verification even if the checked prefix passes. Org 2's own `/api/verify` is a separate check. These checks attest to recorded digests under the configured key assumptions. They do not validate the original physical measurements or re-run the model.

## Source map

The following entry points connect the UI, data transformations and storage operations. Python paths are relative to the repository root. Browser paths are relative to [frontend/src](../frontend/src/).

| Entry point | Input → output and next caller |
|---|---|
| `backend/main.py` · `lifespan`, `_setup_system_state`, `load_ai_metrics` | Database and saved files → initial cards, historical metrics and replay task. `get_dashboard` and `get_ai_analysis` combine them with current counters. |
| `iot/data_ingestor.py` · `load_industrial_datasets`, `sign_payload`, `stream_data` | CSV slice → channel dictionaries → signed HTTP requests. The in-process loop uses the loader directly. |
| `backend/main.py` · `process_data`, `require_ingest_or_admin`, `_execute_telemetry_pipeline` | HTTP credentials and `SensorData` → validated reading → model result, write attempts and audit outcome. |
| `backend/ai_engine.py` · `AnomalyDetector`, `LSTMAutoencoder.forward` | One device vector → buffered tensor → reconstruction → score, flag and advice. [Training](../ai-service/train_lstm.py) produces the saved state dictionary offline. |
| `backend/database.py` · `save_sensor_data`, `save_fraud_alert`, `get_canonical_stats` | Typed documents → inserted IDs or failure indicators. Collections → shared totals used by reports and dashboard. |
| `backend/main.py` · `get_history`, `_transform_history_docs` | Limit and offset → newest-first records, nullable scores and totals → `HistoryPage.jsx`. `get_all_history` delegates here. |
| `backend/routes/fraud.py` · `get_all_fraud_alerts`, `report_fraud`, `resolve_fraud_alert` | Sensor flags and report records → alert views and separate manual counts. Identity gates writes and resolution. |
| `backend/ledger.py` · `make_batch_digest`, `sign_message`, `compute_block_hash` | Transaction hashes and signed proposal → linked block for local storage. `verify_chain` consumes ascending blocks. |
| `backend/org2_peer_client.py` · `ConsortiumClient` and [Org 2 app](../deployment/org2-audit-peer/app.py) | Proposal → `endorse_and_commit` → validated peer block or error. `fetch_remote_blocks` supplies the live comparison. |
| `backend/routes/auth.py` · `login`, `require_user_jwt`, `require_admin_jwt` | Credentials → tokens. Bearer and account record → current identity for protected dependencies. |
| `utils/sessionAuth.js` · `captureSessionSnapshot`, `isSessionCurrent` | Tab record → ownership check used by Settings, `utils/api.js` and `utils/authApi.js` before applying responses. |
| `App.jsx`, `components/layout/Layout.jsx`, `pages/` | Route and tab identity → navigation, account menu and mounted data views. [SecurityPage](../frontend/src/pages/SecurityPage.jsx) consumes the security router. |
| [Application tests](../tests/) and [browser logic tests](../frontend/tests/) | Pytest exercises detector, API, ledger and replay paths. Node exercises storage and asynchronous request behavior. See [local checks](reproduction.md#application-checks). |
