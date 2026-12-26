"""Point-level, event-level, and slice-based evaluation metrics (no point adjustment)."""

from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
from sklearn.metrics import (
    auc,
    average_precision_score,
    precision_recall_curve,
    roc_auc_score,
)


def _safe_div(num: float, den: float) -> Optional[float]:
    if den == 0:
        return None
    return float(num) / float(den)


def extract_events(binary_mask: Sequence[int]) -> List[Tuple[int, int]]:
    """Return half-open ``(start, end)`` index pairs for maximal runs of value 1."""
    arr = np.asarray(binary_mask, dtype=np.int64)
    if arr.ndim != 1:
        raise ValueError("binary_mask must be 1D")
    if arr.size == 0:
        return []
    padded = np.concatenate([[0], (arr != 0).astype(np.int64), [0]])
    diffs = np.diff(padded)
    starts = np.where(diffs == 1)[0]
    ends = np.where(diffs == -1)[0]
    return [(int(s), int(e)) for s, e in zip(starts, ends)]


def compute_point_metrics(
    y_true: Sequence[int],
    y_pred: Sequence[int],
    y_score: Optional[Sequence[float]] = None,
) -> dict:
    """Compute unadjusted point-level classification and ranking metrics.

    Point adjustment (PA) is intentionally NOT applied here. Single-class and
    zero-denominator cases return ``None`` with explicit notes instead of crashing
    or silently reporting misleading zeros.
    """
    yt = np.asarray(y_true, dtype=np.int64)
    yp = np.asarray(y_pred, dtype=np.int64)
    if yt.ndim != 1 or yp.ndim != 1 or yt.shape != yp.shape:
        raise ValueError("y_true and y_pred must be 1D arrays of equal length")
    if yt.size == 0:
        return {"n_total": 0, "notes": ["empty input"]}

    notes: List[str] = []
    tp = int(np.sum((yt == 1) & (yp == 1)))
    fp = int(np.sum((yt == 0) & (yp == 1)))
    tn = int(np.sum((yt == 0) & (yp == 0)))
    fn = int(np.sum((yt == 1) & (yp == 0)))
    n_pos = tp + fn
    n_neg = tn + fp
    n_total = len(yt)

    accuracy = _safe_div(tp + tn, n_total)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, n_pos)
    specificity = _safe_div(tn, n_neg)
    fpr = _safe_div(fp, n_neg)
    f1 = _safe_div(2 * tp, 2 * tp + fp + fn)

    if precision is None:
        notes.append("precision undefined (zero predicted positives)")
    if recall is None:
        notes.append("recall undefined (zero actual positives)")
    if specificity is None:
        notes.append("specificity undefined (zero actual negatives)")
    if f1 is None:
        notes.append("f1 undefined (tp=fp=fn=0)")

    balanced_accuracy = None
    if recall is not None and specificity is not None:
        balanced_accuracy = 0.5 * (recall + specificity)
    else:
        notes.append("balanced_accuracy undefined (single-class ground truth)")

    roc_auc = None
    average_precision = None
    pr_auc = None
    if y_score is not None:
        ys = np.asarray(y_score, dtype=np.float64)
        if ys.shape != yt.shape:
            raise ValueError("y_score length must match y_true")
        if not np.all(np.isfinite(ys)):
            raise ValueError("y_score contains NaN or infinite values")
        if n_pos > 0 and n_neg > 0:
            roc_auc = float(roc_auc_score(yt, ys))
            average_precision = float(average_precision_score(yt, ys))
            p_curve, r_curve, _ = precision_recall_curve(yt, ys)
            # Trapezoidal PR-AUC is reported separately from Average Precision.
            pr_auc = float(auc(r_curve, p_curve))
        else:
            notes.append("ranking metrics undefined (single-class ground truth)")

    return {
        "n_total": n_total,
        "n_pos": n_pos,
        "n_neg": n_neg,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "accuracy": accuracy,
        "balanced_accuracy": balanced_accuracy,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "specificity": specificity,
        "fpr": fpr,
        "roc_auc": roc_auc,
        "average_precision": average_precision,
        "pr_auc_trapezoid": pr_auc,
        "point_adjustment_applied": False,
        "notes": notes,
    }


