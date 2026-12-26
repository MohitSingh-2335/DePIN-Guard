"""Five-fold run-grouped out-of-fit local evidence & persistence-filter evaluation.

Implements Milestone B3A Sections 2-6:
- Provisional heterogeneous detector mix:
    C0: minmax_oob
    C1: regime_minmax_oob
    C2: lstm_autoencoder (BottleneckLSTMAutoencoder, L=30, h=16, z=4)
    C3: minmax_oob
    C4: lstm_forecaster (OneStepLSTMForecaster, L=30, h=16)
    C5: lstm_forecaster (OneStepLSTMForecaster, L=30, h=16)
  plus causal_stagnation as a separate sensor-quality sidecar.
- 5 balanced run-grouped folds on train (each fold: 7 clean + 13 faulted = 20 runs).
- Refits ONLY the 3 neural models per fold (15 fits total; original 12 checkpoints untouched).
- Builds identical-schema synchronized evidence for `train` (OOF) and `val` (using
  original Milestone B2 checkpoints for C2/C4/C5 and B2 fit25 range detectors for C0/C1/C3).
- Compares raw vs predetermined causal k=3 consecutive-observation persistence filter.
- Never touches `locked_test`.
"""

import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import psutil
import torch

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from lstm_models import (
    BottleneckLSTMAutoencoder,
    OneStepLSTMForecaster,
    get_device,
    predict_batched_cpu,
    set_all_seeds,
    train_pytorch_model,
)
from metrics import compute_event_metrics, compute_point_metrics, extract_events
from preprocessing import TrainFittedScaler
from virtual_factory.dataset_builder import (
    COMMON_WARMUP_STEPS,
    COMPONENT_SENSOR_ALLOWLIST,
    DATA_ROOT,
    REGIME_CATEGORIES,
    build_component_feature_matrix,
    load_development_split,
)
from virtual_factory.local_lstm_eval import (
    CKPT_DIR,
    HIDDEN_DIM,
    INTERNAL_ES_RUNS,
    INTERNAL_CAL_RUNS,
    LATENT_DIM,
    SEED,
    SEQ_LEN,
    STAGNATION_CONSEC_THRESHOLD,
    build_causal_windows,
    fit_stagnation_tolerances,
    partition_clean_train_runs,
    score_causal_stagnation,
    verify_frozen_dataset_checksums,
)
from virtual_factory.process_simulator import COMPONENT_SCHEMA
from virtual_factory.run_local_baselines import _fit_minmax_bounds, _minmax_oob_score

SELECTED_DETECTORS: Dict[str, str] = {
    "C0": "minmax_oob",
    "C1": "regime_minmax_oob",
    "C2": "lstm_autoencoder",
    "C3": "minmax_oob",
    "C4": "lstm_forecaster",
    "C5": "lstm_forecaster",
}
NEURAL_SELECTED = ("C2", "C4", "C5")
RANGE_SELECTED = ("C0", "C1", "C3")

BATCH_SIZE = 64
LR = 0.001
MAX_EPOCHS = 50
PATIENCE = 7
PERSISTENCE_K = 3
ROLL_SUMMARY_W = 10
N_FOLDS = 5

# Zero-inflation and outlier-safe normalization constants (explicitly documented, NOT probabilities)
RANGE_NORM_FLOOR = 0.05
NEURAL_NORM_FLOOR = 0.01
CAL_SCORE_CLIP_LO = -2.0
CAL_SCORE_CLIP_HI = 20.0

TRAIN_EVIDENCE_PATH = DATA_ROOT / "evidence_train_oof.csv.gz"
VAL_EVIDENCE_PATH = DATA_ROOT / "evidence_val.csv.gz"
SUMMARY_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_crossfit_evidence_summary.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_balanced_five_folds(tr_gt: dict) -> List[dict]:
    """Deterministically partition 100 train runs into 5 folds (7 clean + 13 faulted each)."""
    clean_steady = sorted(r["run_id"] for r in tr_gt["runs"] if r["scenario_id"] == "normal_steady")
    clean_trans = sorted(r["run_id"] for r in tr_gt["runs"] if r["scenario_id"] == "regime_transition")
    fault_runs = sorted(r["run_id"] for r in tr_gt["runs"] if r["scenario_id"] not in ("normal_steady", "regime_transition"))
    assert len(clean_steady) == 20 and len(clean_trans) == 15 and len(fault_runs) == 65

    folds_eval: List[List[str]] = [[] for _ in range(N_FOLDS)]
    # Round-robin distributes 4 steady + 3 transition + 13 faulted runs per fold
    for i, rid in enumerate(clean_steady):
        folds_eval[i % N_FOLDS].append(rid)
    for i, rid in enumerate(clean_trans):
        folds_eval[i % N_FOLDS].append(rid)
    for i, rid in enumerate(fault_runs):
        folds_eval[i % N_FOLDS].append(rid)

    by_id = {r["run_id"]: r for r in tr_gt["runs"]}
    def _regimes_covered(rids: List[str]) -> set:
        regs = set()
        for rid in rids:
            regs.add(by_id[rid]["initial_regime"])
            for _, rn in by_id[rid]["regime_schedule"]:
                regs.add(rn)
        return regs

    folds_info = []
    for f in range(N_FOLDS):
        eval_runs = sorted(folds_eval[f])
        other_clean = sorted(
            rid for k in range(N_FOLDS) if k != f for rid in folds_eval[k]
            if by_id[rid]["scenario_id"] in ("normal_steady", "regime_transition")
        )
        assert len(eval_runs) == 20 and len(other_clean) == 28
        # Pick 4 ES and 4 cal runs with balanced steady/transition and full regime coverage
        rng = np.random.default_rng(9100 + f)
        other_st = [r for r in other_clean if by_id[r]["scenario_id"] == "normal_steady"]
        other_tr = [r for r in other_clean if by_id[r]["scenario_id"] == "regime_transition"]
        for _ in range(200):
            ps = rng.permutation(other_st).tolist()
            pt = rng.permutation(other_tr).tolist()
            es_runs = sorted(ps[:2] + pt[:2])
            cal_runs = sorted(ps[2:4] + pt[2:4])
            fit_runs = sorted(ps[4:] + pt[4:])
            if (
                _regimes_covered(es_runs) == {"idle", "nominal", "high_load"}
                and _regimes_covered(cal_runs) == {"idle", "nominal", "high_load"}
                and _regimes_covered(fit_runs) == {"idle", "nominal", "high_load"}
            ):
                break
        else:
            raise RuntimeError(f"Could not find regime-balanced internal split for fold {f}")
        folds_info.append({
            "fold_id": f,
            "eval_runs": eval_runs,
            "fit_runs": fit_runs,
            "es_runs": es_runs,
            "cal_runs": cal_runs,
        })
    return folds_info


