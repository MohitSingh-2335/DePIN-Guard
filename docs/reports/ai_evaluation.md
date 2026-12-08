# DePIN-Guard AI Evaluation Report

## Question
How well do the 6-channel PyTorch LSTM Autoencoder and 2-layer DeviceGCN classify anomalies on held-out industrial sensor data, and why do synthetic spike checks differ from held-out validation?

## Setup
- **Datasets:** Fused `data/sensor_data.csv` (172,800 sensor rows across 17,280 timestamps) and `data/plc_industrial_control_dataset (1).csv` (hydraulic pressure + `emergency_stop`), aligned into 6 channels (`temperature`, `vibration`, `power_usage`, `current_avg`, `voltage_avg`, `pressure`).
- **Models:**
  - `ai-service/lstm_autoencoder.pth` (67,206 weights, `hidden_dim=64`, 30-step sliding window, MinMax scaled via `ai-service/scaler_params.json`, threshold `0.163046` from 95th percentile training loss).
  - `ai-service/gnn_model.pth` (`DeviceGCN`, 33 machine nodes, assembly-line + 4 utility loop edges).
- **Split:** Strict first 80% train / final 20% chronological held-out validation (`ai-service/train.py`, `ai-service/train_gnn.py`).

## Results

| Model / Benchmark | Dataset & Split | Accuracy | Precision | Recall | F1 |
|---|---|---:|---:|---:|---:|
| **6-Ch LSTM Autoencoder** | Held-out 20% split (`3,426` sequences: `TP=132, FP=126, TN=2565, FN=603`) | 78.72% | 51.16% | 17.96% | 26.59% |
| **6-Ch LSTM Autoencoder** | Synthetic injection check (`200` samples: `150` normal + `50` spikes, `TP=47, FP=9, TN=141, FN=3`) | 94.00% | 83.93% | 94.00% | 88.68% |
| **DeviceGCN (33 Nodes)** | Held-out 20% snapshots (`3,465` node labels via `validate_retrained_model.py`) | 89.61% | 86.29% | 61.13% | 71.56% |
| **DeviceGCN (33 Nodes)** | Training artifact record (`ai-service/metrics.json`, `train_gnn.py` float64 `scaler.save`) | 89.52% | 85.93% | 61.00% | 71.35% |

- On gradual real sensor drift in the held-out CSV, reconstruction MSE stays close to the `0.163046` cutoff, yielding low LSTM recall (`17.96%`) when using a single shared threshold across all 33 machines.
- On sharp synthetic amplitude spikes (1.5-2.0x scaled shifts), the same model achieves `94.00%` recall (`83.93%` precision).

## Verification & Known Limitations
- Verified by running `python ai-service/validate_retrained_model.py` (`2026-12-04`) and `pytest tests/test_ai_engine.py`.
- **Known Limitations:** One fixed threshold (`0.163046`) is shared across heavy presses and precision sensors; synthetic injection metrics must not be presented as field failure accuracy.