def compute_event_metrics(
    y_true: Sequence[int],
    y_pred: Sequence[int],
    step_seconds: Optional[float] = None,
    unit_label: str = "day",
    run_ids: Optional[Sequence[str]] = None,
    segment_ids: Optional[Sequence] = None,
    timestamps: Optional[Sequence] = None,
) -> dict:
    """Compute event-level detection rate, delay, and false-alert episodes.

    Event definition:
      - Ground-truth event: maximal contiguous run of ``y_true == 1`` within a single
        ``(run_id, segment_id)`` temporal segment (never crossing run or gap breaks).
      - Alert episode: maximal contiguous run of ``y_pred == 1`` within a single
        ``(run_id, segment_id)`` temporal segment.
      - A ground-truth event is *detected* if at least one ``y_pred == 1`` falls inside it;
        delay is reported in both observation steps and actual elapsed seconds when
        ``timestamps`` are supplied (falling back to ``step_seconds`` otherwise).
      - A *false alert episode* is an alert episode overlapping zero ground-truth events.
    """
    import pandas as pd

    yt = np.asarray(y_true, dtype=np.int64)
    yp = np.asarray(y_pred, dtype=np.int64)
    if yt.ndim != 1 or yp.ndim != 1 or yt.shape != yp.shape:
        raise ValueError("y_true and y_pred must be 1D arrays of equal length")

    n = len(yt)
    if run_ids is not None:
        r_arr = np.asarray(run_ids, dtype=object)
        if r_arr.shape != yt.shape:
            raise ValueError("run_ids length must match y_true")
    else:
        r_arr = np.full(yt.shape, "__single__", dtype=object)

    if segment_ids is not None:
        s_arr = np.asarray(segment_ids, dtype=object)
        if s_arr.shape != yt.shape:
            raise ValueError("segment_ids length must match y_true")
    else:
        s_arr = np.full(yt.shape, 0, dtype=object)

    ts_arr = None
    if timestamps is not None:
        ts_arr = pd.Series(pd.to_datetime(timestamps)).reset_index(drop=True)
        if len(ts_arr) != n:
            raise ValueError("timestamps length must match y_true")

    if yt.size == 0:
        return {"n_events": 0, "notes": ["empty input"]}

    n_events = 0
    detected = 0
    delays_steps: List[int] = []
    delays_seconds: List[float] = []
    n_false_episodes = 0
    total_elapsed_seconds = 0.0
    total_normal_seconds = 0.0
    fp_duration_seconds = 0.0
    alert_duration_seconds = 0.0

    keys = [(str(r_arr[i]), str(s_arr[i])) for i in range(n)]
    grouped: Dict[Tuple[str, str], List[int]] = {}
    for i, k in enumerate(keys):
        grouped.setdefault(k, []).append(i)

    for idxs in grouped.values():
        idx = np.asarray(idxs, dtype=np.int64)
        rt = yt[idx]
        rp = yp[idx]
        true_events = extract_events(rt)
        pred_episodes = extract_events(rp)

        # Assign each observation an explicit local duration without crossing unobserved gaps
        nominal_step = float(step_seconds) if step_seconds is not None else 1.0
        obs_dur = np.full(len(idx), nominal_step, dtype=np.float64)
        if ts_arr is not None and len(idx) >= 2:
            seg_ts = ts_arr.iloc[idx]
            diffs = seg_ts.diff().dt.total_seconds().to_numpy(dtype=np.float64)
            obs_dur[0] = nominal_step
            obs_dur[1:] = np.where(np.isfinite(diffs[1:]) & (diffs[1:] > 0), diffs[1:], nominal_step)
            total_elapsed_seconds += float(np.sum(obs_dur))
        elif step_seconds is not None:
            total_elapsed_seconds += float(len(idx) * nominal_step)
        else:
            total_elapsed_seconds += float(len(idx))

        total_normal_seconds += float(np.sum(obs_dur[rt == 0]))
        fp_duration_seconds += float(np.sum(obs_dur[(rt == 0) & (rp == 1)]))
        alert_duration_seconds += float(np.sum(obs_dur[rp == 1]))

        n_events += len(true_events)
        for es, ee in true_events:
            hits = np.flatnonzero(rp[es:ee] == 1)
            if hits.size > 0:
                detected += 1
                d_step = int(hits[0])
                delays_steps.append(d_step)
                if ts_arr is not None:
                    t_start = ts_arr.iloc[int(idx[es])]
                    t_hit = ts_arr.iloc[int(idx[es + d_step])]
                    delays_seconds.append(float((t_hit - t_start).total_seconds()))
                elif step_seconds is not None:
                    delays_seconds.append(float(d_step * step_seconds))

        for ps, pe in pred_episodes:
            if not np.any(rt[ps:pe] == 1):
                n_false_episodes += 1

    missed = n_events - detected
    det_rate = _safe_div(detected, n_events)

    unit_seconds = {"second": 1.0, "minute": 60.0, "hour": 3600.0, "day": 86400.0}.get(unit_label)
    false_per_unit = None
    duration_units = None
    if unit_seconds is not None and total_elapsed_seconds > 0:
        duration_units = total_elapsed_seconds / unit_seconds
        false_per_unit = _safe_div(n_false_episodes, duration_units)

    fp_normal_pct = (fp_duration_seconds / total_normal_seconds * 100.0) if total_normal_seconds > 0 else None
    alert_frac = float(np.mean(yp == 1)) if n > 0 else 0.0
    continuous_warning = bool(alert_frac >= 0.85)

    return {
        "n_events": int(n_events),
        "detected_events": int(detected),
        "missed_events": int(missed),
        "event_detection_rate": det_rate,
        "detection_delay_steps": delays_steps,
        "detection_delay_seconds": delays_seconds if delays_seconds else None,
        "median_delay_steps": float(np.median(delays_steps)) if delays_steps else None,
        "mean_delay_steps": float(np.mean(delays_steps)) if delays_steps else None,
        "max_delay_steps": int(max(delays_steps)) if delays_steps else None,
        "median_delay_seconds": float(np.median(delays_seconds)) if delays_seconds else None,
        "mean_delay_seconds": float(np.mean(delays_seconds)) if delays_seconds else None,
        "max_delay_seconds": float(max(delays_seconds)) if delays_seconds else None,
        "n_false_alert_episodes": int(n_false_episodes),
        "duration_units": duration_units,
        "unit_label": unit_label,
        "false_alert_episodes_per_unit": false_per_unit,
        "total_monitored_seconds": float(total_elapsed_seconds),
        "total_normal_seconds": float(total_normal_seconds),
        "fp_points": int(np.sum((yt == 0) & (yp == 1))),
        "fp_duration_seconds": float(fp_duration_seconds),
        "fp_normal_time_pct": float(fp_normal_pct) if fp_normal_pct is not None else None,
        "alert_points": int(np.sum(yp == 1)),
        "alert_duration_seconds": float(alert_duration_seconds),
        "alert_fraction": alert_frac,
        "continuous_alarm_warning": continuous_warning,
    }