def normalize_detector_score(
    raw_scores: np.ndarray,
    cal_scores: np.ndarray,
    detector_type: str,
) -> Tuple[np.ndarray, dict]:
    """Safe train-calibrated score normalization avoiding zero-inflated blow-ups.

    - Range detectors (`minmax_oob`, `regime_minmax_oob`): `cal_p50` and `cal_p99`
      are often both 0.0. Divide by `max(cal_p99, RANGE_NORM_FLOOR=0.05)` and clip
      to `[0, 20]` so 0.0 = inside envelope and 1.0 = >=5% span excursion.
    - Neural detectors: `(raw - cal_p50) / max(cal_p99 - cal_p50, NEURAL_NORM_FLOOR=0.01)`
      clipped to `[-2, 20]`. Not a failure probability.
    """
    raw = np.asarray(raw_scores, dtype=np.float64)
    cal = np.asarray(cal_scores, dtype=np.float64)
    p50 = float(np.quantile(cal, 0.50))
    p99 = float(np.quantile(cal, 0.99))
    zero_inflated = bool(p99 <= 1e-6)
    if detector_type in ("minmax_oob", "regime_minmax_oob"):
        denom = max(p99, RANGE_NORM_FLOOR)
        z = np.clip(raw / denom, 0.0, CAL_SCORE_CLIP_HI)
        params = {"mode": "range_floor", "cal_p50": round(p50, 6), "cal_p99": round(p99, 6), "denom_used": round(denom, 6), "zero_inflated": zero_inflated}
    else:
        denom = max(p99 - p50, NEURAL_NORM_FLOOR)
        z = np.clip((raw - p50) / denom, CAL_SCORE_CLIP_LO, CAL_SCORE_CLIP_HI)
        params = {"mode": "neural_p50_p99", "cal_p50": round(p50, 6), "cal_p99": round(p99, 6), "denom_used": round(denom, 6), "zero_inflated": zero_inflated}
    return z, params


def apply_causal_persistence(
    raw_alerts: np.ndarray,
    run_ids: np.ndarray,
    k: int = PERSISTENCE_K,
) -> np.ndarray:
    """Strictly causal k-consecutive-observation persistence filter per run_id.

    Resets at run boundaries, uses zero future steps, and fires ONLY starting at
    the k-th consecutive positive observation (never marks earlier steps retroactively).
    """
    arr = np.asarray(raw_alerts, dtype=np.int64)
    out = np.zeros_like(arr)
    starts = np.r_[0, np.flatnonzero(run_ids[1:] != run_ids[:-1]) + 1]
    ends = np.r_[starts[1:], len(arr)]
    for s, e in zip(starts, ends):
        consec = 0
        for i in range(s, e):
            if arr[i] == 1:
                consec += 1
                if consec >= k:
                    out[i] = 1
            else:
                consec = 0
    return out


def compute_causal_summaries(
    cal_scores: np.ndarray,
    raw_alerts: np.ndarray,
    run_ids: np.ndarray,
    window: int = ROLL_SUMMARY_W,
) -> Dict[str, np.ndarray]:
    """Compute strictly causal trailing summaries per run_id."""
    n = len(cal_scores)
    rmean = np.zeros(n, dtype=np.float64)
    rstd = np.zeros(n, dtype=np.float64)
    slope = np.zeros(n, dtype=np.float64)
    consec_arr = np.zeros(n, dtype=np.float64)

    starts = np.r_[0, np.flatnonzero(run_ids[1:] != run_ids[:-1]) + 1]
    ends = np.r_[starts[1:], n]
    for s, e in zip(starts, ends):
        consec = 0
        for i in range(s, e):
            lo = max(s, i - window + 1)
            seg = cal_scores[lo : i + 1]
            rmean[i] = float(np.mean(seg))
            rstd[i] = float(np.std(seg))
            dt = max(1, i - lo)
            slope[i] = float((cal_scores[i] - cal_scores[lo]) / dt)
            consec = consec + 1 if raw_alerts[i] == 1 else 0
            consec_arr[i] = float(min(consec, 20))
    return {
        "cal_score_roll_mean_10": rmean,
        "cal_score_roll_std_10": rstd,
        "cal_score_slope_10": slope,
        "raw_alert_consec_count": consec_arr,
    }


def _signed_range_excursions(X: np.ndarray, lo: np.ndarray, hi: np.ndarray, span: np.ndarray) -> np.ndarray:
    """Signed fractional excursion: negative below min, positive above max, 0 inside."""
    below = np.minimum(0.0, (X - lo) / span)
    above = np.maximum(0.0, (X - hi) / span)
    return below + above


