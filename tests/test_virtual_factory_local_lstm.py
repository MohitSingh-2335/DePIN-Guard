"""Tests for local LSTM development, corrected metrics, stagnation baseline, and evidence schema."""

import hashlib
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest
import torch

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from lstm_models import BottleneckLSTMAutoencoder, OneStepLSTMForecaster
from metrics import compute_event_metrics, compute_point_metrics
from virtual_factory.dataset_builder import (
    COMPONENT_SENSOR_ALLOWLIST,
    DATA_ROOT,
    _save_split,
    load_development_split,
)
from virtual_factory.local_lstm_eval import (
    CKPT_DIR,
    CKPT_MANIFEST_PATH,
    EVIDENCE_OUT_PATH,
    HIDDEN_DIM,
    LATENT_DIM,
    RESULTS_PATH,
    SEQ_LEN,
    build_causal_windows,
    compute_factory_level_metrics,
    fit_stagnation_tolerances,
    partition_clean_train_runs,
    score_causal_stagnation,
    verify_frozen_dataset_checksums,
)
from virtual_factory.process_simulator import COMPONENT_SCHEMA, FORBIDDEN_METADATA_FIELDS


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def test_hand_calculated_duration_false_alerts_and_constant_scores():
    # Two runs of 10s each (20s total = 20/3600 hours = 1/180 hour).
    # Run A: true event [4, 7) (3s), pred [2, 3) (false episode, 1s) and [5, 8) (hits event, delay=1s, 1 FP step at t=7).
    # Run B: no true event (10 normal s), pred [1, 3) (false episode, 2s).
    # Total normal steps = 17, total FP steps = 1 + 1 + 2 = 4 => fp_normal_time_pct = 4/17*100 = 23.52941%.
    # False episodes = 2 (Run A [2,3) and Run B [1,3)) => FA/h = 2 / (20/3600) = 360.0.
    y_true = [0, 0, 0, 0, 1, 1, 1, 0, 0, 0] + [0] * 10
    y_pred = [0, 0, 1, 0, 0, 1, 1, 1, 0, 0] + [0, 1, 1, 0, 0, 0, 0, 0, 0, 0]
    rids = ["A"] * 10 + ["B"] * 10
    ts_a = pd.date_range("2026-01-01T00:00:00Z", periods=10, freq="1s")
    ts_b = pd.date_range("2026-01-01T00:00:00Z", periods=10, freq="1s")
    iso = list(ts_a) + list(ts_b)

    em = compute_event_metrics(y_true, y_pred, step_seconds=1.0, unit_label="hour", run_ids=rids, timestamps=iso)
    assert em["n_events"] == 1
    assert em["detected_events"] == 1
    assert em["median_delay_steps"] == pytest.approx(1.0)
    assert em["median_delay_seconds"] == pytest.approx(1.0)
    assert em["n_false_alert_episodes"] == 2
    assert em["false_alert_episodes_per_unit"] == pytest.approx(360.0, rel=1e-6)
    assert em["fp_normal_time_pct"] == pytest.approx(4.0 / 17.0 * 100.0, rel=1e-6)

    # Constant-score ROC-AUC == 0.5 and AP == positive prevalence (3/20 = 0.15)
    pm = compute_point_metrics(y_true, [0] * 20, y_score=[0.0] * 20)
    assert pm["roc_auc"] == pytest.approx(0.5)
    assert pm["average_precision"] == pytest.approx(3.0 / 20.0)


def test_factory_level_metrics_separate_from_component_hours():
    rids = np.array(["R1"] * 10 + ["R2"] * 10, dtype=object)
    iso = np.array(
        list(pd.date_range("2026-01-01T00:00:00Z", periods=10, freq="1s"))
        + list(pd.date_range("2026-01-01T00:00:00Z", periods=10, freq="1s"))
    )
    comp_truth = {"C0": np.zeros(20, dtype=np.int64), "C1": np.zeros(20, dtype=np.int64)}
    comp_preds = {
        "C0": np.array([0, 1, 1, 0, 0, 0, 0, 0, 0, 0] + [0] * 10, dtype=np.int64),
        "C1": np.array([0, 1, 1, 0, 0, 0, 0, 0, 0, 0] + [0] * 10, dtype=np.int64),
    }
    fac = compute_factory_level_metrics(comp_preds, comp_truth, rids, iso, {"C0": 1, "C1": 1}, n_factory_hours=20.0 / 3600.0)
    assert fac["summed_component_false_alert_episodes"] == 2
    assert fac["factory_false_alert_episodes"] == 1  # simultaneous overlap merges to 1 factory episode
    assert fac["factory_alert_occupancy_pct"] == pytest.approx(10.0)


@pytest.mark.skipif(not (DATA_ROOT / "locked_test" / "ACCESS_POLICY.json").exists(), reason="generated dataset absent")
def test_sealed_overwrite_guard_and_frozen_checksums():
    with pytest.raises(FileExistsError, match="sealed"):
        _save_split("locked_test", DATA_ROOT, allow_overwrite=False)
    with pytest.raises(PermissionError):
        load_development_split("locked_test")
    status = verify_frozen_dataset_checksums(DATA_ROOT)
    assert status == {"train": True, "val": True, "locked_test": True}


