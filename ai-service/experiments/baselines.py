"""Simple, readable baseline builders and causal feature utilities (ML Phase 2B).

Uses standard NumPy and scikit-learn APIs. Every feature transformation is strictly
causal within each contiguous temporal segment (never bridges gaps or runs).
"""

from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
import pandas as pd

try:
    from .metrics import compute_event_metrics, compute_point_metrics
    from .preprocessing import find_contiguous_segments
except ImportError:
    from metrics import compute_event_metrics, compute_point_metrics
    from preprocessing import find_contiguous_segments


def build_causal_tabular_frame(
    df_features: pd.DataFrame,
    timestamps: pd.Series,
    feature_cols: Sequence[str],
    expected_interval_seconds: float,
    window_length: int,
    max_interval_seconds: Optional[float] = None,
    y_point: Optional[np.ndarray] = None,
    run_id: str = "run_0",
    regimes: Optional[np.ndarray] = None,
    fault_types: Optional[Sequence[str]] = None,
    per_sensor_labels: Optional[pd.DataFrame] = None,
) -> dict:
    """Compute causal per-step features strictly inside each contiguous segment.

    For each valid timestep ``t`` at position ``>= window_length - 1`` within a
    segment, produces:
      - ``raw``: ``x_t`` (shape ``C``)
      - ``abs_diff_rate``: ``|x_t - x_{t-1}| / dt_actual_seconds`` (shape ``C``)
      - ``roll_mean``: causal mean over ``[t-L+1 .. t]`` (shape ``C``)
      - ``roll_std``: causal std over ``[t-L+1 .. t]`` (shape ``C``)
      - ``all_normal_window``: True iff every step in ``[t-L+1 .. t]`` has ``y == 0``
    """
    if window_length < 2:
        raise ValueError("window_length must be >= 2 for lag/rolling features")

    ts = pd.Series(pd.to_datetime(timestamps)).reset_index(drop=True)
    vals = df_features[list(feature_cols)].to_numpy(dtype=np.float64)
    segments = find_contiguous_segments(
        ts,
        expected_interval_seconds=expected_interval_seconds,
        max_interval_seconds=max_interval_seconds,
    )

    out_raw: List[np.ndarray] = []
    out_rate: List[np.ndarray] = []
    out_mean: List[np.ndarray] = []
    out_std: List[np.ndarray] = []
    out_ts: List[pd.Timestamp] = []
    out_seg_pos: List[int] = []
    out_seg_id: List[int] = []
    out_run_id: List[str] = []
    out_y: List[int] = []
    out_all_norm: List[bool] = []
    out_reg: List = []
    out_ft: List[str] = []
    out_ps_idx: List[int] = []

    for seg_id, (s, e) in enumerate(segments):
        seg_len = e - s
        if seg_len < window_length:
            continue
        seg_x = vals[s:e]
        seg_ts = ts.iloc[s:e].reset_index(drop=True)
        seg_dt = seg_ts.diff().dt.total_seconds().to_numpy(dtype=np.float64)

        df_seg = pd.DataFrame(seg_x)
        r_mean = df_seg.rolling(window=window_length, min_periods=window_length).mean().to_numpy()
        r_std = df_seg.rolling(window=window_length, min_periods=window_length).std(ddof=0).to_numpy()

        for local_t in range(window_length - 1, seg_len):
            abs_t = s + local_t
            dt = seg_dt[local_t]
            if not np.isfinite(dt) or dt <= 0:
                continue
            rate = np.abs(seg_x[local_t] - seg_x[local_t - 1]) / dt
            out_raw.append(seg_x[local_t])
            out_rate.append(rate)
            out_mean.append(r_mean[local_t])
            out_std.append(r_std[local_t])
            out_ts.append(seg_ts.iloc[local_t])
            out_seg_pos.append(local_t)
            out_seg_id.append(seg_id)
            out_run_id.append(run_id)
            out_ps_idx.append(abs_t)
            if y_point is not None:
                out_y.append(int(y_point[abs_t]))
                w_slice = y_point[abs_t - window_length + 1 : abs_t + 1]
                out_all_norm.append(bool(np.all(w_slice == 0)))
            if regimes is not None:
                out_reg.append(regimes[abs_t])
            if fault_types is not None:
                out_ft.append(str(fault_types[abs_t]))

    n_cols = len(feature_cols)
    if out_raw:
        raw_arr = np.asarray(out_raw, dtype=np.float32)
        rate_arr = np.asarray(out_rate, dtype=np.float32)
        mean_arr = np.asarray(out_mean, dtype=np.float32)
        std_arr = np.asarray(out_std, dtype=np.float32)
        ts_arr = np.asarray(out_ts)
        pos_arr = np.asarray(out_seg_pos, dtype=np.int64)
        sid_arr = np.asarray(out_seg_id, dtype=np.int64)
        rid_arr = np.asarray(out_run_id, dtype=object)
        ps_idx_arr = np.asarray(out_ps_idx, dtype=np.int64)
    else:
        raw_arr = np.empty((0, n_cols), dtype=np.float32)
        rate_arr = np.empty((0, n_cols), dtype=np.float32)
        mean_arr = np.empty((0, n_cols), dtype=np.float32)
        std_arr = np.empty((0, n_cols), dtype=np.float32)
        ts_arr = np.empty((0,), dtype="datetime64[ns]")
        pos_arr = np.empty((0,), dtype=np.int64)
        sid_arr = np.empty((0,), dtype=np.int64)
        rid_arr = np.empty((0,), dtype=object)
        ps_idx_arr = np.empty((0,), dtype=np.int64)

    res = {
        "raw": raw_arr,
        "abs_diff_rate": rate_arr,
        "roll_mean": mean_arr,
        "roll_std": std_arr,
        "lag_summary": np.concatenate([raw_arr, rate_arr, mean_arr, std_arr], axis=1) if len(raw_arr) else np.empty((0, 4 * n_cols), dtype=np.float32),
        "timestamps": ts_arr,
        "segment_positions": pos_arr,
        "segment_ids": sid_arr,
        "run_ids": rid_arr,
        "y": np.asarray(out_y, dtype=np.int64) if y_point is not None else None,
        "all_normal_window": np.asarray(out_all_norm, dtype=bool) if y_point is not None else None,
        "regimes": np.asarray(out_reg) if regimes is not None else None,
        "fault_types": np.asarray(out_ft, dtype=object) if fault_types is not None else None,
        "per_sensor_labels": (
            {c: per_sensor_labels[c].to_numpy(dtype=np.int64)[ps_idx_arr] for c in feature_cols}
            if per_sensor_labels is not None
            else None
        ),
        "n_segments": len(segments),
        "n_input_rows": len(df_features),
    }
    return res


