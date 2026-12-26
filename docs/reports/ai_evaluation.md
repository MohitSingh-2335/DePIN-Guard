# DePIN-Guard AI Evaluation Report

## Question
How well do the 6-channel PyTorch LSTM Autoencoder and 2-layer DeviceGCN classify anomalies on held-out industrial sensor data, how do they compare against a majority-class baseline, and what are the dataset limitations?

## Setup
- **Datasets:** `data/sensor_data.csv` (`172,800` rows / `17,280` timestamps, naive `Sep 2026`, `30s`) positionally joined with the first `17,280` rows of `data/plc_industrial_control_dataset.csv` (`process_time` in `UTC+07:00`, `Jan 2026`, `12s` — 8 months earlier and `2.5x` faster), yielding `4,021 / 17,280` (`23.27%`) combined anomaly labels. Both are synthetic/simulated Kaggle CSVs; see [`docs/data-card.md`](../data-card.md). *(Historical note, `2026-12-26`: earlier wording calling the PLC file "un-timestamped" was incorrect.)*
- **Models (exact parameter counts verified directly from PyTorch modules):**
  - `ai-service/lstm_autoencoder.pth`: **`20,160` parameters** (`input_dim=6`, `hidden_dim=64`, 30-step sliding window, `MinMaxScaler` exported to `ai-service/scaler_params.json`, threshold `0.163046` from 95th percentile training loss).
  - `ai-service/gnn_model.pth`: **`146` parameters** (`DeviceGCN(6, 16, 2)`, 33-node adjacency graph built over consecutive 33-row snapshots).
- **Split:** Chronological first 80% train / final 20% held-out validation (`ai-service/train_lstm.py`, `ai-service/train_gnn.py`).
- **Scoring Formula Alignment:** `backend/ai_engine.py` now matches `train_lstm.py` and `evaluate_models.py` (`step_mse + bound_dev * threshold * 2.0`).

## Results

| Model / Benchmark | Dataset & Split | Accuracy | Majority Baseline | Precision | Recall | F1 |
|---|---|---:|---:|---:|---:|---:|
| **6-Ch LSTM Autoencoder** | Held-out 20% split (`3,426` seqs: `TP=132, FP=126, TN=2565, FN=603`) | `78.72%` | `78.55%` | `51.16%` | `17.96%` | `26.59%` |
| **6-Ch LSTM Autoencoder** | Synthetic injection (`200` samples: `150` normal + `50` spikes, raw MSE and serving formula identical) | `94.00%` | — | `83.93%` | `94.00%` | `88.68%` |
| **DeviceGCN (33 Nodes)** | Held-out 20% snapshots (`3,465` node labels via `evaluate_models.py`) | `89.61%` | — | `86.29%` | `61.13%` | `71.56%` |
| **DeviceGCN (33 Nodes)** | Training artifact record (`ai-service/metrics.json`) | `89.52%` | — | `85.93%` | `61.00%` | `71.35%` |

- On the held-out CSV split, the LSTM Autoencoder beats an always-normal majority baseline by only **`+0.17%`** accuracy (`78.72%` vs `78.55%`) because gradual drift stays close to the single shared `0.163046` cutoff (`17.96%` recall).
- On sharp synthetic amplitude spikes (`1.5–2.0x` scaled shifts), both raw MSE and the serving penalty formula score `TP=47, FP=9, TN=141, FN=3` (`94.00%` accuracy / `94.00%` recall).

## Verification & Known Limitations
- Verified by running `python ai-service/evaluate_models.py` and `pytest tests/test_ai_engine.py` on `2026-12-22`.
- **Known Limitations:** Synthetic spike checks must not be cited as field failure accuracy; `sensor_data.csv` (`Sep 2026`, naive `30s`) and `plc_industrial_control_dataset.csv` (`Jan 2026`, `UTC+07:00`, `12s`) are unrelated synthetic datasets joined by row position for the legacy demo only; `DeviceGCN` treats 33 consecutive rows as 33 simultaneous machines and does not use `torch-geometric`.

## Preserved Offline DeviceGCN Reference & Discrepancy Analysis
- **Actual Architecture (`ai-service/gnn_model.py`):** Custom pure-PyTorch 2-layer Kipf & Welling `GraphConvolution` (`nn.Linear` + `torch.matmul(adj_norm, support)`), `DeviceGCN(6, 16, 2)` (`146` parameters), with dense symmetric normalized adjacency ($D^{-1/2} A D^{-1/2}$). **Does not use PyTorch Geometric (`torch_geometric`).**
- **Historical Backend Integration:** Prior to PR #4, `backend/main.py` loaded `ai-service/gnn_model.pth` and ran `run_gnn_analysis()` every 5 minutes via `APScheduler`. PR #4 retired only the runtime scheduler integration (to fix the background `deque` race `DG-19` and keep live runtime claims accurate). All source files, scripts, saved checkpoint (`ai-service/gnn_model.pth`), `ai-service/metrics.json`, and offline tests remain preserved.
- **Exact Cause of `89.52%` vs `89.61%`:** `ai-service/train_gnn.py` leaves 5 channels unrounded (rounding only `Energy_Consumption`), yielding `TP=452, FP=74, TN=2650, FN=289` (`89.52%` acc, `85.93%` prec, `61.00%` rec, `71.35%` F1, matching `ai-service/metrics.json`). `ai-service/evaluate_models.py` rounds `temp`/`vib`/`pwr`/`voltage`/`pressure` to 2 decimals and `current_avg` to 3 decimals (max scaled diff `0.001767`), flipping `3 / 3,465` borderline predictions (`TP=453, FP=72, TN=2652, FN=288`, `89.61%` acc, `71.56%` F1). `float64 -> float32` scaling caused `0` flips.
- **Additional Caveats:** The `3,465` test nodes are `105` non-overlapping 33-row windows of one single row-joined stream (`rows 13,794..17,258`). `scaler.save` was fit on normal rows inside `0..13,823`, overlapping `30` rows (`13,794..13,823`) of test snapshot `418`; excluding snapshot `418` (`3,432` rows) gives `89.51%` acc / `71.38%` F1. A zero-ML `pressure < 19.47` rule gives `85.11%` acc / `46.58%` F1 (`TP=225, FP=0`) on the same rows.

## Reproducible Offline DeviceGCN Demo Commands (No Retraining)
```bash
python ai-service/gnn_model.py
python ai-service/evaluate_models.py
pytest tests/test_ai_engine.py -v
```

## Future GNN Improvement Task (ML Roadmap)
Runtime `DeviceGCN` inference may only be reconsidered after all of the following are validated offline:
1. Acquire synchronized multi-device timestamped telemetry (replacing row-joined single-stream pseudo-nodes).
2. Construct physically meaningful inter-device graph edges grounded in real topology or measured correlations.
3. Unify rounding and preprocessing across training, evaluation, and ingestion scripts with fixed random seeds.
4. Enforce strictly leakage-free chronological train / validation / test splits (eliminating the `30`-row scaler overlap and gap-bridging windows).
5. Compare fairly against non-graph baselines (always-normal, range rules, and a freshly trained standalone MLP) before restoring runtime GNN inference.
