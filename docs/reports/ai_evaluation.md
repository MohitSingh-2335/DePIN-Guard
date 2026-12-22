# DePIN-Guard AI Evaluation Report

## Question
How well do the 6-channel PyTorch LSTM Autoencoder and 2-layer DeviceGCN classify anomalies on held-out industrial sensor data, how do they compare against a majority-class baseline, and what are the dataset limitations?

## Setup
- **Datasets:** `data/sensor_data.csv` (`172,800` rows / `17,280` timestamps) positionally joined with the first `17,280` rows of `data/plc_industrial_control_dataset (1).csv` (un-timestamped PLC data), yielding `4,021 / 17,280` (`23.27%`) combined anomaly labels. See [`docs/data-card.md`](../data-card.md).
- **Models (exact parameter counts verified directly from PyTorch modules):**
  - `ai-service/lstm_autoencoder.pth`: **`20,160` parameters** (`input_dim=6`, `hidden_dim=64`, 30-step sliding window, `MinMaxScaler` exported to `ai-service/scaler_params.json`, threshold `0.163046` from 95th percentile training loss).
  - `ai-service/gnn_model.pth`: **`146` parameters** (`DeviceGCN(6, 16, 2)`, 33-node adjacency graph built over consecutive 33-row snapshots).
- **Split:** Chronological first 80% train / final 20% held-out validation (`ai-service/train.py`, `ai-service/train_gnn.py`).
- **Scoring Formula Alignment:** `backend/ai_engine.py` now matches `train.py` and `validate_retrained_model.py` (`step_mse + bound_dev * threshold * 2.0`).

## Results

| Model / Benchmark | Dataset & Split | Accuracy | Majority Baseline | Precision | Recall | F1 |
|---|---|---:|---:|---:|---:|---:|
| **6-Ch LSTM Autoencoder** | Held-out 20% split (`3,426` seqs: `TP=132, FP=126, TN=2565, FN=603`) | `78.72%` | `78.55%` | `51.16%` | `17.96%` | `26.59%` |
| **6-Ch LSTM Autoencoder** | Synthetic injection (`200` samples: `150` normal + `50` spikes, raw MSE and serving formula identical) | `94.00%` | — | `83.93%` | `94.00%` | `88.68%` |
| **DeviceGCN (33 Nodes)** | Held-out 20% snapshots (`3,465` node labels via `validate_retrained_model.py`) | `89.61%` | — | `86.29%` | `61.13%` | `71.56%` |
| **DeviceGCN (33 Nodes)** | Training artifact record (`ai-service/metrics.json`) | `89.52%` | — | `85.93%` | `61.00%` | `71.35%` |

- On the held-out CSV split, the LSTM Autoencoder beats an always-normal majority baseline by only **`+0.17%`** accuracy (`78.72%` vs `78.55%`) because gradual drift stays close to the single shared `0.163046` cutoff (`17.96%` recall).
- On sharp synthetic amplitude spikes (`1.5–2.0x` scaled shifts), both raw MSE and the serving penalty formula score `TP=47, FP=9, TN=141, FN=3` (`94.00%` accuracy / `94.00%` recall).

## Verification & Known Limitations
- Verified by running `python ai-service/validate_retrained_model.py` and `pytest tests/test_ai_engine.py` on `2026-12-22`.
- **Known Limitations:** Synthetic spike checks must not be cited as field failure accuracy; `sensor_data.csv` and `plc_industrial_control_dataset (1).csv` are joined by row index without shared timestamps; `DeviceGCN` treats 33 consecutive rows as 33 simultaneous machines and does not use `torch-geometric`.
