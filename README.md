# DePIN-Guard — Industrial IoT Anomaly Detection & Audit Ledger

Real-time IIoT sensor monitoring, 6-channel PyTorch anomaly detection, and dual-organization Ed25519 + SHA-256 audit logging backed by MongoDB Atlas and a separate Vercel / Neon PostgreSQL peer node.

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
    Data["Dual CSV Datasets (data/)\n172,800 Sensor + 100,000 PLC Rows"] --> Ingest["Edge Feeder / Ingestor\n33 Machines · 6 Channels · HMAC-SHA256"]
    Ingest --> API["FastAPI Backend (backend/main.py)\nSlowAPI 60/min · Pydantic v2 · JWT"]
    API --> LSTM["PyTorch 6-Ch LSTM Autoencoder\n30-Step Window · Threshold 0.163046"]
    API --> GNN["PyTorch DeviceGCN\n33-Node Factory Topology"]
    LSTM --> DB["MongoDB Atlas M0 (ManufacturerMSP)\nsensor_data · fraud_alerts · blockchain_blocks"]
    LSTM --> Fabric["MaintenanceMSP Peer (Vercel FastAPI + Neon PostgreSQL)\n2-Org Ed25519 Endorsement + Append-Only Chain"]
    DB --> UI["React 18 + Vite Dashboard (Vercel)\nWebSocket /ws/live · Verify /api/blockchain/verify"]
```

- **Datasets Fused:** `data/sensor_data.csv` (Temperature, Vibration, Energy Consumption, 3-phase Current/Voltage) + `data/plc_industrial_control_dataset (1).csv` (Hydraulic Pressure, `emergency_stop`).
- **Security Controls:** Browser UI authenticates via JWT Bearer tokens; edge telemetry ingestion (`iot/data_ingestor.py`) enforces `X-API-Key` + HMAC-SHA256 signatures, 24h timestamp freshness, SlowAPI `60/min` rate limiting, and Pydantic v2 validation.
- **Role & Ownership:** Built in a 4-person college capstone team (Team Lead & AI Layer: LSTM Autoencoder, DeviceGCN, dataset fusion), then maintained solo (unified FastAPI canonical stats, autonomous feeder, security hardening, and React dashboard fixes). *Teammates built initial Fabric Go chaincode (Priyanshu Sahu), initial React views (Vineet Singh), and auth routes (Prateek).*

### Scope & Documentation Index
- **Included:** 33-machine industrial SCADA monitoring, 6-channel PyTorch LSTM + DeviceGCN scoring, MongoDB Atlas persistence, 2-Org Ed25519 consortium ledger (`ManufacturerMSP` + `MaintenanceMSP` with SHA-256 fallback), and 17 automated tests.
- **Excluded:** Physical PLC hardware streaming, hardware MQTT broker, multi-container Docker Fabric orderers, and per-machine adaptive anomaly thresholds.
- **Reports:** [`AI Evaluation Report`](docs/reports/ai_evaluation.md) · [`Neon Compute & Batching Incident`](docs/incidents/2026-12-17-neon-compute-and-batch-anchoring.md) · [`Consortium Ledger & Hydration Incident`](docs/incidents/2026-12-08-consortium-ledger-and-hydration-fix.md) · [`Security & Threshold Incident`](docs/incidents/2026-12-04-security-and-threshold-alignment.md) · [`CHANGELOG.md`](CHANGELOG.md).

---

## 2. Verified Model & Test Results

| Benchmark / Check | Scope & Split | Result | Source / Command |
|---|---|---|---:|
| **6-Ch LSTM Autoencoder** | Held-out 20% split (`3,426` sequences; threshold `0.163046`) | `78.72%` Acc · `51.16%` Prec · `17.96%` Rec · `26.59%` F1 | [`ai-service/metrics.json`](ai-service/metrics.json) |
| **6-Ch LSTM (Fault Injection)** | `200` samples (`150` normal + `50` synthetic spikes) | `94.00%` Acc · `83.93%` Prec · `94.00%` Rec (`TP=47, FP=9`) | [`ai-service/validate_retrained_model.py`](ai-service/validate_retrained_model.py) |
| **DeviceGCN (33 Nodes)** | Held-out 20% graph snapshots (`3,465` nodes) | `89.61%` Acc · `86.29%` Prec · `61.13%` Rec · `71.56%` F1 | [`ai-service/validate_retrained_model.py`](ai-service/validate_retrained_model.py) |
| **Automated Test Suite** | AI engine, GNN scheduler, JWT/HMAC/SlowAPI, 2-org ledger & batch tamper checks | `17 passed` (offline MongoDB & SQLite peer) | [`tests/`](tests/) (`pytest tests/ -v`) |

- **Documentation & Reports:** [`AI Evaluation Report`](docs/reports/ai_evaluation.md) · [`Neon Compute & Batching Incident`](docs/incidents/2026-12-17-neon-compute-and-batch-anchoring.md) · [`Consortium Ledger & Hydration Incident`](docs/incidents/2026-12-08-consortium-ledger-and-hydration-fix.md) · [`Security & Threshold Incident`](docs/incidents/2026-12-04-security-and-threshold-alignment.md) · [`CHANGELOG.md`](CHANGELOG.md)

---

## 3. Quick Start & Repository Layout

### Local Setup & Verification
```bash
git clone https://github.com/MohitSingh-2335/DePIN-Guard.git
cd DePIN-Guard
cp .env.example .env                 # Add MONGODB_URI, JWT_SECRET_KEY, and DEPIN_API_KEY

