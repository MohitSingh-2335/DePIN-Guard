# Run DePIN-Guard locally

Use two terminals, a fresh checkout and the bundled checkpoints. The native path runs the React UI and one FastAPI process containing the detector, replay task and local ledger. It requires no hosted account, peer, GPU, training or external dataset download.

| Mode | Before starting | What to expect |
|---|---|---|
| Persisted development | Provide a **dedicated disposable** MongoDB instance reachable on loopback. Verify that it is safe to write to. | Accounts, sensor records, alerts and blocks use MongoDB. Check the indexes and verify data survives a restart. |
| Volatile development | Confirm no service is listening at the configured MongoDB endpoint. Leave the local URI in place and use `APP_ENV=dev`. | Startup logs a connection failure. Accounts, counters, bounded History and local ledger work in RAM. Recent AI and alert lists can be empty. Stopping the API loses this state. |

The server selects the database `depin_guard` explicitly, even if the URI names another database. Never point the demo at a shared instance. Use fresh shells without inherited application variables. Existing environment values can take precedence over dotenv.

## Check the inputs

Use Git, Python 3.11 with pip and venv, Node.js and npm. CI uses Node 20. The Windows walkthrough below used Python 3.11.17, Node 24.14.1 and npm 11.11.0. Choose the Python 3.11 interpreter on your system. Start in a directory with room for a new clone and a sibling virtual environment.

```sh
git clone https://github.com/MohitSingh-2335/DePIN-Guard.git depin-demo
cd depin-demo
git rev-parse HEAD
git status --short
git ls-tree -r HEAD -- ai-service data
node --version
npm --version
```

Record the revision. To reproduce the specific application run below, use `git switch --detach 394a78d83df69a022fa07811dd98ff7967e97e61` in the disposable clone, then repeat the Git checks. That revision predates this guide and the Node CI step. To run the current version, stay on your original checkout.

Compare the eight Git blob IDs below. The listing also includes source files. Git IDs identify the committed content across LF and CRLF checkouts. A fresh checkout should have no local changes.

| Path | Git blob |
|---|---|
| `ai-service/lstm_autoencoder.pth` | `7b0ec2b1ca4344103ce074f1a7f9c998b46c75dc` |
| `ai-service/gnn_model.pth` | `89a13489e0e3ed58d29812535b3f69e7629d59d0` |
| `ai-service/scaler.save` | `0a5daeee981d56567c35917b94104388922b7ce9` |
| `ai-service/scaler_params.json` | `5649eefe6c4b7a97cbe8fb8893e6b2fa743e1c53` |
| `ai-service/threshold.txt` | `a4fb28bb1407a4d79adc7b240948d8e23777c450` |
| `ai-service/metrics.json` | `b4bd1e6c69c1d6b85d3384cc80d2ee5b74c7bab9` |
| `data/sensor_data.csv` | `2fc3937ea4be0f8dd66ffad5be163793e54f2250` |
| `data/plc_industrial_control_dataset.csv` | `f8d66686b6ea3ba03f36315180cf687a4a7754b5` |

If a file is missing or differs, check the revision before continuing. [run.py](../run.py) starts a separate streamer and can invoke training when any of its five required artifacts is absent. Use the explicit startup commands here.

## Terminal 1 · configure the API

From the repository root, choose **one** shell block. Use a new sibling directory for the environment. If `.env` already exists, stop and use a fresh disposable checkout.

**PowerShell** with `python` pointing to 3.11

```powershell
python --version
python -m venv ..\depin-demo-venv
..\depin-demo-venv\Scripts\Activate.ps1
[System.IO.File]::Copy((Resolve-Path .env.example).Path, (Join-Path $PWD.Path '.env'), $false)
```

**POSIX shell**

```sh
python3.11 --version
python3.11 -m venv ../depin-demo-venv
. ../depin-demo-venv/bin/activate
(set -C && cat .env.example > .env)
```

