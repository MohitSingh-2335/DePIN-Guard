# Data card · six-channel replay

The application replays an artificial combination of two independent CSVs. A row pairs electrical and environmental observations from September with a pressure reading from January. The pairing preserves the inputs expected by the saved demo model. There is no evidence that the rows describe the same equipment, site or instant.

## Sources and licensing

| File in this repository | Attribution and source | Time coverage in the committed file |
|---|---|---|
| [sensor_data.csv](../data/sensor_data.csv) | Munawar Abbas, [IoT Sensor Data for Anomaly Detection](https://www.kaggle.com/datasets/mmunawarabbas/iot-sensor-data-for-anomaly-detection), Kaggle v1 | `timestamp` from `2026-09-01 00:00:00` through `2026-09-06 23:59:30`, 30 s intervals, timezone unspecified |
| [plc_industrial_control_dataset.csv](../data/plc_industrial_control_dataset.csv) | Ra'uf Fauzan Rambe, [PLC & Industrial Control System Dataset](https://www.kaggle.com/datasets/rauffauzanrambe/plc-and-industrial-control-system-dataset), Kaggle v2 | `process_time` from `2026-01-01T06:00:00+07:00` through `2026-01-15T03:19:48+07:00`, 12 s intervals |

On 28 December 2026, Kaggle's [sensor metadata](https://api.kaggle.com/v1/datasets/view/mmunawarabbas/iot-sensor-data-for-anomaly-detection) and [PLC metadata](https://api.kaggle.com/v1/datasets/view/rauffauzanrambe/plc-and-industrial-control-system-dataset) each listed **Apache 2.0**. Consult the respective cards for attribution and terms. The repository's [MIT license](../LICENSE) covers project code. The dataset listings have their own terms.

The upstream PLC CSV is named `plc_industrial_control_dataset (1).csv`. The project renamed it and uses only the CSV. Git text normalization can change byte counts across checkouts. Use the [artifact check](reproduction.md#check-the-inputs) to identify the exact copies used here.

Treat both inputs as **simulated demo data**. Earlier project notes classify them as synthetic. The public descriptions and files do not establish a physical installation, a shared device ID or a documented measurement chain. The original generators are absent. The PLC file has a clock under a different column name. It samples 2.5 times as often as the sensor file and the dates never intersect.

## From rows to features

[Training](../ai-service/train_lstm.py) and [evaluation](../ai-service/evaluate_models.py) pivot 172,800 sensor rows into 17,280 ordered timestamps with ten values each. Each row also contains `unit`, `machine_state`, `shift`, `safe_min`, `safe_max`, `is_anomaly` and `fault_type`. The six-channel model uses none of those columns as inputs. It drops humidity and reduces three currents and three voltages to means. A humidity-only event or a change confined to one phase can therefore be invisible or attenuated.

The loader pairs pivoted row `i` with PLC row `i` for the first 17,280 of 100,000 PLC records. Only `hydraulic_pressure` enters the model. The other PLC fields are signals, valve state, stop flag, production count and time. The [exported scaler](../ai-service/scaler_params.json) and [serving code](../backend/ai_engine.py) require this exact order.

| Position | Model field | Source transformation | Unit | Decimals | Normal training minimum to maximum |
|---|---|---|---|---:|---|
| 1 | `temperature` | `Temperature` | °C | 2 | 20.91 to 24.90 |
| 2 | `vibration` | `Vibration` | mm/s | 2 | 0.11 to 2.94 |
| 3 | `power_usage` | `Energy_Consumption` | kWh | 2 | 0 to 4.85 |
| 4 | `current_avg` | Mean of `Current_1` through `Current_3` | A | 3 | 0 to 12.718 |
| 5 | `voltage_avg` | Mean of `Phase_1_Voltage` through `Phase_3_Voltage` | V | 2 | 214.15 to 219.36 |
| 6 | `pressure` | `hydraulic_pressure` | bar by UI convention | 2 | 19.47 to 180.65 |

`power_usage` represents energy. The PLC file gives no pressure unit. Training extrema describe what the scaler observed and have no engineering safety interpretation. The table describes CSV preparation. The API accepts finite numeric channel values without applying the CSV rounding rules.

## Labels and evaluation boundaries

The composite label for timestamp `i` is positive if **any** sensor row at that timestamp is labeled anomalous **or** the paired PLC row has `emergency_stop` set.

| Count | Population |
|---:|---|
| 6,731 / 172,800 | Positive individual sensor rows |
| 2,989 / 17,280 | Sensor timestamps with at least one positive row |
| 7,603 / 100,000 | PLC stops across the full file |
| 1,264 / 17,280 | PLC stops in the paired slice |
| 232 / 17,280 | Both sources positive at the paired position |
| **4,021 / 17,280** | Combined positives, `2,989 + 1,264 − 232` (23.27%) |

In the paired slice, `hydraulic_pressure < 19.47` alone identifies every PLC stop with no false positives. Across all 100,000 PLC records the same rule yields four false positives and no missed stops. This illustrates how easily a single channel can reveal one part of the composite target. It says little about unrelated equipment faults.

The chronological training prefix has 13,824 rows. Only its 10,541 normal rows fit the scaler and LSTM. Removing positives **before** windowing produces 257 jumps in original row order. Of 10,511 training windows, 4,769 span one or more jumps (45.37%). The validation suffix retains positives. See [model evaluation](reports/ai_evaluation.md) for window endpoints, scoring, missed detections and the baseline.

## What the running demo replays

[The replay loader](../iot/data_ingestor.py) groups readings by timestamp using the CSV reader and skips the same number of positions in both sources. Its missing-value defaults include 0.12 A and 217.5 V for absent phase groups and zero for an unparseable pressure. These are software defaults. Historical API responses can also contain nulls. A missing score must remain distinct from a measured zero.

| Path | Starting position and slice | Device assignment |
|---|---|---|
| Startup preview in [`_setup_system_state`](../backend/main.py) | Offset 275, up to 60 rows | Fills missing latest-device cards using the device index. Preview inference can seed a buffer without creating a new history row or ledger entry. |
| Built-in `autonomous_feeder_loop` | Offset 275, up to 300 rows | One record cursor and one rotating device cursor |
| CLI `stream_data` | Offset 275, up to 1,200 rows | Each rotating device starts at `(2 × device_index) % record_count` and advances its own cursor |

IDs `Device-000` through `Device-032` and machine names are simulated. Senders stamp readings with current UTC time. A 5 s active send interval means roughly 165 s between visits to one ID in a 33-device cycle, before processing delays or idle periods. The model scores that device's recent arrivals. The training stream used consecutive joined rows. Neither a playback interval nor a browser refresh recreates source time.

For a separate ten-channel diagnostic study and pump benchmark, see the [published offline experiment guide](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/README.md). The application runs entirely from its bundled inputs.
