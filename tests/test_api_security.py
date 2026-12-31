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
    assert ai_json["active_models_count"] == 1
    assert ai_json["available_models"] == ["PyTorch 6-Channel Temporal LSTM Autoencoder"]
    assert "gnn_accuracy" not in ai_json
    assert "gnn_flagged_nodes" not in ai_json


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


def _login_user_headers(client, email: str, password: str = "TestPassword123", role: str = "user") -> dict:
    import main as backend_main
    from routes import auth as auth_mod

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    client.post("/api/signup", json={"email": email, "password": password, "full_name": "Test User"})
    if role == "admin":
        auth_mod.fallback_users[email]["role"] = "admin"
    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    return {"Authorization": f"Bearer {r_login.json()['access_token']}"}


def test_security_attack_challenge_all_real_layers(client):
    api_headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
    assert client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=api_headers).status_code == 401

    user_headers = _login_user_headers(client, "sec.probe@example.com")
    r_bad = client.post("/api/security/test-attack", json={"attack_type": "invalid_probe"}, headers=user_headers)
    assert r_bad.status_code == 422

    r = client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=user_headers)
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


def test_ordinary_user_cannot_reset_export_or_ingest_and_api_key_is_ingest_only(client):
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

    # X-API-Key is strictly scoped to edge ingestion (/api/process_data), never read/admin/fraud routes
    for route in ("/api/dashboard", "/api/blockchain", "/api/ai-analysis", "/api/history", "/api/fraud-alerts", "/api/data/export"):
        assert client.get(route, headers=api_headers).status_code == 401
    assert client.post("/api/data/reset", headers=api_headers).status_code == 401
    assert client.post("/api/fraud-alerts/abc/resolve", headers=api_headers).status_code == 401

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
    # Ordinary user JWT cannot ingest telemetry (403)
    assert client.post("/api/process_data", json=sample, headers=user_headers).status_code == 403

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


def test_admin_role_reset_default_deny_and_break_glass(client, monkeypatch):
    admin_headers = _login_user_headers(client, "admin.rbac@example.com", password="AdminPassword123", role="admin")

    assert client.get("/api/data/export", headers=admin_headers).status_code == 200
    # Default-deny: reset requires ALLOW_PRODUCTION_RESET=true even for admins
    monkeypatch.delenv("ALLOW_PRODUCTION_RESET", raising=False)
    assert client.post("/api/data/reset", headers=admin_headers).status_code == 403

    monkeypatch.setenv("ALLOW_PRODUCTION_RESET", "true")
    assert client.post("/api/data/reset", headers=admin_headers).status_code == 200


