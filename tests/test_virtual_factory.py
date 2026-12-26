"""Automated verification suite for the isolated 6-component virtual factory simulator."""

import hashlib
from pathlib import Path
import sys
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from virtual_factory import (
    COMPONENT_SCHEMA,
    EDGE_LIST,
    FIXED_FUTURE_SPLIT_PROTOCOL,
    FORBIDDEN_METADATA_FIELDS,
    INFERENCE_CONTEXT_FIELDS,
    FaultSpec,
    OpenFeedCoolingSimulator,
    assert_no_metadata_leakage,
    compute_paired_affected_timeline,
)

# Original production artifacts & datasets that must never change
ORIGINAL_ARTIFACT_SHA256 = {
    "ai-service/lstm_autoencoder.pth": "1772fb800760c9cb807d5d8bc5b9021fab886c50963f7c284e0f6b1bedd2a30c",
    "ai-service/gnn_model.pth": "459632b323d3a25538869ef05ea0e4d71a9bab664f0b17fb3df1ca3ee09eb4a8",
    "ai-service/scaler.save": "1fe746181ab28b429458d05e449f2b1f8eed1b9703329e9f853d97e4137d0546",
    "ai-service/scaler_params.json": "843a9ca46f0157cda8e9e8a3568ca341c0248afcf028a8aa89547e5372052681",
    "ai-service/threshold.txt": "4f3837599c7c18e48e069f970b689cd5aa05c763349d36af0f85d7dfa256f28f",
    "ai-service/metrics.json": "bf91f672bbb741b4c238bd9e0d2544ae9399e851452afeb8e237217f5006dd86",
    "data/sensor_data.csv": "f3069fdb2192c93abd3e0f754ed87fa9c33662ebf04672ee51b782c3648e96ff",
    "data/plc_industrial_control_dataset.csv": "b9ccaa936dd1a83c0411b0627e006ca25cb765019eef055a400feb8ebfb9120d",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_determinism_and_seed_variation():
    r1 = OpenFeedCoolingSimulator(seed=123).simulate_run(60.0, "a", "norm")
    r2 = OpenFeedCoolingSimulator(seed=123).simulate_run(60.0, "b", "norm")
    r3 = OpenFeedCoolingSimulator(seed=124).simulate_run(60.0, "c", "norm")

    np.testing.assert_array_equal(
        r1["telemetry"].drop(columns=["iso_timestamp", "regime_command"]).to_numpy(),
        r2["telemetry"].drop(columns=["iso_timestamp", "regime_command"]).to_numpy(),
    )
    assert not np.allclose(
        r1["telemetry"]["C4.temp_c"].to_numpy(),
        r3["telemetry"]["C4.temp_c"].to_numpy(),
    )


def test_schema_units_and_synchronized_timestamps():
    assert len(COMPONENT_SCHEMA) == 6
    assert len(EDGE_LIST) == 7
    run = OpenFeedCoolingSimulator(seed=10, dt_s=1.0).simulate_run(10.0, "r1", "norm", long_format=True)
    wide = run["telemetry"]
    long_df = run["telemetry_long"]

    expected_cols = [f"{cid}.{s}" for cid, ci in COMPONENT_SCHEMA.items() for s in ci["sensors"]]
    assert len(expected_cols) == 17
    for c in expected_cols:
        assert c in wide.columns
    assert list(wide["timestamp_s"]) == [float(i) for i in range(10)]

    assert long_df is not None
    assert len(long_df) == 10 * 17
    required_long = {
        "timestamp_s", "iso_timestamp", "component_id", "component_type",
        "sensor_name", "value", "unit", *INFERENCE_CONTEXT_FIELDS,
    }
    assert required_long.issubset(set(long_df.columns))
    # Every timestamp has exactly all 6 components synchronized
    counts = long_df.groupby("timestamp_s")["component_id"].nunique()
    assert (counts == 6).all()
    # Units match schema
    unit_check = long_df[(long_df["component_id"] == "C1") & (long_df["sensor_name"] == "level_m")]["unit"]
    assert (unit_check == "m").all()


def test_mass_balance_stability_and_loud_bounds_failure():
    sim = OpenFeedCoolingSimulator(
        seed=101,
        initial_regime="idle",
        regime_schedule=[(100.0, "nominal"), (220.0, "high_load"), (360.0, "nominal")],
    )
    run = sim.simulate_run(500.0, "reg", "regime_shift")
    gt = run["ground_truth"]
    assert gt["mass_balance_max_abs_err_tank1_m3"] < 1e-9
    assert gt["mass_balance_max_abs_err_tank2_m3"] < 1e-9
    lat = gt["true_latent_state"]
    assert np.isfinite(lat.to_numpy()).all()
    assert (lat["C1.level_m"] > 0.05).all() and (lat["C1.level_m"] < 2.95).all()
    assert (lat["C4.level_m"] > 0.05).all() and (lat["C4.level_m"] < 2.95).all()
    assert (lat["C4.temp_c"] > 20.0).all() and (lat["C4.temp_c"] < 100.0).all()
    assert gt["is_fault_step"] == [0] * 500

    # Loud failure when physical bounds break (no silent clipping)
    bad = OpenFeedCoolingSimulator(seed=1, faults=[FaultSpec("BAD", "vessel_leak", "C4", 0.0, 400.0, 80.0)])
    with pytest.raises(RuntimeError, match="out of physical bounds"):
        bad.simulate_run(400.0, "bad", "overflow_or_dry")


def test_dt_numerical_consistency():
    f = [FaultSpec("INC_03", "valve_stuck_closed", "C3", 180.0, 360.0, 0.25)]
    r_half = OpenFeedCoolingSimulator(seed=104, dt_s=0.5, faults=f).simulate_run(400.0, "a", "s")
    r_one = OpenFeedCoolingSimulator(seed=104, dt_s=1.0, faults=f).simulate_run(400.0, "b", "s")
    assert abs(r_half["ground_truth"]["true_latent_state"]["C4.level_m"].iloc[-1] - r_one["ground_truth"]["true_latent_state"]["C4.level_m"].iloc[-1]) < 0.01
    assert abs(r_half["ground_truth"]["true_latent_state"]["C4.temp_c"].iloc[-1] - r_one["ground_truth"]["true_latent_state"]["C4.temp_c"].iloc[-1]) < 0.15


def test_normal_stability_and_smooth_regime_transition():
    norm = OpenFeedCoolingSimulator(seed=100, initial_regime="nominal").simulate_run(300.0, "n", "n")
    nlat = norm["ground_truth"]["true_latent_state"]
    assert 1.55 <= nlat["C4.level_m"].min() and nlat["C4.level_m"].max() <= 1.65
    assert 47.5 <= nlat["C4.temp_c"].min() and nlat["C4.temp_c"].max() <= 48.5

    reg = OpenFeedCoolingSimulator(
        seed=101,
        initial_regime="idle",
        regime_schedule=[(100.0, "high_load")],
    ).simulate_run(300.0, "r", "r")
    rlat = reg["ground_truth"]["true_latent_state"]
    # Flow ramps up gradually rather than jumping in one second
    step_diffs = np.abs(np.diff(rlat["C2.flow_lps"].to_numpy()))
    assert rlat["C2.flow_lps"].iloc[200] > rlat["C2.flow_lps"].iloc[50] + 2.0
    assert float(step_diffs.max()) < 0.35
    assert sum(reg["ground_truth"]["is_fault_step"]) == 0


def test_isolated_shared_and_cascading_faults():
    # Isolated bearing wear on C2 (Kirchhoff bus C0 reflects motor current; C1/C3/C4/C5 untouched)
    iso_f = OpenFeedCoolingSimulator(seed=102, faults=[FaultSpec("I1", "bearing_wear", "C2", 120.0, 240.0, 0.8, ramp_s=20.0)]).simulate_run(360.0, "f", "iso")
    iso_c = OpenFeedCoolingSimulator(seed=102).simulate_run(360.0, "c", "iso")
    iso_tl = compute_paired_affected_timeline(iso_f, iso_c)["components"]
    assert iso_tl["C2"]["affected"] is True
    assert iso_tl["C2"]["recovered_by_end"] is True
    assert iso_tl["C0"]["affected"] is True
    for untouched in ("C1", "C3", "C4", "C5"):
        assert iso_tl[untouched]["affected"] is False

    # Shared upstream power sag on C0 hits both powered machines C2 and C5
    sag_f = OpenFeedCoolingSimulator(seed=103, faults=[FaultSpec("I2", "power_sag", "C0", 120.0, 240.0, 0.18)]).simulate_run(300.0, "f", "sag")
    sag_c = OpenFeedCoolingSimulator(seed=103).simulate_run(300.0, "c", "sag")
    sag_tl = compute_paired_affected_timeline(sag_f, sag_c)["components"]
    assert sag_tl["C0"]["affected"] is True
    assert sag_tl["C2"]["affected"] is True
    assert sag_tl["C5"]["affected"] is True

    # Cascading valve stuck on C3 propagates with real delay: C3/C2 before C4 before C5
    cas_f = OpenFeedCoolingSimulator(seed=104, faults=[FaultSpec("I3", "valve_stuck_closed", "C3", 180.0, 360.0, 0.25)]).simulate_run(600.0, "f", "cas")
    cas_c = OpenFeedCoolingSimulator(seed=104).simulate_run(600.0, "c", "cas")
    cas_tl = compute_paired_affected_timeline(cas_f, cas_c)["components"]
    assert cas_tl["C3"]["first_affected_s"] < cas_tl["C4"]["first_affected_s"] < cas_tl["C5"]["first_affected_s"]
    assert cas_tl["C5"]["recovered_by_end"] is True


def test_simultaneous_independent_faults_and_sensor_glitches():
    sim_f = OpenFeedCoolingSimulator(
        seed=105,
        faults=[
            FaultSpec("INC_A", "bearing_wear", "C2", 120.0, 240.0, 0.7, ramp_s=10.0),
            FaultSpec("INC_B", "hx_fouling", "C5", 170.0, 290.0, 0.65, ramp_s=10.0),
        ],
    ).simulate_run(400.0, "f", "sim")
    incidents = sim_f["ground_truth"]["incidents"]
    assert len(incidents) == 2
    assert incidents[0]["incident_id"] != incidents[1]["incident_id"]
    assert {inc["origin_component"] for inc in incidents} == {"C2", "C5"}

    # Sensor flatline leaves true latent state bitwise identical to paired clean run
    gl_f = OpenFeedCoolingSimulator(
        seed=106,
        faults=[FaultSpec("G1", "sensor_flatline", "C4", 100.0, 160.0, 0.0, target_sensor="temp_c")],
    ).simulate_run(220.0, "gf", "flatline")
    gl_c = OpenFeedCoolingSimulator(seed=106).simulate_run(220.0, "gc", "flatline")
    np.testing.assert_array_equal(
        gl_f["ground_truth"]["true_latent_state"].to_numpy(),
        gl_c["ground_truth"]["true_latent_state"].to_numpy(),
    )
    flat_slice = gl_f["telemetry"].loc[100:159, "C4.temp_c"]
    assert flat_slice.nunique() == 1
    assert len(gl_f["ground_truth"]["sensor_glitch_steps"]) == 60

    # Sensor spike leaves true latent state bitwise identical and jumps observed reading
    sp_f = OpenFeedCoolingSimulator(
        seed=107,
        faults=[FaultSpec("G2", "sensor_spike", "C2", 120.0, 123.0, 1.2, target_sensor="discharge_bar")],
    ).simulate_run(200.0, "sf", "spike")
    sp_c = OpenFeedCoolingSimulator(seed=107).simulate_run(200.0, "sc", "spike")
    np.testing.assert_array_equal(
        sp_f["ground_truth"]["true_latent_state"].to_numpy(),
        sp_c["ground_truth"]["true_latent_state"].to_numpy(),
    )
    assert float(sp_f["telemetry"].loc[120, "C2.discharge_bar"] - sp_c["telemetry"].loc[120, "C2.discharge_bar"]) == pytest.approx(1.2, abs=1e-6)


def test_metadata_separation_leakage_guard_and_heldout_protocol():
    run = OpenFeedCoolingSimulator(seed=108).simulate_run(20.0, "sep", "sep")
    tel_cols = set(run["telemetry"].columns)
    assert tel_cols.isdisjoint(set(FORBIDDEN_METADATA_FIELDS))
    assert_no_metadata_leakage(list(tel_cols))

    with pytest.raises(ValueError, match="leaked"):
        assert_no_metadata_leakage(["C2.flow_lps", "incident_id"])
    with pytest.raises(ValueError, match="leaked"):
        assert_no_metadata_leakage(["C2.flow_lps", "fault_type_bearing_wear"])

    # Non-overlapping seed ranges across future splits
    tr = set(range(FIXED_FUTURE_SPLIT_PROTOCOL["train"]["seed_range"][0], FIXED_FUTURE_SPLIT_PROTOCOL["train"]["seed_range"][1] + 1))
    va = set(range(FIXED_FUTURE_SPLIT_PROTOCOL["val"]["seed_range"][0], FIXED_FUTURE_SPLIT_PROTOCOL["val"]["seed_range"][1] + 1))
    te = set(range(FIXED_FUTURE_SPLIT_PROTOCOL["locked_test"]["seed_range"][0], FIXED_FUTURE_SPLIT_PROTOCOL["locked_test"]["seed_range"][1] + 1))
    assert tr.isdisjoint(va) and tr.isdisjoint(te) and va.isdisjoint(te)
    assert FIXED_FUTURE_SPLIT_PROTOCOL["locked_test"]["held_out_fault_type"] == "vessel_leak"
    assert "vessel_leak" not in FIXED_FUTURE_SPLIT_PROTOCOL["train"]["included_fault_types"]
    assert "vessel_leak" not in FIXED_FUTURE_SPLIT_PROTOCOL["val"]["included_fault_types"]

    # Mechanical sanity check for held-out vessel_leak on non-test seed 999
    lk = OpenFeedCoolingSimulator(seed=999, faults=[FaultSpec("HO", "vessel_leak", "C4", 120.0, 240.0, 2.0, ramp_s=10.0)]).simulate_run(360.0, "lk", "lk")
    assert lk["ground_truth"]["mass_balance_max_abs_err_tank2_m3"] < 1e-9


def test_original_production_artifacts_unchanged():
    for rel, expected_sha in ORIGINAL_ARTIFACT_SHA256.items():
        path = REPO_ROOT / rel
        assert path.exists(), f"Missing original artifact: {rel}"
        assert _sha256(path) == expected_sha, f"Checksum changed for {rel}"
