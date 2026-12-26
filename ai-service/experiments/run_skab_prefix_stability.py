"""Bounded numerical-stability follow-up for SKAB causal K=60-observation prefix calibration.

Preserves all Phase 2C outputs untouched (`lstm_results.json`, `revised_baseline_results.json`,
`baseline_results.json`) and writes a separate results file:
  - ai-service/experiments/results/skab_prefix_stability_results.json

Evaluates strictly on train/val runs (`SKAB` locked_test and `sensor_data` diagnostic_test
are never loaded for scoring or threshold selection).
"""

import hashlib
import json
import os
import sys
import time
from typing import Dict, List, Optional, Tuple
import numpy as np
import pandas as pd
import torch

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

from config import (
    RANDOM_SEED,
    SKAB_DIR,
    SKAB_EXPECTED_INTERVAL_SECONDS,
    SKAB_FEATURES,
    SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS,
)
from datasets import load_skab_dataset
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
    count_torch_parameters,
)
from preprocessing import TrainFittedScaler, find_contiguous_segments
from run_lstm_experiments import (
    CKPT_DIR,
    COMMON_WARMUP_ALIGNED,
    RESULTS_DIR,
    SKAB_ES_TRAIN_RUNS,
    SKAB_ES_VAL_RUNS,
    _build_sequence_samples,
    _concat_seq_dicts,
    _count_warmup_event_impact,
    _evaluate_operating_points,
    _per_run_metrics,
    _post_anomaly_persistence,
)
from splits import SKAB_FIXED_RUN_SPLIT, validate_skab_split_partition

PREFIX_OBS = 60
ALPHA_LEVELS = (0.10, 0.25)  # Small predefined floor ratios: effective_std = max(prefix_std, alpha * training_std)


def fit_training_channel_std(
    runs: dict,
    run_ids: List[str],
    feature_cols: List[str],
) -> np.ndarray:
    """Compute per-channel std strictly from normal rows (anomaly == 0) of training runs."""
    mats = []
    for rid in run_ids:
        df = runs[rid].df[feature_cols].to_numpy(dtype=np.float64)
        y = runs[rid].y_anomaly
        norm = df[y == 0]
        if len(norm) > 0:
            mats.append(norm)
    stacked = np.concatenate(mats, axis=0)
    stds = np.std(stacked, axis=0)
    if not np.all(np.isfinite(stds)) or np.any(stds <= 0.0):
        raise ValueError(f"Non-positive or non-finite training channel std: {stds}")
    return stds


def causal_prefix_calibrate_with_floor(
    mat: np.ndarray,
    prefix_obs: int = PREFIX_OBS,
    training_std: Optional[np.ndarray] = None,
    alpha: float = 0.0,
) -> Tuple[np.ndarray, dict]:
    """Standardize one run using ONLY its first `prefix_obs` observations and a train-fitted floor.

    Note: `prefix_obs` counts observed rows (not necessarily elapsed seconds when 2s steps occur).
    Zero labels and zero observations at index >= `prefix_obs` enter `mu` or `prefix_std`.
    """
    arr = np.asarray(mat, dtype=np.float64)
    if len(arr) <= prefix_obs:
        raise ValueError(f"Run length {len(arr)} must exceed prefix_obs={prefix_obs}")
    pref = arr[:prefix_obs]
    mu = np.mean(pref, axis=0)
    prefix_std = np.std(pref, axis=0)
    if training_std is not None and alpha > 0.0:
        floor = float(alpha) * np.asarray(training_std, dtype=np.float64)
        eff_std = np.maximum(prefix_std, floor)
        floored_channels = int(np.sum(prefix_std < floor))
    else:
        eff_std = np.where(prefix_std < 1e-6, 1.0, prefix_std)
        floored_channels = 0
    scaled = ((arr - mu) / eff_std).astype(np.float32)
    diag = {
        "min_prefix_std": float(np.min(prefix_std)),
        "min_effective_std": float(np.min(eff_std)),
        "floored_channels": floored_channels,
        "max_abs_z_after_prefix": float(np.max(np.abs(scaled[prefix_obs:]))),
    }
    return scaled, diag


