import main as backend_main
import run as stack_runner
from iot import data_ingestor
from iot.data_ingestor import (
    DEVICES,
    build_ingest_url,
    format_status,
    load_industrial_datasets,
    next_backoff_seconds,
    sign_payload,
)


def test_dual_industrial_datasets_load_all_6_channels():
    records = load_industrial_datasets(start_ts_offset=275, max_timestamps=25)
    assert len(records) == 25
    required = {"temperature", "vibration", "power_usage", "current_avg", "voltage_avg", "pressure", "is_anomaly"}
    for rec in records:
        assert required.issubset(rec.keys())


def test_ingestor_signature_matches_backend_verifier():
    sample = {
        "device_id": "Device-005",
        "temperature": 23.1,
        "vibration": 0.4,
        "power_usage": 2.9,
        "pressure": 115.2,
        "current_avg": 0.14,
        "voltage_avg": 218.0,
        "timestamp": "2026-12-04T00:00:00+00:00",
    }
    sig = sign_payload(sample)
    sensor_obj = backend_main.SensorData(**sample, signature=sig)
    assert sig == backend_main._sensor_signature(sensor_obj)

    mutated = dict(sample, pressure=999.0)
    assert sign_payload(mutated) != sig
    mutated_curr = dict(sample, current_avg=9.9)
    assert sign_payload(mutated_curr) != sig
    mutated_volt = dict(sample, voltage_avg=250.0)
    assert sign_payload(mutated_volt) != sig


def test_fleet_devices_and_status_formatter():
    assert len(DEVICES) == 33
    normal = format_status("Device-000", temp=22.4, vib=0.3, power=2.5, pressure=115.0)
    assert normal["alert_level"] == "NORMAL"

    critical = format_status("Device-015", temp=35.0, vib=6.2, power=8.5, pressure=10.0, fault_type="emergency_stop")
    assert critical["alert_level"] == "CRITICAL"


def test_ingestor_url_rounding_backoff_single_pass_and_run_py(monkeypatch):
    assert build_ingest_url("http://backend:8000") == "http://backend:8000/api/process_data"
    assert build_ingest_url("http://backend:8000/") == "http://backend:8000/api/process_data"
    assert build_ingest_url("http://backend:8000/api/process_data") == "http://backend:8000/api/process_data"
    assert build_ingest_url("http://backend:8000/api/process-data/") == "http://backend:8000/api/process-data"

    assert next_backoff_seconds(1, 5.0) == 5.0
    assert next_backoff_seconds(2, 5.0) == 10.0
    assert next_backoff_seconds(10, 5.0) == 30.0

    # current_avg uses 3-decimal rounding matching ai-service/train_lstm.py
    rows = load_industrial_datasets(start_ts_offset=0, max_timestamps=5)
    assert any(round(r["current_avg"], 2) != r["current_avg"] for r in rows)

    sent_payloads = []
    sample_records = rows[:2]
    monkeypatch.setattr(data_ingestor, "load_industrial_datasets", lambda: sample_records)
    monkeypatch.setattr(data_ingestor, "STREAM_DELAY", 0.0)

    class _FakeResp:
        status_code = 200
        text = "ok"

    def _fake_post(url, json=None, headers=None, timeout=10):
        sent_payloads.append((url, json))
        return _FakeResp()

    monkeypatch.setattr(data_ingestor.requests, "post", _fake_post)
    data_ingestor.stream_data(continuous_loop=False)
    assert len(sent_payloads) == 2
    assert all(url.endswith("/api/process_data") for url, _ in sent_payloads)

    # run.py wait_for_service fails cleanly on unreachable endpoint
    assert stack_runner.wait_for_service("http://127.0.0.1:29997/api/health", "TestSvc", timeout=1) is False
