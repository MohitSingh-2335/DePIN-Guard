"""Minimal stateful 6-component open feed-and-cooling industrial process simulator.

Explicitly synthetic educational physics (NOT a validated digital twin).
All components share one fixed-step simulation clock (`dt = 1.0 s` default).
Physical latent state is strictly separated from additive sensor noise,
measurement glitches, and evaluation ground truth.
"""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
import pandas as pd

# Physical constants (exact SI units)
RHO_KG_M3 = 1000.0          # Water density (kg/m^3)
G_M_S2 = 9.81               # Gravity (m/s^2)
CP_J_KG_K = 4184.0          # Water specific heat (J / (kg * K))
LPS_TO_M3S = 0.001          # 1 L/s = 0.001 m^3/s
PA_TO_BAR = 1e-5            # 1 bar = 10^5 Pa
SQRT3 = math.sqrt(3.0)

# Geometry and controller parameters
A1_SUPPLY_M2 = 2.0
H1_MAX_M = 3.0
H1_SETPOINT_M = 2.0
A2_VESSEL_M2 = 1.5
H2_MAX_M = 3.0
H2_SETPOINT_M = 1.6
TANK_MIN_SAFE_M = 0.05      # Fail loudly rather than silently clipping tank dry/overflow

V_BUS_NOMINAL_V = 400.0
MOTOR_EFF = 0.68
MOTOR_PF = 0.85
R_PUMP = 0.006              # bar / (L/s)^2 internal pump loss
R_LINE = 0.006              # bar / (L/s)^2 fixed pipe friction
K_VALVE = 0.010             # bar / (L/s)^2 valve coeff at opening^2
TAU_VALVE_S = 8.0
TAU_VIB_S = 10.0
TAU_HX_S = 15.0
KP_VALVE = 1.5
KI_VALVE = 0.008
VALVE_BIAS = 0.65
T_FEED_C = 28.0
HX_EPS_MAX = 0.88
HX_K_FLOW = 4.5

REGIME_PARAMS: Dict[str, Dict[str, float]] = {
    "idle": {
        "u_pump": 0.82,
        "demand_lps": 7.4,
        "q_proc_w": 520_000.0,
        "q_cool_lps": 9.0,
    },
    "nominal": {
        "u_pump": 1.00,
        "demand_lps": 9.5,
        "q_proc_w": 800_000.0,
        "q_cool_lps": 12.0,
    },
    "high_load": {
        "u_pump": 1.15,
        "demand_lps": 10.9,
        "q_proc_w": 1_020_000.0,
        "q_cool_lps": 14.5,
    },
}

# Canonical 6 components, 17 sensors, exact units, and additive noise stds
COMPONENT_SCHEMA: Dict[str, dict] = {
    "C0": {
        "name": "Power_Bus",
        "type": "electrical_supply",
        "sensors": {
            "bus_voltage_v": {"unit": "V", "noise_std": 0.8},
            "total_current_a": {"unit": "A", "noise_std": 0.12},
        },
    },
    "C1": {
        "name": "Supply_Tank",
        "type": "tank",
        "sensors": {
            "level_m": {"unit": "m", "noise_std": 0.008},
            "inflow_lps": {"unit": "L/s", "noise_std": 0.06},
        },
    },
    "C2": {
        "name": "Feed_Pump",
        "type": "pump",
        "sensors": {
            "flow_lps": {"unit": "L/s", "noise_std": 0.08},
            "discharge_bar": {"unit": "bar", "noise_std": 0.015},
            "current_a": {"unit": "A", "noise_std": 0.08},
            "vibration_mms": {"unit": "mm/s", "noise_std": 0.06},
        },
    },
    "C3": {
        "name": "Control_Valve",
        "type": "valve",
        "sensors": {
            "valve_pos_pct": {"unit": "%", "noise_std": 0.35},
            "outlet_bar": {"unit": "bar", "noise_std": 0.012},
            "delta_p_bar": {"unit": "bar", "noise_std": 0.012},
        },
    },
    "C4": {
        "name": "Process_Vessel",
        "type": "vessel",
        "sensors": {
            "level_m": {"unit": "m", "noise_std": 0.008},
            "temp_c": {"unit": "C", "noise_std": 0.12},
            "outflow_lps": {"unit": "L/s", "noise_std": 0.08},
        },
    },
    "C5": {
        "name": "Cooling_Unit",
        "type": "heat_exchanger",
        "sensors": {
            "outlet_temp_c": {"unit": "C", "noise_std": 0.12},
            "coolant_flow_lps": {"unit": "L/s", "noise_std": 0.08},
            "current_a": {"unit": "A", "noise_std": 0.06},
        },
    },
}