def select_threshold_fpr_budget(
    y_true: Sequence[int],
    scores: Sequence[float],
    max_fpr: float,
) -> dict:
    """Pick the threshold maximizing recall subject to validation FPR <= max_fpr."""
    yt = np.asarray(y_true, dtype=np.int64)
    sc = np.asarray(scores, dtype=np.float64)
    n_neg = int(np.sum(yt == 0))
    n_pos = int(np.sum(yt == 1))
    if n_neg == 0 or n_pos == 0:
        return {"max_fpr": float(max_fpr), "status": "unavailable", "reason": "single-class ground truth", "threshold": None}

    uniq = np.unique(sc)
    if len(uniq) > 250:
        cands = np.unique(np.quantile(sc, np.linspace(0.0, 1.0, 251)))
    else:
        cands = uniq
    # Also include strictly-above-max sentinel (0 positives -> FPR 0%)
    cands = np.append(cands, float(np.max(sc)) + 1e-12)

    best_key = (-1.0, -1.0, 1.0)
    best_thr = None
    best_pm = None
    for thr in cands:
        yp = (sc > thr).astype(np.int64)
        pm = compute_point_metrics(yt, yp)
        fpr = pm["fpr"]
        if fpr is None or fpr > max_fpr + 1e-12:
            continue
        rec = pm["recall"] if pm["recall"] is not None else 0.0
        prec = pm["precision"] if pm["precision"] is not None else 0.0
        key = (rec, prec, -fpr)
        if key > best_key:
            best_key = key
            best_thr = float(thr)
            best_pm = pm

    if best_thr is None or best_pm is None or (best_pm["tp"] + best_pm["fp"] == 0):
        return {
            "max_fpr": float(max_fpr),
            "status": "unavailable",
            "reason": "no threshold achieved positive detections within FPR budget",
            "threshold": None,
            "point_metrics": best_pm,
        }
    return {
        "max_fpr": float(max_fpr),
        "status": "ok",
        "threshold": best_thr,
        "point_metrics": best_pm,
    }


