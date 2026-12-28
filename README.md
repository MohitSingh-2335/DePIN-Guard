# DePIN-Guard

Industrial IoT telemetry monitoring with a 6-channel PyTorch LSTM Autoencoder and a two-service Ed25519 + SHA-256 append-only audit log backed by MongoDB Atlas and Neon PostgreSQL.

[![Live Dashboard](https://img.shields.io/badge/Dashboard-Vercel-0ea5e9?style=flat-square)](https://frontend-zeta-seven-1vermysdae.vercel.app/)
[![Backend API](https://img.shields.io/badge/API-Render-10b981?style=flat-square)](https://depin-guard-backend-nsvs.onrender.com/health)
[![CI Pipeline](https://github.com/MohitSingh-2335/DePIN-Guard/actions/workflows/ci.yml/badge.svg)](https://github.com/MohitSingh-2335/DePIN-Guard/actions/workflows/ci.yml)
[![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![PyTorch](https://img.shields.io/badge/PyTorch-CPU-EE4C2C?style=flat-square&logo=pytorch&logoColor=white)](https://pytorch.org/)
[![React 18](https://img.shields.io/badge/Frontend-React_18-61DAFB?style=flat-square&logo=react&logoColor=black)](https://react.dev/)

[Live Dashboard](https://frontend-zeta-seven-1vermysdae.vercel.app/) · [Backend API](https://depin-guard-backend-nsvs.onrender.com/health) · [Org 2 Peer](https://depin-guard-org2-mohit-singhs-projects-390800f1.vercel.app/health)

![Live Stream Preview](docs/screenshots/00-live-stream.gif)

*Screenshots (captured prior to v1.4.0 UI label updates):* [Login](docs/screenshots/01-login.png) · [Fleet](docs/screenshots/02-fleet-overview.png) · [Waveforms](docs/screenshots/03-production-line.png) · [Alerts](docs/screenshots/04-anomaly-alert.png) · [Audit Log](docs/screenshots/05-ledger-proof.png) · [AI Analysis](docs/screenshots/06-ai-analysis.png) · [Mobile](docs/screenshots/07-mobile.png)

---

## Architecture

```mermaid
flowchart LR
    Data["CSV Replay Data"] --> Ingest["HMAC-Signed Ingestion"]
    Ingest --> API["FastAPI Backend (Org 1)"]
    API --> LSTM["PyTorch LSTM Autoencoder"]
    LSTM --> Mongo["MongoDB Atlas"]
    LSTM --> Org2["Org 2 Peer (Vercel + Neon PG)"]
    Mongo --> UI["React + Vite Dashboard"]
```

For component responsibilities, security boundaries, database triggers, and the repository code map, see [Architecture](docs/architecture.md).

---

## Results

| Check | Scope | Result | Details |
|---|---|---|---|
| **6-Channel LSTM Autoencoder** | Held-out 20% split (`3,426` sequences) | `78.72%` acc (`78.55%` majority baseline) · `51.16%` prec · `17.96%` rec · `26.59%` F1 · `603` FN | [AI Evaluation](docs/reports/ai_evaluation.md) |
| **Automated Tests** | Auth, RBAC, HMAC, replay, bounds, WebSocket, CORS, audit log, AI, runtime checks | `41 passed` | `pytest tests/ -v` |
| **Frontend Build & Lint** | ESLint + Vite production bundle | Passing (`770` modules) | `npm run lint && npm run build` |

---

## Quick Start

```bash
git clone https://github.com/MohitSingh-2335/DePIN-Guard.git
cd DePIN-Guard
cp .env.example .env

pip install -r backend/requirements.txt pytest httpx
pytest tests/ -v

cd backend && uvicorn main:app --host 0.0.0.0 --port 8000
cd frontend && npm install && npm run dev
```

For optional model evaluation, install `ai-service/requirements.txt` and run `python ai-service/evaluate_models.py`.

---

## Documentation

- [Architecture & Code Map](docs/architecture.md)
- [Data Card](docs/data-card.md)
- [AI Evaluation Report](docs/reports/ai_evaluation.md)
- [Changelog](CHANGELOG.md)
- Incident Reports: [2026-12-26 Production Ops Closure](docs/incidents/2026-12-26-production-ops-and-least-privilege-verification.md) · [2026-12-23 PR #3 Security & Ledger Hardening](docs/incidents/2026-12-23-pr3-security-and-ledger-hardening.md) · [2026-12-22 Security & Audit Hardening](docs/incidents/2026-12-22-audit-hardening-and-honesty-fixes.md) · [2026-12-17 Neon Compute & Batching](docs/incidents/2026-12-17-neon-compute-and-batch-anchoring.md) · [2026-12-08 Audit Log & Hydration](docs/incidents/2026-12-08-consortium-ledger-and-hydration-fix.md) · [2026-12-04 Security & Threshold](docs/incidents/2026-12-04-security-and-threshold-alignment.md)

---

## Limitations

- **Data alignment:** The [legacy replay](docs/data-card.md) pairs two simulated CSVs by row position. Sensor timestamps are in September 2026 (30 s, timezone unspecified). PLC `process_time` is in January 2026 (12 s, UTC+07:00). The 33 machine identities are simulated. The [published offline experiments](https://github.com/MohitSingh-2335/DePIN-Guard/blob/f5173b8844d1a4c703e38ab55c7bde63e93f3733/ai-service/experiments/README.md) evaluate datasets separately.
- **Model recall:** The shared `0.163046` threshold missed 603 of 735 positive validation windows. Recall was `17.96%` across the combined labels, with `78.72%` accuracy against an always-normal baseline of `78.55%`.
- **Audit Log Design:** Uses two-service Ed25519 signatures and SHA-256 hash chaining rather than a deployed Hyperledger Fabric network; Org 2 runs under least-privilege Neon role `depin_org2_writer` (`SELECT, INSERT` only, `ORG2_SKIP_DDL=true`, `ALLOW_PRODUCTION_RESET=false`) alongside append-only row triggers, and reference Go chaincode remains in `blockchain/` for documentation.

---

## Ownership & License

Built in a 4-person college capstone team (Team Lead & AI Layer), then refactored and hardened solo. Licensed under the [MIT License](LICENSE).

Contact: `2335mohitsingh@gmail.com` · [GitHub](https://github.com/MohitSingh-2335) · [LinkedIn](https://www.linkedin.com/in/mohit-singh-172548253/)
