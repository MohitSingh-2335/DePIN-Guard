"""Run revised baselines, bottleneck LSTM Autoencoder, and 1-step LSTM Forecaster.

Evaluates strictly on train/val partitions (diagnostic_test and SKAB locked_test
are NEVER loaded for scoring or threshold selection). Preserves Phase 2B
results/baseline_results.json untouched and writes:
  - ai-service/experiments/results/revised_baseline_results.json
  - ai-service/experiments/results/lstm_results.json
"""

import copy
import json
import os
import sys
import time
import warnings
from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import Ridge
from sklearn.metrics import log_loss
from sklearn.neural_network import MLPClassifier

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

from baselines import (
    build_causal_tabular_frame,
    concat_run_frames,
    select_val_threshold_max_f1,
)
from config import (
    RANDOM_SEED,
    SENSOR_CSV_PATH,
    SENSOR_EXPECTED_INTERVAL_SECONDS,
    SENSOR_FEATURES,
    SKAB_DIR,
    SKAB_EXPECTED_INTERVAL_SECONDS,
    SKAB_FEATURES,
    SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS,
)
from datasets import encode_machine_state, load_sensor_dataset, load_skab_dataset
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
    compute_slice_metrics,
    count_torch_parameters,
    extract_events,
    select_threshold_fpr_budget,
)
from preprocessing import TrainFittedScaler, find_contiguous_segments
from splits import SKAB_FIXED_RUN_SPLIT, get_sensor_chronological_splits, validate_skab_split_partition

RESULTS_DIR = os.path.join(THIS_DIR, "results")
CKPT_DIR = os.path.join(THIS_DIR, "checkpoints")

# 60 history steps + 1 target step so AE (L=30,60), Forecaster (L=30,60),
# and all revised baselines share EXACTLY the same scoring timestamps.
COMMON_WARMUP_ALIGNED = 61
SKAB_ES_TRAIN_RUNS = [
    "anomaly-free/anomaly-free.csv",
    "valve1/0.csv", "valve1/1.csv", "valve1/2.csv", "valve1/3.csv", "valve1/4.csv", "valve1/5.csv",
    "other/1.csv", "other/5.csv", "other/6.csv",
]
SKAB_ES_VAL_RUNS = ["valve1/6.csv", "valve1/7.csv", "valve2/0.csv", "other/10.csv"]


def _build_sequence_samples(
    X_in: np.ndarray,
    X_target: np.ndarray,
    timestamps: pd.Series,
    expected_interval_seconds: float,
    window_length: int,
    task: str,  # "ae" or "forecast"
    y_point: np.ndarray,
    normal_only: bool = False,
    common_warmup: int = COMMON_WARMUP_ALIGNED,
    max_interval_seconds: Optional[float] = None,
    run_id: str = "run_0",
    regimes: Optional[np.ndarray] = None,
    fault_types: Optional[Sequence[str]] = None,
    per_sensor_labels: Optional[pd.DataFrame] = None,
    feature_cols: Optional[Sequence[str]] = None,
) -> dict:
    """Build gap-free causal windows for AE reconstruction or 1-step forecasting.

    - task == "ae": input = X_in[t-L+1 : t+1], target = X_target[t-L+1 : t+1], scored at t.
    - task == "forecast": input = X_in[t-L : t] (STRICTLY excludes t!), target = X_target[t], scored at t.
    """
    ts = pd.Series(pd.to_datetime(timestamps)).reset_index(drop=True)
    segs = find_contiguous_segments(ts, expected_interval_seconds, max_interval_seconds=max_interval_seconds)

    xs, ys, yt_list, ts_list, rid_list, sid_list, pos_list, dt_list = [], [], [], [], [], [], [], []
    reg_list, ft_list, abs_idx_list, warm_list = [], [], [], []

    for seg_id, (s, e) in enumerate(segs):
        seg_len = e - s
        min_pos = window_length - 1 if task == "ae" else window_length
        if seg_len <= min_pos:
            continue
        seg_ts = ts.iloc[s:e].reset_index(drop=True)
        seg_dt = seg_ts.diff().dt.total_seconds().to_numpy(dtype=np.float64)

        for local_t in range(min_pos, seg_len):
            abs_t = s + local_t
            if task == "ae":
                i0, i1 = abs_t - window_length + 1, abs_t + 1
                if normal_only and np.any(y_point[i0:i1] != 0):
                    continue
                xs.append(X_in[i0:i1])
                ys.append(X_target[i0:i1])
            else:
                i0, i1 = abs_t - window_length, abs_t
                if normal_only and (np.any(y_point[i0:i1] != 0) or y_point[abs_t] != 0):
                    continue
                xs.append(X_in[i0:i1])
                ys.append(X_target[abs_t])

            yt_list.append(int(y_point[abs_t]))
            ts_list.append(seg_ts.iloc[local_t])
            rid_list.append(run_id)
            sid_list.append(seg_id)
            pos_list.append(local_t)
            dt_list.append(float(seg_dt[local_t]) if local_t > 0 else float(expected_interval_seconds))
            abs_idx_list.append(abs_t)
            warm_list.append(local_t >= (common_warmup - 1))
            if regimes is not None:
                reg_list.append(regimes[abs_t])
            if fault_types is not None:
                ft_list.append(str(fault_types[abs_t]))

    n_in = X_in.shape[1]
    n_out = X_target.shape[1]
    if xs:
        X_arr = np.asarray(xs, dtype=np.float32)
        y_arr = np.asarray(ys, dtype=np.float32)
    else:
        X_arr = np.empty((0, window_length, n_in), dtype=np.float32)
        y_arr = np.empty((0, window_length, n_out), dtype=np.float32) if task == "ae" else np.empty((0, n_out), dtype=np.float32)

    abs_idx_arr = np.asarray(abs_idx_list, dtype=np.int64)
    ps_dict = None
    if per_sensor_labels is not None and feature_cols is not None:
        ps_dict = {c: per_sensor_labels[c].to_numpy(dtype=np.int64)[abs_idx_arr] for c in feature_cols}

    return {
        "X": X_arr,
        "target": y_arr,
        "y": np.asarray(yt_list, dtype=np.int64),
        "timestamps": np.asarray(ts_list),
        "run_ids": np.asarray(rid_list, dtype=object),
        "segment_ids": np.asarray(sid_list, dtype=np.int64),
        "segment_positions": np.asarray(pos_list, dtype=np.int64),
        "step_dt": np.asarray(dt_list, dtype=np.float64),
        "warmup_mask": np.asarray(warm_list, dtype=bool),
        "regimes": np.asarray(reg_list) if regimes is not None else None,
        "fault_types": np.asarray(ft_list, dtype=object) if fault_types is not None else None,
        "per_sensor_labels": ps_dict,
        "n_input_rows": len(X_in),
    }


