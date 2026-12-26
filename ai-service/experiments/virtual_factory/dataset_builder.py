"""Frozen dataset generator, 4-way attribution, and sealed-test loader for virtual factory.

Stores raw datasets outside Git under `data_external/virtual_factory_v1/` with
separate `train/`, `val/`, and `locked_test/` folders and SHA-256 manifests.
Routine development loaders refuse to open `locked_test/`.
"""

import gzip
import hashlib
import json
from pathlib import Path
import sys
from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from virtual_factory.process_simulator import (
    COMPONENT_SCHEMA,
    EDGE_LIST,
    INFERENCE_CONTEXT_FIELDS,
    FaultSpec,
    OpenFeedCoolingSimulator,
    assert_no_metadata_leakage,
)

SIMULATOR_VERSION = "1.0.0"
DATASET_VERSION = "virtual_factory_v1"
DATA_ROOT = REPO_ROOT / "data_external" / DATASET_VERSION
MANIFEST_OUT_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_dataset_manifest.json"

# Frozen primary operational labeling rule (NOT independently measured equipment damage)
PRIMARY_LABEL_RULE = {
    "sigma_mult": 3.0,
    "min_consecutive": 3,
    "spike_min_consecutive": 1,
}

SENSITIVITY_LABEL_RULES = (
    {"sigma_mult": 2.5, "min_consecutive": 3, "spike_min_consecutive": 1},
    {"sigma_mult": 3.0, "min_consecutive": 3, "spike_min_consecutive": 1},
    {"sigma_mult": 3.5, "min_consecutive": 3, "spike_min_consecutive": 1},
    {"sigma_mult": 3.0, "min_consecutive": 5, "spike_min_consecutive": 1},
)

# Explicit feature allowlists (preserves heterogeneous sensor counts: 2, 2, 4, 3, 3, 3)
COMPONENT_SENSOR_ALLOWLIST: Dict[str, Tuple[str, ...]] = {
    cid: tuple(f"{cid}.{sname}" for sname in cinfo["sensors"])
    for cid, cinfo in COMPONENT_SCHEMA.items()
}
ALLOWLIST_CONTEXT_FIELDS: Tuple[str, ...] = tuple(INFERENCE_CONTEXT_FIELDS)
REGIME_CATEGORIES: Tuple[str, ...] = ("idle", "nominal", "high_load")

SPLIT_SEED_RANGES: Dict[str, Tuple[int, int]] = {
    "train": (1000, 1099),
    "val": (2000, 2099),
    "locked_test": (3000, 3099),
}

SPLIT_SCENARIO_COUNTS: Dict[str, Dict[str, int]] = {
    "train": {
        "normal_steady": 20,
        "regime_transition": 15,
        "isolated_bearing_wear": 12,
        "isolated_hx_fouling": 10,
        "shared_power_sag": 10,
        "cascade_valve_stuck": 10,
        "simultaneous_independent": 11,
        "sensor_flatline": 6,
        "sensor_spike": 6,
    },
    "val": {
        "normal_steady": 20,
        "regime_transition": 15,
        "isolated_bearing_wear": 12,
        "isolated_hx_fouling": 10,
        "shared_power_sag": 10,
        "cascade_valve_stuck": 10,
        "simultaneous_independent": 11,
        "sensor_flatline": 6,
        "sensor_spike": 6,
    },
    "locked_test": {
        "normal_steady": 16,
        "regime_transition": 14,
        "isolated_bearing_wear": 10,
        "isolated_hx_fouling": 8,
        "shared_power_sag": 9,
        "cascade_valve_stuck": 9,
        "simultaneous_independent": 10,
        "sensor_flatline": 6,
        "sensor_spike": 6,
        "heldout_vessel_leak": 12,
    },
}

RUN_DURATION_S = 600.0
DT_S = 1.0
COMMON_WARMUP_STEPS = 60

FLATLINE_TARGETS = (
    ("C0", "bus_voltage_v"),
    ("C2", "flow_lps"),
    ("C4", "temp_c"),
    ("C5", "outlet_temp_c"),
)
SPIKE_TARGETS = (
    ("C0", "bus_voltage_v"),
    ("C2", "discharge_bar"),
    ("C2", "flow_lps"),
    ("C4", "temp_c"),
)
SIMULTANEOUS_PAIRS = (
    ("bearing_wear", "hx_fouling"),
    ("bearing_wear", "sensor_flatline"),
    ("hx_fouling", "sensor_spike"),
)