def _prefix_audit(runs: dict, run_ids: List[str], feature_cols: List[str], training_std: np.ndarray) -> dict:
    """Audit anomalies and actual elapsed span inside the first K=60 observations per run."""
    out = {}
    for rid in run_ids:
        df = runs[rid].df
        ts = pd.Series(pd.to_datetime(df["datetime"])).reset_index(drop=True)
        mat = df[feature_cols].to_numpy(dtype=np.float64)
        elapsed_pref = float((ts.iloc[PREFIX_OBS - 1] - ts.iloc[0]).total_seconds())
        n_anom_pref = int(runs[rid].y_anomaly[:PREFIX_OBS].sum())
        _, d0 = causal_prefix_calibrate_with_floor(mat, PREFIX_OBS, None, 0.0)
        entry = {
            "n_rows": int(len(df)),
            "prefix_observations": PREFIX_OBS,
            "prefix_elapsed_seconds": elapsed_pref,
            "prefix_anomaly_rows": n_anom_pref,
            "raw_alpha_0": d0,
        }
        for alpha in ALPHA_LEVELS:
            _, da = causal_prefix_calibrate_with_floor(mat, PREFIX_OBS, training_std, alpha)
            entry[f"alpha_{alpha:.2f}"] = da
        out[rid] = entry
    return out


