"""Regression tests for independent audit corrections (attribution_v2, guards, MLP v2 replay)."""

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

from lstm_models import set_all_seeds
from virtual_factory.corrected_correlation_eval import (
    CORRECTED_RESULTS_PATH,
    MODEL_OUT_DIR,
    assert_run_timestamp_alignment,
)
from virtual_factory.crossfit_evidence import TRAIN_EVIDENCE_PATH, VAL_EVIDENCE_PATH
from virtual_factory.dataset_builder import (
    DATA_ROOT,
    MANIFEST_OUT_PATH,
    preflight_output_destinations,
    verify_manifest_checksums,
)
from virtual_factory.incident_correlation_baselines import (
    COMP_IDS,
    PAIR_LIST,
    MatchedNonGraphMLP,
    pivot_evidence_to_snapshots,
)
from virtual_factory.temporal_attribution import (
    OVERLAY_DIR,
    OVERLAY_SUMMARY_PATH,
    compute_timestamp_pair_targets,
)


def test_timestamp_pair_targets_time_varying_recovery_overlap_glitch_and_ambiguity():
    # 5 timestamps across 6 components:
    # t=0: A affects (C0, C2); B affects (C0, C5) -> C0-C2 same, C0-C5 same, C2-C5 diff
    # t=1: A stops affecting C0, still recovers on C2; B affects (C0, C5) -> C0-C2 becomes DIFF!
    # t=2: sensor-only glitch A affects C4 only; B affects C5 only -> C4-C5 diff
    # t=3: combined-only emergent effect on C1 (neither A nor B alone affects C1!) -> C0-C1 invalid (reason=3)
    # t=4: cancellation on C3 (both A and B affect C3 alone, combined does not!) -> C0-C3 invalid (reason=4)
    aff_a = np.array([
        [1, 0, 1, 0, 0, 0],
        [0, 0, 1, 0, 0, 0],
        [0, 0, 0, 0, 1, 0],
        [1, 0, 0, 0, 0, 0],
        [1, 0, 0, 1, 0, 0],
    ], dtype=np.int64)
    aff_b = np.array([
        [1, 0, 0, 0, 0, 1],
        [1, 0, 0, 0, 0, 1],
        [0, 0, 0, 0, 0, 1],
        [0, 0, 0, 0, 0, 0],
        [0, 0, 0, 1, 0, 0],
    ], dtype=np.int64)
    aff_ab = np.array([
        [1, 0, 1, 0, 0, 1],
        [1, 0, 1, 0, 0, 1],
        [0, 0, 0, 0, 1, 1],
        [1, 1, 0, 0, 0, 0],
        [1, 0, 0, 0, 0, 0],
    ], dtype=np.int64)

    ys, yd, yv, rsn = compute_timestamp_pair_targets(aff_ab, {"A": aff_a, "B": aff_b})
    idx_02 = PAIR_LIST.index(("C0", "C2"))
    idx_05 = PAIR_LIST.index(("C0", "C5"))
    idx_25 = PAIR_LIST.index(("C2", "C5"))
    idx_45 = PAIR_LIST.index(("C4", "C5"))
    idx_01 = PAIR_LIST.index(("C0", "C1"))
    idx_03 = PAIR_LIST.index(("C0", "C3"))

    # t=0 overlapping C0
    assert ys[0, idx_02] == 1 and ys[0, idx_05] == 1 and yd[0, idx_25] == 1 and yv[0, idx_25] == 1
    # t=1 recovery transition: C0-C2 switches from SAME to DIFF
    assert ys[1, idx_02] == 0 and yd[1, idx_02] == 1 and yv[1, idx_02] == 1
    assert ys[1, idx_05] == 1 and yd[1, idx_25] == 1
    # t=2 sensor glitch vs physical fault
    assert yd[2, idx_45] == 1 and ys[2, idx_45] == 0 and yv[2, idx_45] == 1
    # t=3 ambiguous combined-only pair excluded (never ordinary negative)
    assert yv[3, idx_01] == 0 and rsn[3, idx_01] == 3 and ys[3, idx_01] == 0 and yd[3, idx_01] == 0
    # t=4 cancelled-in-combined pair excluded
    assert yv[4, idx_03] == 0 and rsn[4, idx_03] == 4 and ys[4, idx_03] == 0 and yd[4, idx_03] == 0
    assert COMP_IDS == ("C0", "C1", "C2", "C3", "C4", "C5")
    assert len(PAIR_LIST) == 15


