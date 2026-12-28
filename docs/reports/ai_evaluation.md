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

### Do two simulated components share an incident?

A separate [virtual factory simulation](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/DESIGN.md) models six connected components and 17 sensor channels. A component can recover from one disturbance while another remains affected. Assigning one incident label to a whole run can therefore misclassify a pair at a particular second.

The [timestamp-specific attribution summary](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_attribution_v2_summary.json) compares component responses at the same run and second. The corrected evaluation excludes ambiguous or cancelled pairs from loss and scoring. It retains 809,702 of 810,000 validation pair observations and masks 298. The older run-level comparison is provisional.

| Method on synthetic validation | Pair F1 | False merges among 737 different-incident pairs | False alert episodes per simulated factory hour |
|---|---:|---:|---:|
| Temporal coincidence within 10 seconds | 0.59536 | 568 | 1.733 |
| One-hop topology within 10 seconds | 0.35899 | 50 | 1.733 |
| Matched non-graph multilayer perceptron (MLP v2) | 0.91965 | 8 | 6.400 |

The [corrected results](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/results/virtual_factory_corrected_correlation_results.json) show a trade-off. The MLP made fewer false associations but raised more false alert episodes across the factory. Only six validation runs supplied the 737 different-incident observations. Repeated seconds within a run are dependent. The early-stopping fold also contributed indirectly through the local detector evidence. Pair F1 measures whether two components share an incident at one instant. It cannot establish a physical cause or demonstrate end-to-end incident grouping.

The [relational GNN and no-edge comparison](https://github.com/MohitSingh-2335/DePIN-Guard/blob/95510c18863366e26dc2a2640d859553f1b17e8f/ai-service/experiments/virtual_factory/GNN_CONTRACT.md) is a design proposal. It has no implementation or measured result. It is separate from the historical DeviceGCN above.

The public branch includes source, manifests and summaries. Some datasets, model checkpoints, intermediate evidence and predictions are outside Git. The application needs none of those research files.
