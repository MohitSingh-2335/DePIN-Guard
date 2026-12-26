"""Reproducible loaders and strict validators for sensor_data.csv and SKAB v0.9.

Neither loader silently imputes, drops, or merges invalid observations.
"""

from dataclasses import dataclass
import hashlib
import os
from typing import Dict, List
import numpy as np
import pandas as pd

try:
    from .config import (
        SENSOR_CSV_PATH,
        SENSOR_EXPECTED_INTERVAL_SECONDS,
        SENSOR_FEATURES,
        SKAB_DIR,
        SKAB_EXPECTED_INTERVAL_SECONDS,
        SKAB_FEATURES,
    )
except ImportError:
    from config import (
        SENSOR_CSV_PATH,
        SENSOR_EXPECTED_INTERVAL_SECONDS,
        SENSOR_FEATURES,
        SKAB_DIR,
        SKAB_EXPECTED_INTERVAL_SECONDS,
        SKAB_FEATURES,
    )

REQUIRED_SENSOR_RAW_COLS = (
    "timestamp",
    "sensor",
    "unit",
    "value",
    "machine_state",
    "shift",
    "safe_min",
    "safe_max",
    "is_anomaly",
    "fault_type",
)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class SensorDataset:
    features: pd.DataFrame          # index 0..T-1, columns = timestamp + 10 SENSOR_FEATURES
    context: pd.DataFrame           # machine_state, shift
    y_timestamp: np.ndarray         # 1D int64 (1 if any sensor anomalous at timestamp)
    per_sensor_labels: pd.DataFrame # columns = 10 SENSOR_FEATURES (0/1)
    fault_types: pd.Series          # pipe-joined active fault types or "none"
    units: Dict[str, str]
    validation: dict