def _concat_seq_dicts(dicts: List[dict], filter_warmup: bool = False) -> dict:
    parts = []
    for d in dicts:
        if len(d["y"]) == 0:
            continue
        if filter_warmup:
            m = d["warmup_mask"]
            if not np.any(m):
                continue
            p = {
                "X": d["X"][m],
                "target": d["target"][m],
                "y": d["y"][m],
                "timestamps": d["timestamps"][m],
                "run_ids": d["run_ids"][m],
                "segment_ids": d["segment_ids"][m],
                "segment_positions": d["segment_positions"][m],
                "step_dt": d["step_dt"][m],
                "warmup_mask": np.ones(int(np.sum(m)), dtype=bool),
                "regimes": d["regimes"][m] if d["regimes"] is not None else None,
                "fault_types": d["fault_types"][m] if d["fault_types"] is not None else None,
                "per_sensor_labels": {c: v[m] for c, v in d["per_sensor_labels"].items()} if d["per_sensor_labels"] is not None else None,
                "n_input_rows": d["n_input_rows"],
            }
            parts.append(p)
        else:
            parts.append(d)

    out = {
        "X": np.concatenate([p["X"] for p in parts], axis=0),
        "target": np.concatenate([p["target"] for p in parts], axis=0),
        "y": np.concatenate([p["y"] for p in parts], axis=0),
        "timestamps": np.concatenate([p["timestamps"] for p in parts], axis=0),
        "run_ids": np.concatenate([p["run_ids"] for p in parts], axis=0),
        "segment_ids": np.concatenate([p["segment_ids"] for p in parts], axis=0),
        "segment_positions": np.concatenate([p["segment_positions"] for p in parts], axis=0),
        "step_dt": np.concatenate([p["step_dt"] for p in parts], axis=0),
        "warmup_mask": np.concatenate([p["warmup_mask"] for p in parts], axis=0),
        "regimes": np.concatenate([p["regimes"] for p in parts], axis=0) if parts[0]["regimes"] is not None else None,
        "fault_types": np.concatenate([p["fault_types"] for p in parts], axis=0) if parts[0]["fault_types"] is not None else None,
        "per_sensor_labels": None,
        "n_input_rows": sum(d["n_input_rows"] for d in dicts),
    }
    if parts[0]["per_sensor_labels"] is not None:
        cols = list(parts[0]["per_sensor_labels"].keys())
        out["per_sensor_labels"] = {c: np.concatenate([p["per_sensor_labels"][c] for p in parts], axis=0) for c in cols}
    return out


def _count_warmup_event_impact(
    full_runs: List[Tuple[str, pd.Series, np.ndarray]],
    expected_interval_seconds: float,
    max_interval_seconds: Optional[float],
    common_warmup: int,
) -> dict:
    """Count anomaly events completely excluded or partially truncated by warm-up."""
    total_ev = 0
    excluded = 0
    truncated = 0
    for _, ts, y in full_runs:
        for s, e in find_contiguous_segments(ts, expected_interval_seconds, max_interval_seconds=max_interval_seconds):
            cut = s + common_warmup - 1
            for es, ee in extract_events(y[s:e]):
                abs_es, abs_ee = s + es, s + ee
                total_ev += 1
                if abs_ee <= cut:
                    excluded += 1
                elif abs_es < cut < abs_ee:
                    truncated += 1
    return {
        "full_split_events": total_ev,
        "events_excluded_by_warmup": excluded,
        "events_truncated_by_warmup": truncated,
        "events_intact_after_warmup": total_ev - excluded - truncated,
    }


def _evaluate_operating_points(
    scores: np.ndarray,
    val_meta: dict,
    step_seconds: float,
    unit_label: str,
    train_norm_scores: Optional[np.ndarray] = None,
    fixed_thresholds: Optional[Dict[str, float]] = None,
    forced_preds: Optional[np.ndarray] = None,
) -> dict:
    """Evaluate one score vector under fixed, train-percentile, FPR-budget, and val-max-F1 rules."""
    yv = val_meta["y"]
    rids = val_meta["run_ids"]
    sids = val_meta["segment_ids"]
    ts = val_meta["timestamps"]
    ops: Dict[str, dict] = {}

    def _pack(thr: float, yp: np.ndarray, status: str = "ok", note: str = "") -> dict:
        pm = compute_point_metrics(yv, yp, y_score=scores)
        em = compute_event_metrics(yv, yp, step_seconds=step_seconds, unit_label=unit_label, run_ids=rids, segment_ids=sids, timestamps=ts)
        return {"status": status, "threshold": float(thr), "note": note, "point": pm, "event": em}

    if forced_preds is not None:
        ops["fixed"] = _pack(0.0, np.asarray(forced_preds, dtype=np.int64))
        return ops

    if fixed_thresholds:
        for label, thr in fixed_thresholds.items():
            ops[label] = _pack(thr, (scores > thr).astype(np.int64))

    if train_norm_scores is not None and len(train_norm_scores) > 0:
        for pct in (95, 99):
            thr = float(np.percentile(train_norm_scores, pct))
            ops[f"train_p{pct}"] = _pack(thr, (scores > thr).astype(np.int64))

    for budget, name in ((0.01, "val_fpr_1pct"), (0.05, "val_fpr_5pct"), (0.10, "val_fpr_10pct")):
        sel = select_threshold_fpr_budget(yv, scores, max_fpr=budget)
        if sel["status"] == "ok":
            ops[name] = _pack(sel["threshold"], (scores > sel["threshold"]).astype(np.int64))
        else:
            ops[name] = {"status": "unavailable", "threshold": None, "note": sel.get("reason", "")}

    thr_f1, _ = select_val_threshold_max_f1(yv, scores, rids, sids, ts, step_seconds, unit_label)
    ops["val_max_f1"] = _pack(thr_f1, (scores > thr_f1).astype(np.int64))
    return ops


def _post_anomaly_persistence(y_true: np.ndarray, y_pred: np.ndarray, run_ids: np.ndarray, seg_ids: np.ndarray, k: int = 10) -> dict:
    """Count false positives occurring in the first k normal steps after each anomaly event ends."""
    total_post = 0
    fp_post = 0
    seen_keys = list(dict.fromkeys([(str(run_ids[i]), str(seg_ids[i])) for i in range(len(y_true))]))
    for rk, sk in seen_keys:
        idx = np.asarray([i for i in range(len(y_true)) if str(run_ids[i]) == rk and str(seg_ids[i]) == sk], dtype=np.int64)
        rt, rp = y_true[idx], y_pred[idx]
        for _, ee in extract_events(rt):
            for step in range(ee, min(len(rt), ee + k)):
                if rt[step] == 1:
                    break
                total_post += 1
                if rp[step] == 1:
                    fp_post += 1
    return {
        "window_after_event_end": k,
        "post_anomaly_normal_steps": total_post,
        "fp_steps": fp_post,
        "fp_rate": (fp_post / total_post) if total_post > 0 else None,
    }


def _per_run_metrics(y_true: np.ndarray, y_pred: np.ndarray, scores: np.ndarray, run_ids: np.ndarray) -> dict:
    out = {}
    for rid in sorted(set(str(r) for r in run_ids.tolist())):
        m = np.asarray([str(r) == rid for r in run_ids.tolist()], dtype=bool)
        pm = compute_point_metrics(y_true[m], y_pred[m], y_score=scores[m])
        out[rid] = {
            "n": pm["n_total"], "n_pos": pm["n_pos"],
            "tp": pm["tp"], "fp": pm["fp"], "tn": pm["tn"], "fn": pm["fn"],
            "precision": pm["precision"], "recall": pm["recall"], "f1": pm["f1"],
            "roc_auc": pm["roc_auc"], "average_precision": pm["average_precision"],
        }
    return out


