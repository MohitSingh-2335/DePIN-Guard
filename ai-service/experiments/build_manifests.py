"""Generate reproducible dataset, split, and window-count manifests (no training)."""

import json
import os
import sys
import numpy as np

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

from config import (
    CANDIDATE_WINDOW_LENGTHS,
    COMMON_WARMUP,
    MANIFEST_DIR,
    RANDOM_SEED,
    SENSOR_CONTEXT_COLS,
    SENSOR_CSV_PATH,
    SENSOR_EXPECTED_INTERVAL_SECONDS,
    SENSOR_FEATURES,
    SENSOR_LABEL_META_COLS,
    SENSOR_SPLIT_RATIOS,
    SENSOR_UNITS,
    SKAB_COMMIT,
    SKAB_DIR,
    SKAB_DOI,
    SKAB_EXPECTED_INTERVAL_SECONDS,
    SKAB_FEATURES,
    SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS,
    SKAB_LABEL_COLS,
    SKAB_REPO_URL,
    SKAB_TAG,
    SKAB_UNITS,
    SPLIT_SEED,
)
from datasets import load_sensor_dataset, load_skab_dataset
from metrics import extract_events
from preprocessing import count_contiguous_windows_summary
from splits import (
    SKAB_FIXED_RUN_SPLIT,
    get_sensor_chronological_splits,
    validate_skab_split_partition,
)


def build_sensor_manifest() -> dict:
    ds = load_sensor_dataset(SENSOR_CSV_PATH)
    n_rows = len(ds.features)
    splits = get_sensor_chronological_splits(n_rows, SENSOR_SPLIT_RATIOS)

    split_records = {}
    for split_name, (a, b) in splits.items():
        ts_slice = ds.features["timestamp"].iloc[a:b].reset_index(drop=True)
        y_slice = ds.y_timestamp[a:b]
        events = extract_events(y_slice)
        win_counts = {
            str(L): count_contiguous_windows_summary(
                timestamps=ts_slice,
                expected_interval_seconds=SENSOR_EXPECTED_INTERVAL_SECONDS,
                window_length=L,
                y_point=y_slice,
                common_warmup=COMMON_WARMUP,
            )
            for L in CANDIDATE_WINDOW_LENGTHS
        }
        split_records[split_name] = {
            "start_idx": int(a),
            "end_idx_exclusive": int(b),
            "rows": int(b - a),
            "normal_rows": int(np.sum(y_slice == 0)),
            "anomaly_rows": int(np.sum(y_slice == 1)),
            "anomaly_events": int(len(events)),
            "start_timestamp": str(ts_slice.iloc[0]),
            "end_timestamp": str(ts_slice.iloc[-1]),
            "is_untouched_external_test": False,
            "windows_by_length": win_counts,
        }

    return {
        "schema_version": "1.0",
        "dataset_id": "sensor_data_10ch",
        "provenance": {
            "source_name": "IoT Sensor Data for Anomaly Detection (Munawar Abbas, Kaggle)",
            "source_url": "https://www.kaggle.com/datasets/munawarabbas/iot-sensor-data-for-anomaly-detection",
            "license_per_kaggle_listing": "Apache 2.0 (verify directly on Kaggle page before formal redistribution)",
            "data_origin": "synthetic_simulated",
            "generator_script_in_repo": False,
        },
        "seeds": {"random_seed": RANDOM_SEED, "split_seed": SPLIT_SEED},
        "features": list(SENSOR_FEATURES),
        "units": SENSOR_UNITS,
        "context_columns": list(SENSOR_CONTEXT_COLS),
        "label_and_metadata_columns_excluded_from_features": list(SENSOR_LABEL_META_COLS),
        "validation": ds.validation,
        "split_protocol": {
            "type": "chronological_60_20_20",
            "ratios": list(SENSOR_SPLIT_RATIOS),
            "diagnostic_holdout_note": (
                "Final 20% (rows 13824..17279) was previously inspected during evaluation "
                "and Phase 1 EDA; treat as diagnostic_test, not an untouched external test set."
            ),
        },
        "splits": split_records,
    }


def _aggregate_skab_split_windows(runs, run_ids, max_interval_seconds):
    totals = {}
    for L in CANDIDATE_WINDOW_LENGTHS:
        acc = {
            "window_length": int(L),
            "common_warmup": int(COMMON_WARMUP),
            "contiguous_segments": 0,
            "eval_windows": 0,
            "eval_positive_final": 0,
            "common_warmup_eval_windows": 0,
            "common_warmup_positive_final": 0,
            "normal_only_runs_ge_L": 0,
            "normal_only_overlap_windows": 0,
            "normal_only_non_overlap_windows": 0,
        }
        for rid in run_ids:
            r = runs[rid]
            s = count_contiguous_windows_summary(
                timestamps=r.df["datetime"],
                expected_interval_seconds=SKAB_EXPECTED_INTERVAL_SECONDS,
                window_length=L,
                y_point=r.y_anomaly,
                common_warmup=COMMON_WARMUP,
                max_interval_seconds=max_interval_seconds,
            )
            for k in acc:
                if k in ("window_length", "common_warmup"):
                    continue
                acc[k] += s[k]
        totals[str(L)] = acc
    return totals


