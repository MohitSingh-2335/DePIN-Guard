# Offline ML Experiments (Phase 2A Infrastructure)

This folder isolates offline dataset preparation, split manifests, leakage-free preprocessing, and evaluation metrics from the live 6-channel FastAPI/LSTM deployment. Nothing in `ai-service/experiments/` is copied into the production Docker build (excluded by `.dockerignore`) or imported by `backend/`.

## Datasets

1. **`data/sensor_data.csv` (10 channels, synthetic/simulated, diagnostic only):**
   - Loaded independently of `data/plc_industrial_control_dataset.csv` (different date, timezone, and sampling cadence).
   - Preserves all 10 raw sensors (`Current_1..3`, `Energy_Consumption`, `Humidity`, `Phase_1..3_Voltage`, `Temperature`, `Vibration`), `machine_state`, and `shift`, separating `is_anomaly`, `fault_type`, `safe_min`, and `safe_max` from features.
   - Split chronologically `60 / 20 / 20`; the final 20% (`rows 13824..17279`) was already inspected and is treated as `diagnostic_test`, not an untouched external test set.
2. **`data_external/skab_v0.9/` (8 channels, real pump testbed, gitignored):**
   - Official source: `https://github.com/waico/SKAB` pinned to tag `v0.9.0` (`80bac4a00d9cd2a277a6fda8f6a6d5936b892bd2`).
   - Citation: Katser, I. D. & Kozitsin, V. O. (2020), *Skoltech Anomaly Benchmark (SKAB)*, Kaggle, `doi:10.34740/KAGGLE/DSV/1693952`.
   - License note: The upstream repo uses `GPL-3.0`; its README does not provide a separate data-only license statement. No GPL code is copied into DePIN-Guard, and raw CSV files stay outside Git under `data_external/`.
   - Notice: Raw SKAB CSVs use `;` separators, column `"Volume Flow RateRMS"`, ~`5-7%` observed `2.0s` intervals (cause not confirmed by upstream documentation), and several larger gaps (`16-247s`). Manifests report both strict `1.0s` and `<= 2.0s` gap-tolerant window counts transparently without imputing timestamps.
   - To reproduce the local download safely into `data_external/skab_v0.9/` with SHA-256 verification against the manifest, run `python ai-service/experiments/download_skab.py`.
   - Split by **entire experimental runs** (`14` train / `10` val / `11` locked_test; see `splits.py` and `manifests/skab_v0_9_manifest.json` for exact counts). Never concatenate runs together.

## Machine-State Representation Options (`sensor_data.csv`)

- `none`: ignore `machine_state` (baseline compatible with datasets lacking regime flags such as SKAB).
- `binary` / `one_hot`: pass `machine_state` as explicit context features (`encode_machine_state`).
- `per_regime`: fit separate `TrainFittedScaler` parameters for `machine_state == 0` (idle) and `machine_state == 1` (running) on training-normal rows only.

## Reproducibility & Experiment Protocol

- **Seeds:** `RANDOM_SEED = 42`, `SPLIT_SEED = 42` (`config.py`). Seeds improve consistency within one Python/NumPy/PyTorch build, not bit-exact parity across all hardware.
- **Windowing:** Causal sliding windows `L in {10, 20, 30, 60}`, using `range(0, seg_len - L + 1)` (correcting the legacy off-by-one truncation), scored at final timestep `i + L - 1`. Common warm-up (`COMMON_WARMUP = 60`) allows apples-to-apples comparison on identical scoring timestamps.
- **Metrics (no point adjustment):** Unadjusted point metrics (confusion matrix, accuracy, balanced accuracy, precision, recall, F1, specificity, FPR, ROC-AUC, Average Precision, trapezoidal PR-AUC), event-level metrics (detection rate, delay, false-alert episodes per day/hour), and slice metrics (by `fault_type`, per-sensor, and regime, plus coverage accounting).
- **Threshold selection (Phase 2B+):** Fit model/scaler strictly on `train` (normal rows only where unsupervised); choose threshold strictly on `val` using a pre-registered rule (e.g., max F1 subject to false-alarm cap, or normal-percentile rule). Never peek at `locked_test` during development.
- **Resource reporting:** Record `count_torch_parameters()`, checkpoint size, CPU inference latency (ms/sample), training time, and peak RAM against the Render `512 MB` budget.
- **Result schema:** `make_result_record()` in `metrics.py` (`schema_version = "1.0"`).

## Branching & Pre-Registered Phase 2B Protocol