# Frozen fault parameter distributions (written once before dataset generation)
FAULT_PARAM_DISTRIBUTIONS = {
    "bearing_wear": {"severity": [0.25, 1.00], "duration_s": [80.0, 170.0], "ramp_s": [10.0, 40.0]},
    "hx_fouling": {"severity": [0.20, 0.80], "duration_s": [80.0, 170.0], "ramp_s": [15.0, 45.0]},
    "power_sag": {"severity": [0.06, 0.22], "duration_s": [80.0, 170.0], "ramp_s_options": ["step_0", [5.0, 20.0]]},
    "valve_stuck_closed": {"severity": [0.20, 0.50], "duration_s": [80.0, 170.0], "ramp_s": [0.0, 0.0]},
    "sensor_flatline": {"duration_s": [40.0, 100.0], "targets": [f"{c}.{s}" for c, s in FLATLINE_TARGETS]},
    "sensor_spike": {"duration_s": [2.0, 6.0], "sigma_mult": [8.0, 40.0], "targets": [f"{c}.{s}" for c, s in SPIKE_TARGETS]},
    "vessel_leak_locked_test_only": {"severity": [0.80, 3.50], "duration_s": [80.0, 170.0], "ramp_s": [5.0, 30.0]},
    "start_s_range": [110.0, 250.0],
    "base_ambient_c_range": [16.0, 29.0],
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_regime_schedule(rng: np.random.Generator, initial_regime: str, force_transition: bool) -> List[Tuple[float, str]]:
    if not force_transition and float(rng.random()) < 0.50:
        return []
    n_switches = int(rng.choice([1, 2])) if force_transition else 1
    times = sorted(float(np.round(t, 0)) for t in rng.uniform(110.0, 490.0, size=n_switches))
    # Keep consecutive transitions well separated
    if len(times) == 2 and times[1] - times[0] < 120.0:
        times = [times[0]]
    cur = initial_regime
    sched: List[Tuple[float, str]] = []
    for sw_t in times:
        choices = [r for r in REGIME_CATEGORIES if r != cur]
        nxt = str(rng.choice(choices))
        sched.append((sw_t, nxt))
        cur = nxt
    return sched


def _sample_single_fault(
    rng: np.random.Generator,
    incident_id: str,
    fault_type: str,
    start_s: Optional[float] = None,
) -> FaultSpec:
    st = float(np.round(rng.uniform(110.0, 250.0), 0)) if start_s is None else float(np.round(start_s, 0))
    if fault_type == "bearing_wear":
        dur = float(np.round(rng.uniform(80.0, 170.0), 0))
        return FaultSpec(incident_id, "bearing_wear", "C2", st, st + dur, round(float(rng.uniform(0.25, 1.00)), 4), ramp_s=round(float(rng.uniform(10.0, 40.0)), 1))
    if fault_type == "hx_fouling":
        dur = float(np.round(rng.uniform(80.0, 170.0), 0))
        return FaultSpec(incident_id, "hx_fouling", "C5", st, st + dur, round(float(rng.uniform(0.20, 0.80)), 4), ramp_s=round(float(rng.uniform(15.0, 45.0)), 1))
    if fault_type == "power_sag":
        dur = float(np.round(rng.uniform(80.0, 170.0), 0))
        ramp = 0.0 if float(rng.random()) < 0.5 else round(float(rng.uniform(5.0, 20.0)), 1)
        return FaultSpec(incident_id, "power_sag", "C0", st, st + dur, round(float(rng.uniform(0.06, 0.22)), 4), ramp_s=ramp)
    if fault_type == "valve_stuck_closed":
        dur = float(np.round(rng.uniform(80.0, 170.0), 0))
        return FaultSpec(incident_id, "valve_stuck_closed", "C3", st, st + dur, round(float(rng.uniform(0.20, 0.50)), 4), ramp_s=0.0)
    if fault_type == "vessel_leak":
        dur = float(np.round(rng.uniform(80.0, 170.0), 0))
        return FaultSpec(incident_id, "vessel_leak", "C4", st, st + dur, round(float(rng.uniform(0.80, 3.50)), 4), ramp_s=round(float(rng.uniform(5.0, 30.0)), 1))
    if fault_type == "sensor_flatline":
        dur = float(np.round(rng.uniform(40.0, 100.0), 0))
        cid, sname = FLATLINE_TARGETS[int(rng.integers(0, len(FLATLINE_TARGETS)))]
        return FaultSpec(incident_id, "sensor_flatline", cid, st, st + dur, 0.0, target_sensor=sname, ramp_s=0.0)
    if fault_type == "sensor_spike":
        dur = float(np.round(rng.uniform(2.0, 6.0), 0))
        cid, sname = SPIKE_TARGETS[int(rng.integers(0, len(SPIKE_TARGETS)))]
        sd = float(COMPONENT_SCHEMA[cid]["sensors"][sname]["noise_std"])
        sign = -1.0 if float(rng.random()) < 0.5 else 1.0
        amp = round(sign * float(rng.uniform(8.0, 40.0)) * sd, 4)
        return FaultSpec(incident_id, "sensor_spike", cid, st, st + dur, amp, target_sensor=sname, ramp_s=0.0)
    raise ValueError(f"Unknown fault_type: {fault_type!r}")


def build_split_plan(split_name: str) -> List[dict]:
    """Deterministically build 100 shuffled independent run specs for a split."""
    if split_name not in SPLIT_SEED_RANGES:
        raise ValueError(f"Unknown split_name: {split_name!r}")
    lo, hi = SPLIT_SEED_RANGES[split_name]
    seeds = list(range(lo, hi + 1))
    counts = SPLIT_SCENARIO_COUNTS[split_name]
    labels: List[str] = []
    for k, n in counts.items():
        labels.extend([k] * n)
    if len(labels) != len(seeds):
        raise ValueError(f"Scenario count mismatch for {split_name}: {len(labels)} vs {len(seeds)}")

    # Shuffle scenarios independent of seed order so seed position leaks nothing
    shuff_rng = np.random.default_rng(7700 + lo)
    perm = shuff_rng.permutation(len(labels))
    shuffled_scenarios = [labels[int(i)] for i in perm]

    prefix = {"train": "tr", "val": "va", "locked_test": "te"}[split_name]
    plan: List[dict] = []
    for idx, (seed, scen) in enumerate(zip(seeds, shuffled_scenarios)):
        rng = np.random.default_rng(seed)
        run_id = f"{prefix}_{idx:03d}"
        init_reg = str(rng.choice(REGIME_CATEGORIES))
        ambient_c = round(float(rng.uniform(16.0, 29.0)), 2)

        if scen == "normal_steady":
            sched = []
            faults: List[FaultSpec] = []
        elif scen == "regime_transition":
            sched = _make_regime_schedule(rng, init_reg, force_transition=True)
            faults = []
        elif scen == "isolated_bearing_wear":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            faults = [_sample_single_fault(rng, f"{run_id}_A", "bearing_wear")]
        elif scen == "isolated_hx_fouling":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            faults = [_sample_single_fault(rng, f"{run_id}_A", "hx_fouling")]
        elif scen == "shared_power_sag":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            faults = [_sample_single_fault(rng, f"{run_id}_A", "power_sag")]
        elif scen == "cascade_valve_stuck":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            faults = [_sample_single_fault(rng, f"{run_id}_A", "valve_stuck_closed")]
        elif scen == "heldout_vessel_leak":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            faults = [_sample_single_fault(rng, f"{run_id}_A", "vessel_leak")]
        elif scen == "sensor_flatline":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            faults = [_sample_single_fault(rng, f"{run_id}_A", "sensor_flatline")]
        elif scen == "sensor_spike":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            faults = [_sample_single_fault(rng, f"{run_id}_A", "sensor_spike")]
        elif scen == "simultaneous_independent":
            sched = _make_regime_schedule(rng, init_reg, force_transition=False)
            ft_a, ft_b = SIMULTANEOUS_PAIRS[int(rng.integers(0, len(SIMULTANEOUS_PAIRS)))]
            start_a = float(np.round(rng.uniform(110.0, 220.0), 0))
            offset_b = float(np.round(rng.uniform(-20.0, 60.0), 0))
            start_b = max(110.0, min(280.0, start_a + offset_b))
            faults = [
                _sample_single_fault(rng, f"{run_id}_A", ft_a, start_s=start_a),
                _sample_single_fault(rng, f"{run_id}_B", ft_b, start_s=start_b),
            ]
        else:
            raise ValueError(f"Unexpected scenario: {scen!r}")

        plan.append({
            "run_id": run_id,
            "split_role": split_name,
            "seed": seed,
            "scenario_id": scen,
            "duration_s": RUN_DURATION_S,
            "dt_s": DT_S,
            "initial_regime": init_reg,
            "regime_schedule": sched,
            "base_ambient_c": ambient_c,
            "faults": faults,
        })
    return plan


def _apply_consecutive_mask(deviated: np.ndarray, min_consecutive: int) -> np.ndarray:
    """Return boolean mask marking runs of True with length >= min_consecutive."""
    n = len(deviated)
    if min_consecutive <= 1:
        return deviated.copy()
    out = np.zeros(n, dtype=bool)
    start = None
    for i, val in enumerate(deviated):
        if val and start is None:
            start = i
        elif not val and start is not None:
            if (i - start) >= min_consecutive:
                out[start:i] = True
            start = None
    if start is not None and (n - start) >= min_consecutive:
        out[start:n] = True
    return out


def compute_component_step_labels(
    fault_run: dict,
    clean_run: dict,
    rule: dict = PRIMARY_LABEL_RULE,
) -> Tuple[Dict[str, dict], Dict[str, np.ndarray]]:
    """Compute operational per-component step labels against paired clean counterfactual.

    Physical faults are scored on noise-free latent state; sensor-only glitches are
    scored on observed telemetry (separately flagged in `glitch_mask`).
    """
    sigma_mult = float(rule["sigma_mult"])
    min_consec = int(rule["min_consecutive"])
    spike_min_consec = int(rule["spike_min_consecutive"])

    lat_f = fault_run["ground_truth"]["true_latent_state"]
    lat_c = clean_run["ground_truth"]["true_latent_state"]
    obs_f = fault_run["telemetry"]
    obs_c = clean_run["telemetry"]
    ts = lat_f["timestamp_s"].to_numpy(dtype=np.float64)
    n = len(ts)

    incidents = fault_run["ground_truth"]["incidents"]
    min_inj_start = min((float(i["injected_start_s"]) for i in incidents), default=None)
    max_inj_end = max((float(i["injected_end_s"]) for i in incidents), default=None)
    origin_components = {str(i["origin_component"]) for i in incidents}
    phys_origins = {str(i["origin_component"]) for i in incidents if i["fault_type"] not in ("sensor_spike", "sensor_flatline")}

    # Per-step glitch indicator per component
    glitch_by_cid: Dict[str, np.ndarray] = {cid: np.zeros(n, dtype=np.int64) for cid in COMPONENT_SCHEMA}
    ts_to_idx = {float(t): idx for idx, t in enumerate(ts)}
    for rec in fault_run["ground_truth"]["sensor_glitch_steps"]:
        idx = ts_to_idx.get(float(rec["timestamp_s"]))
        if idx is None:
            continue
        for col in rec["sensors"]:
            cid = col.split(".")[0]
            glitch_by_cid[cid][idx] = 1

    has_spike_on: Dict[str, bool] = {cid: False for cid in COMPONENT_SCHEMA}
    for inc in incidents:
        if inc["fault_type"] == "sensor_spike":
            has_spike_on[str(inc["origin_component"])] = True

    summaries: Dict[str, dict] = {}
    masks: Dict[str, np.ndarray] = {}
    any_recovery = np.zeros(n, dtype=np.int64)

    for cid, cinfo in COMPONENT_SCHEMA.items():
        phys_raw = np.zeros(n, dtype=bool)
        glitch_raw = np.zeros(n, dtype=bool)
        peak_sigma = 0.0
        peak_sensor = None

        for sname, sinfo in cinfo["sensors"].items():
            col = f"{cid}.{sname}"
            sd = float(sinfo["noise_std"])
            lat_ratio = np.abs(lat_f[col].to_numpy(dtype=np.float64) - lat_c[col].to_numpy(dtype=np.float64)) / sd
            phys_raw |= lat_ratio > sigma_mult
            mx = float(np.max(lat_ratio))
            if mx > peak_sigma:
                peak_sigma = mx
                peak_sensor = sname

            # Observed anomaly check strictly where sensor glitch occurred
            if np.any(glitch_by_cid[cid] == 1):
                obs_ratio = np.abs(obs_f[col].to_numpy(dtype=np.float64) - obs_c[col].to_numpy(dtype=np.float64)) / sd
                obs_ratio_g = obs_ratio * (glitch_by_cid[cid] == 1)
                glitch_raw |= obs_ratio_g > sigma_mult
                gmx = float(np.max(obs_ratio_g))
                if gmx > peak_sigma:
                    peak_sigma = gmx
                    peak_sensor = sname

        phys_mask = _apply_consecutive_mask(phys_raw, min_consec)
        g_req = spike_min_consec if has_spike_on[cid] else min_consec
        g_obs_mask = _apply_consecutive_mask(glitch_raw, g_req)
        affected_mask = (phys_mask | g_obs_mask).astype(np.int64)

        # Recovery = still affected after injected fault end (never treated as normal!)
        if max_inj_end is not None:
            recovery_mask = ((affected_mask == 1) & (ts >= max_inj_end)).astype(np.int64)
        else:
            recovery_mask = np.zeros(n, dtype=np.int64)
        any_recovery |= recovery_mask

        # Origin-active indicator: component is an injected fault origin while fault is active
        origin_mask = np.zeros(n, dtype=np.int64)
        for inc in incidents:
            if inc["origin_component"] == cid:
                in_win = (ts >= float(inc["injected_start_s"])) & (ts < float(inc["injected_end_s"]))
                origin_mask |= in_win.astype(np.int64)

        masks[f"{cid}_affected"] = affected_mask
        masks[f"{cid}_physical_response"] = phys_mask.astype(np.int64)
        masks[f"{cid}_glitch"] = glitch_by_cid[cid]
        masks[f"{cid}_origin"] = origin_mask
        masks[f"{cid}_recovery"] = recovery_mask

        hit = np.flatnonzero(affected_mask == 1)
        if len(hit) > 0:
            first_s = float(ts[int(hit[0])])
            last_s = float(ts[int(hit[-1])])
            recovered_by_end = bool(last_s < float(ts[-1]))
            rec_s = None if (not recovered_by_end or max_inj_end is None) else (float(last_s - max_inj_end) if last_s >= max_inj_end else 0.0)
            delay_s = (first_s - min_inj_start) if min_inj_start is not None else None
            summaries[cid] = {
                "affected": True,
                "is_injected_origin": cid in origin_components,
                "is_physical_origin": cid in phys_origins,
                "first_affected_s": first_s,
                "last_affected_s": last_s,
                "delay_from_earliest_injection_s": delay_s,
                "recovered_by_end": recovered_by_end,
                "recovery_after_end_s": rec_s,
                "n_affected_steps": int(len(hit)),
                "n_recovery_steps": int(np.sum(recovery_mask)),
                "peak_sigma_ratio": round(peak_sigma, 2),
                "peak_sensor": peak_sensor,
            }
        else:
            summaries[cid] = {
                "affected": False,
                "is_injected_origin": cid in origin_components,
                "is_physical_origin": cid in phys_origins,
                "first_affected_s": None,
                "last_affected_s": None,
                "delay_from_earliest_injection_s": None,
                "recovered_by_end": None,
                "recovery_after_end_s": None,
                "n_affected_steps": 0,
                "n_recovery_steps": 0,
                "peak_sigma_ratio": round(peak_sigma, 2),
                "peak_sensor": peak_sensor,
            }

    masks["is_any_recovery"] = any_recovery
    return summaries, masks


def attribute_simultaneous_incidents(
    spec: dict,
    rule: dict = PRIMARY_LABEL_RULE,
) -> dict:
    """Run controlled 4-way counterfactual (clean, A, B, A+B) for incident attribution."""
    faults = spec["faults"]
    if len(faults) != 2:
        raise ValueError("attribute_simultaneous_incidents requires exactly 2 faults")
    fa, fb = faults[0], faults[1]

    def _run(flist, tag):
        sim = OpenFeedCoolingSimulator(
            seed=spec["seed"],
            dt_s=spec["dt_s"],
            initial_regime=spec["initial_regime"],
            regime_schedule=spec["regime_schedule"],
            faults=flist,
            base_ambient_c=spec["base_ambient_c"],
        )
        return sim.simulate_run(spec["duration_s"], f"{spec['run_id']}_{tag}", spec["scenario_id"], split_role=spec["split_role"])

    clean = _run([], "clean")
    run_a = _run([fa], "a_only")
    run_b = _run([fb], "b_only")
    run_ab = _run([fa, fb], "combined")

    sum_a, _ = compute_component_step_labels(run_a, clean, rule=rule)
    sum_b, _ = compute_component_step_labels(run_b, clean, rule=rule)
    sum_ab, masks_ab = compute_component_step_labels(run_ab, clean, rule=rule)

    lat_c = clean["ground_truth"]["true_latent_state"]
    lat_a = run_a["ground_truth"]["true_latent_state"]
    lat_b = run_b["ground_truth"]["true_latent_state"]
    lat_ab = run_ab["ground_truth"]["true_latent_state"]

    per_component = {}
    for cid, cinfo in COMPONENT_SCHEMA.items():
        aff_a = bool(sum_a[cid]["affected"])
        aff_b = bool(sum_b[cid]["affected"])
        aff_ab = bool(sum_ab[cid]["affected"])
        inc_ids: List[str] = []
        if aff_a:
            inc_ids.append(fa.incident_id)
        if aff_b:
            inc_ids.append(fb.incident_id)

        if aff_a and aff_b and aff_ab:
            flag = "overlapping_both"
        elif (aff_a or aff_b) and not aff_ab:
            flag = "cancelled_in_combined"
        elif not aff_a and not aff_b and aff_ab:
            flag = "emergent_combined_only"
        elif aff_a or aff_b:
            flag = "single_incident"
        else:
            flag = "none"

        max_non_add = 0.0
        for sname, sinfo in cinfo["sensors"].items():
            col = f"{cid}.{sname}"
            sd = float(sinfo["noise_std"])
            dc = lat_ab[col].to_numpy(dtype=np.float64) - lat_c[col].to_numpy(dtype=np.float64)
            da = lat_a[col].to_numpy(dtype=np.float64) - lat_c[col].to_numpy(dtype=np.float64)
            db = lat_b[col].to_numpy(dtype=np.float64) - lat_c[col].to_numpy(dtype=np.float64)
            non_add = float(np.max(np.abs(dc - (da + db))) / sd)
            max_non_add = max(max_non_add, non_add)

        per_component[cid] = {
            "affected_by_a": aff_a,
            "affected_by_b": aff_b,
            "affected_in_combined": aff_ab,
            "incident_ids": inc_ids,
            "interaction_flag": flag,
            "max_non_additivity_sigma": round(max_non_add, 4),
        }

    return {
        "run_ab": run_ab,
        "clean": clean,
        "summary_ab": sum_ab,
        "masks_ab": masks_ab,
        "attribution": {
            "incident_a_id": fa.incident_id,
            "incident_a_type": fa.fault_type,
            "incident_a_origin": fa.origin_component,
            "incident_b_id": fb.incident_id,
            "incident_b_type": fb.fault_type,
            "incident_b_origin": fb.origin_component,
            "components": per_component,
        },
    }


def _save_split(split_name: str, data_root: Path, allow_overwrite: bool = False) -> dict:
    split_dir = data_root / split_name
    policy_path = split_dir / "ACCESS_POLICY.json"
    if policy_path.exists() and not allow_overwrite:
        existing_policy = json.loads(policy_path.read_text(encoding="utf-8"))
        if existing_policy.get("sealed") is True:
            raise FileExistsError(
                f"Refusing to overwrite existing sealed split: {split_name!r} at {split_dir}"
            )
    if split_name == "locked_test" and (split_dir / "CHECKSUMS.json").exists() and not allow_overwrite:
        raise FileExistsError(f"Refusing to overwrite existing locked_test checksums at {split_dir}")
    split_dir.mkdir(parents=True, exist_ok=True)
    plan = build_split_plan(split_name)

    tel_frames = []
    label_frames = []
    gt_runs = []
    max_m1 = 0.0
    max_m2 = 0.0
    all_finite = True

    for spec in plan:
        if len(spec["faults"]) == 2:
            attr_res = attribute_simultaneous_incidents(spec, rule=PRIMARY_LABEL_RULE)
            run = attr_res["run_ab"]
            comp_sum = attr_res["summary_ab"]
            comp_masks = attr_res["masks_ab"]
            attribution = attr_res["attribution"]
        else:
            sim_f = OpenFeedCoolingSimulator(
                seed=spec["seed"],
                dt_s=spec["dt_s"],
                initial_regime=spec["initial_regime"],
                regime_schedule=spec["regime_schedule"],
                faults=spec["faults"],
                base_ambient_c=spec["base_ambient_c"],
            )
            sim_c = OpenFeedCoolingSimulator(
                seed=spec["seed"],
                dt_s=spec["dt_s"],
                initial_regime=spec["initial_regime"],
                regime_schedule=spec["regime_schedule"],
                faults=[],
                base_ambient_c=spec["base_ambient_c"],
            )
            run = sim_f.simulate_run(spec["duration_s"], spec["run_id"], spec["scenario_id"], split_role=split_name)
            clean = sim_c.simulate_run(spec["duration_s"], f"{spec['run_id']}_clean", spec["scenario_id"], split_role=split_name)
            comp_sum, comp_masks = compute_component_step_labels(run, clean, rule=PRIMARY_LABEL_RULE)
            attribution = None

        gt = run["ground_truth"]
        tel = run["telemetry"].copy()
        num_cols = [c for c in tel.columns if c not in ("iso_timestamp", "regime_command")]
        if not np.all(np.isfinite(tel[num_cols].to_numpy(dtype=np.float64))):
            all_finite = False
        max_m1 = max(max_m1, float(gt["mass_balance_max_abs_err_tank1_m3"]))
        max_m2 = max(max_m2, float(gt["mass_balance_max_abs_err_tank2_m3"]))

        tel.insert(0, "run_id", spec["run_id"])
        tel_frames.append(tel)

        lab_df = pd.DataFrame({
            "run_id": spec["run_id"],
            "timestamp_s": tel["timestamp_s"].to_numpy(dtype=np.float64),
            "is_any_fault_injected": np.asarray(gt["is_fault_step"], dtype=np.int64),
            **comp_masks,
        })
        label_frames.append(lab_df)

        gt_runs.append({
            "run_id": spec["run_id"],
            "seed": spec["seed"],
            "scenario_id": spec["scenario_id"],
            "split_role": split_name,
            "initial_regime": spec["initial_regime"],
            "regime_schedule": spec["regime_schedule"],
            "base_ambient_c": spec["base_ambient_c"],
            "duration_s": gt["duration_s"],
            "n_steps": gt["n_steps"],
            "incidents": gt["incidents"],
            "sensor_glitch_steps_count": len(gt["sensor_glitch_steps"]),
            "mass_balance_max_abs_err_tank1_m3": gt["mass_balance_max_abs_err_tank1_m3"],
            "mass_balance_max_abs_err_tank2_m3": gt["mass_balance_max_abs_err_tank2_m3"],
            "component_summaries": comp_sum,
            "simultaneous_attribution": attribution,
        })

    tel_all = pd.concat(tel_frames, ignore_index=True)
    lab_all = pd.concat(label_frames, ignore_index=True)

    tel_path = split_dir / "telemetry.csv.gz"
    lab_path = split_dir / "labels_by_component.csv.gz"
    gt_path = split_dir / "ground_truth.json"

    tel_all.to_csv(tel_path, index=False, compression="gzip")
    lab_all.to_csv(lab_path, index=False, compression="gzip")
    gt_payload = {
        "schema_version": "1.0",
        "simulator_version": SIMULATOR_VERSION,
        "dataset_version": DATASET_VERSION,
        "split_name": split_name,
        "primary_label_rule": PRIMARY_LABEL_RULE,
        "n_runs": len(gt_runs),
        "runs": gt_runs,
    }
    gt_path.write_text(json.dumps(gt_payload, indent=2), encoding="utf-8")

    # Save SHA-256 checksums for every split file
    files_meta = {}
    for p in (tel_path, lab_path, gt_path):
        files_meta[p.name] = {
            "bytes": int(p.stat().st_size),
            "sha256": _sha256_file(p),
        }
    (split_dir / "CHECKSUMS.json").write_text(json.dumps(files_meta, indent=2), encoding="utf-8")

    is_sealed = split_name == "locked_test"
    access_policy = {
        "split_name": split_name,
        "sealed": is_sealed,
        "allow_dev_loading": not is_sealed,
        "notes": (
            "Sealed evaluation split. Do NOT inspect feature distributions, tune scenarios, "
            "or select thresholds using this split."
            if is_sealed
            else "Development partition permitted for training/validation baseline experiments."
        ),
    }
    (split_dir / "ACCESS_POLICY.json").write_text(json.dumps(access_policy, indent=2), encoding="utf-8")

    # Return ONLY integrity metadata for locked_test (zero distribution/label leakage)
    info = {
        "split_name": split_name,
        "seed_range": list(SPLIT_SEED_RANGES[split_name]),
        "n_runs": len(plan),
        "rows_per_run": int(RUN_DURATION_S / DT_S),
        "total_telemetry_rows": int(len(tel_all)),
        "telemetry_columns": list(tel_all.columns),
        "all_values_finite": bool(all_finite),
        "max_mass_err_tank1_m3": float(max_m1),
        "max_mass_err_tank2_m3": float(max_m2),
        "sealed": is_sealed,
        "files": files_meta,
        "scenario_counts_spec": dict(SPLIT_SCENARIO_COUNTS[split_name]),
    }
    if not is_sealed:
        # Development-only summary counts (never computed for locked_test)
        info["positive_affected_counts"] = {
            cid: int(lab_all[f"{cid}_affected"].sum()) for cid in COMPONENT_SCHEMA
        }
        info["recovery_step_counts"] = {
            cid: int(lab_all[f"{cid}_recovery"].sum()) for cid in COMPONENT_SCHEMA
        }
        info["incomplete_recovery_runs"] = {
            cid: int(sum(1 for r in gt_runs if r["component_summaries"][cid]["recovered_by_end"] is False))
            for cid in COMPONENT_SCHEMA
        }
    return info


def preflight_output_destinations(
    data_root: Path = DATA_ROOT,
    manifest_path: Path = MANIFEST_OUT_PATH,
    allow_overwrite: bool = False,
) -> None:
    """Check EVERY split directory before writing any file so train/val are never clobbered."""
    if allow_overwrite:
        return
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for sn in ("train", "val", "locked_test"):
            sdir = data_root / sn
            if sdir.exists() and sn in manifest.get("splits", {}):
                if (sdir / "CHECKSUMS.json").exists():
                    raise FileExistsError(
                        f"Refusing to overwrite frozen dataset split {sn!r} at {sdir} (manifest exists)"
                    )
    for sn in ("train", "val", "locked_test"):
        sdir = data_root / sn
        policy_path = sdir / "ACCESS_POLICY.json"
        if policy_path.exists():
            existing_policy = json.loads(policy_path.read_text(encoding="utf-8"))
            if existing_policy.get("sealed") is True:
                raise FileExistsError(f"Refusing to overwrite existing sealed split: {sn!r} at {sdir}")
        if sn == "locked_test" and (sdir / "CHECKSUMS.json").exists():
            raise FileExistsError(f"Refusing to overwrite existing locked_test checksums at {sdir}")


def verify_manifest_checksums(
    data_root: Path = DATA_ROOT,
    manifest_path: Path = MANIFEST_OUT_PATH,
    splits: Sequence[str] = ("train", "val", "locked_test"),
) -> Dict[str, bool]:
    """Verify disk files against the authoritative tracked manifest SHA-256 hashes."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    out: Dict[str, bool] = {}
    for sn in splits:
        expected_files = manifest["splits"][sn]["files"]
        ok = True
        for fname, fmeta in expected_files.items():
            fpath = data_root / sn / fname
            if not fpath.exists() or _sha256_file(fpath) != fmeta["sha256"]:
                ok = False
                break
        out[sn] = ok
    if not all(out.values()):
        raise RuntimeError(f"Manifest checksum verification failed: {out}")
    return out


def generate_and_seal_all(
    data_root: Path = DATA_ROOT,
    manifest_path: Path = MANIFEST_OUT_PATH,
    allow_overwrite: bool = False,
) -> dict:
    """Generate train, val, and sealed locked_test partitions outside Git."""
    preflight_output_destinations(data_root=data_root, manifest_path=manifest_path, allow_overwrite=allow_overwrite)
    data_root.mkdir(parents=True, exist_ok=True)
    splits_meta = {}
    for split_name in ("train", "val", "locked_test"):
        print(f"Generating {split_name} (seeds {SPLIT_SEED_RANGES[split_name][0]}..{SPLIT_SEED_RANGES[split_name][1]})...")
        splits_meta[split_name] = _save_split(split_name, data_root, allow_overwrite=allow_overwrite)

    manifest = {
        "schema_version": "1.0",
        "simulator_version": SIMULATOR_VERSION,
        "dataset_version": DATASET_VERSION,
        "data_root_relative": "data_external/virtual_factory_v1",
        "components_count": len(COMPONENT_SCHEMA),
        "sensors_count": sum(len(c["sensors"]) for c in COMPONENT_SCHEMA.values()),
        "edges_count": len(EDGE_LIST),
        "run_duration_s": RUN_DURATION_S,
        "dt_s": DT_S,
        "common_warmup_steps": COMMON_WARMUP_STEPS,
        "primary_label_rule": PRIMARY_LABEL_RULE,
        "allowlist_sensors": {k: list(v) for k, v in COMPONENT_SENSOR_ALLOWLIST.items()},
        "allowlist_context": list(ALLOWLIST_CONTEXT_FIELDS),
        "fault_param_distributions": FAULT_PARAM_DISTRIBUTIONS,
        "held_out_fault_family": "vessel_leak",
        "held_out_note": "Excluded from train/val model development; previously checked mechanically on isolated dev seed 999.",
        "splits": splits_meta,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def load_development_split(split_name: str, data_root: Path = DATA_ROOT) -> Tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Load ONLY train or val. Strictly rejects locked_test."""
    if split_name not in ("train", "val"):
        raise PermissionError(f"Refusing to load non-development split: {split_name!r}")
    split_dir = (data_root / split_name).resolve()
    if "locked_test" in str(split_dir).lower():
        raise PermissionError("Access to locked_test directory is forbidden in development loader")

    policy_path = split_dir / "ACCESS_POLICY.json"
    if policy_path.exists():
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        if policy.get("sealed") or not policy.get("allow_dev_loading", False):
            raise PermissionError(f"Split {split_name!r} is sealed by ACCESS_POLICY.json")

    tel_df = pd.read_csv(split_dir / "telemetry.csv.gz")
    lab_df = pd.read_csv(split_dir / "labels_by_component.csv.gz")
    gt = json.loads((split_dir / "ground_truth.json").read_text(encoding="utf-8"))
    return tel_df, lab_df, gt


def build_component_feature_matrix(
    telemetry_df: pd.DataFrame,
    component_id: str,
    include_context: bool = True,
) -> Tuple[pd.DataFrame, List[str]]:
    """Extract strictly allowlisted observed features for one component.

    Metadata columns (`run_id`, timestamps, labels, latent state, etc.) are never
    included in the returned feature matrix.
    """
    if component_id not in COMPONENT_SENSOR_ALLOWLIST:
        raise ValueError(f"Unknown component_id: {component_id!r}")
    sensor_cols = list(COMPONENT_SENSOR_ALLOWLIST[component_id])
    out = telemetry_df[sensor_cols].copy()
    feat_cols = list(sensor_cols)

    if include_context:
        for reg in REGIME_CATEGORIES:
            cname = f"regime_is_{reg}"
            out[cname] = (telemetry_df["regime_command"].astype(str) == reg).astype(np.float64)
            feat_cols.append(cname)
        out["demand_setpoint_lps"] = telemetry_df["demand_setpoint_lps"].astype(np.float64)
        out["ambient_temp_c"] = telemetry_df["ambient_temp_c"].astype(np.float64)
        feat_cols.extend(["demand_setpoint_lps", "ambient_temp_c"])

    assert_no_metadata_leakage(feat_cols)
    return out[feat_cols], feat_cols


if __name__ == "__main__":
    m = generate_and_seal_all()
    print(f"Manifest saved: {MANIFEST_OUT_PATH}")
    for sn, info in m["splits"].items():
        print(
            f"  [{sn}] runs={info['n_runs']} rows={info['total_telemetry_rows']} "
            f"finite={info['all_values_finite']} m1={info['max_mass_err_tank1_m3']:.2e} "
            f"m2={info['max_mass_err_tank2_m3']:.2e} sealed={info['sealed']}"
        )
