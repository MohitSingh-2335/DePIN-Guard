# What the saved anomaly models detect

**The deployed LSTM missed 603 of 735 labeled validation endpoints.** Its 78.72% accuracy was only 0.17 percentage points above always predicting normal. Recall was 17.96% on the composite label. Neither the labels nor this evaluation establish a particular failure mechanism, drift-specific recall, sabotage or safe operating conditions.

This report describes the bundled checkpoints. See the [data card](../data-card.md) for source clocks, feature units and label construction, [architecture](../architecture.md) for the running service and [reproduction guide](../reproduction.md#saved-model-evaluation) for read-only evaluation.

## Three different operations

| Operation | Input and output |
|---|---|
| [Training](../../ai-service/train_lstm.py) | Constructs the joined stream, filters the training prefix using labels, fits the scaler, minimizes reconstruction error and writes the scaler, weights, cutoff and metrics. Rerunning overwrites artifacts. The script does not fix all randomness. |
| [Offline evaluation](../../ai-service/evaluate_models.py) | Rebuilds the rounded data, uses saved parameters and scores complete windows. Also checks injected changes and the historical GCN. Reads both checkpoints. |
| [CPU inference](../../backend/ai_engine.py) | `AnomalyDetector` loads `lstm_autoencoder.pth`, `scaler_params.json` and `threshold.txt`. It scores one device arrival at a time. The browser's historical metric cards come from [metrics.json](../../ai-service/metrics.json). Runtime counters have no ground truth. |

## From CSVs to windows

1. Pivot ten readings per sensor timestamp. Pair the 17,280 September 2026 timestamps (30 s) by position with the first 17,280 January 2026 PLC `process_time` rows (12 s). Combine any sensor anomaly with `emergency_stop` by logical OR. This artificial stream has 4,021 positives. There are no simultaneous measurements across sources.
2. Order each vector as `temperature, vibration, power_usage, current_avg, voltage_avg, pressure`. Split by row before fitting. Indices 0–13,823 form the training prefix and 13,824–17,279 the validation suffix. Retain only 10,541 normal training rows. Fit `MinMaxScaler` on those six columns. Labels select training data but do not enter the network.
3. For channel $j$ with training extrema $a_j,b_j$, apply the saved affine transform without clipping. The exported `min` is an offset. The observed minimum is `data_min`.

$$
z_j=x_j\,\mathrm{scale}_j+\mathrm{min}_j=\frac{x_j-a_j}{b_j-a_j}
$$

4. Both scripts start a length-30 window at each `i` in `range(N - 30)`. Each covers rows `i` through `i + 29`. The last possible window is omitted. The training tensor is float32 `[10511, 30, 6]`. Removing positives first makes 4,769 windows bridge time gaps. Validation keeps all 3,456 rows and forms `[3426, 30, 6]`. Its target is the label at the **last** step, local indices 29–3,454 inclusive. The initial 29 rows supply context and the last row is unused.

## Reconstruction and threshold

`LSTMAutoencoder.forward` passes the entire encoder output sequence into the decoder. Both are single-layer, unidirectional `nn.LSTM` modules with `batch_first=True`. Each starts with its own default zero state. There is no repeated latent vector or separate output projection.

| Stage | Input | Output | Parameters |
|---|---|---|---:|
| Encoder | `[B, 30, 6]` | `[B, 30, 64]` | 18,432 |
| Decoder | `[B, 30, 64]` | `[B, 30, 6]` | 1,728 |

For input width $p$ and hidden width $h$, four gates each have input weights, recurrent weights and two bias vectors. That gives $4h(p+h+2)$ parameters per layer, **20,160** total. The input, forget and output gates regulate writing the candidate $g_t$, retaining memory and exposing the hidden state.

$$
c_t=f_t\odot c_{t-1}+i_t\odot g_t,\qquad h_t=o_t\odot\tanh(c_t)
$$

Training uses Adam with learning rate 0.001 and one full-batch update per epoch for 30 epochs. The target is the input itself. `MSELoss` averages across **all** windows, times and channels.

$$
L=\frac{1}{180B}\sum_{b=1}^{B}\sum_{t=1}^{30}\sum_{j=1}^{6}(z_{btj}-\hat z_{btj})^2
$$

After fitting, compute the **final-step** error $e$ for each normal training window. Its 95th percentile gives the cutoff $T$, saved to six decimal places as [0.163046](../../ai-service/threshold.txt). The cutoff uses raw reconstruction errors. It does not fix a future false alarm rate.

## Scoring a new arrival

`predict` scales the six finite values and appends them to a length-30 deque keyed by device. It left-pads a short copy with the earliest available vector. A new device's first input can therefore be 30 copies of one reading. Startup previews can already have populated some buffers. Each call reconstructs `[1, 30, 6]` in inference mode. No recurrent state carries across calls. Process restarts discard the deques.

Let $z_j$ and $\hat z_j$ be the latest input and reconstruction. The range term uses only the largest excursion beyond the training interval, across all six channels.

$$
e=\frac{1}{6}\sum_{j=1}^{6}(z_j-\hat z_j)^2,\qquad
d=\max_{1\le j\le6}\max(0,-z_j,z_j-1)
$$

$$
s=\mathrm{round}(e+2Td,6),\qquad \mathrm{flag}=(s>T)
$$

Equality stays normal. The evaluator applies the same penalty before a strict comparison without serving's final rounding. Training-time validation also uses its in-memory percentile before export rounding. Per-device replay, padding and timing differ from the contiguous offline suffix.

**Worked example.** A hypothetical API temperature of 25.299 °C maps to $(25.299-20.91)/(24.90-20.91)=1.1$. Suppose every other channel is in range, and only the temperature reconstruction has a residual of 0.90. Then $d=0.1$ and $e=0.90^2/6=0.135$. Adding $2(0.163046)(0.1)=0.0326092$ yields a rounded score of **0.167609**. The penalty takes this example over the cutoff. The assumed reconstruction is illustrative.

For a flag, the detector maps the score-to-cutoff ratio to medium, high (at least 1.35) or critical (at least 2). Confidence and descriptions are heuristic. UI status labels may aggregate all flags. A missing historical score is unavailable and a valid zero remains zero.

## Historical validation results

| Composite label at endpoint | Flagged | Predicted normal | Total |
|---|---:|---:|---:|
| Positive | 132 true positives (TP) | 603 false negatives (FN) | 735 |
| Normal | 126 false positives (FP) | 2,565 true negatives (TN) | 2,691 |
| Total | 258 | 3,168 | 3,426 |

| Measure | Calculation | Interpretation |
|---|---|---|
| Accuracy | (TP + TN) / all = 2,697 / 3,426 = **78.72%** | Correct endpoint decisions |
| Precision | TP / (TP + FP) = 132 / 258 = **51.16%** | Share of alerts with a positive label |
| Recall | TP / (TP + FN) = 132 / 735 = **17.96%** | Share of labeled positives found |
| F1 | 2TP / (2TP + FP + FN) = 264 / 993 = **26.59%** | Harmonic mean of precision and recall |
| Always normal | 2,691 / 3,426 = **78.55%** | No flags and zero recall |

The model finds 132 positives at the cost of 126 false alarms, a net gain of six correct decisions. Consecutive windows overlap by 29 readings. These counts measure endpoints. Several may belong to one incident. Pressure alone separates the stop component in the joined slice. Omitted humidity, collapsed phases and mismatched clocks limit what the test can show. There is no independent industrial test set here.

## Controlled injection check

The evaluator filters the entire stream to normal rows, takes the last 20% of that filtered sequence and builds windows again. With NumPy seed 42 it samples 150 unchanged windows without replacement. The 50 modified copies use the first 50 selected indices shifted by 100 modulo the available window count. These are **additions in scaled units**, with zero-based injection index `k`.

| `k` | Changed samples | Added value |
|---|---|---|
| 0–17 | Last vibration | `1.8 + 0.05k` |
| 18–29 | Last three temperatures | `1.5 + 0.05k` |
| 30–33 | Last temperature | `0.08` |
| 34–49 | Last pressure | `2.0 + 0.05k` |

Both raw error and penalized scoring yield TP 47, FP 9, TN 141 and FN 3. Accuracy is 188/200 (94.00%), precision 47/56 (83.93%), recall 47/50 (94.00%) and F1 94/106 (88.68%). The check measures sensitivity to chosen perturbations. Its constructed class balance and amplitudes cannot estimate performance in the field.

## Historical DeviceGCN

PR #4 retired the five-minute backend scheduler and its shared-buffer race (DG-19). The [pure PyTorch model](../../ai-service/gnn_model.py), [training script](../../ai-service/train_gnn.py) and `gnn_model.pth` remain offline. Running `gnn_model.py` alone checks shapes with random inputs. Use the evaluator for checkpoint predictions.

Each graph treats 33 consecutive rows as simultaneous nodes, with assumed bidirectional neighbor and utility links plus self-loops. For adjacency $A$ and diagonal degree matrix $D$, each `GraphConvolution` applies a linear map then mixes neighbors.

$$
H'=D^{-1/2}AD^{-1/2}(HW+b)
$$

Two layers map `[33, 6] → [33, 16] → [33, 2]` with 146 parameters, ReLU and training dropout 0.2 between layers. Log-softmax and supervised negative log likelihood use per-node labels. Evaluation takes the larger class score. No PyTorch Geometric dependency is involved.

| Input preparation | TP / FP / TN / FN | Accuracy | Precision | Recall | F1 |
|---|---|---:|---:|---:|---:|
| Training record, only energy rounded | 452 / 74 / 2,650 / 289 | 89.52% | 85.93% | 61.00% | 71.35% |
| Evaluator, six rounded channels | 453 / 72 / 2,652 / 288 | 89.61% | 86.29% | 61.13% | 71.56% |

The 22 December 2026 evaluation record traced three changed predictions among 3,465 nodes to rounding (maximum scaled difference 0.001767). Changing scaling precision alone flipped none. The 105 final non-overlapping snapshots span rows 13,794–17,258. The first 30 positions overlap the LSTM scaler's fitting prefix, which used only normal rows. Excluding snapshot 418 left 3,432 nodes with 89.51% accuracy and 71.38% F1. On the full 3,465 nodes the historical pressure rule alone had 225 TP, zero FP, 85.11% accuracy and 46.58% F1.

Different labels per evaluation unit, preprocessing and overlapping fit ranges preclude a head-to-head deployment claim. Meaningful graph evidence would require synchronized devices, justified topology, consistent preprocessing, disjoint splits and comparable non-graph baselines.

## Separate offline research

The [published experiment guide](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/README.md) covers two independent benchmarks. The ten-channel sensor study compares statistical baselines with LSTM reconstruction and forecasting without joining PLC rows. The SKAB pump benchmark keeps whole experimental runs together. Results depend on the split, warm-up and threshold selection. Neither benchmark measures the six-channel application's accuracy.

### When did simple rules compete with LSTMs?

These are **offline validation results** from [the frozen research files](https://github.com/MohitSingh-2335/DePIN-Guard/tree/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/) at `95510c1`. Neither study estimates the deployed model's performance. ROC-AUC measures how well scores rank positives above negatives across thresholds. F1 measures the balance of precision and recall **at a particular threshold**. The first F1 column uses a predetermined rule. The second selects the threshold that maximizes point F1 on the same validation data, so it is optimistic. Neither column uses point adjustment. Values are rounded.

#### Ten sensor channels without PLC data

The [sensor split](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/manifests/sensor_data_manifest.json) retains all ten channels without PLC data. The chronological split is 60% training, 20% validation and 20% previously inspected diagnostic data. The revised protocol aligns models at the 61st observation. It scores 3,396 validation timestamps including 613 positives and retains all 25 events. Operating regimes distinguish idle and running equipment.

| Detector | Predetermined cutoff | F1 at that cutoff | Validation-tuned F1 | ROC-AUC |
|---|---|---:|---:|---:|
| Range by regime | Any excursion beyond normal training limits | 0.8613 | 0.8632 | 0.8845 |
| Isolation Forest, causal features, 10 steps | Normal training score p95 | 0.6746 | 0.6769 | 0.8940 |
| Supervised MLP, 10 steps, chronological early stopping | Probability 0.5 | 0.7688 | 0.7932 | 0.9197 |
| LSTM autoencoder, regime context, last step | Normal training score p95 | 0.7769 | 0.8556 | 0.9467 |
| LSTM forecaster, regime context, next step | Normal training score p95 | 0.7685 | 0.8068 | 0.9243 |

The range rule had higher F1 even though the autoencoder ranked anomalies better. The published comparison of the **tuned autoencoder against the fixed range rule** gives an F1 difference of −0.0057 (paired 95% bootstrap interval −0.0406 to +0.0282, 12 blocks, 1,000 draws). This leaves the direction uncertain. Training labels, context and cutoff rules differ across methods.

See [revised baselines](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/revised_baseline_results.json) and [LSTM records and intervals](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/lstm_results.json), dataset `sensor_data_10ch`. The two LSTMs here use seed 42, 30 steps and 32 hidden units, with latent width 8 for reconstruction. Use `operating_points` and `paired_bootstrap_cis` in the [aligned comparison](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/run_lstm_experiments.py). The earlier [baseline series](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/baseline_results.json) used a different warm-up.

#### SKAB pump testbed

The [SKAB split](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/manifests/skab_v0_9_manifest.json) keeps whole runs together. The table uses the 10 validation runs only, with gaps over two seconds breaking sequences. The aligned scoring window leaves 9,905 observations including 3,489 positives. Warm-up excludes 35 of 45 gap-segmented events and truncates one, leaving nine intact and one partial. Event segments need not represent independent physical failures.

| Detector | Predetermined cutoff | F1 at that cutoff | Validation-tuned F1 | ROC-AUC |
|---|---|---:|---:|---:|
| Global training range | Zero margin | 0.6358 | 0.6358 | 0.7306 |
| Isolation Forest, causal features, 10 steps | Normal training score p95 | 0.3347 | 0.5248 | 0.5687 |
| Supervised MLP, 10 steps, run-grouped early stopping | Probability 0.5 | 0.2786 | 0.5184 | 0.6173 |
| Prefix autoencoder, original scale | Normal training score p95 | 0.4008 | 0.6620 | 0.8035 |
| Prefix autoencoder, scale floor 0.10 | Normal training score p95 | 0.3690 | 0.5346 | 0.6308 |
| Prefix autoencoder, scale floor 0.25 | Normal training score p95 | 0.2494 | 0.5248 | 0.5812 |

[Prefix calibration](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/run_skab_prefix_stability.py) estimates each channel's scale from the first 60 observations of a run. These are observations, not necessarily seconds. The floors impose a minimum scale of 10% or 25% of the training standard deviation. Both floors reduced ranking quality in this comparison. The original autoencoder exceeded the range rule’s F1 only after tuning on validation. At training p95 it missed 2,614 of 3,489 positives. For the 0.10 floor versus the range rule, the tuned F1 difference was −0.1012 (paired 95% interval −0.2572 to +0.0675, 10 runs, 1,000 draws).

Sources are the [prefix study](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/skab_prefix_stability_results.json) (`global_train_minmax_oob` and `ae_skab_prefix60` final-step MSE records) and [revised SKAB baselines](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/revised_baseline_results.json). No reserved test outcome is reported.

### Why mix rules and neural detectors?

The [factory model](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/DESIGN.md) generates faults and corresponding no-fault trajectories to label [affected components](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/LABELING_AND_ATTRIBUTION.md). The table shows point F1 for those labels on 100 synthetic validation runs, 54,000 seconds per component after 60 seconds of warm-up per run. The [matched comparison](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_lstm_results.json) used 25 clean training runs for fitting, five for early stopping and five for calibration. Range rules use zero margin. The two 30-step LSTMs use the 99th percentile of normal calibration scores. These operating points have different false-alert costs.

| Component | Global range | Regime range | Reconstruction | Forecasting | Provisional choice |
|---|---:|---:|---:|---:|---|
| Power bus | 0.53213 | 0.53175 | 0.27491 | 0.26080 | Global range |
| Supply tank | 0.54977 | 0.58479 | 0.25376 | 0.11482 | Regime range |
| Pump | 0.77829 | 0.79951 | 0.87935 | 0.81149 | Reconstruction |
| Valve | 0.89233 | 0.88128 | 0.85289 | 0.87766 | Global range |
| Vessel | 0.69041 | 0.64282 | 0.73937 | 0.76857 | Forecasting |
| Cooler | 0.53314 | 0.53243 | 0.14873 | 0.69086 | Forecasting |

Rules were competitive on the bus, tank and valve. Sequence models improved point F1 on the other three, sometimes at substantial cost. For example, the vessel forecaster produced 41.47 false episodes per component-hour versus 1.87 for the global range rule before persistence filtering. These validation-informed choices need independent confirmation.

[Five-fold cross-fitting](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/crossfit_evidence.py) produced [training evidence](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_crossfit_evidence_summary.json) by scoring each held-out group of runs with local detectors fitted on other groups. This limits in-sample bias when training the association model. The pipeline also tracks whether alerts persist for three steps. The next comparison changes the target from one affected component to a shared incident.

### Do two simulated components share an incident?

A separate [virtual factory simulation](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/DESIGN.md) models six connected components and 17 sensor channels. A component can recover from one disturbance while another remains affected. Assigning one incident label to a whole run can therefore misclassify a pair at a particular second.

The [timestamp-specific attribution summary](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_attribution_v2_summary.json) compares component responses at the same run and second. The [temporal correction](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/temporal_attribution.py) moved 129 validation pairs at specific seconds from same to different incidents. The [corrected evaluation](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/corrected_correlation_eval.py) checks run and timestamp alignment and excludes ambiguous or cancelled pairs from loss and scoring. It retains 809,702 of 810,000 validation pair observations and masks 298. The older run-level comparison is provisional.

Each of 54,000 validation seconds contributes 15 candidate pairs before masking. The rules require both components to have persistent alerts in a trailing 10-second window. The one-hop rule also requires a direct connection. The matched non-graph MLP uses a fixed probability cutoff of 0.5 for component and pair outputs. A factory alert episode is a continuous stretch with at least one component flagged. It counts as false only if no component is affected at any time during that stretch. The rate uses 15 simulated factory-hours. False merges count individual pairs instead.

| Method on synthetic validation | Pair F1 | False merges among 737 different-incident pairs | False alert episodes per simulated factory hour |
|---|---:|---:|---:|
| Temporal coincidence within 10 seconds | 0.59536 | 568 | 1.733 |
| One-hop topology within 10 seconds | 0.35899 | 50 | 1.733 |
| Matched non-graph multilayer perceptron (MLP v2) | 0.91965 | 8 | 6.400 |

The [corrected results](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_corrected_correlation_results.json) show a trade-off. The MLP made fewer false associations but raised more false alert episodes across the factory. The paired 95% bootstrap interval for the MLP’s pair F1 gain over one-hop was +0.5348 to +0.5862 (100 validation runs, 1,000 draws). Only six validation runs supplied the 737 different-incident observations. Repeated seconds within a run are dependent. The early-stopping fold also contributed indirectly through the local detector evidence. Pair F1 measures whether two components share an incident at one instant. It cannot establish a physical cause or demonstrate end-to-end incident grouping.

The [relational GNN and no-edge comparison](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/GNN_CONTRACT.md) is a design proposal. It has no implementation or measured result. It is separate from the historical DeviceGCN above.

The public branch includes source, manifests and summaries. Some datasets, model checkpoints, intermediate evidence and predictions are outside Git. The application needs none of those research files.

### What can I reproduce?

- **Inspect results** using the linked JSON and [checkpoint manifest](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/checkpoints_manifest.json). The inventory grew from 28 to 40 experimental checkpoints after 12 local models. Their metadata and hashes are public. The weights are outside Git. The [eight original model and data artifacts](../reproduction.md#check-the-inputs) are separate and bundled.
- **Run the application** or [evaluate its saved models](../reproduction.md#saved-model-evaluation) with the documented application dependencies. No research dataset or training is needed.
- **Regenerating research** involves separate data preparation, simulation and fitting. SKAB files, generated factory data, intermediate evidence and MLP predictions are outside Git. Some research tests require them or train models. Factory scripts also import matplotlib and psutil beyond the listed AI requirements. The full research workflow has no verified fresh-clone procedure.
- **Historical fits** include 12 local models and 15 cross-fit runs made before the [local](https://github.com/MohitSingh-2335/DePIN-Guard/commit/30437fb88a36b728ba5ae1c9fda14e64991288f9) and [cross-fit](https://github.com/MohitSingh-2335/DePIN-Guard/commit/8db677d5805eb4a8c0142cba522e44241a3684db) seed-order fixes. Setting seeds before model construction helps future runs. It cannot recover the original initial weights.