- **Branch:** All related ML offline preparation and baseline evaluation runs on `ml-improvements` (simple lowercase branch name, renamed from `ml/phase2a-eval-infra`; no separate branch per subphase).
- **Pre-registered threshold-selection objective (fixed before viewing validation outcomes):**
  - For deterministic rule/reference baselines (`always_normal`, `minmax_oob`, `regime_minmax_oob`): evaluate their structural threshold directly (`0.0` margin for OOB); also report `train`-normal p95 where applicable (`constant_mean_mse`, `rolling_std`, `abs_diff`).
  - For continuous anomaly-score baselines (`random`, `constant_mean_mse`, `rolling_std`, `abs_diff_rate`, `isolation_forest_raw`, `isolation_forest_causal`, and supervised `mlp_classifier` probability): select the threshold on **`val` maximizing unadjusted point-wise F1** (ties broken by higher precision, then fewer false-alert episodes), evaluated strictly on `COMMON_WARMUP = 60` scoring timestamps. **Locked `SKAB` test runs and `sensor_data` `diagnostic_test` are untouched during Phase 2B.**
- **Every attempted configuration and negative result is preserved** in `ai-service/experiments/results/baseline_results.json`.

## Commands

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

- `ai-service/experiments/results/baseline_results.json`: preserved original baseline results (`84` runs).
- `ai-service/experiments/results/revised_baseline_results.json`: revised common-warm-up (`61`) baselines with controlled early stopping for MLP, FPR-budget thresholds (`1%`, `5%`, `10%`), and duration-aware event metrics (`21` records).
- `ai-service/experiments/results/lstm_results.json`: bottleneck LSTM autoencoder and 1-step LSTM forecaster evaluation on `train`/`val` only, including seed sensitivity (`{42, 7, 123}`), SKAB shift ablations, and paired 95% block/run bootstrap CIs (`37` records).
- `ai-service/experiments/results/skab_prefix_stability_results.json`: bounded `K=60`-observation causal prefix scale-floor follow-up (`alpha in {0.10, 0.25}` plus reloaded raw `alpha=0.0` checkpoints and equivalent prefix baselines, `19` records).
- `ai-service/experiments/checkpoints_manifest.json`: SHA-256 checksums, configurations, and threshold summaries for all `28` gitignored local checkpoints plus the `8` preserved legacy artifacts.
- `ai-service/experiments/checkpoints/*.pth`: gitignored PyTorch `state_dict` weights (excluded from Git by `*.pth` and from Docker by `.dockerignore`).

## Virtual Factory Simulator (`virtual_factory/`)

Isolated 6-component open once-through feed-and-cooling simulator (`C0: Power_Bus`, `C1: Supply_Tank`, `C2: Feed_Pump`, `C3: Control_Valve`, `C4: Process_Vessel`, `C5: Cooling_Unit`, `17` sensors, `7` directed edges) using plain Python + NumPy:

