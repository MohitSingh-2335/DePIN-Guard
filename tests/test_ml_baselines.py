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

from baselines import (
    build_causal_tabular_frame,
    filter_common_warmup,
    select_val_threshold_max_f1,
)


def test_causal_tabular_frame_uses_actual_dt_and_breaks_at_gaps():
    ts = pd.to_datetime([
        "2026-01-01 00:00:00",
        "2026-01-01 00:00:01",
        "2026-01-01 00:00:03",  # actual dt = 2.0s (allowed when max_interval=2.0)
        "2026-01-01 00:00:10",  # gap = 7.0s (must split)
        "2026-01-01 00:00:11",
    ])
    df = pd.DataFrame({"x": [0.0, 2.0, 6.0, 100.0, 104.0]})
    y = np.array([0, 0, 1, 0, 0])

    fr = build_causal_tabular_frame(
        df, ts, ["x"], expected_interval_seconds=1.0, window_length=2,
        max_interval_seconds=2.0, y_point=y, run_id="r1",
    )
    # Segment 0 (len 3) produces idx 1, 2; segment 1 (len 2) produces idx 4; ZERO across gap!
    assert len(fr["raw"]) == 3
    assert list(fr["segment_ids"]) == [0, 0, 1]
    # Rate uses actual dt: (2-0)/1=2.0, (6-2)/2=2.0, (104-100)/1=4.0
    assert np.allclose(fr["abs_diff_rate"][:, 0], [2.0, 2.0, 4.0])
    assert list(fr["all_normal_window"]) == [True, False, True]

    # Common warm-up drops position < 2 inside each segment (keeps only seg 0 pos 2)
    fw = filter_common_warmup(fr, common_warmup=3)
    assert len(fw["raw"]) == 1
    assert int(fw["y"][0]) == 1


def test_select_val_threshold_max_f1_breaks_ties_honestly():
    yt = [0, 0, 1, 1]
    sc = [0.1, 0.2, 0.8, 0.9]
    thr, info = select_val_threshold_max_f1(yt, sc)
    assert 0.2 <= thr < 0.8
    assert np.isclose(info["point"]["f1"], 1.0)