def concat_run_frames(frames: List[dict]) -> dict:
    """Concatenate per-run causal feature dicts while preserving run_id and segment_id."""
    non_empty = [f for f in frames if len(f["raw"]) > 0]
    if not non_empty:
        return frames[0]

    merged = {
        "raw": np.concatenate([f["raw"] for f in non_empty], axis=0),
        "abs_diff_rate": np.concatenate([f["abs_diff_rate"] for f in non_empty], axis=0),
        "roll_mean": np.concatenate([f["roll_mean"] for f in non_empty], axis=0),
        "roll_std": np.concatenate([f["roll_std"] for f in non_empty], axis=0),
        "lag_summary": np.concatenate([f["lag_summary"] for f in non_empty], axis=0),
        "timestamps": np.concatenate([f["timestamps"] for f in non_empty], axis=0),
        "segment_positions": np.concatenate([f["segment_positions"] for f in non_empty], axis=0),
        "segment_ids": np.concatenate([f["segment_ids"] for f in non_empty], axis=0),
        "run_ids": np.concatenate([f["run_ids"] for f in non_empty], axis=0),
        "y": np.concatenate([f["y"] for f in non_empty], axis=0) if non_empty[0]["y"] is not None else None,
        "all_normal_window": (
            np.concatenate([f["all_normal_window"] for f in non_empty], axis=0)
            if non_empty[0]["all_normal_window"] is not None
            else None
        ),
        "regimes": np.concatenate([f["regimes"] for f in non_empty], axis=0) if non_empty[0]["regimes"] is not None else None,
        "fault_types": np.concatenate([f["fault_types"] for f in non_empty], axis=0) if non_empty[0]["fault_types"] is not None else None,
        "per_sensor_labels": None,
        "n_segments": sum(f["n_segments"] for f in frames),
        "n_input_rows": sum(f["n_input_rows"] for f in frames),
    }
    if non_empty[0]["per_sensor_labels"] is not None:
        cols = list(non_empty[0]["per_sensor_labels"].keys())
        merged["per_sensor_labels"] = {
            c: np.concatenate([f["per_sensor_labels"][c] for f in non_empty], axis=0) for c in cols
        }
    return merged


