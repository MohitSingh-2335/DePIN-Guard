# Virtual Factory — Future Graph Topology & Node Feature Specification

**Status:** Documentation specification only. No GNN is implemented or trained yet.  
**Rule:** Do not invent unmodeled edges and do not claim that every connected neighbor has physically failed or that a GNN proves causation.

## 1. Directed Physical Influence vs Information-Aggregation Edges

The implemented process (`EDGE_LIST` in `process_simulator.py`) has **6 nodes** (`C0..C5`) and **7 directed edges**:

| Edge | Physical / Operational Relation | Reverse Information-Aggregation Direction (for future GNN) | Why Reverse Aggregation Helps |
| --- | --- | --- | --- |
| `C0 -> C2` | Electrical supply voltage | `C2 -> C0` (electrical load response) | Pump bearing wear raises `C0.total_current_a` via Kirchhoff's law; comparing `C0.bus_voltage_v` vs `C2` separates a bus sag from motor overload |
| `C0 -> C5` | Electrical supply voltage | `C5 -> C0` (electrical load response) | Cooler fouling reduces `I_cool` and shifts `C0.total_current_a` without changing `C0.bus_voltage_v` |
| `C1 -> C2` | Fluid supply head (`P_in`) | `C2 -> C1` (demand pull) | Pump flow changes propagate immediately into `C1.inflow_lps` makeup demand |
| `C2 -> C3` | Pressurized fluid flow | `C3 -> C2` (hydraulic backpressure) | Jamming `C3` closed immediately raises `C2.discharge_bar` and drops `C2.flow_lps` |
| `C3 -> C4` | Throttled inflow (`q_pump`) | `C4 -> C3` (already physical control edge) | Level changes in `C4` feed back into `C3` valve position |
| `C4 -> C5` | Hot effluent flow (`T2`) | `C5 -> C4` (downstream confirmation) | Delayed `C5.outlet_temp_c` shift confirms whether a `C4` reading is a real thermal change vs a sensor glitch |
| `C4 -> C3` | PI control feedback | `C3 -> C4` (already fluid edge) | Valve movement explains subsequent `C4.level_m` recovery |

Keep the **edge type tag** (`physical_fluid`, `physical_electrical`, `control_feedback`, vs `reverse_aggregation`) explicit in any future graph builder so directional causality hypotheses can be tested against an undirected or no-edge ablation.

## 2. Heterogeneous Sensors -> Fixed-Dimensional Node Features

Components have different sensor counts (`C0: 2`, `C1: 2`, `C2: 4`, `C3: 3`, `C4: 3`, `C5: 3`). Do **not** fabricate fake channels to equalize them. For a future synchronized `1.0 s` graph snapshot at timestamp `t`, build each node vector `x_i(t)` with a clean fixed-size summary derived strictly from allowlisted observations and **train-fitted local models**:

1. **Local anomaly score** (`1` dim): standardized residual or out-of-range score from component `i`'s local temporal detector (plus optional calibrated binary/flag).
2. **Causal temporal summaries** (`3` dims): short rolling mean, slope/trend, and rolling std of the local score over trailing `W` steps (e.g., `10 s` or `30 s`).
3. **Padded per-sensor signed residual summary** (`4` dims) + **sensor availability mask** (`4` dims): actual per-sensor standardized residuals placed in slots `0..k_i-1` with zeros and mask `0` for unused slots (`k_i < 4`).
4. **Observable context** (`5` dims): one-hot `regime_command` (`3`), scaled `demand_setpoint_lps` (`1`), scaled `ambient_temp_c` (`1`).
5. **Component identity** (`6` dims): one-hot `C0..C5`.

Total illustrative fixed width: `23` dims per node, zero forbidden metadata (`assert_no_metadata_leakage` enforced). All scalers and local detectors remain strictly train-fitted on clean normal runs (`train` only).

## 3. Incident Representation & Mandatory Simple Baselines

- Single-origin cascades (`C3` stuck) and shared-bus disturbances (`C0` sag) form connected affected subgraphs with lagged onset times.
- Simultaneous independent faults (`C2` + `C5`) keep separate `incident_id` records so future evaluation checks whether relational grouping merges unrelated incidents.
- Sensor glitches (`C4.temp_c` flatline, `C2.discharge_bar` spike) test whether neighborhood consistency helps distinguish measurement faults from equipment faults.
- Future GNN experiments must be compared against: independent local detectors, temporal coincidence rules, 1-hop neighbor aggregation, a matched non-graph MLP, and a no-edge ablation.