def _sha256_file(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _build_val_bundle(
    runs: dict,
    val_ids: List[str],
    feature_cols: List[str],
    window_length: int,
    task: str,
    training_std: Optional[np.ndarray],
    alpha: float,
) -> dict:
    parts = []
    for rid in val_ids:
        df = runs[rid].df
        scaled, _ = causal_prefix_calibrate_with_floor(
            df[feature_cols].to_numpy(dtype=np.float64), PREFIX_OBS, training_std, alpha
        )
        # Verify strictly no scored observation can precede calibration prefix `PREFIX_OBS`
        d = _build_sequence_samples(
            scaled, scaled, df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS,
            window_length=window_length, task=task, y_point=runs[rid].y_anomaly,
            common_warmup=COMMON_WARMUP_ALIGNED,
            max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=rid,
        )
        # Segment starts >= 0 and local_t >= 60 (COMMON_WARMUP_ALIGNED - 1) guarantees index >= 60
        assert np.all(d["segment_positions"][d["warmup_mask"]] >= PREFIX_OBS)
        parts.append(d)
    return _concat_seq_dicts(parts, filter_warmup=True)


def _build_train_es_bundle(
    runs: dict,
    run_ids: List[str],
    feature_cols: List[str],
    window_length: int,
    task: str,
    training_std: Optional[np.ndarray],
    alpha: float,
) -> dict:
    parts = []
    for rid in run_ids:
        df = runs[rid].df
        scaled, _ = causal_prefix_calibrate_with_floor(
            df[feature_cols].to_numpy(dtype=np.float64), PREFIX_OBS, training_std, alpha
        )
        d = _build_sequence_samples(
            scaled[PREFIX_OBS:], scaled[PREFIX_OBS:], df["datetime"].iloc[PREFIX_OBS:],
            SKAB_EXPECTED_INTERVAL_SECONDS, window_length=window_length, task=task,
            y_point=runs[rid].y_anomaly[PREFIX_OBS:], normal_only=True,
            max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=rid,
        )
        parts.append(d)
    return _concat_seq_dicts(parts, filter_warmup=False)


def _evaluate_and_pack(
    exp_id: str,
    alpha: Optional[float],
    task: str,
    score_mode: str,
    scores_val: np.ndarray,
    val_meta: dict,
    scores_tr_norm: Optional[np.ndarray] = None,
    fixed_thresholds: Optional[Dict[str, float]] = None,
    extra: Optional[dict] = None,
    step_dt: Optional[np.ndarray] = None,
) -> Tuple[dict, dict]:
    ops = _evaluate_operating_points(
        scores_val, val_meta, SKAB_EXPECTED_INTERVAL_SECONDS, "hour",
        train_norm_scores=scores_tr_norm, fixed_thresholds=fixed_thresholds,
    )
    preds_map = {}
    for op_name in ("zero_margin", "z_3.0", "z_5.0", "train_p95", "train_p99", "val_fpr_5pct", "val_max_f1"):
        op = ops.get(op_name)
        if op and op["status"] == "ok":
            preds_map[op_name] = (scores_val > op["threshold"]).astype(np.int64)

    best_yp = preds_map["val_max_f1"]
    dt_slice = None
    if step_dt is not None:
        dt_slice = {
            "dt_1s_mean_mse": float(np.mean(scores_val[step_dt == 1.0])) if np.any(step_dt == 1.0) else None,
            "dt_2s_mean_mse": float(np.mean(scores_val[step_dt == 2.0])) if np.any(step_dt == 2.0) else None,
            "dt_1s_count": int(np.sum(step_dt == 1.0)),
            "dt_2s_count": int(np.sum(step_dt == 2.0)),
        }

    rec = {
        "experiment_id": exp_id,
        "alpha_floor": alpha,
        "task": task,
        "score_mode": score_mode,
        "prefix_observations": PREFIX_OBS,
        "score_summary": {
            "train_norm_p95": float(np.percentile(scores_tr_norm, 95)) if scores_tr_norm is not None else None,
            "train_norm_max": float(np.max(scores_tr_norm)) if scores_tr_norm is not None else None,
            "val_median": float(np.median(scores_val)),
            "val_max": float(np.max(scores_val)),
        },
        "operating_points": ops,
        "post_anomaly_persistence_at_val_max_f1": _post_anomaly_persistence(
            val_meta["y"], best_yp, val_meta["run_ids"], val_meta["segment_ids"], k=10
        ),
        "per_run_at_val_max_f1": _per_run_metrics(val_meta["y"], best_yp, scores_val, val_meta["run_ids"]),
        "variable_dt_slice": dt_slice,
        "extra": extra or {},
    }
    return rec, preds_map


def run_stability_followup() -> None:
    os.makedirs(RESULTS_DIR, exist_ok=True)
    os.makedirs(CKPT_DIR, exist_ok=True)
    dev = get_device(prefer_cuda=True)
    print(f"Using device: {dev}", flush=True)

    runs = load_skab_dataset(SKAB_DIR)
    validate_skab_split_partition(sorted(runs.keys()), SKAB_FIXED_RUN_SPLIT)
    cols = list(SKAB_FEATURES)
    k_tr_ids = SKAB_FIXED_RUN_SPLIT["train"]
    k_va_ids = SKAB_FIXED_RUN_SPLIT["val"]

    # Fit training_std strictly on normal rows of SKAB_ES_TRAIN_RUNS (10 runs) so even
    # internal early-stopping validation (`4` runs) and outer `val` (`10` runs) stay untouched.
    training_std = fit_training_channel_std(runs, SKAB_ES_TRAIN_RUNS, cols)
    print("training_std (es_train 10 runs, normal rows only):", {c: round(float(v), 6) for c, v in zip(cols, training_std)}, flush=True)

    train_prefix_audit = _prefix_audit(runs, k_tr_ids, cols, training_std)
    val_prefix_audit = _prefix_audit(runs, k_va_ids, cols, training_std)

    k_warmup_impact = _count_warmup_event_impact(
        [(rid, runs[rid].df["datetime"], runs[rid].y_anomaly) for rid in k_va_ids],
        SKAB_EXPECTED_INTERVAL_SECONDS, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, COMMON_WARMUP_ALIGNED,
    )

    # Canonical shared validation metadata (`9,905` timestamps, identical to Phase 2C)
    k_tr_raw_df = pd.concat([runs[r].df[cols] for r in k_tr_ids], ignore_index=True)
    k_tr_y_all = np.concatenate([runs[r].y_anomaly for r in k_tr_ids])
    sc_k_14 = TrainFittedScaler(cols, "minmax", "global").fit(k_tr_raw_df, normal_mask=(k_tr_y_all == 0), split_name="train")

    k_va_meta = _concat_seq_dicts([
        _build_sequence_samples(
            sc_k_14.transform(runs[rid].df[cols]), sc_k_14.transform(runs[rid].df[cols]),
            runs[rid].df["datetime"], SKAB_EXPECTED_INTERVAL_SECONDS,
            window_length=60, task="forecast", y_point=runs[rid].y_anomaly,
            common_warmup=COMMON_WARMUP_ALIGNED,
            max_interval_seconds=SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS, run_id=rid,
        )
        for rid in k_va_ids
    ], filter_warmup=True)
    print(f"Aligned SKAB val scored timestamps: {len(k_va_meta['y'])} (positives={int(k_va_meta['y'].sum())})", flush=True)

    records: List[dict] = []
    preds_store: Dict[str, Dict[str, np.ndarray]] = {}

    # 1. Existing fixed global range rule (zero_margin = 0.0) on identical 9,905 timestamps
    k_va_glob = k_va_meta["target"]
    oob_scores = np.max(np.maximum(0.0, np.maximum(-k_va_glob, k_va_glob - 1.0)), axis=1)
    rec, pm = _evaluate_and_pack(
        "global_train_minmax_oob", None, "rule", "max_oob_deviation",
        oob_scores, k_va_meta, fixed_thresholds={"zero_margin": 0.0},
    )
    records.append(rec)
    preds_store["global_train_minmax_oob"] = pm

    # 2. Evaluate uncorrected prefix60 (alpha=0.0) rules + reloaded Phase 2C checkpoints (zero retraining)
    for alpha in (0.0,) + ALPHA_LEVELS:
        label = "raw_a0" if alpha == 0.0 else f"floor_a{alpha:.2f}"
        tr_std_arg = None if alpha == 0.0 else training_std

        tr_fc = _build_train_es_bundle(runs, SKAB_ES_TRAIN_RUNS, cols, 30, "forecast", tr_std_arg, alpha)
        es_fc = _build_train_es_bundle(runs, SKAB_ES_VAL_RUNS, cols, 30, "forecast", tr_std_arg, alpha)
        va_fc = _build_val_bundle(runs, k_va_ids, cols, 30, "forecast", tr_std_arg, alpha)
        assert np.array_equal(va_fc["timestamps"], k_va_meta["timestamps"])

        tr_ae = _build_train_es_bundle(runs, SKAB_ES_TRAIN_RUNS, cols, 30, "ae", tr_std_arg, alpha)
        es_ae = _build_train_es_bundle(runs, SKAB_ES_VAL_RUNS, cols, 30, "ae", tr_std_arg, alpha)
        va_ae = _build_val_bundle(runs, k_va_ids, cols, 30, "ae", tr_std_arg, alpha)
        assert np.array_equal(va_ae["timestamps"], k_va_meta["timestamps"])

        # Simple prefix-calibrated baselines (zero learned neural weights)
        tr_maxz = np.max(np.abs(tr_fc["target"]), axis=1)
        va_maxz = np.max(np.abs(va_fc["target"]), axis=1)
        rec, pm = _evaluate_and_pack(
            f"prefix60_max_abs_z__{label}", alpha, "rule", "max_abs_z",
            va_maxz, k_va_meta, tr_maxz, fixed_thresholds={"z_3.0": 3.0, "z_5.0": 5.0},
        )
        records.append(rec)
        preds_store[f"prefix60_max_abs_z__{label}"] = pm

        tr_cm = np.mean(tr_fc["target"] ** 2, axis=1)
        va_cm = np.mean(va_fc["target"] ** 2, axis=1)
        rec, pm = _evaluate_and_pack(
            f"prefix60_const_mean_mse__{label}", alpha, "rule", "mean_z_sq",
            va_cm, k_va_meta, tr_cm,
        )
        records.append(rec)
        preds_store[f"prefix60_const_mean_mse__{label}"] = pm

        tr_pers = np.mean((tr_fc["target"] - tr_fc["X"][:, -1, :]) ** 2, axis=1)
        va_pers = np.mean((va_fc["target"] - va_fc["X"][:, -1, :]) ** 2, axis=1)
        rec, pm = _evaluate_and_pack(
            f"prefix60_persistence__{label}", alpha, "forecast", "next_step_mse",
            va_pers, k_va_meta, tr_pers, step_dt=va_fc["step_dt"],
        )
        records.append(rec)
        preds_store[f"prefix60_persistence__{label}"] = pm

        # Bottleneck LSTM Autoencoder (L=30, h=32, z=8)
        set_all_seeds(RANDOM_SEED)
        ae_model = BottleneckLSTMAutoencoder(8, 8, 32, 8)
        ae_params = count_torch_parameters(ae_model)
        if alpha == 0.0:
            ae_ckpt = os.path.join(CKPT_DIR, "ae_skab_prefix60_L30_h32_z8.pth")
            ae_model.load_state_dict(torch.load(ae_ckpt, map_location="cpu", weights_only=True))
            ae_model.eval()
            ae_info = {"reloaded_from_phase2c": True, "checkpoint_path": ae_ckpt, "checkpoint_sha256": _sha256_file(ae_ckpt)}
        else:
            ae_ckpt = os.path.join(CKPT_DIR, f"ae_skab_prefix60_floor_a{int(alpha * 100)}_L30_h32_z8.pth")
            ae_info = train_pytorch_model(
                ae_model, tr_ae["X"], tr_ae["target"], es_ae["X"], es_ae["target"],
                batch_size=64, lr=0.001, max_epochs=50, patience=7, seed=RANDOM_SEED,
                device=dev, checkpoint_path=ae_ckpt,
            )
            ae_info["checkpoint_sha256"] = _sha256_file(ae_ckpt)

        p_tr_ae, _ = predict_batched_cpu(ae_model, tr_ae["X"])
        p_va_ae, ae_inf_s = predict_batched_cpu(ae_model, va_ae["X"])

        for smode, tr_sc, va_sc in (
            ("final_step_mse",
             np.mean((tr_ae["target"][:, -1, :] - p_tr_ae[:, -1, :]) ** 2, axis=1),
             np.mean((va_ae["target"][:, -1, :] - p_va_ae[:, -1, :]) ** 2, axis=1)),
            ("whole_window_mse",
             np.mean((tr_ae["target"] - p_tr_ae) ** 2, axis=(1, 2)),
             np.mean((va_ae["target"] - p_va_ae) ** 2, axis=(1, 2))),
        ):
            eid = f"ae_skab_prefix60__{label}__{smode}"
            rec, pm = _evaluate_and_pack(
                eid, alpha, "ae", smode, va_sc, k_va_meta, tr_sc,
                extra={
                    "architecture": {"input_dim": 8, "hidden_dim": 32, "latent_dim": 8, "output_dim": 8, **ae_params},
                    "train_windows": int(len(tr_ae["X"])),
                    "es_val_windows": int(len(es_ae["X"])),
                    "training": ae_info,
                    "infer_cpu_seconds": round(ae_inf_s, 4),
                    "infer_cpu_ms_per_sample": round(ae_inf_s / len(va_sc) * 1000.0, 4),
                },
            )
            records.append(rec)
            preds_store[eid] = pm

        # One-Step LSTM Forecaster (L=30, h=32)
        set_all_seeds(RANDOM_SEED)
        fc_model = OneStepLSTMForecaster(8, 8, 32)
        fc_params = count_torch_parameters(fc_model)
        if alpha == 0.0:
            fc_ckpt = os.path.join(CKPT_DIR, "fc_skab_prefix60_L30_h32.pth")
            fc_model.load_state_dict(torch.load(fc_ckpt, map_location="cpu", weights_only=True))
            fc_model.eval()
            fc_info = {"reloaded_from_phase2c": True, "checkpoint_path": fc_ckpt, "checkpoint_sha256": _sha256_file(fc_ckpt)}
        else:
            fc_ckpt = os.path.join(CKPT_DIR, f"fc_skab_prefix60_floor_a{int(alpha * 100)}_L30_h32.pth")
            fc_info = train_pytorch_model(
                fc_model, tr_fc["X"], tr_fc["target"], es_fc["X"], es_fc["target"],
                batch_size=64, lr=0.001, max_epochs=50, patience=7, seed=RANDOM_SEED,
                device=dev, checkpoint_path=fc_ckpt,
            )
            fc_info["checkpoint_sha256"] = _sha256_file(fc_ckpt)

        p_tr_fc, _ = predict_batched_cpu(fc_model, tr_fc["X"])
        p_va_fc, fc_inf_s = predict_batched_cpu(fc_model, va_fc["X"])
        eid_fc = f"fc_skab_prefix60__{label}__next_step_mse"
        rec, pm = _evaluate_and_pack(
            eid_fc, alpha, "forecast", "next_step_mse",
            np.mean((va_fc["target"] - p_va_fc) ** 2, axis=1), k_va_meta,
            np.mean((tr_fc["target"] - p_tr_fc) ** 2, axis=1),
            extra={
                "architecture": {"input_dim": 8, "hidden_dim": 32, "latent_dim": None, "output_dim": 8, **fc_params},
                "train_windows": int(len(tr_fc["X"])),
                "es_val_windows": int(len(es_fc["X"])),
                "training": fc_info,
                "infer_cpu_seconds": round(fc_inf_s, 4),
                "infer_cpu_ms_per_sample": round(fc_inf_s / len(va_fc["target"]) * 1000.0, 4),
            },
            step_dt=va_fc["step_dt"],
        )
        records.append(rec)
        preds_store[eid_fc] = pm
        print(f"Completed alpha={alpha:.2f} ({label})", flush=True)

    # 3. Paired 95% run-level bootstrap CIs across the 10 validation runs
    yv = k_va_meta["y"]
    rids = k_va_meta["run_ids"]
    cis = {}
    for alpha in ALPHA_LEVELS:
        lbl = f"floor_a{alpha:.2f}"
        cis[f"ae_final_{lbl}_vs_global_oob_val_f1"] = bootstrap_paired_metric_diff_ci(
            yv, preds_store[f"ae_skab_prefix60__{lbl}__final_step_mse"]["val_max_f1"],
            preds_store["global_train_minmax_oob"]["zero_margin"], rids, "f1", 1000, RANDOM_SEED,
        )
        cis[f"ae_final_{lbl}_vs_prefix_maxz_{lbl}_val_f1"] = bootstrap_paired_metric_diff_ci(
            yv, preds_store[f"ae_skab_prefix60__{lbl}__final_step_mse"]["val_max_f1"],
            preds_store[f"prefix60_max_abs_z__{lbl}"]["val_max_f1"], rids, "f1", 1000, RANDOM_SEED,
        )
        cis[f"ae_final_{lbl}_vs_prefix_maxz_{lbl}_fpr5"] = bootstrap_paired_metric_diff_ci(
            yv, preds_store[f"ae_skab_prefix60__{lbl}__final_step_mse"]["val_fpr_5pct"],
            preds_store[f"prefix60_max_abs_z__{lbl}"]["val_fpr_5pct"], rids, "f1", 1000, RANDOM_SEED,
        )
        cis[f"ae_final_{lbl}_vs_raw_ae_final_val_f1"] = bootstrap_paired_metric_diff_ci(
            yv, preds_store[f"ae_skab_prefix60__{lbl}__final_step_mse"]["val_max_f1"],
            preds_store["ae_skab_prefix60__raw_a0__final_step_mse"]["val_max_f1"], rids, "f1", 1000, RANDOM_SEED,
        )
        cis[f"ae_whole_{lbl}_vs_prefix_maxz_{lbl}_val_f1"] = bootstrap_paired_metric_diff_ci(
            yv, preds_store[f"ae_skab_prefix60__{lbl}__whole_window_mse"]["val_max_f1"],
            preds_store[f"prefix60_max_abs_z__{lbl}"]["val_max_f1"], rids, "f1", 1000, RANDOM_SEED,
        )
        cis[f"fc_{lbl}_vs_prefix_persistence_{lbl}_val_f1"] = bootstrap_paired_metric_diff_ci(
            yv, preds_store[f"fc_skab_prefix60__{lbl}__next_step_mse"]["val_max_f1"],
            preds_store[f"prefix60_persistence__{lbl}"]["val_max_f1"], rids, "f1", 1000, RANDOM_SEED,
        )

    out_path = os.path.join(RESULTS_DIR, "skab_prefix_stability_results.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": "1.0",
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "device_used": str(dev),
            "prefix_observations": PREFIX_OBS,
            "alpha_levels": list(ALPHA_LEVELS),
            "training_std_source": "SKAB_ES_TRAIN_RUNS (10 runs, normal rows anomaly==0 only)",
            "training_std": {c: float(v) for c, v in zip(cols, training_std)},
            "diagnostic_test_evaluated": False,
            "locked_test_evaluated": False,
            "common_warmup_aligned": COMMON_WARMUP_ALIGNED,
            "skab_val_scored_timestamps": int(len(yv)),
            "skab_val_positives": int(yv.sum()),
            "skab_val_warmup_event_impact": k_warmup_impact,
            "train_prefix_audit": train_prefix_audit,
            "val_prefix_audit": val_prefix_audit,
            "total_records": len(records),
            "records": records,
            "paired_bootstrap_cis": cis,
        }, f, indent=2)
    print(f"Wrote {out_path} ({len(records)} records)", flush=True)


if __name__ == "__main__":
    run_stability_followup()