EDGE_LIST: List[Tuple[str, str, str]] = [
    ("C0", "C2", "electrical"),
    ("C0", "C5", "electrical"),
    ("C1", "C2", "fluid"),
    ("C2", "C3", "fluid"),
    ("C3", "C4", "fluid"),
    ("C4", "C5", "fluid"),
    ("C4", "C3", "control"),
]

# Context fields genuinely observable at inference time
INFERENCE_CONTEXT_FIELDS = ("regime_command", "demand_setpoint_lps", "ambient_temp_c")

# Evaluation-only fields that must never enter ML feature matrices
FORBIDDEN_METADATA_FIELDS = (
    "run_id",
    "scenario_id",
    "seed",
    "incident_id",
    "fault_type",
    "origin_component",
    "origin_components",
    "injected_start_s",
    "injected_end_s",
    "affected_timeline",
    "true_latent_state",
    "is_sensor_glitch",
    "is_fault",
    "fault_params",
    "split_role",
)

# Non-overlapping seed blocks for future dataset generation (locked_test NOT generated yet)
FIXED_FUTURE_SPLIT_PROTOCOL = {
    "train": {
        "seed_range": [1000, 1099],
        "included_fault_types": ["bearing_wear", "power_sag", "valve_stuck_closed", "hx_fouling", "sensor_spike", "sensor_flatline"],
        "notes": "Normal-only runs, regime transitions, single faults, and simultaneous independent pairs.",
    },
    "val": {
        "seed_range": [2000, 2099],
        "included_fault_types": ["bearing_wear", "power_sag", "valve_stuck_closed", "hx_fouling", "sensor_spike", "sensor_flatline"],
        "notes": "Independent seeds and varied severities/timings for threshold and baseline comparison.",
    },
    "locked_test": {
        "seed_range": [3000, 3099],
        "included_fault_types": ["bearing_wear", "power_sag", "valve_stuck_closed", "hx_fouling", "sensor_spike", "sensor_flatline", "vessel_leak"],
        "held_out_fault_type": "vessel_leak",
        "notes": "Reserved ONLY for future sealed evaluation; do NOT inspect or tune simulator on these seeds.",
    },
}


@dataclass(frozen=True)
class FaultSpec:
    incident_id: str
    fault_type: str
    origin_component: str
    start_s: float
    end_s: float
    severity: float
    target_sensor: Optional[str] = None
    ramp_s: float = 0.0

    def active_level(self, t_s: float) -> float:
        if t_s < self.start_s or t_s >= self.end_s:
            return 0.0
        if self.ramp_s <= 0.0:
            return 1.0
        elapsed = t_s - self.start_s
        return min(1.0, elapsed / self.ramp_s)


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _flat_sensor_keys() -> List[Tuple[str, str]]:
    out = []
    for cid, cinfo in COMPONENT_SCHEMA.items():
        for sname in cinfo["sensors"]:
            out.append((cid, sname))
    return out


