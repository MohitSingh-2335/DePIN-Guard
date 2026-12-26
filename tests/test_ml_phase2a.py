import os
import sys
import pytest

pytest.importorskip("pandas")
pytest.importorskip("sklearn")

import numpy as np
import pandas as pd

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXP_DIR = os.path.join(ROOT_DIR, "ai-service", "experiments")
if EXP_DIR not in sys.path:
    sys.path.insert(0, EXP_DIR)

from config import (
    SENSOR_CSV_PATH,
    SENSOR_FEATURES,
    SKAB_DIR,
    SKAB_FEATURES,
)
from datasets import encode_machine_state, load_sensor_dataset, load_skab_dataset
from metrics import (
    compute_event_metrics,
    compute_point_metrics,
    compute_slice_metrics,
    extract_events,
)
from preprocessing import (
    TrainFittedScaler,
    build_causal_windows,
    build_windows_by_run,
    find_contiguous_segments,
)
from splits import (
    SKAB_FIXED_RUN_SPLIT,
    get_sensor_chronological_splits,
    validate_skab_split_partition,
)


def test_sensor_dataset_loader_validates_schema_and_separates_labels():
    ds = load_sensor_dataset(SENSOR_CSV_PATH)
    assert list(ds.features.columns) == ["timestamp"] + list(SENSOR_FEATURES)
    assert len(ds.features) == 17280
    assert int(ds.y_timestamp.sum()) == 2989
    assert ds.validation["duplicate_timestamp_sensor_keys"] == 0
    assert ds.validation["unexpected_interval_count"] == 0
    assert "is_anomaly" not in ds.features.columns
    assert "fault_type" not in ds.features.columns
    assert "machine_state" not in ds.features.columns
    assert list(ds.context.columns) == ["machine_state", "shift"]
    assert ds.per_sensor_labels.shape == (17280, 10)


