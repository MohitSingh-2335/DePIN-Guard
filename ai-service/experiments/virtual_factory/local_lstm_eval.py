"""Per-component local LSTM development & matched baseline evaluation (virtual_factory_v1).

Trains strictly 12 small PyTorch models (6 components x 2 architectures:
BottleneckLSTMAutoencoder and OneStepLSTMForecaster) on the 35 clean normal
training runs split deterministically into 25 fit / 5 early-stop / 5 calibration.
Evaluates against 8 simple baselines (incl. causal sensor-stagnation check) on
identical COMMON_WARMUP_STEPS = 60 timestamps of outer `val` only.
Never touches `locked_test`.
"""

import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import psutil
import torch

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from sklearn.ensemble import IsolationForest
from lstm_models import (
    BottleneckLSTMAutoencoder,
    OneStepLSTMForecaster,
    get_device,
    predict_batched_cpu,
    set_all_seeds,
    train_pytorch_model,
)
from metrics import (
    bootstrap_paired_metric_diff_ci,
    compute_event_metrics,
    compute_point_metrics,
    count_torch_parameters,
    extract_events,
    select_threshold_fpr_budget,
)
from preprocessing import TrainFittedScaler
from virtual_factory.dataset_builder import (
    COMMON_WARMUP_STEPS,
    COMPONENT_SENSOR_ALLOWLIST,
    DATA_ROOT,
    PRIMARY_LABEL_RULE,
    REGIME_CATEGORIES,
    build_component_feature_matrix,
    load_development_split,
)
from virtual_factory.process_simulator import COMPONENT_SCHEMA
from virtual_factory.run_local_baselines import (
    ROLLING_WINDOW,
    _causal_diff_within_runs,
    _causal_rolling_mean_residual,
    _fit_minmax_bounds,
    _minmax_oob_score,
)

CKPT_DIR = EXPERIMENTS_DIR / "checkpoints"
CKPT_MANIFEST_PATH = EXPERIMENTS_DIR / "checkpoints_manifest.json"
RESULTS_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_lstm_results.json"
EVIDENCE_OUT_PATH = DATA_ROOT / "local_evidence_val.csv.gz"

# Fixed initial neural configuration (12 models total; no broad HP search)
SEQ_LEN = 30
HIDDEN_DIM = 16
LATENT_DIM = 4
BATCH_SIZE = 64
LR = 0.001
MAX_EPOCHS = 50
PATIENCE = 7
SEED = 42
STAGNATION_CONSEC_THRESHOLD = 2  # >=2 consecutive flat steps => 3 identical readings in a row

# Deterministic run-grouped split of the 35 clean normal training runs.
# Every operating regime (idle, nominal, high_load) and regime transition
# appears in fit, early_stop, and calibration with ZERO cross-run windows.
INTERNAL_ES_RUNS = ("tr_052", "tr_064", "tr_021", "tr_063", "tr_086")
INTERNAL_CAL_RUNS = ("tr_059", "tr_075", "tr_023", "tr_084", "tr_080")
ALL_CLEAN_SCENARIOS = ("normal_steady", "regime_transition")