- `ai-service/experiments/virtual_factory/DESIGN.md`: architecture, SI equations, sensors/units, regimes, fault classes, and simplifying assumptions.
- `ai-service/experiments/virtual_factory/process_simulator.py`: stateful fixed-step simulator (`OpenFeedCoolingSimulator`), strict telemetry vs ground-truth separation, paired counterfactual timeline helper, and metadata leakage guard.
- `ai-service/experiments/virtual_factory/validate_simulator.py`: runs `600s` dev validation scenarios, `dt` convergence and `900s` recovery probes, writes `results/virtual_factory_validation_summary.json`, and saves PNG plots to gitignored `Final_Report/virtual_factory_plots/`.
- `ai-service/experiments/virtual_factory/LABELING_AND_ATTRIBUTION.md`: frozen primary labeling rule (`sigma_mult=3.0`, `min_consecutive=3`, `spike=1`) and 4-way simultaneous-incident attribution protocol.
- `ai-service/experiments/virtual_factory/GRAPH_TOPOLOGY_SPEC.md`: physical influence edges vs reverse information-aggregation edges and fixed-width node feature plan (no GNN code yet).
- `ai-service/experiments/virtual_factory/dataset_builder.py`: generates `data_external/virtual_factory_v1/` (`train` `1000..1099`, `val` `2000..2099`, sealed `locked_test` `3000..3099` with held-out `vessel_leak`), writes `results/virtual_factory_dataset_manifest.json`, and enforces `PermissionError` against `locked_test` in `load_development_split()`.
- `ai-service/experiments/virtual_factory/run_local_baselines.py`: evaluates `7` simple per-component detectors (`always_normal`, `minmax_oob`, `regime_minmax_oob`, `constant_mean_mse`, `causal_persistence`, `causal_rolling_mean`, `isolation_forest`) on `train`/`val` only and saves `results/virtual_factory_baseline_results.json`.
- `ai-service/experiments/virtual_factory/local_lstm_eval.py`: trains `12` small local PyTorch models (`6` components x `{BottleneckLSTMAutoencoder, OneStepLSTMForecaster}`, `L=30, h=16, z=4`) on the deterministic `25 fit / 5 es / 5 cal` clean-train run split, adds the causal sensor-stagnation check, reports component-hour / factory-hour / macro metrics, exports synchronized `data_external/virtual_factory_v1/local_evidence_val.csv.gz` (gitignored, no ground truth), updates `checkpoints_manifest.json` (`40` checkpoints total), and saves `results/virtual_factory_lstm_results.json`.
- `ai-service/experiments/virtual_factory/crossfit_evidence.py`: runs `5`-fold run-grouped cross-fitting for the provisionally selected heterogeneous detector mix (`C0/C3` global min/max, `C1` regime min/max, `C2` AE, `C4/C5` FC; `15` neural fits), adds causal `k=3` persistence filtering and safe zero-inflated score normalization, writes gitignored `evidence_train_oof.csv.gz` and `evidence_val.csv.gz`, and saves `results/virtual_factory_crossfit_evidence_summary.json`.
- `ai-service/experiments/virtual_factory/incident_correlation_baselines.py`: historical static run-level attribution baseline results (`results/virtual_factory_incident_correlation_baselines.json`, preserved as provisional).
- `ai-service/experiments/virtual_factory/temporal_attribution.py`: builds the timestamp-specific `attribution_v2` overlay (`train`/`val` only under `data_external/virtual_factory_v1/attribution_v2/`) with validity masking for combined-only/cancelled pairs (`results/virtual_factory_attribution_v2_summary.json`).
- `ai-service/experiments/virtual_factory/corrected_correlation_eval.py`: recomputes non-graph baselines and `matched_nongraph_mlp_v2` on `attribution_v2` with exact `(run_id, timestamp_s)` alignment, validity-masked loss/metrics, full saved weights/scaler/predictions outside Git (`data_external/virtual_factory_v1/models/matched_mlp_v2/`), and corrected terminology (`results/virtual_factory_corrected_correlation_results.json`).
- `ai-service/experiments/virtual_factory/GNN_CONTRACT.md`: frozen architecture contract for the next single compact pure-PyTorch relational GNN experiment and `no_edge_gnn` ablation (no GNN code yet).
- Future split seeds (`FIXED_FUTURE_SPLIT_PROTOCOL`) reserve `3000..3099` and `vessel_leak` as sealed `locked_test` (generated and sealed outside Git; untouched by development loaders). Explicitly synthetic educational physics, not a validated digital twin.

## Baseline Summary Table

Every candidate model will be evaluated on identical splits, targets, and common-warm-up timestamps. Deep models are **not** required to win:

| Baseline | Required Inputs | Strengths / Weaknesses | Validation Threshold Rule |
|---|---|---|---|
| **Always-normal** | None | Establishes majority accuracy floor; `0%` recall | Fixed predict `0` |
| **Random score / coin flip** | Prior anomaly rate or seed | Sanity floor for PR-AUC / ROC-AUC / event alerts | Fixed `val`-rate probability |
| **Constant-mean MSE** | Train-normal channel mean | Tests whether a neural AE beats predicting the mean | `train`-normal p95 or `val` rule |
| **Train-normal min/max OOB** | Raw train-normal min/max | Strong precision on excursions; blind to `flatline` | Zero margin (plus `val`-checked margin) |
| **Regime-aware range rule** | `sensor_data` + `machine_state` | Removes idle/running masking; unavailable on SKAB | Per-regime train-normal min/max or quantile |
| **Causal rolling std / `|diff1|`** | Window of past `L` steps | Catches `flatline` (`std=0`) and `spike`; weaker on slow drift | `train`-normal lower/upper percentile, tuned on `val` |
| **IsolationForest** | Scaled tabular row or lag features | Fast non-deep unsupervised baseline; ignores sequence order unless lagged | Score threshold selected on `val` |
| **Standalone MLP** | Same lagged window & features as GNN | Mandatory non-graph baseline for future sensor-level GNN | Threshold selected on `val` |
