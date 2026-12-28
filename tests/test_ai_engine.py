import torch
from ai_engine import AnomalyDetector, DEFAULT_ANOMALY_THRESHOLD
from gnn_model import DeviceGCN, build_factory_adjacency_matrix


def test_detector_loads_canonical_threshold_and_weights():
    detector = AnomalyDetector()
    assert detector.threshold == DEFAULT_ANOMALY_THRESHOLD
    assert round(detector.threshold, 6) == 0.163046
    assert len(detector.channel_names) == 6


def test_detector_normal_vs_anomaly_predictions():
    detector = AnomalyDetector()
    dev = "Test-Device-000"

    normal_res = detector.predict(
        device_id=dev,
        temperature=22.5,
        vibration=0.25,
        power_usage=2.5,
        pressure=110.0,
        current_avg=0.12,
        voltage_avg=217.5,
    )
    assert normal_res["is_anomaly"] is False
    assert normal_res["severity"] == "low"
    assert normal_res["loss"] < detector.threshold

    anomaly_res = detector.predict(
        device_id=dev,
        temperature=95.0,
        vibration=12.0,
        power_usage=15.0,
        pressure=5.0,
        current_avg=5.0,
        voltage_avg=245.0,
    )
    assert anomaly_res["is_anomaly"] is True
    assert anomaly_res["loss"] > detector.threshold
    assert anomaly_res["severity"] in ("high", "critical")


def test_device_gcn_forward_pass():
    import os

    adj = build_factory_adjacency_matrix(33)
    model = DeviceGCN(in_features=6, hidden_dim=16, num_classes=2)
    ckpt_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "ai-service", "gnn_model.pth")
    )
    assert os.path.exists(ckpt_path)
    model.load_state_dict(torch.load(ckpt_path, map_location="cpu", weights_only=True))
    model.eval()
    x = torch.randn(33, 6)
    with torch.inference_mode():
        out = model(x, adj)
    assert out.shape == (33, 2)
    assert torch.isfinite(out).all()
    probs = torch.exp(out).sum(dim=1)
    assert torch.allclose(probs, torch.ones(33), atol=1e-4)


def test_runtime_gnn_retired_and_units_aligned():
    import os
    import main as backend_main

    assert not hasattr(backend_main, "run_gnn_analysis")
    assert not hasattr(backend_main, "GNN_ACTIVE")
    assert backend_main.system_state["ai"]["active_models_count"] == 1
    assert backend_main.system_state["ai"]["available_models"] == [
        "PyTorch 6-Channel Temporal LSTM Autoencoder"
    ]

    detector = AnomalyDetector()
    res = detector.predict(
        device_id="Unit-Check-Power",
        temperature=22.5,
        vibration=0.5,
        power_usage=6.5,
        pressure=110.0,
        current_avg=1.0,
        voltage_avg=217.5,
    )
    assert res["is_anomaly"] is True
    assert "kWh" in res["description"]
    assert " kW " not in res["description"]

    ai_engine_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "backend", "ai_engine.py")
    )
    with open(ai_engine_path, "r", encoding="utf-8") as f:
        src = f.read()
    assert "weights_only=True" in src


def test_detector_fails_loudly_when_artifacts_missing(tmp_path):
    import pytest

    with pytest.raises(FileNotFoundError):
        AnomalyDetector(
            model_path=str(tmp_path / "missing.pth"),
            scaler_path=str(tmp_path / "missing.save"),
            threshold_path=str(tmp_path / "missing.txt"),
        )


def test_scaler_json_matches_sklearn_scaler():
    import json
    import os
    import numpy as np
    import pytest

    joblib = pytest.importorskip("joblib")
    pytest.importorskip("sklearn")

    ai_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ai-service"))
    scaler = joblib.load(os.path.join(ai_dir, "scaler.save"))
    with open(os.path.join(ai_dir, "scaler_params.json"), "r", encoding="utf-8") as f:
        sp = json.load(f)

    samples = np.array([
        [20.91, 0.11, 0.0, 0.0, 214.15, 19.47],
        [22.5, 1.0, 2.5, 5.0, 217.5, 100.0],
        [24.9, 2.94, 4.85, 12.718, 219.36, 180.65],
        [30.0, 5.0, 8.0, 18.0, 230.0, 220.0],
    ], dtype=np.float32)
    expected = scaler.transform(samples)
    actual = samples * np.array(sp["scale"], dtype=np.float32) + np.array(sp["min"], dtype=np.float32)
    assert np.allclose(actual, expected, atol=1e-5)