pip install -r backend/requirements.txt pytest httpx
pytest tests/ -v                     # 17 unit, security, and consortium ledger tests
python ai-service/validate_retrained_model.py

cd backend && uvicorn main:app --host 0.0.0.0 --port 8000
# In a second terminal:
cd frontend && npm install && npm run dev
```

### Structure
```text
DePIN-Guard/
├── README.md                        # Overview, benchmarks & report links
├── CHANGELOG.md                     # Version history (v1.0.0 -> v1.2.0)
├── LICENSE                          # MIT License
├── .env.example                     # Root environment variable template
├── docker-compose.yml / run.py      # Multi-container and local dev runners
├── ai-service/                      # LSTM Autoencoder, DeviceGCN, scalers & validation
├── backend/                         # FastAPI service, Ed25519 ledger, AI engine, routes
├── blockchain/                      # Reference Hyperledger Fabric v2.5 Go chaincode & configs
├── data/                            # Dual industrial CSV datasets
├── deployment/hf-fabric-space/      # Org 2 MaintenanceMSP peer (Vercel FastAPI + PostgreSQL)
├── docs/                            # AI report, incident notes & UI screenshots
├── frontend/                        # React 18 + Vite dashboard (Vercel)
├── iot/data_ingestor.py             # Standalone HMAC-signed telemetry streamer
└── tests/                           # Pytest suite (AI, API security, 2-org ledger, ingestor)
```

---

## 4. Known Limitations & License

- **Single Shared Threshold:** All 33 machines use one MSE threshold (`0.163046`), which keeps gradual drift recall at `17.96%` on raw held-out logs compared to `94.00%` on large spikes; per-machine calibration is not yet implemented.
- **Consortium Model & Free-Tier Hosting:** Live deployment replays historical CSV streams rather than physical PLCs, keeps Render active via HTTP health checks, and implements a lightweight 2-org Ed25519 + SHA-256 consortium (`ManufacturerMSP` on Render/MongoDB Atlas + `MaintenanceMSP` on Vercel/Neon PostgreSQL, matching `blockchain/chaincode-go/chaincode/smartcontract.go`) instead of full Hyperledger Fabric Docker containers (which exceed free-tier RAM), falling back cleanly to Org 1 signed blocks if Org 2 is unreachable.

Licensed under the [MIT License](LICENSE). Contact: `2335mohitsingh@gmail.com` · [GitHub](https://github.com/MohitSingh-2335) · [LinkedIn](https://www.linkedin.com/in/mohit-singh-172548253/)
