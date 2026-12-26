# DePIN-Guard Data Card

This document records what datasets are committed under `data/`, how they are combined during training and replay, and known limitations.

## 1. Source Files

| File | Rows | Columns | Time Range | Anomalies |
|---|---:|---|---|---|
| `data/sensor_data.csv` | `172,800` (`17,280` timestamps x `10` sensors) | `timestamp`, `sensor`, `unit`, `value`, `machine_state`, `shift`, `safe_min`, `safe_max`, `is_anomaly`, `fault_type` | `2026-09-01 00:00:00` to `2026-09-06 23:59:30` (naive, exact `30.0s` interval) | `2,989` of `17,280` timestamps (`is_anomaly == 1`); `6,731` of `172,800` sensor-rows |
| `data/plc_industrial_control_dataset.csv` | `100,000` | `plc_input_signal`, `plc_output_signal`, `hydraulic_pressure`, `valve_status`, `emergency_stop`, `process_time`, `production_count` | `process_time`: `2026-01-01T06:00:00+07:00` to `2026-01-15T03:19:48+07:00` (`UTC+07:00`, exact `12.0s` interval) | `7,603 / 100,000` total; `1,264` of first `17,280` rows (`emergency_stop` truthy) |

Provenance & synthetic status: Both files are **synthetic/simulated** Kaggle datasets (not directly measured production telemetry; original generator scripts are not stored in this repository):
- `data/sensor_data.csv`: Munawar Abbas, *IoT Sensor Data for Anomaly Detection* (`https://www.kaggle.com/datasets/munawarabbas/iot-sensor-data-for-anomaly-detection`, Apache 2.0 per Kaggle listing).
- `data/plc_industrial_control_dataset.csv`: Ra'uf Fauzan Rambe, *PLC & Industrial Control System Dataset* (`https://www.kaggle.com/datasets/rauffauzanrambe/plc-industrial-control-system-dataset`, Apache 2.0 per Kaggle listing).

*Historical note (2026-12-26):* Earlier revisions stated the PLC dataset had "no timestamp column" because none was named `timestamp`. Direct inspection confirmed ISO-8601 `process_time` in `UTC+07:00` (`Jan 2026`, `12.0s` cadence) — 8 months earlier and `2.5x` faster than `sensor_data.csv` (`Sep 2026`, naive `30.0s`).

Inference features vs labels/metadata (`sensor_data.csv`): Model features are the `10` numeric sensor channels (`Current_1`, `Current_2`, `Current_3`, `Energy_Consumption`, `Humidity`, `Phase_1_Voltage`, `Phase_2_Voltage`, `Phase_3_Voltage`, `Temperature`, `Vibration`); `machine_state` (`0` idle, `1` running) and `shift` (`1`, `2`, `3`) are context columns; `is_anomaly`, `fault_type`, `safe_min`, and `safe_max` are labels/evaluation metadata and must never enter inference features.

Hydraulic pressure range in the first `17,280` PLC rows: `2.0` to `180.65`.

## 2. How the 6 Channels Are Built

Both `ai-service/train_lstm.py` and `iot/data_ingestor.py` align the two files by **row position** (`nrows=len(pivoted)`), producing `17,280` records:

1. `temperature` — `Temperature` from `sensor_data.csv`
2. `vibration` — `Vibration` from `sensor_data.csv`
3. `power_usage` — `Energy_Consumption` from `sensor_data.csv`
4. `current_avg` — mean of `Current_1`, `Current_2`, `Current_3`
5. `voltage_avg` — mean of `Phase_1_Voltage`, `Phase_2_Voltage`, `Phase_3_Voltage`
6. `pressure` — `hydraulic_pressure` from `plc_industrial_control_dataset.csv`

Combined label: `(sensor is_anomaly == 1) OR (PLC emergency_stop is True)` -> **`4,021 / 17,280` (`23.27%`)** anomalous rows.

## 3. Split & Preprocessing

- Chronological 80% / 20% split (`ai-service/train_lstm.py`): scaler (`MinMaxScaler`) and LSTM Autoencoder fit on normal rows (`is_anomaly == 0`) inside the first 80% only.
- Exported serving parameters: `ai-service/scaler_params.json` (`scale`, `min`, `data_min`, `data_max`, `channels`), verified against `ai-service/scaler.save` (`max_abs_diff = 0.0`).
- Runtime inference (`backend/ai_engine.py`) does **not** import `scikit-learn` or `joblib` and fails loudly if `lstm_autoencoder.pth`, `scaler_params.json`, or `threshold.txt` are missing or malformed.

## 4. Known Limitations

- **Positional Join Across Unrelated Datasets (Legacy Demo Only):** `plc_industrial_control_dataset.csv` (`process_time` in `UTC+07:00`, `Jan 2026`, `12.0s` cadence) and `sensor_data.csv` (`timestamp` naive, `Sep 2026`, `30.0s` cadence) are unrelated datasets from different dates, timezones, and sampling rates. Their row-order join is an artificial demonstration combination (`chi2 = 0.987`, `p = 0.3205`, cross-dataset `|r| <= 0.0122`), not validated synchronized sensor fusion. Offline ML research under `ai-service/experiments/` evaluates datasets independently.
- **Trivial PLC Target & Synthetic Data Limits:** In the PLC file, `hydraulic_pressure < 19.47` flags `emergency_stop` with `FP=0, FN=0` on the first `17,280` rows (`FP=4, FN=0` on all `100,000` rows). Both CSVs are synthetic/simulated and lack a `device_id` column.
- **6-Channel Aggregation Loss (Legacy Pipeline):** Dropping `Humidity` loses `75` humidity-only anomaly timestamps, and averaging 3-phase currents/voltages blurs `1,651` current and `1,619` voltage single-/dual-phase anomalies.
- **Simulated 33-Machine Fleet:** The 33 dashboard devices (`Device-000` to `Device-032`) are assigned round-robin during CSV replay (`iot/data_ingestor.py` and `autonomous_feeder_loop`), not read from 33 physical sensors.
- **Normal-Only Window Concatenation (Legacy Training):** `ai-service/train_lstm.py` filters `is_anomaly == 0` before constructing 30-step sliding windows, bridging `257` dropped-anomaly gaps (`4,769 / 10,511` sequences, `45.37%`).
- **Single Shared Threshold:** One threshold (`0.163046`) is applied across all 33 simulated nodes and channels.