def test_detector_scoring_matches_train_penalty_formula():
    import numpy as np

    detector = AnomalyDetector()
    # Out-of-bounds reading where MSE vs threshold*2.0*bound_dev differs from bound_dev*1.0
    res = detector.predict(
        device_id="Parity-Device",
        temperature=26.9,  # ~0.5 above 24.9 max on range 3.99
        vibration=0.5,
        power_usage=2.5,
        pressure=100.0,
        current_avg=0.12,
        voltage_avg=217.5,
    )
    raw = np.array([26.9, 0.5, 2.5, 0.12, 217.5, 100.0], dtype=np.float32)
    scaled = raw * detector.scale + detector.min_val
    bound_dev = float(np.max(np.maximum(0.0, np.maximum(-scaled, scaled - 1.0))))
    buf = list(detector.buffers["Parity-Device"])
    while len(buf) < 30:
        buf.insert(0, buf[0])
    tensor_seq = torch.tensor(np.array(buf), dtype=torch.float32).unsqueeze(0)
    with torch.inference_mode():
        recon = detector.model(tensor_seq)
        step_mse = torch.mean((tensor_seq[:, -1, :] - recon[:, -1, :]) ** 2).item()
    expected_train_loss = round(step_mse + (bound_dev * detector.threshold * 2.0), 6)
    assert abs(res["loss"] - expected_train_loss) < 1e-5


def test_detector_numeric_scores_unchanged_and_advisory_text_honest():
    detector = AnomalyDetector()
    normal_res = detector.predict(
        device_id="Parity-Exact-Device",
        temperature=22.5,
        vibration=0.25,
        power_usage=2.5,
        pressure=110.0,
        current_avg=0.12,
        voltage_avg=217.5,
    )
    assert normal_res["is_anomaly"] is False
    assert normal_res["loss"] == 0.080589
    assert normal_res["threshold"] == 0.163046
    assert "safe nominal parameters" not in normal_res["recommendation"].lower()

    spike_res = detector.predict(
        device_id="Parity-Exact-Device",
        temperature=95.0,
        vibration=12.0,
        power_usage=15.0,
        pressure=5.0,
        current_avg=5.0,
        voltage_avg=245.0,
    )
    assert spike_res["is_anomaly"] is True
    assert spike_res["loss"] == 67.95191
    assert "emergency stop" not in spike_res["description"].lower()
    assert "reset pressure valves" not in spike_res["recommendation"].lower()
    assert "authorized personnel" in spike_res["recommendation"].lower()
    assert "root cause" in spike_res["recommendation"].lower()

    low_p_res = detector.predict(
        device_id="Parity-Low-Pressure",
        temperature=22.5,
        vibration=0.25,
        power_usage=2.5,
        pressure=10.0,
        current_avg=0.12,
        voltage_avg=217.5,
    )
    assert "emergency stop" not in low_p_res["description"].lower()
    assert "emergency stop" not in low_p_res["recommendation"].lower()
    assert "reset pressure valves" not in low_p_res["recommendation"].lower()