def build_skab_manifest() -> dict:
    runs = load_skab_dataset(SKAB_DIR)
    validate_skab_split_partition(sorted(runs.keys()), SKAB_FIXED_RUN_SPLIT)

    split_records = {}
    for split_name, run_ids in SKAB_FIXED_RUN_SPLIT.items():
        rows_total = sum(len(runs[rid].df) for rid in run_ids)
        anom_total = sum(int(runs[rid].y_anomaly.sum()) for rid in run_ids)
        norm_total = rows_total - anom_total
        events_total = sum(len(extract_events(runs[rid].y_anomaly)) for rid in run_ids)
        split_records[split_name] = {
            "run_count": len(run_ids),
            "run_ids": list(run_ids),
            "rows": int(rows_total),
            "normal_rows": int(norm_total),
            "anomaly_rows": int(anom_total),
            "anomaly_events": int(events_total),
            "windows_strict_1s": _aggregate_skab_split_windows(runs, run_ids, None),
            "windows_jitter_le_2s": _aggregate_skab_split_windows(
                runs, run_ids, SKAB_JITTER_TOLERANT_MAX_INTERVAL_SECONDS
            ),
        }

    # Check cross-file timestamp overlaps (proves why runs must never be concatenated)
    overlaps = []
    ordered = sorted(runs.values(), key=lambda r: (r.df["datetime"].iloc[0], r.run_id))
    for i in range(len(ordered) - 1):
        cur, nxt = ordered[i], ordered[i + 1]
        if cur.df["datetime"].iloc[-1] >= nxt.df["datetime"].iloc[0]:
            overlaps.append({
                "earlier_run": cur.run_id,
                "earlier_end": str(cur.df["datetime"].iloc[-1]),
                "later_run": nxt.run_id,
                "later_start": str(nxt.df["datetime"].iloc[0]),
            })

    return {
        "schema_version": "1.0",
        "dataset_id": "skab_v0.9.0",
        "provenance": {
            "source_url": SKAB_REPO_URL,
            "release_tag": SKAB_TAG,
            "pinned_commit": SKAB_COMMIT,
            "doi": SKAB_DOI,
            "citation": "Katser, I. D. & Kozitsin, V. O. (2020). Skoltech Anomaly Benchmark (SKAB). Kaggle. doi:10.34740/KAGGLE/DSV/1693952",
            "repo_code_license": "GPL-3.0",
            "licensing_note": (
                "Repository LICENSE is GPL-3.0; README does not specify a separate data-only license. "
                "No GPL implementation code was copied. Raw CSV files remain gitignored under data_external/."
            ),
            "data_origin": "real_physical_testbed_pump_loop",
        },
        "seeds": {"random_seed": RANDOM_SEED, "split_seed": SPLIT_SEED},
        "features": list(SKAB_FEATURES),
        "units": SKAB_UNITS,
        "label_columns_excluded_from_features": list(SKAB_LABEL_COLS),
        "split_protocol": {
            "type": "fixed_grouped_by_run_and_scenario",
            "locked_test_policy": (
                "locked_test runs must remain untouched during feature selection, preprocessing, "
                "threshold tuning, hyperparameter search, and model selection."
            ),
        },
        "total_runs": len(runs),
        "total_rows": sum(len(r.df) for r in runs.values()),
        "total_file_bytes": sum(r.validation["file_bytes"] for r in runs.values()),
        "cross_run_timestamp_overlaps": overlaps,
        "splits": split_records,
        "runs": {rid: runs[rid].validation for rid in sorted(runs.keys())},
    }


def main():
    os.makedirs(MANIFEST_DIR, exist_ok=True)
    sensor_manifest = build_sensor_manifest()
    sensor_out = os.path.join(MANIFEST_DIR, "sensor_data_manifest.json")
    with open(sensor_out, "w", encoding="utf-8") as f:
        json.dump(sensor_manifest, f, indent=2)
    print(f"Wrote {sensor_out}")

    if os.path.isdir(SKAB_DIR):
        skab_manifest = build_skab_manifest()
        skab_out = os.path.join(MANIFEST_DIR, "skab_v0_9_manifest.json")
        with open(skab_out, "w", encoding="utf-8") as f:
            json.dump(skab_manifest, f, indent=2)
        print(f"Wrote {skab_out} (runs={skab_manifest['total_runs']}, rows={skab_manifest['total_rows']}, overlaps={len(skab_manifest['cross_run_timestamp_overlaps'])})")
    else:
        print(f"Skipped SKAB manifest: {SKAB_DIR} not present locally")


if __name__ == "__main__":
    main()