def _train_mlp_controlled_es(
    X_tr: np.ndarray,
    y_tr: np.ndarray,
    X_es: np.ndarray,
    y_es: np.ndarray,
    max_epochs: int = 100,
    patience: int = 7,
    seed: int = RANDOM_SEED,
) -> Tuple[MLPClassifier, dict]:
    """Epoch-by-epoch MLPClassifier with explicit chronological/run early stopping."""
    t0 = time.perf_counter()
    classes = np.array([0, 1], dtype=np.int64)
    clf = MLPClassifier(hidden_layer_sizes=(64, 32), max_iter=1, warm_start=True, early_stopping=False, random_state=seed)
    best_loss = float("inf")
    best_epoch = 0
    best_coefs = None
    best_ints = None
    no_imp = 0
    tr_curve, va_curve = [], []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for ep in range(1, max_epochs + 1):
            if ep == 1:
                clf.partial_fit(X_tr, y_tr, classes=classes)
            else:
                clf.partial_fit(X_tr, y_tr)
            p_tr = np.clip(clf.predict_proba(X_tr)[:, 1], 1e-7, 1 - 1e-7)
            p_va = np.clip(clf.predict_proba(X_es)[:, 1], 1e-7, 1 - 1e-7)
            tl = float(log_loss(y_tr, p_tr, labels=[0, 1]))
            vl = float(log_loss(y_es, p_va, labels=[0, 1]))
            tr_curve.append(round(tl, 5))
            va_curve.append(round(vl, 5))
            if vl < best_loss - 1e-5:
                best_loss = vl
                best_epoch = ep
                best_coefs = [c.copy() for c in clf.coefs_]
                best_ints = [b.copy() for b in clf.intercepts_]
                no_imp = 0
            else:
                no_imp += 1
                if no_imp >= patience:
                    break
    if best_coefs is not None:
        clf.coefs_ = best_coefs
        clf.intercepts_ = best_ints
    elapsed = time.perf_counter() - t0
    params = int(sum(c.size for c in clf.coefs_) + sum(b.size for b in clf.intercepts_))
    return clf, {
        "epochs_run": len(tr_curve),
        "best_epoch": best_epoch,
        "best_es_logloss": round(best_loss, 5),
        "param_count": params,
        "train_seconds": round(elapsed, 3),
        "tr_logloss_curve": tr_curve,
        "es_logloss_curve": va_curve,
    }


def _causal_prefix_calibrate(df_mat: np.ndarray, prefix_len: int = 60) -> np.ndarray:
    """Standardize a single run strictly using its first K observations (zero labels/future)."""
    pref = df_mat[:prefix_len]
    mu = np.mean(pref, axis=0)
    sd = np.std(pref, axis=0)
    sd = np.where(sd < 1e-6, 1.0, sd)
    return ((df_mat - mu) / sd).astype(np.float32)


def _make_sensor_blocks(n: int, n_blocks: int = 12) -> np.ndarray:
    return np.floor(np.arange(n) * n_blocks / n).astype(np.int64)


