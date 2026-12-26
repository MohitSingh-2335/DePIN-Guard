import hashlib
import os
import sys
import pytest

pytest.importorskip("pandas")
pytest.importorskip("sklearn")
torch = pytest.importorskip("torch")

import numpy as np
import pandas as pd

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXP_DIR = os.path.join(ROOT_DIR, "ai-service", "experiments")
if EXP_DIR not in sys.path:
    sys.path.insert(0, EXP_DIR)

from lstm_models import (
    BottleneckLSTMAutoencoder,
    OneStepLSTMForecaster,
    set_all_seeds,
    train_pytorch_model,
)
from metrics import (
    bootstrap_paired_metric_diff_ci,
    compute_event_metrics,
    select_threshold_fpr_budget,
)
from preprocessing import TrainFittedScaler
from run_lstm_experiments import _build_sequence_samples


def test_bottleneck_autoencoder_shapes_context_separation_and_no_bypass():
    set_all_seeds(42)
    model = BottleneckLSTMAutoencoder(input_dim=12, output_dim=10, hidden_dim=32, latent_dim=8)
    x = torch.randn(4, 30, 12)
    recon, z = model(x, return_latent=True)
    assert z.shape == (4, 8)
    assert recon.shape == (4, 30, 10)
    assert torch.isfinite(recon).all()
    assert torch.isfinite(z).all()

    # Confirm decoder receives only the repeated latent projection (zero sequence bypass)
    dec_inputs = []
    handle = model.decoder.register_forward_pre_hook(lambda mod, inp: dec_inputs.append(inp[0].detach()))
    try:
        x2 = x.clone()
        x2[:, -1, :] += 5.0
        recon2, z2 = model(x2, return_latent=True)
    finally:
        handle.remove()
    assert len(dec_inputs) == 1
    assert torch.allclose(dec_inputs[0], dec_inputs[0][:, :1, :].expand_as(dec_inputs[0]))
    assert not torch.allclose(z, z2)
    assert not torch.allclose(recon, recon2)

    with pytest.raises(ValueError, match="latent_dim"):
        BottleneckLSTMAutoencoder(input_dim=6, hidden_dim=16, latent_dim=16)


def test_forecaster_excludes_target_and_blocks_future_leakage():
    ts = pd.date_range("2026-01-01", periods=10, freq="1s")
    X = np.arange(20, dtype=np.float32).reshape(10, 2)
    y = np.zeros(10, dtype=np.int64)
    ds = _build_sequence_samples(X, X, ts, 1.0, window_length=3, task="forecast", y_point=y, common_warmup=4)
    # First sample predicts idx 3 strictly from indices [0, 1, 2]
    assert np.allclose(ds["X"][0], X[0:3])
    assert np.allclose(ds["target"][0], X[3])
    assert pd.Timestamp(ds["timestamps"][0]) == ts[3]

    # Mutating X[3] must NOT change the input window predicting X[3]
    X_mut = X.copy()
    X_mut[3] = 999.0
    ds_mut = _build_sequence_samples(X_mut, X_mut, ts, 1.0, window_length=3, task="forecast", y_point=y, common_warmup=4)
    assert np.array_equal(ds_mut["X"][0], ds["X"][0])

    # Gap splits sequences cleanly
    ts_gap = pd.Series(list(pd.date_range("2026-01-01", periods=4, freq="1s")) + list(pd.date_range("2026-01-01 00:00:10", periods=4, freq="1s")))
    Xg = np.arange(8, dtype=np.float32).reshape(8, 1)
    dg = _build_sequence_samples(Xg, Xg, ts_gap, 1.0, window_length=3, task="forecast", y_point=np.zeros(8, dtype=np.int64), common_warmup=1)
    assert len(dg["X"]) == 2  # 1 from each segment; zero across gap!


