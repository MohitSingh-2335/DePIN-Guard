"""Run ML Phase 2B baseline experiments on train/val ONLY (no locked_test access).

Produces ai-service/experiments/results/baseline_results.json preserving every
attempted configuration, negative result, timing, memory, and slice breakdown.
"""

import json
import os
import sys
import time
import tracemalloc
from typing import Dict, List, Optional, Tuple
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.neural_network import MLPClassifier

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

from baselines import (
    build_causal_tabular_frame,
    concat_run_frames,
    filter_common_warmup,
    select_val_threshold_max_f1,
)
from config import (
    COMMON_WARMUP,
    RANDOM_SEED,
    SENSOR_CSV_PATH,
    SENSOR_EXPECTED_INTERVAL_SECONDS,
    SENSOR_FEATURES,
    SKAB_DIR,
    SKAB_EXPECTED_INTERVAL_SECONDS,
    SKAB_FEATURES,
    SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS,
)
from datasets import load_sensor_dataset, load_skab_dataset
from metrics import (
    compute_event_metrics,
    compute_point_metrics,
    compute_slice_metrics,
    make_result_record,
)
from preprocessing import TrainFittedScaler
from splits import SKAB_FIXED_RUN_SPLIT, get_sensor_chronological_splits, validate_skab_split_partition

RESULTS_DIR = os.path.join(THIS_DIR, "results")


def _measure_call(fn):
    tracemalloc.start()
    t0 = time.perf_counter()
    res = fn()
    elapsed = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return res, elapsed, peak / (1024.0 * 1024.0)


def _evaluate_scores(
    exp_id: str,
    dataset: str,
    split: str,
    model_name: str,
    supervision_type: str,
    feature_set: str,
    features: List[str],
    train_pop: str,
    val_pop: str,
    params: dict,
    window_length: Optional[int],
    val_frame: dict,
    scores: np.ndarray,
    threshold_rule: str,
    threshold_value: float,
    step_seconds: float,
    unit_label: str,
    train_seconds: float,
    infer_seconds: float,
    peak_mem_mb: float,
    param_count: Optional[int] = None,
    notes: Optional[List[str]] = None,
    forced_preds: Optional[np.ndarray] = None,
) -> dict:
    yv = val_frame["y"]
    if forced_preds is not None:
        yp = np.asarray(forced_preds, dtype=np.int64)
    else:
        yp = (np.asarray(scores, dtype=np.float64) > threshold_value).astype(np.int64)

    pm = compute_point_metrics(yv, yp, y_score=scores if scores is not None else None)
    em = compute_event_metrics(
        yv,
        yp,
        step_seconds=step_seconds,
        unit_label=unit_label,
        run_ids=val_frame["run_ids"],
        segment_ids=val_frame["segment_ids"],
        timestamps=val_frame["timestamps"],
    )
    sm = compute_slice_metrics(
        yv,
        yp,
        expected_timestamps=val_frame["n_input_rows"],
        warmup_excluded=val_frame["warmup_excluded"],
        fault_types=val_frame["fault_types"],
        regimes=val_frame["regimes"],
        per_sensor_labels=val_frame["per_sensor_labels"],
    )
    n_val = max(1, len(yv))
    rec = make_result_record(
        experiment_id=exp_id,
        dataset=dataset,
        split=split,
        model_name=model_name,
        seed=RANDOM_SEED,
        window_length=window_length,
        features=features,
        threshold_rule=threshold_rule,
        threshold_value=threshold_value,
        point_metrics=pm,
        event_metrics=em,
        slice_metrics=sm,
        resources={
            "train_seconds": round(train_seconds, 4),
            "infer_seconds": round(infer_seconds, 4),
            "infer_ms_per_sample": round((infer_seconds / n_val) * 1000.0, 5),
            "peak_python_alloc_mb": round(peak_mem_mb, 3),
            "param_count": param_count,
        },
        notes=notes or [],
    )
    rec["supervision_type"] = supervision_type
    rec["feature_set"] = feature_set
    rec["train_population"] = train_pop
    rec["val_population"] = val_pop
    rec["params"] = params
    return rec