@pytest.mark.skipif(not (DATA_ROOT / "train" / "ground_truth.json").exists(), reason="generated dataset absent")
def test_internal_clean_split_disjoint_and_regime_covered():
    tr_gt = json.loads((DATA_ROOT / "train" / "ground_truth.json").read_text(encoding="utf-8"))
    fit_runs, es_runs, cal_runs = partition_clean_train_runs(tr_gt)
    assert len(fit_runs) == 25 and len(es_runs) == 5 and len(cal_runs) == 5
    assert set(fit_runs).isdisjoint(es_runs)
    assert set(fit_runs).isdisjoint(cal_runs)
    assert set(es_runs).isdisjoint(cal_runs)

    by_id = {r["run_id"]: r for r in tr_gt["runs"]}
    for group in (fit_runs, es_runs, cal_runs):
        seen_regs = set()
        for rid in group:
            seen_regs.add(by_id[rid]["initial_regime"])
            for _, rname in by_id[rid]["regime_schedule"]:
                seen_regs.add(rname)
        assert seen_regs == {"idle", "nominal", "high_load"}


def test_causal_windows_and_stagnation_no_future_or_cross_run_leak():
    rng = np.random.default_rng(7)
    X = rng.normal(size=(100, 7)).astype(np.float32)
    rids = np.array(["r1"] * 50 + ["r2"] * 50, dtype=object)
    ts = np.concatenate([np.arange(50), np.arange(50)]).astype(np.float64)

    X_fc1, y_fc1, idx1 = build_causal_windows(X, 2, rids, ts, seq_len=10, task="fc", min_score_ts=15.0)
    X_mut = X.copy()
    X_mut[20, 0] = 9999.0  # mutate target step t=20 inside r1
    X_fc2, y_fc2, _ = build_causal_windows(X_mut, 2, rids, ts, seq_len=10, task="fc", min_score_ts=15.0)
    pos = int(np.flatnonzero(idx1 == 20)[0])
    # Input window predicting t=20 must NOT see X[20]
    np.testing.assert_array_equal(X_fc1[pos], X_fc2[pos])
    assert y_fc2[pos, 0] == pytest.approx(9999.0)
    assert int(np.min(ts[idx1])) == 15

    # Stagnation check: stuck flatline scores >= 2, noisy steady scores 0, run boundary resets
    df_fit = pd.DataFrame({"s0": rng.normal(2.0, 0.008, size=200)})
    fit_r = np.array(["f1"] * 200, dtype=object)
    tols = fit_stagnation_tolerances(df_fit, fit_r, ["s0"])

    vals = rng.normal(2.0, 0.008, size=20)
    vals[5:10] = 2.001  # exact flatline (4 consecutive repeats)
    df_test = pd.DataFrame({"s0": vals})
    r_test = np.array(["a"] * 10 + ["b"] * 10, dtype=object)
    sc = score_causal_stagnation(df_test, r_test, ["s0"], tols)
    assert sc[9] >= 3.0
    assert sc[10] == 0.0  # resets cleanly at run boundary
    assert float(np.max(sc[11:])) == 0.0


@pytest.mark.skipif(not RESULTS_PATH.exists(), reason="LSTM results not generated yet")
def test_checkpoints_manifest_heterogeneous_dims_and_evidence_schema():
    res = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    assert res["locked_test_touched"] is False
    assert res["frozen_checksums_verified"] == {"train": True, "val": True, "locked_test": True}

    manifest = json.loads(CKPT_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["experimental_checkpoints_count"] == 40  # 28 earlier + 12 virtual_factory
    vf_entries = [e for e in manifest["experimental_checkpoints"] if e["dataset"] == "virtual_factory_v1"]
    assert len(vf_entries) == 12

    exp_sens = {"C0": 2, "C1": 2, "C2": 4, "C3": 3, "C4": 3, "C5": 3}
    for e in vf_entries:
        p = CKPT_DIR / e["filename"]
        assert p.exists()
        assert _sha256_file(p) == e["sha256"]
        cid = e["component_id"]
        assert e["architecture"]["output_dim"] == exp_sens[cid]
        assert e["architecture"]["input_dim"] == exp_sens[cid] + 5
        assert e["target_sensors"] == list(COMPONENT_SENSOR_ALLOWLIST[cid])

        sd = torch.load(p, map_location="cpu", weights_only=True)
        if e["task"] == "ae":
            net = BottleneckLSTMAutoencoder(e["architecture"]["input_dim"], exp_sens[cid], HIDDEN_DIM, LATENT_DIM)
            net.load_state_dict(sd)
            out = net(torch.zeros((2, SEQ_LEN, e["architecture"]["input_dim"])))
            assert out.shape == (2, SEQ_LEN, exp_sens[cid])
        else:
            net = OneStepLSTMForecaster(e["architecture"]["input_dim"], exp_sens[cid], HIDDEN_DIM)
            net.load_state_dict(sd)
            out = net(torch.zeros((2, SEQ_LEN, e["architecture"]["input_dim"])))
            assert out.shape == (2, exp_sens[cid])

    # Synchronized local evidence file: 6 x 54,000 = 324,000 rows, zero ground-truth leakage
    # (`run_id` is retained solely as the run-grouping key and must be stripped before ML inputs)
    ev = pd.read_csv(EVIDENCE_OUT_PATH)
    assert len(ev) == 6 * 54000
    assert (set(ev.columns) - {"run_id"}).isdisjoint(set(FORBIDDEN_METADATA_FIELDS))
    for cid, ns in exp_sens.items():
        sub = ev[ev["component_id"] == cid]
        assert len(sub) == 54000
        for slot in range(4):
            expected_mask = 1 if slot < ns else 0
            assert (sub[f"sensor_mask_{slot}"] == expected_mask).all()
            if slot >= ns:
                assert (sub[f"fc_res_{slot}"] == 0.0).all()
