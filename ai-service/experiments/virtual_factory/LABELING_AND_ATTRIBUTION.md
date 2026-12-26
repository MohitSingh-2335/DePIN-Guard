# Virtual Factory — Frozen Labeling Rules and Multiple-Incident Attribution

**Simulator Version:** `1.0.0` (frozen `OpenFeedCoolingSimulator`: `6` components, `17` sensors, `7` directed edges, open feed-and-cooling topology).  
**Status:** Operational simulator definitions for offline ML benchmarking — **not** independently measured plant equipment damage.

## 1. Distinct Ground-Truth Concepts

Every generated run separates these eight concepts inside `ground_truth` (never inside model feature matrices):

1. **Injected fault origin (`origin_component`):** The component where a `FaultSpec` was injected (e.g., `C2` for `bearing_wear`, `C3` for `valve_stuck_closed`).
2. **Injected fault interval (`[injected_start_s, injected_end_s)`):** Simulation time during which the fault term is scheduled (`active_level(t) > 0` for `start_s + dt_s` onward when `ramp_s > 0`).
3. **Physical component response (`physical_response_step`):** True noise-free latent state deviates from the paired clean counterfactual run (`seed`, schedule, ambient, and noise stream matched).
4. **Observed measurement anomaly (`observed_glitch_step`):** Observed sensor reading deviates from the paired clean run during an observation-only glitch (`sensor_flatline`, `sensor_spike`) while latent state stays identical (`max_latent_diff == 0.0`).
5. **Affected-component interval (`[first_affected_s, last_affected_s]`, `affected_step`):** Operational label marking when a component's deviation exceeds `sigma_mult * noise_std` for `min_consecutive` steps (`1` step for `sensor_spike`). **An affected component is NOT necessarily physically damaged** — e.g., `bearing_wear` in `C2` raises `C0.total_current_a` via Kirchhoff's law without damaging `C0`.
6. **Recovery interval (`recovery_step`, `recovered_by_end`, `recovery_after_end_s`):** Steps at or after `injected_end_s` where the component still deviates from the paired clean run. Incomplete settling at run end (`t = 599 s`) is marked `recovered_by_end = false` and `recovery_after_end_s = null`. **Recovery steps are excluded from normal-only baseline fitting.**
7. **Sensor-only malfunction (`is_glitch_step`):** Observation-layer fault separated from physical equipment damage.
8. **Independent incident IDs (`incident_id`):** Distinct string identifier per injected `FaultSpec` (e.g., `tr_0042_A`, `tr_0042_B`), preserved even when two faults overlap in time.

## 2. Frozen Primary Labeling Rule

Frozen before model training or validation scoring (`PRIMARY_LABEL_RULE` in `dataset_builder.py`):

- `sigma_mult = 3.0` (deviation normalized by each sensor's configured Gaussian `noise_std`).
- `min_consecutive = 3` (reduces stray single-step threshold flicker on physical faults and flatlines).
- `spike_min_consecutive = 1` (instantaneous sensor spikes may last `2..6 s`).
- Physical faults (`bearing_wear`, `hx_fouling`, `power_sag`, `valve_stuck_closed`, `vessel_leak`) are labeled on **true latent state** vs paired clean run.
- Sensor-only glitches (`sensor_flatline`, `sensor_spike`) are labeled on **observed telemetry** vs paired clean run (and verified to keep latent state unchanged).

**Sensitivity check (on `val` only, before finalizing baselines):** Compare `(sigma_mult, min_consecutive)` across `(2.5, 3)`, `(3.0, 3)`, `(3.5, 3)`, and `(3.0, 5)` to measure how stable component-level affected sets and positive fractions remain.

## 3. Multiple-Incident Attribution (4-Way Counterfactual)

For every `simultaneous_independent` run with incidents `A` and `B`, `dataset_builder.py` runs **four** synchronized simulations using the identical seed, initial regime, regime schedule, ambient temperature, and measurement noise stream:

1. `clean`: `faults = []`
2. `a_only`: `faults = [A]`
3. `b_only`: `faults = [B]`
4. `combined`: `faults = [A, B]`

Per component, the ground-truth record stores `affected_by_a`, `affected_by_b`, `affected_in_combined`, `incident_ids` (list of attributing incident IDs), `interaction_flag` (`none`, `single_incident`, `overlapping_both`, `emergent_combined_only`, or `cancelled_in_combined`), and `max_non_additivity_sigma = max(|(combined - clean) - ((A - clean) + (B - clean))| / noise_std)`.

This avoids falsely assuming combined physical effects are always linear or additive (for example, `bearing_wear` raises `C2` pump current while `hx_fouling` lowers `C5` cooler flow and current, so their effects partially cancel on `C0.total_current_a`).

## 4. Note on Held-Out `vessel_leak`

`vessel_leak` is excluded from `train` and `val` model development and reserved for `locked_test` (`seeds 3000..3099`). Because an earlier single-run mechanical sanity check ran on isolated dev seed `999`, `vessel_leak` is described honestly as **held out from model training and selection**, not unknown to the simulator authors.