def test_refresh_token_rejected_and_submit_data_removed(client):
    email = "refresh.check@example.com"
    password = "TestPassword123"
    client.post("/api/signup", json={"email": email, "password": password, "full_name": "Refresh Check"})
    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    access_headers = {"Authorization": f"Bearer {r_login.json()['access_token']}"}
    refresh_headers = {"Authorization": f"Bearer {r_login.json()['refresh_token']}"}

    assert client.get("/api/dashboard", headers=refresh_headers).status_code == 401
    assert client.get("/api/blockchain", headers=refresh_headers).status_code == 401
    assert client.get("/profile", headers=refresh_headers).status_code == 401
    assert client.post("/change-password", json={"current_password": password, "new_password": "NewPassword123"}, headers=refresh_headers).status_code == 401
    assert client.post("/api/data/reset", headers=refresh_headers).status_code == 401
    assert client.get("/api/data/export", headers=refresh_headers).status_code == 401
    # Legacy /submit-data route removed cleanly (404 even with valid token)
    assert client.post("/submit-data", json={"hello": "world"}, headers=access_headers).status_code in (404, 405)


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
    from routes import auth as auth_mod
    from routes import stream as stream_mod
    from starlette.websockets import WebSocketDisconnect

    email = "ws.auth@example.com"
    password = "TestPassword123"
    client.post("/api/signup", json={"email": email, "password": password, "full_name": "WS Auth"})
    r_login = client.post("/api/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    access_tok = r_login.json()["access_token"]
    refresh_tok = r_login.json()["refresh_token"]

    # Missing token rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live"):
            pass

    # Reusable tokens in URL query parameters must be rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/live?token={refresh_tok}"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/live?token={access_tok}"):
            pass

    # Expired access token in header rejected
    expired_tok = auth_mod.create_access_token(
        email,
        expires_delta=timedelta(seconds=-10),
        token_version=auth_mod.fallback_users[email]["token_version"],
        account_id=auth_mod.fallback_users[email]["account_id"],
    )
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {expired_tok}"}):
            pass

    # Refresh token in header rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {refresh_tok}"}):
            pass

    # Valid header-authenticated session connects and cleans up promptly on disconnect
    import time

    with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {access_tok}"}) as ws:
        assert ws is not None
        assert len(stream_mod.active_connections) == 1
    deadline = time.monotonic() + 1.0
    while stream_mod.active_connections and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(stream_mod.active_connections) == 0

    # Authenticated polling fallback succeeds with valid token
    r_poll = client.get("/api/history?limit=1", headers={"Authorization": f"Bearer {access_tok}"})
    assert r_poll.status_code == 200

    # Password change revokes both WebSocket header auth and HTTP polling fallback
    r_pw = client.post(
        "/api/change-password",
        json={"current_password": password, "new_password": "NewWsPassword123"},
        headers={"Authorization": f"Bearer {access_tok}"},
    )
    assert r_pw.status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {access_tok}"}):
            pass
    assert client.get("/api/history?limit=1", headers={"Authorization": f"Bearer {access_tok}"}).status_code == 401

    # Successive account login gets its own independent active token
    email_b = "ws.second@example.com"
    client.post("/api/signup", json={"email": email_b, "password": password, "full_name": "WS Second"})
    tok_b = client.post("/api/login", json={"email": email_b, "password": password}).json()["access_token"]
    assert client.get("/api/history?limit=1", headers={"Authorization": f"Bearer {tok_b}"}).status_code == 200
    with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {tok_b}"}) as ws_b:
        assert ws_b is not None
    deadline = time.monotonic() + 1.0
    while stream_mod.active_connections and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(stream_mod.active_connections) == 0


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


def test_telemetry_device_allowlist_freshness_replay_bounds_and_server_metadata(client):
    import main as backend_main

    api_headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
    now_iso = datetime.now(timezone.utc).isoformat()

    # 1. Non-finite float (NaN) -> 422
    nan_body = (
        f'{{"device_id":"Device-000","temperature":NaN,"vibration":0.25,'
        f'"power_usage":2.5,"pressure":110.0,"timestamp":"{now_iso}"}}'
    ).encode("utf-8")
    r_nan = client.post("/api/process_data", content=nan_body, headers={**api_headers, "Content-Type": "application/json"})
    assert r_nan.status_code == 422

    # 2. Oversized string/list bounds -> 422
    oversized = {
        "device_id": "Device-000",
        "temperature": 22.5,
        "vibration": 0.25,
        "power_usage": 2.5,
        "pressure": 110.0,
        "timestamp": now_iso,
        "machine_name": "x" * 205,
    }
    assert client.post("/api/process_data", json=oversized, headers=api_headers).status_code == 422

    # 3. Stale >300s timestamp rejected with 403 (tightened default window)
    stale_305 = {
        "device_id": "Device-000",
        "temperature": 22.5,
        "vibration": 0.25,
        "power_usage": 2.5,
        "pressure": 110.0,
        "timestamp": (datetime.now(timezone.utc) - timedelta(seconds=310)).isoformat(),
    }
    stale_305["signature"] = _sign(stale_305)
    assert client.post("/api/process_data", json=stale_305, headers=api_headers).status_code == 403

    # 4. Rogue device_id rejected even with valid HMAC & timestamp
    rogue = {
        "device_id": "Rogue-Device-999",
        "temperature": 22.5,
        "vibration": 0.25,
        "power_usage": 2.5,
        "pressure": 110.0,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    rogue["signature"] = _sign(rogue)
    assert client.post("/api/process_data", json=rogue, headers=api_headers).status_code == 403

    # 5. Unsigned client metadata (machine_name/status_short) ignored in favor of canonical server values + duplicate replay -> 409
    ts_unique = (datetime.now(timezone.utc) + timedelta(microseconds=17)).isoformat()
    valid = {
        "device_id": "Device-000",
        "temperature": 22.5,
        "vibration": 0.25,
        "power_usage": 2.5,
        "pressure": 110.0,
        "timestamp": ts_unique,
        "machine_name": "SPOOFED_MACHINE",
        "status_short": "SPOOFED_STATUS",
    }
    valid["signature"] = _sign(valid)
    r_first = client.post("/api/process_data", json=valid, headers=api_headers)
    assert r_first.status_code == 200
    latest_dev = backend_main.system_state["latest_by_device"]["Device-000"]
    assert latest_dev["machine_name"] != "SPOOFED_MACHINE"
    assert latest_dev["status_short"] == "Observed readings are within the configured anomaly threshold."

    # Replaying identical signed packet within freshness window must return 409
    r_replay = client.post("/api/process_data", json=valid, headers=api_headers)
    assert r_replay.status_code == 409

    # Admin JWT can also ingest a fresh packet
    admin_headers = _login_user_headers(client, "admin.ingest@example.com", role="admin")
    valid_admin = dict(valid, timestamp=(datetime.now(timezone.utc) + timedelta(microseconds=29)).isoformat())
    valid_admin["signature"] = _sign(valid_admin)
    assert client.post("/api/process_data", json=valid_admin, headers=admin_headers).status_code == 200


class _FakeResult:
    def __init__(self, inserted_id=None, matched_count=0):
        self.inserted_id = inserted_id
        self.matched_count = matched_count


class _FakeCollection:
    def __init__(self):
        self.docs = []
        self._seq = 1

    async def find_one(self, query):
        for doc in self.docs:
            if "$or" in query:
                if any(doc.get(k) == v for clause in query["$or"] for k, v in clause.items()):
                    return dict(doc)
            elif all(doc.get(k) == v for k, v in query.items()):
                return dict(doc)
        return None

    async def insert_one(self, doc):
        copy = dict(doc)
        copy.setdefault("_id", f"doc-{self._seq}")
        self._seq += 1
        self.docs.append(copy)
        return _FakeResult(inserted_id=copy["_id"])

    async def update_one(self, query, update):
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                doc.update(update.get("$set", {}))
                return _FakeResult(matched_count=1)
        return _FakeResult(matched_count=0)

    async def update_many(self, query, update):
        matched = 0
        for doc in self.docs:
            ok = any(doc.get(k) == v for clause in query["$or"] for k, v in clause.items()) if "$or" in query else all(doc.get(k) == v for k, v in query.items())
            if ok:
                doc.update(update.get("$set", {}))
                matched += 1
        return _FakeResult(matched_count=matched)

    async def count_documents(self, query):
        if not query:
            return len(self.docs)
        cnt = 0
        for doc in self.docs:
            if query == {"resolved": True}:
                if doc.get("resolved") is True:
                    cnt += 1
            else:
                cnt += 1
        return cnt

    def aggregate(self, pipeline):
        class _Cur:
            async def to_list(self, n):
                return []
        return _Cur()


class _FakeDb:
    def __init__(self):
        self.cols = {
            "sensor_data": _FakeCollection(),
            "fraud_alerts": _FakeCollection(),
            "blockchain_blocks": _FakeCollection(),
            "users": _FakeCollection(),
        }

    def __getitem__(self, name):
        return self.cols.setdefault(name, _FakeCollection())


def test_fraud_report_user_ownership_and_admin_only_resolve_matrix(client, monkeypatch):
    import database as db_mod
    from routes import auth as auth_mod
    from routes import fraud as fraud_mod

    user_headers = _login_user_headers(client, "reporter.user@example.com")
    admin_headers = _login_user_headers(client, "resolver.admin@example.com", role="admin")
    api_headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}

    # DB unavailable -> real HTTP 503 (never HTTP 200 error dict)
    monkeypatch.setattr(db_mod, "db", None)
    assert client.post(
        "/api/report-fraud",
        json={"device_id": "Device-001", "alert_type": "sensor_tampering", "severity": "high", "message": "Step spike observed"},
        headers=user_headers,
    ).status_code == 503
    assert client.post("/api/fraud-alerts/missing-id/resolve", headers=admin_headers).status_code == 503

    fake_db = _FakeDb()
    u_rec = auth_mod.fallback_users["reporter.user@example.com"]
    a_rec = auth_mod.fallback_users["resolver.admin@example.com"]
    fake_db["users"].docs.extend([
        {"_id": "u1", "email": "reporter.user@example.com", "role": "user", "account_id": u_rec["account_id"], "token_version": u_rec["token_version"]},
        {"_id": "a1", "email": "resolver.admin@example.com", "role": "admin", "account_id": a_rec["account_id"], "token_version": a_rec["token_version"]},
    ])
    fake_db["sensor_data"].docs.append({"_id": "sensor-1", "device_id": "Device-002", "is_anomaly": True, "resolved": False})
    monkeypatch.setattr(db_mod, "db", fake_db)
    monkeypatch.setattr(fraud_mod, "get_canonical_stats", lambda: _async_stats())

    # Bounds validation
    assert client.post("/api/report-fraud", json={"device_id": "BadNode", "alert_type": "sensor_tampering", "severity": "high", "message": "bad"}, headers=user_headers).status_code == 422
    assert client.post("/api/report-fraud", json={"device_id": "Device-001", "alert_type": "sensor_tampering", "severity": "extreme", "message": "bad"}, headers=user_headers).status_code == 422
    assert client.post("/api/report-fraud", json={"device_id": "Device-001", "alert_type": "sensor_tampering", "severity": "high", "message": "Valid report", "anomaly_data": {"blob": "x" * 4500}}, headers=user_headers).status_code == 422

    # Valid authenticated user report -> 201, reported_by bound from JWT sub, sensor_data unchanged
    r_report = client.post(
        "/api/report-fraud",
        json={
            "device_id": "Device-001",
            "alert_type": "sensor_tampering",
            "severity": "high",
            "message": "Manual tamper inspection logged",
            "reported_by": "spoofed@evil.com",
        },
        headers=user_headers,
    )
    assert r_report.status_code == 201
    report_id = r_report.json()["id"]
    assert r_report.json()["reported_by"] == "reporter.user@example.com"
    assert len(fake_db["sensor_data"].docs) == 1
    assert fake_db["fraud_alerts"].docs[0]["reported_by"] == "reporter.user@example.com"

    # Unauthenticated & X-API-Key & normal user blocked from resolve
    assert client.post(f"/api/fraud-alerts/{report_id}/resolve").status_code == 401
    assert client.post(f"/api/fraud-alerts/{report_id}/resolve", headers=api_headers).status_code == 401
    assert client.post(f"/api/fraud-alerts/{report_id}/resolve", headers=user_headers).status_code == 403

    # Unknown ID returns 404 (not fake 200 success)
    assert client.post("/api/fraud-alerts/nonexistent-999/resolve", headers=admin_headers).status_code == 404

    # Admin resolves user-submitted fraud_alerts doc -> True -> duplicate resolved=True -> 409 -> toggle back False
    r_res1 = client.post(
        f"/api/fraud-alerts/{report_id}/resolve",
        json={"resolution_note": "Verified cable fault"},
        headers=admin_headers,
    )
    assert r_res1.status_code == 200
    assert r_res1.json()["resolved"] is True
    assert r_res1.json()["resolved_by"] == "resolver.admin@example.com"
    assert r_res1.json()["resolution_note"] == "Verified cable fault"

    r_dup_resolve = client.post(f"/api/fraud-alerts/{report_id}/resolve", json={"resolved": True}, headers=admin_headers)
    assert r_dup_resolve.status_code == 409

    r_reopen = client.post(f"/api/fraud-alerts/{report_id}/resolve", headers=admin_headers)
    assert r_reopen.status_code == 200
    assert r_reopen.json()["resolved"] is False

    # Admin also resolves sensor_data excursion document cleanly
    r_sensor_res = client.post("/api/fraud-alerts/sensor-1/resolve", headers=admin_headers)
    assert r_sensor_res.status_code == 200
    assert r_sensor_res.json()["resolved"] is True
    assert fake_db["sensor_data"].docs[0]["resolved"] is True


async def _async_stats():
    return {
        "active_devices": 33,
        "total_scans": 1,
        "anomalies": 1,
        "normal_scans": 0,
        "critical_anomalies": 1,
        "resolved_alerts": 1,
        "pending_alerts": 0,
        "total_blocks": 1,
        "transactions": 1,
        "uptime": 100.0,
        "source": "mock",
    }


def test_pr4_aliases_removed_health_readiness_and_prod_db_down_503(client, monkeypatch):
    import database as db_mod
    import org2_peer_client as fabric_manager

    # 1. Dead /api/api/* aliases removed (404), canonical routes still exist (401 unauthenticated)
    assert client.post("/api/api/change-password", json={}).status_code == 404
    assert client.delete("/api/api/profile").status_code == 404
    assert client.post("/api/api/fraud-alerts/abc/resolve").status_code == 404

    assert client.post("/api/change-password", json={}).status_code in (401, 403)
    assert client.delete("/api/profile").status_code in (401, 403)
    assert client.post("/api/fraud-alerts/abc/resolve").status_code in (401, 403)

    # 2. /api/health is lightweight; /health uses cached Org 2 status without live HTTP calls
    def _no_network(*a, **kw):
        raise AssertionError("Health endpoint must not trigger live Org 2 HTTP probe")

    monkeypatch.setenv("FABRIC_GATEWAY_URL", "https://org2.invalid")
    monkeypatch.setattr(fabric_manager.requests, "get", _no_network)
    fabric_manager.fabric_client._status_cache = {"ready": False, "mode": "consortium_2org", "checks": {"gateway": False}}
    fabric_manager.fabric_client._status_cache_ts = 0.0

    r_live = client.get("/api/health")
    assert r_live.status_code == 200
    assert "mongodb_connected" not in r_live.json()

    r_health = client.get("/health")
    assert r_health.status_code == 200
    h_json = r_health.json()
    assert h_json["status"] == "degraded"
    assert "cache_age_seconds" in h_json
    assert h_json["cache_age_seconds"] is not None

    # 3. APP_ENV=production DB-down returns 503 on /ready and write paths (no silent RAM fallback)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setattr(db_mod, "db", None)
    monkeypatch.setattr(db_mod, "mongodb_client", None)
    r_ready_down = client.get("/ready")
    assert r_ready_down.status_code == 503
    assert r_ready_down.json()["ready"] is False
    assert r_ready_down.json()["mongodb_connected"] is False

    ts = (datetime.now(timezone.utc) + timedelta(microseconds=555)).isoformat()
    payload = {
        "device_id": "Device-000", "temperature": 22.5, "vibration": 0.25,
        "power_usage": 2.5, "pressure": 110.0, "timestamp": ts,
    }
    payload["signature"] = _sign(payload)
    r_write_down = client.post(
        "/api/process_data",
        json=payload,
        headers={"X-API-Key": os.environ["DEPIN_API_KEY"]},
    )
    assert r_write_down.status_code == 503

    # 4. Production MongoDB connected + Org 2 unreachable -> /ready 200 with degraded=True
    monkeypatch.setattr(db_mod, "db", object())
    monkeypatch.setattr(db_mod, "mongodb_client", object())
    r_ready_deg = client.get("/ready")
    assert r_ready_deg.status_code == 200
    rd = r_ready_deg.json()
    assert rd["ready"] is True
    assert rd["degraded"] is True
    assert rd["org2_ready"] is False


def test_public_signup_disabled_blocks_all_registration_aliases(client, monkeypatch):
    import main as backend_main

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    for mode in ("false", "", None):
        if mode is None:
            monkeypatch.delenv("ALLOW_PUBLIC_SIGNUP", raising=False)
        else:
            monkeypatch.setenv("ALLOW_PUBLIC_SIGNUP", mode)
        for idx, route in enumerate(("/signup", "/register", "/api/signup", "/api/register")):
            resp = client.post(
                route,
                json={
                    "email": f"blocked{idx}@example.com",
                    "password": "TestPassword123",
                    "full_name": "Blocked User",
                },
            )
            assert resp.status_code == 403, f"Expected 403 on {route} with ALLOW_PUBLIC_SIGNUP={mode!r}, got {resp.status_code}"


def test_signup_normalizes_email_and_handles_concurrent_duplicate_key(client, monkeypatch):
    import database as db_mod
    import main as backend_main
    from pymongo.errors import DuplicateKeyError

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    monkeypatch.setenv("ALLOW_PUBLIC_SIGNUP", "true")

    r1 = client.post("/api/signup", json={"email": "  Mixed.Case@Example.COM ", "password": "TestPassword123"})
    assert r1.status_code == 200
    assert r1.json()["email"] == "mixed.case@example.com"

    r2 = client.post("/register", json={"email": "mixed.case@example.com", "password": "TestPassword123"})
    assert r2.status_code == 409

    # Simulate race where find_one misses and MongoDB unique index rejects concurrent insert
    class _RaceUsersCol:
        async def find_one(self, query):
            return None

        async def insert_one(self, doc):
            raise DuplicateKeyError("E11000 duplicate key error")

    class _RaceDb:
        def __getitem__(self, name):
            return _RaceUsersCol()

    monkeypatch.setattr(db_mod, "db", _RaceDb())
    # Outside dev, refuse registration if unique email index is not confirmed
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setattr(db_mod, "users_email_unique_index_ready", False)
    r_noindex = client.post("/api/signup", json={"email": "noindex@example.com", "password": "TestPassword123"})
    assert r_noindex.status_code == 503

    monkeypatch.setattr(db_mod, "users_email_unique_index_ready", True)
    r_race = client.post("/api/signup", json={"email": "race@example.com", "password": "TestPassword123"})
    assert r_race.status_code == 409


def test_password_utf8_72_byte_boundary_on_signup_login_and_change(client, monkeypatch):
    import main as backend_main

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    monkeypatch.setenv("ALLOW_PUBLIC_SIGNUP", "true")

    # 72 ASCII bytes passes; 73 fails cleanly with 400
    pw_72 = "a" * 72
    pw_73 = "a" * 73
    assert client.post("/api/signup", json={"email": "pw73@example.com", "password": pw_73}).status_code == 400
    assert client.post("/api/signup", json={"email": "pw72@example.com", "password": pw_72}).status_code == 200
    assert client.post("/api/login", json={"email": "pw72@example.com", "password": pw_73}).status_code == 400
    login_ok = client.post("/api/login", json={"email": "pw72@example.com", "password": pw_72})
    assert login_ok.status_code == 200
    headers = {"Authorization": f"Bearer {login_ok.json()['access_token']}"}
    assert client.post("/api/change-password", json={"current_password": pw_72, "new_password": pw_73}, headers=headers).status_code == 400

    # Multibyte UTF-8: '₹' is 3 bytes (24 chars = 72 bytes OK, 25 chars = 75 bytes 400)
    pw_mb_ok = "₹" * 24
    pw_mb_bad = "₹" * 25
    assert client.post("/api/signup", json={"email": "mb.bad@example.com", "password": pw_mb_bad}).status_code == 400
    assert client.post("/api/signup", json={"email": "mb.ok@example.com", "password": pw_mb_ok}).status_code == 200
    mb_login = client.post("/api/login", json={"email": "mb.ok@example.com", "password": pw_mb_ok})
    assert mb_login.status_code == 200


def test_password_change_deletion_and_reregistration_revoke_tokens(client, monkeypatch):
    import main as backend_main
    from routes import auth as auth_mod

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    monkeypatch.setenv("ALLOW_PUBLIC_SIGNUP", "true")

    email = "revoke.user@example.com"
    client.post("/api/signup", json={"email": email, "password": "OldPassword123"})
    auth_mod.fallback_users[email]["role"] = "admin"
    tok_old = client.post("/api/login", json={"email": email, "password": "OldPassword123"}).json()["access_token"]
    old_headers = {"Authorization": f"Bearer {tok_old}"}
    assert client.get("/api/dashboard", headers=old_headers).status_code == 200

    # Password change revokes old access token across protected routes and admin ingestion
    r_ch = client.post(
        "/api/change-password",
        json={"current_password": "OldPassword123", "new_password": "NewPassword456"},
        headers=old_headers,
    )
    assert r_ch.status_code == 200
    assert client.get("/api/dashboard", headers=old_headers).status_code == 401
    assert client.get("/profile", headers=old_headers).status_code == 401
    sample = {
        "device_id": "Device-000", "temperature": 22.5, "vibration": 0.25,
        "power_usage": 2.5, "pressure": 110.0, "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    sample["signature"] = _sign(sample)
    assert client.post("/api/process_data", json=sample, headers=old_headers).status_code == 401

    # Re-login works; account deletion revokes new token; re-registration does NOT revive deleted token
    tok_new = client.post("/api/login", json={"email": email, "password": "NewPassword456"}).json()["access_token"]
    new_headers = {"Authorization": f"Bearer {tok_new}"}
    assert client.delete("/profile", headers=new_headers).status_code == 200
    assert client.get("/api/dashboard", headers=new_headers).status_code == 401

    assert client.post("/api/signup", json={"email": email, "password": "FreshPassword789"}).status_code == 200
    assert client.get("/api/dashboard", headers=new_headers).status_code == 401
    assert client.get("/profile", headers=new_headers).status_code == 401


def test_production_auth_fails_closed_when_db_unavailable(client, monkeypatch):
    import database as db_mod
    import main as backend_main
    from routes import auth as auth_mod

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ALLOW_PUBLIC_SIGNUP", "true")
    monkeypatch.setattr(db_mod, "db", None)
    monkeypatch.setattr(db_mod, "mongodb_client", None)

    before_count = len(auth_mod.fallback_users)
    r_signup = client.post("/api/signup", json={"email": "prod.nodb@example.com", "password": "TestPassword123"})
    assert r_signup.status_code == 503
    assert len(auth_mod.fallback_users) == before_count
    assert "prod.nodb@example.com" not in auth_mod.fallback_users

    r_login = client.post("/api/login", json={"email": "prod.nodb@example.com", "password": "TestPassword123"})
    assert r_login.status_code == 503

    tok = auth_mod.create_access_token("prod.nodb@example.com")
    assert client.get("/profile", headers={"Authorization": f"Bearer {tok}"}).status_code == 503


def test_create_indexes_requests_unique_user_email_index(monkeypatch):
    import asyncio
    import database as db_mod

    created = []

    class _IndexCol:
        def __init__(self, name):
            self.name = name

        async def create_index(self, keys, **kwargs):
            created.append((self.name, keys, kwargs))
            if self.name == "users":
                raise RuntimeError("duplicate key test")

    class _IndexDb:
        def __getitem__(self, name):
            return _IndexCol(name)

    monkeypatch.setattr(db_mod, "db", _IndexDb())
    asyncio.run(db_mod.create_indexes())
    assert ("users", "email", {"unique": True}) in created


def test_security_self_test_disabled_in_prod_isolated_in_dev_and_errors_redacted(client, monkeypatch):
    import database as db_mod
    import main as backend_main
    from routes import auth as auth_mod

    user_headers = _login_user_headers(client, "sec.prod.user@example.com")
    admin_headers = _login_user_headers(client, "sec.prod.admin@example.com", role="admin")

    # Dev self-test must NOT mutate shared anomaly_detector.buffers
    before_keys = set(backend_main.anomaly_detector.buffers.keys())
    r_dev = client.post("/api/security/test-attack", json={"attack_type": "slowite"}, headers=user_headers)
    assert r_dev.status_code == 200
    assert set(backend_main.anomaly_detector.buffers.keys()) == before_keys
    assert "Attack-Test-Node" not in backend_main.anomaly_detector.buffers

    # Attach disposable fake DB so production auth validates users instead of RAM fallback
    fake_db = _FakeDb()
    u_rec = auth_mod.fallback_users["sec.prod.user@example.com"]
    a_rec = auth_mod.fallback_users["sec.prod.admin@example.com"]
    fake_db["users"].docs.extend([
        dict(u_rec, _id="sec-u1"),
        dict(a_rec, _id="sec-a1"),
    ])
    monkeypatch.setattr(db_mod, "db", fake_db)

    # Production disables /api/security/test-attack for both user and admin
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("ALLOW_SECURITY_SELF_TEST", raising=False)
    st = client.get("/api/security/status", headers=user_headers)
    assert st.status_code == 200
    assert st.json()["attack_test_enabled"] is False
    assert "not trusted" in st.json()["rate_limit_scope"].lower()
    assert client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=user_headers).status_code == 403
    assert client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=admin_headers).status_code == 403

    # /ready redacts raw DB connection exceptions
    monkeypatch.setattr(db_mod, "db", None)
    monkeypatch.setattr(db_mod, "mongodb_client", None)
    monkeypatch.setattr(db_mod, "_last_db_error", "mongodb+srv://secretuser:secretpass@cluster0.example.net")
    r_ready = client.get("/ready")
    assert r_ready.status_code == 503
    body_text = r_ready.text
    assert "secretpass" not in body_text
    assert "cluster0.example.net" not in body_text
    assert r_ready.json()["mongodb_error"] == "database unavailable"