class OpenFeedCoolingSimulator:
    """Stateful fixed-step simulator for the 6-component open feed-and-cooling loop."""

    def __init__(
        self,
        seed: int = 42,
        dt_s: float = 1.0,
        start_time_utc: str = "2026-01-01T00:00:00Z",
        initial_regime: str = "nominal",
        regime_schedule: Optional[Sequence[Tuple[float, str]]] = None,
        faults: Optional[Sequence[FaultSpec]] = None,
        base_ambient_c: float = 22.0,
    ):
        if dt_s <= 0.0 or dt_s > 5.0:
            raise ValueError("dt_s must be in (0, 5.0] for Euler stability")
        if initial_regime not in REGIME_PARAMS:
            raise ValueError(f"Unknown initial_regime: {initial_regime!r}")

        self.seed = int(seed)
        self.dt_s = float(dt_s)
        self.rng = np.random.default_rng(self.seed)
        self.start_dt = datetime.fromisoformat(start_time_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
        self.regime_schedule = sorted(list(regime_schedule or []), key=lambda x: x[0])
        self.faults = list(faults or [])
        self.base_ambient_c = float(base_ambient_c)

        rp = REGIME_PARAMS[initial_regime]
        self.t_s = 0.0
        self.current_regime = initial_regime

        # Smoothly ramped operating parameters
        self.u_pump = rp["u_pump"]
        self.demand_lps = rp["demand_lps"]
        self.q_proc_w = rp["q_proc_w"]
        self.q_cool_sp = rp["q_cool_lps"]

        # Persistent physical states
        self.h1_m = H1_SETPOINT_M
        self.h2_m = H2_SETPOINT_M
        self.valve_pos = VALVE_BIAS
        self.valve_int_err = 0.0
        self.t2_c = 48.0
        self.t_out_c = 31.5
        self.vib_mms = 2.1

        # Exact cumulative volume bookkeeping for mass-balance verification
        self.h1_0_m = self.h1_m
        self.h2_0_m = self.h2_m
        self.vol_in_1_m3 = 0.0
        self.vol_out_1_m3 = 0.0
        self.vol_in_2_m3 = 0.0
        self.vol_out_2_m3 = 0.0
        self.max_mass_err_1_m3 = 0.0
        self.max_mass_err_2_m3 = 0.0

        # Memory for sensor flatline malfunctions (key: (cid, sensor_name))
        self._flatline_cache: Dict[Tuple[str, str], float] = {}

    def _target_regime(self, t_s: float) -> str:
        reg = self.current_regime
        for switch_t, rname in self.regime_schedule:
            if t_s >= switch_t:
                if rname not in REGIME_PARAMS:
                    raise ValueError(f"Unknown regime in schedule: {rname!r}")
                reg = rname
        return reg

    def _ramp_toward(self, cur: float, tgt: float, rate_per_s: float) -> float:
        delta = tgt - cur
        max_step = rate_per_s * self.dt_s
        if abs(delta) <= max_step:
            return tgt
        return cur + math.copysign(max_step, delta)

    def _fault_strength(self, fault_type: str, component_id: Optional[str] = None) -> float:
        total = 0.0
        for f in self.faults:
            if f.fault_type == fault_type and (component_id is None or f.origin_component == component_id):
                total += f.severity * f.active_level(self.t_s)
        return total

    def _active_sensor_glitches(self) -> Dict[Tuple[str, str], FaultSpec]:
        active = {}
        for f in self.faults:
            if f.fault_type in ("sensor_spike", "sensor_flatline") and f.active_level(self.t_s) > 0.0:
                if f.target_sensor:
                    active[(f.origin_component, f.target_sensor)] = f
        return active

    def step(self) -> Tuple[dict, dict]:
        """Advance the simulator by one fixed step `dt_s`.

        Returns `(telemetry_wide, step_meta)` where `step_meta` holds true latent
        states, mass-balance errors, and active fault flags (kept separate from observations).
        """
        t_cur = self.t_s
        self.current_regime = self._target_regime(t_cur)
        rp = REGIME_PARAMS[self.current_regime]

        # Smooth regime transitions (no discontinuous step jumps in normal mode)
        self.u_pump = self._ramp_toward(self.u_pump, rp["u_pump"], 0.008)
        self.demand_lps = self._ramp_toward(self.demand_lps, rp["demand_lps"], 0.08)
        self.q_proc_w = self._ramp_toward(self.q_proc_w, rp["q_proc_w"], 12_000.0)
        self.q_cool_sp = self._ramp_toward(self.q_cool_sp, rp["q_cool_lps"], 0.12)

        # Gentle periodic ambient and demand variations (reproducible via self.rng)
        ambient_c = self.base_ambient_c + 1.2 * math.sin(2.0 * math.pi * t_cur / 900.0)
        demand_eff = self.demand_lps * (1.0 + 0.02 * math.sin(2.0 * math.pi * t_cur / 300.0))

        # Shared upstream electrical bus (C0)
        sag = self._fault_strength("power_sag", "C0")
        v_pu = max(0.55, 1.0 + 0.002 * math.sin(2.0 * math.pi * t_cur / 60.0) - sag)
        v_bus_v = V_BUS_NOMINAL_V * v_pu

        # Active equipment fault terms
        bearing_wear = self._fault_strength("bearing_wear", "C2")
        hx_fouling = min(0.95, self._fault_strength("hx_fouling", "C5"))
        leak_sev = self._fault_strength("vessel_leak", "C4")  # Held-out fault type

        stuck_spec = None
        for f in self.faults:
            if f.fault_type == "valve_stuck_closed" and f.origin_component == "C3" and f.active_level(t_cur) > 0.0:
                stuck_spec = f
                break

        # C3 PI controller tracks C4 level setpoint
        err_h2 = H2_SETPOINT_M - self.h2_m
        # Simple anti-windup: stop integrating when actuator is stuck or saturated
        raw_cmd = VALVE_BIAS + KP_VALVE * err_h2 + KI_VALVE * self.valve_int_err
        cmd_pos = _clamp(raw_cmd, 0.15, 0.95)
        if stuck_spec is None and (0.15 < raw_cmd < 0.95):
            self.valve_int_err += err_h2 * self.dt_s

        if stuck_spec is not None:
            # Valve jams at restricted fraction `severity` (e.g. 0.25)
            target_ov = _clamp(stuck_spec.severity, 0.10, 0.95)
            self.valve_pos += (target_ov - self.valve_pos) * (self.dt_s / 3.0)
        else:
            self.valve_pos += (cmd_pos - self.valve_pos) * (self.dt_s / TAU_VALVE_S)

        # Algebraic hydraulic balance across C1 -> C2 -> C3 -> C4
        n_eff = self.u_pump * v_pu
        p_in_bar = RHO_KG_M3 * G_M_S2 * self.h1_m * PA_TO_BAR
        p_v2_bar = RHO_KG_M3 * G_M_S2 * self.h2_m * PA_TO_BAR
        p_shutoff_bar = 3.2 * (n_eff ** 2)
        r_valve = K_VALVE / (max(self.valve_pos, 0.10) ** 2)
        r_total = R_PUMP + R_LINE + r_valve
        dp_avail_bar = max(0.0, p_shutoff_bar + p_in_bar - p_v2_bar)
        q_pump_lps = math.sqrt(dp_avail_bar / r_total)

        p_disch_bar = p_in_bar + p_shutoff_bar - R_PUMP * (q_pump_lps ** 2)
        delta_p_valve_bar = r_valve * (q_pump_lps ** 2)
        p_outlet_bar = p_disch_bar - delta_p_valve_bar

        # C1 makeup feed inflow regulating Supply_Tank near 2.0 m
        q_in_0_lps = _clamp(q_pump_lps + 4.0 * (H1_SETPOINT_M - self.h1_m), 0.0, 25.0)

        # C4 outflow and held-out leak
        q_out_lps = demand_eff * math.sqrt(max(0.01, self.h2_m) / H2_SETPOINT_M)
        q_leak_lps = leak_sev * math.sqrt(max(0.01, self.h2_m) / H2_SETPOINT_M)

        # Electrical loads (C2 pump, C5 cooler -> C0 bus sum)
        p_hyd_w = (q_pump_lps * LPS_TO_M3S) * max(0.0, p_disch_bar - p_in_bar) / PA_TO_BAR
        i_pump_a = 2.5 + p_hyd_w / (MOTOR_EFF * SQRT3 * v_bus_v * MOTOR_PF) + 2.8 * bearing_wear

        q_cool_lps = self.q_cool_sp * v_pu * (1.0 - 0.55 * hx_fouling)
        # Cube-law fan/pump load scaled gently to nominal ~4.2 A
        i_cool_a = 1.4 + 0.0022 * (q_cool_lps ** 3) / max(v_pu, 0.5)
        i_total_a = i_pump_a + i_cool_a

        # Lagged bearing vibration (C2) and cooler outlet temperature (C5)
        vib_eq = 1.3 * (n_eff ** 1.2) + 0.08 * q_pump_lps + 4.5 * bearing_wear
        self.vib_mms += (vib_eq - self.vib_mms) * (self.dt_s / TAU_VIB_S)

        eps_hx = HX_EPS_MAX * (q_cool_lps / (q_cool_lps + HX_K_FLOW)) * (1.0 - 0.50 * hx_fouling)
        t_hx_eq = self.t2_c - eps_hx * (self.t2_c - ambient_c)
        self.t_out_c += (t_hx_eq - self.t_out_c) * (self.dt_s / TAU_HX_S)

        # Record latent state at timestamp t_cur BEFORE advancing integrators to t_cur + dt
        latent = {
            ("C0", "bus_voltage_v"): v_bus_v,
            ("C0", "total_current_a"): i_total_a,
            ("C1", "level_m"): self.h1_m,
            ("C1", "inflow_lps"): q_in_0_lps,
            ("C2", "flow_lps"): q_pump_lps,
            ("C2", "discharge_bar"): p_disch_bar,
            ("C2", "current_a"): i_pump_a,
            ("C2", "vibration_mms"): self.vib_mms,
            ("C3", "valve_pos_pct"): self.valve_pos * 100.0,
            ("C3", "outlet_bar"): p_outlet_bar,
            ("C3", "delta_p_bar"): delta_p_valve_bar,
            ("C4", "level_m"): self.h2_m,
            ("C4", "temp_c"): self.t2_c,
            ("C4", "outflow_lps"): q_out_lps,
            ("C5", "outlet_temp_c"): self.t_out_c,
            ("C5", "coolant_flow_lps"): q_cool_lps,
            ("C5", "current_a"): i_cool_a,
        }

        # Advance conserved tank levels (EXACT mass balance in m^3!) and vessel thermal energy
        dv1_in = q_in_0_lps * LPS_TO_M3S * self.dt_s
        dv1_out = q_pump_lps * LPS_TO_M3S * self.dt_s
        h1_next = self.h1_m + (dv1_in - dv1_out) / A1_SUPPLY_M2

        dv2_in = q_pump_lps * LPS_TO_M3S * self.dt_s
        # Total mass exiting the vessel boundary includes both normal outflow and any leak
        dv2_out = (q_out_lps + q_leak_lps) * LPS_TO_M3S * self.dt_s
        h2_next = self.h2_m + (dv2_in - dv2_out) / A2_VESSEL_M2

        # Energy balance (K/s) using current mass in C4
        m2_kg = RHO_KG_M3 * A2_VESSEL_M2 * self.h2_m
        m_dot_in_kg_s = RHO_KG_M3 * q_pump_lps * LPS_TO_M3S
        dt2_dt = (m_dot_in_kg_s * CP_J_KG_K * (T_FEED_C - self.t2_c) + self.q_proc_w) / (m2_kg * CP_J_KG_K)
        t2_next = self.t2_c + dt2_dt * self.dt_s

        # Fail loudly if physical limits are violated (never silently clip instability)
        if not (TANK_MIN_SAFE_M <= h1_next <= H1_MAX_M - TANK_MIN_SAFE_M):
            raise RuntimeError(f"Supply_Tank level out of physical bounds at t={t_cur}s: {h1_next:.4f} m")
        if not (TANK_MIN_SAFE_M <= h2_next <= H2_MAX_M - TANK_MIN_SAFE_M):
            raise RuntimeError(f"Process_Vessel level out of physical bounds at t={t_cur}s: {h2_next:.4f} m")
        if not (0.0 <= t2_next <= 120.0):
            raise RuntimeError(f"Process_Vessel temperature out of physical bounds at t={t_cur}s: {t2_next:.2f} C")

        self.h1_m = h1_next
        self.h2_m = h2_next
        self.t2_c = t2_next

        self.vol_in_1_m3 += dv1_in
        self.vol_out_1_m3 += dv1_out
        self.vol_in_2_m3 += dv2_in
        self.vol_out_2_m3 += dv2_out
        mass_err_1 = (A1_SUPPLY_M2 * (self.h1_m - self.h1_0_m)) - (self.vol_in_1_m3 - self.vol_out_1_m3)
        mass_err_2 = (A2_VESSEL_M2 * (self.h2_m - self.h2_0_m)) - (self.vol_in_2_m3 - self.vol_out_2_m3)
        self.max_mass_err_1_m3 = max(self.max_mass_err_1_m3, abs(mass_err_1))
        self.max_mass_err_2_m3 = max(self.max_mass_err_2_m3, abs(mass_err_2))

        # Produce noisy observations separated cleanly from latent physical state
        glitches = self._active_sensor_glitches()
        # Clear cached flatlines for sensors whose malfunction ended
        for stale_key in [k for k in self._flatline_cache if k not in glitches]:
            del self._flatline_cache[stale_key]

        iso_ts = (self.start_dt + timedelta(seconds=t_cur)).isoformat().replace("+00:00", "Z")
        telemetry_wide = {
            "timestamp_s": t_cur,
            "iso_timestamp": iso_ts,
            "regime_command": self.current_regime,
            "demand_setpoint_lps": round(demand_eff, 4),
            "ambient_temp_c": round(ambient_c, 4),
        }
        glitch_mask = {}
        for cid, sname in _flat_sensor_keys():
            noise_std = COMPONENT_SCHEMA[cid]["sensors"][sname]["noise_std"]
            noisy_val = latent[(cid, sname)] + float(self.rng.normal(0.0, noise_std))
            g_spec = glitches.get((cid, sname))
            is_g = 0
            if g_spec is not None:
                is_g = 1
                if g_spec.fault_type == "sensor_flatline":
                    if (cid, sname) not in self._flatline_cache:
                        self._flatline_cache[(cid, sname)] = noisy_val
                    noisy_val = self._flatline_cache[(cid, sname)]
                elif g_spec.fault_type == "sensor_spike":
                    noisy_val = noisy_val + g_spec.severity
            telemetry_wide[f"{cid}.{sname}"] = float(noisy_val)
            if is_g:
                glitch_mask[f"{cid}.{sname}"] = g_spec.incident_id

        active_incidents = [f.incident_id for f in self.faults if f.active_level(t_cur) > 0.0]
        step_meta = {
            "timestamp_s": t_cur,
            "latent": {f"{cid}.{sname}": float(val) for (cid, sname), val in latent.items()},
            "active_incident_ids": active_incidents,
            "is_fault": int(len(active_incidents) > 0),
            "sensor_glitch_map": glitch_mask,
            "mass_err_tank1_m3": float(mass_err_1),
            "mass_err_tank2_m3": float(mass_err_2),
            "q_leak_lps": float(q_leak_lps),
            "valve_cmd_pct": float(cmd_pos * 100.0),
        }

        self.t_s += self.dt_s
        return telemetry_wide, step_meta

    def simulate_run(
        self,
        duration_s: float,
        run_id: str,
        scenario_id: str,
        split_role: str = "dev",
        long_format: bool = False,
    ) -> dict:
        """Generate a bounded dataset run returning separated telemetry and ground truth."""
        n_steps = int(round(duration_s / self.dt_s))
        tel_rows = []
        latent_rows = []
        is_fault_arr = []
        glitch_steps = []

        for _ in range(n_steps):
            tw, sm = self.step()
            tel_rows.append(tw)
            latent_rows.append({"timestamp_s": sm["timestamp_s"], **sm["latent"]})
            is_fault_arr.append(sm["is_fault"])
            if sm["sensor_glitch_map"]:
                glitch_steps.append({"timestamp_s": sm["timestamp_s"], "sensors": sm["sensor_glitch_map"]})

        telemetry_df = pd.DataFrame(tel_rows)
        telemetry_long_df = wide_to_long_telemetry(telemetry_df) if long_format else None

        ground_truth = {
            "run_id": run_id,
            "scenario_id": scenario_id,
            "split_role": split_role,
            "seed": self.seed,
            "dt_s": self.dt_s,
            "duration_s": float(n_steps * self.dt_s),
            "n_steps": n_steps,
            "incidents": [
                {
                    "incident_id": f.incident_id,
                    "fault_type": f.fault_type,
                    "origin_component": f.origin_component,
                    "injected_start_s": f.start_s,
                    "injected_end_s": f.end_s,
                    "severity": f.severity,
                    "target_sensor": f.target_sensor,
                    "ramp_s": f.ramp_s,
                }
                for f in self.faults
            ],
            "is_fault_step": is_fault_arr,
            "sensor_glitch_steps": glitch_steps,
            "mass_balance_max_abs_err_tank1_m3": float(self.max_mass_err_1_m3),
            "mass_balance_max_abs_err_tank2_m3": float(self.max_mass_err_2_m3),
            "true_latent_state": pd.DataFrame(latent_rows),
        }
        return {
            "telemetry": telemetry_df,
            "telemetry_long": telemetry_long_df,
            "ground_truth": ground_truth,
        }


def wide_to_long_telemetry(wide_df: pd.DataFrame) -> pd.DataFrame:
    """Convert wide synchronized snapshot rows into component-level long telemetry rows."""
    records = []
    for _, row in wide_df.iterrows():
        ts_s = float(row["timestamp_s"])
        iso_ts = row["iso_timestamp"]
        reg = row["regime_command"]
        dem = float(row["demand_setpoint_lps"])
        amb = float(row["ambient_temp_c"])
        for cid, cinfo in COMPONENT_SCHEMA.items():
            for sname, sinfo in cinfo["sensors"].items():
                records.append({
                    "timestamp_s": ts_s,
                    "iso_timestamp": iso_ts,
                    "component_id": cid,
                    "component_type": cinfo["type"],
                    "sensor_name": sname,
                    "value": float(row[f"{cid}.{sname}"]),
                    "unit": sinfo["unit"],
                    "regime_command": reg,
                    "demand_setpoint_lps": dem,
                    "ambient_temp_c": amb,
                })
    return pd.DataFrame(records)


def compute_paired_affected_timeline(
    fault_run: dict,
    clean_run: dict,
    sigma_mult: float = 3.0,
    min_consecutive: int = 3,
    use_observed_for_glitches: bool = True,
) -> dict:
    """Compare a faulted run against a paired fault-free counterfactual run (same seed).

    Computes empirical onset times, propagation delays, and recovery times per
    component from physical latent divergence (or observed divergence for sensor glitches).
    """
    lat_f = fault_run["ground_truth"]["true_latent_state"]
    lat_c = clean_run["ground_truth"]["true_latent_state"]
    obs_f = fault_run["telemetry"]
    obs_c = clean_run["telemetry"]
    ts = lat_f["timestamp_s"].to_numpy(dtype=np.float64)

    incidents = fault_run["ground_truth"]["incidents"]
    min_inj_start = min((inc["injected_start_s"] for inc in incidents), default=None)
    max_inj_end = max((inc["injected_end_s"] for inc in incidents), default=None)
    is_glitch_only = len(incidents) > 0 and all(
        inc["fault_type"] in ("sensor_spike", "sensor_flatline") for inc in incidents
    )

    per_component = {}
    for cid, cinfo in COMPONENT_SCHEMA.items():
        deviated = np.zeros(len(ts), dtype=bool)
        peak_sigma = 0.0
        peak_sensor = None
        for sname, sinfo in cinfo["sensors"].items():
            col = f"{cid}.{sname}"
            sd = float(sinfo["noise_std"])
            # For sensor glitches, measure observed channel; for physical faults, measure true latent state
            if is_glitch_only and use_observed_for_glitches:
                diff = np.abs(obs_f[col].to_numpy(dtype=np.float64) - obs_c[col].to_numpy(dtype=np.float64))
            else:
                diff = np.abs(lat_f[col].to_numpy(dtype=np.float64) - lat_c[col].to_numpy(dtype=np.float64))
            ratio = diff / sd
            mx = float(np.max(ratio))
            if mx > peak_sigma:
                peak_sigma = mx
                peak_sensor = sname
            deviated |= ratio > sigma_mult

        # Enforce `min_consecutive` steps (1 step for instantaneous sensor spikes)
        req = 1 if (is_glitch_only and any(i["fault_type"] == "sensor_spike" for i in incidents)) else min_consecutive
        hit_idx = []
        run_len = 0
        for i, flag in enumerate(deviated):
            if flag:
                run_len += 1
                if run_len >= req:
                    hit_idx.append(i - req + 1 if run_len == req else i)
            else:
                run_len = 0

        if hit_idx:
            first_s = float(ts[min(hit_idx)])
            last_s = float(ts[max(hit_idx)])
            delay_s = (first_s - float(min_inj_start)) if min_inj_start is not None else None
            # Only report recovery time if the component returned inside the threshold before run end
            recovered_by_end = bool(last_s < float(ts[-1]))
            if not recovered_by_end or max_inj_end is None:
                rec_s = None
            elif last_s >= max_inj_end:
                rec_s = float(last_s - max_inj_end)
            else:
                rec_s = 0.0
            per_component[cid] = {
                "affected": True,
                "first_affected_s": first_s,
                "last_affected_s": last_s,
                "delay_from_injection_s": delay_s,
                "recovered_by_end": recovered_by_end,
                "recovery_after_end_s": rec_s,
                "peak_sigma_ratio": round(peak_sigma, 2),
                "peak_sensor": peak_sensor,
            }
        else:
            per_component[cid] = {
                "affected": False,
                "first_affected_s": None,
                "last_affected_s": None,
                "delay_from_injection_s": None,
                "recovered_by_end": None,
                "recovery_after_end_s": None,
                "peak_sigma_ratio": round(peak_sigma, 2),
                "peak_sensor": peak_sensor,
            }

    return {
        "scenario_id": fault_run["ground_truth"]["scenario_id"],
        "sigma_mult": sigma_mult,
        "min_consecutive": min_consecutive,
        "measured_on": "observed" if (is_glitch_only and use_observed_for_glitches) else "latent_physical",
        "injected_start_s": min_inj_start,
        "injected_end_s": max_inj_end,
        "components": per_component,
    }


def assert_no_metadata_leakage(columns: Sequence[str]) -> None:
    """Raise ValueError if any ground-truth or scenario metadata column appears in features."""
    forbidden = set(FORBIDDEN_METADATA_FIELDS)
    leaked = sorted(c for c in columns if c in forbidden or any(c.startswith(f"{f}_") for f in ("incident_id", "fault_type", "origin_component")))
    if leaked:
        raise ValueError(f"Ground-truth/metadata columns leaked into feature list: {leaked}")
