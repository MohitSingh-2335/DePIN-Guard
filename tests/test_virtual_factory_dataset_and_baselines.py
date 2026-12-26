"""Tests for virtual factory dataset generation, attribution, leakage guards, and baselines."""

import hashlib
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from preprocessing import TrainFittedScaler
from virtual_factory.dataset_builder import (
    COMPONENT_SENSOR_ALLOWLIST,
    DATA_ROOT,
    MANIFEST_OUT_PATH,
    PRIMARY_LABEL_RULE,
    SPLIT_SEED_RANGES,
    attribute_simultaneous_incidents,
    build_component_feature_matrix,
    build_split_plan,
    compute_component_step_labels,
    load_development_split,
)
from virtual_factory.process_simulator import (
    COMPONENT_SCHEMA,
    FORBIDDEN_METADATA_FIELDS,
    FaultSpec,
    OpenFeedCoolingSimulator,
)
from virtual_factory.run_local_baselines import (
    RESULTS_PATH,
    _causal_diff_within_runs,
    _causal_rolling_mean_residual,
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.mark.skipif(not (DATA_ROOT / "locked_test" / "CHECKSUMS.json").exists(), reason="generated dataset absent")
def test_split_isolation_checksums_and_locked_test_guard():
    # Routine loader must strictly reject locked_test
    with pytest.raises(PermissionError):
        load_development_split("locked_test")
    with pytest.raises(PermissionError):
        load_development_split("train/../locked_test")

    policy = json.loads((DATA_ROOT / "locked_test" / "ACCESS_POLICY.json").read_text(encoding="utf-8"))
    assert policy["sealed"] is True
    assert policy["allow_dev_loading"] is False

    # Verify SHA-256 checksums for all 3 split directories (zero feature inspection on locked_test)
    for split_name in ("train", "val", "locked_test"):
        sdir = DATA_ROOT / split_name
        checks = json.loads((sdir / "CHECKSUMS.json").read_text(encoding="utf-8"))
        for fname, meta in checks.items():
            fpath = sdir / fname
            assert fpath.exists()
            assert _sha256_file(fpath) == meta["sha256"]

    manifest = json.loads(MANIFEST_OUT_PATH.read_text(encoding="utf-8"))
    assert manifest["splits"]["locked_test"]["sealed"] is True
    assert "positive_affected_counts" not in manifest["splits"]["locked_test"]


def test_seed_run_disjointness_reproducibility_and_diversity():
    p_tr_1 = build_split_plan("train")
    p_tr_2 = build_split_plan("train")
    p_va = build_split_plan("val")
    p_te = build_split_plan("locked_test")

    # Deterministic plan generation
    assert [(r["run_id"], r["seed"], r["scenario_id"], r["base_ambient_c"]) for r in p_tr_1] == [
        (r["run_id"], r["seed"], r["scenario_id"], r["base_ambient_c"]) for r in p_tr_2
    ]

    # Disjoint seeds and run_ids across all 3 splits
    seeds_tr = {r["seed"] for r in p_tr_1}
    seeds_va = {r["seed"] for r in p_va}
    seeds_te = {r["seed"] for r in p_te}
    assert seeds_tr.isdisjoint(seeds_va) and seeds_tr.isdisjoint(seeds_te) and seeds_va.isdisjoint(seeds_te)
    assert len(seeds_tr) == 100 and len(seeds_va) == 100 and len(seeds_te) == 100

    ids_tr = {r["run_id"] for r in p_tr_1}
    ids_va = {r["run_id"] for r in p_va}
    ids_te = {r["run_id"] for r in p_te}
    assert ids_tr.isdisjoint(ids_va) and ids_tr.isdisjoint(ids_te) and ids_va.isdisjoint(ids_te)

    # Diversity: scenario is shuffled (not contiguous blocks), varied start/ambient/regime/severity
    tr_scens = [r["scenario_id"] for r in p_tr_1]
    assert "heldout_vessel_leak" not in tr_scens
    assert "heldout_vessel_leak" not in [r["scenario_id"] for r in p_va]
    assert sum(1 for r in p_te if r["scenario_id"] == "heldout_vessel_leak") == 12
    assert tr_scens != sorted(tr_scens)
    assert len({r["base_ambient_c"] for r in p_tr_1}) > 80
    assert len({r["initial_regime"] for r in p_tr_1}) == 3
    fault_starts = [r["faults"][0].start_s for r in p_tr_1 if r["faults"]]
    fault_sevs = [r["faults"][0].severity for r in p_tr_1 if r["faults"] and r["faults"][0].fault_type == "bearing_wear"]
    assert len(set(fault_starts)) > 40
    assert len(set(fault_sevs)) == len(fault_sevs)


def test_feature_allowlist_leakage_guard_and_train_only_scaler():
    sim = OpenFeedCoolingSimulator(seed=501)
    tel = sim.simulate_run(40.0, "r1", "norm")["telemetry"]
    tel["run_id"] = "r1"

    expected_counts = {"C0": 2, "C1": 2, "C2": 4, "C3": 3, "C4": 3, "C5": 3}
    for cid, exp_n in expected_counts.items():
        X_sens, s_cols = build_component_feature_matrix(tel, cid, include_context=False)
        assert len(s_cols) == exp_n
        assert set(s_cols) == set(COMPONENT_SENSOR_ALLOWLIST[cid])
        assert set(s_cols).isdisjoint(set(FORBIDDEN_METADATA_FIELDS))

        X_ctx, c_cols = build_component_feature_matrix(tel, cid, include_context=True)
        assert len(c_cols) == exp_n + 5  # 3 one-hot regime + demand + ambient
        assert "run_id" not in c_cols and "timestamp_s" not in c_cols

        # Metadata mutation must leave features and fitted scaler identical
        pert = tel.copy()
        pert["run_id"] = "changed_id"
        pert["incident_id"] = "INC_FAKE"
        pert["fault_type"] = "power_sag"
        X_pert, _ = build_component_feature_matrix(pert, cid, include_context=True)
        np.testing.assert_array_equal(X_ctx.to_numpy(), X_pert.to_numpy())

        # Scaler refuses non-train splits
        sc = TrainFittedScaler(c_cols, scaler_type="standard")
        with pytest.raises(ValueError, match="non-training"):
            sc.fit(X_ctx, split_name="val")


def test_four_way_simultaneous_attribution_and_recovery_mask():
    spec = {
        "run_id": "pair_test",
        "split_role": "dev",
        "seed": 888,
        "scenario_id": "simultaneous_independent",
        "duration_s": 500.0,
        "dt_s": 1.0,
        "initial_regime": "nominal",
        "regime_schedule": [],
        "base_ambient_c": 22.0,
        "faults": [
            FaultSpec("PAIR_A", "bearing_wear", "C2", 120.0, 260.0, 0.8, ramp_s=15.0),
            FaultSpec("PAIR_B", "hx_fouling", "C5", 160.0, 300.0, 0.65, ramp_s=20.0),
        ],
    }
    res = attribute_simultaneous_incidents(spec, rule=PRIMARY_LABEL_RULE)
    attr = res["attribution"]
    assert attr["incident_a_id"] == "PAIR_A"
    assert attr["incident_b_id"] == "PAIR_B"
    assert attr["components"]["C2"]["incident_ids"] == ["PAIR_A"]
    assert attr["components"]["C5"]["incident_ids"] == ["PAIR_B"]
    # On C0, bearing_wear raises pump current while hx_fouling drops cooler current
    assert attr["components"]["C0"]["affected_by_a"] is True
    assert attr["components"]["C0"]["affected_by_b"] is True
    assert "PAIR_A" in attr["components"]["C0"]["incident_ids"]
    assert "PAIR_B" in attr["components"]["C0"]["incident_ids"]

    # Recovery mask must only mark steps >= max injected end (300.0s) that are still affected
    masks = res["masks_ab"]
    ts = res["run_ab"]["telemetry"]["timestamp_s"].to_numpy()
    for cid in COMPONENT_SCHEMA:
        rec = masks[f"{cid}_recovery"]
        aff = masks[f"{cid}_affected"]
        assert np.all(rec[ts < 300.0] == 0)
        assert np.all(rec <= aff)
    assert int(np.sum(masks["C5_recovery"])) > 0


def test_causal_baseline_features_no_future_leakage_or_run_bridging():
    df = pd.DataFrame({
        "run_id": ["r1"] * 10 + ["r2"] * 10,
        "s1": np.arange(20, dtype=np.float64),
    })
    df_future = df.copy()
    df_future.loc[8, "s1"] = 9999.0  # future step relative to index 5
    df_future.loc[10, "s1"] = -5000.0  # first step of second run

    rids = df["run_id"].to_numpy()
    d1 = _causal_diff_within_runs(df, rids, ["s1"])
    d2 = _causal_diff_within_runs(df_future, rids, ["s1"])
    np.testing.assert_array_equal(d1[:8], d2[:8])
    # First step of r2 must be 0.0 (never bridges from r1 index 9!)
    assert d1[10, 0] == 0.0 and d2[10, 0] == 0.0

    m1 = _causal_rolling_mean_residual(df, rids, ["s1"], window=5)
    m2 = _causal_rolling_mean_residual(df_future, rids, ["s1"], window=5)
    np.testing.assert_array_equal(m1[:8], m2[:8])
    assert m1[10, 0] == 0.0 and m2[10, 0] == 0.0


@pytest.mark.skipif(not RESULTS_PATH.exists(), reason="baseline results not generated yet")
def test_baseline_results_did_not_touch_locked_test():
    res = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    assert res["split_evaluated"] == "val"
    assert res["locked_test_touched"] is False
    assert res["metadata_perturbation_invariance_ok"] is True
    assert res["train_clean_normal_runs_used_for_fit"] == 35
    assert set(res["per_component_results"].keys()) == set(COMPONENT_SCHEMA.keys())
    # Ensure false_alert_episodes_per_unit uses real seconds/hours (not nanosecond float bug)
    for mname, mres in res["pooled_results"].items():
        fa_hr = mres["event_metrics"]["false_alert_episodes_per_unit"]
        assert fa_hr is None or fa_hr < 200.0, f"Unrealistic FA/h on {mname}: {fa_hr}"