def run_all() -> None:
    os.makedirs(RESULTS_DIR, exist_ok=True)
    os.makedirs(CKPT_DIR, exist_ok=True)
    dev = get_device(prefer_cuda=True)
    print(f"Using training device: {dev}", flush=True)

    # =====================================================================
    # 1. Load datasets (train & val ONLY; diagnostic_test / locked_test NOT scored!)
    # =====================================================================
    ds_s = load_sensor_dataset(SENSOR_CSV_PATH)
    s_splits = get_sensor_chronological_splits(len(ds_s.features))
    tr_a, tr_b = s_splits["train"]
    va_a, va_b = s_splits["val"]
    s_cols = list(SENSOR_FEATURES)

    s_tr_df = ds_s.features.iloc[tr_a:tr_b].reset_index(drop=True)
    s_va_df = ds_s.features.iloc[va_a:va_b].reset_index(drop=True)
    s_tr_ctx = ds_s.context.iloc[tr_a:tr_b].reset_index(drop=True)
    s_va_ctx = ds_s.context.iloc[va_a:va_b].reset_index(drop=True)
    s_tr_y = ds_s.y_timestamp[tr_a:tr_b]
    s_va_y = ds_s.y_timestamp[va_a:va_b]

    # Internal chronological early-stopping split inside sensor train (80/20 + 60-step purge!)
    s_es_cut = int(len(s_tr_df) * 0.80)
    s_es_purge = 60

    s_warmup_impact = _count_warmup_event_impact(
        [("sensor_val", s_va_df["timestamp"], s_va_y)], SENSOR_EXPECTED_INTERVAL_SECONDS, None, COMMON_WARMUP_ALIGNED
    )

    skab_runs = load_skab_dataset(SKAB_DIR)
    validate_skab_split_partition(sorted(skab_runs.keys()), SKAB_FIXED_RUN_SPLIT)
    k_cols = list(SKAB_FEATURES)
    k_tr_ids = SKAB_FIXED_RUN_SPLIT["train"]
    k_va_ids = SKAB_FIXED_RUN_SPLIT["val"]

    k_warmup_impact = _count_warmup_event_impact(
        [(rid, skab_runs[rid].df["datetime"], skab_runs[rid].y_anomaly) for rid in k_va_ids],
        SKAB_EXPECTED_INTERVAL_SECONDS, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, COMMON_WARMUP_ALIGNED,
    )
    prefix_anoms = {
        rid: int(skab_runs[rid].y_anomaly[:60].sum()) for rid in k_va_ids
    }

    # Build sensor scalers (global and per-regime, fit on train-normal ONLY)
    s_tr_full_reg = s_tr_df[s_cols].copy()
    s_tr_full_reg["machine_state"] = s_tr_ctx["machine_state"].to_numpy()
    s_va_full_reg = s_va_df[s_cols].copy()
    s_va_full_reg["machine_state"] = s_va_ctx["machine_state"].to_numpy()

    sc_s_glob = TrainFittedScaler(s_cols, "minmax", "global").fit(s_tr_full_reg, normal_mask=(s_tr_y == 0), split_name="train")
    sc_s_reg = TrainFittedScaler(s_cols, "minmax", "per_regime", "machine_state").fit(s_tr_full_reg, normal_mask=(s_tr_y == 0), split_name="train")
    s_tr_oh = encode_machine_state(s_tr_ctx["machine_state"], "one_hot").to_numpy(dtype=np.float32)
    s_va_oh = encode_machine_state(s_va_ctx["machine_state"], "one_hot").to_numpy(dtype=np.float32)

    X_s_tr_glob = sc_s_glob.transform(s_tr_full_reg)
    X_s_va_glob = sc_s_glob.transform(s_va_full_reg)
    X_s_tr_reg = sc_s_reg.transform(s_tr_full_reg)
    X_s_va_reg = sc_s_reg.transform(s_va_full_reg)
    X_s_tr_reg_ctx = np.concatenate([X_s_tr_reg, s_tr_oh], axis=1)
    X_s_va_reg_ctx = np.concatenate([X_s_va_reg, s_va_oh], axis=1)

    # Common-warmup aligned validation metadata
    s_va_meta = _build_sequence_samples(
        X_s_va_glob, X_s_va_glob, s_va_df["timestamp"], SENSOR_EXPECTED_INTERVAL_SECONDS,
        window_length=60, task="forecast", y_point=s_va_y, common_warmup=COMMON_WARMUP_ALIGNED,
        run_id="sensor_val", regimes=s_va_ctx["machine_state"].to_numpy(),
        fault_types=ds_s.fault_types.iloc[va_a:va_b].to_numpy(),
        per_sensor_labels=ds_s.per_sensor_labels.iloc[va_a:va_b].reset_index(drop=True),
        feature_cols=s_cols,
    )
    # Trim exact index range (60..3455 -> 3396 pts)
    s_va_scores_mask = s_va_meta["warmup_mask"]
    assert int(np.sum(s_va_scores_mask)) == 3396

    # SKAB scalers
    k_tr_raw_df = pd.concat([skab_runs[r].df[k_cols] for r in k_tr_ids], ignore_index=True)
    k_tr_y_all = np.concatenate([skab_runs[r].y_anomaly for r in k_tr_ids])
    sc_k_14 = TrainFittedScaler(k_cols, "minmax", "global").fit(k_tr_raw_df, normal_mask=(k_tr_y_all == 0), split_name="train")

    af_df = skab_runs["anomaly-free/anomaly-free.csv"].df[k_cols].reset_index(drop=True)
    sc_k_af = TrainFittedScaler(k_cols, "minmax", "global").fit(af_df, normal_mask=None, split_name="train")

    k_va_meta = _concat_seq_dicts([
        _build_sequence_samples(
            sc_k_14.transform(skab_runs[rid].df[k_cols]),
            sc_k_14.transform(skab_runs[rid].df[k_cols]),
            skab_runs[rid].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS,
            window_length=60, task="forecast", y_point=skab_runs[rid].y_anomaly,
            common_warmup=COMMON_WARMUP_ALIGNED,
            max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=rid,
        )
        for rid in k_va_ids
    ], filter_warmup=True)
    print(f"Aligned validation timestamps: sensor={len(s_va_meta['y'])}, skab={len(k_va_meta['y'])}", flush=True)

    # =====================================================================
    # 2. Revised Baselines (preserved separately from Phase 2B!)
    # =====================================================================
    revised_records: List[dict] = []
    # Store raw prediction vectors for paired bootstrap CIs
    s_preds_store: Dict[str, np.ndarray] = {}
    k_preds_store: Dict[str, np.ndarray] = {}

    def _run_revised_baselines_sensor() -> None:
        # Build tabular L=10 and L=30 aligned to COMMON_WARMUP_ALIGNED
        def _f_s(df_part, ts_part, y_part, reg_part, w_len, run_id, fts=None, psl=None):
            return build_causal_tabular_frame(
                df_part, ts_part, s_cols, SENSOR_EXPECTED_INTERVAL_SECONDS, w_len,
                y_point=y_part, run_id=run_id, regimes=reg_part, fault_types=fts, per_sensor_labels=psl,
            )
        tr_tab10 = _f_s(s_tr_df, s_tr_df["timestamp"], s_tr_y, s_tr_ctx["machine_state"].to_numpy(), 10, "sensor_tr")
        va_tab10_raw = _f_s(s_va_df, s_va_df["timestamp"], s_va_y, s_va_ctx["machine_state"].to_numpy(), 10, "sensor_val", ds_s.fault_types.iloc[va_a:va_b].to_numpy(), ds_s.per_sensor_labels.iloc[va_a:va_b].reset_index(drop=True))
        m10 = va_tab10_raw["segment_positions"] >= (COMMON_WARMUP_ALIGNED - 1)
        assert np.array_equal(va_tab10_raw["timestamps"][m10], s_va_meta["timestamps"])

        va_y = s_va_meta["y"]
        va_glob_raw = X_s_va_glob[COMMON_WARMUP_ALIGNED - 1:]
        va_reg_raw = X_s_va_reg[COMMON_WARMUP_ALIGNED - 1:]
        tr_glob_norm = X_s_tr_glob[s_tr_y == 0]
        tr_reg_norm = X_s_tr_reg[s_tr_y == 0]

        def _rec(name, sup, scores, tr_norm=None, fixed=None, forced=None, extra=None):
            ops = _evaluate_operating_points(scores, s_va_meta, SENSOR_EXPECTED_INTERVAL_SECONDS, "day", tr_norm, fixed, forced)
            revised_records.append({"dataset": "sensor_data_10ch", "model_name": name, "supervision_type": sup, "operating_points": ops, "extra": extra or {}})
            if name == "regime_minmax_oob":
                s_preds_store[name] = (scores > 0.0).astype(np.int64)
            elif "val_max_f1" in ops and ops["val_max_f1"]["status"] == "ok":
                s_preds_store[name] = (scores > ops["val_max_f1"]["threshold"]).astype(np.int64)

        _rec("always_normal", "unsupervised_naive", np.zeros(len(va_y)), forced=np.zeros(len(va_y), dtype=np.int64))
        rng = np.random.default_rng(RANDOM_SEED)
        _rec("random_uniform", "unsupervised_naive", rng.uniform(0, 1, size=len(va_y)))

        mu_g = np.mean(tr_glob_norm, axis=0)
        _rec("constant_mean_mse", "unsupervised", np.mean((va_glob_raw - mu_g) ** 2, axis=1), np.mean((tr_glob_norm - mu_g) ** 2, axis=1))
        _rec("train_minmax_oob", "unsupervised", np.max(np.maximum(0.0, np.maximum(-va_glob_raw, va_glob_raw - 1.0)), axis=1), fixed={"zero_margin": 0.0})
        _rec("regime_minmax_oob", "unsupervised", np.max(np.maximum(0.0, np.maximum(-va_reg_raw, va_reg_raw - 1.0)), axis=1), fixed={"zero_margin": 0.0})

        # Persistence & rolling-mean & Ridge linear forecasters (on per-regime scaled channels!)
        s_fc_tr = _build_sequence_samples(X_s_tr_reg, X_s_tr_reg, s_tr_df["timestamp"], SENSOR_EXPECTED_INTERVAL_SECONDS, 60, "forecast", s_tr_y, normal_only=True, run_id="sensor_tr")
        s_fc_va = _build_sequence_samples(X_s_va_reg, X_s_va_reg, s_va_df["timestamp"], SENSOR_EXPECTED_INTERVAL_SECONDS, 60, "forecast", s_va_y, common_warmup=COMMON_WARMUP_ALIGNED, run_id="sensor_val")
        assert np.array_equal(s_fc_va["timestamps"], s_va_meta["timestamps"])

        pers_tr = np.mean((s_fc_tr["target"] - s_fc_tr["X"][:, -1, :]) ** 2, axis=1)
        pers_va = np.mean((s_fc_va["target"] - s_fc_va["X"][:, -1, :]) ** 2, axis=1)
        _rec("persistence_forecaster_reg", "unsupervised", pers_va, pers_tr)

        for w in (30, 60):
            rm_tr = np.mean((s_fc_tr["target"] - np.mean(s_fc_tr["X"][:, -w:, :], axis=1)) ** 2, axis=1)
            rm_va = np.mean((s_fc_va["target"] - np.mean(s_fc_va["X"][:, -w:, :], axis=1)) ** 2, axis=1)
            _rec(f"rolling_mean_forecaster_L{w}_reg", "unsupervised", rm_va, rm_tr)

        # Ridge linear forecaster (last 5 steps -> next step)
        X_r_tr = s_fc_tr["X"][:, -5:, :].reshape(len(s_fc_tr["X"]), -1)
        X_r_va = s_fc_va["X"][:, -5:, :].reshape(len(s_fc_va["X"]), -1)
        ridge = Ridge(alpha=1.0).fit(X_r_tr, s_fc_tr["target"])
        _rec("ridge_linear_forecaster_L5_reg", "unsupervised", np.mean((s_fc_va["target"] - ridge.predict(X_r_va)) ** 2, axis=1), np.mean((s_fc_tr["target"] - ridge.predict(X_r_tr)) ** 2, axis=1))

        # IsolationForest causal L=10 (global scaled, matching Phase 2B)
        lag_names = [f"f{i}" for i in range(tr_tab10["lag_summary"].shape[1])]
        tr_ldf = pd.DataFrame(tr_tab10["lag_summary"], columns=lag_names)
        va_ldf = pd.DataFrame(va_tab10_raw["lag_summary"][m10], columns=lag_names)
        sc_lag = TrainFittedScaler(lag_names, "standard", "global").fit(tr_ldf, normal_mask=tr_tab10["all_normal_window"], split_name="train")
        X_if_tr = sc_lag.transform(tr_ldf.iloc[np.flatnonzero(tr_tab10["all_normal_window"])])
        X_if_va = sc_lag.transform(va_ldf)
        if_clf = IsolationForest(n_estimators=200, random_state=RANDOM_SEED, n_jobs=1).fit(X_if_tr)
        _rec("iforest_causal_L10", "unsupervised", -if_clf.decision_function(X_if_va), -if_clf.decision_function(X_if_tr))

        # Corrected supervised MLP L=10 with purged chronological early stopping!
        es_tr_tab = _f_s(s_tr_df.iloc[: s_es_cut - s_es_purge].reset_index(drop=True), s_tr_df["timestamp"].iloc[: s_es_cut - s_es_purge], s_tr_y[: s_es_cut - s_es_purge], s_tr_ctx["machine_state"].to_numpy()[: s_es_cut - s_es_purge], 10, "es_tr")
        es_va_tab = _f_s(s_tr_df.iloc[s_es_cut:].reset_index(drop=True), s_tr_df["timestamp"].iloc[s_es_cut:], s_tr_y[s_es_cut:], s_tr_ctx["machine_state"].to_numpy()[s_es_cut:], 10, "es_va")
        es_tr_df = pd.DataFrame(es_tr_tab["lag_summary"], columns=lag_names)
        es_va_df = pd.DataFrame(es_va_tab["lag_summary"], columns=lag_names)
        sc_sup = TrainFittedScaler(lag_names, "standard", "global").fit(es_tr_df, split_name="train")
        mlp, mlp_info = _train_mlp_controlled_es(sc_sup.transform(es_tr_df), es_tr_tab["y"], sc_sup.transform(es_va_df), es_va_tab["y"])
        _rec("mlp_supervised_L10_chronological_es", "supervised", mlp.predict_proba(sc_sup.transform(va_ldf))[:, 1], fixed={"prob_0.5": 0.5}, extra=mlp_info)

    def _run_revised_baselines_skab() -> None:
        # Re-build strictly aligned to k_va_meta via segment_positions
        k_va_gl_parts, k_tab_va_parts = [], []
        for rid in k_va_ids:
            df_r = skab_runs[rid].df
            fr = build_causal_tabular_frame(df_r[k_cols], df_r["datetime"], k_cols, SKAB_EXPECTED_INTERVAL_SECONDS, 10, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, skab_runs[rid].y_anomaly, rid)
            m = fr["segment_positions"] >= (COMMON_WARMUP_ALIGNED - 1)
            k_tab_va_parts.append({k: (v[m] if isinstance(v, np.ndarray) and len(v) == len(m) else v) for k, v in fr.items()})
            k_va_gl_parts.append(sc_k_14.transform(pd.DataFrame(fr["raw"][m], columns=k_cols)))
        k_va_glob = np.concatenate(k_va_gl_parts, axis=0)
        assert len(k_va_glob) == len(k_va_meta["y"])
        k_tr_glob_norm = sc_k_14.transform(k_tr_raw_df)[k_tr_y_all == 0]

        def _rec(name, sup, scores, tr_norm=None, fixed=None, forced=None, extra=None):
            ops = _evaluate_operating_points(scores, k_va_meta, SKAB_EXPECTED_INTERVAL_SECONDS, "hour", tr_norm, fixed, forced)
            revised_records.append({"dataset": "skab_v0.9_dt_le_2s", "model_name": name, "supervision_type": sup, "operating_points": ops, "extra": extra or {}})
            if name == "train_minmax_oob":
                k_preds_store[name] = (scores > 0.0).astype(np.int64)
            elif "val_max_f1" in ops and ops["val_max_f1"]["status"] == "ok":
                k_preds_store[name] = (scores > ops["val_max_f1"]["threshold"]).astype(np.int64)

        yv = k_va_meta["y"]
        _rec("always_normal", "unsupervised_naive", np.zeros(len(yv)), forced=np.zeros(len(yv), dtype=np.int64))
        rng = np.random.default_rng(RANDOM_SEED)
        _rec("random_uniform", "unsupervised_naive", rng.uniform(0, 1, size=len(yv)))

        mu_g = np.mean(k_tr_glob_norm, axis=0)
        _rec("constant_mean_mse", "unsupervised", np.mean((k_va_glob - mu_g) ** 2, axis=1), np.mean((k_tr_glob_norm - mu_g) ** 2, axis=1))
        _rec("train_minmax_oob", "unsupervised", np.max(np.maximum(0.0, np.maximum(-k_va_glob, k_va_glob - 1.0)), axis=1), fixed={"zero_margin": 0.0})

        k_fc_tr = _concat_seq_dicts([
            _build_sequence_samples(sc_k_14.transform(skab_runs[r].df[k_cols]), sc_k_14.transform(skab_runs[r].df[k_cols]), skab_runs[r].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS, 60, "forecast", skab_runs[r].y_anomaly, normal_only=True, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
            for r in k_tr_ids
        ])
        k_fc_va = k_va_meta  # k_va_meta already built with task="forecast", L=60, common_warmup=61!
        _rec("persistence_forecaster", "unsupervised", np.mean((k_fc_va["target"] - k_fc_va["X"][:, -1, :]) ** 2, axis=1), np.mean((k_fc_tr["target"] - k_fc_tr["X"][:, -1, :]) ** 2, axis=1))
        for w in (30, 60):
            _rec(f"rolling_mean_forecaster_L{w}", "unsupervised", np.mean((k_fc_va["target"] - np.mean(k_fc_va["X"][:, -w:, :], axis=1)) ** 2, axis=1), np.mean((k_fc_tr["target"] - np.mean(k_fc_tr["X"][:, -w:, :], axis=1)) ** 2, axis=1))

        X_r_tr = k_fc_tr["X"][:, -5:, :].reshape(len(k_fc_tr["X"]), -1)
        X_r_va = k_fc_va["X"][:, -5:, :].reshape(len(k_fc_va["X"]), -1)
        ridge = Ridge(alpha=1.0).fit(X_r_tr, k_fc_tr["target"])
        _rec("ridge_linear_forecaster_L5", "unsupervised", np.mean((k_fc_va["target"] - ridge.predict(X_r_va)) ** 2, axis=1), np.mean((k_fc_tr["target"] - ridge.predict(X_r_tr)) ** 2, axis=1))

        # IsolationForest L=10
        k_tr_tab10 = concat_run_frames([
            build_causal_tabular_frame(skab_runs[r].df[k_cols], skab_runs[r].df["datetime"], k_cols, SKAB_EXPECTED_INTERVAL_SECONDS, 10, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, skab_runs[r].y_anomaly, r)
            for r in k_tr_ids
        ])
        k_va_lag_mat = np.concatenate([p["lag_summary"] for p in k_tab_va_parts], axis=0)
        lag_names = [f"f{i}" for i in range(k_tr_tab10["lag_summary"].shape[1])]
        tr_ldf = pd.DataFrame(k_tr_tab10["lag_summary"], columns=lag_names)
        va_ldf = pd.DataFrame(k_va_lag_mat, columns=lag_names)
        sc_lag = TrainFittedScaler(lag_names, "standard", "global").fit(tr_ldf, normal_mask=k_tr_tab10["all_normal_window"], split_name="train")
        X_if_tr = sc_lag.transform(tr_ldf.iloc[np.flatnonzero(k_tr_tab10["all_normal_window"])])
        if_clf = IsolationForest(n_estimators=200, random_state=RANDOM_SEED, n_jobs=1).fit(X_if_tr)
        _rec("iforest_causal_L10", "unsupervised", -if_clf.decision_function(sc_lag.transform(va_ldf)), -if_clf.decision_function(X_if_tr))

        # Corrected supervised MLP with run-grouped internal early stopping (10 es_train / 4 es_val runs!)
        es_tr_tab = concat_run_frames([
            build_causal_tabular_frame(skab_runs[r].df[k_cols], skab_runs[r].df["datetime"], k_cols, SKAB_EXPECTED_INTERVAL_SECONDS, 10, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, skab_runs[r].y_anomaly, r)
            for r in SKAB_ES_TRAIN_RUNS
        ])
        es_va_tab = concat_run_frames([
            build_causal_tabular_frame(skab_runs[r].df[k_cols], skab_runs[r].df["datetime"], k_cols, SKAB_EXPECTED_INTERVAL_SECONDS, 10, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, skab_runs[r].y_anomaly, r)
            for r in SKAB_ES_VAL_RUNS
        ])
        es_tr_df = pd.DataFrame(es_tr_tab["lag_summary"], columns=lag_names)
        es_va_df = pd.DataFrame(es_va_tab["lag_summary"], columns=lag_names)
        sc_sup = TrainFittedScaler(lag_names, "standard", "global").fit(es_tr_df, split_name="train")
        mlp, mlp_info = _train_mlp_controlled_es(sc_sup.transform(es_tr_df), es_tr_tab["y"], sc_sup.transform(es_va_df), es_va_tab["y"])
        _rec("mlp_supervised_L10_run_grouped_es", "supervised", mlp.predict_proba(sc_sup.transform(va_ldf))[:, 1], fixed={"prob_0.5": 0.5}, extra=mlp_info)

    print("Running revised baselines (sensor + SKAB)...", flush=True)
    _run_revised_baselines_sensor()
    _run_revised_baselines_skab()

    with open(os.path.join(RESULTS_DIR, "revised_baseline_results.json"), "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": "1.0",
            "common_warmup_aligned": COMMON_WARMUP_ALIGNED,
            "diagnostic_test_evaluated": False,
            "locked_test_evaluated": False,
            "sensor_warmup_event_impact": s_warmup_impact,
            "skab_warmup_event_impact": k_warmup_impact,
            "skab_val_prefix60_anomaly_counts": prefix_anoms,
            "records": revised_records,
        }, f, indent=2)
    print(f"Wrote revised_baseline_results.json ({len(revised_records)} records)", flush=True)

    # =====================================================================
    # 3. Experiment A (Bottleneck LSTM AE) & Experiment B (1-step LSTM Forecaster)
    # =====================================================================
    lstm_records: List[dict] = []

    def _run_sensor_lstm(exp_id: str, task: str, use_regime_ctx: bool, L: int, hidden: int, latent: int, seed: int) -> None:
        X_tr_all = X_s_tr_reg_ctx if use_regime_ctx else X_s_tr_glob
        X_va_all = X_s_va_reg_ctx if use_regime_ctx else X_s_va_glob
        X_tr_tgt = X_s_tr_reg if use_regime_ctx else X_s_tr_glob
        X_va_tgt = X_s_va_reg if use_regime_ctx else X_s_va_glob

        es_tr = _build_sequence_samples(
            X_tr_all[: s_es_cut - L], X_tr_tgt[: s_es_cut - L], s_tr_df["timestamp"].iloc[: s_es_cut - L],
            SENSOR_EXPECTED_INTERVAL_SECONDS, L, task, s_tr_y[: s_es_cut - L], normal_only=True, run_id="s_es_tr",
        )
        es_va = _build_sequence_samples(
            X_tr_all[s_es_cut:], X_tr_tgt[s_es_cut:], s_tr_df["timestamp"].iloc[s_es_cut:],
            SENSOR_EXPECTED_INTERVAL_SECONDS, L, task, s_tr_y[s_es_cut:], normal_only=True, run_id="s_es_va",
        )
        val_ds = _build_sequence_samples(
            X_va_all, X_va_tgt, s_va_df["timestamp"], SENSOR_EXPECTED_INTERVAL_SECONDS, L, task, s_va_y,
            common_warmup=COMMON_WARMUP_ALIGNED, run_id="sensor_val", regimes=s_va_ctx["machine_state"].to_numpy(),
            fault_types=ds_s.fault_types.iloc[va_a:va_b].to_numpy(),
            per_sensor_labels=ds_s.per_sensor_labels.iloc[va_a:va_b].reset_index(drop=True), feature_cols=s_cols,
        )
        wm = val_ds["warmup_mask"]
        assert np.array_equal(val_ds["timestamps"][wm], s_va_meta["timestamps"])

        in_dim = X_tr_all.shape[1]
        out_dim = 10
        set_all_seeds(seed)
        model = BottleneckLSTMAutoencoder(in_dim, out_dim, hidden, latent) if task == "ae" else OneStepLSTMForecaster(in_dim, out_dim, hidden)
        pinfo = count_torch_parameters(model)
        ckpt = os.path.join(CKPT_DIR, f"{exp_id}.pth")
        tinfo = train_pytorch_model(model, es_tr["X"], es_tr["target"], es_va["X"], es_va["target"], batch_size=64, lr=0.001, max_epochs=50, patience=7, seed=seed, device=dev, checkpoint_path=ckpt)

        pred_tr, _ = predict_batched_cpu(model, es_tr["X"])
        pred_va, inf_s = predict_batched_cpu(model, val_ds["X"][wm])
        tgt_va = val_ds["target"][wm]

        if task == "ae":
            score_modes = {
                "final_step_mse": (
                    np.mean((es_tr["target"][:, -1, :] - pred_tr[:, -1, :]) ** 2, axis=1),
                    np.mean((tgt_va[:, -1, :] - pred_va[:, -1, :]) ** 2, axis=1),
                ),
                "whole_window_mse": (
                    np.mean((es_tr["target"] - pred_tr) ** 2, axis=(1, 2)),
                    np.mean((tgt_va - pred_va) ** 2, axis=(1, 2)),
                ),
            }
        else:
            score_modes = {
                "next_step_mse": (
                    np.mean((es_tr["target"] - pred_tr) ** 2, axis=1),
                    np.mean((tgt_va - pred_va) ** 2, axis=1),
                ),
            }

        for smode, (tr_sc, va_sc) in score_modes.items():
            ops = _evaluate_operating_points(va_sc, s_va_meta, SENSOR_EXPECTED_INTERVAL_SECONDS, "day", tr_sc)
            best_yp = (va_sc > ops["val_max_f1"]["threshold"]).astype(np.int64)
            post_pers = _post_anomaly_persistence(s_va_meta["y"], best_yp, s_va_meta["run_ids"], s_va_meta["segment_ids"], k=10)
            sl = compute_slice_metrics(s_va_meta["y"], best_yp, len(s_va_df), len(s_va_df) - len(s_va_meta["y"]), s_va_meta["fault_types"], s_va_meta["regimes"], s_va_meta["per_sensor_labels"])
            rec = {
                "experiment_id": f"{exp_id}__{smode}",
                "dataset": "sensor_data_10ch",
                "task": task,
                "score_mode": smode,
                "seed": seed,
                "window_length": L,
                "preprocessing": "per_regime_minmax_plus_onehot_ctx" if use_regime_ctx else "global_minmax",
                "architecture": {"input_dim": in_dim, "hidden_dim": hidden, "latent_dim": latent if task == "ae" else None, "output_dim": out_dim, **pinfo},
                "features": list(s_cols) + (["machine_state_0", "machine_state_1"] if use_regime_ctx else []),
                "loss_features": list(s_cols),
                "train_windows": int(len(es_tr["X"])),
                "es_val_windows": int(len(es_va["X"])),
                "training": tinfo,
                "infer_cpu_seconds": round(inf_s, 4),
                "infer_cpu_ms_per_sample": round((inf_s / len(va_sc)) * 1000.0, 4),
                "operating_points": ops,
                "post_anomaly_persistence": post_pers,
                "slice_metrics_at_val_max_f1": sl,
            }
            lstm_records.append(rec)
            if seed == 42:
                s_preds_store[f"{exp_id}__{smode}"] = best_yp
        print(f"Done {exp_id} (ep={tinfo['epochs_run']}, best={tinfo['best_epoch']}, tr={tinfo['train_seconds']}s)", flush=True)

    def _run_skab_lstm(exp_id: str, task: str, mode: str, L: int, hidden: int, latent: int, seed: int) -> None:
        # mode in {"14run_global", "af_global", "14run_prefix60"}
        if mode == "af_global":
            af_sc = sc_k_af.transform(af_df)
            af_ts = skab_runs["anomaly-free/anomaly-free.csv"].df["datetime"]
            af_y = skab_runs["anomaly-free/anomaly-free.csv"].y_anomaly
            cut = int(len(af_df) * 0.80)
            es_tr = _build_sequence_samples(af_sc[: cut - L], af_sc[: cut - L], af_ts.iloc[: cut - L], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, af_y[: cut - L], normal_only=True, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id="af_tr")
            es_va = _build_sequence_samples(af_sc[cut:], af_sc[cut:], af_ts.iloc[cut:], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, af_y[cut:], normal_only=True, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id="af_va")
            val_ds = _concat_seq_dicts([
                _build_sequence_samples(sc_k_af.transform(skab_runs[r].df[k_cols]), sc_k_af.transform(skab_runs[r].df[k_cols]), skab_runs[r].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, skab_runs[r].y_anomaly, common_warmup=COMMON_WARMUP_ALIGNED, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
                for r in k_va_ids
            ], filter_warmup=True)
        elif mode == "14run_prefix60":
            es_tr = _concat_seq_dicts([
                _build_sequence_samples(_causal_prefix_calibrate(skab_runs[r].df[k_cols].to_numpy(), 60)[60:], _causal_prefix_calibrate(skab_runs[r].df[k_cols].to_numpy(), 60)[60:], skab_runs[r].df["datetime"].iloc[60:], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, skab_runs[r].y_anomaly[60:], normal_only=True, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
                for r in SKAB_ES_TRAIN_RUNS
            ])
            es_va = _concat_seq_dicts([
                _build_sequence_samples(_causal_prefix_calibrate(skab_runs[r].df[k_cols].to_numpy(), 60)[60:], _causal_prefix_calibrate(skab_runs[r].df[k_cols].to_numpy(), 60)[60:], skab_runs[r].df["datetime"].iloc[60:], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, skab_runs[r].y_anomaly[60:], normal_only=True, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
                for r in SKAB_ES_VAL_RUNS
            ])
            val_ds = _concat_seq_dicts([
                _build_sequence_samples(_causal_prefix_calibrate(skab_runs[r].df[k_cols].to_numpy(), 60), _causal_prefix_calibrate(skab_runs[r].df[k_cols].to_numpy(), 60), skab_runs[r].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, skab_runs[r].y_anomaly, common_warmup=COMMON_WARMUP_ALIGNED, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
                for r in k_va_ids
            ], filter_warmup=True)
        else:
            es_tr = _concat_seq_dicts([
                _build_sequence_samples(sc_k_14.transform(skab_runs[r].df[k_cols]), sc_k_14.transform(skab_runs[r].df[k_cols]), skab_runs[r].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, skab_runs[r].y_anomaly, normal_only=True, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
                for r in SKAB_ES_TRAIN_RUNS
            ])
            es_va = _concat_seq_dicts([
                _build_sequence_samples(sc_k_14.transform(skab_runs[r].df[k_cols]), sc_k_14.transform(skab_runs[r].df[k_cols]), skab_runs[r].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, skab_runs[r].y_anomaly, normal_only=True, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
                for r in SKAB_ES_VAL_RUNS
            ])
            val_ds = _concat_seq_dicts([
                _build_sequence_samples(sc_k_14.transform(skab_runs[r].df[k_cols]), sc_k_14.transform(skab_runs[r].df[k_cols]), skab_runs[r].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS, L, task, skab_runs[r].y_anomaly, common_warmup=COMMON_WARMUP_ALIGNED, max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=r)
                for r in k_va_ids
            ], filter_warmup=True)

        assert np.array_equal(val_ds["timestamps"], k_va_meta["timestamps"])

        set_all_seeds(seed)
        model = BottleneckLSTMAutoencoder(8, 8, hidden, latent) if task == "ae" else OneStepLSTMForecaster(8, 8, hidden)
        pinfo = count_torch_parameters(model)
        ckpt = os.path.join(CKPT_DIR, f"{exp_id}.pth")
        tinfo = train_pytorch_model(model, es_tr["X"], es_tr["target"], es_va["X"], es_va["target"], batch_size=64, lr=0.001, max_epochs=50, patience=7, seed=seed, device=dev, checkpoint_path=ckpt)

        pred_tr, _ = predict_batched_cpu(model, es_tr["X"])
        pred_va, inf_s = predict_batched_cpu(model, val_ds["X"])
        tgt_va = val_ds["target"]

        if task == "ae":
            score_modes = {
                "final_step_mse": (
                    np.mean((es_tr["target"][:, -1, :] - pred_tr[:, -1, :]) ** 2, axis=1),
                    np.mean((tgt_va[:, -1, :] - pred_va[:, -1, :]) ** 2, axis=1),
                ),
                "whole_window_mse": (
                    np.mean((es_tr["target"] - pred_tr) ** 2, axis=(1, 2)),
                    np.mean((tgt_va - pred_va) ** 2, axis=(1, 2)),
                ),
            }
        else:
            score_modes = {
                "next_step_mse": (
                    np.mean((es_tr["target"] - pred_tr) ** 2, axis=1),
                    np.mean((tgt_va - pred_va) ** 2, axis=1),
                ),
            }

        for smode, (tr_sc, va_sc) in score_modes.items():
            ops = _evaluate_operating_points(va_sc, k_va_meta, SKAB_EXPECTED_INTERVAL_SECONDS, "hour", tr_sc)
            best_yp = (va_sc > ops["val_max_f1"]["threshold"]).astype(np.int64)
            dt_slice = None
            if task == "forecast":
                dt_slice = {
                    "dt_1s_mean_mse": float(np.mean(va_sc[val_ds["step_dt"] == 1.0])) if np.any(val_ds["step_dt"] == 1.0) else None,
                    "dt_2s_mean_mse": float(np.mean(va_sc[val_ds["step_dt"] == 2.0])) if np.any(val_ds["step_dt"] == 2.0) else None,
                    "dt_1s_count": int(np.sum(val_ds["step_dt"] == 1.0)),
                    "dt_2s_count": int(np.sum(val_ds["step_dt"] == 2.0)),
                }
            rec = {
                "experiment_id": f"{exp_id}__{smode}",
                "dataset": f"skab_v0.9_{mode}",
                "task": task,
                "score_mode": smode,
                "seed": seed,
                "window_length": L,
                "preprocessing": mode,
                "architecture": {"input_dim": 8, "hidden_dim": hidden, "latent_dim": latent if task == "ae" else None, "output_dim": 8, **pinfo},
                "features": list(k_cols),
                "loss_features": list(k_cols),
                "train_windows": int(len(es_tr["X"])),
                "es_val_windows": int(len(es_va["X"])),
                "training": tinfo,
                "infer_cpu_seconds": round(inf_s, 4),
                "infer_cpu_ms_per_sample": round((inf_s / len(va_sc)) * 1000.0, 4),
                "operating_points": ops,
                "post_anomaly_persistence": _post_anomaly_persistence(k_va_meta["y"], best_yp, k_va_meta["run_ids"], k_va_meta["segment_ids"], k=10),
                "per_run_at_val_max_f1": _per_run_metrics(k_va_meta["y"], best_yp, va_sc, k_va_meta["run_ids"]),
                "variable_dt_slice": dt_slice,
            }
            lstm_records.append(rec)
            if seed == 42 and mode == "14run_global":
                k_preds_store[f"{exp_id}__{smode}"] = best_yp
        print(f"Done {exp_id} (ep={tinfo['epochs_run']}, best={tinfo['best_epoch']}, tr={tinfo['train_seconds']}s)", flush=True)

    # Focused Experiment A & B configs (seed 42)
    _run_sensor_lstm("ae_sensor_global_L30_h32_z8", "ae", False, 30, 32, 8, 42)
    _run_sensor_lstm("ae_sensor_regctx_L30_h32_z8", "ae", True, 30, 32, 8, 42)
    _run_sensor_lstm("ae_sensor_regctx_L30_h32_z16", "ae", True, 30, 32, 16, 42)
    _run_sensor_lstm("ae_sensor_regctx_L60_h32_z8", "ae", True, 60, 32, 8, 42)
    _run_sensor_lstm("fc_sensor_global_L30_h32", "forecast", False, 30, 32, 8, 42)
    _run_sensor_lstm("fc_sensor_regctx_L30_h32", "forecast", True, 30, 32, 8, 42)
    _run_sensor_lstm("fc_sensor_regctx_L60_h32", "forecast", True, 60, 32, 8, 42)

    _run_skab_lstm("ae_skab_14run_L30_h32_z8", "ae", "14run_global", 30, 32, 8, 42)
    _run_skab_lstm("ae_skab_14run_L30_h32_z16", "ae", "14run_global", 30, 32, 16, 42)
    _run_skab_lstm("ae_skab_14run_L60_h32_z8", "ae", "14run_global", 60, 32, 8, 42)
    _run_skab_lstm("ae_skab_af_L30_h32_z8", "ae", "af_global", 30, 32, 8, 42)
    _run_skab_lstm("ae_skab_prefix60_L30_h32_z8", "ae", "14run_prefix60", 30, 32, 8, 42)
    _run_skab_lstm("fc_skab_14run_L30_h32", "forecast", "14run_global", 30, 32, 8, 42)
    _run_skab_lstm("fc_skab_14run_L60_h32", "forecast", "14run_global", 60, 32, 8, 42)
    _run_skab_lstm("fc_skab_af_L30_h32", "forecast", "af_global", 30, 32, 8, 42)
    _run_skab_lstm("fc_skab_prefix60_L30_h32", "forecast", "14run_prefix60", 30, 32, 8, 42)

    # Seed sensitivity (seeds 7 and 123) on leading core configs
    for extra_seed in (7, 123):
        _run_sensor_lstm(f"ae_sensor_regctx_L30_h32_z8_s{extra_seed}", "ae", True, 30, 32, 8, extra_seed)
        _run_sensor_lstm(f"fc_sensor_regctx_L30_h32_s{extra_seed}", "forecast", True, 30, 32, 8, extra_seed)
        _run_skab_lstm(f"ae_skab_14run_L30_h32_z8_s{extra_seed}", "ae", "14run_global", 30, 32, 8, extra_seed)
        _run_skab_lstm(f"fc_skab_14run_L30_h32_s{extra_seed}", "forecast", "14run_global", 30, 32, 8, extra_seed)

    # =====================================================================
    # 4. Paired 95% Block/Run Bootstrap CIs
    # =====================================================================
    s_blocks = _make_sensor_blocks(len(s_va_meta["y"]), n_blocks=12)
    bootstrap_cis = {
        "sensor_ae_regctx_vs_regime_oob_f1": bootstrap_paired_metric_diff_ci(
            s_va_meta["y"], s_preds_store["ae_sensor_regctx_L30_h32_z8__final_step_mse"],
            s_preds_store["regime_minmax_oob"], s_blocks, "f1", 1000, 42,
        ),
        "sensor_fc_regctx_vs_regime_oob_f1": bootstrap_paired_metric_diff_ci(
            s_va_meta["y"], s_preds_store["fc_sensor_regctx_L30_h32__next_step_mse"],
            s_preds_store["regime_minmax_oob"], s_blocks, "f1", 1000, 42,
        ),
        "sensor_fc_regctx_vs_mlp_sup_f1": bootstrap_paired_metric_diff_ci(
            s_va_meta["y"], s_preds_store["fc_sensor_regctx_L30_h32__next_step_mse"],
            s_preds_store["mlp_supervised_L10_chronological_es"], s_blocks, "f1", 1000, 42,
        ),
        "skab_ae_14run_vs_minmax_oob_f1": bootstrap_paired_metric_diff_ci(
            k_va_meta["y"], k_preds_store["ae_skab_14run_L30_h32_z8__final_step_mse"],
            k_preds_store["train_minmax_oob"], k_va_meta["run_ids"], "f1", 1000, 42,
        ),
        "skab_fc_14run_vs_minmax_oob_f1": bootstrap_paired_metric_diff_ci(
            k_va_meta["y"], k_preds_store["fc_skab_14run_L30_h32__next_step_mse"],
            k_preds_store["train_minmax_oob"], k_va_meta["run_ids"], "f1", 1000, 42,
        ),
        "skab_fc_14run_vs_mlp_sup_f1": bootstrap_paired_metric_diff_ci(
            k_va_meta["y"], k_preds_store["fc_skab_14run_L30_h32__next_step_mse"],
            k_preds_store["mlp_supervised_L10_run_grouped_es"], k_va_meta["run_ids"], "f1", 1000, 42,
        ),
    }

    with open(os.path.join(RESULTS_DIR, "lstm_results.json"), "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": "1.0",
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "device_used": str(dev),
            "common_warmup_aligned": COMMON_WARMUP_ALIGNED,
            "diagnostic_test_evaluated": False,
            "locked_test_evaluated": False,
            "skab_val_prefix60_anomaly_counts": prefix_anoms,
            "sensor_warmup_event_impact": s_warmup_impact,
            "skab_warmup_event_impact": k_warmup_impact,
            "total_records": len(lstm_records),
            "records": lstm_records,
            "paired_bootstrap_cis": bootstrap_cis,
        }, f, indent=2)
    print(f"Wrote lstm_results.json ({len(lstm_records)} records)", flush=True)


if __name__ == "__main__":
    run_all()
