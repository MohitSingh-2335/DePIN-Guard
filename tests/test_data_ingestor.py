import main as backend_main
from iot.data_ingestor import DEVICES, format_status, load_industrial_datasets, sign_payload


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