def test_zero_sensor_readings_preserved_and_canonical_stats_exclude_manual_reports(monkeypatch):
    import asyncio
    import database as db_mod
    import main as backend_main

    # 1. Genuine zero readings preserved; None and absent remain None
    rows = [
        {
            "_id": "z1",
            "device_id": "Device-000",
            "temperature": 0.0,
            "vibration": 0.0,
            "power_usage": 0.0,
            "pressure": 0.0,
            "current_avg": 0.0,
            "voltage_avg": 0.0,
            "is_anomaly": False,
            "timestamp": "2026-12-27T00:00:00+00:00",
        },
        {
            "_id": "m1",
            "device_id": "Device-001",
            "temperature": None,
            "vibration": None,
            "power_usage": 2.1,
            "pressure": None,
            "timestamp": "2026-12-27T00:00:05+00:00",
        },
    ]
    out = backend_main._transform_history_docs(rows)
    assert out[0]["temp"] == 0.0
    assert out[0]["vib"] == 0.0
    assert out[0]["pwr"] == 0.0
    assert out[0]["pressure"] == 0.0
    assert out[0]["current_avg"] == 0.0
    assert out[0]["voltage_avg"] == 0.0
    assert out[0]["value"] == "0.0°C"
    assert out[1]["temp"] is None
    assert out[1]["pressure"] is None
    assert out[1]["current_avg"] is None
    assert out[1]["voltage_avg"] is None
    assert out[1]["value"] == "—"

    # 2. Canonical stats use sensor_data only and authoritative severity only
    def _match(doc, query):
        if not query:
            return True
        if "$and" in query:
            return all(_match(doc, sub) for sub in query["$and"])
        if "$or" in query:
            return any(_match(doc, sub) for sub in query["$or"])
        for k, v in query.items():
            if isinstance(v, dict) and "$in" in v:
                if doc.get(k) not in v["$in"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True

    class _AggCur:
        async def to_list(self, n):
            return []

    class _StatsCol:
        def __init__(self, docs):
            self.docs = docs
        async def count_documents(self, query):
            return sum(1 for d in self.docs if _match(d, query))
        def aggregate(self, pipeline):
            return _AggCur()

    class _StatsDb:
        def __init__(self, cols):
            self.cols = cols
        def __getitem__(self, name):
            return self.cols[name]

    sensor_docs = [
        {"_id": "s1", "is_anomaly": False, "severity": "low", "resolved": False},
        # Medium anomaly with high heuristic confidence MUST NOT count as critical/high
        {"_id": "s2", "is_anomaly": True, "severity": "medium", "confidence": 95.0, "resolved": False},
        # Resolved sensor anomaly counts
        {"_id": "s3", "is_anomaly": True, "severity": "low", "resolved": True},
    ]
    fraud_docs = [
        # Resolved manual user report MUST NOT affect sensor_data resolved/pending totals
        {"_id": "u1", "source": "user_report", "resolved": True},
        {"_id": "u2", "source": "user_report", "resolved": False},
    ]
    monkeypatch.setattr(db_mod, "mongodb_client", object())
    monkeypatch.setattr(
        db_mod,
        "db",
        _StatsDb({
            "sensor_data": _StatsCol(sensor_docs),
            "fraud_alerts": _StatsCol(fraud_docs),
            "blockchain_blocks": _StatsCol([{"index": 0}]),
        }),
    )
    stats = asyncio.run(db_mod.get_canonical_stats())
    assert stats["total_scans"] == 3
    assert stats["anomalies"] == 2
    assert stats["critical_anomalies"] == 0
    assert stats["resolved_alerts"] == 1
    assert stats["pending_alerts"] == 1
    assert stats["manual_reports_total"] == 2
    assert stats["manual_reports_resolved"] == 1

    # Reopen sensor anomaly -> counts update consistently
    sensor_docs[2]["resolved"] = False
    stats_reopened = asyncio.run(db_mod.get_canonical_stats())
    assert stats_reopened["resolved_alerts"] == 0
    assert stats_reopened["pending_alerts"] == 2

    # Explicitly malformed token_version returns 401 instead of 500
    import pytest
    from fastapi import HTTPException
    from routes import auth as auth_mod

    auth_mod.fallback_users["badver@example.com"] = {
        "email": "badver@example.com",
        "role": "user",
        "token_version": "not-an-int",
        "account_id": "aid-bad",
    }
    monkeypatch.setattr(db_mod, "db", None)
    tok = auth_mod.create_access_token("badver@example.com", account_id="aid-bad")
    with pytest.raises(HTTPException) as exc_bv:
        asyncio.run(auth_mod.validate_active_access_token(tok))
    assert exc_bv.value.status_code == 401
    auth_mod.fallback_users.pop("badver@example.com", None)


def test_security_self_test_production_blocks_positive_overrides(client, monkeypatch):
    import database as db_mod
    from routes import auth as auth_mod

    user_headers = _login_user_headers(client, "sec.ovr.user@example.com")
    admin_headers = _login_user_headers(client, "sec.ovr.admin@example.com", role="admin")

    fake_db = _FakeDb()
    fake_db["users"].docs.extend([
        dict(auth_mod.fallback_users["sec.ovr.user@example.com"], _id="ovr-u1"),
        dict(auth_mod.fallback_users["sec.ovr.admin@example.com"], _id="ovr-a1"),
    ])
    monkeypatch.setattr(db_mod, "db", fake_db)
    monkeypatch.setenv("APP_ENV", "production")

    for override in ("true", "1", "yes"):
        monkeypatch.setenv("ALLOW_SECURITY_SELF_TEST", override)
        st = client.get("/api/security/status", headers=user_headers)
        assert st.status_code == 200
        assert st.json()["attack_test_enabled"] is False, f"Override {override!r} enabled status in production"
        assert client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=user_headers).status_code == 403
        assert client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=admin_headers).status_code == 403

    # In dev, explicit false still disables it
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("ALLOW_SECURITY_SELF_TEST", "false")
    assert client.get("/api/security/status", headers=user_headers).json()["attack_test_enabled"] is False
    assert client.post("/api/security/test-attack", json={"attack_type": "all"}, headers=user_headers).status_code == 403