def filter_common_warmup(frame: dict, common_warmup: int) -> dict:
    """Slice a causal frame to positions >= common_warmup - 1 inside each segment."""
    mask = frame["segment_positions"] >= (common_warmup - 1)
    out = {
        "raw": frame["raw"][mask],
        "abs_diff_rate": frame["abs_diff_rate"][mask],
        "roll_mean": frame["roll_mean"][mask],
        "roll_std": frame["roll_std"][mask],
        "lag_summary": frame["lag_summary"][mask],
        "timestamps": frame["timestamps"][mask],
        "segment_positions": frame["segment_positions"][mask],
        "segment_ids": frame["segment_ids"][mask],
        "run_ids": frame["run_ids"][mask],
        "y": frame["y"][mask] if frame["y"] is not None else None,
        "all_normal_window": frame["all_normal_window"][mask] if frame["all_normal_window"] is not None else None,
        "regimes": frame["regimes"][mask] if frame["regimes"] is not None else None,
        "fault_types": frame["fault_types"][mask] if frame["fault_types"] is not None else None,
        "per_sensor_labels": (
            {c: v[mask] for c, v in frame["per_sensor_labels"].items()}
            if frame["per_sensor_labels"] is not None
            else None
        ),
        "n_segments": frame["n_segments"],
        "n_input_rows": frame["n_input_rows"],
        "warmup_excluded": int(frame["n_input_rows"] - int(np.sum(mask))),
    }
    return out


def select_val_threshold_max_f1(
    y_true: Sequence[int],
    scores: Sequence[float],
    run_ids: Optional[Sequence[str]] = None,
    segment_ids: Optional[Sequence] = None,
    timestamps: Optional[Sequence] = None,
    step_seconds: Optional[float] = None,
    unit_label: str = "hour",
) -> Tuple[float, dict]:
    """Select threshold maximizing unadjusted point-wise F1 on validation data.

    Tie-breaking order (pre-registered):
      1. Higher F1
      2. Higher precision
      3. Fewer false-alert episodes
    """
    yt = np.asarray(y_true, dtype=np.int64)
    sc = np.asarray(scores, dtype=np.float64)
    unique_sc = np.unique(sc)
    if len(unique_sc) > 250:
        candidates = np.unique(np.quantile(sc, np.linspace(0.01, 0.999, 250)))
    else:
        candidates = unique_sc

    best_key = (-1.0, -1.0, -1e18)
    best_thr = float(candidates[0]) if len(candidates) else 0.0
    best_info: dict = {}

    for thr in candidates:
        yp = (sc > thr).astype(np.int64)
        pm = compute_point_metrics(yt, yp)
        f1 = pm["f1"] if pm["f1"] is not None else -1.0
        prec = pm["precision"] if pm["precision"] is not None else -1.0
        # Fast pre-check avoids event extraction unless F1/precision can tie or beat best
        if (f1, prec) < (best_key[0], best_key[1]):
            continue
        em = compute_event_metrics(
            yt,
            yp,
            step_seconds=step_seconds,
            unit_label=unit_label,
            run_ids=run_ids,
            segment_ids=segment_ids,
            timestamps=timestamps,
        )
        key = (f1, prec, -float(em["n_false_alert_episodes"]))
        if key > best_key:
            best_key = key
            best_thr = float(thr)
            best_info = {"point": pm, "event": em}

    return best_thr, best_info
