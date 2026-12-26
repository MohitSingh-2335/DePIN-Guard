# Final Compact GNN Contract (Milestone B3B)

**Status:** Design contract only — zero GNN code implemented or trained yet.  
**Target Comparison:** Single matched experiment against `matched_nongraph_mlp_v2`, `one_hop_topology_10s`, `temporal_coincidence_10s`, and a genuine `no_edge_gnn` ablation on `attribution_v2` timestamp-specific targets + `y_valid` mask (`train` / `val` only; `locked_test` stays sealed).

## 1. Graph & Node Features (`6` Nodes, `25` Features Each)

- **Nodes:** `C0..C5` (`Power_Bus`, `Supply_Tank`, `Feed_Pump`, `Control_Valve`, `Process_Vessel`, `Cooling_Unit`).
- **Node input vector (`25` dims — identical observable info to `matched_nongraph_mlp_v2`):**
  - `14` local evidence dims: `[cal_score, cal_score_roll_mean_10, cal_score_roll_std_10, cal_score_slope_10, persist_alert, stag_alert, res_0..3, sensor_mask_0..3]`.
  - `5` observable context dims: `[regime_is_idle, regime_is_nominal, regime_is_high_load, demand_setpoint_lps, ambient_temp_c]`.
  - `6` explicit component-identity one-hot dims: `[is_C0 .. is_C5]` (prevents omitting equipment identity that the flattened MLP receives implicitly through fixed column slots).
- **Preprocessing:** Fit standardization strictly on `fit_mask` (`folds 0..3`); keep `sensor_mask_0..3` and component identity intact.

## 2. Relations & Message-Passing Edges (No Duplicated `C3<->C4` Edges)

- **Physical directed edges (`7`, from `EDGE_LIST`):**
  - `electrical`: `C0 -> C2`, `C0 -> C5`
  - `fluid`: `C1 -> C2`, `C2 -> C3`, `C3 -> C4`, `C4 -> C5`
  - `control`: `C4 -> C3`
- **Reverse information-aggregation edges (`5` additional directions only — excluding `C3 -> C4` and `C4 -> C3` which already exist above):**
  - `reverse_agg`: `C2 -> C0`, `C5 -> C0`, `C2 -> C1`, `C3 -> C2`, `C5 -> C4`

## 3. Architecture (~`11,266` Parameters, Pure PyTorch — Zero PyG)

- **Shared node encoder:** `Linear(25, 32) -> ReLU`.
- **Two relational message-passing layers (`hidden = 32`):**
  - Bias-free relation matrices `W_rel` (`32 -> 32`) per relation (`electrical`, `fluid`, `control`, `reverse_agg`), plus self transformation `W_self` (`32 -> 32`, with bias), mean incoming aggregation per relation, and `ReLU`.
- **Shared component head:** `Linear(32, 1)` applied to each node -> `6` affected logits.
- **Shared symmetric unordered pair head (`15` pairs):** For `{i, j}` (`i < j`), concatenate `[h_i + h_j, |h_i - h_j|, h_i * h_j]` (`96` dims) -> `Linear(96, 1)` -> `15` same-incident logits (guarantees symmetry and permits overlapping incident membership).

## 4. Genuine `no_edge_gnn` Ablation & Evaluation Controls

- **`no_edge_gnn` ablation:** Identical encoder, self transformations, component head, and symmetric pair head with **all inter-node messages disabled** (report active parameter count explicitly).
- **Training controls:** Exact same `evidence_train_oof` folds `0..3` fit / fold `4` internal early-stopping selection, `set_all_seeds(42)` **before** model construction, `BCEWithLogitsLoss` (component mean + **validity-masked** pair mean, equal weights), Adam `lr=0.001`, batch `256`, patience `6`, threshold `0.5`.
- **Snapshot evaluation note:** Evaluates continuous synchronized snapshots (`54,000` `val` steps). Event-trigger gating (requiring an instantaneous `persist_alert == 1`) would exclude `2,792` positive pair-steps on `val` (under v1 audit counts); evaluate gating separately before claiming trigger-gated coverage.
- **Artifacts required:** Save weights, scaler params, config, predictions, checksums, and paired run-level bootstrap CIs. Remember: a negative GNN result vs `matched_nongraph_mlp_v2` is still a valid scientific outcome.