def test_preflight_blocks_all_frozen_destinations_and_alignment_catches_perm():
    with pytest.raises(FileExistsError, match="frozen|sealed"):
        preflight_output_destinations(DATA_ROOT, MANIFEST_OUT_PATH, allow_overwrite=False)

    # Alignment guard rejects within-run timestamp permutation
    ev = pd.DataFrame({
        "run_id": ["r0", "r0"] * 6,
        "timestamp_s": [60.0, 61.0] * 6,
        "component_id": [c for c in COMP_IDS for _ in range(2)],
    })
    assert_run_timestamp_alignment(ev, np.array(["r0", "r0"]), np.array([60.0, 61.0]), "ok")
    with pytest.raises(ValueError, match="timestamp_s mismatch"):
        assert_run_timestamp_alignment(ev, np.array(["r0", "r0"]), np.array([61.0, 60.0]), "bad")


def test_seed_before_model_init_is_exact():
    set_all_seeds(42)
    m1 = MatchedNonGraphMLP(89, 64)
    set_all_seeds(42)
    m2 = MatchedNonGraphMLP(89, 64)
    for k in m1.state_dict():
        torch.testing.assert_close(m1.state_dict()[k], m2.state_dict()[k])


@pytest.mark.skipif(not OVERLAY_SUMMARY_PATH.exists(), reason="attribution_v2 overlay absent")
def test_va_005_counterexample_resolved_and_manifest_intact():
    assert verify_manifest_checksums(DATA_ROOT, MANIFEST_OUT_PATH, splits=("train", "val", "locked_test")) == {
        "train": True, "val": True, "locked_test": True
    }
    summ = json.loads(OVERLAY_SUMMARY_PATH.read_text(encoding="utf-8"))
    assert summ["locked_test_overlay_generated"] is False
    trace = summ["splits"]["val"]["va_005_trace"]["window_314_335"]
    # Post-injection window where A ended at 316s, C0 stopped responding to A, C2 still recovers from A
    post_rows = [r for r in trace if r["a_aff_c0"] == 0 and r["a_aff_c2"] == 1 and r["b_aff_c0"] == 1]
    assert len(post_rows) > 0
    for r in post_rows:
        assert r["old_c0_c2_same"] == 1
        assert r["new_c0_c2_same"] == 0
        assert r["new_c0_c2_diff"] == 1


@pytest.mark.skipif(not CORRECTED_RESULTS_PATH.exists(), reason="corrected results absent")
def test_saved_mlp_v2_artifacts_replay_exact_predictions():
    res = json.loads(CORRECTED_RESULTS_PATH.read_text(encoding="utf-8"))
    assert res["locked_test_touched"] is False
    assert res["alignment_verified"] is True

    cfg = json.loads((MODEL_OUT_DIR / "config.json").read_text(encoding="utf-8"))
    scaler = json.loads((MODEL_OUT_DIR / "scaler_params.json").read_text(encoding="utf-8"))
    saved_pred = np.load(MODEL_OUT_DIR / "val_predictions.npz", allow_pickle=False)
    va_ev = pd.read_csv(VAL_EVIDENCE_PATH)
    X_va, _, _, _, _, va_rids = pivot_evidence_to_snapshots(va_ev)

    mu = np.asarray(scaler["mean"], dtype=np.float32)[None, :]
    sd = np.asarray(scaler["std"], dtype=np.float32)[None, :]
    Xn = (X_va - mu) / sd

    net = MatchedNonGraphMLP(cfg["input_dim"], cfg["hidden_dim"])
    net.load_state_dict(torch.load(MODEL_OUT_DIR / "matched_nongraph_mlp_v2.pt", map_location="cpu", weights_only=True))
    net.eval()
    with torch.inference_mode():
        lc, lp = net(torch.tensor(Xn, dtype=torch.float32))
        pc = torch.sigmoid(lc).numpy()
        pp = torch.sigmoid(lp).numpy()

    np.testing.assert_allclose(pc, saved_pred["prob_comp"], atol=1e-5)
    np.testing.assert_allclose(pp, saved_pred["prob_pair"], atol=1e-5)
    np.testing.assert_array_equal(va_rids.astype(str), saved_pred["run_ids"])
