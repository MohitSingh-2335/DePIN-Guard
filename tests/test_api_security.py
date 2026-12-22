from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os


def _sign(payload: dict) -> str:
    import json
    secret = os.environ["DEPIN_API_KEY"].encode("utf-8")
    msg = json.dumps({
        "v": 1,
        "device_id": str(payload["device_id"]),
        "temperature": float(payload["temperature"]),
        "vibration": float(payload["vibration"]),
        "power_usage": float(payload["power_usage"]),
        "pressure": float(payload.get("pressure", 0.0)),
        "current_avg": float(payload.get("current_avg", 0.12)),
        "voltage_avg": float(payload.get("voltage_avg", 217.5)),
        "timestamp": str(payload["timestamp"]),
    }, sort_keys=True, separators=(",", ":"))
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


def test_ordinary_user_cannot_reset_or_export_and_signup_ignores_role(client):
    import main as backend_main
    from routes import auth as auth_mod

    api_headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
    email = "normal.rbac@example.com"
    password = "TestPassword123"

    r_signup = client.post(
        "/api/signup",
        json={"email": email, "password": password, "full_name": "Normal User", "role": "admin"},
    )
    assert r_signup.status_code == 200
    assert auth_mod.fallback_users[email].get("role", "user") == "user"

    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    user_headers = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

    now_iso = datetime.now(timezone.utc).isoformat()
    sample = {
        "device_id": "Device-000",
        "temperature": 22.5,
        "vibration": 0.25,
        "power_usage": 2.5,
        "pressure": 110.0,
        "timestamp": now_iso,
    }
    sample["signature"] = _sign(sample)
    assert client.post("/api/process_data", json=sample, headers=api_headers).status_code == 200
    scans_before = backend_main.system_state["dashboard"]["total_scans"]
    history_before = len(backend_main.system_state["history"])
    assert scans_before >= 1
    assert history_before >= 1

    r_reset = client.post("/api/data/reset", headers=user_headers)
    assert r_reset.status_code == 403
    assert backend_main.system_state["dashboard"]["total_scans"] == scans_before
    assert len(backend_main.system_state["history"]) == history_before

    r_export = client.get("/api/data/export", headers=user_headers)
    assert r_export.status_code == 403

    r_key_reset = client.post("/api/data/reset", headers=api_headers)
    assert r_key_reset.status_code == 200
    assert backend_main.system_state["dashboard"]["total_scans"] == 0


def test_admin_role_can_reset_and_export(client):
    from routes import auth as auth_mod

    email = "admin.rbac@example.com"
    password = "AdminPassword123"
    assert client.post("/api/signup", json={"email": email, "password": password, "full_name": "Admin User"}).status_code == 200
    auth_mod.fallback_users[email]["role"] = "admin"

    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    admin_headers = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

    assert client.get("/api/data/export", headers=admin_headers).status_code == 200
    assert client.post("/api/data/reset", headers=admin_headers).status_code == 200


def test_refresh_token_rejected_on_protected_and_auth_routes(client):
    email = "refresh.check@example.com"
    password = "TestPassword123"
    client.post("/api/signup", json={"email": email, "password": password, "full_name": "Refresh Check"})
    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    refresh_headers = {"Authorization": f"Bearer {r_login.json()['refresh_token']}"}

    assert client.get("/api/dashboard", headers=refresh_headers).status_code == 401
    assert client.get("/api/blockchain", headers=refresh_headers).status_code == 401
    assert client.get("/profile", headers=refresh_headers).status_code == 401
    assert client.post("/change-password", json={"current_password": password, "new_password": "NewPassword123"}, headers=refresh_headers).status_code == 401
    assert client.post("/api/data/reset", headers=refresh_headers).status_code == 401
    assert client.get("/api/data/export", headers=refresh_headers).status_code == 401
    assert client.post("/submit-data", json={"hello": "world"}, headers=refresh_headers).status_code == 401


def test_missing_pyjwt_fails_closed_in_fresh_subprocess():
    import subprocess
    import sys

    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    env = os.environ.copy()
    env.update({
        "DEPIN_API_KEY": "test-depin-api-key-0123456789abcdef",
        "JWT_SECRET_KEY": "test-jwt-secret-key-0123456789abcdef",
        "AUTONOMOUS_FEEDER": "false",
        "MONGODB_URI": "mongodb://127.0.0.1:29999/depin_test_offline",
        "FABRIC_GATEWAY_URL": "",
    })
    code = (
        f"import sys; sys.modules['jwt'] = None; "
        f"sys.path.insert(0, r'{root_dir}\\backend'); "
        f"import main"
    )
    proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode != 0, f"Expected startup failure without PyJWT, got exit 0: {proc.stdout}"


def test_login_rate_limit_enforced(client):
    import main as backend_main

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    try:
        statuses = [
            client.post("/api/login", json={"email": "nobody@example.com", "password": "WrongPassword123"}).status_code
            for _ in range(12)
        ]
        assert 429 in statuses, f"Expected HTTP 429 from login rate limit, got: {statuses}"
    finally:
        if hasattr(backend_main.limiter, "reset"):
            backend_main.limiter.reset()


def test_hmac_rejects_mutation_of_every_telemetry_field(client):
    headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
    now_iso = datetime.now(timezone.utc).isoformat()
    base = {
        "device_id": "Device-000",
        "temperature": 22.5,
        "vibration": 0.25,
        "power_usage": 2.5,
        "pressure": 110.0,
        "current_avg": 0.12,
        "voltage_avg": 217.5,
        "timestamp": now_iso,
    }
    sig = _sign(base)
    mutations = [
        ("device_id", "Device-001"),
        ("temperature", 23.5),
        ("vibration", 0.55),
        ("power_usage", 3.5),
        ("pressure", 190.0),
        ("current_avg", 4.5),
        ("voltage_avg", 230.0),
        ("timestamp", (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()),
    ]
    for field, new_val in mutations:
        tampered = dict(base, **{field: new_val}, signature=sig)
        resp = client.post("/api/process_data", json=tampered, headers=headers)
        assert resp.status_code == 403, f"Mutating {field} was not rejected (got {resp.status_code})"


def test_internal_telemetry_pipeline_rejects_unsigned_payload():
    import asyncio
    import pytest
    from fastapi import HTTPException
    import main as backend_main

    unsigned = backend_main.SensorData(
        device_id="Device-000",
        temperature=22.5,
        vibration=0.25,
        power_usage=2.5,
        pressure=110.0,
        timestamp=datetime.now(timezone.utc).isoformat(),
        signature="",
    )
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(backend_main._execute_telemetry_pipeline(unsigned))
    assert exc_info.value.status_code == 403


def test_websocket_requires_valid_access_token(client):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    email = "ws.auth@example.com"
    password = "TestPassword123"
    client.post("/api/signup", json={"email": email, "password": password, "full_name": "WS Auth"})
    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    access_tok = r_login.json()["access_token"]
    refresh_tok = r_login.json()["refresh_token"]

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live"):
            pass

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/live?token={refresh_tok}"):
            pass

    with client.websocket_connect(f"/ws/live?token={access_tok}") as ws:
        assert ws is not None


def test_cors_blocks_arbitrary_vercel_and_render_origins(client):
    for bad_origin in ("https://evil.vercel.app", "https://attacker.onrender.com"):
        resp = client.get("/api/health", headers={"Origin": bad_origin})
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") != bad_origin

    ok = client.get(
        "/api/health",
        headers={"Origin": "https://frontend-zeta-seven-1vermysdae.vercel.app"},
    )
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == "https://frontend-zeta-seven-1vermysdae.vercel.app"


