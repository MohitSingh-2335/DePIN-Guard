# Minimal Stateful Virtual Industrial Process — Design Baseline

**Status:** Explicitly synthetic educational process model (NOT a validated digital twin, NOT plant-certified physics).  
**Location:** `ai-service/experiments/virtual_factory/` (isolated from production; excluded from Docker via `.dockerignore`).  
**Architecture Type:** **Open** once-through feed-and-cooling process (`6` components, `17` measured sensors, zero return loop). External utility feed enters `C1: Supply_Tank` and cooled process effluent exits `C5: Heat_Exchanger` (`Cooling_Unit`).

## 1. Purpose & Component Roles

The process warms/holds utility liquid inside `C4: Process_Vessel` under a regulated flow and cools the exiting stream in `C5: Cooling_Unit` before discharge. `C0: Power_Bus` supplies shared electrical power to both powered machines (`C2` and `C5`).

| ID | Name | Type | Role |
| --- | --- | --- | --- |
| `C0` | `Power_Bus` | `electrical_supply` | Shared 400 V 3-phase-equivalent bus feeding `C2` and `C5` |
| `C1` | `Supply_Tank` | `tank` | Open atmospheric buffer tank (`A1 = 2.0 m^2`, `H_max = 3.0 m`) with external makeup feed |
| `C2` | `Feed_Pump` | `pump` | Centrifugal feed pump drawing from `C1` and discharging through `C3` |
| `C3` | `Control_Valve` | `valve` | PI-controlled throttling valve regulating `C4` level |
| `C4` | `Process_Vessel` | `vessel` | Open mixing/holding tank (`A2 = 1.5 m^2`, `H_max = 3.0 m`) receiving process heat `Q_proc` |
| `C5` | `Cooling_Unit` | `heat_exchanger` | Powered shell-and-tube cooler rejecting heat into an external chilled-water circuit |

## 2. Directed Dependencies

```mermaid
flowchart LR
    C0["C0: Power_Bus (electrical)"] -->|"power"| C2["C2: Feed_Pump"]
    C0 -->|"power"| C5["C5: Cooling_Unit"]
    C1["C1: Supply_Tank"] -->|"fluid"| C2
    C2 -->|"fluid + head"| C3["C3: Control_Valve"]
    C3 -->|"throttled fluid"| C4["C4: Process_Vessel"]
    C4 -->|"hot outflow"| C5
    C4 -.->|"PI level feedback (control)"| C3
```

- **Fluid edges:** `C1 -> C2 -> C3 -> C4 -> C5` (with reverse backpressure coupling `C3 -> C2` solved via the algebraic hydraulic head balance).
- **Electrical edges:** `C0 -> C2` and `C0 -> C5` (Kirchhoff current sum `I_bus = I_pump + I_cool`).
- **Control edge:** `C4.level_m -> C3.cmd_pos` (simple PI controller with anti-windup).

## 3. Sensors, Units & Context

**Observable context (available at inference):** `regime_command` (`idle`, `nominal`, `high_load`), `demand_setpoint_lps` (`L/s`), `ambient_temp_c` (`C`).  
**Forbidden metadata (evaluation only, NEVER model features):** `run_id`, `scenario_id`, `seed`, `incident_id`, `fault_type`, `origin_components`, `injected_start_s`, `injected_end_s`, `affected_timeline`, `true_latent_state`, `is_sensor_glitch`, `is_fault`, `fault_params`.

| Component | Measured Sensors (Units) |
| --- | --- |
| `C0` | `bus_voltage_v` (`V`), `total_current_a` (`A`) |
| `C1` | `level_m` (`m`), `inflow_lps` (`L/s`) |
| `C2` | `flow_lps` (`L/s`), `discharge_bar` (`bar`), `current_a` (`A`), `vibration_mms` (`mm/s`) |
| `C3` | `valve_pos_pct` (`%`), `outlet_bar` (`bar`), `delta_p_bar` (`bar`) |
| `C4` | `level_m` (`m`), `temp_c` (`C`), `outflow_lps` (`L/s`) |
| `C5` | `outlet_temp_c` (`C`), `coolant_flow_lps` (`L/s`), `current_a` (`A`) |

## 4. Simplified State Equations (Dimensional SI Consistency)

Constants: `dt = 1.0 s`, `rho = 1000.0 kg/m^3`, `g = 9.81 m/s^2`, `c_p = 4184.0 J/(kg*K)`. Flow conversion: `q_m3s = q_lps * 0.001`.