The copy commands refuse to overwrite an existing file. If activation is unavailable, substitute the environment's `Scripts\python.exe` or `bin/python` for `python` in the commands below. Install the [backend requirements](../backend/requirements.txt) plus the same test tools as CI.

```sh
python -m pip install -r backend/requirements.txt pytest httpx
python -m pip check
```

Edit only the new root `.env`. Replace **both** placeholder secrets with independent local values. Run `python -c "import secrets; print(secrets.token_hex(32))"` separately for `DEPIN_API_KEY` and `JWT_SECRET_KEY`. Keep those values private. Set or replace the following entries once, leaving the production keys and peer URL empty.

```dotenv
APP_ENV=dev
ALLOW_PUBLIC_SIGNUP=true
ALLOW_PRODUCTION_RESET=false
MONGODB_URI=mongodb://127.0.0.1:27017/depin_guard
CORS_ALLOWED_ORIGINS=http://127.0.0.1:5173
CORS_ALLOWED_ORIGIN_REGEX=
FABRIC_GATEWAY_URL=
MANUFACTURER_PRIVATE_KEY=
MAINTENANCE_PUBLIC_KEY=
BACKEND_URL=http://127.0.0.1:8000
VITE_API_URL=http://127.0.0.1:8000
VITE_AUTH_URL=http://127.0.0.1:8000
AUTONOMOUS_FEEDER=true
FEEDER_INTERVAL_SECONDS=1.0
```

The 1 s interval speeds up this short local check. The default is 5 s. Leave other timing values as in [.env.example](../.env.example). Keep registration enabled only for the disposable local demonstration. Leave the CLI stopped.

```sh
python -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Wait for application startup. Open `http://127.0.0.1:8000/api/health`, then `http://127.0.0.1:8000/ready`. Confirm `app_env=dev` and `org2_configured=false`. In persisted mode require `mongodb_connected=true`. In volatile mode, HTTP 200 with `ready=true`, `degraded=true` and `mongodb_connected=false` is expected. See [probe meanings](deployment.md#health-and-verification).

## Terminal 2 · start the UI

Open another terminal **at the repository root**. The backend's root dotenv file does not automatically configure the separate Vite process. Supply both origins explicitly and leave `VITE_ENABLE_WS_AUTH_HEADER` unset. Use the same host spelling everywhere.

**PowerShell**

```powershell
Set-Location frontend
$env:VITE_API_URL = 'http://127.0.0.1:8000'
$env:VITE_AUTH_URL = 'http://127.0.0.1:8000'
$env:BROWSER = 'none'
npm.cmd ci
npm.cmd run dev -- --host 127.0.0.1 --strictPort
```

**POSIX shell**

```sh
cd frontend
export VITE_API_URL=http://127.0.0.1:8000
export VITE_AUTH_URL=http://127.0.0.1:8000
export BROWSER=none
npm ci
npm run dev -- --host 127.0.0.1 --strictPort
```

Open **`http://127.0.0.1:5173/`** and navigate with the page controls. In the browser Network panel confirm public stats go to `127.0.0.1:8000` **before entering any credentials**. Check the account and monitoring calls there as well. Stop if a request targets a hosted API.

With empty origins on loopback, relative requests can use [Vite proxies](../frontend/vite.config.js) for `/api`, `/login`, `/signup` and `/profile`. A direct navigation to a proxied path may reach the API instead of the SPA. Non-loopback hosts can select a built-in hosted fallback. Restart Vite after changing its environment.

## Walkthrough and evidence