def _run_suite_on_frames(
    dataset_name: str,
    train_pop_label: str,
    tr_frame_L10: dict,
    va_frame_L10: dict,
    tr_frame_L30: Optional[dict],
    va_frame_L30: Optional[dict],
    tr_raw_df: pd.DataFrame,
    va_raw_df: pd.DataFrame,
    feature_cols: List[str],
    step_seconds: float,
    unit_label: str,
    has_regime: bool = False,
    tr_y_raw: Optional[np.ndarray] = None,
    allow_supervised: bool = True,
    exp_prefix: str = "",
) -> List[dict]:
    results: List[dict] = []
    va_eval = va_frame_L10  # Already sliced to common warm-up
    val_pop_label = f"val common-warmup ({len(va_eval['y'])} pts, {int(va_eval['y'].sum())} pos)"

    # Fit global MinMaxScaler strictly on normal training rows
    tr_norm_mask = tr_y_raw == 0 if tr_y_raw is not None else np.ones(len(tr_raw_df), dtype=bool)
    sc_mm = TrainFittedScaler(feature_cols, scaler_type="minmax", regime_mode="global")
    sc_mm.fit(tr_raw_df, normal_mask=tr_norm_mask, split_name="train")

    def scale_frame_raw(frame: dict, scaler: TrainFittedScaler, with_regime: bool = False) -> np.ndarray:
        df_tmp = pd.DataFrame(frame["raw"], columns=feature_cols)
        if with_regime:
            df_tmp["machine_state"] = frame["regimes"]
        return scaler.transform(df_tmp)

    def scale_matrix(mat: np.ndarray, scaler: TrainFittedScaler, regs=None) -> np.ndarray:
        df_tmp = pd.DataFrame(mat, columns=feature_cols)
        if regs is not None:
            df_tmp["machine_state"] = regs
        return scaler.transform(df_tmp)

    # 1. Always-normal baseline
    zeros = np.zeros(len(va_eval["y"]), dtype=np.float64)
    results.append(_evaluate_scores(
        f"{exp_prefix}always_normal", dataset_name, "val", "always_normal",
        "unsupervised_naive", "none", [], train_pop_label, val_pop_label, {}, None,
        va_eval, zeros, "fixed_predict_0", 0.5, step_seconds, unit_label, 0.0, 0.0, 0.0,
        notes=["Majority accuracy floor (0% recall)."], forced_preds=np.zeros(len(va_eval["y"]), dtype=np.int64),
    ))

    # 2. Seeded random baselines (uniform score + prior-rate coin flip)
    rng = np.random.default_rng(RANDOM_SEED)
    rand_scores = rng.uniform(0.0, 1.0, size=len(va_eval["y"]))
    prior_rate = float(np.mean(tr_y_raw)) if tr_y_raw is not None else 0.0
    coin_preds = (rng.uniform(0.0, 1.0, size=len(va_eval["y"])) < prior_rate).astype(np.int64)
    results.append(_evaluate_scores(
        f"{exp_prefix}random_prior_coin_flip", dataset_name, "val", "random_prior_coin_flip",
        "unsupervised_naive", "none", [], train_pop_label, val_pop_label,
        {"seed": RANDOM_SEED, "train_pos_rate": round(prior_rate, 6)}, None,
        va_eval, rand_scores, "fixed_train_prior_rate", prior_rate, step_seconds, unit_label,
        0.0, 0.0, 0.0, notes=["No validation threshold tuning."], forced_preds=coin_preds,
    ))
    thr_rnd, _ = select_val_threshold_max_f1(
        va_eval["y"], rand_scores, va_eval["run_ids"], va_eval["segment_ids"],
        va_eval["timestamps"], step_seconds, unit_label,
    )
    results.append(_evaluate_scores(
        f"{exp_prefix}random_uniform_val_f1", dataset_name, "val", "random_uniform",
        "unsupervised_naive", "none", [], train_pop_label, val_pop_label,
        {"seed": RANDOM_SEED}, None, va_eval, rand_scores, "val_max_f1", thr_rnd,
        step_seconds, unit_label, 0.0, 0.0, 0.0,
        notes=["Shows F1/precision floor of an uninformative score under val threshold search."],
    ))

    # 3. Constant-mean reconstruction MSE (global MinMax train-normal)
    tr_norm_scaled = scale_matrix(tr_frame_L10["raw"][tr_frame_L10["y"] == 0], sc_mm)
    (mean_vec, tr_mse_p95), t_tr, m_tr = _measure_call(lambda: (
        np.mean(tr_norm_scaled, axis=0),
        float(np.percentile(np.mean((tr_norm_scaled - np.mean(tr_norm_scaled, axis=0)) ** 2, axis=1), 95)),
    ))
    def _infer_cmean():
        va_sc = scale_frame_raw(va_eval, sc_mm)
        return np.mean((va_sc - mean_vec) ** 2, axis=1)
    cmean_scores, t_inf, m_inf = _measure_call(_infer_cmean)
    results.append(_evaluate_scores(
        f"{exp_prefix}constant_mean_mse_p95", dataset_name, "val", "constant_mean_mse",
        "unsupervised", "raw_minmax_global", feature_cols, train_pop_label, val_pop_label,
        {"scaler": "minmax_global_normal_only"}, 1, va_eval, cmean_scores,
        "train_normal_p95", tr_mse_p95, step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf),
    ))
    thr_cm, _ = select_val_threshold_max_f1(
        va_eval["y"], cmean_scores, va_eval["run_ids"], va_eval["segment_ids"],
        va_eval["timestamps"], step_seconds, unit_label,
    )
    results.append(_evaluate_scores(
        f"{exp_prefix}constant_mean_mse_val_f1", dataset_name, "val", "constant_mean_mse",
        "unsupervised", "raw_minmax_global", feature_cols, train_pop_label, val_pop_label,
        {"scaler": "minmax_global_normal_only"}, 1, va_eval, cmean_scores,
        "val_max_f1", thr_cm, step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf),
    ))

    # 4. Train-normal min/max range detection (global)
    def _infer_oob():
        va_sc = scale_frame_raw(va_eval, sc_mm)
        return np.max(np.maximum(0.0, np.maximum(-va_sc, va_sc - 1.0)), axis=1)
    oob_scores, t_inf, m_inf = _measure_call(_infer_oob)
    results.append(_evaluate_scores(
        f"{exp_prefix}train_minmax_oob_zero", dataset_name, "val", "train_minmax_oob",
        "unsupervised", "raw_minmax_global", feature_cols, train_pop_label, val_pop_label,
        {"margin": 0.0}, 1, va_eval, oob_scores, "fixed_zero_margin", 0.0,
        step_seconds, unit_label, 0.0, t_inf, m_inf,
    ))
    thr_oob, _ = select_val_threshold_max_f1(
        va_eval["y"], oob_scores, va_eval["run_ids"], va_eval["segment_ids"],
        va_eval["timestamps"], step_seconds, unit_label,
    )
    results.append(_evaluate_scores(
        f"{exp_prefix}train_minmax_oob_val_f1", dataset_name, "val", "train_minmax_oob",
        "unsupervised", "raw_minmax_global", feature_cols, train_pop_label, val_pop_label,
        {"scaler": "minmax_global_normal_only"}, 1, va_eval, oob_scores, "val_max_f1", thr_oob,
        step_seconds, unit_label, 0.0, t_inf, m_inf,
    ))

    # 5. Regime-aware min/max range detection (only when machine_state exists)
    if has_regime:
        sc_reg = TrainFittedScaler(feature_cols, scaler_type="minmax", regime_mode="per_regime", regime_col="machine_state")
        sc_reg.fit(tr_raw_df, normal_mask=tr_norm_mask, split_name="train")
        def _infer_reg_oob():
            va_sc = scale_frame_raw(va_eval, sc_reg, with_regime=True)
            return np.max(np.maximum(0.0, np.maximum(-va_sc, va_sc - 1.0)), axis=1)
        roob_scores, t_inf, m_inf = _measure_call(_infer_reg_oob)
        results.append(_evaluate_scores(
            f"{exp_prefix}regime_minmax_oob_zero", dataset_name, "val", "regime_minmax_oob",
            "unsupervised", "raw_minmax_per_regime", feature_cols, train_pop_label, val_pop_label,
            {"regime_col": "machine_state", "margin": 0.0}, 1, va_eval, roob_scores,
            "fixed_zero_margin", 0.0, step_seconds, unit_label, 0.0, t_inf, m_inf,
        ))
        thr_roob, _ = select_val_threshold_max_f1(
            va_eval["y"], roob_scores, va_eval["run_ids"], va_eval["segment_ids"],
            va_eval["timestamps"], step_seconds, unit_label,
        )
        results.append(_evaluate_scores(
            f"{exp_prefix}regime_minmax_oob_val_f1", dataset_name, "val", "regime_minmax_oob",
            "unsupervised", "raw_minmax_per_regime", feature_cols, train_pop_label, val_pop_label,
            {"regime_col": "machine_state"}, 1, va_eval, roob_scores, "val_max_f1", thr_roob,
            step_seconds, unit_label, 0.0, t_inf, m_inf,
        ))

    # 6. Causal rolling std and lag-difference rate (scaled by global MinMax train-normal scale)
    scale_factors = np.asarray(sc_mm.get_config()["params"]["__global__"]["scale"], dtype=np.float32)

    # 6a. Max |dx/dt| across channels (accounts for actual elapsed dt!)
    tr_rate_norm = tr_frame_L10["abs_diff_rate"][tr_frame_L10["all_normal_window"]] * scale_factors
    tr_rate_score = np.max(tr_rate_norm, axis=1)
    rate_p95 = float(np.percentile(tr_rate_score, 95))
    va_rate_score = np.max(va_eval["abs_diff_rate"] * scale_factors, axis=1)
    results.append(_evaluate_scores(
        f"{exp_prefix}abs_diff_rate_p95", dataset_name, "val", "abs_diff_rate_max",
        "unsupervised", "scaled_dx_per_sec", feature_cols, train_pop_label, val_pop_label,
        {"dt_aware": True}, 2, va_eval, va_rate_score, "train_normal_p95", rate_p95,
        step_seconds, unit_label, 0.0, 0.0, 0.0,
    ))
    thr_rate, _ = select_val_threshold_max_f1(
        va_eval["y"], va_rate_score, va_eval["run_ids"], va_eval["segment_ids"],
        va_eval["timestamps"], step_seconds, unit_label,
    )
    results.append(_evaluate_scores(
        f"{exp_prefix}abs_diff_rate_val_f1", dataset_name, "val", "abs_diff_rate_max",
        "unsupervised", "scaled_dx_per_sec", feature_cols, train_pop_label, val_pop_label,
        {"dt_aware": True}, 2, va_eval, va_rate_score, "val_max_f1", thr_rate,
        step_seconds, unit_label, 0.0, 0.0, 0.0,
    ))

    # 6b. Negated min rolling std (catches flatlines) for L=10 and L=30 (if available)
    for w_len, tr_f, va_f in [(10, tr_frame_L10, va_frame_L10), (30, tr_frame_L30, va_frame_L30)]:
        if tr_f is None or va_f is None:
            continue
        tr_std_score = -np.min(tr_f["roll_std"][tr_f["all_normal_window"]] * scale_factors, axis=1)
        std_p95 = float(np.percentile(tr_std_score, 95))
        va_std_score = -np.min(va_f["roll_std"] * scale_factors, axis=1)
        results.append(_evaluate_scores(
            f"{exp_prefix}neg_min_roll_std_L{w_len}_p95", dataset_name, "val", "neg_min_rolling_std",
            "unsupervised", f"scaled_roll_std_L{w_len}", feature_cols, train_pop_label, val_pop_label,
            {"window_length": w_len}, w_len, va_f, va_std_score, "train_normal_p95", std_p95,
            step_seconds, unit_label, 0.0, 0.0, 0.0,
            notes=["Higher score means lower minimum channel variability (flatline detector)."],
        ))
        thr_std, _ = select_val_threshold_max_f1(
            va_f["y"], va_std_score, va_f["run_ids"], va_f["segment_ids"],
            va_f["timestamps"], step_seconds, unit_label,
        )
        results.append(_evaluate_scores(
            f"{exp_prefix}neg_min_roll_std_L{w_len}_val_f1", dataset_name, "val", "neg_min_rolling_std",
            "unsupervised", f"scaled_roll_std_L{w_len}", feature_cols, train_pop_label, val_pop_label,
            {"window_length": w_len}, w_len, va_f, va_std_score, "val_max_f1", thr_std,
            step_seconds, unit_label, 0.0, 0.0, 0.0,
        ))

    # 7. IsolationForest (raw + causal lag summary L=10 and L=30)
    tr_raw_norm_X = scale_matrix(tr_frame_L10["raw"][tr_frame_L10["y"] == 0], sc_mm)
    va_raw_X = scale_frame_raw(va_eval, sc_mm)

    def _fit_if(X_fit):
        clf = IsolationForest(n_estimators=200, random_state=RANDOM_SEED, n_jobs=1, contamination="auto")
        clf.fit(X_fit)
        return clf

    if_raw, t_tr, m_tr = _measure_call(lambda: _fit_if(tr_raw_norm_X))
    if_raw_tr_scores = -if_raw.decision_function(tr_raw_norm_X)
    if_raw_p95 = float(np.percentile(if_raw_tr_scores, 95))
    if_raw_scores, t_inf, m_inf = _measure_call(lambda: -if_raw.decision_function(va_raw_X))
    results.append(_evaluate_scores(
        f"{exp_prefix}iforest_raw_p95", dataset_name, "val", "isolation_forest_raw",
        "unsupervised", "raw_minmax_global", feature_cols, train_pop_label, val_pop_label,
        {"n_estimators": 200, "contamination": "auto", "random_state": RANDOM_SEED}, 1,
        va_eval, if_raw_scores, "train_normal_p95", if_raw_p95,
        step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf),
    ))
    thr_ifr, _ = select_val_threshold_max_f1(
        va_eval["y"], if_raw_scores, va_eval["run_ids"], va_eval["segment_ids"],
        va_eval["timestamps"], step_seconds, unit_label,
    )
    results.append(_evaluate_scores(
        f"{exp_prefix}iforest_raw_val_f1", dataset_name, "val", "isolation_forest_raw",
        "unsupervised", "raw_minmax_global", feature_cols, train_pop_label, val_pop_label,
        {"n_estimators": 200, "contamination": "auto", "random_state": RANDOM_SEED}, 1,
        va_eval, if_raw_scores, "val_max_f1", thr_ifr,
        step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf),
    ))

    for w_len, tr_f, va_f in [(10, tr_frame_L10, va_frame_L10), (30, tr_frame_L30, va_frame_L30)]:
        if tr_f is None or va_f is None:
            continue
        lag_names = (
            [f"{c}_raw" for c in feature_cols]
            + [f"{c}_rate" for c in feature_cols]
            + [f"{c}_rmean{w_len}" for c in feature_cols]
            + [f"{c}_rstd{w_len}" for c in feature_cols]
        )
        tr_lag_df = pd.DataFrame(tr_f["lag_summary"], columns=lag_names)
        va_lag_df = pd.DataFrame(va_f["lag_summary"], columns=lag_names)
        sc_lag = TrainFittedScaler(lag_names, scaler_type="standard", regime_mode="global")
        sc_lag.fit(tr_lag_df, normal_mask=tr_f["all_normal_window"], split_name="train")
        X_tr_lag = sc_lag.transform(tr_lag_df.iloc[np.flatnonzero(tr_f["all_normal_window"])])
        X_va_lag = sc_lag.transform(va_lag_df)

        if_lag, t_tr, m_tr = _measure_call(lambda: _fit_if(X_tr_lag))
        lag_p95 = float(np.percentile(-if_lag.decision_function(X_tr_lag), 95))
        if_lag_scores, t_inf, m_inf = _measure_call(lambda: -if_lag.decision_function(X_va_lag))
        results.append(_evaluate_scores(
            f"{exp_prefix}iforest_causal_L{w_len}_p95", dataset_name, "val", f"isolation_forest_causal_L{w_len}",
            "unsupervised", f"causal_lag_summary_L{w_len}_standard", lag_names, train_pop_label, val_pop_label,
            {"n_estimators": 200, "contamination": "auto", "random_state": RANDOM_SEED, "window_length": w_len},
            w_len, va_f, if_lag_scores, "train_normal_p95", lag_p95,
            step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf),
        ))
        thr_ifl, _ = select_val_threshold_max_f1(
            va_f["y"], if_lag_scores, va_f["run_ids"], va_f["segment_ids"],
            va_f["timestamps"], step_seconds, unit_label,
        )
        results.append(_evaluate_scores(
            f"{exp_prefix}iforest_causal_L{w_len}_val_f1", dataset_name, "val", f"isolation_forest_causal_L{w_len}",
            "unsupervised", f"causal_lag_summary_L{w_len}_standard", lag_names, train_pop_label, val_pop_label,
            {"n_estimators": 200, "contamination": "auto", "random_state": RANDOM_SEED, "window_length": w_len},
            w_len, va_f, if_lag_scores, "val_max_f1", thr_ifl,
            step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf),
        ))

    # 8. Standalone MLP (SUPERVISED — explicitly separated from unsupervised baselines!)
    if allow_supervised and tr_frame_L10["y"] is not None and len(np.unique(tr_frame_L10["y"])) == 2:
        for w_len, tr_f, va_f in [(10, tr_frame_L10, va_frame_L10), (30, tr_frame_L30, va_frame_L30)]:
            if tr_f is None or va_f is None or len(np.unique(tr_f["y"])) < 2:
                continue
            lag_names = (
                [f"{c}_raw" for c in feature_cols]
                + [f"{c}_rate" for c in feature_cols]
                + [f"{c}_rmean{w_len}" for c in feature_cols]
                + [f"{c}_rstd{w_len}" for c in feature_cols]
            )
            tr_lag_df = pd.DataFrame(tr_f["lag_summary"], columns=lag_names)
            va_lag_df = pd.DataFrame(va_f["lag_summary"], columns=lag_names)
            sc_sup = TrainFittedScaler(lag_names, scaler_type="standard", regime_mode="global")
            sc_sup.fit(tr_lag_df, normal_mask=None, split_name="train")
            X_tr_sup = sc_sup.transform(tr_lag_df)
            X_va_sup = sc_sup.transform(va_lag_df)
            y_tr_sup = tr_f["y"]

            def _fit_mlp():
                clf = MLPClassifier(
                    hidden_layer_sizes=(64, 32),
                    max_iter=200,
                    early_stopping=True,
                    n_iter_no_change=10,
                    random_state=RANDOM_SEED,
                )
                clf.fit(X_tr_sup, y_tr_sup)
                return clf

            mlp, t_tr, m_tr = _measure_call(_fit_mlp)
            param_count = int(sum(w.size for w in mlp.coefs_) + sum(b.size for b in mlp.intercepts_))
            mlp_scores, t_inf, m_inf = _measure_call(lambda: mlp.predict_proba(X_va_sup)[:, 1])
            results.append(_evaluate_scores(
                f"{exp_prefix}mlp_supervised_L{w_len}_p050", dataset_name, "val", f"standalone_mlp_L{w_len}",
                "supervised", f"causal_lag_summary_L{w_len}_standard", lag_names,
                f"{train_pop_label} (normal + anomaly labels)", val_pop_label,
                {"hidden_layer_sizes": [64, 32], "max_iter": 200, "early_stopping": True, "n_iter_": int(mlp.n_iter_), "random_state": RANDOM_SEED},
                w_len, va_f, mlp_scores, "fixed_prob_0.5", 0.5,
                step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf), param_count=param_count,
                notes=["Supervised non-graph reference; not directly comparable on supervision to unsupervised baselines."],
            ))
            thr_mlp, _ = select_val_threshold_max_f1(
                va_f["y"], mlp_scores, va_f["run_ids"], va_f["segment_ids"],
                va_f["timestamps"], step_seconds, unit_label,
            )
            results.append(_evaluate_scores(
                f"{exp_prefix}mlp_supervised_L{w_len}_val_f1", dataset_name, "val", f"standalone_mlp_L{w_len}",
                "supervised", f"causal_lag_summary_L{w_len}_standard", lag_names,
                f"{train_pop_label} (normal + anomaly labels)", val_pop_label,
                {"hidden_layer_sizes": [64, 32], "max_iter": 200, "early_stopping": True, "n_iter_": int(mlp.n_iter_), "random_state": RANDOM_SEED},
                w_len, va_f, mlp_scores, "val_max_f1", thr_mlp,
                step_seconds, unit_label, t_tr, t_inf, max(m_tr, m_inf), param_count=param_count,
                notes=["Supervised non-graph reference; not directly comparable on supervision to unsupervised baselines."],
            ))

    return results