def bootstrap_paired_metric_diff_ci(
    y_true: Sequence[int],
    pred_a: Sequence[int],
    pred_b: Sequence[int],
    block_ids: Sequence,
    metric: str = "f1",
    n_boot: int = 1000,
    seed: int = 42,
) -> dict:
    """Paired block/run bootstrap 95% CI for metric(A) - metric(B).

    Resamples whole contiguous blocks or experimental runs with replacement so
    overlapping window dependence is respected.
    """
    yt = np.asarray(y_true, dtype=np.int64)
    pa = np.asarray(pred_a, dtype=np.int64)
    pb = np.asarray(pred_b, dtype=np.int64)
    bids = np.asarray(block_ids, dtype=object)
    uniq_blocks = list(dict.fromkeys(bids.tolist()))
    n_blocks = len(uniq_blocks)
    block_indices = [np.flatnonzero(bids == b) for b in uniq_blocks]

    def _eval_metric(t, p) -> Optional[float]:
        tp = int(np.sum((t == 1) & (p == 1)))
        fp = int(np.sum((t == 0) & (p == 1)))
        tn = int(np.sum((t == 0) & (p == 0)))
        fn = int(np.sum((t == 1) & (p == 0)))
        if metric == "f1":
            den = 2 * tp + fp + fn
            return (2 * tp / den) if den > 0 else None
        if metric == "recall":
            den = tp + fn
            return (tp / den) if den > 0 else None
        if metric == "balanced_accuracy":
            if (tp + fn) == 0 or (tn + fp) == 0:
                return None
            return 0.5 * ((tp / (tp + fn)) + (tn / (tn + fp)))
        raise ValueError(f"Unsupported bootstrap metric: {metric!r}")

    va = _eval_metric(yt, pa)
    vb = _eval_metric(yt, pb)
    point_diff = (va - vb) if (va is not None and vb is not None) else None

    rng = np.random.default_rng(seed)
    diffs = []
    for _ in range(n_boot):
        pick = rng.integers(0, n_blocks, size=n_blocks)
        idx = np.concatenate([block_indices[i] for i in pick])
        ma = _eval_metric(yt[idx], pa[idx])
        mb = _eval_metric(yt[idx], pb[idx])
        if ma is not None and mb is not None:
            diffs.append(ma - mb)

    if not diffs:
        return {
            "metric": metric,
            "n_blocks": n_blocks,
            "n_boot": n_boot,
            "valid_draws": 0,
            "point_diff": point_diff,
            "ci95_low": None,
            "ci95_high": None,
            "note": "No valid bootstrap draws (single-class resamples).",
        }
    arr = np.asarray(diffs, dtype=np.float64)
    return {
        "metric": metric,
        "n_blocks": n_blocks,
        "n_boot": n_boot,
        "valid_draws": int(len(arr)),
        "point_diff": float(point_diff) if point_diff is not None else None,
        "ci95_low": float(np.percentile(arr, 2.5)),
        "ci95_high": float(np.percentile(arr, 97.5)),
        "note": f"Paired resampling across {n_blocks} independent blocks/runs (small n limits precision).",
    }


