"""Automated tests for cross-fitting, persistence, zero-inflated norm, and incident baselines."""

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

from virtual_factory.crossfit_evidence import (
    RANGE_NORM_FLOOR,
    SUMMARY_PATH,
    TRAIN_EVIDENCE_PATH,
    VAL_EVIDENCE_PATH,
    apply_causal_persistence,
    build_balanced_five_folds,
    normalize_detector_score,
)
from virtual_factory.dataset_builder import DATA_ROOT, load_development_split
from virtual_factory.incident_correlation_baselines import (
    CORR_RESULTS_PATH,
    PAIR_LIST,
    build_pairwise_incident_targets,
    causal_recent_alert_flag,
    pivot_evidence_to_snapshots,
    predict_rule_pairs,
)
from virtual_factory.local_lstm_eval import verify_frozen_dataset_checksums
from virtual_factory.process_simulator import COMPONENT_SCHEMA, FORBIDDEN_METADATA_FIELDS


@pytest.mark.skipif(not (DATA_ROOT / "train" / "ground_truth.json").exists(), reason="generated dataset absent")
def test_five_fold_crossfit_isolation_and_balance():
    tr_gt = json.loads((DATA_ROOT / "train" / "ground_truth.json").read_text(encoding="utf-8"))
    folds = build_balanced_five_folds(tr_gt)
    assert len(folds) == 5
    by_id = {r["run_id"]: r for r in tr_gt["runs"]}
    seen_eval = set()
    for f in folds:
        ev = set(f["eval_runs"])
        fit = set(f["fit_runs"])
        es = set(f["es_runs"])
        cal = set(f["cal_runs"])
        assert len(ev) == 20 and len(fit) == 20 and len(es) == 4 and len(cal) == 4
        # Strictly zero overlap between held-out scoring fold and any development subset
        assert ev.isdisjoint(fit) and ev.isdisjoint(es) and ev.isdisjoint(cal)
        assert fit.isdisjoint(es) and fit.isdisjoint(cal) and es.isdisjoint(cal)
        assert seen_eval.isdisjoint(ev)
        seen_eval |= ev
        # 7 clean + 13 faulted per fold
        n_clean = sum(1 for r in ev if by_id[r]["scenario_id"] in ("normal_steady", "regime_transition"))
        assert n_clean == 7
        # Zero fault runs inside fit/es/cal
        for rid in fit | es | cal:
            assert by_id[rid]["scenario_id"] in ("normal_steady", "regime_transition")
    assert len(seen_eval) == 100


def test_causal_persistence_no_future_or_retroactive_alerts():
    raw = np.array([0, 1, 1, 1, 1, 0, 1, 1, 0, 1, 1, 1], dtype=np.int64)
    rids = np.array(["A"] * 9 + ["B"] * 3, dtype=object)
    per = apply_causal_persistence(raw, rids, k=3)
    # Fires ONLY at index 3 & 4 in A (never retroactively marks 1 or 2),
    # and index 11 in B (resets cleanly at run boundary).
    expected = np.array([0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 1], dtype=np.int64)
    np.testing.assert_array_equal(per, expected)

    # Future mutation check
    raw_mut = raw.copy()
    raw_mut[4] = 0
    np.testing.assert_array_equal(apply_causal_persistence(raw_mut, rids, k=3)[:4], per[:4])


def test_zero_inflated_score_normalization_prevents_blowup():
    cal_zero = np.zeros(100, dtype=np.float64)
    raw = np.array([0.0, 0.05, 0.5, 5.0])
    z, params = normalize_detector_score(raw, cal_zero, "minmax_oob")
    assert params["zero_inflated"] is True
    assert params["denom_used"] == pytest.approx(RANGE_NORM_FLOOR)
    assert z[0] == pytest.approx(0.0)
    assert z[1] == pytest.approx(1.0)
    assert z[2] == pytest.approx(10.0)
    assert z[3] == pytest.approx(20.0)  # clipped safely
    assert np.all(np.isfinite(z))

    # Neural flat-cal guard uses >= 0.01 (never 1e-6)
    zn, p_n = normalize_detector_score(np.array([0.1, 0.2]), np.full(50, 0.1), "lstm_forecaster")
    assert p_n["denom_used"] >= 0.01
    assert np.all(np.isfinite(zn))


