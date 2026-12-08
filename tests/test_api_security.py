from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os


def _sign(payload: dict) -> str:
    secret = os.environ["DEPIN_API_KEY"].encode("utf-8")
    msg = f"{payload['device_id']}|{payload['temperature']}|{payload['vibration']}|{payload['power_usage']}|{payload['timestamp']}"
    return hmac.new(secret, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def test_public_health_and_stats_endpoints(client):
    r_root = client.get("/")
    assert r_root.status_code == 200
    assert r_root.json()["threshold"] == 0.163046

    assert client.get("/health").status_code == 200
    assert client.get("/api/health").status_code == 200

    r_stats = client.get("/api/public/stats")
    assert r_stats.status_code == 200
    body = r_stats.json()
    assert body["devices"] == 33
    assert isinstance(body["uptime"], (int, float))


def test_protected_routes_reject_unauthenticated_requests(client):
    for route in ("/api/dashboard", "/api/blockchain", "/api/ai-analysis", "/api/history", "/api/fraud-alerts"):
        resp = client.get(route)
        assert resp.status_code == 401


def test_jwt_signup_login_and_dashboard_access_without_api_key(client):
    email = "operator.test@example.com"
    password = "TestPassword123"

    r_signup = client.post("/api/signup", json={"email": email, "password": password, "full_name": "Test Operator"})
    assert r_signup.status_code == 200

    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    token = r_login.json()["access_token"]
    assert token

    # Frontend relies solely on Bearer JWT (no X-API-Key exposed in browser)
    headers = {"Authorization": f"Bearer {token}"}
    r_dash = client.get("/api/dashboard", headers=headers)
    assert r_dash.status_code == 200
    assert r_dash.json()["stats"]["active_devices"] == 33

    r_ai = client.get("/api/ai-analysis", headers=headers)
    assert r_ai.status_code == 200
    ai_json = r_ai.json()
    assert ai_json["lstm_accuracy"] == 78.72
    assert ai_json["gnn_accuracy"] == 89.52


def test_process_data_hmac_and_schema_enforcement(client):
    headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
    now_iso = datetime.now(timezone.utc).isoformat()

    unsigned_payload = {
        "device_id": "Device-000",
        "temperature": 22.5,
        "vibration": 0.25,
        "power_usage": 2.5,
        "pressure": 110.0,
        "timestamp": now_iso,
    }
    assert client.post("/api/process_data", json=unsigned_payload, headers=headers).status_code == 403

    forged = dict(unsigned_payload, signature="0" * 64)
    assert client.post("/api/process_data", json=forged, headers=headers).status_code == 403

    stale = dict(unsigned_payload, timestamp=(datetime.now(timezone.utc) - timedelta(hours=48)).isoformat())
    stale["signature"] = _sign(stale)
    assert client.post("/api/process_data", json=stale, headers=headers).status_code == 403

    malformed = {"device_id": "Device-000", "temperature": "bad-string", "vibration": 0.2, "power_usage": 2.0, "timestamp": now_iso}
    assert client.post("/api/process_data", json=malformed, headers=headers).status_code == 422

    signed = dict(unsigned_payload)
    signed["signature"] = _sign(signed)
    r_ok = client.post("/api/process_data", json=signed, headers=headers)
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "Processed"
    assert r_ok.json()["threshold"] == 0.163046


def test_security_attack_challenge_all_real_layers(client):
    headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
    r = client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["tests_run"] == 4
    assert body["all_defended"] is True
    by_type = {item["attack_type"]: item for item in body["results"]}
    assert by_type["bruteforce"]["status"] == "BLOCKED"
    assert by_type["flood"]["status"] == "BLOCKED"
    assert by_type["flood"]["http_status"] == 429
    assert by_type["malformed"]["status"] == "BLOCKED"
    assert by_type["slowite"]["status"] == "DETECTED_BY_AI"