def compute_slice_metrics(
    y_true: Sequence[int],
    y_pred: Sequence[int],
    expected_timestamps: int,
    warmup_excluded: int = 0,
    fault_types: Optional[Sequence[str]] = None,
    regimes: Optional[Sequence] = None,
    per_sensor_labels: Optional[Dict[str, Sequence[int]]] = None,
) -> dict:
    """Compute slice-based error analysis and coverage accounting."""
    yt = np.asarray(y_true, dtype=np.int64)
    yp = np.asarray(y_pred, dtype=np.int64)
    n_scored = int(len(yt))
    missing_preds = max(0, int(expected_timestamps) - n_scored - int(warmup_excluded))

    result = {
        "coverage": {
            "expected_timestamps": int(expected_timestamps),
            "scored_timestamps": n_scored,
            "warmup_excluded": int(warmup_excluded),
            "missing_predictions": int(missing_preds),
            "coverage_ratio": _safe_div(n_scored, max(0, int(expected_timestamps) - int(warmup_excluded))),
        },
        "by_fault_type": "unavailable",
        "by_sensor": "unavailable",
        "by_regime": "unavailable",
    }

    if fault_types is not None:
        ft_arr = np.asarray(fault_types, dtype=object)
        if ft_arr.shape != yt.shape:
            raise ValueError("fault_types length must match y_true")
        by_ft = {}
        unique_fts = sorted(set(str(v) for v in ft_arr.tolist() if v is not None))
        for ft in unique_fts:
            mask = np.array([str(v) == ft for v in ft_arr.tolist()], dtype=bool)
            if not np.any(mask):
                continue
            by_ft[ft] = {
                "n": int(np.sum(mask)),
                "n_pos": int(np.sum(yt[mask] == 1)),
                "detected": int(np.sum((yt[mask] == 1) & (yp[mask] == 1))),
                "recall": _safe_div(int(np.sum((yt[mask] == 1) & (yp[mask] == 1))), int(np.sum(yt[mask] == 1))),
                "fp": int(np.sum((yt[mask] == 0) & (yp[mask] == 1))),
            }
        result["by_fault_type"] = by_ft

    if per_sensor_labels is not None:
        by_sensor = {}
        for sname, smask in sorted(per_sensor_labels.items()):
            sarr = np.asarray(smask, dtype=np.int64)
            if sarr.shape != yt.shape:
                raise ValueError(f"per_sensor_labels[{sname!r}] length must match y_true")
            n_s_pos = int(np.sum(sarr == 1))
            det = int(np.sum((sarr == 1) & (yp == 1)))
            by_sensor[sname] = {
                "n_sensor_anomalies": n_s_pos,
                "detected_at_timestamp": det,
                "recall": _safe_div(det, n_s_pos),
            }
        result["by_sensor"] = by_sensor

    if regimes is not None:
        reg_arr = np.asarray(regimes, dtype=object)
        if reg_arr.shape != yt.shape:
            raise ValueError("regimes length must match y_true")
        by_reg = {}
        for reg in sorted(set(str(v) for v in reg_arr.tolist())):
            mask = np.array([str(v) == reg for v in reg_arr.tolist()], dtype=bool)
            by_reg[reg] = compute_point_metrics(yt[mask], yp[mask])
        result["by_regime"] = by_reg

    return result


def count_torch_parameters(model) -> dict:
    """Return total and trainable parameter counts for a PyTorch nn.Module."""
    total = int(sum(p.numel() for p in model.parameters()))
    trainable = int(sum(p.numel() for p in model.parameters() if p.requires_grad))
    return {"total_params": total, "trainable_params": trainable}


def make_result_record(
    experiment_id: str,
    dataset: str,
    split: str,
    model_name: str,
    seed: int,
    window_length: Optional[int],
    features: Sequence[str],
    threshold_rule: str,
    threshold_value: Optional[float],
    point_metrics: dict,
    event_metrics: dict,
    slice_metrics: dict,
    resources: dict,
    notes: Optional[List[str]] = None,
) -> dict:
    """Build a uniform JSON-serializable experiment result record."""
    return {
        "schema_version": "1.0",
        "experiment_id": experiment_id,
        "dataset": dataset,
        "split": split,
        "model_name": model_name,
        "seed": int(seed),
        "window_length": int(window_length) if window_length is not None else None,
        "features": list(features),
        "threshold_rule": threshold_rule,
        "threshold_value": float(threshold_value) if threshold_value is not None else None,
        "point_metrics": point_metrics,
        "event_metrics": event_metrics,
        "slice_metrics": slice_metrics,
        "resources": resources,
        "notes": list(notes or []),
    }