def test_normal_ingestion_and_legacy_advisories_use_neutral_allowlisted_text():
    import asyncio
    from datetime import datetime, timezone
    import main as backend_main

    # 1. Normal ingestion uses neutral threshold wording (never "safe parameters")
    normal_pkt = backend_main.SensorData(
        device_id="Device-002",
        temperature=22.5,
        vibration=0.25,
        power_usage=2.5,
        pressure=110.0,
        current_avg=0.12,
        voltage_avg=217.5,
        timestamp=datetime.now(timezone.utc).isoformat(),
        signature="",
    )
    normal_pkt.signature = backend_main._sensor_signature(normal_pkt)
    res = asyncio.run(backend_main._execute_telemetry_pipeline(normal_pkt, anchor_ledger=False))
    assert res["anomaly"] is False
    latest = backend_main.system_state["latest_by_device"]["Device-002"]
    assert "safe parameters" not in latest["status_short"].lower()
    assert "safe nominal" not in latest["recommendations"][0].lower()

    # 2. Legacy stored docs are normalized via allowlisted neutral text without mutating originals
    legacy_docs = [
        {
            "_id": "leg-1",
            "device_id": "Device-005",
            "temperature": 22.0,
            "vibration": 0.2,
            "power_usage": 8.5,
            "pressure": 100.0,
            "is_anomaly": True,
            "status": "critical",
            "ai_loss": 0.45,
            "ai_threshold": 0.163046,
            "status_short": "Electrical load overload detected",
            "description": "Power consumption surge (8.50 kW > 4.85 kW nominal)",
            "recommendation": "Electrical load overload. Verify motor phases and drive inverter.",
            "timestamp": "2026-12-01T00:00:00+00:00",
        },
        {
            "_id": "leg-2",
            "device_id": "Device-006",
            "temperature": 22.5,
            "vibration": 0.25,
            "power_usage": 2.5,
            "pressure": 110.0,
            "is_anomaly": False,
            "status": "normal",
            "ai_loss": 0.08,
            "ai_threshold": 0.163046,
            "status_short": "Machine operating within safe parameters",
            "description": "Nominal baseline operation",
            "recommendation": "Machine operating within safe nominal parameters.",
            "timestamp": "2026-12-01T00:00:05+00:00",
        },
    ]
    out = backend_main._transform_history_docs(legacy_docs)
    for forbidden in ("overload", "motor phases", "inverter", "safe parameters", "safe nominal", " kW"):
        assert forbidden not in out[0]["status_short"].lower()
        assert forbidden not in out[0]["description"].lower()
        assert forbidden not in out[0]["recommendation"].lower()
        assert forbidden not in out[1]["status_short"].lower()
        assert forbidden not in out[1]["description"].lower()
        assert forbidden not in out[1]["recommendation"].lower()
    assert "exceeds" in out[0]["status_short"].lower()
    assert "review" in out[0]["recommendation"].lower()
    assert "within the configured anomaly threshold" in out[1]["status_short"].lower()
    # Original input dictionaries remain untouched
    assert "overload" in legacy_docs[0]["recommendation"].lower()
    assert "safe parameters" in legacy_docs[1]["status_short"].lower()


def test_missing_and_invalid_scores_omit_comparison_and_preserve_zero():
    import main as backend_main

    docs = [
        {"_id": "m-absent", "device_id": "Device-001", "is_anomaly": True, "timestamp": "2026-12-01T00:00:00+00:00"},
        {"_id": "m-none", "device_id": "Device-002", "is_anomaly": True, "ai_loss": None, "timestamp": "2026-12-01T00:00:01+00:00"},
        {"_id": "m-bad", "device_id": "Device-003", "is_anomaly": True, "ai_loss": "bad", "timestamp": "2026-12-01T00:00:02+00:00"},
        {"_id": "m-nan", "device_id": "Device-004", "is_anomaly": True, "ai_loss": float("nan"), "timestamp": "2026-12-01T00:00:03+00:00"},
        {"_id": "m-inf", "device_id": "Device-005", "is_anomaly": True, "ai_loss": float("inf"), "timestamp": "2026-12-01T00:00:04+00:00"},
        {"_id": "m-zero", "device_id": "Device-006", "is_anomaly": True, "ai_loss": 0.0, "ai_threshold": 0.163046, "timestamp": "2026-12-01T00:00:05+00:00"},
    ]
    out = backend_main._transform_history_docs(docs)
    for row in out[:5]:
        assert row["loss"] is None
        assert "0.0000" not in row["description"]
        assert ">" not in row["description"]
        assert "unavailable" in row["description"].lower()
    assert out[5]["loss"] == 0.0
    assert ">" not in out[5]["description"]
    assert "0.0000 >" not in out[5]["description"]