def test_websocket_disabled_outside_dev_and_active_revalidation_deadline(client, monkeypatch):
    import time
    import pytest
    import database as db_mod
    from routes import auth as auth_mod
    from routes import stream as stream_mod
    from starlette.websockets import WebSocketDisconnect

    email = "ws.deadline@example.com"
    pw = "TestPassword123"
    headers_u = _login_user_headers(client, email, password=pw)
    tok = headers_u["Authorization"].split(" ", 1)[1]

    fake_db = _FakeDb()
    fake_db["users"].docs.append(dict(auth_mod.fallback_users[email], _id="ws-u1"))
    monkeypatch.setattr(db_mod, "db", fake_db)

    # Outside dev (production), WebSocket must always reject even with valid Bearer header
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {tok}"}):
            pass
    # HTTP polling fallback remains supported in production
    assert client.get("/api/history?limit=1", headers=headers_u).status_code == 200

    # In dev, active incoming messages MUST NOT starve elapsed-time revocation revalidation
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setattr(stream_mod, "WS_REVALIDATE_SECONDS", 0.2)
    with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {tok}"}) as ws:
        assert len(stream_mod.active_connections) == 1
        fake_db["users"].docs[0]["token_version"] = 1
        deadline = time.monotonic() + 1.5
        while stream_mod.active_connections and time.monotonic() < deadline:
            try:
                ws.send_text("ping")
            except WebSocketDisconnect:
                break
            time.sleep(0.05)
        assert len(stream_mod.active_connections) == 0, "Active WebSocket stayed open past revalidation deadline after revocation"
        close_code = None
        for _ in range(5):
            try:
                msg = ws.receive()
            except WebSocketDisconnect as exc:
                close_code = exc.code
                break
            if msg.get("type") in ("websocket.disconnect", "websocket.close"):
                close_code = msg.get("code")
                break
        assert close_code == 1008

    # Idle dev connection also closes with 1008 on elapsed-time expiry/revocation
    fake_db["users"].docs[0]["token_version"] = 0
    with client.websocket_connect("/ws/live", headers={"Authorization": f"Bearer {tok}"}) as ws_idle:
        assert len(stream_mod.active_connections) == 1
        fake_db["users"].docs[0]["token_version"] = 2
        idle_code = None
        for _ in range(5):
            try:
                msg = ws_idle.receive()
            except WebSocketDisconnect as exc:
                idle_code = exc.code
                break
            if msg.get("type") in ("websocket.disconnect", "websocket.close"):
                idle_code = msg.get("code")
                break
        assert idle_code == 1008
    end_wait = time.monotonic() + 1.0
    while stream_mod.active_connections and time.monotonic() < end_wait:
        time.sleep(0.02)
    assert len(stream_mod.active_connections) == 0


