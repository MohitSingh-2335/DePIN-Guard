# DePIN-Guard — Industrial IoT Telemetry & Signed Audit-Log Prototype

An industrial telemetry monitoring prototype combining a 6-channel PyTorch LSTM Autoencoder experiment with a two-service Ed25519 + SHA-256 append-only audit log (MongoDB Atlas + Vercel / Neon PostgreSQL). **Not a deployed Hyperledger Fabric network and not a production-grade anomaly detector.**

> **Verification Status:** **Offline remediation verified; live deployment unverified.** All tests below ran locally on `fix/audit` without live credentials. Live cloud verification happens after merging and updating Render/Vercel settings.

[![CI Pipeline](https://github.com/MohitSingh-2335/DePIN-Guard/actions/workflows/ci.yml/badge.svg)](https://github.com/MohitSingh-2335/DePIN-Guard/actions/workflows/ci.yml)
[![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![PyTorch](https://img.shields.io/badge/PyTorch-CPU_Optimized-EE4C2C?style=flat-square&logo=pytorch&logoColor=white)](https://pytorch.org/)
[![React 18](https://img.shields.io/badge/Frontend-React_18_%7C_Vite-61DAFB?style=flat-square&logo=react&logoColor=black)](https://react.dev/)

**Live Links (pre-`fix/audit` deploy):** [Dashboard](https://frontend-zeta-seven-1vermysdae.vercel.app/) · [Backend API](https://depin-guard-backend-nsvs.onrender.com/health) · [Org 2 Peer](https://depin-guard-org2-mohit-singhs-projects-390800f1.vercel.app/health)

![Live Stream Preview](docs/screenshots/00-live-stream.gif)

*Screenshots:* [Login](docs/screenshots/01-login.png) · [Fleet Overview](docs/screenshots/02-fleet-overview.png) · [Waveforms](docs/screenshots/03-production-line.png) · [Anomaly Alerts](docs/screenshots/04-anomaly-alert.png) · [Audit-Log Explorer](docs/screenshots/05-ledger-proof.png) · [AI Analysis](docs/screenshots/06-ai-analysis.png) · [Mobile View](docs/screenshots/07-mobile.png)

---

## Architecture

```mermaid
flowchart LR
    CSV["Offline CSV Replay\n(sensor + un-timestamped PLC)"] --> Ingest["Signed Ingestion\nHMAC-SHA256 (6 channels)"]
    Ingest --> API["FastAPI Backend (Org 1)\nJWT access · RBAC · SlowAPI"]
    API --> LSTM["PyTorch LSTM Autoencoder\n20,160 params · threshold 0.163046"]
    LSTM --> DB["MongoDB Atlas M0\nTelemetry, alerts, audit chain"]
    LSTM --> Peer["Org 2 Peer (Vercel + Neon PG)\nEd25519 endorser · UPDATE/DELETE triggers"]
    DB --> UI["React + Vite Dashboard\nAuthenticated WS + verify view"]
```

*Note:* Reference Hyperledger Fabric Go files in `blockchain/` are **not** deployed. `DeviceGCN` (`146` params) is an offline snapshot experiment. Full component responsibilities, trust boundaries, and code map live in [`docs/architecture.md`](docs/architecture.md).

---

## Headline Results (Offline Evaluation)

| Check | Scope & Split | Result | Details |
|---|---|---|---|
| **6-Ch LSTM Autoencoder** | Held-out 20% split (`3,426` seqs) | **`78.72%` acc vs `78.55%` majority baseline** · `51.16%` prec · `17.96%` rec · `26.59%` F1 · `603` FN | [`docs/reports/ai_evaluation.md`](docs/reports/ai_evaluation.md) |
| **Offline Test Suite** | RBAC, JWT, HMAC, WS auth, CORS, audit-log tamper, AI parity/fail-loud | `34 passed` (`2` Starlette warnings) | `pytest tests/ -v` |
| **Frontend Lint & Build** | ESLint baseline rules + Vite bundle | Exit `0` (`770` modules) | `npm run lint && npm run build` |

The held-out LSTM result (`+0.17%` over always predicting normal, with `17.96%` recall and `603` false negatives) **does not demonstrate strong real-world anomaly detection yet**. A separate 200-sample synthetic-spike sanity check is recorded inside [`docs/reports/ai_evaluation.md`](docs/reports/ai_evaluation.md) and is not a field-accuracy metric.

---

## Quick Start (Local, Offline)

```bash
git clone https://github.com/MohitSingh-2335/DePIN-Guard.git
cd DePIN-Guard
cp .env.example .env    # Set APP_ENV=dev, MONGODB_URI, JWT_SECRET_KEY, DEPIN_API_KEY (never commit .env)

pip install -r backend/requirements.txt pytest httpx
pytest tests/ -v

# Optional: offline model evaluation (adds pandas, scikit-learn, joblib)
pip install -r ai-service/requirements.txt
python ai-service/evaluate_models.py

# Run locally (two terminals)
cd backend && uvicorn main:app --host 0.0.0.0 --port 8000
cd frontend && npm install && npm run dev
```

Required production env-var names (no values) and staged rollout order are documented in [`docs/architecture.md`](docs/architecture.md#4-deployment-topology--rollout-checklist-staged-free-tier).

---

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — component map, auth/signing boundaries, database triggers, and rollout checklist
- [`docs/data-card.md`](docs/data-card.md) — dataset schemas, row counts, timestamp availability, and label construction
- [`docs/reports/ai_evaluation.md`](docs/reports/ai_evaluation.md) — split setup, majority baseline, confusion counts, and synthetic check separation
- [`CHANGELOG.md`](CHANGELOG.md) — release history (`v1.0.0` → `v1.4.0`)
- Incidents: [`2026-12-17 Neon & Batching`](docs/incidents/2026-12-17-neon-compute-and-batch-anchoring.md) · [`2026-12-08 Audit Log & Hydration`](docs/incidents/2026-12-08-consortium-ledger-and-hydration-fix.md) · [`2026-12-04 Security & Threshold`](docs/incidents/2026-12-04-security-and-threshold-alignment.md)

---

## Known Limitations & Ownership

- **Dataset Alignment:** The PLC CSV has **no timestamp column** and is sliced by row position onto `sensor_data.csv`; this is not validated temporal alignment or real sensor fusion.
- **Simulated Fleet & Single Threshold:** The 33 dashboard devices are assigned round-robin during CSV replay and share one fixed threshold (`0.163046`).
- **Two-Service Audit Log (Not Fabric / Not Merkle Tree):** Uses Ed25519 signatures and SHA-256 hash chaining across two services rather than Hyperledger Fabric consensus. PostgreSQL `BEFORE UPDATE OR DELETE` triggers do not block `TRUNCATE`.
- **Ownership:** Built in a 4-person college capstone team (Team Lead & AI Layer), then refactored and hardened solo. Licensed under the [MIT License](LICENSE). Contact: `2335mohitsingh@gmail.com` · [GitHub](https://github.com/MohitSingh-2335) · [LinkedIn](https://www.linkedin.com/in/mohit-singh-172548253/)
