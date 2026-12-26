"""Fixed deterministic split definitions for sensor_data.csv and SKAB v0.9."""

from typing import Dict, List, Tuple

try:
    from .config import SENSOR_SPLIT_RATIOS
except ImportError:
    from config import SENSOR_SPLIT_RATIOS

# Fixed grouped run-level SKAB v0.9.0 split assigned strictly from upstream
# scenario metadata (data/README.md) before any model training or scoring.
# Locked test runs must not be used for feature, threshold, or hyperparameter tuning.
SKAB_FIXED_RUN_SPLIT: Dict[str, List[str]] = {
    "train": [
        "anomaly-free/anomaly-free.csv",
        "valve1/0.csv",
        "valve1/1.csv",
        "valve1/2.csv",
        "valve1/3.csv",
        "valve1/4.csv",
        "valve1/5.csv",
        "valve1/6.csv",
        "valve1/7.csv",
        "valve2/0.csv",
        "other/1.csv",   # fluid leak/addition
        "other/5.csv",   # rotor imbalance (sharp)
        "other/6.csv",   # rotor imbalance (linear)
        "other/10.csv",  # slow water increase
    ],
    "val": [
        "valve1/8.csv",
        "valve1/9.csv",
        "valve1/10.csv",
        "valve1/11.csv",
        "valve2/1.csv",
        "other/2.csv",   # fluid leak/addition
        "other/7.csv",   # rotor imbalance (step)
        "other/8.csv",   # rotor imbalance (delta)
        "other/11.csv",  # sudden water increase
        "other/12.csv",  # draining cavitation
    ],
    "locked_test": [
        "valve1/12.csv",
        "valve1/13.csv",
        "valve1/14.csv",
        "valve1/15.csv",
        "valve2/2.csv",
        "valve2/3.csv",
        "other/3.csv",   # fluid leak/addition
        "other/4.csv",   # fluid leak/addition
        "other/9.csv",   # rotor imbalance (exponential)
        "other/13.csv",  # two-phase cavitation
        "other/14.csv",  # hot water supply (unseen fault scenario)
    ],
}


def get_sensor_chronological_splits(
    n_rows: int,
    ratios: Tuple[float, float, float] = SENSOR_SPLIT_RATIOS,
) -> Dict[str, Tuple[int, int]]:
    """Return half-open chronological (start, end) ranges for train/val/diagnostic_test."""
    if n_rows < 3:
        raise ValueError("Need at least 3 rows for a 3-way split")
    r_tr, r_va, r_te = ratios
    if abs((r_tr + r_va + r_te) - 1.0) > 1e-6:
        raise ValueError(f"Split ratios must sum to 1.0, got {ratios}")
    i1 = int(n_rows * r_tr)
    i2 = int(n_rows * (r_tr + r_va))
    if not (0 < i1 < i2 < n_rows):
        raise ValueError(f"Invalid split boundaries for n_rows={n_rows}: {i1}, {i2}")
    return {
        "train": (0, i1),
        "val": (i1, i2),
        "diagnostic_test": (i2, n_rows),
    }


def validate_skab_split_partition(
    available_run_ids: List[str],
    split_map: Dict[str, List[str]] = SKAB_FIXED_RUN_SPLIT,
) -> None:
    """Verify train/val/locked_test partitions are disjoint and cover all runs."""
    seen = {}
    for split_name, run_list in split_map.items():
        for rid in run_list:
            if rid in seen:
                raise ValueError(f"Run {rid!r} appears in both {seen[rid]!r} and {split_name!r}")
            seen[rid] = split_name
    avail = set(available_run_ids)
    assigned = set(seen.keys())
    if avail != assigned:
        missing = sorted(avail - assigned)
        extra = sorted(assigned - avail)
        raise ValueError(f"SKAB split mismatch: missing={missing}, extra={extra}")