def _eval_range_detector(
    cid: str,
    detector: str,
    tr_tel: pd.DataFrame,
    fit_mask: np.ndarray,
    cal_warm_mask: np.ndarray,
    ev_tel: pd.DataFrame,
    ev_eval_mask: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return `(cal_scores, eval_scores, eval_raw_alerts, eval_signed_excursions)`."""
    scols = list(COMPONENT_SENSOR_ALLOWLIST[cid])
    X_fit = tr_tel.loc[fit_mask, scols].to_numpy(dtype=np.float64)
    X_cal = tr_tel.loc[cal_warm_mask, scols].to_numpy(dtype=np.float64)
    X_ev = ev_tel.loc[ev_eval_mask, scols].to_numpy(dtype=np.float64)

    if detector == "minmax_oob":
        lo, hi, span = _fit_minmax_bounds(X_fit)
        cal_sc = _minmax_oob_score(X_cal, lo, hi, span)
        ev_sc = _minmax_oob_score(X_ev, lo, hi, span)
        ev_res = _signed_range_excursions(X_ev, lo, hi, span)
    elif detector == "regime_minmax_oob":
        tr_reg = tr_tel["regime_command"].astype(str).to_numpy()
        cal_reg = tr_reg[cal_warm_mask]
        ev_reg = ev_tel["regime_command"].astype(str).to_numpy()[ev_eval_mask]
        bounds = {r: _fit_minmax_bounds(tr_tel.loc[fit_mask & (tr_reg == r), scols].to_numpy(dtype=np.float64)) for r in REGIME_CATEGORIES}
        cal_sc = np.zeros(len(X_cal), dtype=np.float64)
        ev_sc = np.zeros(len(X_ev), dtype=np.float64)
        ev_res = np.zeros_like(X_ev)
        for r in REGIME_CATEGORIES:
            rlo, rhi, rspan = bounds[r]
            cm = cal_reg == r
            em = ev_reg == r
            if np.any(cm):
                cal_sc[cm] = _minmax_oob_score(X_cal[cm], rlo, rhi, rspan)
            if np.any(em):
                ev_sc[em] = _minmax_oob_score(X_ev[em], rlo, rhi, rspan)
                ev_res[em] = _signed_range_excursions(X_ev[em], rlo, rhi, rspan)
    else:
        raise ValueError(f"Unexpected range detector: {detector!r}")
    return cal_sc, ev_sc, (ev_sc > 0.0).astype(np.int64), ev_res.astype(np.float32)


def _eval_neural_detector(
    net: torch.nn.Module,
    task: str,
    X_cal_w: np.ndarray,
    y_cal_w: np.ndarray,
    X_ev_w: np.ndarray,
    y_ev_w: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    cal_pred, _ = predict_batched_cpu(net, X_cal_w, batch_size=256)
    ev_pred, _ = predict_batched_cpu(net, X_ev_w, batch_size=256)
    if task == "ae":
        cal_res = cal_pred[:, -1, :] - y_cal_w[:, -1, :]
        ev_res = ev_pred[:, -1, :] - y_ev_w[:, -1, :]
    else:
        cal_res = cal_pred - y_cal_w
        ev_res = ev_pred - y_ev_w
    cal_sc = np.mean(cal_res ** 2, axis=1).astype(np.float64)
    ev_sc = np.mean(ev_res ** 2, axis=1).astype(np.float64)
    thr_p99 = float(np.quantile(cal_sc, 0.99))
    return cal_sc, ev_sc, (ev_sc > thr_p99).astype(np.int64), ev_res.astype(np.float32)


def _pack_component_evidence_df(
    base_df: pd.DataFrame,
    cid: str,
    detector: str,
    raw_sc: np.ndarray,
    cal_sc: np.ndarray,
    raw_alert: np.ndarray,
    persist_alert: np.ndarray,
    res_mat: np.ndarray,
    stag_count: np.ndarray,
    stag_alert: np.ndarray,
    fold_id_arr: np.ndarray,
) -> pd.DataFrame:
    df = base_df.copy()
    n_sens = res_mat.shape[1]
    rids = df["run_id"].to_numpy()
    summ = compute_causal_summaries(cal_sc, raw_alert, rids, window=ROLL_SUMMARY_W)
    df["component_id"] = cid
    df["detector_id"] = detector
    df["fold_id"] = fold_id_arr.astype(np.int64)
    df["raw_score"] = np.round(raw_sc, 6)
    df["cal_score"] = np.round(cal_sc, 5)
    df["raw_alert"] = raw_alert.astype(np.int64)
    df["persist_alert"] = persist_alert.astype(np.int64)
    df["cal_score_roll_mean_10"] = np.round(summ["cal_score_roll_mean_10"], 5)
    df["cal_score_roll_std_10"] = np.round(summ["cal_score_roll_std_10"], 5)
    df["cal_score_slope_10"] = np.round(summ["cal_score_slope_10"], 5)
    df["raw_alert_consec_count"] = summ["raw_alert_consec_count"].astype(np.int64)
    df["stag_consec_count"] = stag_count.astype(np.int64)
    df["stag_alert"] = stag_alert.astype(np.int64)
    for slot in range(4):
        if slot < n_sens:
            df[f"res_{slot}"] = np.round(res_mat[:, slot], 5)
            df[f"sensor_mask_{slot}"] = 1
        else:
            df[f"res_{slot}"] = 0.0
            df[f"sensor_mask_{slot}"] = 0
    return df


def _evaluate_system_config(
    label: str,
    comp_preds: Dict[str, np.ndarray],
    comp_truth: Dict[str, np.ndarray],
    comp_origin: Dict[str, np.ndarray],
    comp_recovery: Dict[str, np.ndarray],
    comp_glitch: Dict[str, np.ndarray],
    comp_scen: np.ndarray,
    rids: np.ndarray,
    iso_ts: np.ndarray,
    n_factory_hours: float,
) -> dict:
    f1s, precs, recs, cfahs = [], [], [], []
    per_comp = {}
    any_pred = np.zeros(len(rids), dtype=np.int64)
    any_true = np.zeros(len(rids), dtype=np.int64)
    sum_fa = 0
    tot_orig_hit = tot_orig = tot_rec_hit = tot_rec = tot_gl_hit = tot_gl = 0
    short_spike_hit = short_spike_tot = 0

    for cid in COMPONENT_SCHEMA:
        yt = comp_truth[cid]
        yp = comp_preds[cid]
        any_pred |= (yp == 1).astype(np.int64)
        any_true |= (yt == 1).astype(np.int64)
        crids = np.array([f"{cid}__{r}" for r in rids], dtype=object)
        pm = compute_point_metrics(yt, yp)
        em = compute_event_metrics(yt, yp, step_seconds=1.0, unit_label="hour", run_ids=crids, timestamps=iso_ts)
        sum_fa += int(em["n_false_alert_episodes"])
        f1s.append(pm["f1"] or 0.0)
        precs.append(pm["precision"] or 0.0)
        recs.append(pm["recall"] or 0.0)
        cfahs.append(em["false_alert_episodes_per_unit"] or 0.0)
        per_comp[cid] = {
            "f1": round(float(pm["f1"] or 0.0), 5),
            "precision": round(float(pm["precision"]), 5) if pm["precision"] is not None else None,
            "recall": round(float(pm["recall"] or 0.0), 5),
            "cFA_per_h": round(float(em["false_alert_episodes_per_unit"] or 0.0), 3),
            "median_delay_s": em["median_delay_seconds"],
            "event_detection_rate": round(float(em["event_detection_rate"] or 0.0), 5),
        }
        om = comp_origin[cid] == 1
        rm = comp_recovery[cid] == 1
        gm = comp_glitch[cid] == 1
        tot_orig += int(np.sum(om))
        tot_orig_hit += int(np.sum(yp[om] == 1))
        tot_rec += int(np.sum(rm))
        tot_rec_hit += int(np.sum(yp[rm] == 1))
        tot_gl += int(np.sum(gm))
        tot_gl_hit += int(np.sum(yp[gm] == 1))
        sm = (comp_scen == "sensor_spike") & (yt == 1)
        short_spike_tot += int(np.sum(sm))
        short_spike_hit += int(np.sum(yp[sm] == 1))

    em_fac = compute_event_metrics(any_true, any_pred, step_seconds=1.0, unit_label="hour", run_ids=rids, timestamps=iso_ts)
    return {
        "config": label,
        "macro_f1": round(float(np.mean(f1s)), 5),
        "macro_precision": round(float(np.mean(precs)), 5),
        "macro_recall": round(float(np.mean(recs)), 5),
        "macro_cFA_per_h": round(float(np.mean(cfahs)), 3),
        "summed_comp_false_episodes": sum_fa,
        "summed_comp_false_episodes_per_fh": round(sum_fa / n_factory_hours, 3),
        "factory_false_episodes": int(em_fac["n_false_alert_episodes"]),
        "factory_false_episodes_per_fh": round(float(em_fac["false_alert_episodes_per_unit"]), 3),
        "factory_fp_duration_seconds": round(float(em_fac["fp_duration_seconds"]), 1),
        "factory_fp_normal_time_pct": round(float(em_fac["fp_normal_time_pct"]), 4) if em_fac["fp_normal_time_pct"] is not None else None,
        "factory_alert_occupancy_pct": round(float(np.mean(any_pred == 1) * 100.0), 4),
        "factory_events_detected": int(em_fac["detected_events"]),
        "factory_events_total": int(em_fac["n_events"]),
        "factory_median_delay_s": em_fac["median_delay_seconds"],
        "origin_active_recall": round(tot_orig_hit / max(1, tot_orig), 5),
        "recovery_alert_rate": round(tot_rec_hit / max(1, tot_rec), 5),
        "all_glitch_recall": round(tot_gl_hit / max(1, tot_gl), 5),
        "spike_affected_recall": round(short_spike_hit / max(1, short_spike_tot), 5),
        "per_component": per_comp,
    }


def _dist_summary(arr: np.ndarray, normal_mask: np.ndarray) -> dict:
    a = arr[normal_mask]
    return {
        "n_normal_rows": int(len(a)),
        "p50": round(float(np.quantile(a, 0.50)), 5),
        "p95": round(float(np.quantile(a, 0.95)), 5),
        "p99": round(float(np.quantile(a, 0.99)), 5),
        "max": round(float(np.max(a)), 5),
        "pct_gt_1": round(float(np.mean(a > 1.0) * 100.0), 3),
    }


def main() -> None:
    t0 = time.perf_counter()
    proc = psutil.Process()
    checksum_status = verify_frozen_dataset_checksums()
    dev = get_device(prefer_cuda=True)

    tr_tel, tr_lab, tr_gt = load_development_split("train")
    va_tel, va_lab, va_gt = load_development_split("val")
    tr_rids = tr_tel["run_id"].to_numpy()
    va_rids = va_tel["run_id"].to_numpy()
    tr_ts = tr_tel["timestamp_s"].to_numpy(dtype=np.float64)
    va_ts = va_tel["timestamp_s"].to_numpy(dtype=np.float64)
    va_iso = pd.to_datetime(va_tel["iso_timestamp"], utc=True).to_numpy()
    va_scen_map = {r["run_id"]: r["scenario_id"] for r in va_gt["runs"]}
    tr_scen_map = {r["run_id"]: r["scenario_id"] for r in tr_gt["runs"]}
    va_scen_arr = np.array([va_scen_map[r] for r in va_rids], dtype=object)

    tr_eval_mask = tr_ts >= float(COMMON_WARMUP_STEPS)
    va_eval_mask = va_ts >= float(COMMON_WARMUP_STEPS)
    n_tr_eval = int(np.sum(tr_eval_mask))
    n_va_eval = int(np.sum(va_eval_mask))
    assert n_tr_eval == 54000 and n_va_eval == 54000
    n_factory_hours = float(n_va_eval) / 3600.0

    # ---- Step 1: 5 balanced run-grouped folds on train ----
    folds = build_balanced_five_folds(tr_gt)
    fold_of_run = {rid: f["fold_id"] for f in folds for rid in f["eval_runs"]}
    tr_ev_mask_idx = np.flatnonzero(tr_eval_mask)
    tr_ev_fold_arr = np.array([fold_of_run[r] for r in tr_rids[tr_ev_mask_idx]], dtype=np.int64)

    # Buffers for out-of-fit train predictions (ordered identically to tr_tel[tr_eval_mask])
    tr_ev_pos = {int(idx): pos for pos, idx in enumerate(tr_ev_mask_idx)}
    oof_raw: Dict[str, np.ndarray] = {c: np.zeros(n_tr_eval, dtype=np.float64) for c in COMPONENT_SCHEMA}
    oof_cal: Dict[str, np.ndarray] = {c: np.zeros(n_tr_eval, dtype=np.float64) for c in COMPONENT_SCHEMA}
    oof_alert: Dict[str, np.ndarray] = {c: np.zeros(n_tr_eval, dtype=np.int64) for c in COMPONENT_SCHEMA}
    oof_res: Dict[str, np.ndarray] = {c: np.zeros((n_tr_eval, len(COMPONENT_SENSOR_ALLOWLIST[c])), dtype=np.float32) for c in COMPONENT_SCHEMA}
    oof_stag_cnt: Dict[str, np.ndarray] = {c: np.zeros(n_tr_eval, dtype=np.float64) for c in COMPONENT_SCHEMA}
    oof_stag_alert: Dict[str, np.ndarray] = {c: np.zeros(n_tr_eval, dtype=np.int64) for c in COMPONENT_SCHEMA}
    oof_filled: Dict[str, np.ndarray] = {c: np.zeros(n_tr_eval, dtype=bool) for c in COMPONENT_SCHEMA}

    neural_fit_logs: List[dict] = []

    print("Running 5-fold run-grouped out-of-fit evidence generation on train (15 neural fits)...")
    for f in folds:
        fid = f["fold_id"]
        fit_mask = np.isin(tr_rids, f["fit_runs"])
        es_mask = np.isin(tr_rids, f["es_runs"])
        cal_mask = np.isin(tr_rids, f["cal_runs"])
        cal_warm_mask = cal_mask & (tr_ts >= float(COMMON_WARMUP_STEPS))
        eval_mask = np.isin(tr_rids, f["eval_runs"]) & tr_eval_mask
        eval_idx_global = np.flatnonzero(eval_mask)
        local_pos = np.array([tr_ev_pos[int(i)] for i in eval_idx_global], dtype=np.int64)

        # Strict isolation assertions
        assert len(set(f["eval_runs"]) & (set(f["fit_runs"]) | set(f["es_runs"]) | set(f["cal_runs"]))) == 0
        for nm, mm in (("fit", fit_mask), ("es", es_mask), ("cal", cal_mask)):
            assert int(tr_lab.loc[mm, "is_any_fault_injected"].sum()) == 0, f"fold {fid} {nm} has fault!"
            assert int(tr_lab.loc[mm, "is_any_recovery"].sum()) == 0, f"fold {fid} {nm} has recovery!"

        for cid in COMPONENT_SCHEMA:
            det = SELECTED_DETECTORS[cid]
            scols = list(COMPONENT_SENSOR_ALLOWLIST[cid])
            n_sens = len(scols)

            # Separate sensor-quality sidecar (fitted strictly on fold's fit_runs)
            tols = fit_stagnation_tolerances(tr_tel.loc[fit_mask].reset_index(drop=True), tr_rids[fit_mask], scols)
            st_full = score_causal_stagnation(tr_tel, tr_rids, scols, tols)
            oof_stag_cnt[cid][local_pos] = st_full[eval_idx_global]
            oof_stag_alert[cid][local_pos] = (st_full[eval_idx_global] >= float(STAGNATION_CONSEC_THRESHOLD)).astype(np.int64)

            if cid in RANGE_SELECTED:
                cal_sc, ev_sc, ev_al, ev_re = _eval_range_detector(cid, det, tr_tel, fit_mask, cal_warm_mask, tr_tel, eval_mask)
            else:
                task = "ae" if det == "lstm_autoencoder" else "fc"
                X_tr_ctx_df, ctx_cols = build_component_feature_matrix(tr_tel, cid, include_context=True)
                scaler = TrainFittedScaler(ctx_cols, scaler_type="standard").fit(
                    X_tr_ctx_df, normal_mask=fit_mask, split_name="train"
                )
                Xc = scaler.transform(X_tr_ctx_df)
                X_fit_w, y_fit_w, _ = build_causal_windows(Xc[fit_mask], n_sens, tr_rids[fit_mask], tr_ts[fit_mask], seq_len=SEQ_LEN, task=task)
                X_es_w, y_es_w, _ = build_causal_windows(Xc[es_mask], n_sens, tr_rids[es_mask], tr_ts[es_mask], seq_len=SEQ_LEN, task=task)
                X_cal_w, y_cal_w, _ = build_causal_windows(Xc[cal_mask], n_sens, tr_rids[cal_mask], tr_ts[cal_mask], seq_len=SEQ_LEN, task=task, min_score_ts=float(COMMON_WARMUP_STEPS))
                eval_runs_full = np.isin(tr_rids, f["eval_runs"])
                X_ev_w, y_ev_w, ev_rel_idx = build_causal_windows(Xc[eval_runs_full], n_sens, tr_rids[eval_runs_full], tr_ts[eval_runs_full], seq_len=SEQ_LEN, task=task, min_score_ts=float(COMMON_WARMUP_STEPS))
                assert len(ev_rel_idx) == len(eval_idx_global)

                # Seed before constructing weights so future runs have full initialization reproducibility
                set_all_seeds(SEED)
                if task == "ae":
                    net = BottleneckLSTMAutoencoder(len(ctx_cols), n_sens, HIDDEN_DIM, LATENT_DIM)
                else:
                    net = OneStepLSTMForecaster(len(ctx_cols), n_sens, HIDDEN_DIM)
                tr_log = train_pytorch_model(
                    net, X_fit_w, y_fit_w, X_es_w, y_es_w,
                    batch_size=BATCH_SIZE, lr=LR, max_epochs=MAX_EPOCHS, patience=PATIENCE, seed=SEED, device=dev,
                )
                cal_sc, ev_sc, ev_al, ev_re = _eval_neural_detector(net, task, X_cal_w, y_cal_w, X_ev_w, y_ev_w)
                neural_fit_logs.append({
                    "fold_id": fid,
                    "component_id": cid,
                    "detector": det,
                    "epochs_run": tr_log["epochs_run"],
                    "best_epoch": tr_log["best_epoch"],
                    "best_val_loss": tr_log["best_val_loss"],
                    "train_seconds": tr_log["train_seconds"],
                    "stop_reason": tr_log["stop_reason"],
                    "cal_p50": round(float(np.quantile(cal_sc, 0.50)), 6),
                    "cal_p99": round(float(np.quantile(cal_sc, 0.99)), 6),
                })
                print(f"  [fold {fid} {cid} {det}] ep={tr_log['epochs_run']}(best {tr_log['best_epoch']}) val_loss={tr_log['best_val_loss']:.5f} {tr_log['train_seconds']:.1f}s")

            ev_z, _ = normalize_detector_score(ev_sc, cal_sc, det)
            oof_raw[cid][local_pos] = ev_sc
            oof_cal[cid][local_pos] = ev_z
            oof_alert[cid][local_pos] = ev_al
            oof_res[cid][local_pos] = ev_re
            oof_filled[cid][local_pos] = True

    for cid in COMPONENT_SCHEMA:
        assert bool(np.all(oof_filled[cid])), f"Missing OOF rows for {cid}"

    # ---- Step 2: Validation evidence using original B2 checkpoints & fit25 range detectors ----
    b2_fit, _, b2_cal = partition_clean_train_runs(tr_gt)
    b2_fit_mask = np.isin(tr_rids, b2_fit)
    b2_cal_mask = np.isin(tr_rids, b2_cal)
    b2_cal_warm_mask = b2_cal_mask & (tr_ts >= float(COMMON_WARMUP_STEPS))

    val_raw: Dict[str, np.ndarray] = {}
    val_cal: Dict[str, np.ndarray] = {}
    val_alert: Dict[str, np.ndarray] = {}
    val_persist: Dict[str, np.ndarray] = {}
    val_res: Dict[str, np.ndarray] = {}
    val_norm_params: Dict[str, dict] = {}
    val_stag_cnt: Dict[str, np.ndarray] = {}
    val_stag_alert: Dict[str, np.ndarray] = {}

    # Also build all-global-range & all-regime-range comparisons on val
    all_global_raw: Dict[str, np.ndarray] = {}
    all_global_per: Dict[str, np.ndarray] = {}
    all_regime_raw: Dict[str, np.ndarray] = {}
    all_regime_per: Dict[str, np.ndarray] = {}

    v_rids_ev = va_rids[va_eval_mask]
    v_iso_ev = va_iso[va_eval_mask]
    v_scen_ev = va_scen_arr[va_eval_mask]
    t_rids_ev = tr_rids[tr_eval_mask]

    tr_ev_base = tr_tel.loc[tr_eval_mask, ["run_id", "timestamp_s", "iso_timestamp", "regime_command", "demand_setpoint_lps", "ambient_temp_c"]].reset_index(drop=True)
    va_ev_base = va_tel.loc[va_eval_mask, ["run_id", "timestamp_s", "iso_timestamp", "regime_command", "demand_setpoint_lps", "ambient_temp_c"]].reset_index(drop=True)

    tr_ev_frames = []
    va_ev_frames = []

    for cid in COMPONENT_SCHEMA:
        det = SELECTED_DETECTORS[cid]
        scols = list(COMPONENT_SENSOR_ALLOWLIST[cid])
        n_sens = len(scols)

        # Comparison baselines: all-global and all-regime on matched B2 fit25
        _, _, g_al, _ = _eval_range_detector(cid, "minmax_oob", tr_tel, b2_fit_mask, b2_cal_warm_mask, va_tel, va_eval_mask)
        _, _, r_al, _ = _eval_range_detector(cid, "regime_minmax_oob", tr_tel, b2_fit_mask, b2_cal_warm_mask, va_tel, va_eval_mask)
        all_global_raw[cid] = g_al
        all_global_per[cid] = apply_causal_persistence(g_al, v_rids_ev, PERSISTENCE_K)
        all_regime_raw[cid] = r_al
        all_regime_per[cid] = apply_causal_persistence(r_al, v_rids_ev, PERSISTENCE_K)

        # Sensor-quality sidecar (fit on B2 fit25)
        tols = fit_stagnation_tolerances(tr_tel.loc[b2_fit_mask].reset_index(drop=True), tr_rids[b2_fit_mask], scols)
        st_va = score_causal_stagnation(va_tel, va_rids, scols, tols)[va_eval_mask]
        val_stag_cnt[cid] = st_va
        val_stag_alert[cid] = (st_va >= float(STAGNATION_CONSEC_THRESHOLD)).astype(np.int64)

        if cid in RANGE_SELECTED:
            cal_sc, ev_sc, ev_al, ev_re = _eval_range_detector(cid, det, tr_tel, b2_fit_mask, b2_cal_warm_mask, va_tel, va_eval_mask)
        else:
            task = "ae" if det == "lstm_autoencoder" else "fc"
            ckpt_name = f"vf_ae_{cid}_L{SEQ_LEN}_h{HIDDEN_DIM}_z{LATENT_DIM}.pth" if task == "ae" else f"vf_fc_{cid}_L{SEQ_LEN}_h{HIDDEN_DIM}.pth"
            X_tr_ctx_df, ctx_cols = build_component_feature_matrix(tr_tel, cid, include_context=True)
            X_va_ctx_df, _ = build_component_feature_matrix(va_tel, cid, include_context=True)
            scaler = TrainFittedScaler(ctx_cols, scaler_type="standard").fit(
                X_tr_ctx_df, normal_mask=b2_fit_mask, split_name="train"
            )
            Xc_tr = scaler.transform(X_tr_ctx_df)
            Xc_va = scaler.transform(X_va_ctx_df)
            X_cal_w, y_cal_w, _ = build_causal_windows(Xc_tr[b2_cal_mask], n_sens, tr_rids[b2_cal_mask], tr_ts[b2_cal_mask], seq_len=SEQ_LEN, task=task, min_score_ts=float(COMMON_WARMUP_STEPS))
            X_va_w, y_va_w, va_idx = build_causal_windows(Xc_va, n_sens, va_rids, va_ts, seq_len=SEQ_LEN, task=task, min_score_ts=float(COMMON_WARMUP_STEPS))
            assert np.array_equal(va_idx, np.flatnonzero(va_eval_mask))

            net = BottleneckLSTMAutoencoder(len(ctx_cols), n_sens, HIDDEN_DIM, LATENT_DIM) if task == "ae" else OneStepLSTMForecaster(len(ctx_cols), n_sens, HIDDEN_DIM)
            net.load_state_dict(torch.load(CKPT_DIR / ckpt_name, map_location="cpu", weights_only=True))
            cal_sc, ev_sc, ev_al, ev_re = _eval_neural_detector(net, task, X_cal_w, y_cal_w, X_va_w, y_va_w)

        ev_z, norm_p = normalize_detector_score(ev_sc, cal_sc, det)
        val_raw[cid] = ev_sc
        val_cal[cid] = ev_z
        val_alert[cid] = ev_al
        val_persist[cid] = apply_causal_persistence(ev_al, v_rids_ev, PERSISTENCE_K)
        val_res[cid] = ev_re
        val_norm_params[cid] = norm_p

        oof_per_c = apply_causal_persistence(oof_alert[cid], t_rids_ev, PERSISTENCE_K)
        tr_ev_frames.append(_pack_component_evidence_df(
            tr_ev_base, cid, det, oof_raw[cid], oof_cal[cid], oof_alert[cid], oof_per_c,
            oof_res[cid], oof_stag_cnt[cid], oof_stag_alert[cid], tr_ev_fold_arr,
        ))
        va_ev_frames.append(_pack_component_evidence_df(
            va_ev_base, cid, det, ev_sc, ev_z, ev_al, val_persist[cid],
            ev_re, st_va, val_stag_alert[cid], np.full(n_va_eval, -1, dtype=np.int64),
        ))

    tr_ev_all = pd.concat(tr_ev_frames, ignore_index=True)
    va_ev_all = pd.concat(va_ev_frames, ignore_index=True)
    assert list(tr_ev_all.columns) == list(va_ev_all.columns)
    tr_ev_all.to_csv(TRAIN_EVIDENCE_PATH, index=False, compression="gzip")
    va_ev_all.to_csv(VAL_EVIDENCE_PATH, index=False, compression="gzip")

    # ---- Step 3: Compare configs (raw vs k=3 persistence) on val ----
    comp_truth = {c: va_lab[f"{c}_affected"].to_numpy(dtype=np.int64)[va_eval_mask] for c in COMPONENT_SCHEMA}
    comp_origin = {c: va_lab[f"{c}_origin"].to_numpy(dtype=np.int64)[va_eval_mask] for c in COMPONENT_SCHEMA}
    comp_recovery = {c: va_lab[f"{c}_recovery"].to_numpy(dtype=np.int64)[va_eval_mask] for c in COMPONENT_SCHEMA}
    comp_glitch = {c: va_lab[f"{c}_glitch"].to_numpy(dtype=np.int64)[va_eval_mask] for c in COMPONENT_SCHEMA}

    comparisons = [
        _evaluate_system_config("all_global_minmax_raw", all_global_raw, comp_truth, comp_origin, comp_recovery, comp_glitch, v_scen_ev, v_rids_ev, v_iso_ev, n_factory_hours),
        _evaluate_system_config("all_global_minmax_persist3", all_global_per, comp_truth, comp_origin, comp_recovery, comp_glitch, v_scen_ev, v_rids_ev, v_iso_ev, n_factory_hours),
        _evaluate_system_config("all_regime_minmax_raw", all_regime_raw, comp_truth, comp_origin, comp_recovery, comp_glitch, v_scen_ev, v_rids_ev, v_iso_ev, n_factory_hours),
        _evaluate_system_config("all_regime_minmax_persist3", all_regime_per, comp_truth, comp_origin, comp_recovery, comp_glitch, v_scen_ev, v_rids_ev, v_iso_ev, n_factory_hours),
        _evaluate_system_config("selected_hetero_raw", val_alert, comp_truth, comp_origin, comp_recovery, comp_glitch, v_scen_ev, v_rids_ev, v_iso_ev, n_factory_hours),
        _evaluate_system_config("selected_hetero_persist3", val_persist, comp_truth, comp_origin, comp_recovery, comp_glitch, v_scen_ev, v_rids_ev, v_iso_ev, n_factory_hours),
    ]

    # Compare OOF train vs outer val clean-normal calibrated score distributions
    tr_norm_mask = np.isin(t_rids_ev, [r["run_id"] for r in tr_gt["runs"] if r["scenario_id"] in ("normal_steady", "regime_transition")])
    va_norm_mask = np.isin(v_rids_ev, [r["run_id"] for r in va_gt["runs"] if r["scenario_id"] in ("normal_steady", "regime_transition")])
    dist_compare = {
        cid: {
            "detector": SELECTED_DETECTORS[cid],
            "train_oof_normal_cal_score": _dist_summary(oof_cal[cid], tr_norm_mask),
            "val_normal_cal_score": _dist_summary(val_cal[cid], va_norm_mask),
            "val_norm_params": val_norm_params[cid],
        }
        for cid in COMPONENT_SCHEMA
    }

    # Exact B1 vs B2 glitch reconciliation record
    glitch_reconcile = {"total_all_glitch": 0, "total_affected_and_glitch": 0, "glitch_only_scenarios": 0, "simultaneous_scenarios": 0, "per_component": {}}
    for cid in COMPONENT_SCHEMA:
        ga = int(np.sum(comp_glitch[cid] == 1))
        gaff = int(np.sum((comp_glitch[cid] == 1) & (comp_truth[cid] == 1)))
        go = int(np.sum((comp_glitch[cid] == 1) & (comp_truth[cid] == 1) & np.isin(v_scen_ev, ["sensor_flatline", "sensor_spike"])))
        gs = int(np.sum((comp_glitch[cid] == 1) & (comp_truth[cid] == 1) & (v_scen_ev == "simultaneous_independent")))
        glitch_reconcile["per_component"][cid] = {"all_glitch": ga, "affected_and_glitch": gaff, "glitch_only": go, "simultaneous": gs}
        glitch_reconcile["total_all_glitch"] += ga
        glitch_reconcile["total_affected_and_glitch"] += gaff
        glitch_reconcile["glitch_only_scenarios"] += go
        glitch_reconcile["simultaneous_scenarios"] += gs

    summary = {
        "schema_version": "1.0",
        "dataset_version": "virtual_factory_v1",
        "frozen_checksums_verified": checksum_status,
        "locked_test_touched": False,
        "selected_detectors": SELECTED_DETECTORS,
        "persistence_k": PERSISTENCE_K,
        "normalization_note": "range_floor denom=max(cal_p99, 0.05) clipped [0,20]; neural_p50_p99 denom=max(cal_p99-cal_p50, 0.01) clipped [-2,20]. Not failure probabilities.",
        "glitch_reconciliation_val": glitch_reconcile,
        "folds": folds,
        "neural_crossfit_logs": neural_fit_logs,
        "oof_vs_val_normal_distributions": dist_compare,
        "system_detector_comparisons": comparisons,
        "evidence_files": {
            "train_oof": {"path": "data_external/virtual_factory_v1/evidence_train_oof.csv.gz", "rows": int(len(tr_ev_all)), "bytes": int(TRAIN_EVIDENCE_PATH.stat().st_size), "sha256": _sha256_file(TRAIN_EVIDENCE_PATH)},
            "val": {"path": "data_external/virtual_factory_v1/evidence_val.csv.gz", "rows": int(len(va_ev_all)), "bytes": int(VAL_EVIDENCE_PATH.stat().st_size), "sha256": _sha256_file(VAL_EVIDENCE_PATH)},
            "columns": list(tr_ev_all.columns),
        },
        "resources": {
            "device_used": str(dev),
            "total_runtime_seconds": round(time.perf_counter() - t0, 3),
            "peak_process_rss_mb": round(proc.memory_info().rss / (1024.0 * 1024.0), 2),
        },
    }
    SUMMARY_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("\n=== SYSTEM DETECTOR & PERSISTENCE COMPARISONS (val, 15.0 factory-hours) ===")
    for c in comparisons:
        print(
            f"  {c['config']:28s} | mF1={c['macro_f1']:.4f} mP={c['macro_precision']:.4f} mR={c['macro_recall']:.4f} "
            f"cFA/h={c['macro_cFA_per_h']:5.2f} fFA/h={c['factory_false_episodes_per_fh']:6.2f} "
            f"fFPdur={c['factory_fp_duration_seconds']:6.1f}s ({c['factory_fp_normal_time_pct']:.3f}%) "
            f"occ={c['factory_alert_occupancy_pct']:.2f}% ev={c['factory_events_detected']}/{c['factory_events_total']} "
            f"dly={c['factory_median_delay_s']}s Orig={c['origin_active_recall']:.3f} Rec={c['recovery_alert_rate']:.3f} Spike={c['spike_affected_recall']:.3f}"
        )
    print(f"Saved: {SUMMARY_PATH} | Runtime={summary['resources']['total_runtime_seconds']}s")


if __name__ == "__main__":
    main()
