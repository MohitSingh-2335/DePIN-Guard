# DePIN-Guard — Industrial IoT Anomaly Detection & Signed Audit Log

IIoT telemetry replay, 6-channel PyTorch LSTM Autoencoder anomaly detection, and a two-service Ed25519 + SHA-256 append-only audit log backed by MongoDB Atlas and a separate Vercel / Neon PostgreSQL peer service.

[![Live Demo](https://img.shields.io/badge/Demo-Live_Vercel_App-0ea5e9?style=flat-square)](https://frontend-zeta-seven-1vermysdae.vercel.app/)
[![Backend Health](https://img.shields.io/badge/API-Render_Free_Tier-10b981?style=flat-square)](https://depin-guard-backend-nsvs.onrender.com/health)
[![CI Pipeline](https://github.com/MohitSingh-2335/DePIN-Guard/actions/workflows/ci.yml/badge.svg)](https://github.com/MohitSingh-2335/DePIN-Guard/actions/workflows/ci.yml)
[![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![PyTorch](https://img.shields.io/badge/PyTorch-CPU_Optimized-EE4C2C?style=flat-square&logo=pytorch&logoColor=white)](https://pytorch.org/)
[![React 18](https://img.shields.io/badge/Frontend-React_18_%7C_Vite-61DAFB?style=flat-square&logo=react&logoColor=black)](https://react.dev/)

**Live Dashboard:** [`https://frontend-zeta-seven-1vermysdae.vercel.app`](https://frontend-zeta-seven-1vermysdae.vercel.app/) · **API Base:** [`https://depin-guard-backend-nsvs.onrender.com`](https://depin-guard-backend-nsvs.onrender.com/health) · **Org 2 Peer:** [`depin-guard-org2`](https://depin-guard-org2-mohit-singhs-projects-390800f1.vercel.app/health) · **Maintainer:** Mohit Singh

![Live Stream Preview](docs/screenshots/00-live-stream.gif)

*Screenshots:* [Login](docs/screenshots/01-login.png) · [Fleet Overview](docs/screenshots/02-fleet-overview.png) · [Waveforms](docs/screenshots/03-production-line.png) · [Anomaly Alerts](docs/screenshots/04-anomaly-alert.png) · [Ledger Explorer](docs/screenshots/05-ledger-proof.png) · [AI Analysis](docs/screenshots/06-ai-analysis.png) · [Mobile View](docs/screenshots/07-mobile.png)

---

## 1. Architecture & Data Flow

```mermaid
flowchart LR
    Data["CSV Replay Datasets (data/)\n172,800 Sensor + 100,000 PLC Rows"] --> Ingest["Edge Feeder / Ingestor\n33 Simulated Nodes · 6 Channels · HMAC-SHA256"]
    Ingest --> API["FastAPI Backend (backend/main.py)\nSlowAPI · Pydantic v2 · JWT Access Only · RBAC"]
    API --> LSTM["PyTorch 6-Ch LSTM Autoencoder\n20,160 params · 30-Step Window · Threshold 0.163046"]
    LSTM --> DB["MongoDB Atlas M0 (Org 1)\nsensor_data · fraud_alerts · blockchain_blocks"]
    LSTM --> Peer["Org 2 Peer (Vercel FastAPI + Neon PostgreSQL)\nEd25519 Dual-Signed Append-Only Triggers"]
    DB --> UI["React 18 + Vite Dashboard (Vercel)\nWebSocket /ws/live?token=... · /api/blockchain/verify"]
```

- **Datasets:** `data/sensor_data.csv` (10 sensors, `2026-09-01` to `2026-09-06`) positionally joined with `data/plc_industrial_control_dataset (1).csv` (no timestamp column). Details and caveats in [`docs/data-card.md`](docs/data-card.md).
- **Security Controls:** Access-only JWTs (`type="access"`), `admin` role checks on `/api/data/reset` and `/api/data/export`, canonical full-payload HMAC-SHA256 across all 6 channels on every ingestion path (including internal feeder), authenticated WebSocket handshake, fail-closed Ed25519/API-key checks outside `APP_ENV=dev`, and explicit CORS allowlist (no wildcard `*.vercel.app`).
- **Role & Ownership:** 4-person college capstone team (Team Lead & AI Layer: LSTM Autoencoder, DeviceGCN, dataset pipeline), then maintained solo (API security hardening, unified stats, 2-service signed audit log, tests, and React honesty fixes). *Teammates built reference Go chaincode (Priyanshu Sahu), initial React views (Vineet Singh), and initial auth routes (Prateek).*

### Scope & Reports
- **Included:** 33-node simulated dashboard replay, 6-channel PyTorch LSTM Autoencoder (plus offline/experimental `DeviceGCN` snapshots), MongoDB persistence, 2-service Ed25519 + SHA-256 audit log (Org 2 PostgreSQL triggers block `UPDATE`/`DELETE`), and `34` automated offline tests.
- **Excluded:** Physical PLC hardware, MQTT broker, deployed Hyperledger Fabric network (`blockchain/` is reference code only), and per-machine adaptive thresholds.
- **Reports:** [`Data Card`](docs/data-card.md) · [`AI Evaluation Report`](docs/reports/ai_evaluation.md) · [`Neon Compute & Batching Incident`](docs/incidents/2026-12-17-neon-compute-and-batch-anchoring.md) · [`Consortium Ledger Incident`](docs/incidents/2026-12-08-consortium-ledger-and-hydration-fix.md) · [`Security & Threshold Incident`](docs/incidents/2026-12-04-security-and-threshold-alignment.md) · [`CHANGELOG.md`](CHANGELOG.md).

---

## 2. Verified Model & Test Results

| Benchmark / Check | Scope & Split | Result | Source / Command |
|---|---|---|---:|
| **6-Ch LSTM Autoencoder** | Held-out 20% split (`3,426` sequences; threshold `0.163046`) | `78.72%` Acc (vs `78.55%` majority) · `51.16%` Prec · `17.96%` Rec · `26.59%` F1 | [`ai-service/metrics.json`](ai-service/metrics.json) |
| **6-Ch LSTM (Fault Injection)** | `200` samples (`150` normal + `50` synthetic spikes; raw & serving formula) | `94.00%` Acc · `83.93%` Prec · `94.00%` Rec (`TP=47, FP=9`) | [`ai-service/validate_retrained_model.py`](ai-service/validate_retrained_model.py) |
| **DeviceGCN (33 Nodes, Offline)** | Held-out 20% snapshots (`3,465` nodes; `146` params) | `89.61%` Acc · `86.29%` Prec · `61.13%` Rec · `71.56%` F1 | [`ai-service/validate_retrained_model.py`](ai-service/validate_retrained_model.py) |
| **Automated Test Suite** | AI parity/fail-loud, RBAC, HMAC, WS auth, CORS, 2-service ledger & tamper checks | `34 passed` (`2` Starlette warnings) | [`tests/`](tests/) (`pytest tests/ -v`) |
| **Frontend Lint & Build** | ESLint baseline rules + Vite production bundle | Exit `0` (`770` modules) | `cd frontend && npm run lint && npm run build` |

---

## 3. Quick Start & Repository Layout

```bash
git clone https://github.com/MohitSingh-2335/DePIN-Guard.git
cd DePIN-Guard
cp .env.example .env                 # Add MONGODB_URI, JWT_SECRET_KEY, DEPIN_API_KEY (APP_ENV=dev for local keys)

pip install -r backend/requirements.txt pytest httpx
pytest tests/ -v                     # 34 offline unit, security, and audit-log tests

# Optional: offline training / model validation (adds pandas, scikit-learn, joblib)
pip install -r ai-service/requirements.txt
python ai-service/validate_retrained_model.py

cd backend && uvicorn main:app --host 0.0.0.0 --port 8000
# In a second terminal:
cd frontend && npm install && npm run dev
```

```text
DePIN-Guard/
├── README.md                        # Overview, verified benchmarks & report links
├── CHANGELOG.md                     # Version history (v1.0.0 -> v1.4.0)
├── LICENSE                          # MIT License
├── .env.example                     # Root environment variable template
├── docker-compose.yml / run.py      # Multi-container and local dev runners
├── ai-service/                      # LSTM Autoencoder, offline DeviceGCN, scalers & validation
├── backend/                         # FastAPI service, Ed25519 ledger, AI engine, routes
├── blockchain/                      # Reference Hyperledger Fabric v2.5 Go chaincode (not deployed)
├── data/                            # Dual industrial CSV datasets
├── deployment/hf-fabric-space/      # Org 2 peer service (Vercel FastAPI + Neon PostgreSQL)
├── docs/                            # Data card, AI report, incident notes & UI screenshots
├── frontend/                        # React 18 + Vite dashboard (Vercel)
├── iot/data_ingestor.py             # Standalone HMAC-signed telemetry streamer
└── tests/                           # Pytest suite (AI, API security, audit log, ingestor)
```

---

## 4. Known Limitations & License

- **Dataset & Model Limits:** `plc_industrial_control_dataset (1).csv` has no timestamp column and is aligned by row position. A single shared MSE threshold (`0.163046`) keeps gradual-drift recall at `17.96%` (`+0.17%` accuracy over majority baseline); synthetic spike recall (`94.00%`) is not field accuracy.
- **Audit Log vs Hyperledger Fabric:** The live free-tier stack runs a two-service Ed25519 + SHA-256 append-only audit log (`ManufacturerMSP` Render/MongoDB Atlas + `MaintenanceMSP` Vercel/Neon PostgreSQL), not full multi-container Hyperledger Fabric orderers.

Licensed under the [MIT License](LICENSE). Contact: `2335mohitsingh@gmail.com` · [GitHub](https://github.com/MohitSingh-2335) · [LinkedIn](https://www.linkedin.com/in/mohit-singh-172548253/)
