# DePIN-Guard

DePIN-Guard is an industrial IoT simulation for investigating unusual readings and checking the integrity of the audit log. Users share a fleet of **33 simulated machines**. One PyTorch LSTM autoencoder scores replayed data at runtime, and a custom ledger records signed batches of anomalies.

This began as a [four-person B.Tech capstone](#contributors-and-licensing). Mohit Singh led AI/ML and continued the work with AI assistance across engineering, testing, documentation and [offline research](#offline-research).

[Hosted application](https://frontend-zeta-seven-1vermysdae.vercel.app/) · [Run locally](#run-locally) · [Screenshots](docs/screenshots/current/README.md) · [Public stats API](https://depin-guard-backend-nsvs.onrender.com/api/public/stats) · [Architecture](docs/architecture.md) · [Repository](https://github.com/MohitSingh-2335/DePIN-Guard)

**Use the 1-click Read-Only Demo on the hosted Vercel app** to explore the simulated fleet, AI analysis, history, anomaly alerts, and audit log (Security, Settings, and live peer verification are disabled in demo mode; public registration is closed). You can also browse the screenshots above or run the local walkthrough with a disposable account.

- **Models and data** · [How the inputs were joined](docs/data-card.md) · [What the model missed](#what-the-model-detected) · [Rules versus LSTMs](docs/reports/ai_evaluation.md#when-did-simple-rules-compete-with-lstms)
- **Engineering** · [Tab isolation and stale responses](docs/architecture.md#accounts-and-browser-sessions) · [Ledger verification](docs/architecture.md#local-and-cross-peer-verification) · [Regression checks](#verification-and-limits)

## Why did the pump trigger an alert?

![Line 2 monitoring shows score alerts for a valve controller, compressor and hydraulic pump. The pump's six channels are within their individual reference ranges.](docs/screenshots/current/04-production-line-monitoring.png)

*Line 2 in local Chrome, 28 December 2026. This run used volatile memory with no second peer. All six pump readings passed their individual range checks.*

The [pump record from that run](docs/screenshots/current/06-history-anomaly-detail.png) shows a score of **0.188139** against a cutoff of **0.163046**. The gap between the latest readings and the model’s reconstruction was large enough to trigger the alert without a range penalty. The displayed severity is a heuristic.

The [local ledger check](docs/screenshots/current/08-blockchain-local-verify.png) covered Genesis and one Org 1 block in memory. It cannot establish that this particular alert was included or that a second peer agreed.

## How it works

```mermaid
flowchart TD
    R["CSV replay"] -->|Signed readings| A["FastAPI · Org 1"]
    U["React and Vite"] <-->|Login and HTTP polling| A
    A -->|Device window| M["PyTorch LSTM"]
    M -->|Score and flag| A
    A <-->|Accounts, readings and alerts| D[("MongoDB")]
    A -->|Eligible anomaly batches| L["Org 1 ledger writer"]
    L -->|Signed blocks| D
    L <-->|Optional endorsement| P["Org 2 peer"]
    P --> S[("PostgreSQL")]
```

- **React and Vite** let you filter the fleet, inspect readings in History and verify the ledger. Each tab keeps its own access token, profile and preferences.
- **FastAPI** validates signed input and builds a 30-reading window per device. The LSTM reconstructs temperature, vibration, energy, average current, average voltage and pressure. The score adds a range penalty to the latest reading’s mean squared reconstruction error.
- **Org 1** stores readings in MongoDB when connected, signs eligible batches with Ed25519 and links blocks with SHA-256. **Org 2** can countersign and store its copy in PostgreSQL. The verifier reports local integrity and peer agreement separately. The Hyperledger Fabric files are historical references.

See the [source map](docs/architecture.md#source-map), [deployment guide](docs/deployment.md) and [Org 2 setup](deployment/org2-audit-peer/README.md). Public [API health](https://depin-guard-backend-nsvs.onrender.com/health) and [peer health](https://depin-guard-org2-mohit-singhs-projects-390800f1.vercel.app/health) endpoints do not verify a ledger.

## Run locally

Use Python 3.11, Node.js (CI uses 20) and npm. Data and trained weights are included. The [two-terminal guide](docs/reproduction.md) has complete PowerShell and POSIX commands.

1. Clone the repository and activate a fresh Python environment. From the root run `python -m pip install -r backend/requirements.txt pytest httpx`.
2. Copy `.env.example` to a new `.env`. Use the [local settings](docs/reproduction.md#terminal-1--configure-the-api) for independent secrets, development signup and an empty gateway. Use an isolated local MongoDB instance or the volatile fallback.
3. Start the API with `python -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000`.
4. In another terminal enter `frontend/`. Set `VITE_API_URL` and `VITE_AUTH_URL` to `http://127.0.0.1:8000` in that shell. Run `npm ci`, then `npm run dev -- --host 127.0.0.1 --strictPort`.
5. Open `http://127.0.0.1:5173/` and choose **View Read-Only Demo**, or open `/signup` to register and sign in when `ALLOW_PUBLIC_SIGNUP=true`. With a local account, inspect a flag in **History**, then select **Blockchain → Verify Ledger Integrity**.

## What the model detected

The LSTM learned to reconstruct windows of readings labeled normal. Historical validation scored the last reading of **3,426 overlapping windows**. Of 735 positive endpoints, the model found 132 and **missed 603**. It also raised 126 false alarms. That leaves just six more correct decisions than always predicting normal.

| Accuracy | Always-normal accuracy | Precision | Recall | F1 | False-positive rate |
|---:|---:|---:|---:|---:|---:|
| 78.72% | 78.55% | 51.16% | 17.96% | 26.59% | 4.68% (126/2,691) |

The pipeline pairs September sensor readings (30 s intervals) with January PLC records (12 s intervals) **by row position**. The target combines sensor flags and emergency stops from unrelated sources. The low recall limits the detector’s usefulness even on this artificial stream.

A separate injection check on **200 constructed examples** (150 normal and 50 perturbed) reached **94.00% accuracy**, **83.93% precision**, **94.00% recall**, and **88.68% F1**. The unsupervised 95th-percentile MSE threshold (`0.163046`) keeps false alarms at `4.68%` and catches large injected sensor spikes cleanly, while missing subtle low-magnitude anomalies in held-out telemetry. Neither exercise establishes industrial effectiveness. Alerts are advisory and cannot establish safety, root cause or sabotage. The [evaluation report](docs/reports/ai_evaluation.md) explains the split, equations and confusion matrix.

## Offline research

**DeviceGCN** is a historical pure-PyTorch experiment that treated consecutive rows as graph nodes. It runs offline only.

- **Sensor data and SKAB.** A simple range rule held its own against reconstruction on ten-channel validation. On the SKAB pump testbed, better ranking did not guarantee better alerts at a training-derived cutoff. [Compare thresholds, errors and coverage](docs/reports/ai_evaluation.md#when-did-simple-rules-compete-with-lstms).
- **Virtual factory.** The [component comparison](docs/reports/ai_evaluation.md#why-mix-rules-and-neural-detectors) explains why rules were retained for three components. [Correcting the incident labels](docs/reports/ai_evaluation.md#do-two-simulated-components-share-an-incident) changed which alarms counted as related.

The [published studies](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/README.md) are separate from the application. [Inspect the frozen result files](https://github.com/MohitSingh-2335/DePIN-Guard/tree/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results) or [check what reproduction requires](docs/reports/ai_evaluation.md#what-can-i-reproduce).

With [timestamp-specific labels](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_attribution_v2_summary.json), the [corrected comparison](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_corrected_correlation_results.json) found that a non-graph neural network achieved higher pair F1 than a rule based on direct connections but produced more false alert episodes per simulated hour. These findings apply to synthetic validation. The [relational GNN and no-edge comparison](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/GNN_CONTRACT.md) remains an unimplemented design.

## Verification and limits

On 28 December 2026, all [61 Python tests and 20 Node scenarios](docs/reproduction.md#application-checks) passed locally with the AI dependencies installed. The [two-tab regression](frontend/tests/test_two_tab_isolation.mjs#L100-L155) simulates reopening Settings after another account signs in. It checks that the first tab retains its identity and that a late response cannot replace a newer session. Compilation, frontend build and lint passed. [GitHub Actions](https://github.com/MohitSingh-2335/DePIN-Guard/actions/workflows/ci.yml) runs the three Node suites after `npm ci`. The backend-only install can skip the scaler parity test.

- The verified local walkthrough used volatile storage. Dashboard labels can overstate persistence, peer reachability and replay timing. Empty alert lists can coexist with flags in History. The [gallery notes](docs/screenshots/current/README.md#reading-the-evidence) explain the discrepancies.
- Replay, model buffers and ledger coordination are process-local. Deploy one API instance with one worker. A peer commit and a local write can diverge and require manual reconciliation.
- Backend Docker image (`backend/Dockerfile`) verified locally (`APP_ENV=dev`); full multi-container Compose stack and durable local MongoDB remain unverified. Previously reported dependency advisories and frontend layout and labeling improvements remain open.

See the [changelog](CHANGELOG.md) and [historical incident reports](docs/incidents/) for the engineering history.

## Contributors and licensing

The original capstone team had overlapping roles. **Mohit Singh** led AI/ML, **Priyanshu Sahu** worked on the backend and blockchain, **Prateek Kumar Singh** on authentication and security, and **Vineet Singh** on the frontend and IoT. Mohit continued maintaining the project after the capstone, with AI assistance for engineering, testing and documentation.

Follow the work through [API and ledger hardening](https://github.com/MohitSingh-2335/DePIN-Guard/pull/3), [runtime simplification](https://github.com/MohitSingh-2335/DePIN-Guard/pull/4), [account and data corrections](https://github.com/MohitSingh-2335/DePIN-Guard/pull/5) and [documentation and CI](https://github.com/MohitSingh-2335/DePIN-Guard/pull/6). The separate research history includes [timestamp-specific attribution](https://github.com/MohitSingh-2335/DePIN-Guard/commit/b676502c85068f3a728b3502ce747151e0415b40) and [regression tests for the correction](https://github.com/MohitSingh-2335/DePIN-Guard/commit/7f6779db81eef3d0deef05030a895b5c94a88611).

The [MIT license](LICENSE) covers project code. The replay uses datasets credited to Munawar Abbas and Ra'uf Fauzan Rambe. Both Kaggle listings specify Apache 2.0. The [data card](docs/data-card.md) links the sources and explains their terms, units and preprocessing.