def load_sensor_dataset(path: str = SENSOR_CSV_PATH) -> SensorDataset:
    """Load, validate, and pivot long-format sensor_data.csv into 10 channels.

    Raises ValueError on missing columns, malformed timestamps, duplicate
    (timestamp, sensor) pairs, missing sensor observations, non-finite values,
    or inconsistent metadata within a timestamp. Never imputes or drops rows.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(f"Sensor dataset not found: {path}")

    raw = pd.read_csv(path)
    missing_cols = [c for c in REQUIRED_SENSOR_RAW_COLS if c not in raw.columns]
    if missing_cols:
        raise ValueError(f"Missing required columns in {path}: {missing_cols}")

    if raw["timestamp"].isna().any() or raw["sensor"].isna().any() or raw["value"].isna().any():
        raise ValueError("Null values found in timestamp, sensor, or value")

    ts_parsed = pd.to_datetime(raw["timestamp"], errors="coerce")
    if ts_parsed.isna().any():
        bad = int(ts_parsed.isna().sum())
        raise ValueError(f"Found {bad} malformed timestamps in {path}")
    raw = raw.assign(_ts=ts_parsed)

    vals = pd.to_numeric(raw["value"], errors="coerce").to_numpy(dtype=np.float64)
    if not np.all(np.isfinite(vals)):
        raise ValueError("Non-finite or non-numeric readings found in value column")

    dup_exact = int(raw.duplicated(subset=["timestamp", "sensor", "value", "is_anomaly"]).sum())
    dup_key = int(raw.duplicated(subset=["_ts", "sensor"]).sum())
    if dup_key > 0:
        raise ValueError(f"Found {dup_key} duplicate (timestamp, sensor) pairs in {path}")

    observed_sensors = sorted(raw["sensor"].astype(str).unique().tolist())
    expected_sensors = list(SENSOR_FEATURES)
    if observed_sensors != expected_sensors:
        raise ValueError(f"Unexpected sensor set: {observed_sensors} != {expected_sensors}")

    # Validate each timestamp has all 10 sensors and consistent context columns
    grp = raw.groupby("_ts", sort=True)
    counts = grp["sensor"].nunique()
    if (counts != len(SENSOR_FEATURES)).any():
        incomplete = int((counts != len(SENSOR_FEATURES)).sum())
        raise ValueError(f"Found {incomplete} timestamps without all 10 sensors")
    if (grp["machine_state"].nunique() > 1).any():
        raise ValueError("Inconsistent machine_state within one or more timestamps")
    if (grp["shift"].nunique() > 1).any():
        raise ValueError("Inconsistent shift within one or more timestamps")

    # Pivot strictly without aggregation collision (duplicates already rejected)
    feat_wide = raw.pivot(index="_ts", columns="sensor", values="value").sort_index()
    feat_wide = feat_wide[expected_sensors]
    if feat_wide.isna().any().any():
        raise ValueError("Unexpected NaN after pivoting sensor features")

    anom_wide = raw.pivot(index="_ts", columns="sensor", values="is_anomaly").sort_index()
    anom_wide = anom_wide[expected_sensors].astype(np.int64)
    if not set(np.unique(anom_wide.to_numpy())).issubset({0, 1}):
        raise ValueError("is_anomaly must contain only 0 and 1")

    y_ts = anom_wide.max(axis=1).to_numpy(dtype=np.int64)
    context_df = grp[["machine_state", "shift"]].first().sort_index().reset_index(drop=True)
    fault_series = (
        grp["fault_type"]
        .apply(lambda x: "|".join(sorted(set(str(v) for v in x.dropna() if str(v) != "none"))) or "none")
        .sort_index()
        .reset_index(drop=True)
    )
    units = (
        raw.groupby("sensor")["unit"]
        .apply(lambda x: sorted(x.dropna().astype(str).unique().tolist()))
        .to_dict()
    )
    for k, ulist in units.items():
        if len(ulist) != 1:
            raise ValueError(f"Inconsistent units for sensor {k}: {ulist}")
    units_clean = {k: v[0] for k, v in units.items()}

    timestamps = pd.Series(feat_wide.index, name="timestamp").reset_index(drop=True)
    deltas = timestamps.diff().dropna().dt.total_seconds()
    interval_counts = {str(k): int(v) for k, v in deltas.value_counts().sort_index().items()}
    unexpected_intervals = int((deltas != SENSOR_EXPECTED_INTERVAL_SECONDS).sum())

    features_df = feat_wide.reset_index(drop=True)
    features_df.insert(0, "timestamp", timestamps)

    validation = {
        "file_path": os.path.relpath(path, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))).replace("\\", "/"),
        "file_bytes": int(os.path.getsize(path)),
        "sha256": sha256_file(path),
        "raw_rows": int(len(raw)),
        "unique_timestamps": int(len(timestamps)),
        "n_sensors": len(expected_sensors),
        "exact_duplicate_rows": dup_exact,
        "duplicate_timestamp_sensor_keys": dup_key,
        "missing_values_in_required_numeric": 0,
        "fault_type_null_rows": int(raw["fault_type"].isna().sum()),
        "start_timestamp": str(timestamps.iloc[0]),
        "end_timestamp": str(timestamps.iloc[-1]),
        "expected_interval_seconds": SENSOR_EXPECTED_INTERVAL_SECONDS,
        "interval_counts_seconds": interval_counts,
        "unexpected_interval_count": unexpected_intervals,
        "timestamp_anomalies": int(y_ts.sum()),
        "sensor_row_anomalies": int(raw["is_anomaly"].sum()),
        "machine_state_counts": {str(k): int(v) for k, v in context_df["machine_state"].value_counts().sort_index().items()},
        "shift_counts": {str(k): int(v) for k, v in context_df["shift"].value_counts().sort_index().items()},
        "units": units_clean,
    }

    return SensorDataset(
        features=features_df,
        context=context_df,
        y_timestamp=y_ts,
        per_sensor_labels=anom_wide.reset_index(drop=True),
        fault_types=fault_series,
        units=units_clean,
        validation=validation,
    )


def encode_machine_state(series: pd.Series, mode: str = "binary") -> pd.DataFrame:
    """Encode contextual ``machine_state`` explicitly without test leakage.

    Modes:
      - ``none``: omit machine_state from model features.
      - ``binary``: keep numeric 0/1 indicator (valid when states are binary).
      - ``one_hot``: return deterministic columns ``machine_state_0``, ``machine_state_1``.
    """
    vals = pd.Series(series).reset_index(drop=True)
    unique_vals = set(vals.unique().tolist())
    if not unique_vals.issubset({0, 1}):
        raise ValueError(f"Expected binary machine_state in {{0, 1}}, got {sorted(unique_vals)}")
    if mode == "none":
        return pd.DataFrame(index=vals.index)
    if mode == "binary":
        return pd.DataFrame({"machine_state": vals.astype(np.float32)})
    if mode == "one_hot":
        return pd.DataFrame({
            "machine_state_0": (vals == 0).astype(np.float32),
            "machine_state_1": (vals == 1).astype(np.float32),
        })
    raise ValueError(f"Unsupported machine_state encoding mode: {mode!r}")


@dataclass
class SkabRun:
    run_id: str                     # e.g. "valve1/0.csv"
    group: str                      # "anomaly-free", "valve1", "valve2", "other"
    df: pd.DataFrame                # sorted chronologically, columns = datetime + 8 SKAB_FEATURES
    y_anomaly: np.ndarray           # 1D int64 (0/1); all zeros for anomaly-free.csv
    y_changepoint: np.ndarray       # 1D int64 (0/1); all zeros for anomaly-free.csv
    validation: dict


def load_skab_dataset(skab_dir: str = SKAB_DIR) -> Dict[str, SkabRun]:
    """Load and validate all official SKAB v0.9.0 semicolon-delimited CSV runs.

    Each CSV file stays strictly isolated as its own ``SkabRun``; runs are never
    concatenated across experiments. Missing timestamps and sampling jitter
    are recorded honestly in ``validation`` without imputation.
    """
    if not os.path.isdir(skab_dir):
        raise FileNotFoundError(f"SKAB directory not found: {skab_dir}")

    runs: Dict[str, SkabRun] = {}
    groups = ("anomaly-free", "valve1", "valve2", "other")
    expected_cols_base = ("datetime",) + SKAB_FEATURES

    for group in groups:
        gdir = os.path.join(skab_dir, group)
        if not os.path.isdir(gdir):
            raise FileNotFoundError(f"Missing SKAB group directory: {gdir}")
        csv_files = sorted(f for f in os.listdir(gdir) if f.lower().endswith(".csv"))
        if not csv_files:
            raise ValueError(f"No CSV files found in SKAB group: {gdir}")

        for fname in csv_files:
            fpath = os.path.join(gdir, fname)
            run_id = f"{group}/{fname}"
            df = pd.read_csv(fpath, sep=";")

            missing_base = [c for c in expected_cols_base if c not in df.columns]
            if missing_base:
                raise ValueError(f"Missing columns in {run_id}: {missing_base}")

            ts = pd.to_datetime(df["datetime"], errors="coerce")
            if ts.isna().any():
                raise ValueError(f"Malformed datetime values in {run_id}")
            dup_ts = int(ts.duplicated().sum())
            is_sorted = bool(ts.is_monotonic_increasing)
            if dup_ts > 0:
                raise ValueError(f"Found {dup_ts} duplicate timestamps in {run_id}")
            if not is_sorted:
                df = df.assign(_dt=ts).sort_values("_dt").drop(columns=["_dt"]).reset_index(drop=True)
                ts = pd.to_datetime(df["datetime"])

            feat_vals = df[list(SKAB_FEATURES)].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=np.float64)
            n_missing = int(np.isnan(feat_vals).sum())
            n_inf = int(np.isinf(feat_vals).sum())
            if n_missing > 0 or n_inf > 0:
                raise ValueError(f"Non-finite feature values in {run_id}: nan={n_missing}, inf={n_inf}")

            if group == "anomaly-free":
                has_labels = "anomaly" in df.columns
                y_anom = np.zeros(len(df), dtype=np.int64)
                y_cp = np.zeros(len(df), dtype=np.int64)
            else:
                if "anomaly" not in df.columns or "changepoint" not in df.columns:
                    raise ValueError(f"Missing anomaly/changepoint labels in {run_id}")
                has_labels = True
                y_anom = df["anomaly"].astype(np.int64).to_numpy()
                y_cp = df["changepoint"].astype(np.int64).to_numpy()
                if not set(np.unique(y_anom)).issubset({0, 1}):
                    raise ValueError(f"Non-binary anomaly labels in {run_id}")
                if not set(np.unique(y_cp)).issubset({0, 1}):
                    raise ValueError(f"Non-binary changepoint labels in {run_id}")

            deltas = ts.diff().dropna().dt.total_seconds()
            n_gt_1s = int((deltas > SKAB_EXPECTED_INTERVAL_SECONDS).sum())
            n_eq_2s = int((deltas == 2.0).sum())
            n_gt_2s = int((deltas > 2.0).sum())
            max_gap = float(deltas.max()) if len(deltas) else 0.0

            clean_df = df[list(SKAB_FEATURES)].copy()
            clean_df.insert(0, "datetime", ts.reset_index(drop=True))
            clean_df = clean_df.reset_index(drop=True)

            validation = {
                "run_id": run_id,
                "group": group,
                "file_bytes": int(os.path.getsize(fpath)),
                "sha256": sha256_file(fpath),
                "rows": int(len(clean_df)),
                "missing_values": n_missing,
                "duplicate_timestamps": dup_ts,
                "originally_sorted": is_sorted,
                "has_label_columns": has_labels,
                "anomaly_points": int(y_anom.sum()),
                "changepoint_points": int(y_cp.sum()),
                "start_datetime": str(ts.iloc[0]),
                "end_datetime": str(ts.iloc[-1]),
                "steps_gt_1s": n_gt_1s,
                "steps_eq_2s": n_eq_2s,
                "steps_gt_2s": n_gt_2s,
                "max_gap_seconds": max_gap,
            }
            runs[run_id] = SkabRun(
                run_id=run_id,
                group=group,
                df=clean_df,
                y_anomaly=y_anom,
                y_changepoint=y_cp,
                validation=validation,
            )

    return runs