def test_checkpoint_save_load_and_seed_reproducibility(tmp_path):
    X = np.random.default_rng(0).normal(size=(16, 5, 4)).astype(np.float32)
    y = np.random.default_rng(1).normal(size=(16, 4)).astype(np.float32)
    ckpt = str(tmp_path / "fc.pth")

    set_all_seeds(42)
    m1 = OneStepLSTMForecaster(4, 4, 8)
    r1 = train_pytorch_model(m1, X, y, X[:4], y[:4], batch_size=8, max_epochs=2, seed=42, device=torch.device("cpu"), checkpoint_path=ckpt)
    set_all_seeds(42)
    m2 = OneStepLSTMForecaster(4, 4, 8)
    r2 = train_pytorch_model(m2, X, y, X[:4], y[:4], batch_size=8, max_epochs=2, seed=42, device=torch.device("cpu"))
    assert r1["train_losses"] == r2["train_losses"]

    m_loaded = OneStepLSTMForecaster(4, 4, 8)
    m_loaded.load_state_dict(torch.load(ckpt, map_location="cpu", weights_only=True))
    m_loaded.eval()
    with torch.inference_mode():
        t_in = torch.tensor(X[:2])
        assert torch.allclose(m1(t_in), m_loaded(t_in))


def test_duration_metrics_continuous_alarm_fpr_budget_and_bootstrap():
    # Continuous all-positive detector shows low FA episodes (0) yet 100% FP normal duration!
    em = compute_event_metrics([0, 0, 1, 1, 0, 0], [1, 1, 1, 1, 1, 1], step_seconds=10.0, unit_label="minute")
    assert em["n_false_alert_episodes"] == 0
    assert em["continuous_alarm_warning"] is True
    assert np.isclose(em["fp_duration_seconds"], 40.0)
    assert np.isclose(em["fp_normal_time_pct"], 100.0)
    assert np.isclose(em["alert_duration_seconds"], 60.0)

    sel = select_threshold_fpr_budget([0, 0, 0, 0, 1, 1], [0.1, 0.2, 0.3, 0.8, 0.9, 0.95], max_fpr=0.10)
    assert sel["status"] == "ok"
    assert sel["point_metrics"]["fpr"] <= 0.10

    ci = bootstrap_paired_metric_diff_ci(
        [0, 1, 0, 1, 0, 1, 0, 1],
        [0, 1, 0, 1, 0, 1, 0, 1],
        [0, 0, 0, 0, 0, 1, 0, 1],
        block_ids=[0, 0, 1, 1, 2, 2, 3, 3],
        metric="f1", n_boot=200, seed=42,
    )
    assert ci["point_diff"] > 0.0
    assert ci["ci95_low"] is not None and ci["ci95_high"] is not None


def test_vectorized_per_regime_scaler_matches_reference():
    df = pd.DataFrame({"a": [0.0, 5.0, 10.0, 100.0, 150.0, 200.0], "reg": [0, 0, 0, 1, 1, 1]})
    sc = TrainFittedScaler(["a"], "minmax", "per_regime", "reg").fit(df, split_name="train")
    vec = sc.transform(df)
    ref = np.array([sc._scalers[str(df["reg"].iloc[i])].transform([[df["a"].iloc[i]]])[0, 0] for i in range(len(df))], dtype=np.float32)
    assert np.allclose(vec[:, 0], ref, atol=1e-6)


def test_production_artifacts_remain_unmodified():
    expected = {
        "ai-service/lstm_autoencoder.pth": "1772fb800760c9cb807d5d8bc5b9021fab886c50963f7c284e0f6b1bedd2a30c",
        "ai-service/gnn_model.pth": "459632b323d3a25538869ef05ea0e4d71a9bab664f0b17fb3df1ca3ee09eb4a8",
        "ai-service/scaler.save": "1fe746181ab28b429458d05e449f2b1f8eed1b9703329e9f853d97e4137d0546",
        "ai-service/scaler_params.json": "843a9ca46f0157cda8e9e8a3568ca341c0248afcf028a8aa89547e5372052681",
        "ai-service/threshold.txt": "4f3837599c7c18e48e069f970b689cd5aa05c763349d36af0f85d7dfa256f28f",
        "ai-service/metrics.json": "bf91f672bbb741b4c238bd9e0d2544ae9399e851452afeb8e237217f5006dd86",
        "data/sensor_data.csv": "f3069fdb2192c93abd3e0f754ed87fa9c33662ebf04672ee51b782c3648e96ff",
        "data/plc_industrial_control_dataset.csv": "b9ccaa936dd1a83c0411b0627e006ca25cb765019eef055a400feb8ebfb9120d",
    }
    for rel, sha in expected.items():
        actual = hashlib.sha256(open(os.path.join(ROOT_DIR, rel), "rb").read()).hexdigest()
        assert actual == sha, f"Artifact hash changed: {rel}"
