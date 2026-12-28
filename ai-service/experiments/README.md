# Offline research · Sensor anomalies and incident association

> **Explanatory update · 29 December 2026.** This guide describes [the published evidence at 95510c1](https://github.com/MohitSingh-2335/DePIN-Guard/tree/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/). The code, manifests and results at that revision remain the scientific record. These offline studies do not change the six-channel application.

[Validation findings](#validation-findings) · [Data and splits](#datasets) · [Reproduction boundaries](#reproduction-boundaries) · [Results](results/) · [Factory design](virtual_factory/DESIGN.md) · [Proposed GNN](virtual_factory/GNN_CONTRACT.md)

## Validation findings

| Question | What the validation records show | Where to inspect |
|---|---|---|
| Does a recurrent model improve on sensor ranges? | On 3,396 ten-channel timestamps (613 positives), regime-specific ranges at zero margin scored point F1 0.8613. A context LSTM autoencoder scored 0.8556 and a forecaster 0.8068, both tuned for validation F1. The autoencoder minus rule interval spans zero (paired 95% bootstrap, 12 blocks, −0.0406 to +0.0282). | [Revised rules, Isolation Forest and MLP](results/revised_baseline_results.json) · [LSTMs and intervals](results/lstm_results.json) |
| Do better rankings yield better alerts? | On SKAB validation (10 runs, 9,905 scored observations, 3,489 positives), the raw prefix autoencoder ranked better than global ranges (ROC-AUC 0.8035 vs 0.7306). Its final-step F1 was 0.4008 at normal training p95 versus 0.6358 for zero-margin ranges. Tuning on those same labels raised the autoencoder to 0.6620. | [Prefix study](results/skab_prefix_stability_results.json) · [Calibration code](run_skab_prefix_stability.py) |
| Which detectors supplied incident evidence? | For six simulated components, zero-margin rules led on bus, tank and valve. Reconstruction led on pump and forecasting on vessel and cooler at normal calibration p99. These choices reflect point F1 on 54,000 scored seconds per component across 100 validation runs. False-alert costs differed. | [Local comparison](results/virtual_factory_lstm_results.json) · [Five-fold evidence](results/virtual_factory_crossfit_evidence_summary.json) |
| Which alarms belong together? | On 809,702 valid synthetic validation pair-steps, the non-graph MLP at 0.5 reached pair F1 0.91965 versus 0.35899 for direct neighbors with persistent alerts in a 10-second window. The MLP also raised 6.400 false episodes per factory-hour versus 1.733. Only six runs supplied the 737 different-incident pairs. | [Label correction](results/virtual_factory_attribution_v2_summary.json) · [Corrected comparison](results/virtual_factory_corrected_correlation_results.json) |

These are separate tasks. The sensor LSTMs above use seed 42, 30 steps, 32 hidden units and final-step reconstruction (latent width 8) or next-step prediction. Compare `operating_points` within the same split. Validation-tuned scores reuse the evaluation labels. The revised benchmarks score from observation 61 in each contiguous segment. On SKAB this excludes 35 of 45 gap-segmented events and truncates one. No reserved-test or deployed-system performance is implied.

## Datasets

1. **`data/sensor_data.csv` (10 channels, synthetic/simulated, diagnostic only):**
   - Loaded independently of `data/plc_industrial_control_dataset.csv` (different date, timezone, and sampling cadence).
   - Preserves all 10 raw sensors (`Current_1..3`, `Energy_Consumption`, `Humidity`, `Phase_1..3_Voltage`, `Temperature`, `Vibration`), `machine_state`, and `shift`, separating `is_anomaly`, `fault_type`, `safe_min`, and `safe_max` from features.
   - Split chronologically `60 / 20 / 20`; the final 20% (`rows 13824..17279`) was already inspected and is treated as `diagnostic_test`, not an untouched external test set.
2. **`data_external/skab_v0.9/` (8 channels, real pump testbed, gitignored):**
   - Official source: [SKAB v0.9.0](https://github.com/waico/SKAB/tree/80bac4a00d9cd2a277a6fda8f6a6d5936b892bd2).
   - Citation: Katser, I. D. & Kozitsin, V. O. (2020), *Skoltech Anomaly Benchmark (SKAB)*, Kaggle, `doi:10.34740/KAGGLE/DSV/1693952`.
   - License note: The upstream repo uses `GPL-3.0`; its README does not provide a separate data-only license statement. No GPL code is copied into DePIN-Guard, and raw CSV files stay outside Git under `data_external/`.
   - Notice: Raw SKAB CSVs use `;` separators, column `"Volume Flow RateRMS"`, ~`5-7%` observed `2.0s` intervals (cause not confirmed by upstream documentation), and several larger gaps (`16-247s`). Manifests report both strict `1.0s` and `<= 2.0s` gap-tolerant window counts transparently without imputing timestamps.
   - To reproduce the local download safely into `data_external/skab_v0.9/` with SHA-256 verification against the manifest, run `python ai-service/experiments/download_skab.py`.
   - Split by **entire experimental runs** (`14` train / `10` val / `11` locked_test; see [splits.py](splits.py) and [skab_v0_9_manifest.json](manifests/skab_v0_9_manifest.json) for exact counts). Never concatenate runs together.

## Machine-State Representation Options (`sensor_data.csv`)

- `none`: ignore `machine_state` (baseline compatible with datasets lacking regime flags such as SKAB).
- `binary` / `one_hot`: pass `machine_state` as explicit context features (`encode_machine_state`).
- `per_regime`: fit separate `TrainFittedScaler` parameters for `machine_state == 0` (idle) and `machine_state == 1` (running) on training-normal rows only.

## Reproducibility & Experiment Protocol

- **Seeds:** `RANDOM_SEED = 42`, `SPLIT_SEED = 42` ([config.py](config.py)). Seeds improve consistency within one Python/NumPy/PyTorch build, not bit-exact parity across all hardware.
- **Windowing:** Causal sliding windows `L in {10, 20, 30, 60}`, using `range(0, seg_len - L + 1)` (correcting the legacy off-by-one truncation), scored at final timestep `i + L - 1`. The original baselines use `COMMON_WARMUP = 60`. Revised comparisons use `COMMON_WARMUP_ALIGNED = 61` to include next-step forecasts.
- **Metrics (no point adjustment):** Unadjusted point metrics (confusion matrix, accuracy, balanced accuracy, precision, recall, F1, specificity, FPR, ROC-AUC, Average Precision, trapezoidal PR-AUC), event-level metrics (detection rate, delay, false-alert episodes per day/hour), and slice metrics (by `fault_type`, per-sensor, and regime, plus coverage accounting).
- **Threshold selection:** Fit on training data. Distinguish fixed rules and training or calibration percentiles from validation-tuned thresholds. Never select on reserved test data.
- **Resource reporting:** Record `count_torch_parameters()`, checkpoint size, CPU inference latency (ms/sample), training time, and peak RAM against the Render `512 MB` budget.
- **Result schema:** `make_result_record()` in [metrics.py](metrics.py) (`schema_version = "1.0"`).

## Branching & Pre-Registered Phase 2B Protocol

- **Branch:** All related ML offline preparation and baseline evaluation runs on `ml-improvements` (simple lowercase branch name, renamed from `ml/phase2a-eval-infra`; no separate branch per subphase).
- **Pre-registered threshold-selection objective (fixed before viewing validation outcomes):**
  - For deterministic rule/reference baselines (`always_normal`, `minmax_oob`, `regime_minmax_oob`): evaluate their structural threshold directly (`0.0` margin for OOB); also report `train`-normal p95 where applicable (`constant_mean_mse`, `rolling_std`, `abs_diff`).
  - For continuous anomaly-score baselines (`random`, `constant_mean_mse`, `rolling_std`, `abs_diff_rate`, `isolation_forest_raw`, `isolation_forest_causal`, and supervised `mlp_classifier` probability): select the threshold on **`val` maximizing unadjusted point-wise F1** (ties broken by higher precision, then fewer false-alert episodes), evaluated strictly on `COMMON_WARMUP = 60` scoring timestamps. **Locked `SKAB` test runs and `sensor_data` `diagnostic_test` are untouched during Phase 2B.**
- **Every attempted configuration and negative result is preserved** in [baseline_results.json](results/baseline_results.json).

## Reproduction boundaries

**Inspection requires no installation.** Start with the [result files](results/), [sensor manifest](manifests/sensor_data_manifest.json), [SKAB manifest](manifests/skab_v0_9_manifest.json), [factory manifest](results/virtual_factory_dataset_manifest.json) and [checkpoint inventory](checkpoints_manifest.json). For the application, use the [bundled-model walkthrough](https://github.com/MohitSingh-2335/DePIN-Guard/blob/88cf38a7b28f014cc9da2b5ae501cc37afacd6e0/docs/reproduction.md) on the application revision.

**Research regeneration is a separate workflow.** A complete run from a fresh public clone has not been verified. The [AI requirements](../requirements.txt) omit matplotlib, imported by [simulator validation](virtual_factory/validate_simulator.py), and psutil, imported by [factory baselines](virtual_factory/run_local_baselines.py), [local fitting](virtual_factory/local_lstm_eval.py), [cross-fitting](virtual_factory/crossfit_evidence.py) and the association runners. Tests also require pytest.

| Stage | Prerequisites and effects |
|---|---|
| Dataset preparation | [Download SKAB](download_skab.py) retrieves external data. [Build manifests](build_manifests.py) writes metadata. Inspect [loading](datasets.py), [splits](splits.py) and [causal windows](preprocessing.py) without running these steps. |
| Simulator generation | [Validation](virtual_factory/validate_simulator.py) writes summaries and plots. [Dataset construction](virtual_factory/dataset_builder.py) generates external files including a sealed partition. Keep existing splits immutable. Development loaders restrict access to train and validation. |
| Fitting | [Original baselines](run_baselines.py), [revised baselines and LSTMs](run_lstm_experiments.py) and factory runners fit models and write outputs. [Prefix stability](run_skab_prefix_stability.py) reloads historical weights and fits new variants. |
| Association | [Cross-fitting](virtual_factory/crossfit_evidence.py) needs generated runs and fitted local models. [Attribution](virtual_factory/temporal_attribution.py) produces timestamp-specific labels. The [corrected evaluator](virtual_factory/corrected_correlation_eval.py) requires local evidence and overlays and trains the matched MLP. |
| Tests | [Checkpoint reproducibility](../../tests/test_ml_lstm.py#L84) trains a model. [Correction tests](../../tests/test_virtual_factory_audit_corrections.py#L118-L161) can require local checksums, evidence, weights and predictions even when tracked summaries exist. The combined command below is not a read-only smoke test. |

The original 28 experimental checkpoints plus 12 local factory models account for the 40 experimental entries. The eight bundled application model and data artifacts are listed separately. The published summaries and checksums do not include external SKAB files, generated factory data, research weights, per-step evidence or saved MLP predictions.

The 12 historical local fits and 15 neural fits across five folds preceded the [local seed fix](https://github.com/MohitSingh-2335/DePIN-Guard/commit/30437fb88a36b728ba5ae1c9fda14e64991288f9) and [cross-fit seed fix](https://github.com/MohitSingh-2335/DePIN-Guard/commit/8db677d5805eb4a8c0142cba522e44241a3684db). Seeding before construction helps future runs but cannot recover earlier initializations. The corrected MLP records its own seed order. Fold 4 serves as an internal stopping partition with an indirect dependency through local evidence.

## Commands

These are historical entry points from the research repository root. Some write tracked outputs or generate large local artifacts. Read the stage notes before using them.

```bash
python ai-service/experiments/download_skab.py
python ai-service/experiments/build_manifests.py
python ai-service/experiments/run_baselines.py
python ai-service/experiments/run_lstm_experiments.py
python ai-service/experiments/run_skab_prefix_stability.py
python ai-service/experiments/virtual_factory/validate_simulator.py
python ai-service/experiments/virtual_factory/dataset_builder.py
python ai-service/experiments/virtual_factory/run_local_baselines.py
python ai-service/experiments/virtual_factory/local_lstm_eval.py
python ai-service/experiments/virtual_factory/crossfit_evidence.py
python ai-service/experiments/virtual_factory/incident_correlation_baselines.py
python ai-service/experiments/virtual_factory/temporal_attribution.py
python ai-service/experiments/virtual_factory/corrected_correlation_eval.py
pytest tests/test_ml_data_pipeline.py tests/test_ml_baselines.py tests/test_ml_lstm.py tests/test_ml_prefix_stability.py tests/test_virtual_factory.py tests/test_virtual_factory_dataset_and_baselines.py tests/test_virtual_factory_local_lstm.py tests/test_virtual_factory_correlation.py tests/test_virtual_factory_audit_corrections.py -v
```

## Offline LSTM & Revised Baseline Artifacts

- [baseline_results.json](results/baseline_results.json): preserved original baseline results (`84` runs).
- [revised_baseline_results.json](results/revised_baseline_results.json): revised common-warm-up (`61`) baselines with controlled early stopping for MLP, FPR-budget thresholds (`1%`, `5%`, `10%`), and duration-aware event metrics (`21` records).
- [lstm_results.json](results/lstm_results.json): bottleneck LSTM autoencoder and 1-step LSTM forecaster evaluation on `train`/`val` only, including seed sensitivity (`{42, 7, 123}`), SKAB shift ablations, and paired 95% block/run bootstrap CIs (`37` records).
- [skab_prefix_stability_results.json](results/skab_prefix_stability_results.json): bounded `K=60`-observation causal prefix scale-floor follow-up (`alpha in {0.10, 0.25}` plus reloaded raw `alpha=0.0` checkpoints and equivalent prefix baselines, `19` records).
- [checkpoints_manifest.json](checkpoints_manifest.json): SHA-256 checksums, configurations, and threshold summaries for the first `28` experimental checkpoints, `12` later factory checkpoints and `8` separate legacy artifacts.
- `ai-service/experiments/checkpoints/*.pth`: gitignored PyTorch `state_dict` weights (excluded from Git by `*.pth` and from Docker by `.dockerignore`).

## Virtual Factory Simulator (`virtual_factory/`)

Isolated 6-component open once-through feed-and-cooling simulator (`C0: Power_Bus`, `C1: Supply_Tank`, `C2: Feed_Pump`, `C3: Control_Valve`, `C4: Process_Vessel`, `C5: Cooling_Unit`, `17` sensors, `7` directed edges) using plain Python + NumPy:

- [DESIGN.md](virtual_factory/DESIGN.md): architecture, SI equations, sensors/units, regimes, fault classes, and simplifying assumptions.
- [process_simulator.py](virtual_factory/process_simulator.py): stateful fixed-step simulator (`OpenFeedCoolingSimulator`), strict telemetry vs ground-truth separation, paired counterfactual timeline helper, and metadata leakage guard.
- [validate_simulator.py](virtual_factory/validate_simulator.py): runs `600s` dev validation scenarios, `dt` convergence and `900s` recovery probes, writes [virtual_factory_validation_summary.json](results/virtual_factory_validation_summary.json), and saves PNG plots to a local directory excluded from Git.
- [LABELING_AND_ATTRIBUTION.md](virtual_factory/LABELING_AND_ATTRIBUTION.md): frozen primary labeling rule (`sigma_mult=3.0`, `min_consecutive=3`, `spike=1`) and 4-way simultaneous-incident attribution protocol.
- [GRAPH_TOPOLOGY_SPEC.md](virtual_factory/GRAPH_TOPOLOGY_SPEC.md): physical influence edges vs reverse information-aggregation edges and fixed-width node feature plan (no GNN code yet).
- [dataset_builder.py](virtual_factory/dataset_builder.py): generates `data_external/virtual_factory_v1/` (`train` `1000..1099`, `val` `2000..2099`, sealed `locked_test` `3000..3099` with held-out `vessel_leak`), writes [virtual_factory_dataset_manifest.json](results/virtual_factory_dataset_manifest.json), and enforces `PermissionError` against `locked_test` in `load_development_split()`.
- [run_local_baselines.py](virtual_factory/run_local_baselines.py): evaluates `7` simple per-component detectors (`always_normal`, `minmax_oob`, `regime_minmax_oob`, `constant_mean_mse`, `causal_persistence`, `causal_rolling_mean`, `isolation_forest`) on `train`/`val` only and saves [virtual_factory_baseline_results.json](results/virtual_factory_baseline_results.json).
- [local_lstm_eval.py](virtual_factory/local_lstm_eval.py): trains `12` small local PyTorch models (`6` components x `{BottleneckLSTMAutoencoder, OneStepLSTMForecaster}`, `L=30, h=16, z=4`) on the deterministic `25 fit / 5 es / 5 cal` clean-train run split, adds the causal sensor-stagnation check, reports component-hour / factory-hour / macro metrics, exports synchronized `data_external/virtual_factory_v1/local_evidence_val.csv.gz` (gitignored, no ground truth), updates [checkpoints_manifest.json](checkpoints_manifest.json) (`40` checkpoints total), and saves [virtual_factory_lstm_results.json](results/virtual_factory_lstm_results.json).
- [crossfit_evidence.py](virtual_factory/crossfit_evidence.py): runs `5`-fold run-grouped cross-fitting for the provisionally selected heterogeneous detector mix (`C0/C3` global min/max, `C1` regime min/max, `C2` AE, `C4/C5` FC; `15` neural fits), adds causal `k=3` persistence filtering and safe zero-inflated score normalization, writes gitignored `evidence_train_oof.csv.gz` and `evidence_val.csv.gz`, and saves [virtual_factory_crossfit_evidence_summary.json](results/virtual_factory_crossfit_evidence_summary.json).
- [incident_correlation_baselines.py](virtual_factory/incident_correlation_baselines.py): historical static run-level attribution baseline results ([virtual_factory_incident_correlation_baselines.json](results/virtual_factory_incident_correlation_baselines.json), preserved as provisional).
- [temporal_attribution.py](virtual_factory/temporal_attribution.py): builds the timestamp-specific `attribution_v2` overlay (`train`/`val` only under `data_external/virtual_factory_v1/attribution_v2/`) with validity masking for combined-only/cancelled pairs ([virtual_factory_attribution_v2_summary.json](results/virtual_factory_attribution_v2_summary.json)).
- [corrected_correlation_eval.py](virtual_factory/corrected_correlation_eval.py): recomputes non-graph baselines and `matched_nongraph_mlp_v2` on `attribution_v2` with exact `(run_id, timestamp_s)` alignment, validity-masked loss/metrics, full saved weights/scaler/predictions outside Git (`data_external/virtual_factory_v1/models/matched_mlp_v2/`), and corrected terminology ([virtual_factory_corrected_correlation_results.json](results/virtual_factory_corrected_correlation_results.json)).
- [GNN_CONTRACT.md](virtual_factory/GNN_CONTRACT.md): frozen architecture contract for the next single compact pure-PyTorch relational GNN experiment and `no_edge_gnn` ablation (no GNN code yet).
- Future split seeds (`FIXED_FUTURE_SPLIT_PROTOCOL`) reserve `3000..3099` and `vessel_leak` as sealed `locked_test` (generated and sealed outside Git; untouched by development loaders). Explicitly synthetic educational physics, not a validated digital twin.

## Baseline Summary Table

The original protocol compared candidates on shared scoring timestamps. Use the operating points recorded for each study.

| Baseline | Required Inputs | Strengths / Weaknesses | Validation Threshold Rule |
|---|---|---|---|
| **Always-normal** | None | Establishes majority accuracy floor; `0%` recall | Always predict `0` |
| **Random score / coin flip** | Seeded uniform scores | Sanity floor for PR-AUC / ROC-AUC / event alerts | Validation maximum F1 |
| **Constant-mean MSE** | Train-normal channel mean | Tests whether a neural AE beats predicting the mean | `train`-normal p95 or `val` rule |
| **Train-normal min/max OOB** | Raw train-normal min/max | Strong precision on excursions; blind to `flatline` | Zero margin (plus `val`-checked margin) |
| **Regime-aware range rule** | `sensor_data` + `machine_state` | Removes idle/running masking; unavailable on SKAB | Per-regime train-normal min/max or quantile |
| **Causal rolling std / absolute first difference** | Window of past `L` steps | Catches `flatline` (`std=0`) and `spike`; weaker on slow drift | `train`-normal lower/upper percentile, tuned on `val` |
| **IsolationForest** | Scaled tabular row or lag features | Fast non-deep unsupervised baseline; ignores sequence order unless lagged | Score threshold selected on `val` |
| **Standalone MLP** | Same lagged window & features as GNN | Mandatory non-graph baseline for future sensor-level GNN | Threshold selected on `val` |
