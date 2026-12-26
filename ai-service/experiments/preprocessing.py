"""Leakage-free train-fitted scaling and causal non-gap-bridging windowing."""

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
import pandas as pd
from sklearn.preprocessing import MinMaxScaler, StandardScaler


class TrainFittedScaler:
    """Fits MinMax or Standard scaling strictly on training rows without clipping.

    Supports global scaling (default) or regime-conditioned scaling when a
    contextual column such as ``machine_state`` is provided.
    """

    def __init__(
        self,
        feature_cols: Sequence[str],
        scaler_type: str = "minmax",
        regime_mode: str = "global",
        regime_col: Optional[str] = None,
    ):
        if scaler_type not in ("minmax", "standard"):
            raise ValueError(f"Unsupported scaler_type: {scaler_type!r}")
        if regime_mode not in ("global", "per_regime"):
            raise ValueError(f"Unsupported regime_mode: {regime_mode!r}")
        if regime_mode == "per_regime" and not regime_col:
            raise ValueError("regime_col is required when regime_mode='per_regime'")

        self.feature_cols = list(feature_cols)
        self.scaler_type = scaler_type
        self.regime_mode = regime_mode
        self.regime_col = regime_col
        self._scalers: Dict[str, object] = {}
        self._fit_counts: Dict[str, int] = {}
        self.is_fitted = False

    def _new_scaler(self):
        return MinMaxScaler(clip=False) if self.scaler_type == "minmax" else StandardScaler()

    def fit(
        self,
        train_df: pd.DataFrame,
        normal_mask: Optional[np.ndarray] = None,
        split_name: str = "train",
    ) -> "TrainFittedScaler":
        if split_name != "train":
            raise ValueError(f"Refusing to fit scaler on non-training split: {split_name!r}")
        if len(train_df) == 0:
            raise ValueError("Cannot fit scaler on empty training DataFrame")

        subset = train_df
        if normal_mask is not None:
            mask = np.asarray(normal_mask, dtype=bool)
            if mask.shape[0] != len(train_df):
                raise ValueError("normal_mask length does not match train_df")
            subset = train_df.iloc[np.flatnonzero(mask)]
        if len(subset) == 0:
            raise ValueError("No training rows remain after applying normal_mask")

        values = subset[self.feature_cols].to_numpy(dtype=np.float64)
        if not np.all(np.isfinite(values)):
            raise ValueError("Training features contain NaN or infinite values")

        self._scalers.clear()
        self._fit_counts.clear()

        if self.regime_mode == "global":
            sc = self._new_scaler()
            sc.fit(values)
            self._scalers["__global__"] = sc
            self._fit_counts["__global__"] = int(len(subset))
        else:
            regimes = subset[self.regime_col].to_numpy()
            for reg in sorted(set(regimes.tolist())):
                key = str(reg)
                reg_vals = values[regimes == reg]
                if len(reg_vals) == 0:
                    continue
                sc = self._new_scaler()
                sc.fit(reg_vals)
                self._scalers[key] = sc
                self._fit_counts[key] = int(len(reg_vals))

        self.is_fitted = True
        return self

    def transform(self, df: pd.DataFrame) -> np.ndarray:
        if not self.is_fitted:
            raise RuntimeError("TrainFittedScaler must be fitted before calling transform()")
        values = df[self.feature_cols].to_numpy(dtype=np.float64)
        if not np.all(np.isfinite(values)):
            raise ValueError("Features contain NaN or infinite values")

        if self.regime_mode == "global":
            # Never clip out-of-range validation/test values.
            return self._scalers["__global__"].transform(values).astype(np.float32)

        regimes = df[self.regime_col].to_numpy()
        out = np.empty_like(values, dtype=np.float32)
        for reg in pd.unique(pd.Series(regimes)):
            key = str(reg)
            if key not in self._scalers:
                raise ValueError(f"Unseen regime {key!r} encountered during transform()")
            mask = regimes == reg
            out[mask] = self._scalers[key].transform(values[mask]).astype(np.float32)
        return out

    def get_config(self) -> dict:
        if not self.is_fitted:
            raise RuntimeError("Scaler not fitted")
        params = {}
        for key, sc in self._scalers.items():
            if self.scaler_type == "minmax":
                params[key] = {
                    "data_min": [float(v) for v in sc.data_min_],
                    "data_max": [float(v) for v in sc.data_max_],
                    "scale": [float(v) for v in sc.scale_],
                    "min": [float(v) for v in sc.min_],
                    "fit_rows": self._fit_counts[key],
                }
            else:
                params[key] = {
                    "mean": [float(v) for v in sc.mean_],
                    "scale": [float(v) for v in sc.scale_],
                    "fit_rows": self._fit_counts[key],
                }
        return {
            "feature_order": list(self.feature_cols),
            "scaler_type": self.scaler_type,
            "regime_mode": self.regime_mode,
            "regime_col": self.regime_col,
            "clip": False,
            "params": params,
        }