MODEL_ORDER = (
    "always_normal",
    "minmax_oob",
    "regime_minmax_oob",
    "constant_mean_mse",
    "causal_persistence",
    "causal_rolling_mean",
    "causal_stagnation",
    "isolation_forest",
    "lstm_autoencoder",
    "lstm_forecaster",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_frozen_dataset_checksums(data_root: Path = DATA_ROOT) -> Dict[str, bool]:
    """Verify SHA-256 checksums for train, val, and sealed locked_test without reading telemetry."""
    status = {}
    for split_name in ("train", "val", "locked_test"):
        sdir = data_root / split_name
        checks = json.loads((sdir / "CHECKSUMS.json").read_text(encoding="utf-8"))
        ok = True
        for fname, meta in checks.items():
            fpath = sdir / fname
            if not fpath.exists() or _sha256_file(fpath) != meta["sha256"]:
                ok = False
                break
        status[split_name] = ok
    if not all(status.values()):
        raise RuntimeError(f"Frozen dataset checksum verification failed: {status}")
    return status


def partition_clean_train_runs(tr_gt: dict) -> Tuple[List[str], List[str], List[str]]:
    clean_ids = sorted(
        r["run_id"] for r in tr_gt["runs"] if r["scenario_id"] in ALL_CLEAN_SCENARIOS
    )
    es_runs = list(INTERNAL_ES_RUNS)
    cal_runs = list(INTERNAL_CAL_RUNS)
    for rid in es_runs + cal_runs:
        if rid not in clean_ids:
            raise ValueError(f"Internal split run {rid!r} is not in the 35 clean train runs")
    if set(es_runs) & set(cal_runs):
        raise ValueError("Overlap between early-stopping and calibration runs")
    fit_runs = [r for r in clean_ids if r not in es_runs and r not in cal_runs]
    if len(clean_ids) != 35 or len(fit_runs) != 25:
        raise ValueError(f"Expected 35 clean / 25 fit runs, got {len(clean_ids)} / {len(fit_runs)}")
    return fit_runs, es_runs, cal_runs


def build_causal_windows(
    X_scaled: np.ndarray,
    sensor_count: int,
    run_ids: np.ndarray,
    timestamps: np.ndarray,
    seq_len: int = SEQ_LEN,
    task: str = "ae",
    min_score_ts: Optional[float] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Construct causal per-run windows without crossing run boundaries.

    - `task == 'ae'`: X[i] = rows [t-seq_len+1 .. t], y[i] = sensors [t-seq_len+1 .. t]
    - `task == 'fc'`: X[i] = rows [t-seq_len .. t-1],   y[i] = sensors [t] (strictly causal)
    Returns `(X_win, y_win, scored_row_indices)` in original DataFrame row order.
    """
    if task not in ("ae", "fc"):
        raise ValueError(f"Unknown task: {task!r}")
    starts = np.r_[0, np.flatnonzero(run_ids[1:] != run_ids[:-1]) + 1]
    ends = np.r_[starts[1:], len(run_ids)]

    x_list: List[np.ndarray] = []
    y_list: List[np.ndarray] = []
    idx_list: List[int] = []

    for s, e in zip(starts, ends):
        seg_x = X_scaled[s:e]
        seg_y = seg_x[:, :sensor_count]
        seg_ts = timestamps[s:e]
        # Start index inside segment where target timestamp t can be scored
        first_i = (seq_len - 1) if task == "ae" else seq_len
        for i in range(first_i, len(seg_x)):
            if min_score_ts is not None and float(seg_ts[i]) < float(min_score_ts):
                continue
            if task == "ae":
                x_list.append(seg_x[i - seq_len + 1 : i + 1])
                y_list.append(seg_y[i - seq_len + 1 : i + 1])
            else:
                x_list.append(seg_x[i - seq_len : i])
                y_list.append(seg_y[i])
            idx_list.append(int(s + i))

    return (
        np.asarray(x_list, dtype=np.float32),
        np.asarray(y_list, dtype=np.float32),
        np.asarray(idx_list, dtype=np.int64),
    )


def fit_stagnation_tolerances(fit_df: pd.DataFrame, fit_rids: np.ndarray, cols: List[str]) -> np.ndarray:
    """Derive per-sensor minimum step-change tolerance from normal fitting runs only.

    Sets tol_j = 1e-4 * std(|diff_j|) (guarded >= 1e-9) so exact stuck flatlines
    trigger repeated-value counts while naturally stable noisy channels stay 0.
    """
    diffs = np.abs(_causal_diff_within_runs(fit_df, fit_rids, cols))
    # Skip the leading zero row of each run when measuring normal step magnitude
    valid = np.ones(len(fit_rids), dtype=bool)
    valid[0] = False
    valid[1:] = fit_rids[1:] == fit_rids[:-1]
    d_std = np.std(diffs[valid], axis=0)
    return np.maximum(1e-9, 1e-4 * d_std)


def score_causal_stagnation(
    df: pd.DataFrame,
    run_ids: np.ndarray,
    cols: List[str],
    tols: np.ndarray,
) -> np.ndarray:
    """Causal per-run count of consecutive unchanged readings (max across sensors)."""
    vals = df[cols].to_numpy(dtype=np.float64)
    n, d = vals.shape
    out = np.zeros(n, dtype=np.float64)
    starts = np.r_[0, np.flatnonzero(run_ids[1:] != run_ids[:-1]) + 1]
    ends = np.r_[starts[1:], n]
    for s, e in zip(starts, ends):
        consec = np.zeros(d, dtype=np.int64)
        for i in range(s + 1, e):
            same = np.abs(vals[i] - vals[i - 1]) <= tols
            consec = np.where(same, consec + 1, 0)
            out[i] = float(np.max(consec))
    return out


def compute_factory_level_metrics(
    comp_preds: Dict[str, np.ndarray],
    comp_truth: Dict[str, np.ndarray],
    run_ids: np.ndarray,
    iso_timestamps: np.ndarray,
    comp_false_episodes: Dict[str, int],
    n_factory_hours: float,
) -> dict:
    """Compute factory-level occupancy and episode rates (never mixing with component-hours)."""
    cids = list(comp_preds.keys())
    any_pred = np.zeros(len(run_ids), dtype=np.int64)
    any_true = np.zeros(len(run_ids), dtype=np.int64)
    for cid in cids:
        any_pred |= (comp_preds[cid] == 1).astype(np.int64)
        any_true |= (comp_truth[cid] == 1).astype(np.int64)

    em_fac = compute_event_metrics(
        any_true,
        any_pred,
        step_seconds=1.0,
        unit_label="hour",
        run_ids=run_ids,
        timestamps=iso_timestamps,
    )
    summed_comp_fa = int(sum(comp_false_episodes.values()))
    return {
        "factory_hours": round(float(n_factory_hours), 4),
        "summed_component_false_alert_episodes": summed_comp_fa,
        "summed_component_false_alert_episodes_per_factory_hour": round(summed_comp_fa / n_factory_hours, 4),
        "factory_alert_occupancy_pct": round(float(np.mean(any_pred == 1) * 100.0), 4),
        "factory_true_affected_occupancy_pct": round(float(np.mean(any_true == 1) * 100.0), 4),
        "factory_false_alert_episodes": int(em_fac["n_false_alert_episodes"]),
        "factory_false_alert_episodes_per_factory_hour": round(float(em_fac["false_alert_episodes_per_unit"]), 4),
        "factory_fp_normal_time_pct": round(float(em_fac["fp_normal_time_pct"]), 4) if em_fac["fp_normal_time_pct"] is not None else None,
        "factory_affected_run_events": int(em_fac["n_events"]),
        "factory_affected_run_events_detected": int(em_fac["detected_events"]),
    }


def _round_pm(pm: dict) -> dict:
    keep = (
        "n_total", "n_pos", "n_neg", "tp", "fp", "tn", "fn",
        "accuracy", "balanced_accuracy", "precision", "recall", "f1",
        "specificity", "fpr", "roc_auc", "average_precision",
    )
    return {k: (round(float(pm[k]), 5) if isinstance(pm.get(k), float) else pm.get(k)) for k in keep}


def _round_em(em: dict) -> dict:
    keep = (
        "n_events", "detected_events", "missed_events", "event_detection_rate",
        "median_delay_steps", "median_delay_seconds", "mean_delay_seconds",
        "n_false_alert_episodes", "false_alert_episodes_per_unit", "unit_label",
        "fp_normal_time_pct", "alert_fraction", "continuous_alarm_warning",
    )
    return {k: (round(float(em[k]), 5) if isinstance(em.get(k), float) else em.get(k)) for k in keep}


def _slice_metrics(
    yt: np.ndarray,
    yp: np.ndarray,
    yo: np.ndarray,
    yr: np.ndarray,
    yg: np.ndarray,
    scens: np.ndarray,
) -> dict:
    orig_m = yo == 1
    non_orig_m = (yt == 1) & (~orig_m)
    rec_m = yr == 1
    all_gl_m = yg == 1
    aff_gl_m = (yg == 1) & (yt == 1)

    by_scen = {}
    for sc in sorted(set(scens.tolist())):
        m = scens == sc
        np_c = int(np.sum(yt[m] == 1))
        nn_c = int(np.sum(yt[m] == 0))
        by_scen[sc] = {
            "n_steps": int(np.sum(m)),
            "n_pos": np_c,
            "n_neg": nn_c,
            "recall": round(float(np.mean(yp[m & (yt == 1)] == 1)), 5) if np_c > 0 else None,
            "fpr": round(float(np.mean(yp[m & (yt == 0)] == 1)), 5) if nn_c > 0 else None,
        }

    return {
        "origin_active_steps": int(np.sum(orig_m)),
        "origin_active_recall": round(float(np.mean(yp[orig_m] == 1)), 5) if np.any(orig_m) else None,
        "affected_non_origin_steps": int(np.sum(non_orig_m)),
        "affected_non_origin_recall": round(float(np.mean(yp[non_orig_m] == 1)), 5) if np.any(non_orig_m) else None,
        "recovery_steps": int(np.sum(rec_m)),
        "recovery_alert_rate": round(float(np.mean(yp[rec_m] == 1)), 5) if np.any(rec_m) else None,
        "affected_glitch_steps": int(np.sum(aff_gl_m)),
        "affected_glitch_recall": round(float(np.mean(yp[aff_gl_m] == 1)), 5) if np.any(aff_gl_m) else None,
        "all_injected_glitch_steps": int(np.sum(all_gl_m)),
        "all_injected_glitch_recall": round(float(np.mean(yp[all_gl_m] == 1)), 5) if np.any(all_gl_m) else None,
        "by_scenario": by_scen,
    }


def _calibrate_score(scores: np.ndarray, cal_p50: float, cal_p99: float) -> np.ndarray:
    """Simple train-calibrated score: 0.0 = cal median, 1.0 = cal p99 alarm level."""
    denom = max(float(cal_p99 - cal_p50), 1e-6)
    return (scores - float(cal_p50)) / denom


def _macro_average(per_comp: Dict[str, dict], model_name: str) -> dict:
    keys = (
        ("point_metrics", "accuracy"),
        ("point_metrics", "balanced_accuracy"),
        ("point_metrics", "precision"),
        ("point_metrics", "recall"),
        ("point_metrics", "f1"),
        ("point_metrics", "fpr"),
        ("point_metrics", "roc_auc"),
        ("point_metrics", "average_precision"),
        ("event_metrics", "event_detection_rate"),
        ("event_metrics", "false_alert_episodes_per_unit"),
        ("event_metrics", "fp_normal_time_pct"),
    )
    out = {}
    for sec, k in keys:
        vals = [per_comp[cid]["models"][model_name][sec][k] for cid in COMPONENT_SCHEMA]
        clean = [float(v) for v in vals if v is not None]
        out[k] = round(float(np.mean(clean)), 5) if clean else None
    return out


def _update_checkpoint_manifest(new_entries: List[dict]) -> None:
    manifest = json.loads(CKPT_MANIFEST_PATH.read_text(encoding="utf-8"))
    # Keep all non-virtual-factory checkpoints untouched, replace/add vf_* entries cleanly
    kept = [e for e in manifest["experimental_checkpoints"] if not e["filename"].startswith("vf_")]
    combined = kept + new_entries
    manifest["experimental_checkpoints"] = combined
    manifest["experimental_checkpoints_count"] = len(combined)
    CKPT_MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def main() -> None:
    t_all = time.perf_counter()
    proc = psutil.Process()
    checksum_status = verify_frozen_dataset_checksums()
    dev = get_device(prefer_cuda=True)

    tr_tel, tr_lab, tr_gt = load_development_split("train")
    va_tel, va_lab, va_gt = load_development_split("val")

    fit_runs, es_runs, cal_runs = partition_clean_train_runs(tr_gt)
    tr_rids = tr_tel["run_id"].to_numpy()
    va_rids = va_tel["run_id"].to_numpy()
    tr_ts = tr_tel["timestamp_s"].to_numpy(dtype=np.float64)
    va_ts = va_tel["timestamp_s"].to_numpy(dtype=np.float64)
    va_iso = pd.to_datetime(va_tel["iso_timestamp"], utc=True).to_numpy()
    va_scen_map = {r["run_id"]: r["scenario_id"] for r in va_gt["runs"]}
    va_scen_arr = np.array([va_scen_map[r] for r in va_rids], dtype=object)

    fit_mask = np.isin(tr_rids, fit_runs)
    es_mask = np.isin(tr_rids, es_runs)
    cal_mask = np.isin(tr_rids, cal_runs)
    va_eval_mask = va_ts >= float(COMMON_WARMUP_STEPS)
    cal_warm_mask = cal_mask & (tr_ts >= float(COMMON_WARMUP_STEPS))
    fit_warm_mask = fit_mask & (tr_ts >= float(ROLLING_WINDOW))

    # Strict normal-only sanity assertions across all 3 internal partitions
    for name, m in (("fit", fit_mask), ("es", es_mask), ("cal", cal_mask)):
        assert int(tr_lab.loc[m, "is_any_fault_injected"].sum()) == 0, f"{name} contains fault!"
        assert int(tr_lab.loc[m, "is_any_recovery"].sum()) == 0, f"{name} contains recovery!"
        for cid in COMPONENT_SCHEMA:
            assert int(tr_lab.loc[m, f"{cid}_affected"].sum()) == 0, f"{name} contains affected!"

    per_component: Dict[str, dict] = {}
    new_ckpt_entries: List[dict] = []
    evidence_cols: Dict[str, np.ndarray] = {}
    pooled_preds: Dict[str, List[np.ndarray]] = {m: [] for m in MODEL_ORDER}
    pooled_zcal: Dict[str, List[np.ndarray]] = {m: [] for m in MODEL_ORDER}
    pooled_y_true: List[np.ndarray] = []
    pooled_y_orig: List[np.ndarray] = []
    pooled_y_rec: List[np.ndarray] = []
    pooled_y_gl: List[np.ndarray] = []
    pooled_rids: List[np.ndarray] = []
    pooled_crids: List[np.ndarray] = []
    pooled_iso: List[np.ndarray] = []
    pooled_scen: List[np.ndarray] = []
    comp_preds_by_model: Dict[str, Dict[str, np.ndarray]] = {m: {} for m in MODEL_ORDER}
    comp_truth_map: Dict[str, np.ndarray] = {}
    comp_fa_eps: Dict[str, Dict[str, int]] = {m: {} for m in MODEL_ORDER}

    v_rids = va_rids[va_eval_mask]
    v_ts = va_ts[va_eval_mask]
    v_iso = va_iso[va_eval_mask]
    v_scen = va_scen_arr[va_eval_mask]
    n_factory_hours = float(len(v_rids)) / 3600.0  # 54,000 s / 3600 = 15.0 factory-hours

    # Keep base metadata for synchronized local evidence export (no ground truth inside!)
    ev_base = va_tel.loc[va_eval_mask, ["run_id", "timestamp_s", "iso_timestamp", "regime_command", "demand_setpoint_lps", "ambient_temp_c"]].reset_index(drop=True)
    evidence_frames: List[pd.DataFrame] = []

    for cid in COMPONENT_SCHEMA:
        sensor_cols = list(COMPONENT_SENSOR_ALLOWLIST[cid])
        n_sens = len(sensor_cols)
        X_tr_sens_df, _ = build_component_feature_matrix(tr_tel, cid, include_context=False)
        X_va_sens_df, _ = build_component_feature_matrix(va_tel, cid, include_context=False)
        X_tr_ctx_df, ctx_cols = build_component_feature_matrix(tr_tel, cid, include_context=True)
        X_va_ctx_df, _ = build_component_feature_matrix(va_tel, cid, include_context=True)

        X_tr_sens = X_tr_sens_df.to_numpy(dtype=np.float64)
        X_va_sens = X_va_sens_df.to_numpy(dtype=np.float64)
        tr_reg = tr_tel["regime_command"].astype(str).to_numpy()
        va_reg = va_tel["regime_command"].astype(str).to_numpy()

        yt = va_lab[f"{cid}_affected"].to_numpy(dtype=np.int64)[va_eval_mask]
        yo = va_lab[f"{cid}_origin"].to_numpy(dtype=np.int64)[va_eval_mask]
        yr = va_lab[f"{cid}_recovery"].to_numpy(dtype=np.int64)[va_eval_mask]
        yg = va_lab[f"{cid}_glitch"].to_numpy(dtype=np.int64)[va_eval_mask]
        v_crids = np.array([f"{cid}__{r}" for r in v_rids], dtype=object)

        comp_truth_map[cid] = yt
        pooled_y_true.append(yt)
        pooled_y_orig.append(yo)
        pooled_y_rec.append(yr)
        pooled_y_gl.append(yg)
        pooled_rids.append(v_rids)
        pooled_crids.append(v_crids)
        pooled_iso.append(v_iso)
        pooled_scen.append(v_scen)

        # ---- Simple Baselines (matched 25 fit / 5 cal population!) ----
        model_bundles: Dict[str, dict] = {}

        # 1. always_normal (constant score 0 => ROC=0.5, AP=prevalence)
        sc_an = np.zeros(len(yt), dtype=np.float64)
        model_bundles["always_normal"] = {
            "cal_scores": np.zeros(int(np.sum(cal_warm_mask)), dtype=np.float64),
            "val_scores": sc_an,
            "val_pred": np.zeros(len(yt), dtype=np.int64),
            "thr": 0.0,
            "thr_rule": "fixed_zero",
            "features": sensor_cols,
            "extra": {"constant_score_expected_roc_auc": 0.5, "constant_score_expected_ap": round(float(np.mean(yt)), 5)},
        }

        # 2. minmax_oob (fit on 25 fit_runs only)
        lo, hi, span = _fit_minmax_bounds(X_tr_sens[fit_mask])
        cal_mm = _minmax_oob_score(X_tr_sens[cal_warm_mask], lo, hi, span)
        sc_mm = _minmax_oob_score(X_va_sens[va_eval_mask], lo, hi, span)
        model_bundles["minmax_oob"] = {
            "cal_scores": cal_mm,
            "val_scores": sc_mm,
            "val_pred": (sc_mm > 0.0).astype(np.int64),
            "thr": 0.0,
            "thr_rule": "structural_oob_0",
            "features": sensor_cols,
            "extra": {},
        }

        # 3. regime_minmax_oob (fit on 25 fit_runs only)
        reg_bounds = {r: _fit_minmax_bounds(X_tr_sens[fit_mask & (tr_reg == r)]) for r in REGIME_CATEGORIES}
        cal_rmm = np.zeros(len(tr_tel), dtype=np.float64)
        sc_rmm_all = np.zeros(len(va_tel), dtype=np.float64)
        for r in REGIME_CATEGORIES:
            rlo, rhi, rspan = reg_bounds[r]
            cal_rmm[tr_reg == r] = _minmax_oob_score(X_tr_sens[tr_reg == r], rlo, rhi, rspan)
            sc_rmm_all[va_reg == r] = _minmax_oob_score(X_va_sens[va_reg == r], rlo, rhi, rspan)
        sc_rmm = sc_rmm_all[va_eval_mask]
        model_bundles["regime_minmax_oob"] = {
            "cal_scores": cal_rmm[cal_warm_mask],
            "val_scores": sc_rmm,
            "val_pred": (sc_rmm > 0.0).astype(np.int64),
            "thr": 0.0,
            "thr_rule": "structural_oob_0",
            "features": sensor_cols + ["regime_command"],
            "extra": {},
        }

        # 4. constant_mean_mse (fit on 25 fit_runs, threshold cal_p99)
        sens_scaler = TrainFittedScaler(sensor_cols, scaler_type="standard").fit(
            X_tr_sens_df, normal_mask=fit_mask, split_name="train"
        )
        Z_tr_sens = sens_scaler.transform(X_tr_sens_df).astype(np.float64)
        Z_va_sens = sens_scaler.transform(X_va_sens_df).astype(np.float64)
        cal_cm = np.mean(Z_tr_sens[cal_warm_mask] ** 2, axis=1)
        sc_cm = np.mean(Z_va_sens[va_eval_mask] ** 2, axis=1)
        thr_cm = float(np.quantile(cal_cm, 0.99))
        model_bundles["constant_mean_mse"] = {
            "cal_scores": cal_cm,
            "val_scores": sc_cm,
            "val_pred": (sc_cm > thr_cm).astype(np.int64),
            "thr": thr_cm,
            "thr_rule": "cal_normal_p99",
            "features": sensor_cols,
            "extra": {"cal_p95": round(float(np.quantile(cal_cm, 0.95)), 6)},
        }

        # 5. causal_persistence (fit std on fit_runs, threshold cal_p99)
        d_tr_all = _causal_diff_within_runs(tr_tel, tr_rids, sensor_cols)
        d_va_all = _causal_diff_within_runs(va_tel, va_rids, sensor_cols)
        d_std = np.where(np.std(d_tr_all[fit_warm_mask], axis=0) > 1e-9, np.std(d_tr_all[fit_warm_mask], axis=0), 1.0)
        cal_cp = np.mean((d_tr_all[cal_warm_mask] / d_std) ** 2, axis=1)
        sc_cp = np.mean((d_va_all[va_eval_mask] / d_std) ** 2, axis=1)
        thr_cp = float(np.quantile(cal_cp, 0.99))
        model_bundles["causal_persistence"] = {
            "cal_scores": cal_cp,
            "val_scores": sc_cp,
            "val_pred": (sc_cp > thr_cp).astype(np.int64),
            "thr": thr_cp,
            "thr_rule": "cal_normal_p99",
            "features": sensor_cols,
            "extra": {"cal_p95": round(float(np.quantile(cal_cp, 0.95)), 6)},
        }

        # 6. causal_rolling_mean (W=20s)
        rm_tr_all = _causal_rolling_mean_residual(tr_tel, tr_rids, sensor_cols, ROLLING_WINDOW)
        rm_va_all = _causal_rolling_mean_residual(va_tel, va_rids, sensor_cols, ROLLING_WINDOW)
        rm_std = np.where(np.std(rm_tr_all[fit_warm_mask], axis=0) > 1e-9, np.std(rm_tr_all[fit_warm_mask], axis=0), 1.0)
        cal_rm = np.mean((rm_tr_all[cal_warm_mask] / rm_std) ** 2, axis=1)
        sc_rm = np.mean((rm_va_all[va_eval_mask] / rm_std) ** 2, axis=1)
        thr_rm = float(np.quantile(cal_rm, 0.99))
        model_bundles["causal_rolling_mean"] = {
            "cal_scores": cal_rm,
            "val_scores": sc_rm,
            "val_pred": (sc_rm > thr_rm).astype(np.int64),
            "thr": thr_rm,
            "thr_rule": "cal_normal_p99",
            "features": sensor_cols,
            "extra": {"cal_p95": round(float(np.quantile(cal_rm, 0.95)), 6)},
        }

        # 7. causal_stagnation (repeated-value check with train-fitted tolerances)
        stag_tols = fit_stagnation_tolerances(tr_tel.loc[fit_mask].reset_index(drop=True), tr_rids[fit_mask], sensor_cols)
        cal_st = score_causal_stagnation(tr_tel, tr_rids, sensor_cols, stag_tols)[cal_warm_mask]
        sc_st = score_causal_stagnation(va_tel, va_rids, sensor_cols, stag_tols)[va_eval_mask]
        model_bundles["causal_stagnation"] = {
            "cal_scores": cal_st,
            "val_scores": sc_st,
            "val_pred": (sc_st >= float(STAGNATION_CONSEC_THRESHOLD)).astype(np.int64),
            "thr": float(STAGNATION_CONSEC_THRESHOLD),
            "thr_rule": "consec_identical_ge_2",
            "features": sensor_cols,
            "extra": {"tolerances": [float(v) for v in stag_tols], "cal_max_repeat": float(np.max(cal_st))},
        }

        # 8. isolation_forest (fit on 25 fit_runs, threshold cal_p99)
        ctx_scaler = TrainFittedScaler(ctx_cols, scaler_type="standard").fit(
            X_tr_ctx_df, normal_mask=fit_mask, split_name="train"
        )
        Xc_tr = ctx_scaler.transform(X_tr_ctx_df)
        Xc_va = ctx_scaler.transform(X_va_ctx_df)
        iso = IsolationForest(n_estimators=100, random_state=SEED, contamination="auto", n_jobs=1)
        iso.fit(Xc_tr[fit_mask])
        cal_iso = -iso.decision_function(Xc_tr[cal_warm_mask])
        sc_iso = -iso.decision_function(Xc_va[va_eval_mask])
        thr_iso = float(np.quantile(cal_iso, 0.99))
        model_bundles["isolation_forest"] = {
            "cal_scores": cal_iso,
            "val_scores": sc_iso,
            "val_pred": (sc_iso > thr_iso).astype(np.int64),
            "thr": thr_iso,
            "thr_rule": "cal_normal_p99",
            "features": ctx_cols,
            "extra": {"cal_p95": round(float(np.quantile(cal_iso, 0.95)), 6)},
        }

        # ---- 2 Local Neural Models (Bottleneck AE + 1-Step Forecaster) ----
        # Fit scaling ONLY on fit_runs; keep observable context separate from sensor targets
        nn_res_store: Dict[str, np.ndarray] = {}
        for task, mname, ckpt_name in (
            ("ae", "lstm_autoencoder", f"vf_ae_{cid}_L{SEQ_LEN}_h{HIDDEN_DIM}_z{LATENT_DIM}.pth"),
            ("fc", "lstm_forecaster", f"vf_fc_{cid}_L{SEQ_LEN}_h{HIDDEN_DIM}.pth"),
        ):
            X_fit_w, y_fit_w, _ = build_causal_windows(
                Xc_tr[fit_mask], n_sens, tr_rids[fit_mask], tr_ts[fit_mask], seq_len=SEQ_LEN, task=task
            )
            X_es_w, y_es_w, _ = build_causal_windows(
                Xc_tr[es_mask], n_sens, tr_rids[es_mask], tr_ts[es_mask], seq_len=SEQ_LEN, task=task
            )
            X_cal_w, y_cal_w, _ = build_causal_windows(
                Xc_tr[cal_mask], n_sens, tr_rids[cal_mask], tr_ts[cal_mask], seq_len=SEQ_LEN, task=task, min_score_ts=float(COMMON_WARMUP_STEPS)
            )
            X_val_w, y_val_w, val_idx = build_causal_windows(
                Xc_va, n_sens, va_rids, va_ts, seq_len=SEQ_LEN, task=task, min_score_ts=float(COMMON_WARMUP_STEPS)
            )
            assert np.array_equal(val_idx, np.flatnonzero(va_eval_mask)), f"Misaligned scoring timestamps for {cid} {task}"

            # Seed before constructing weights so future runs have full initialization reproducibility
            set_all_seeds(SEED)
            if task == "ae":
                net = BottleneckLSTMAutoencoder(
                    input_dim=len(ctx_cols), output_dim=n_sens, hidden_dim=HIDDEN_DIM, latent_dim=LATENT_DIM
                )
            else:
                net = OneStepLSTMForecaster(
                    input_dim=len(ctx_cols), output_dim=n_sens, hidden_dim=HIDDEN_DIM
                )
            param_info = count_torch_parameters(net)
            ckpt_path = str(CKPT_DIR / ckpt_name)
            train_info = train_pytorch_model(
                net,
                X_fit_w,
                y_fit_w,
                X_es_w,
                y_es_w,
                batch_size=BATCH_SIZE,
                lr=LR,
                max_epochs=MAX_EPOCHS,
                patience=PATIENCE,
                seed=SEED,
                device=dev,
                checkpoint_path=ckpt_path,
            )

            cal_pred_raw, _ = predict_batched_cpu(net, X_cal_w, batch_size=256)
            val_pred_raw, infer_s = predict_batched_cpu(net, X_val_w, batch_size=256)

            if task == "ae":
                cal_res = cal_pred_raw[:, -1, :] - y_cal_w[:, -1, :]
                val_res = val_pred_raw[:, -1, :] - y_val_w[:, -1, :]
            else:
                cal_res = cal_pred_raw - y_cal_w
                val_res = val_pred_raw - y_val_w

            cal_sc = np.mean(cal_res ** 2, axis=1).astype(np.float64)
            val_sc = np.mean(val_res ** 2, axis=1).astype(np.float64)
            thr_p95 = float(np.quantile(cal_sc, 0.95))
            thr_p99 = float(np.quantile(cal_sc, 0.99))
            nn_res_store[mname] = val_res.astype(np.float32)

            model_bundles[mname] = {
                "cal_scores": cal_sc,
                "val_scores": val_sc,
                "val_pred": (val_sc > thr_p99).astype(np.int64),
                "thr": thr_p99,
                "thr_rule": "cal_normal_p99",
                "features": ctx_cols,
                "extra": {
                    "cal_p95": round(thr_p95, 6),
                    "target_sensors": sensor_cols,
                    "tensor_shapes": {
                        "X_fit": list(X_fit_w.shape),
                        "y_fit": list(y_fit_w.shape),
                        "X_es": list(X_es_w.shape),
                        "X_cal": list(X_cal_w.shape),
                        "X_val": list(X_val_w.shape),
                    },
                    "params": param_info,
                    "training": train_info,
                    "cpu_infer_seconds_54k": round(infer_s, 4),
                    "cpu_infer_ms_per_sample": round((infer_s / len(X_val_w)) * 1000.0, 5),
                },
            }

            new_ckpt_entries.append({
                "filename": ckpt_name,
                "dataset": "virtual_factory_v1",
                "component_id": cid,
                "task": task,
                "window_length": SEQ_LEN,
                "seed": SEED,
                "preprocessing": "fit25_standard_sensors_plus_context_targets_sensors_only",
                "architecture": {
                    "input_dim": len(ctx_cols),
                    "hidden_dim": HIDDEN_DIM,
                    "latent_dim": LATENT_DIM if task == "ae" else None,
                    "output_dim": n_sens,
                    **param_info,
                },
                "features": ctx_cols,
                "target_sensors": sensor_cols,
                "best_epoch": train_info["best_epoch"],
                "best_val_loss": train_info["best_val_loss"],
                "cal_p95_thr": thr_p95,
                "cal_p99_thr": thr_p99,
                "reproduction_script": "ai-service/experiments/virtual_factory/local_lstm_eval.py",
                "results_file": "ai-service/experiments/results/virtual_factory_lstm_results.json",
                "bytes": int(Path(ckpt_path).stat().st_size),
                "sha256": _sha256_file(Path(ckpt_path)),
            })
            print(
                f"  [{cid} {mname}] params={param_info['trainable_params']} "
                f"ep={train_info['epochs_run']}(best {train_info['best_epoch']}) "
                f"val_loss={train_info['best_val_loss']:.5f} {train_info['train_seconds']:.1f}s"
            )

        # ---- Build per-component evaluation summary & local evidence table ----
        comp_out = {
            "component_id": cid,
            "component_name": COMPONENT_SCHEMA[cid]["name"],
            "sensor_count": n_sens,
            "sensors": sensor_cols,
            "context_features": ctx_cols[n_sens:],
            "scaler_config": ctx_scaler.get_config(),
            "val_scored_rows": int(len(yt)),
            "val_positive_affected_rows": int(np.sum(yt == 1)),
            "val_origin_active_rows": int(np.sum(yo == 1)),
            "val_recovery_rows": int(np.sum(yr == 1)),
            "val_all_glitch_rows": int(np.sum(yg == 1)),
            "coverage_ratio": round(float(len(yt)) / float(len(va_tel)), 4),
            "models": {},
        }

        for mname in MODEL_ORDER:
            b = model_bundles[mname]
            sc = b["val_scores"]
            yp = b["val_pred"]
            cal_sc = b["cal_scores"]
            cal_p50 = float(np.quantile(cal_sc, 0.50))
            cal_p99 = float(np.quantile(cal_sc, 0.99))
            z_cal = _calibrate_score(sc, cal_p50, cal_p99)

            pooled_preds[mname].append(yp)
            pooled_zcal[mname].append(z_cal)
            comp_preds_by_model[mname][cid] = yp

            pm = compute_point_metrics(yt, yp, y_score=sc)
            em = compute_event_metrics(yt, yp, step_seconds=1.0, unit_label="hour", run_ids=v_crids, timestamps=v_iso)
            comp_fa_eps[mname][cid] = int(em["n_false_alert_episodes"])
            sl = _slice_metrics(yt, yp, yo, yr, yg, v_scen)

            # Secondary p95 threshold metrics (for neural + continuous cal models)
            p95_metrics = None
            if "cal_p95" in b["extra"]:
                thr95 = float(b["extra"]["cal_p95"])
                yp95 = (sc > thr95).astype(np.int64)
                p95_metrics = {
                    "threshold": round(thr95, 6),
                    "point_metrics": _round_pm(compute_point_metrics(yt, yp95)),
                    "event_metrics": _round_em(compute_event_metrics(yt, yp95, step_seconds=1.0, unit_label="hour", run_ids=v_crids, timestamps=v_iso)),
                }

            fpr_ops = {}
            if mname != "always_normal":
                for budget in (0.01, 0.05):
                    op = select_threshold_fpr_budget(yt, sc, max_fpr=budget)
                    if op.get("status") == "ok":
                        fpr_ops[f"fpr_{int(budget*100)}pct"] = {
                            "status": "ok",
                            "threshold": round(float(op["threshold"]), 6),
                            "point_metrics": _round_pm(op["point_metrics"]),
                        }
                    else:
                        fpr_ops[f"fpr_{int(budget*100)}pct"] = {"status": op.get("status"), "reason": op.get("reason")}

            comp_out["models"][mname] = {
                "features": b["features"],
                "threshold_rule": b["thr_rule"],
                "threshold_value": round(float(b["thr"]), 6),
                "cal_score_norm": {"cal_p50": round(cal_p50, 6), "cal_p99": round(cal_p99, 6), "formula": "(raw - cal_p50) / max(cal_p99 - cal_p50, 1e-6)"},
                "point_metrics": _round_pm(pm),
                "event_metrics": _round_em(em),
                "cal_p95_operating_point": p95_metrics,
                "fpr_budget_operating_points": fpr_ops,
                "slices": sl,
                "extra": b["extra"],
            }

        per_component[cid] = comp_out

        # Export synchronized local anomaly evidence (NO ground truth inside!)
        fc_b = model_bundles["lstm_forecaster"]
        ae_b = model_bundles["lstm_autoencoder"]
        fc_z = _calibrate_score(fc_b["val_scores"], float(np.quantile(fc_b["cal_scores"], 0.50)), float(np.quantile(fc_b["cal_scores"], 0.99)))
        ae_z = _calibrate_score(ae_b["val_scores"], float(np.quantile(ae_b["cal_scores"], 0.50)), float(np.quantile(ae_b["cal_scores"], 0.99)))
        ev_c = ev_base.copy()
        ev_c["component_id"] = cid
        ev_c["fc_raw_score"] = np.round(fc_b["val_scores"], 6)
        ev_c["fc_cal_score"] = np.round(fc_z, 5)
        ev_c["fc_alert"] = fc_b["val_pred"].astype(np.int64)
        ev_c["ae_raw_score"] = np.round(ae_b["val_scores"], 6)
        ev_c["ae_cal_score"] = np.round(ae_z, 5)
        ev_c["ae_alert"] = ae_b["val_pred"].astype(np.int64)
        ev_c["stag_alert"] = model_bundles["causal_stagnation"]["val_pred"].astype(np.int64)
        ev_c["regime_oob_alert"] = model_bundles["regime_minmax_oob"]["val_pred"].astype(np.int64)
        # Padded signed residuals (max 4 sensors across C0..C5) + availability mask
        fc_res = nn_res_store["lstm_forecaster"]
        for slot in range(4):
            if slot < n_sens:
                ev_c[f"fc_res_{slot}"] = np.round(fc_res[:, slot], 5)
                ev_c[f"sensor_mask_{slot}"] = 1
            else:
                ev_c[f"fc_res_{slot}"] = 0.0
                ev_c[f"sensor_mask_{slot}"] = 0
        evidence_frames.append(ev_c)

    # Save synchronized local evidence outside Git (zero ground-truth columns)
    ev_all = pd.concat(evidence_frames, ignore_index=True)
    ev_all.to_csv(EVIDENCE_OUT_PATH, index=False, compression="gzip")

    # ---- Macro, Pooled (binary + calibrated scores), and Factory-Level summaries ----
    py_t = np.concatenate(pooled_y_true)
    py_o = np.concatenate(pooled_y_orig)
    py_r = np.concatenate(pooled_y_rec)
    py_g = np.concatenate(pooled_y_gl)
    p_rids = np.concatenate(pooled_rids)
    p_crids = np.concatenate(pooled_crids)
    p_iso = np.concatenate(pooled_iso)
    p_sc = np.concatenate(pooled_scen)

    macro_summary: Dict[str, dict] = {}
    pooled_summary: Dict[str, dict] = {}
    factory_summary: Dict[str, dict] = {}
    for mname in MODEL_ORDER:
        macro_summary[mname] = _macro_average(per_component, mname)
        yp = np.concatenate(pooled_preds[mname])
        zc = np.concatenate(pooled_zcal[mname])
        # Pooled ROC/AP strictly on train-calibrated z_cal (not mismatched raw scales!)
        pm = compute_point_metrics(py_t, yp, y_score=zc)
        em = compute_event_metrics(py_t, yp, step_seconds=1.0, unit_label="hour", run_ids=p_crids, timestamps=p_iso)
        sl = _slice_metrics(py_t, yp, py_o, py_r, py_g, p_sc)
        pooled_summary[mname] = {
            "score_basis": "train_calibrated_zcal",
            "point_metrics": _round_pm(pm),
            "event_metrics": _round_em(em),
            "slices": sl,
        }
        factory_summary[mname] = compute_factory_level_metrics(
            comp_preds_by_model[mname],
            comp_truth_map,
            v_rids,
            v_iso,
            comp_fa_eps[mname],
            n_factory_hours,
        )

    # Paired run-level bootstrap 95% CIs across 100 independent validation runs
    bootstrap = {
        "lstm_fc_vs_regime_minmax_oob_f1": bootstrap_paired_metric_diff_ci(
            py_t, np.concatenate(pooled_preds["lstm_forecaster"]), np.concatenate(pooled_preds["regime_minmax_oob"]),
            block_ids=p_rids, metric="f1", n_boot=1000, seed=SEED,
        ),
        "lstm_ae_vs_regime_minmax_oob_f1": bootstrap_paired_metric_diff_ci(
            py_t, np.concatenate(pooled_preds["lstm_autoencoder"]), np.concatenate(pooled_preds["regime_minmax_oob"]),
            block_ids=p_rids, metric="f1", n_boot=1000, seed=SEED,
        ),
        "lstm_fc_vs_lstm_ae_f1": bootstrap_paired_metric_diff_ci(
            py_t, np.concatenate(pooled_preds["lstm_forecaster"]), np.concatenate(pooled_preds["lstm_autoencoder"]),
            block_ids=p_rids, metric="f1", n_boot=1000, seed=SEED,
        ),
        "lstm_fc_vs_isolation_forest_f1": bootstrap_paired_metric_diff_ci(
            py_t, np.concatenate(pooled_preds["lstm_forecaster"]), np.concatenate(pooled_preds["isolation_forest"]),
            block_ids=p_rids, metric="f1", n_boot=1000, seed=SEED,
        ),
    }

    _update_checkpoint_manifest(new_ckpt_entries)

    total_runtime_s = round(time.perf_counter() - t_all, 3)
    rss_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)

    results = {
        "schema_version": "1.0",
        "dataset_version": "virtual_factory_v1",
        "frozen_checksums_verified": checksum_status,
        "split_evaluated": "val",
        "locked_test_touched": False,
        "device_used": str(dev),
        "primary_label_rule": PRIMARY_LABEL_RULE,
        "common_warmup_steps": COMMON_WARMUP_STEPS,
        "hyperparameters": {
            "seq_len": SEQ_LEN,
            "hidden_dim": HIDDEN_DIM,
            "latent_dim_ae": LATENT_DIM,
            "batch_size": BATCH_SIZE,
            "lr": LR,
            "max_epochs": MAX_EPOCHS,
            "patience": PATIENCE,
            "seed": SEED,
        },
        "internal_clean_train_split": {
            "fit_runs": fit_runs,
            "early_stop_runs": es_runs,
            "calibration_runs": cal_runs,
        },
        "future_gnn_local_score_strategy": (
            "Reserve 5-fold run-grouped cross-fitting across the 35 clean training runs "
            "(plus out-of-fit evaluation on the 65 faulted training runs) so future GNN "
            "training receives realistic out-of-sample local residuals instead of optimistic "
            "in-sample errors."
        ),
        "evidence_file": {
            "path_relative": "data_external/virtual_factory_v1/local_evidence_val.csv.gz",
            "rows": int(len(ev_all)),
            "bytes": int(EVIDENCE_OUT_PATH.stat().st_size),
            "sha256": _sha256_file(EVIDENCE_OUT_PATH),
            "columns": list(ev_all.columns),
        },
        "resources": {
            "total_runtime_seconds": total_runtime_s,
            "peak_process_rss_mb": rss_mb,
        },
        "macro_averaged_results": macro_summary,
        "pooled_calibrated_results": pooled_summary,
        "factory_level_results": factory_summary,
        "paired_run_bootstrap_95ci": bootstrap,
        "per_component_results": per_component,
    }
    RESULTS_PATH.write_text(json.dumps(results, indent=2), encoding="utf-8")

    print("\n=== MACRO-AVERAGED & FACTORY-LEVEL VALIDATION SUMMARY (val, 15.0 factory-hours) ===")
    for mname in MODEL_ORDER:
        ma = macro_summary[mname]
        fa = factory_summary[mname]
        sl = pooled_summary[mname]["slices"]
        print(
            f"{mname:20s} | mF1={ma['f1']} mBal={ma['balanced_accuracy']} mROC={ma['roc_auc']} "
            f"mAP={ma['average_precision']} cFA/h={ma['false_alert_episodes_per_unit']:.2f} "
            f"fFA/h={fa['factory_false_alert_episodes_per_factory_hour']:.2f} "
            f"occ={fa['factory_alert_occupancy_pct']:.2f}% "
            f"OrigR={sl['origin_active_recall']} RecR={sl['recovery_alert_rate']} "
            f"GlAff={sl['affected_glitch_recall']} GlAll={sl['all_injected_glitch_recall']}"
        )
    print(f"\nDevice={dev} Runtime={total_runtime_s}s RSS={rss_mb}MB Saved={RESULTS_PATH}")


if __name__ == "__main__":
    main()