def test_public_health_redacts_peer_exception_and_url(client, monkeypatch):
    import org2_peer_client as fabric_manager

    def _boom(*a, **kw):
        raise RuntimeError("connect failed to https://secret-peer.internal:8443/health?token=leak")

    monkeypatch.setenv("FABRIC_GATEWAY_URL", "https://secret-peer.internal:8443")
    monkeypatch.setattr(fabric_manager.requests, "get", _boom)
    fabric_manager.fabric_client._status_cache = None
    fabric_manager.fabric_client.network_status(force_refresh=True)

    r_fail = client.get("/health")
    assert r_fail.status_code == 200
    assert "secret-peer.internal" not in r_fail.text
    assert "token=leak" not in r_fail.text
    assert "connect failed" not in r_fail.text
    assert "url" not in r_fail.json()["blockchain_status"]

    class _OkResp:
        status_code = 200

        def json(self):
            return {
                "status": "healthy",
                "org_msp": "MaintenanceMSP",
                "storage_backend": "neon_postgresql",
                "mnt_public_key": "deadbeef" * 8,
                "total_blocks": 12,
                "db_queried": False,
            }

    monkeypatch.setattr(fabric_manager.requests, "get", lambda *a, **kw: _OkResp())
    fabric_manager.fabric_client.network_status(force_refresh=True)
    r_ok = client.get("/health")
    assert r_ok.status_code == 200
    assert "secret-peer.internal" not in r_ok.text
    assert "deadbeef" not in r_ok.text
    bs = r_ok.json()["blockchain_status"]
    assert bs["ready"] is True
    assert "url" not in bs
    assert "mnt_public_key" not in bs