def test_pairwise_attribution_overlapping_bus_and_no_edge_rule():
    # Build minimal synthetic 3-step run where C2 has A, C5 has B, and C0 has both A & B
    lab = pd.DataFrame({
        "run_id": ["r0", "r0", "r0"],
        "timestamp_s": [60.0, 61.0, 62.0],
        "C0_affected": [1, 1, 0], "C0_origin": [0, 0, 0],
        "C1_affected": [0, 0, 0], "C1_origin": [0, 0, 0],
        "C2_affected": [1, 1, 0], "C2_origin": [1, 1, 0],
        "C3_affected": [0, 0, 0], "C3_origin": [0, 0, 0],
        "C4_affected": [0, 0, 0], "C4_origin": [0, 0, 0],
        "C5_affected": [1, 0, 0], "C5_origin": [1, 0, 0],
    })
    gt = {
        "runs": [{
            "run_id": "r0",
            "incidents": [{"incident_id": "A"}, {"incident_id": "B"}],
            "simultaneous_attribution": {
                "components": {
                    "C0": {"incident_ids": ["A", "B"]},
                    "C1": {"incident_ids": []},
                    "C2": {"incident_ids": ["A"]},
                    "C3": {"incident_ids": []},
                    "C4": {"incident_ids": []},
                    "C5": {"incident_ids": ["B"]},
                }
            },
        }]
    }
    yc, ys, yd, _, _ = build_pairwise_incident_targets(lab, gt, min_ts=60.0)
    idx_02 = PAIR_LIST.index(("C0", "C2"))
    idx_05 = PAIR_LIST.index(("C0", "C5"))
    idx_25 = PAIR_LIST.index(("C2", "C5"))
    # t=0: C0 shares A with C2 and B with C5; C2 & C5 are independent (diff_incident=1)
    assert ys[0, idx_02] == 1 and ys[0, idx_05] == 1 and ys[0, idx_25] == 0
    assert yd[0, idx_25] == 1 and yd[0, idx_02] == 0 and yd[0, idx_05] == 0
    # Causal recent alert flag + 1-hop vs temporal coincidence
    al = np.array([[0, 0, 1, 0, 0, 1], [0, 0, 0, 0, 0, 0]], dtype=np.int64)
    rec = causal_recent_alert_flag(al, np.array(["r0", "r0"]), window=2)
    assert predict_rule_pairs(rec, use_topology=False)[1, idx_25] == 1
    assert predict_rule_pairs(rec, use_topology=True)[1, idx_25] == 0  # C2 and C5 have no 1-hop edge


@pytest.mark.skipif(not CORR_RESULTS_PATH.exists(), reason="correlation results not generated yet")
def test_saved_evidence_and_correlation_results_integrity():
    assert verify_frozen_dataset_checksums(DATA_ROOT) == {"train": True, "val": True, "locked_test": True}
    with pytest.raises(PermissionError):
        load_development_split("locked_test")

    cf = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
    cr = json.loads(CORR_RESULTS_PATH.read_text(encoding="utf-8"))
    assert cf["locked_test_touched"] is False
    assert cr["locked_test_touched"] is False
    assert len(cf["neural_crossfit_logs"]) == 15  # 5 folds x 3 neural models

    tr_ev = pd.read_csv(TRAIN_EVIDENCE_PATH)
    va_ev = pd.read_csv(VAL_EVIDENCE_PATH)
    assert list(tr_ev.columns) == list(va_ev.columns)
    assert len(tr_ev) == 324000 and len(va_ev) == 324000
    assert (set(va_ev.columns) - {"run_id"}).isdisjoint(set(FORBIDDEN_METADATA_FIELDS))
    # Snapshot pivot succeeds cleanly with zero ground-truth columns in X_snap
    X_va, _, _, _, _, _ = pivot_evidence_to_snapshots(va_ev)
    assert X_va.shape == (54000, 89)
    assert np.all(np.isfinite(X_va))