def find_contiguous_segments(
    timestamps: pd.Series,
    expected_interval_seconds: float,
    tolerance_seconds: float = 1e-6,
    max_interval_seconds: Optional[float] = None,
) -> List[Tuple[int, int]]:
    """Return half-open ``(start, end)`` index ranges without bridging large gaps.

    When ``max_interval_seconds`` is ``None``, intervals must match
    ``expected_interval_seconds`` within ``tolerance_seconds`` (strict grid).
    When ``max_interval_seconds`` is set (e.g., ``2.0`` for SKAB 1s jitter),
    any positive step ``<= max_interval_seconds`` stays contiguous while larger
    gaps split the segment. Zero/negative/non-finite steps always split.
    """
    n = len(timestamps)
    if n == 0:
        return []
    ts = pd.Series(pd.to_datetime(timestamps)).reset_index(drop=True)
    if not ts.is_monotonic_increasing:
        raise ValueError("Timestamps must be sorted in non-decreasing order")

    deltas = ts.diff().dt.total_seconds().to_numpy()
    segments: List[Tuple[int, int]] = []
    seg_start = 0
    for i in range(1, n):
        d = deltas[i]
        if not np.isfinite(d) or d <= 0:
            is_break = True
        elif max_interval_seconds is not None:
            is_break = d > (max_interval_seconds + tolerance_seconds)
        else:
            is_break = abs(d - expected_interval_seconds) > tolerance_seconds
        if is_break:
            segments.append((seg_start, i))
            seg_start = i
    segments.append((seg_start, n))
    return segments


@dataclass
class WindowDataset:
    X: np.ndarray
    y_final: Optional[np.ndarray]
    scoring_timestamps: np.ndarray
    run_ids: np.ndarray
    segment_positions: np.ndarray
    common_warmup_mask: np.ndarray
    n_contiguous_segments: int
    n_candidate_windows: int
    n_dropped_anomalous_windows: int
    window_length: int


def build_causal_windows(
    X: np.ndarray,
    timestamps: pd.Series,
    expected_interval_seconds: float,
    window_length: int,
    y_point: Optional[np.ndarray] = None,
    normal_only: bool = False,
    common_warmup: Optional[int] = None,
    run_id: str = "run_0",
    max_interval_seconds: Optional[float] = None,
) -> WindowDataset:
    """Build causal sliding windows without bridging time gaps or anomaly gaps.

    Uses ``range(0, seg_len - window_length + 1)`` so the final valid timestamp
    is included (fixing the legacy off-by-one ``range(len - L)`` truncation).
    For ``normal_only=True``, windows are formed from contiguous raw timestamps
    FIRST and then filtered to windows containing zero anomalous steps.
    """
    if window_length <= 0:
        raise ValueError("window_length must be positive")
    X_arr = np.asarray(X, dtype=np.float32)
    if X_arr.ndim != 2:
        raise ValueError("X must be a 2D array (n_steps, n_features)")
    n_steps, n_features = X_arr.shape
    if len(timestamps) != n_steps:
        raise ValueError("timestamps length must match X rows")

    y_arr = None
    if y_point is not None:
        y_arr = np.asarray(y_point, dtype=np.int64)
        if y_arr.shape != (n_steps,):
            raise ValueError("y_point must be 1D with length matching X rows")
    if normal_only and y_arr is None:
        raise ValueError("y_point is required when normal_only=True")

    ts_values = pd.Series(pd.to_datetime(timestamps)).reset_index(drop=True).to_numpy()
    segments = find_contiguous_segments(
        timestamps,
        expected_interval_seconds,
        max_interval_seconds=max_interval_seconds,
    )

    warmup_req = common_warmup if common_warmup is not None else window_length
    windows = []
    labels = []
    score_ts = []
    run_out = []
    seg_pos_out = []
    warmup_ok = []
    n_candidates = 0
    n_dropped = 0

    for seg_start, seg_end in segments:
        seg_len = seg_end - seg_start
        if seg_len < window_length:
            continue
        for local_start in range(0, seg_len - window_length + 1):
            abs_start = seg_start + local_start
            abs_end = abs_start + window_length
            n_candidates += 1

            if normal_only and np.any(y_arr[abs_start:abs_end] != 0):
                n_dropped += 1
                continue

            windows.append(X_arr[abs_start:abs_end])
            if y_arr is not None:
                labels.append(int(y_arr[abs_end - 1]))
            score_ts.append(ts_values[abs_end - 1])
            run_out.append(run_id)
            local_score_pos = local_start + window_length - 1
            seg_pos_out.append(local_score_pos)
            warmup_ok.append(local_score_pos >= warmup_req - 1)

    if windows:
        X_win = np.stack(windows, axis=0)
        y_out = np.asarray(labels, dtype=np.int64) if y_arr is not None else None
        ts_out = np.asarray(score_ts)
        runs_arr = np.asarray(run_out, dtype=object)
        pos_arr = np.asarray(seg_pos_out, dtype=np.int64)
        warm_arr = np.asarray(warmup_ok, dtype=bool)
    else:
        X_win = np.empty((0, window_length, n_features), dtype=np.float32)
        y_out = np.empty((0,), dtype=np.int64) if y_arr is not None else None
        ts_out = np.empty((0,), dtype="datetime64[ns]")
        runs_arr = np.empty((0,), dtype=object)
        pos_arr = np.empty((0,), dtype=np.int64)
        warm_arr = np.empty((0,), dtype=bool)

    return WindowDataset(
        X=X_win,
        y_final=y_out,
        scoring_timestamps=ts_out,
        run_ids=runs_arr,
        segment_positions=pos_arr,
        common_warmup_mask=warm_arr,
        n_contiguous_segments=len(segments),
        n_candidate_windows=n_candidates,
        n_dropped_anomalous_windows=n_dropped,
        window_length=window_length,
    )