def run_all() -> dict:
    all_results: List[dict] = []

    # --- A. sensor_data.csv (10-ch, train/val ONLY; diagnostic_test NOT evaluated) ---
    ds = load_sensor_dataset(SENSOR_CSV_PATH)
    s_splits = get_sensor_chronological_splits(len(ds.features))
    tr_a, tr_b = s_splits["train"]
    va_a, va_b = s_splits["val"]
    s_cols = list(SENSOR_FEATURES)

    tr_df = ds.features.iloc[tr_a:tr_b].reset_index(drop=True)
    va_df = ds.features.iloc[va_a:va_b].reset_index(drop=True)
    tr_ctx = ds.context.iloc[tr_a:tr_b].reset_index(drop=True)
    va_ctx = ds.context.iloc[va_a:va_b].reset_index(drop=True)
    tr_raw_with_reg = tr_df[s_cols].copy()
    tr_raw_with_reg["machine_state"] = tr_ctx["machine_state"].to_numpy()
    va_raw_with_reg = va_df[s_cols].copy()
    va_raw_with_reg["machine_state"] = va_ctx["machine_state"].to_numpy()
    tr_y = ds.y_timestamp[tr_a:tr_b]
    va_y = ds.y_timestamp[va_a:va_b]

    s_tr_10 = build_causal_tabular_frame(
        tr_df, tr_df["timestamp"], s_cols, SENSOR_EXPECTED_INTERVAL_SECONDS, 10,
        y_point=tr_y, run_id="sensor_train", regimes=tr_ctx["machine_state"].to_numpy(),
    )
    s_va_10 = filter_common_warmup(build_causal_tabular_frame(
        va_df, va_df["timestamp"], s_cols, SENSOR_EXPECTED_INTERVAL_SECONDS, 10,
        y_point=va_y, run_id="sensor_val", regimes=va_ctx["machine_state"].to_numpy(),
        fault_types=ds.fault_types.iloc[va_a:va_b].to_numpy(),
        per_sensor_labels=ds.per_sensor_labels.iloc[va_a:va_b].reset_index(drop=True),
    ), COMMON_WARMUP)

    s_tr_30 = build_causal_tabular_frame(
        tr_df, tr_df["timestamp"], s_cols, SENSOR_EXPECTED_INTERVAL_SECONDS, 30,
        y_point=tr_y, run_id="sensor_train", regimes=tr_ctx["machine_state"].to_numpy(),
    )
    s_va_30 = filter_common_warmup(build_causal_tabular_frame(
        va_df, va_df["timestamp"], s_cols, SENSOR_EXPECTED_INTERVAL_SECONDS, 30,
        y_point=va_y, run_id="sensor_val", regimes=va_ctx["machine_state"].to_numpy(),
        fault_types=ds.fault_types.iloc[va_a:va_b].to_numpy(),
        per_sensor_labels=ds.per_sensor_labels.iloc[va_a:va_b].reset_index(drop=True),
    ), COMMON_WARMUP)

    all_results.extend(_run_suite_on_frames(
        dataset_name="sensor_data_10ch",
        train_pop_label=f"train [0:{tr_b}] ({tr_b} rows, {int(np.sum(tr_y==0))} normal)",
        tr_frame_L10=s_tr_10, va_frame_L10=s_va_10,
        tr_frame_L30=s_tr_30, va_frame_L30=s_va_30,
        tr_raw_df=tr_raw_with_reg, va_raw_df=va_raw_with_reg,
        feature_cols=s_cols, step_seconds=SENSOR_EXPECTED_INTERVAL_SECONDS, unit_label="day",
        has_regime=True, tr_y_raw=tr_y, allow_supervised=True, exp_prefix="sensor__",
    ))

    # --- B. SKAB v0.9.0 primary (max_interval=2.0s, 14 train / 10 val; locked_test NOT loaded) ---
    skab_runs = load_skab_dataset(SKAB_DIR)
    validate_skab_split_partition(sorted(skab_runs.keys()), SKAB_FIXED_RUN_SPLIT)
    k_cols = list(SKAB_FEATURES)
    tr_ids = SKAB_FIXED_RUN_SPLIT["train"]
    va_ids = SKAB_FIXED_RUN_SPLIT["val"]

    def _build_skab_frames(run_ids, w_len, max_int):
        return concat_run_frames([
            build_causal_tabular_frame(
                skab_runs[rid].df, skab_runs[rid].df["datetime"], k_cols,
                SKAB_EXPECTED_INTERVAL_SECONDS, w_len, max_interval_seconds=max_int,
                y_point=skab_runs[rid].y_anomaly, run_id=rid,
            )
            for rid in run_ids
        ])

    k_tr_raw_df = pd.concat([skab_runs[r].df[k_cols] for r in tr_ids], ignore_index=True)
    k_va_raw_df = pd.concat([skab_runs[r].df[k_cols] for r in va_ids], ignore_index=True)
    k_tr_y_raw = np.concatenate([skab_runs[r].y_anomaly for r in tr_ids], axis=0)

    k_tr_10 = _build_skab_frames(tr_ids, 10, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS)
    k_va_10 = filter_common_warmup(_build_skab_frames(va_ids, 10, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS), COMMON_WARMUP)
    k_tr_30 = _build_skab_frames(tr_ids, 30, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS)
    k_va_30 = filter_common_warmup(_build_skab_frames(va_ids, 30, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS), COMMON_WARMUP)

    all_results.extend(_run_suite_on_frames(
        dataset_name="skab_v0.9_dt_le_2s",
        train_pop_label=f"14 train runs ({len(k_tr_raw_df)} rows, {int(np.sum(k_tr_y_raw==0))} normal)",
        tr_frame_L10=k_tr_10, va_frame_L10=k_va_10,
        tr_frame_L30=k_tr_30, va_frame_L30=k_va_30,
        tr_raw_df=k_tr_raw_df, va_raw_df=k_va_raw_df,
        feature_cols=k_cols, step_seconds=SKAB_EXPECTED_INTERVAL_SECONDS, unit_label="hour",
        has_regime=False, tr_y_raw=k_tr_y_raw, allow_supervised=True, exp_prefix="skab__",
    ))

    # --- C. SKAB Ablation 1: anomaly-free.csv-only training (same 9,918 val timestamps!) ---
    af_id = ["anomaly-free/anomaly-free.csv"]
    af_raw_df = skab_runs[af_id[0]].df[k_cols].reset_index(drop=True)
    af_y_raw = skab_runs[af_id[0]].y_anomaly
    af_tr_10 = _build_skab_frames(af_id, 10, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS)
    af_tr_30 = _build_skab_frames(af_id, 30, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS)

    all_results.extend(_run_suite_on_frames(
        dataset_name="skab_v0.9_anomaly_free_only_ablation",
        train_pop_label=f"anomaly-free.csv only ({len(af_raw_df)} normal rows)",
        tr_frame_L10=af_tr_10, va_frame_L10=k_va_10,
        tr_frame_L30=af_tr_30, va_frame_L30=k_va_30,
        tr_raw_df=af_raw_df, va_raw_df=k_va_raw_df,
        feature_cols=k_cols, step_seconds=SKAB_EXPECTED_INTERVAL_SECONDS, unit_label="hour",
        has_regime=False, tr_y_raw=af_y_raw, allow_supervised=False, exp_prefix="skab_af__",
    ))

    # --- D. SKAB Ablation 2: strict 1.0s vs <=2.0s at L=10 (common_warmup=10) ---
    k_tr_10_s1 = _build_skab_frames(tr_ids, 10, None)
    k_va_10_s1 = filter_common_warmup(_build_skab_frames(va_ids, 10, None), 10)
    all_results.extend(_run_suite_on_frames(
        dataset_name="skab_v0.9_strict_1s_L10_ablation",
        train_pop_label=f"14 train runs strict 1.0s ({len(k_tr_10_s1['y'])} L=10 pts)",
        tr_frame_L10=k_tr_10_s1, va_frame_L10=k_va_10_s1,
        tr_frame_L30=None, va_frame_L30=None,
        tr_raw_df=k_tr_raw_df, va_raw_df=k_va_raw_df,
        feature_cols=k_cols, step_seconds=SKAB_EXPECTED_INTERVAL_SECONDS, unit_label="hour",
        has_regime=False, tr_y_raw=k_tr_y_raw, allow_supervised=True, exp_prefix="skab_strict1s__",
    ))

    payload = {
        "phase": "2B_baseline_evaluation",
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "random_seed": RANDOM_SEED,
        "common_warmup": COMMON_WARMUP,
        "locked_test_evaluated": False,
        "diagnostic_test_evaluated": False,
        "pre_registered_threshold_rule": (
            "Structural/train_normal_p95 reported directly; continuous anomaly scores also evaluated "
            "with val max unadjusted F1 (ties: higher precision, fewer false-alert episodes)."
        ),
        "total_runs": len(all_results),
        "results": all_results,
    }
    os.makedirs(RESULTS_DIR, exist_ok=True)
    out_path = os.path.join(RESULTS_DIR, "baseline_results.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"Wrote {out_path} ({len(all_results)} baseline evaluation records)")
    return payload


if __name__ == "__main__":
    run_all()
