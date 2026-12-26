"""Local per-component anomaly detection baselines on virtual_factory_v1 (train/val only).

Strictly refuses locked_test via `load_development_split()`.
Fits all normal-only detectors and scalers exclusively on clean normal training
runs (normal_steady + regime_transition; zero fault steps, zero recovery steps).
Evaluates every detector on identical COMMON_WARMUP_STEPS = 60 timestamps.
"""

import json
from pathlib import Path
import sys
import time
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import psutil
from sklearn.ensemble import IsolationForest

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "ai-service" / "experiments"
if str(EXPERIMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENTS_DIR))

from metrics import (
    bootstrap_paired_metric_diff_ci,
    compute_event_metrics,
    compute_point_metrics,
    select_threshold_fpr_budget,
)
from preprocessing import TrainFittedScaler
from virtual_factory.dataset_builder import (
    COMMON_WARMUP_STEPS,
    COMPONENT_SENSOR_ALLOWLIST,
    PRIMARY_LABEL_RULE,
    REGIME_CATEGORIES,
    SENSITIVITY_LABEL_RULES,
    build_component_feature_matrix,
    build_split_plan,
    compute_component_step_labels,
    load_development_split,
)
from virtual_factory.process_simulator import COMPONENT_SCHEMA, OpenFeedCoolingSimulator

RESULTS_PATH = EXPERIMENTS_DIR / "results" / "virtual_factory_baseline_results.json"
ROLLING_WINDOW = 20
RANDOM_SEED = 42


def _causal_diff_within_runs(df: pd.DataFrame, run_ids: np.ndarray, cols: List[str]) -> np.ndarray:
    """Compute strictly causal 1-step residual x_t - x_{t-1} within each run_id."""
    vals = df[cols].to_numpy(dtype=np.float64)
    out = np.zeros_like(vals)
    # Use pandas groupby shift? Loop over contiguous run slices for speed and clarity.
    starts = np.r_[0, np.flatnonzero(run_ids[1:] != run_ids[:-1]) + 1]
    ends = np.r_[starts[1:], len(run_ids)]
    for s, e in zip(starts, ends):
        if e - s > 1:
            out[s + 1 : e] = vals[s + 1 : e] - vals[s : e - 1]
    return out


def _causal_rolling_mean_residual(
    df: pd.DataFrame,
    run_ids: np.ndarray,
    cols: List[str],
    window: int = ROLLING_WINDOW,
) -> np.ndarray:
    """Compute x_t - mean(x_{t-window..t-1}) strictly within each run_id."""
    vals = df[cols].to_numpy(dtype=np.float64)
    out = np.zeros_like(vals)
    starts = np.r_[0, np.flatnonzero(run_ids[1:] != run_ids[:-1]) + 1]
    ends = np.r_[starts[1:], len(run_ids)]
    for s, e in zip(starts, ends):
        seg = vals[s:e]
        csum = np.vstack([np.zeros((1, seg.shape[1])), np.cumsum(seg, axis=0)])
        for i in range(1, len(seg)):
            lo = max(0, i - window)
            past_mean = (csum[i] - csum[lo]) / float(i - lo)
            out[s + i] = seg[i] - past_mean
    return out


