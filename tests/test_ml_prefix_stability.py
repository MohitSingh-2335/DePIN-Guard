import os
import sys
import numpy as np
import pandas as pd
import pytest

pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("torch")

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXP_DIR = os.path.join(ROOT_DIR, "ai-service", "experiments")
if EXP_DIR not in sys.path:
    sys.path.insert(0, EXP_DIR)

from run_skab_prefix_stability import (
    causal_prefix_calibrate_with_floor,
    fit_training_channel_std,
)


def test_prefix_calibration_applies_train_fitted_floor_and_prevents_blowup():
    rng = np.random.default_rng(7)
    # First 60 observations have tiny idling noise (~0.0002), later observations jump by 0.05
    prefix = rng.normal(loc=1.0, scale=0.0002, size=(60, 2))
    later = rng.normal(loc=1.05, scale=0.01, size=(40, 2))
    mat = np.vstack([prefix, later])
    training_std = np.array([0.05, 0.05])

    raw_scaled, raw_diag = causal_prefix_calibrate_with_floor(mat, prefix_obs=60, training_std=None, alpha=0.0)
    floored_scaled, floored_diag = causal_prefix_calibrate_with_floor(mat, prefix_obs=60, training_std=training_std, alpha=0.25)

    assert raw_diag["max_abs_z_after_prefix"] > 100.0
    assert floored_diag["floored_channels"] == 2
    assert np.isclose(floored_diag["min_effective_std"], 0.25 * 0.05)
    assert floored_diag["max_abs_z_after_prefix"] < 10.0
    assert np.all(np.isfinite(floored_scaled))
    assert raw_scaled.shape == floored_scaled.shape == (100, 2)


def test_prefix_calibration_is_strictly_causal():
    rng = np.random.default_rng(42)
    mat_a = rng.normal(size=(100, 3))
    mat_b = mat_a.copy()
    mat_b[60:] += 500.0  # Extreme future shift after observation 60

    tr_std = np.array([1.0, 1.0, 1.0])
    sc_a, _ = causal_prefix_calibrate_with_floor(mat_a, prefix_obs=60, training_std=tr_std, alpha=0.10)
    sc_b, _ = causal_prefix_calibrate_with_floor(mat_b, prefix_obs=60, training_std=tr_std, alpha=0.10)

    # First 60 calibrated values must be bit-identical despite mutating rows 60..99
    assert np.array_equal(sc_a[:60], sc_b[:60])


def test_prefix_calibration_rejects_short_run():
    mat = np.zeros((60, 2))
    with pytest.raises(ValueError, match="must exceed"):
        causal_prefix_calibrate_with_floor(mat, prefix_obs=60, training_std=np.ones(2), alpha=0.10)


def test_fit_training_channel_std_uses_normal_rows_only():
    class _Run:
        def __init__(self, df, y):
            self.df = df
            self.y_anomaly = y

    df = pd.DataFrame({"a": [0.0, 2.0, 100.0], "b": [1.0, 3.0, -500.0]})
    y = np.array([0, 0, 1], dtype=np.int64)
    stds = fit_training_channel_std({"r1": _Run(df, y)}, ["r1"], ["a", "b"])
    assert np.allclose(stds, [1.0, 1.0])
