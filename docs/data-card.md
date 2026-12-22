# DePIN-Guard Data Card

This document records what datasets are committed under `data/`, how they are combined during training and replay, and known limitations.

## 1. Source Files

| File | Rows | Columns | Time Range | Anomalies |
|---|---:|---|---|---|
| `data/sensor_data.csv` | `172,800` (`17,280` timestamps x `10` sensors) | `timestamp`, `sensor`, `unit`, `value`, `machine_state`, `shift`, `safe_min`, `safe_max`, `is_anomaly`, `fault_type` | `2026-09-01 00:00:00` to `2026-09-06 23:59:30` (30s naive timestamps) | `2,989` of `17,280` timestamps (`is_anomaly == 1`) |
| `data/plc_industrial_control_dataset.csv` | `100,000` | `plc_input_signal`, `plc_output_signal`, `hydraulic_pressure`, `valve_status`, `emergency_stop`, `process_time`, `production_count` | **No timestamp column** | `1,264` of first `17,280` rows (`emergency_stop` truthy) |

Unique sensor names in `sensor_data.csv`: `Current_1`, `Current_2`, `Current_3`, `Energy_Consumption`, `Humidity`, `Phase_1_Voltage`, `Phase_2_Voltage`, `Phase_3_Voltage`, `Temperature`, `Vibration`.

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

- **Positional Join Across Unrelated Datasets:** `plc_industrial_control_dataset.csv` has no timestamp column, so cross-sensor correlations between PLC pressure/`emergency_stop` and electrical/thermal channels are synthetic artifacts of row-order concatenation rather than real physical co-measurements.
- **Simulated 33-Machine Fleet:** The 33 dashboard devices (`Device-000` to `Device-032`) are assigned round-robin during CSV replay (`iot/data_ingestor.py` and `autonomous_feeder_loop`), not read from 33 physical sensors.
- **Normal-Only Window Concatenation:** `ai-service/train_lstm.py` filters `is_anomaly == 0` before constructing 30-step sliding windows, which can bridge time gaps where anomaly rows were dropped.
- **Single Shared Threshold:** One threshold (`0.163046`) is applied across all 33 machines and channels.