def count_contiguous_windows_summary(
    timestamps: pd.Series,
    expected_interval_seconds: float,
    window_length: int,
    y_point: np.ndarray,
    common_warmup: Optional[int] = None,
    max_interval_seconds: Optional[float] = None,
) -> dict:
    """Count exact contiguous windows without materializing dense 3D arrays."""
    y_arr = np.asarray(y_point, dtype=np.int64)
    segments = find_contiguous_segments(
        timestamps,
        expected_interval_seconds,
        max_interval_seconds=max_interval_seconds,
    )
    warmup_req = common_warmup if common_warmup is not None else window_length

    total_eval_windows = 0
    common_warmup_windows = 0
    normal_only_overlap = 0
    normal_only_non_overlap = 0
    normal_runs_usable = 0
    eval_pos = 0
    common_pos = 0

    for seg_start, seg_end in segments:
        seg_len = seg_end - seg_start
        if seg_len >= window_length:
            n_w = seg_len - window_length + 1
            total_eval_windows += n_w
            eval_pos += int(np.sum(y_arr[seg_start + window_length - 1 : seg_end] == 1))
            if seg_len >= warmup_req:
                c_start = seg_start + warmup_req - 1
                common_warmup_windows += seg_end - c_start
                common_pos += int(np.sum(y_arr[c_start:seg_end] == 1))

            # Track strictly normal-only contiguous runs inside this gap-free segment
            seg_norm = (y_arr[seg_start:seg_end] == 0).astype(np.int64)
            padded = np.concatenate([[0], seg_norm, [0]])
            diffs = np.diff(padded)
            r_starts = np.where(diffs == 1)[0]
            r_ends = np.where(diffs == -1)[0]
            for rs, re in zip(r_starts, r_ends):
                rl = int(re - rs)
                if rl >= window_length:
                    normal_runs_usable += 1
                    normal_only_overlap += rl - window_length + 1
                    normal_only_non_overlap += rl // window_length

    return {
        "window_length": int(window_length),
        "common_warmup": int(warmup_req),
        "contiguous_segments": int(len(segments)),
        "eval_windows": int(total_eval_windows),
        "eval_positive_final": int(eval_pos),
        "common_warmup_eval_windows": int(common_warmup_windows),
        "common_warmup_positive_final": int(common_pos),
        "normal_only_runs_ge_L": int(normal_runs_usable),
        "normal_only_overlap_windows": int(normal_only_overlap),
        "normal_only_non_overlap_windows": int(normal_only_non_overlap),
    }


def build_windows_by_run(
    runs: Dict[str, Tuple[np.ndarray, pd.Series, Optional[np.ndarray]]],
    expected_interval_seconds: float,
    window_length: int,
    normal_only: bool = False,
    common_warmup: Optional[int] = None,
    max_interval_seconds: Optional[float] = None,
) -> List[WindowDataset]:
    """Generate windows strictly within each independent run (never across runs)."""
    out = []
    for run_id, (X, ts, y) in sorted(runs.items()):
        out.append(
            build_causal_windows(
                X=X,
                timestamps=ts,
                expected_interval_seconds=expected_interval_seconds,
                window_length=window_length,
                y_point=y,
                normal_only=normal_only,
                common_warmup=common_warmup,
                run_id=run_id,
                max_interval_seconds=max_interval_seconds,
            )
        )
    return out