1. **Supply tank mass balance (`C1`):** `h1(t+dt) = h1(t) + ((q_in_0 - q_pump) * 0.001 / A1) * dt`. Makeup valve regulates `h1 -> 2.0 m` (`q_in_0 in [0, 25] L/s`).
2. **Hydraulic pump-valve equilibrium (`C2`, `C3`):**
   - `n_eff = u_pump * v_pu` (speed target scaled by per-unit bus voltage).
   - `P_in = rho * g * h1 / 1e5` (`bar`), `P_v2 = rho * g * h2 / 1e5` (`bar`), `P_shutoff = 3.2 * n_eff^2` (`bar`).
   - `R_pump = 0.006`, `R_line = 0.006`, `R_valve(o_v) = 0.010 / max(o_v, 0.10)^2` (`bar / (L/s)^2`).
   - `q_pump = sqrt(max(0, P_shutoff + P_in - P_v2) / (R_pump + R_line + R_valve))` (`L/s`).
   - `P_disch = P_in + P_shutoff - R_pump * q_pump^2`, `delta_p_valve = R_valve * q_pump^2`, `P_outlet = P_disch - delta_p_valve`.
3. **Valve actuator & PI control (`C3`):** `err = h2_sp - h2`, `cmd = clamp(0.65 + 1.5*err + 0.008*int_err, 0.15, 0.95)`, first-order lag `tau_v = 8.0 s` (reads latent `h2` directly, with anti-windup when saturated or jammed). Stuck-valve fault pins `o_v` to a restricted opening.
4. **Process vessel mass & energy balance (`C4`):**
   - `q_out = demand_lps * sqrt(h2 / 1.6)` (`L/s`), plus optional held-out `q_leak`.
   - `h2(t+dt) = h2(t) + ((q_pump - q_out - q_leak) * 0.001 / A2) * dt`.
   - `dT2/dt = (rho * q_pump * 0.001 * c_p * (T_feed - T2) + Q_proc) / (rho * A2 * h2 * c_p)` (`K/s`).
5. **Powered heat exchanger (`C5`):**
   - `q_cool = q_cool_sp * v_pu * (1 - 0.55 * hx_fouling)` (`L/s`).
   - `eps = 0.88 * (q_cool / (q_cool + 4.5)) * (1 - 0.50 * hx_fouling)`.
   - `T_out(t+dt) = T_out(t) + ((T2 - eps * (T2 - T_amb) - T_out(t)) / tau_hx) * dt`, `tau_hx = 15.0 s`.
6. **Electrical currents & vibration (`C0`, `C2`, `C5`):**
   - Pump power `P_hyd = (q_pump * 0.001) * max(0, P_disch - P_in) * 1e5` (`W`). `I_pump = 2.5 + P_hyd / (0.68 * sqrt(3) * V_bus * 0.85) + 2.8 * bearing_wear`.
   - Cooler current `I_cool = 1.4 + 0.0022 * q_cool^3 / max(v_pu, 0.5)` (`A`, simplified fan/pump cube-law load).
   - `I_bus = I_pump + I_cool` (`A`).
   - Vibration state lags (`tau_vib = 10.0 s`) toward `1.3 * n_eff^1.2 + 0.08 * q_pump + 4.5 * bearing_wear` (`mm/s`).

## 5. Initial Conditions, Normal Regimes & Fault Classes

- **Initial steady baseline (`nominal`):** `h1 = 2.0 m`, `h2 = 1.6 m`, `o_v = 0.65`, `T2 = 48.0 C`, `T_out = 31.5 C`, `vib = 2.1 mm/s`.
- **Normal regimes (smoothly ramped):** `idle` (`u=0.82, demand=7.4 L/s, Q_proc=520 kW, q_cool=9.0 L/s`), `nominal` (`u=1.00, demand=9.5 L/s, Q_proc=800 kW, q_cool=12.0 L/s`), `high_load` (`u=1.15, demand=10.9 L/s, Q_proc=1020 kW, q_cool=14.5 L/s`).
- **Fault classes:** `bearing_wear` (isolated on `C2`), `power_sag` (shared upstream on `C0`), `valve_stuck_closed` (cascading `C3 -> C2 -> C4 -> C5`), `hx_fouling` (used with `bearing_wear` for independent simultaneous faults), `sensor_spike` / `sensor_flatline` (observation-only malfunction), and held-out `vessel_leak` (on `C4`, reserved for future `locked_test`).

## 6. Key Simplifying Assumptions & Limitations

- Fluid is incompressible water with constant `rho` and `c_p`; pipes are rigid with no water-hammer acoustics.
- Pump-valve hydraulic flow uses a quasi-steady algebraic curve (no fluid inertia).
- Cooling unit uses an effectiveness lag model instead of spatially discretized shell/tube geometry.
- Ambient temperature and utility supply voltage use slow smooth variations + Gaussian noise; real plants exhibit richer disturbances, controller tuning quirks, and unmodeled dynamics.
- Sensor noise is additive zero-mean Gaussian separated cleanly from latent state. Physical tank bounds fail loudly (`RuntimeError`) instead of silently clipping conservation errors.
