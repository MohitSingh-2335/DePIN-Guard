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
    adj = build_factory_adjacency_matrix(33)
    model = DeviceGCN(in_features=6, hidden_dim=16, num_classes=2)
    model.eval()
    x = torch.randn(33, 6)
    with torch.inference_mode():
        out = model(x, adj)
    assert out.shape == (33, 2)
    probs = torch.exp(out).sum(dim=1)
    assert torch.allclose(probs, torch.ones(33), atol=1e-4)


def test_backend_gnn_scheduler_function_runs_cleanly():
    import main as backend_main

    backend_main.anomaly_detector.predict("Device-000", 22.5, 0.25, 2.5, 110.0, 0.12, 217.5)
    backend_main.run_gnn_analysis()
    if backend_main.GNN_ACTIVE:
        assert backend_main.system_state["ai"]["gnn_last_run"] is not None
        assert 0 <= backend_main.system_state["ai"]["gnn_flagged_nodes"] <= 33