1. Choose **Get Started**, enter a disposable name, unique test email and a new password (at least eight characters, at most 72 UTF-8 bytes), confirm it and review the terms. Register, then sign in. Expect `POST /signup`, `POST /login` and `GET /api/dashboard`. A 403 during registration usually means signup is disabled. Check the server environment and restart it if necessary.
2. Look for increasing scan counts and fresh **History** timestamps. Initial device cards can be previews. History uses `/api/history/all` with limit and offset. Return to the first window for automatic refresh. If replay slows, check feeder settings, activity and the tab's refresh preference. Health checks alone do not keep the feeder active.
3. Open a flagged History row if one appears. Compare its reconstruction score with the saved cutoff. The status represents an advisory flag. Missing historical scores are unavailable. No particular device, time or anomaly is guaranteed.
4. Compare **AI Analysis** (`/api/ai-analysis`) and **Anomaly Alerts** (`/api/fraud-alerts`) with History. The displayed validation accuracy is historical. On MongoDB, look for corresponding recent sensor anomalies. In RAM, the AI totals can increase while recent results and Alerts remain empty. Ignore any inference of normal operation from empty panels.
5. Open **Blockchain** and run verification. With the gateway blank, expect `UNCONFIGURED` and `consortium_verified=false`. Genesis alone can pass. After an eligible flag expect an Org 1 block and local integrity results. Other flags may await the [cooldown and batching rules](architecture.md#persistence-and-ledger-eligibility).
6. Log out. Confirm the login screen and loss of protected navigation. A 401 during use can indicate expiration or revocation. Sign in again. For a tab isolation check, start two independently signed-in tabs with different test accounts. Change display density and profile fields, revisit Settings, then log out in one tab and check the other still has its own identity and settings.

### Observed local run

On 28 December 2026 a clean Windows checkout at `394a78d` ran with the 1 s interval and **volatile development mode**. A headless Chrome walkthrough reached signup, login, Dashboard, History detail, AI Analysis, Alerts, Blockchain verification and logout. All observed application API destinations were `http://127.0.0.1:8000`. One History detail showed 0.182363 above 0.163046. A later API snapshot had 15 scans, four flags, one active model, zero recent AI rows and zero alert rows. Verification checked Genesis and one Org 1 block with local integrity true and no truncation.

A second local run on 28 December 2026 at `e5bf371` used the same application source as `394a78d`, a 1 s feeder and a disposable account in a clean headless Chrome profile. All [ten screenshots](screenshots/current/README.md) show **volatile development mode** with Org 2 unconfigured.

| Step | Local volatile screenshot | Observed detail |
|---|---|---|
| Landing & sign-in | [01-landing.png](screenshots/current/01-landing.png), [02-login.png](screenshots/current/02-login.png) | Public stats (`33` labels, `33` flagged, `100.0%` non-5xx) and disabled Remember Me tab-session disclosure. |
| Dashboard & fleet | [03-dashboard-overview.png](screenshots/current/03-dashboard-overview.png), [04-production-line-monitoring.png](screenshots/current/04-production-line-monitoring.png), [10-mobile-dashboard.png](screenshots/current/10-mobile-dashboard.png) | HTTP polling badge, mixed-fleet temperature chart, Line 2 device cards with energy in kWh, and the mobile layout. Dashboard labels `2-Org Signed`, `5.0s` and `PERSISTED/LIVE` misstate this run. |
| History & detail | [05-history.png](screenshots/current/05-history.png), [06-history-anomaly-detail.png](screenshots/current/06-history-anomaly-detail.png) | `171` scans, `36` flagged anomalies, SHA-256 digests, and `Device-032` modal (`0.188139` vs `0.163046`, heuristic `58.9%`). The History subtitle mentions MongoDB even though these rows were in RAM. |
| AI Analysis | [07-ai-analysis.png](screenshots/current/07-ai-analysis.png) | `1` live runtime LSTM, historical `78.72%` accuracy, and `OFFLINE RESEARCH ONLY` `DeviceGCN` card. Middle `recent_results` panel stays empty in RAM despite `54` flagged anomalies above. |
| Local ledger | [08-blockchain-local-verify.png](screenshots/current/08-blockchain-local-verify.png) | `ORG1_ONLY`, `Local Integrity: Pass`, range `0–1`, `UNCONFIGURED` cross-check. Only the local chain was checked. |
| Security controls | [09-security-status.png](screenshots/current/09-security-status.png) | Six configured controls and STRIDE table under local `APP_ENV=dev` (no self-test executed). |

The empty volatile `/fraud-alerts` view (`0` rows and `"System Secure"` despite `36` History flags) is omitted from the current gallery. The [gallery notes](screenshots/current/README.md#reading-the-evidence) explain the limits of these panels.

These counts depend on timing. No local MongoDB was listening, so persistence, restart recovery and populated database-backed panels remain unverified in this run. For persisted evidence use an isolated instance, repeat the walkthrough, restart the API with the same local configuration, sign in again and compare stored rows and block hashes. Record the revision, mode, date, expected and observed behavior. Redact identities, tokens, private connection details and browser storage.

## Shutdown

Use Ctrl+C in the UI terminal, then in the API terminal. Wait for shutdown and confirm both ports are free. Stop a separately started disposable database using its own service controls. For persistent mode, retain the dedicated instance only as long as needed. Close the test tabs and dispose of the temporary environment and local credentials. Never commit `.env`.

## Application checks

With the API stopped, run from the root using the backend environment.

```sh
python -m py_compile run.py backend/main.py backend/ai_engine.py backend/database.py backend/org2_peer_client.py backend/ledger.py backend/routes/auth.py backend/routes/fraud.py backend/routes/security.py backend/routes/stream.py ai-service/train_lstm.py ai-service/train_gnn.py ai-service/gnn_model.py ai-service/evaluate_models.py deployment/org2-audit-peer/app.py iot/data_ingestor.py
python -m pytest tests/ -v -ra
```

The [workflow](../.github/workflows/ci.yml) also runs the following from `frontend/` after `npm ci`. Use `npm.cmd` in PowerShell if needed.

```sh
node tests/test_session_isolation.mjs
node tests/test_async_fetch_races.mjs
node tests/test_two_tab_isolation.mjs
npm run build
npm run lint
```

Expect success markers for 5 session, 5 request-race and 10 two-tab cases. These use simulated storage and fetch. The browser walkthrough exercises the rendered pages separately. With only backend requirements, [scaler parity](../tests/test_ai_engine.py) can skip for missing joblib or scikit-learn. Record skips along with passes. Python requirements specify lower bounds, so record resolved versions for comparisons.

## Saved-model evaluation

Optional, from the root in an isolated Python 3.11 environment. Use the trusted bundled artifacts verified above.

```sh
python -m pip install -r ai-service/requirements.txt
python -m pip check
python ai-service/evaluate_models.py
git diff --exit-code HEAD -- ai-service data
```

The clean optional installation used CPU PyTorch 2.16.0, NumPy 2.4.6, pandas 3.1.2, scikit-learn 1.9.1 and joblib 1.6.0. Both the evaluator and all 58 application tests passed with these packages added. Scaler parity warned about reading a scikit-learn 1.5.0 artifact with 1.9.1. Serving uses the JSON export. A pass here does not guarantee compatibility with other versions.

Compare the 3,426 LSTM endpoints, separate 200-sample injection check and 3,465 historical GCN nodes with the [evaluation report](reports/ai_evaluation.md). The training scripts can overwrite files. Running `gnn_model.py` alone performs a random shape check.

## Other launch paths

- **Standalone replay** is optional. Stop the API, set `AUTONOMOUS_FEEDER=false` in the root dotenv file, retain the same local `DEPIN_API_KEY` and `BACKEND_URL=http://127.0.0.1:8000`, and restart the API. In a third terminal with the backend environment at the root, run `python -m pip install -r iot/requirements.txt` then `python iot/data_ingestor.py`. `STREAM_DELAY_SECONDS` defaults to 5. For a bounded run set `MAX_RECORDS=20` and `CONTINUOUS_LOOP=false` before starting the sender. Failed attempts count toward the limit. Stop the sender first. Its device cursors and HTTP anchoring differ from internal replay.
- **Containers** were not validated here. [Compose](../docker-compose.yml) uses a separate sender and supplies neither MongoDB nor the peer. It does not forward all required environment settings for this walkthrough. Container loopback is distinct from the host's. Use the tested native path above.