def test_sensor_loader_rejects_duplicate_and_missing_sensor_rows(tmp_path):
    bad_csv = tmp_path / "bad_sensor.csv"
    rows = []
    for s in SENSOR_FEATURES:
        rows.append(f"2026-09-01 00:00:00,{s},A,1.0,1,1,0,10,0,")
    # Duplicate first sensor
    rows.append(f"2026-09-01 00:00:00,{SENSOR_FEATURES[0]},A,1.0,1,1,0,10,0,")
    bad_csv.write_text(
        "timestamp,sensor,unit,value,machine_state,shift,safe_min,safe_max,is_anomaly,fault_type\n"
        + "\n".join(rows),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate"):
        load_sensor_dataset(str(bad_csv))


def test_encode_machine_state_modes():
    s = pd.Series([0, 1, 0, 1])
    assert encode_machine_state(s, "none").shape == (4, 0)
    assert list(encode_machine_state(s, "binary").columns) == ["machine_state"]
    oh = encode_machine_state(s, "one_hot")
    assert list(oh.columns) == ["machine_state_0", "machine_state_1"]
    assert int(oh.to_numpy().sum()) == 4
    with pytest.raises(ValueError):
        encode_machine_state(pd.Series([0, 2]), "binary")


def test_windowing_fixes_off_by_one_and_never_bridges_time_or_anomaly_gaps():
    # Exact length 30 with L=30 must yield 1 window (scored at index 29), not 0
    ts30 = pd.date_range("2026-01-01", periods=30, freq="30s")
    X30 = np.arange(60, dtype=np.float32).reshape(30, 2)
    y30 = np.zeros(30, dtype=np.int64)
    y30[-1] = 1
    w = build_causal_windows(X30, ts30, 30.0, window_length=30, y_point=y30, normal_only=False)
    assert w.X.shape == (1, 30, 2)
    assert int(w.y_final[0]) == 1
    assert pd.Timestamp(w.scoring_timestamps[0]) == ts30[-1]

    # Missing timestamp splits segment cleanly (no bridging)
    ts_gap = pd.Series(list(pd.date_range("2026-01-01", periods=4, freq="30s")) + list(pd.date_range("2026-01-01 00:03:00", periods=4, freq="30s")))
    segs = find_contiguous_segments(ts_gap, expected_interval_seconds=30.0)
    assert segs == [(0, 4), (4, 8)]
    X_gap = np.arange(8, dtype=np.float32).reshape(8, 1)
    wg = build_causal_windows(X_gap, ts_gap, 30.0, window_length=3)
    assert wg.X.shape == (4, 3, 1)  # 2 from each segment, 0 crossing gap

    # Normal-only training filters AFTER windowing (never bridges anomaly row)
    ts7 = pd.date_range("2026-01-01", periods=7, freq="30s")
    X7 = np.arange(7, dtype=np.float32).reshape(7, 1)
    y7 = np.array([0, 0, 0, 1, 0, 0, 0], dtype=np.int64)
    wn = build_causal_windows(X7, ts7, 30.0, window_length=3, y_point=y7, normal_only=True)
    assert wn.X.shape == (2, 3, 1)
    assert wn.n_candidate_windows == 5
    assert wn.n_dropped_anomalous_windows == 3

    # Common warm-up aligns scoring timestamps identically across L=2 and L=4
    w2 = build_causal_windows(X7, ts7, 30.0, window_length=2, y_point=y7, common_warmup=4)
    w4 = build_causal_windows(X7, ts7, 30.0, window_length=4, y_point=y7, common_warmup=4)
    assert np.array_equal(
        w2.scoring_timestamps[w2.common_warmup_mask],
        w4.scoring_timestamps[w4.common_warmup_mask],
    )


def test_windows_never_cross_run_boundaries():
    ts = pd.date_range("2026-01-01", periods=5, freq="1s")
    runs = {
        "r1": (np.zeros((5, 2), dtype=np.float32), ts, np.zeros(5, dtype=np.int64)),
        "r2": (np.ones((5, 2), dtype=np.float32), ts, np.ones(5, dtype=np.int64)),
    }
    res = build_windows_by_run(runs, expected_interval_seconds=1.0, window_length=3)
    assert len(res) == 2
    assert res[0].X.shape == (3, 3, 2) and np.all(res[0].X == 0.0)
    assert res[1].X.shape == (3, 3, 2) and np.all(res[1].X == 1.0)


def test_train_fitted_scaler_prevents_leakage_and_clipping():
    train = pd.DataFrame({"f1": [0.0, 5.0, 10.0, 1000.0], "reg": [0, 0, 0, 0]})
    test = pd.DataFrame({"f1": [15.0, -5.0], "reg": [0, 0]})
    sc = TrainFittedScaler(["f1"], scaler_type="minmax", regime_mode="global")
    with pytest.raises(ValueError, match="non-training"):
        sc.fit(train, split_name="test")

    # Fit on normal rows only (exclude outlier 1000.0)
    sc.fit(train, normal_mask=np.array([True, True, True, False]), split_name="train")
    transformed = sc.transform(test)
    assert np.allclose(transformed[:, 0], [1.5, -0.5])  # not clipped!
    assert sc.get_config()["params"]["__global__"]["data_max"] == [10.0]

    # Per-regime scaling rejects unseen regime
    tr_r = pd.DataFrame({"f1": [0.0, 10.0, 100.0, 200.0], "reg": [0, 0, 1, 1]})
    scr = TrainFittedScaler(["f1"], scaler_type="minmax", regime_mode="per_regime", regime_col="reg")
    scr.fit(tr_r, split_name="train")
    assert np.allclose(scr.transform(pd.DataFrame({"f1": [5.0, 150.0], "reg": [0, 1]}))[:, 0], [0.5, 0.5])
    with pytest.raises(ValueError, match="Unseen regime"):
        scr.transform(pd.DataFrame({"f1": [5.0], "reg": [2]}))


def test_splits_are_disjoint_and_exhaustive():
    s = get_sensor_chronological_splits(17280)
    assert s["train"] == (0, 10368)
    assert s["val"] == (10368, 13824)
    assert s["diagnostic_test"] == (13824, 17280)

    all_ids = (
        SKAB_FIXED_RUN_SPLIT["train"]
        + SKAB_FIXED_RUN_SPLIT["val"]
        + SKAB_FIXED_RUN_SPLIT["locked_test"]
    )
    assert len(all_ids) == 35
    validate_skab_split_partition(all_ids, SKAB_FIXED_RUN_SPLIT)
    with pytest.raises(ValueError, match="missing"):
        validate_skab_split_partition(all_ids + ["extra/99.csv"], SKAB_FIXED_RUN_SPLIT)


def test_hand_calculated_point_event_and_slice_metrics():
    # Hand calculation:
    # y_true = [0,0,1,1,1,0,0,0,1,1]
    # y_pred = [0,0,0,1,0,0,1,0,0,0]
    # TP=1, FP=1, TN=4, FN=4 (total=10, pos=5, neg=5)
    yt = [0, 0, 1, 1, 1, 0, 0, 0, 1, 1]
    yp = [0, 0, 0, 1, 0, 0, 1, 0, 0, 0]
    ys = [0.1, 0.2, 0.4, 0.9, 0.3, 0.15, 0.8, 0.05, 0.35, 0.25]

    pm = compute_point_metrics(yt, yp, y_score=ys)
    assert (pm["tp"], pm["fp"], pm["tn"], pm["fn"]) == (1, 1, 4, 4)
    assert np.isclose(pm["accuracy"], 0.5)
    assert np.isclose(pm["precision"], 0.5)
    assert np.isclose(pm["recall"], 0.2)
    assert np.isclose(pm["f1"], 2.0 / 7.0)
    assert np.isclose(pm["specificity"], 0.8)
    assert np.isclose(pm["fpr"], 0.2)
    assert np.isclose(pm["balanced_accuracy"], 0.5)
    assert pm["point_adjustment_applied"] is False
    assert 0.0 <= pm["roc_auc"] <= 1.0
    assert 0.0 <= pm["average_precision"] <= 1.0
    assert 0.0 <= pm["pr_auc_trapezoid"] <= 1.0

    # Single-class handling
    sc = compute_point_metrics([0, 0, 0], [0, 0, 0], y_score=[0.1, 0.2, 0.3])
    assert sc["precision"] is None
    assert sc["recall"] is None
    assert sc["f1"] is None
    assert sc["balanced_accuracy"] is None
    assert sc["roc_auc"] is None
    assert np.isclose(sc["specificity"], 1.0)
    assert np.isclose(sc["fpr"], 0.0)

    # Event metrics: event 1 [2,5) detected at idx 3 (delay=1), event 2 [8,10) missed,
    # episode [6,7) is 1 false alert episode over 10 steps * 360s = 1 hour -> 1.0/hour.
    assert extract_events(yt) == [(2, 5), (8, 10)]
    em = compute_event_metrics(yt, yp, step_seconds=360.0, unit_label="hour")
    assert em["n_events"] == 2
    assert em["detected_events"] == 1
    assert em["missed_events"] == 1
    assert np.isclose(em["event_detection_rate"], 0.5)
    assert em["detection_delay_steps"] == [1]
    assert np.isclose(em["median_delay_seconds"], 360.0)
    assert em["n_false_alert_episodes"] == 1
    assert np.isclose(em["false_alert_episodes_per_unit"], 1.0)

    # Slice metrics + coverage
    sm = compute_slice_metrics(
        yt,
        yp,
        expected_timestamps=12,
        warmup_excluded=2,
        fault_types=["none", "none", "drift", "drift", "drift", "none", "none", "none", "spike", "spike"],
        regimes=[0, 0, 0, 0, 0, 1, 1, 1, 1, 1],
        per_sensor_labels={"S1": [0, 0, 1, 1, 0, 0, 0, 0, 0, 0]},
    )
    assert sm["coverage"]["missing_predictions"] == 0
    assert np.isclose(sm["by_fault_type"]["drift"]["recall"], 1.0 / 3.0)
    assert np.isclose(sm["by_fault_type"]["spike"]["recall"], 0.0)
    assert np.isclose(sm["by_sensor"]["S1"]["recall"], 0.5)
    assert sm["by_regime"]["0"]["tp"] == 1

    # Missing labels -> "unavailable"
    sm_min = compute_slice_metrics(yt, yp, expected_timestamps=10)
    assert sm_min["by_fault_type"] == "unavailable"
    assert sm_min["by_sensor"] == "unavailable"
    assert sm_min["by_regime"] == "unavailable"

    # Segment boundaries split events & alert episodes AND compute actual elapsed seconds
    seg_ts = pd.to_datetime([
        "2026-01-01 00:00:00",
        "2026-01-01 00:00:02",  # 2s interval inside event 1
        "2026-01-01 00:00:10",  # new segment
        "2026-01-01 00:00:11",
    ])
    em_seg = compute_event_metrics(
        y_true=[1, 1, 1, 0],
        y_pred=[0, 1, 1, 0],
        run_ids=["r1", "r1", "r1", "r1"],
        segment_ids=[0, 0, 1, 1],
        timestamps=seg_ts,
        step_seconds=1.0,
        unit_label="second",
    )
    assert em_seg["n_events"] == 2  # split across segment 0 and segment 1
    assert em_seg["detected_events"] == 2
    assert em_seg["detection_delay_steps"] == [1, 0]
    assert em_seg["detection_delay_seconds"] == [2.0, 0.0]  # actual elapsed time!


def test_skab_loader_synthetic_schema_and_real_optional(tmp_path):
    # Synthetic mini-SKAB directory verifies parser independent of downloads
    for grp in ("anomaly-free", "valve1", "valve2", "other"):
        (tmp_path / grp).mkdir()
    cols = ["datetime"] + list(SKAB_FEATURES)
    ts = ["2020-02-08 13:30:47", "2020-02-08 13:30:48", "2020-02-08 13:30:50"]
    af_lines = [";".join(cols)] + [f"{t};0.1;0.2;1.0;0.5;70.0;25.0;220.0;1.5" for t in ts]
    (tmp_path / "anomaly-free" / "anomaly-free.csv").write_text("\n".join(af_lines), encoding="utf-8")
    lbl_lines = [";".join(cols + ["anomaly", "changepoint"])]
    for i, t in enumerate(ts):
        lbl_lines.append(f"{t};0.1;0.2;1.0;0.5;70.0;25.0;220.0;1.5;{1 if i==2 else 0};{1 if i==2 else 0}")
    for grp in ("valve1", "valve2", "other"):
        (tmp_path / grp / "0.csv").write_text("\n".join(lbl_lines), encoding="utf-8")
    runs = load_skab_dataset(str(tmp_path))
    assert len(runs) == 4
    assert runs["anomaly-free/anomaly-free.csv"].y_anomaly.sum() == 0
    assert runs["valve1/0.csv"].validation["steps_eq_2s"] == 1

    if os.path.isdir(SKAB_DIR):
        real_runs = load_skab_dataset(SKAB_DIR)
        assert len(real_runs) == 35
        validate_skab_split_partition(sorted(real_runs.keys()), SKAB_FIXED_RUN_SPLIT)


def test_isolation_gitignore_and_dockerignore():
    gi = open(os.path.join(ROOT_DIR, ".gitignore"), encoding="utf-8").read()
    di = open(os.path.join(ROOT_DIR, ".dockerignore"), encoding="utf-8").read()
    assert "data_external/" in gi
    assert "data_external" in di
    assert "ai-service/experiments" in di