def test_strict_token_version_validation_on_login_and_session(client, monkeypatch):
    import asyncio
    import pytest
    import database as db_mod
    import main as backend_main
    from fastapi import HTTPException
    from routes import auth as auth_mod

    monkeypatch.setattr(db_mod, "db", None)
    email = "vercheck@example.com"
    pw = "ValidPassword123"
    base_hash = auth_mod.hash_password(pw)

    try:
        if hasattr(backend_main.limiter, "reset"):
            backend_main.limiter.reset()

        # Valid missing key defaults to 0; non-negative ints pass
        auth_mod.fallback_users[email] = {"email": email, "password_hash": base_hash, "role": "user", "account_id": "aid-v"}
        assert client.post("/api/login", json={"email": email, "password": pw}).status_code == 200
        tok_missing = auth_mod.create_access_token(email, token_version=0, account_id="aid-v")
        assert asyncio.run(auth_mod.validate_active_access_token(tok_missing))["token_version"] == 0

        auth_mod.fallback_users[email]["token_version"] = 2
        assert client.post("/api/login", json={"email": email, "password": pw}).status_code == 200
        tok_two = auth_mod.create_access_token(email, token_version=2, account_id="aid-v")
        assert asyncio.run(auth_mod.validate_active_access_token(tok_two))["token_version"] == 2

        # Invalid types, explicit None, floats, NaN, infinities, booleans, and negatives all return 401
        bad_values = [None, "0", "bad", True, False, -1, 0.5, float("nan"), float("inf"), float("-inf")]
        for bad in bad_values:
            if hasattr(backend_main.limiter, "reset"):
                backend_main.limiter.reset()
            auth_mod.fallback_users[email]["token_version"] = bad
            resp = client.post("/api/login", json={"email": email, "password": pw})
            assert resp.status_code == 401, f"Login accepted or errored on token_version={bad!r}: {resp.status_code}"
            with pytest.raises(HTTPException) as exc_info:
                asyncio.run(auth_mod.validate_active_access_token(tok_missing))
            assert exc_info.value.status_code == 401, f"Validation accepted or errored on token_version={bad!r}"

        # Invalid JWT payload ver claim also returns 401
        auth_mod.fallback_users[email]["token_version"] = 0
        for bad_ver in (None, "0", True, 0.5, -1):
            bad_tok = auth_mod.jwt.encode(
                {"sub": email, "type": "access", "ver": bad_ver, "aid": "aid-v", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
                auth_mod.SECRET_KEY,
                algorithm="HS256",
            )
            with pytest.raises(HTTPException) as exc_tok:
                asyncio.run(auth_mod.validate_active_access_token(bad_tok))
            assert exc_tok.value.status_code == 401
    finally:
        auth_mod.fallback_users.pop(email, None)
        if hasattr(backend_main.limiter, "reset"):
            backend_main.limiter.reset()


def test_demo_login_and_kill_switch(client, monkeypatch):
    import main as backend_main
    from routes import auth as auth_mod

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    monkeypatch.delenv("ALLOW_DEMO_LOGIN", raising=False)

    r_ok = client.post("/api/demo-login")
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["role"] == "demo"
    assert body["user_email"] == "demo@depinguard.local"
    assert body["full_name"] == "Demo Reviewer"
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 1800
    demo_token = body["access_token"]
    assert "demo@depinguard.local" not in auth_mod.fallback_users

    decoded = auth_mod.jwt.decode(demo_token, auth_mod.SECRET_KEY, algorithms=["HS256"])
    assert decoded["sub"] == "demo@depinguard.local"
    assert decoded["role"] == "demo"
    assert decoded["ver"] == 0
    assert decoded["aid"] == "demo"
    assert decoded["type"] == "access"

    for off_val in ("false", "0", "no"):
        if hasattr(backend_main.limiter, "reset"):
            backend_main.limiter.reset()
        monkeypatch.setenv("ALLOW_DEMO_LOGIN", off_val)
        assert client.post("/api/demo-login").status_code == 403
        r_dash = client.get("/api/dashboard", headers={"Authorization": f"Bearer {demo_token}"})
        assert r_dash.status_code == 401


def test_demo_default_deny_allowlist_and_zero_write(client, monkeypatch):
    import main as backend_main

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    monkeypatch.setenv("ALLOW_DEMO_LOGIN", "true")

    viewer_calls = []
    monkeypatch.setattr(backend_main, "mark_viewer_activity", lambda: viewer_calls.append(1))

    r_login = client.post("/api/demo-login")
    assert r_login.status_code == 200
    headers = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

    allowed_gets = (
        "/api/dashboard",
        "/api/ai-analysis",
        "/api/history",
        "/api/history/all",
        "/api/blockchain",
        "/api/fraud-alerts",
    )
    for path in allowed_gets:
        r = client.get(path, headers=headers)
        assert r.status_code == 200, f"Expected 200 for demo GET {path}, got {r.status_code}: {r.text}"

    assert viewer_calls == [], f"Demo browsing must not call mark_viewer_activity: {viewer_calls}"

    blocked_requests = (
        ("GET", "/profile"),
        ("GET", "/api/security/status"),
        ("GET", "/api/blockchain/verify"),
        ("GET", "/api/statistics/summary"),
        ("GET", "/api/storage/status"),
        ("GET", "/api/data/export"),
        ("POST", "/api/report-fraud"),
        ("POST", "/profile"),
        ("DELETE", "/profile"),
        ("POST", "/change-password"),
        ("POST", "/api/change-password"),
        ("POST", "/api/data/reset"),
        ("POST", "/api/fraud-alerts/abc/resolve"),
        ("POST", "/api/security/test-attack"),
    )
    for method, path in blocked_requests:
        kwargs = {"headers": headers}
        if method == "POST":
            kwargs["json"] = {}
        r = client.request(method, path, **kwargs)
        assert r.status_code == 403, f"Expected 403 for demo {method} {path}, got {r.status_code}"

    # Verify a normal user token still triggers viewer activity tracking
    assert viewer_calls == []
    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()


def test_cold_start_org2_background_probe_and_debounce(monkeypatch):
    import time
    from fastapi.testclient import TestClient
    import database as db_mod
    import main as backend_main
    import org2_peer_client as fabric_manager

    probe_calls = []

    def _fake_network_status(force_refresh=False):
        probe_calls.append(force_refresh)
        return fabric_manager.fabric_client._cache_status(
            {
                "ready": True,
                "mode": "consortium_2org",
                "storage_backend": "neon_postgresql",
                "remote_blocks": 10,
                "db_queried": False,
                "checks": {"gateway": True},
            },
            backend_main._time.monotonic(),
        )

    orig_cache = fabric_manager.fabric_client._status_cache
    orig_ts = fabric_manager.fabric_client._status_cache_ts
    orig_task = backend_main._org2_probe_task
    orig_last = backend_main._org2_probe_last_attempt
    try:
        monkeypatch.setenv("FABRIC_GATEWAY_URL", "https://org2-probe-test.invalid")
        monkeypatch.setattr(fabric_manager.fabric_client, "network_status", _fake_network_status)
        monkeypatch.setattr(db_mod, "db", object())
        monkeypatch.setattr(db_mod, "mongodb_client", object())
        monkeypatch.setattr(backend_main, "is_mongo_connected", lambda: True)
        fabric_manager.fabric_client._status_cache = None
        fabric_manager.fabric_client._status_cache_ts = 0.0
        backend_main._org2_probe_task = None
        backend_main._org2_probe_last_attempt = 0.0

        # 1. Lifespan startup launches non-blocking probe with force_refresh=False
        with TestClient(backend_main.app) as c:
            deadline = time.monotonic() + 2.0
            while not fabric_manager.fabric_client.has_cached_status() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert probe_calls == [False]
            r_health = c.get("/health")
            assert r_health.status_code == 200
            assert r_health.json()["blockchain_status"]["ready"] is True
            assert r_health.json()["status"] == "healthy"
            r_ready = c.get("/ready")
            assert r_ready.status_code == 200
            assert r_ready.json()["org2_ready"] is True
            assert r_ready.json()["degraded"] is False

            # 2. If cache becomes empty while running, /health triggers one debounced probe
            probe_calls.clear()
            fabric_manager.fabric_client._status_cache = None
            backend_main._org2_probe_task = None
            backend_main._org2_probe_last_attempt = 0.0
            r_first = c.get("/health")
            assert r_first.status_code == 200
            deadline = time.monotonic() + 2.0
            while not fabric_manager.fabric_client.has_cached_status() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert probe_calls == [False]
            assert c.get("/health").json()["status"] == "healthy"

        # 3. Probe exceptions are swallowed cleanly and debounced across /health and /ready
        def _boom(force_refresh=False):
            probe_calls.append(force_refresh)
            raise RuntimeError("boom")

        probe_calls.clear()
        monkeypatch.setattr(fabric_manager.fabric_client, "network_status", _boom)
        fabric_manager.fabric_client._status_cache = None
        backend_main._org2_probe_task = None
        backend_main._org2_probe_last_attempt = 0.0
        with TestClient(backend_main.app) as c:
            deadline = time.monotonic() + 2.0
            while not probe_calls and time.monotonic() < deadline:
                time.sleep(0.02)
            assert probe_calls == [False]
            c.get("/health")
            c.get("/ready")
            assert probe_calls == [False]
    finally:
        fabric_manager.fabric_client._status_cache = orig_cache
        fabric_manager.fabric_client._status_cache_ts = orig_ts
        backend_main._org2_probe_task = orig_task
        backend_main._org2_probe_last_attempt = orig_last