def _fit_minmax_bounds(X: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    lo = np.min(X, axis=0)
    hi = np.max(X, axis=0)
    span = np.where((hi - lo) > 1e-9, hi - lo, 1.0)
    return lo, hi, span


def _minmax_oob_score(X: np.ndarray, lo: np.ndarray, hi: np.ndarray, span: np.ndarray) -> np.ndarray:
    below = np.maximum(0.0, (lo - X) / span)
    above = np.maximum(0.0, (X - hi) / span)
    return np.max(np.maximum(below, above), axis=1)


def _round_metrics(pm: dict) -> dict:
    keep = (
        "n_total", "n_pos", "n_neg", "tp", "fp", "tn", "fn",
        "accuracy", "balanced_accuracy", "precision", "recall", "f1",
        "specificity", "fpr", "roc_auc", "average_precision",
    )
    out = {}
    for k in keep:
        v = pm.get(k)
        out[k] = round(float(v), 5) if isinstance(v, float) else v
    return out


def _round_event(em: dict) -> dict:
    keep = (
        "n_events", "detected_events", "missed_events", "event_detection_rate",
        "median_delay_steps", "median_delay_seconds", "mean_delay_seconds",
        "n_false_alert_episodes", "false_alert_episodes_per_unit", "unit_label",
        "fp_normal_time_pct", "alert_fraction", "continuous_alarm_warning",
    )
    out = {}
    for k in keep:
        v = em.get(k)
        out[k] = round(float(v), 5) if isinstance(v, float) else v
    return out


def _check_metadata_perturbation_invariance(train_df: pd.DataFrame) -> bool:
    """Confirm mutating metadata columns has zero effect on allowlisted features or scaler."""
    cid = "C2"
    x1, cols1 = build_component_feature_matrix(train_df.iloc[:1200], cid, include_context=True)
    perturbed = train_df.iloc[:1200].copy()
    perturbed["run_id"] = "fake_run_xyz"
    perturbed["incident_id"] = "INC_LEAK"
    perturbed["fault_type"] = "bearing_wear"
    perturbed["origin_component"] = "C2"
    x2, cols2 = build_component_feature_matrix(perturbed, cid, include_context=True)
    if cols1 != cols2 or not np.array_equal(x1.to_numpy(), x2.to_numpy()):
        return False
    s1 = TrainFittedScaler(cols1, scaler_type="standard").fit(x1, split_name="train").get_config()
    s2 = TrainFittedScaler(cols2, scaler_type="standard").fit(x2, split_name="train").get_config()
    return s1 == s2


def _run_labeling_sensitivity_check(val_gt: dict) -> List[dict]:
    """Compare affected-label positive rates across 4 reasonable thresholds on val."""
    # Rebuild paired runs strictly for val (seeds 2000..2099; locked_test untouched!)
    plan_by_id = {sp["run_id"]: sp for sp in build_split_plan("val")}
    faulted_pairs = []
    for r in val_gt["runs"]:
        if not r["incidents"]:
            continue
        sp = plan_by_id[r["run_id"]]
        rf = OpenFeedCoolingSimulator(
            seed=sp["seed"],
            dt_s=sp["dt_s"],
            initial_regime=sp["initial_regime"],
            regime_schedule=sp["regime_schedule"],
            faults=sp["faults"],
            base_ambient_c=sp["base_ambient_c"],
        ).simulate_run(sp["duration_s"], sp["run_id"], sp["scenario_id"], split_role="val")
        rc = OpenFeedCoolingSimulator(
            seed=sp["seed"],
            dt_s=sp["dt_s"],
            initial_regime=sp["initial_regime"],
            regime_schedule=sp["regime_schedule"],
            faults=[],
            base_ambient_c=sp["base_ambient_c"],
        ).simulate_run(sp["duration_s"], f"{sp['run_id']}_c", sp["scenario_id"], split_role="val")
        faulted_pairs.append((rf, rc))

    total_component_steps = len(val_gt["runs"]) * 600 * len(COMPONENT_SCHEMA)
    rows = []
    for rule in SENSITIVITY_LABEL_RULES:
        pos_steps = 0
        affected_comp_runs = 0
        per_comp_pos = {cid: 0 for cid in COMPONENT_SCHEMA}
        for rf, rc in faulted_pairs:
            csum, cmasks = compute_component_step_labels(rf, rc, rule=rule)
            for cid in COMPONENT_SCHEMA:
                c_pos = int(np.sum(cmasks[f"{cid}_affected"]))
                per_comp_pos[cid] += c_pos
                pos_steps += c_pos
                if csum[cid]["affected"]:
                    affected_comp_runs += 1
        rows.append({
            "rule": rule,
            "total_affected_component_steps": pos_steps,
            "pooled_affected_fraction": round(pos_steps / float(total_component_steps), 5),
            "affected_component_run_pairs": affected_comp_runs,
            "per_component_positive_steps": per_comp_pos,
        })
    return rows


def _scenario_and_origin_slice(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    y_origin: np.ndarray,
    y_recovery: np.ndarray,
    y_glitch: np.ndarray,
    run_scenarios: np.ndarray,
) -> dict:
    # Origin vs affected recall
    origin_pos = y_origin == 1
    rec_pos = y_recovery == 1
    gl_pos = y_glitch == 1
    slices = {
        "origin_active_steps": int(np.sum(origin_pos)),
        "origin_active_recall": round(float(np.mean(y_pred[origin_pos] == 1)), 5) if np.any(origin_pos) else None,
        "affected_non_origin_steps": int(np.sum((y_true == 1) & (~origin_pos))),
        "affected_non_origin_recall": round(float(np.mean(y_pred[(y_true == 1) & (~origin_pos)] == 1)), 5) if np.any((y_true == 1) & (~origin_pos)) else None,
        "recovery_steps": int(np.sum(rec_pos)),
        "recovery_alert_rate": round(float(np.mean(y_pred[rec_pos] == 1)), 5) if np.any(rec_pos) else None,
        "glitch_steps": int(np.sum(gl_pos)),
        "glitch_recall": round(float(np.mean(y_pred[gl_pos] == 1)), 5) if np.any(gl_pos) else None,
        "by_scenario": {},
    }
    for scen in sorted(set(run_scenarios.tolist())):
        m = run_scenarios == scen
        n_pos = int(np.sum(y_true[m] == 1))
        n_neg = int(np.sum(y_true[m] == 0))
        slices["by_scenario"][scen] = {
            "n_steps": int(np.sum(m)),
            "n_pos": n_pos,
            "n_neg": n_neg,
            "recall": round(float(np.mean(y_pred[m & (y_true == 1)] == 1)), 5) if n_pos > 0 else None,
            "fpr": round(float(np.mean(y_pred[m & (y_true == 0)] == 1)), 5) if n_neg > 0 else None,
        }
    return slices


def main() -> None:
    t0 = time.perf_counter()
    proc = psutil.Process()

    tr_tel, tr_lab, tr_gt = load_development_split("train")
    va_tel, va_lab, va_gt = load_development_split("val")

    leakage_invariance_ok = _check_metadata_perturbation_invariance(tr_tel)
    if not leakage_invariance_ok:
        raise RuntimeError("Metadata perturbation leakage check failed!")

    # Map run_id -> scenario_id
    tr_scen_map = {r["run_id"]: r["scenario_id"] for r in tr_gt["runs"]}
    va_scen_map = {r["run_id"]: r["scenario_id"] for r in va_gt["runs"]}
    tr_run_ids = tr_tel["run_id"].to_numpy()
    va_run_ids = va_tel["run_id"].to_numpy()
    va_ts = va_tel["timestamp_s"].to_numpy(dtype=np.float64)
    va_iso_ts = pd.to_datetime(va_tel["iso_timestamp"], utc=True).to_numpy()
    va_scen_arr = np.array([va_scen_map[rid] for rid in va_run_ids], dtype=object)

    # Normal-only training mask: ONLY clean normal runs (zero fault, zero recovery!)
    tr_is_clean_run = np.array([tr_scen_map[rid] in ("normal_steady", "regime_transition") for rid in tr_run_ids], dtype=bool)
    assert int(tr_lab.loc[tr_is_clean_run, "is_any_fault_injected"].sum()) == 0
    assert int(tr_lab.loc[tr_is_clean_run, "is_any_recovery"].sum()) == 0
    for cid in COMPONENT_SCHEMA:
        assert int(tr_lab.loc[tr_is_clean_run, f"{cid}_affected"].sum()) == 0

    # Common warm-up scoring mask (identical timestamps across every detector)
    va_eval_mask = va_ts >= float(COMMON_WARMUP_STEPS)
    tr_fit_warm_mask = tr_is_clean_run & (tr_tel["timestamp_s"].to_numpy(dtype=np.float64) >= float(ROLLING_WINDOW))

    # Label sensitivity check on val
    sensitivity = _run_labeling_sensitivity_check(va_gt)

    model_names = [
        "always_normal",
        "minmax_oob",
        "regime_minmax_oob",
        "constant_mean_mse",
        "causal_persistence",
        "causal_rolling_mean",
        "isolation_forest",
    ]

    # Store pooled arrays for combined metrics + paired run-level bootstrap
    pooled_y_true: List[np.ndarray] = []
    pooled_y_origin: List[np.ndarray] = []
    pooled_y_recovery: List[np.ndarray] = []
    pooled_y_glitch: List[np.ndarray] = []
    pooled_run_ids: List[np.ndarray] = []
    pooled_comp_run_ids: List[np.ndarray] = []
    pooled_ts: List[np.ndarray] = []
    pooled_iso_ts: List[np.ndarray] = []
    pooled_scen: List[np.ndarray] = []
    pooled_scores: Dict[str, List[np.ndarray]] = {m: [] for m in model_names}
    pooled_preds_fixed: Dict[str, List[np.ndarray]] = {m: [] for m in model_names}

    per_component_results: Dict[str, dict] = {}
    timings_s: Dict[str, float] = {m: 0.0 for m in model_names}

    for cid in COMPONENT_SCHEMA:
        sensor_cols = list(COMPONENT_SENSOR_ALLOWLIST[cid])
        X_tr_sens_df, _ = build_component_feature_matrix(tr_tel, cid, include_context=False)
        X_va_sens_df, _ = build_component_feature_matrix(va_tel, cid, include_context=False)
        X_tr_ctx_df, ctx_cols = build_component_feature_matrix(tr_tel, cid, include_context=True)
        X_va_ctx_df, _ = build_component_feature_matrix(va_tel, cid, include_context=True)

        # Arrays for fitting strictly on clean normal training runs
        X_tr_sens = X_tr_sens_df.to_numpy(dtype=np.float64)
        X_va_sens = X_va_sens_df.to_numpy(dtype=np.float64)
        tr_reg = tr_tel["regime_command"].astype(str).to_numpy()
        va_reg = va_tel["regime_command"].astype(str).to_numpy()

        # Validation targets on common warm-up
        yt = va_lab[f"{cid}_affected"].to_numpy(dtype=np.int64)[va_eval_mask]
        yo = va_lab[f"{cid}_origin"].to_numpy(dtype=np.int64)[va_eval_mask]
        yr = va_lab[f"{cid}_recovery"].to_numpy(dtype=np.int64)[va_eval_mask]
        yg = va_lab[f"{cid}_glitch"].to_numpy(dtype=np.int64)[va_eval_mask]
        v_rids = va_run_ids[va_eval_mask]
        v_crids = np.array([f"{cid}__{r}" for r in v_rids], dtype=object)
        v_ts = va_ts[va_eval_mask]
        v_iso = va_iso_ts[va_eval_mask]
        v_sc = va_scen_arr[va_eval_mask]

        pooled_y_true.append(yt)
        pooled_y_origin.append(yo)
        pooled_y_recovery.append(yr)
        pooled_y_glitch.append(yg)
        pooled_run_ids.append(v_rids)
        pooled_comp_run_ids.append(v_crids)
        pooled_ts.append(v_ts)
        pooled_iso_ts.append(v_iso)
        pooled_scen.append(v_sc)

        comp_models: Dict[str, dict] = {}

        # 1. Always-normal
        mt0 = time.perf_counter()
        sc_an = np.zeros(len(yt), dtype=np.float64)
        yp_an = np.zeros(len(yt), dtype=np.int64)
        timings_s["always_normal"] += time.perf_counter() - mt0
        comp_models["always_normal"] = (sc_an, yp_an, 0.0, "fixed_zero", sensor_cols, {})

        # 2. Raw train-normal min/max OOB
        mt0 = time.perf_counter()
        lo, hi, span = _fit_minmax_bounds(X_tr_sens[tr_is_clean_run])
        sc_mm = _minmax_oob_score(X_va_sens[va_eval_mask], lo, hi, span)
        yp_mm = (sc_mm > 0.0).astype(np.int64)
        timings_s["minmax_oob"] += time.perf_counter() - mt0
        comp_models["minmax_oob"] = (sc_mm, yp_mm, 0.0, "structural_oob_0", sensor_cols, {})

        # 3. Regime-aware train-normal min/max OOB
        mt0 = time.perf_counter()
        reg_bounds = {}
        for rname in REGIME_CATEGORIES:
            rmask = tr_is_clean_run & (tr_reg == rname)
            reg_bounds[rname] = _fit_minmax_bounds(X_tr_sens[rmask])
        sc_rmm_all = np.zeros(len(va_tel), dtype=np.float64)
        for rname in REGIME_CATEGORIES:
            vmask = va_reg == rname
            rlo, rhi, rspan = reg_bounds[rname]
            sc_rmm_all[vmask] = _minmax_oob_score(X_va_sens[vmask], rlo, rhi, rspan)
        sc_rmm = sc_rmm_all[va_eval_mask]
        yp_rmm = (sc_rmm > 0.0).astype(np.int64)
        timings_s["regime_minmax_oob"] += time.perf_counter() - mt0
        comp_models["regime_minmax_oob"] = (sc_rmm, yp_rmm, 0.0, "structural_oob_0", sensor_cols + ["regime_command"], {})

        # 4. Constant-mean standardized MSE
        mt0 = time.perf_counter()
        std_scaler = TrainFittedScaler(sensor_cols, scaler_type="standard").fit(
            X_tr_sens_df, normal_mask=tr_is_clean_run, split_name="train"
        )
        Z_tr = std_scaler.transform(X_tr_sens_df)[tr_is_clean_run].astype(np.float64)
        Z_va = std_scaler.transform(X_va_sens_df)[va_eval_mask].astype(np.float64)
        tr_sc_cm = np.mean(Z_tr ** 2, axis=1)
        thr_cm = float(np.quantile(tr_sc_cm, 0.99))
        sc_cm = np.mean(Z_va ** 2, axis=1)
        yp_cm = (sc_cm > thr_cm).astype(np.int64)
        timings_s["constant_mean_mse"] += time.perf_counter() - mt0
        comp_models["constant_mean_mse"] = (sc_cm, yp_cm, thr_cm, "train_normal_p99", sensor_cols, {})

        # 5. Causal 1-step persistence residual
        mt0 = time.perf_counter()
        d_tr = _causal_diff_within_runs(tr_tel, tr_run_ids, sensor_cols)[tr_fit_warm_mask]
        d_va = _causal_diff_within_runs(va_tel, va_run_ids, sensor_cols)[va_eval_mask]
        d_std = np.where(np.std(d_tr, axis=0) > 1e-9, np.std(d_tr, axis=0), 1.0)
        tr_sc_cp = np.mean((d_tr / d_std) ** 2, axis=1)
        thr_cp = float(np.quantile(tr_sc_cp, 0.99))
        sc_cp = np.mean((d_va / d_std) ** 2, axis=1)
        yp_cp = (sc_cp > thr_cp).astype(np.int64)
        timings_s["causal_persistence"] += time.perf_counter() - mt0
        comp_models["causal_persistence"] = (sc_cp, yp_cp, thr_cp, "train_normal_p99", sensor_cols, {})

        # 6. Causal rolling-mean residual (W=20s)
        mt0 = time.perf_counter()
        rm_tr = _causal_rolling_mean_residual(tr_tel, tr_run_ids, sensor_cols, ROLLING_WINDOW)[tr_fit_warm_mask]
        rm_va = _causal_rolling_mean_residual(va_tel, va_run_ids, sensor_cols, ROLLING_WINDOW)[va_eval_mask]
        rm_std = np.where(np.std(rm_tr, axis=0) > 1e-9, np.std(rm_tr, axis=0), 1.0)
        tr_sc_rm = np.mean((rm_tr / rm_std) ** 2, axis=1)
        thr_rm = float(np.quantile(tr_sc_rm, 0.99))
        sc_rm = np.mean((rm_va / rm_std) ** 2, axis=1)
        yp_rm = (sc_rm > thr_rm).astype(np.int64)
        timings_s["causal_rolling_mean"] += time.perf_counter() - mt0
        comp_models["causal_rolling_mean"] = (sc_rm, yp_rm, thr_rm, "train_normal_p99", sensor_cols, {})

        # 7. IsolationForest on scaled sensors + observable context
        mt0 = time.perf_counter()
        ctx_scaler = TrainFittedScaler(ctx_cols, scaler_type="standard").fit(
            X_tr_ctx_df, normal_mask=tr_is_clean_run, split_name="train"
        )
        Xc_tr = ctx_scaler.transform(X_tr_ctx_df)[tr_is_clean_run]
        Xc_va = ctx_scaler.transform(X_va_ctx_df)[va_eval_mask]
        iso = IsolationForest(n_estimators=100, random_state=RANDOM_SEED, contamination="auto", n_jobs=1)
        iso.fit(Xc_tr)
        tr_sc_iso = -iso.decision_function(Xc_tr)
        thr_iso = float(np.quantile(tr_sc_iso, 0.99))
        sc_iso = -iso.decision_function(Xc_va)
        yp_iso = (sc_iso > thr_iso).astype(np.int64)
        timings_s["isolation_forest"] += time.perf_counter() - mt0
        comp_models["isolation_forest"] = (sc_iso, yp_iso, thr_iso, "train_normal_p99", ctx_cols, {})

        # Collect metrics per model for this component
        comp_out = {
            "sensor_count": len(sensor_cols),
            "sensors": sensor_cols,
            "train_normal_fit_rows": int(np.sum(tr_is_clean_run)),
            "val_scored_rows": int(len(yt)),
            "val_positive_affected_rows": int(np.sum(yt == 1)),
            "val_origin_active_rows": int(np.sum(yo == 1)),
            "val_recovery_rows": int(np.sum(yr == 1)),
            "val_glitch_rows": int(np.sum(yg == 1)),
            "coverage_ratio": round(float(len(yt)) / float(len(va_tel)), 4),
            "models": {},
        }
        for mname in model_names:
            sc, yp, thr, thr_rule, feats, _ = comp_models[mname]
            pooled_scores[mname].append(sc)
            pooled_preds_fixed[mname].append(yp)

            pm = compute_point_metrics(yt, yp, y_score=sc if mname != "always_normal" else None)
            em = compute_event_metrics(yt, yp, step_seconds=1.0, unit_label="hour", run_ids=v_crids, timestamps=v_iso)
            sl = _scenario_and_origin_slice(yt, yp, yo, yr, yg, v_sc)

            # Predefined validation FPR budgets (1%, 5%) for continuous detectors
            fpr_ops = {}
            if mname != "always_normal":
                for b in (0.01, 0.05):
                    op = select_threshold_fpr_budget(yt, sc, max_fpr=b)
                    if op.get("status") == "ok":
                        fpr_ops[f"fpr_{int(b*100)}pct"] = {
                            "status": "ok",
                            "threshold": round(float(op["threshold"]), 6),
                            "point_metrics": _round_metrics(op["point_metrics"]),
                        }
                    else:
                        fpr_ops[f"fpr_{int(b*100)}pct"] = {"status": op.get("status"), "reason": op.get("reason")}

            comp_out["models"][mname] = {
                "features": feats,
                "threshold_rule": thr_rule,
                "threshold_value": round(float(thr), 6),
                "point_metrics": _round_metrics(pm),
                "event_metrics": _round_event(em),
                "fpr_budget_operating_points": fpr_ops,
                "slices": sl,
            }
        per_component_results[cid] = comp_out
        print(f"Finished {cid}: pos={int(np.sum(yt==1))}/{len(yt)}")

    # Pooled metrics across all 6 components (component-step observations)
    py_t = np.concatenate(pooled_y_true)
    py_o = np.concatenate(pooled_y_origin)
    py_r = np.concatenate(pooled_y_recovery)
    py_g = np.concatenate(pooled_y_glitch)
    p_rids = np.concatenate(pooled_run_ids)
    p_crids = np.concatenate(pooled_comp_run_ids)
    p_ts = np.concatenate(pooled_ts)
    p_iso = np.concatenate(pooled_iso_ts)
    p_sc = np.concatenate(pooled_scen)

    pooled_summary = {}
    for mname in model_names:
        sc = np.concatenate(pooled_scores[mname])
        yp = np.concatenate(pooled_preds_fixed[mname])
        pm = compute_point_metrics(py_t, yp, y_score=sc if mname != "always_normal" else None)
        em = compute_event_metrics(py_t, yp, step_seconds=1.0, unit_label="hour", run_ids=p_crids, timestamps=p_iso)
        sl = _scenario_and_origin_slice(py_t, yp, py_o, py_r, py_g, p_sc)
        pooled_summary[mname] = {
            "total_fit_eval_seconds": round(timings_s[mname], 3),
            "point_metrics": _round_metrics(pm),
            "event_metrics": _round_event(em),
            "slices": sl,
        }

    # Paired run-level bootstrap 95% CIs across the 100 independent validation runs
    bootstrap = {
        "isolation_forest_vs_regime_minmax_oob_f1": bootstrap_paired_metric_diff_ci(
            py_t,
            np.concatenate(pooled_preds_fixed["isolation_forest"]),
            np.concatenate(pooled_preds_fixed["regime_minmax_oob"]),
            block_ids=p_rids,
            metric="f1",
            n_boot=1000,
            seed=RANDOM_SEED,
        ),
        "isolation_forest_vs_regime_minmax_oob_bal_acc": bootstrap_paired_metric_diff_ci(
            py_t,
            np.concatenate(pooled_preds_fixed["isolation_forest"]),
            np.concatenate(pooled_preds_fixed["regime_minmax_oob"]),
            block_ids=p_rids,
            metric="balanced_accuracy",
            n_boot=1000,
            seed=RANDOM_SEED,
        ),
        "causal_rolling_mean_vs_minmax_oob_f1": bootstrap_paired_metric_diff_ci(
            py_t,
            np.concatenate(pooled_preds_fixed["causal_rolling_mean"]),
            np.concatenate(pooled_preds_fixed["minmax_oob"]),
            block_ids=p_rids,
            metric="f1",
            n_boot=1000,
            seed=RANDOM_SEED,
        ),
        "regime_minmax_oob_vs_minmax_oob_f1": bootstrap_paired_metric_diff_ci(
            py_t,
            np.concatenate(pooled_preds_fixed["regime_minmax_oob"]),
            np.concatenate(pooled_preds_fixed["minmax_oob"]),
            block_ids=p_rids,
            metric="f1",
            n_boot=1000,
            seed=RANDOM_SEED,
        ),
    }

    total_runtime_s = round(time.perf_counter() - t0, 3)
    rss_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)

    payload = {
        "schema_version": "1.0",
        "dataset_version": "virtual_factory_v1",
        "split_evaluated": "val",
        "locked_test_touched": False,
        "primary_label_rule": PRIMARY_LABEL_RULE,
        "common_warmup_steps": COMMON_WARMUP_STEPS,
        "rolling_window_steps": ROLLING_WINDOW,
        "train_runs_total": len(tr_gt["runs"]),
        "train_clean_normal_runs_used_for_fit": 35,
        "train_clean_normal_rows_per_component": int(np.sum(tr_is_clean_run)),
        "val_runs_total": len(va_gt["runs"]),
        "val_scored_rows_per_component": int(np.sum(va_eval_mask)),
        "pooled_component_step_rows": int(len(py_t)),
        "metadata_perturbation_invariance_ok": bool(leakage_invariance_ok),
        "resources": {
            "total_runtime_seconds": total_runtime_s,
            "peak_process_rss_mb": rss_mb,
            "per_model_seconds": {k: round(v, 3) for k, v in timings_s.items()},
        },
        "label_sensitivity_val": sensitivity,
        "pooled_results": pooled_summary,
        "paired_run_bootstrap_95ci": bootstrap,
        "per_component_results": per_component_results,
    }
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("\n=== POOLED VALIDATION RESULTS (6 components x 54,000 rows = 324,000) ===")
    for mname in model_names:
        pm = pooled_summary[mname]["point_metrics"]
        em = pooled_summary[mname]["event_metrics"]
        sl = pooled_summary[mname]["slices"]
        print(
            f"{mname:20s} | acc={pm['accuracy']:.4f} bal={pm['balanced_accuracy']:.4f} "
            f"P={pm['precision']} R={pm['recall']:.4f} F1={pm['f1']} "
            f"ROC={pm['roc_auc']} AP={pm['average_precision']} "
            f"FPR={pm['fpr']:.4f} EvR={em['event_detection_rate']} "
            f"RegFPR={sl['by_scenario']['regime_transition']['fpr']:.4f} "
            f"OrigR={sl['origin_active_recall']} RecR={sl['recovery_alert_rate']} "
            f"GlitchR={sl['glitch_recall']}"
        )
    print(f"\nRuntime: {total_runtime_s}s | RSS: {rss_mb} MB | Saved: {RESULTS_PATH}")


if __name__ == "__main__":
    main()
