import hashlib
import importlib.util
import inspect
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

import ledger
import main as backend_main


def _load_hf_org2_module(sqlite_path: str = ""):
    if sqlite_path:
        os.environ["ORG2_SQLITE_PATH"] = sqlite_path
    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    hf_path = os.path.join(root_dir, "deployment", "org2-audit-peer", "app.py")
    spec = importlib.util.spec_from_file_location("hf_org2_app_test", hf_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_signed_chain(count: int = 2):
    mfr_priv, mfr_pub, _ = ledger.get_org1_identity("unit-test-mfr")
    mnt_seed = hashlib.sha256(b"unit-test-mnt").digest()
    mnt_priv = Ed25519PrivateKey.from_private_bytes(mnt_seed)
    mnt_pub = ledger.public_key_hex(mnt_priv)

    genesis = {
        "index": 0,
        "hash": ledger.GENESIS_HASH,
        "prev_hash": "0",
        "merkle_root": ledger.GENESIS_MERKLE,
        "payload_hash": ledger.GENESIS_HASH,
        "record_id": ledger.GENESIS_HASH,
        "timestamp": "2026-12-08T00:00:00+00:00",
        "device_id": "Fleet-Genesis",
        "anomaly_score": 0.0,
        "ledger_mode": "genesis",
        "status": "consortium_verified",
    }
    blocks = [genesis]
    prev_hash = ledger.GENESIS_HASH

    for idx in range(1, count + 1):
        ts = f"2026-12-08T00:00:0{idx}+00:00"
        device_id = f"Device-00{idx}"
        payload_hash = hashlib.sha256(f"payload-{idx}".encode("utf-8")).hexdigest()
        record_id = ledger.make_record_id(device_id, ts)
        score = 0.55 + idx * 0.1
        threshold = 0.163046

        proposal_msg = ledger.make_proposal_message(
            record_id, device_id, payload_hash, True, score, threshold, ts
        )
        mfr_sig = ledger.sign_message(mfr_priv, proposal_msg)
        endorse_msg = ledger.make_endorse_message(proposal_msg, idx, prev_hash)
        mnt_sig = ledger.sign_message(mnt_priv, endorse_msg)
        merkle = ledger.make_merkle_root(device_id, payload_hash, score)
        blk_hash = ledger.compute_block_hash(
            idx, prev_hash, merkle, payload_hash, ts, mfr_sig, mnt_sig
        )

        blocks.append(
            {
                "index": idx,
                "prev_hash": prev_hash,
                "hash": blk_hash,
                "merkle_root": merkle,
                "payload_hash": payload_hash,
                "record_id": record_id,
                "device_id": device_id,
                "is_anomaly": True,
                "anomaly_score": score,
                "threshold": threshold,
                "timestamp": ts,
                "orgMSP": "ManufacturerMSP + MaintenanceMSP",
                "endorser_org": "MaintenanceMSP",
                "mfr_signature": mfr_sig,
                "mfr_public_key": mfr_pub,
                "mnt_signature": mnt_sig,
                "mnt_public_key": mnt_pub,
                "ledger_mode": "consortium_2org",
                "status": "consortium_verified",
            }
        )
        prev_hash = blk_hash

    return blocks, mfr_pub, mnt_pub


def test_verify_chain_detects_hash_and_signature_tampering():
    blocks, mfr_pub, mnt_pub = _make_signed_chain(count=2)
    clean = ledger.verify_chain(blocks, pinned_mfr_pub=mfr_pub, pinned_mnt_pub=mnt_pub)
    assert clean["verified"] is True
    assert clean["status"] == "VERIFIED"
    assert clean["dual_signed_blocks"] == 2
    assert clean["issues"] == []

    # Mutate payload score without updating signatures or block hash
    tampered_score = [dict(b) for b in blocks]
    tampered_score[1]["anomaly_score"] = 9.999
    res_score = ledger.verify_chain(tampered_score, pinned_mfr_pub=mfr_pub, pinned_mnt_pub=mnt_pub)
    assert res_score["verified"] is False
    assert res_score["status"] == "TAMPERED"
    assert any("ManufacturerMSP" in issue for issue in res_score["issues"])

    # Corrupt Org 2 endorsement signature only
    tampered_sig = [dict(b) for b in blocks]
    tampered_sig[1]["mnt_signature"] = "ff" * 64
    res_sig = ledger.verify_chain(tampered_sig, pinned_mfr_pub=mfr_pub, pinned_mnt_pub=mnt_pub)
    assert res_sig["verified"] is False
    assert res_sig["status"] == "TAMPERED"
    assert any("MaintenanceMSP" in issue for issue in res_sig["issues"])

    # Break prev_hash link on block #2
    tampered_link = [dict(b) for b in blocks]
    tampered_link[2]["prev_hash"] = "aa" * 32
    res_link = ledger.verify_chain(tampered_link, pinned_mfr_pub=mfr_pub, pinned_mnt_pub=mnt_pub)
    assert res_link["verified"] is False
    assert res_link["status"] == "TAMPERED"
    assert any("prev_hash" in issue for issue in res_link["issues"])


def test_org2_node_endorsement_duplicate_guard_and_sqlite_tamper_detection(tmp_path, monkeypatch):
    db_file = str(tmp_path / "org2_ledger.db")
    monkeypatch.setenv("ORG2_DATABASE_URL", "")
    monkeypatch.setenv("ORG2_SQLITE_PATH", db_file)
    monkeypatch.setenv("DEPIN_API_KEY", os.environ["DEPIN_API_KEY"])
    hf_mod = _load_hf_org2_module(db_file)
    hf_mod.SQLITE_FALLBACK_PATH = db_file
    hf_mod.init_db()

    hf_client = TestClient(hf_mod.app)

    r_root = hf_client.get("/")
    assert r_root.status_code == 200
    assert r_root.json()["org_msp"] == "MaintenanceMSP"

    def _fail_db(*args, **kwargs):
        raise AssertionError("GET /health must not query Org 2 database")

    with monkeypatch.context() as mp:
        mp.setattr(hf_mod, "_db_cursor", _fail_db)
        r_health = hf_client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["org_msp"] == "MaintenanceMSP"
    assert r_health.json()["storage_backend"] == "sqlite_fallback"
    assert r_health.json()["db_queried"] is False
    assert r_health.json()["total_blocks"] is None

    r_health_live = hf_client.get("/health?live=true")
    assert r_health_live.status_code == 200
    assert r_health_live.json()["db_queried"] is True
    assert r_health_live.json()["total_blocks"] == 1

    r_net = hf_client.get("/api/network-status")
    assert r_net.status_code == 200
    assert "ManufacturerMSP" in r_net.json()["endorsement_policy"]
    assert r_net.json()["total_committed_blocks"] == 1

    mfr_priv, mfr_pub, _ = ledger.get_org1_identity("org1-hf-test")
    ts = datetime.now(timezone.utc).isoformat()
    device_id = "Device-005"
    payload_hash = hashlib.sha256(b"sensor-frame-5").hexdigest()
    record_id = ledger.make_record_id(device_id, ts)
    proposal_msg = ledger.make_proposal_message(
        record_id, device_id, payload_hash, True, 0.85, 0.163046, ts
    )
    mfr_sig = ledger.sign_message(mfr_priv, proposal_msg)

    proposal_body = {
        "record_id": record_id,
        "device_id": device_id,
        "asset_type": "Industrial PLC",
        "payload_hash": payload_hash,
        "is_anomaly": True,
        "anomaly_score": 0.85,
        "threshold": 0.163046,
        "timestamp": ts,
        "mfr_signature": mfr_sig,
        "mfr_public_key": mfr_pub,
    }

    r_commit = hf_client.post("/api/endorse-and-commit", json=proposal_body)
    assert r_commit.status_code == 200
    commit_json = r_commit.json()
    assert commit_json["status"] == "COMMITTED"
    assert commit_json["index"] == 1
    assert commit_json["mnt_signature"]

    # Subsequent /health reads cached summary with zero DB queries
    with monkeypatch.context() as mp:
        mp.setattr(hf_mod, "_db_cursor", _fail_db)
        r_health_cached = hf_client.get("/health")
    assert r_health_cached.status_code == 200
    assert r_health_cached.json()["db_queried"] is False
    assert r_health_cached.json()["total_blocks"] == 2

    # Reject duplicate record_id in world_state (409 Conflict)
    r_dup = hf_client.post("/api/endorse-and-commit", json=proposal_body)
    assert r_dup.status_code == 409

    # Reject forged ManufacturerMSP signature (403 Forbidden)
    forged_ts = datetime.now(timezone.utc).isoformat()
    forged_rec = ledger.make_record_id(device_id, forged_ts)
    r_forged = hf_client.post(
        "/api/endorse-and-commit",
        json=dict(proposal_body, record_id=forged_rec, timestamp=forged_ts, mfr_signature="00" * 64),
    )
    assert r_forged.status_code == 403

    r_verify_ok = hf_client.get("/api/verify")
    assert r_verify_ok.status_code == 200
    assert r_verify_ok.json()["verified"] is True
    assert r_verify_ok.json()["status"] == "VERIFIED"
    assert r_verify_ok.json()["checked_blocks"] == 2

    # Direct database row mutation must trigger tamper alert
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("UPDATE ledger_blocks SET anomaly_score = 4.2 WHERE block_index = 1")
        conn.commit()
    finally:
        conn.close()

    r_verify_bad = hf_client.get("/api/verify")
    assert r_verify_bad.status_code == 200
    assert r_verify_bad.json()["verified"] is False
    assert r_verify_bad.json()["status"] == "TAMPERED"

    # Reset endpoint must fail closed by default (403) before break-glass opt-in
    monkeypatch.delenv("ALLOW_PRODUCTION_RESET", raising=False)
    assert hf_client.post("/api/reset", headers={"X-API-Key": os.environ["DEPIN_API_KEY"]}).status_code == 403

    # Break-glass reset restores Genesis-only state when explicitly enabled
    monkeypatch.setenv("ALLOW_PRODUCTION_RESET", "true")
    r_reset = hf_client.post("/api/reset", headers={"X-API-Key": os.environ["DEPIN_API_KEY"]})
    assert r_reset.status_code == 200
    assert r_reset.json()["total_blocks"] == 1


def test_backend_consortium_pipeline_and_cross_peer_verify(client, tmp_path, monkeypatch):
    import org2_peer_client as fabric_manager

    db_file = str(tmp_path / "org2_e2e.db")
    monkeypatch.setenv("ORG2_DATABASE_URL", "")
    monkeypatch.setenv("ORG2_SQLITE_PATH", db_file)
    hf_mod = _load_hf_org2_module(db_file)
    hf_mod.SQLITE_FALLBACK_PATH = db_file
    hf_mod.init_db()
    hf_client = TestClient(hf_mod.app)

    fake_base = "http://org2-peer.test"
    monkeypatch.setenv("FABRIC_GATEWAY_URL", fake_base)
    monkeypatch.setenv("MAINTENANCE_PUBLIC_KEY", hf_mod.MNT_PUB_HEX)
    fabric_manager.fabric_client._status_cache = None

    def _mock_get(url, params=None, timeout=6.0):
        path = url.replace(fake_base, "")
        return hf_client.get(path, params=params)

    def _mock_post(url, json=None, headers=None, timeout=6.0):
        path = url.replace(fake_base, "")
        return hf_client.post(path, json=json, headers=headers)

    monkeypatch.setattr(fabric_manager.requests, "get", _mock_get)
    monkeypatch.setattr(fabric_manager.requests, "post", _mock_post)

    # Snapshot in-memory blockchain list so test remains order-independent
    orig_all = list(backend_main.system_state["blockchain"]["all_blocks"])
    orig_recent = list(backend_main.system_state["blockchain"]["recent_blocks"])
    orig_pending = list(backend_main.system_state["blockchain"]["pending_hashes"])
    orig_total_blocks = backend_main.system_state["blockchain"]["total_blocks"]
    orig_transactions = backend_main.system_state["blockchain"]["transactions"]
    genesis_only = [orig_all[0]]
    backend_main.system_state["blockchain"]["all_blocks"] = list(genesis_only)
    backend_main.system_state["blockchain"]["recent_blocks"] = list(genesis_only)
    backend_main.system_state["blockchain"]["pending_hashes"] = []
    backend_main.system_state["blockchain"]["total_blocks"] = 1
    backend_main.system_state["blockchain"]["transactions"] = 1

    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "device_id": "Device-007",
            "temperature": 98.5,
            "vibration": 9.2,
            "power_usage": 48.0,
            "pressure": 240.0,
            "timestamp": now_iso,
        }
        payload["signature"] = backend_main._sensor_signature(backend_main.SensorData(**payload))

        api_headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
        client.post("/api/signup", json={"email": "ledger.op@example.com", "password": "TestPassword123", "full_name": "Ledger Op"})
        jwt_tok = client.post("/api/login", json={"email": "ledger.op@example.com", "password": "TestPassword123"}).json()["access_token"]
        jwt_headers = {"Authorization": f"Bearer {jwt_tok}"}

        r_proc = client.post("/api/process_data", json=payload, headers=api_headers)
        assert r_proc.status_code == 200
        assert r_proc.json()["anomaly"] is True

        # X-API-Key cannot read /api/blockchain endpoints; Bearer JWT succeeds
        assert client.get("/api/blockchain", headers=api_headers).status_code == 401
        assert client.get("/api/blockchain/verify", headers=api_headers).status_code == 401

        r_chain = client.get("/api/blockchain", headers=jwt_headers)
        assert r_chain.status_code == 200
        chain_body = r_chain.json()
        assert chain_body["gateway_status"]["ready"] is True
        assert chain_body["gateway_status"]["mode"] == "consortium_2org"
        assert chain_body["org1_public_key"]

        r_verify = client.get("/api/blockchain/verify", headers=jwt_headers)
        assert r_verify.status_code == 200
        v_body = r_verify.json()
        assert v_body["verified"] is True
        assert v_body["local_integrity_verified"] is True
        assert v_body["consortium_verified"] is True
        assert v_body["org2_reachable"] is True
        assert v_body["status"] == "VERIFIED"
        assert v_body["dual_signed_blocks"] == 1
        assert v_body["cross_peer_status"] == "SYNCED"
        assert v_body["cross_peer_matched"] == 1

        # Autonomous cooldown skip (anchor_ledger=False) keeps Org 1 and Org 2 1:1 synced
        import asyncio
        cooldown_sensor = backend_main.SensorData(
            device_id="Device-008",
            temperature=97.0,
            vibration=9.1,
            power_usage=45.0,
            pressure=235.0,
            timestamp=datetime.now(timezone.utc).isoformat(),
            signature="",
        )
        cooldown_sensor.signature = backend_main._sensor_signature(cooldown_sensor)
        cd_res = asyncio.run(backend_main._execute_telemetry_pipeline(cooldown_sensor, anchor_ledger=False))
        assert cd_res["anomaly"] is True
        assert cd_res["ledger_anchored"] is False
        assert cd_res["tx_hash"] is None

        r_verify_cd = client.get("/api/blockchain/verify", headers=jwt_headers)
        assert r_verify_cd.status_code == 200
        assert r_verify_cd.json()["verified"] is True
        assert r_verify_cd.json()["dual_signed_blocks"] == 1
        assert r_verify_cd.json()["cross_peer_status"] == "SYNCED"
        assert len(backend_main.system_state["blockchain"]["pending_hashes"]) == 1

        # Next anchored anomaly batches pending alert hash into Block #2
        batch_sensor = backend_main.SensorData(
            device_id="Device-009",
            temperature=99.0,
            vibration=9.5,
            power_usage=49.0,
            pressure=245.0,
            timestamp=datetime.now(timezone.utc).isoformat(),
            signature="",
        )
        batch_sensor.signature = backend_main._sensor_signature(batch_sensor)
        batch_res = asyncio.run(backend_main._execute_telemetry_pipeline(batch_sensor, anchor_ledger=True))
        assert batch_res["ledger_anchored"] is True
        assert backend_main.system_state["blockchain"]["pending_hashes"] == []
        block_2 = backend_main.system_state["blockchain"]["all_blocks"][-1]
        assert block_2["index"] == 2
        assert block_2["tx_count"] == 2
        assert len(block_2["batch_hashes"]) == 2
        assert block_2["payload_hash"] == ledger.make_batch_digest(block_2["batch_hashes"])

        r_chain_batch = client.get("/api/blockchain", headers=jwt_headers)
        assert r_chain_batch.status_code == 200
        assert r_chain_batch.json()["total_blocks"] == 3
        assert r_chain_batch.json()["transactions"] == 4
        assert r_chain_batch.json()["anomalies_anchored"] == 3

        r_verify_batch = client.get("/api/blockchain/verify", headers=jwt_headers)
        assert r_verify_batch.status_code == 200
        assert r_verify_batch.json()["verified"] is True
        assert r_verify_batch.json()["dual_signed_blocks"] == 2
        assert r_verify_batch.json()["cross_peer_status"] == "SYNCED"
        assert r_verify_batch.json()["cross_peer_matched"] == 2

        # Truncated limit=2 on a 3-block chain must compare matching ascending ranges (no false MISMATCH) and mark PARTIAL_RANGE
        r_partial_lim = client.get("/api/blockchain/verify?limit=2", headers=jwt_headers)
        assert r_partial_lim.status_code == 200
        p_body = r_partial_lim.json()
        assert p_body["cross_peer_status"] != "MISMATCH"
        assert p_body["truncated"] is True
        assert p_body["verified"] is False
        assert p_body["status"] == "PARTIAL_RANGE"
        assert p_body["verified_range"]["from_index"] == 0

        # Invalid limit bounds rejected cleanly (DG-13)
        assert client.get("/api/blockchain/verify?limit=0", headers=jwt_headers).status_code == 422
        assert client.get("/api/blockchain/verify?limit=5001", headers=jwt_headers).status_code == 422

        tampered_batch = [dict(b) for b in backend_main.system_state["blockchain"]["all_blocks"]]
        tampered_batch[2] = dict(tampered_batch[2], batch_hashes=["11" * 32, tampered_batch[2]["batch_hashes"][1]])
        batch_chk = ledger.verify_chain(tampered_batch)
        assert batch_chk["verified"] is False
        assert batch_chk["status"] == "TAMPERED"
        assert any("batch payload digest" in issue for issue in batch_chk["issues"])

        # Mutate Org 2 block hash to simulate split-brain or silent peer corruption
        conn = sqlite3.connect(db_file)
        try:
            conn.execute("UPDATE ledger_blocks SET block_hash = ? WHERE block_index = 1", ("de" * 32,))
            conn.commit()
        finally:
            conn.close()

        r_mismatch = client.get("/api/blockchain/verify", headers=jwt_headers)
        assert r_mismatch.status_code == 200
        m_body = r_mismatch.json()
        assert m_body["verified"] is False
        assert m_body["consortium_verified"] is False
        assert m_body["status"] == "MISMATCH"
        assert m_body["cross_peer_status"] == "MISMATCH"
    finally:
        backend_main.system_state["blockchain"]["all_blocks"] = orig_all
        backend_main.system_state["blockchain"]["recent_blocks"] = orig_recent
        backend_main.system_state["blockchain"]["pending_hashes"] = orig_pending
        backend_main.system_state["blockchain"]["total_blocks"] = orig_total_blocks
        backend_main.system_state["blockchain"]["transactions"] = orig_transactions


def test_hydrate_system_state_does_not_delete_sensor_anomalies():
    src = inspect.getsource(backend_main._hydrate_system_state)
    assert "delete_many" not in src
    assert "delete_one" not in src


def test_viewer_activity_ignores_health_pings(client):
    from routes import stream as stream_mod

    orig_ts = stream_mod.last_viewer_activity
    try:
        stream_mod.last_viewer_activity = 0.0
        assert client.get("/").status_code == 200
        assert client.get("/health").status_code == 200
        assert client.get("/api/health").status_code == 200
        assert stream_mod.is_viewer_active(300.0) is False

        assert client.get("/api/public/stats").status_code == 200
        assert stream_mod.is_viewer_active(300.0) is True
    finally:
        stream_mod.last_viewer_activity = orig_ts


def test_org1_and_org2_fail_closed_without_keys_outside_dev(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("MANUFACTURER_PRIVATE_KEY", raising=False)
    with pytest.raises(RuntimeError, match="MANUFACTURER_PRIVATE_KEY"):
        ledger.get_org1_identity("some-secret")

    monkeypatch.delenv("MAINTENANCE_PRIVATE_KEY", raising=False)
    with pytest.raises(RuntimeError, match="MAINTENANCE_PRIVATE_KEY"):
        _load_hf_org2_module(str(tmp_path / "org2_prod.db"))


def test_org2_reset_and_endorse_fail_closed_when_env_missing(tmp_path, monkeypatch):
    db_file = str(tmp_path / "org2_fail_closed.db")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ORG2_DATABASE_URL", "")
    monkeypatch.setenv("ORG2_SQLITE_PATH", db_file)
    monkeypatch.setenv("DEPIN_API_KEY", "")
    monkeypatch.delenv("MANUFACTURER_PUBLIC_KEY", raising=False)

    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

    mnt_priv = Ed25519PrivateKey.generate()
    mnt_hex = mnt_priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()).hex()
    monkeypatch.setenv("MAINTENANCE_PRIVATE_KEY", mnt_hex)
    hf_mod = _load_hf_org2_module(db_file)
    hf_mod.SQLITE_FALLBACK_PATH = db_file
    hf_mod.init_db()
    hf_client = TestClient(hf_mod.app)

    monkeypatch.delenv("ALLOW_PRODUCTION_RESET", raising=False)
    assert hf_client.post("/api/reset").status_code == 403

    monkeypatch.setenv("ALLOW_PRODUCTION_RESET", "true")
    r_reset = hf_client.post("/api/reset")
    assert r_reset.status_code == 503

    r_endorse = hf_client.post(
        "/api/endorse-and-commit",
        json={
            "device_id": "Device-001",
            "payload_hash": "aa" * 32,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "mfr_signature": "00" * 64,
            "mfr_public_key": "11" * 32,
        },
    )
    assert r_endorse.status_code == 503


def test_auth_and_ingestor_do_not_load_ancestor_dotenv(tmp_path):
    import ast
    from pathlib import Path

    root_dir = Path(__file__).resolve().parent.parent
    for rel in ("backend/routes/auth.py", "iot/data_ingestor.py"):
        tree = ast.parse((root_dir / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "load_dotenv":
                assert node.args or node.keywords, f"{rel}:{node.lineno} calls bare load_dotenv()"


def test_verify_chain_rejects_mismatched_merkle_root():
    blocks, mfr_pub, mnt_pub = _make_signed_chain(count=1)
    bad = [dict(b) for b in blocks]
    bad[1]["merkle_root"] = "ab" * 32
    bad[1]["hash"] = ledger.compute_block_hash(
        bad[1]["index"],
        bad[1]["prev_hash"],
        bad[1]["merkle_root"],
        bad[1]["payload_hash"],
        bad[1]["timestamp"],
        bad[1]["mfr_signature"],
        bad[1]["mnt_signature"],
    )
    res = ledger.verify_chain(bad, pinned_mfr_pub=mfr_pub, pinned_mnt_pub=mnt_pub)
    assert res["verified"] is False
    assert res["status"] == "TAMPERED"
    assert any("digest" in issue.lower() or "merkle" in issue.lower() for issue in res["issues"])


def test_fraud_alerts_stats_includes_total_blocks(client):
    assert client.get("/api/fraud-alerts", headers={"X-API-Key": os.environ["DEPIN_API_KEY"]}).status_code == 401
    client.post("/api/signup", json={"email": "fraud.viewer@example.com", "password": "TestPassword123", "full_name": "Viewer"})
    tok = client.post("/api/login", json={"email": "fraud.viewer@example.com", "password": "TestPassword123"}).json()["access_token"]
    resp = client.get("/api/fraud-alerts", headers={"Authorization": f"Bearer {tok}"})
    assert resp.status_code == 200
    assert "total_blocks" in resp.json()["stats"]


def _make_org1_only_block(index: int, prev_hash: str, priv_key, pub_hex: str, ts: str, score: float = 0.72):
    device_id = f"Device-{index:03d}"
    payload_hash = hashlib.sha256(f"org1-only-{index}".encode("utf-8")).hexdigest()
    record_id = ledger.make_record_id(device_id, ts)
    merkle = ledger.make_merkle_root(device_id, payload_hash, score)
    proposal = ledger.make_proposal_message(record_id, device_id, payload_hash, True, score, 0.163046, ts)
    mfr_sig = ledger.sign_message(priv_key, proposal)
    blk_hash = ledger.compute_block_hash(index, prev_hash, merkle, payload_hash, ts, mfr_sig, "")
    return {
        "index": index,
        "prev_hash": prev_hash,
        "hash": blk_hash,
        "merkle_root": merkle,
        "payload_hash": payload_hash,
        "record_id": record_id,
        "device_id": device_id,
        "is_anomaly": True,
        "anomaly_score": score,
        "threshold": 0.163046,
        "timestamp": ts,
        "mfr_signature": mfr_sig,
        "mfr_public_key": pub_hex,
        "mnt_signature": "",
        "mnt_public_key": "",
        "ledger_mode": "org1_hash_chain",
        "status": "pending_org2_endorsement",
    }


def test_verify_chain_all_6_regression_cases_and_key_normalization():
    dual_blocks, mfr_pub, mnt_pub = _make_signed_chain(count=2)
    mfr_priv, org1_pub, _ = ledger.get_org1_identity("unit-test-mfr")

    # 1. All non-genesis blocks unsigned -> LEGACY_UNSIGNED, verified=False
    unsigned_1 = {
        "index": 1, "prev_hash": ledger.GENESIS_HASH, "device_id": "Device-001",
        "timestamp": "2026-12-08T00:00:01+00:00", "payload_hash": hashlib.sha256(b"u1").hexdigest(),
        "merkle_root": "", "anomaly_score": 0.5, "mfr_signature": "", "hash": "",
    }
    unsigned_1["merkle_root"] = ledger.make_merkle_root("Device-001", unsigned_1["payload_hash"], 0.5)
    unsigned_1["hash"] = ledger.compute_block_hash(1, ledger.GENESIS_HASH, unsigned_1["merkle_root"], unsigned_1["payload_hash"], unsigned_1["timestamp"], "", "")
    all_unsigned = [dual_blocks[0], unsigned_1]
    r_all_u = ledger.verify_chain(all_unsigned)
    assert r_all_u["verified"] is False
    assert r_all_u["status"] == "LEGACY_UNSIGNED"
    assert r_all_u["legacy_unsigned_blocks"] == 1
    assert r_all_u["reason"]

    # 2a. Mixed unsigned + Org1-only (unsigned first AND unsigned middle) -> PARTIALLY_UNSIGNED, never ORG1_ONLY/verified=True
    org1_after_u = _make_org1_only_block(2, unsigned_1["hash"], mfr_priv, org1_pub, "2026-12-08T00:00:02+00:00")
    r_mixed_o1 = ledger.verify_chain([dual_blocks[0], unsigned_1, org1_after_u], pinned_mfr_pub=org1_pub)
    assert r_mixed_o1["verified"] is False
    assert r_mixed_o1["status"] == "PARTIALLY_UNSIGNED"
    assert r_mixed_o1["legacy_unsigned_blocks"] == 1
    assert r_mixed_o1["org1_only_blocks"] == 1

    # 2b. Mixed unsigned + dual-signed -> PARTIALLY_UNSIGNED, never VERIFIED/verified=True
    mnt_priv = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"unit-test-mnt").digest())
    b1_prop = ledger.make_proposal_message(dual_blocks[1]["record_id"], dual_blocks[1]["device_id"], dual_blocks[1]["payload_hash"], True, dual_blocks[1]["anomaly_score"], 0.163046, dual_blocks[1]["timestamp"])
    b1_relink_mnt = ledger.sign_message(mnt_priv, ledger.make_endorse_message(b1_prop, 2, unsigned_1["hash"]))
    b1_relink_hash = ledger.compute_block_hash(2, unsigned_1["hash"], dual_blocks[1]["merkle_root"], dual_blocks[1]["payload_hash"], dual_blocks[1]["timestamp"], dual_blocks[1]["mfr_signature"], b1_relink_mnt)
    b2_dual_after_u = dict(dual_blocks[1], index=2, prev_hash=unsigned_1["hash"], mnt_signature=b1_relink_mnt, hash=b1_relink_hash)
    r_mixed_dual = ledger.verify_chain([dual_blocks[0], unsigned_1, b2_dual_after_u], pinned_mfr_pub=mfr_pub, pinned_mnt_pub=mnt_pub)
    assert r_mixed_dual["verified"] is False
    assert r_mixed_dual["status"] == "PARTIALLY_UNSIGNED"
    assert r_mixed_dual["legacy_unsigned_blocks"] == 1
    assert r_mixed_dual["dual_signed_blocks"] == 1

    # 3 & 4. Tampered legacy unsigned payload & tampered legacy stored hash -> TAMPERED
    tampered_legacy_payload = [dual_blocks[0], dict(unsigned_1, anomaly_score=99.0)]
    r_tlp = ledger.verify_chain(tampered_legacy_payload)
    assert r_tlp["verified"] is False
    assert r_tlp["status"] == "TAMPERED"

    tampered_legacy_hash = [dual_blocks[0], dict(unsigned_1, hash="ff" * 32)]
    r_tlh = ledger.verify_chain(tampered_legacy_hash)
    assert r_tlh["verified"] is False
    assert r_tlh["status"] == "TAMPERED"

    # 5. Missing Genesis / index gap -> TAMPERED
    r_no_gen = ledger.verify_chain([dual_blocks[1]])
    assert r_no_gen["verified"] is False
    assert r_no_gen["status"] == "TAMPERED"

    # 6. Pure valid ORG1_ONLY passes locally + mixed-case pubkeys normalized + bad record_id rejected
    pure_o1 = [dual_blocks[0], _make_org1_only_block(1, ledger.GENESIS_HASH, mfr_priv, org1_pub.upper(), "2026-12-08T00:00:01+00:00")]
    r_o1 = ledger.verify_chain(pure_o1, pinned_mfr_pub=f"  {org1_pub.upper()}  ")
    assert r_o1["verified"] is True
    assert r_o1["status"] == "ORG1_ONLY"

    r_norm_dual = ledger.verify_chain(dual_blocks, pinned_mfr_pub=mfr_pub.upper(), pinned_mnt_pub=mnt_pub.upper())
    assert r_norm_dual["verified"] is True
    assert r_norm_dual["status"] == "VERIFIED"

    bad_rec = [dict(b) for b in dual_blocks]
    bad_rec[1]["record_id"] = "ab" * 32
    r_bad_rec = ledger.verify_chain(bad_rec, pinned_mfr_pub=mfr_pub, pinned_mnt_pub=mnt_pub)
    assert r_bad_rec["verified"] is False
    assert any("record_id" in issue for issue in r_bad_rec["issues"])


def test_verify_endpoint_cross_peer_modes_org2_pinning_and_coordinated_reset(client, tmp_path, monkeypatch):
    import asyncio
    import database as db_mod
    import org2_peer_client as fabric_manager
    from routes import auth as auth_mod

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    client.post("/api/signup", json={"email": "admin.ledger@example.com", "password": "AdminPassword123", "full_name": "Admin"})
    auth_mod.fallback_users["admin.ledger@example.com"]["role"] = "admin"
    admin_tok = client.post("/api/login", json={"email": "admin.ledger@example.com", "password": "AdminPassword123"}).json()["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_tok}"}

    orig_all = list(backend_main.system_state["blockchain"]["all_blocks"])
    orig_gw = os.environ.get("FABRIC_GATEWAY_URL", "")
    mfr_priv, mfr_pub, _ = ledger.get_org1_identity("unit-test-mfr")

    try:
        # 1. Mixed unsigned + Org1-only in endpoint -> verified=False end-to-end
        unsigned_b1 = {"index": 1, "prev_hash": ledger.GENESIS_HASH, "device_id": "Device-001", "timestamp": "2026-12-08T00:00:01+00:00", "payload_hash": "aa" * 32, "merkle_root": ledger.make_merkle_root("Device-001", "aa" * 32, 0.5), "anomaly_score": 0.5, "mfr_signature": ""}
        unsigned_b1["hash"] = ledger.compute_block_hash(1, ledger.GENESIS_HASH, unsigned_b1["merkle_root"], unsigned_b1["payload_hash"], unsigned_b1["timestamp"], "", "")
        b2_o1 = _make_org1_only_block(2, unsigned_b1["hash"], backend_main.ORG1_PRIV_KEY, backend_main.ORG1_PUB_HEX, "2026-12-08T00:00:02+00:00")
        backend_main.system_state["blockchain"]["all_blocks"] = [orig_all[0], unsigned_b1, b2_o1]
        monkeypatch.setenv("FABRIC_GATEWAY_URL", "")
        r_mix = client.get("/api/blockchain/verify", headers=admin_headers).json()
        assert r_mix["verified"] is False
        assert r_mix["local_integrity_verified"] is False
        assert r_mix["status"] == "PARTIALLY_UNSIGNED"

        # 2. Pure ORG1_ONLY when Org 2 unconfigured -> verified=True, consortium_verified=False
        b1_o1 = _make_org1_only_block(1, ledger.GENESIS_HASH, backend_main.ORG1_PRIV_KEY, backend_main.ORG1_PUB_HEX, "2026-12-08T00:00:01+00:00")
        backend_main.system_state["blockchain"]["all_blocks"] = [orig_all[0], b1_o1]
        r_o1 = client.get("/api/blockchain/verify", headers=admin_headers).json()
        assert r_o1["verified"] is True
        assert r_o1["local_integrity_verified"] is True
        assert r_o1["consortium_verified"] is False
        assert r_o1["status"] == "ORG1_ONLY"

        # 3. Same local ORG1_ONLY or dual-signed when Org 2 IS configured but OFFLINE -> verified=False (DG-05 / 7.3)
        monkeypatch.setenv("FABRIC_GATEWAY_URL", "http://127.0.0.1:29998")
        fabric_manager.fabric_client._status_cache = None
        r_off = client.get("/api/blockchain/verify", headers=admin_headers).json()
        assert r_off["local_integrity_verified"] is True
        assert r_off["org2_reachable"] is False
        assert r_off["consortium_verified"] is False
        assert r_off["verified"] is False
        assert r_off["cross_peer_status"] == "OFFLINE"

        # 4. Org 2 ORG2_SKIP_DDL, pinned MANUFACTURER_PUBLIC_KEY in /api/verify, and coordinated reset preflight
        db_file = str(tmp_path / "org2_preflight.db")
        monkeypatch.setenv("ORG2_DATABASE_URL", "")
        monkeypatch.setenv("ORG2_SQLITE_PATH", db_file)
        monkeypatch.setenv("ORG2_SKIP_DDL", "true")
        hf_mod = _load_hf_org2_module(db_file)
        hf_mod.SQLITE_FALLBACK_PATH = db_file
        import pytest
        with pytest.raises(RuntimeError, match="ORG2_SKIP_DDL=true"):
            hf_mod.init_db()

        monkeypatch.setenv("ORG2_SKIP_DDL", "false")
        hf_mod.init_db()
        monkeypatch.setenv("ORG2_SKIP_DDL", "true")
        hf_mod._db_ready = False
        hf_mod.init_db()  # Succeeds cleanly against pre-migrated schema without running DDL

        hf_client = TestClient(hf_mod.app)
        fake_base = "http://org2-preflight.test"
        monkeypatch.setenv("FABRIC_GATEWAY_URL", fake_base)
        monkeypatch.setenv("MAINTENANCE_PUBLIC_KEY", hf_mod.MNT_PUB_HEX)
        monkeypatch.setattr(fabric_manager.requests, "get", lambda u, params=None, timeout=6.0: hf_client.get(u.replace(fake_base, ""), params=params))
        monkeypatch.setattr(fabric_manager.requests, "post", lambda u, json=None, headers=None, timeout=6.0: hf_client.post(u.replace(fake_base, ""), json=json, headers=headers))

        # Org 1 ALLOW_PRODUCTION_RESET=true while Org 2 refuses reset -> 409 and Org 1 untouched (7.2)
        monkeypatch.setenv("ALLOW_PRODUCTION_RESET", "true")
        # Override Org 2 network_status reset_enabled check dynamically via monkeypatch
        monkeypatch.setattr(hf_mod, "_is_reset_enabled", lambda: False)
        r_refused = client.post("/api/data/reset", headers=admin_headers)
        assert r_refused.status_code == 409
        assert len(backend_main.system_state["blockchain"]["all_blocks"]) == 2

        # Org 2 forged hash rejection (1.1)
        bad_resp = type("Resp", (), {
            "status_code": 200,
            "json": lambda self: {
                "index": 1, "prev_hash": ledger.GENESIS_HASH, "record_id": ledger.make_record_id("Device-001", "2026-12-08T00:00:01+00:00"),
                "merkle_root": ledger.make_merkle_root("Device-001", "aa" * 32, 0.5), "hash": "00" * 32,
                "mnt_signature": ledger.sign_message(hf_mod.MNT_PRIV_KEY, ledger.make_endorse_message(ledger.make_proposal_message(ledger.make_record_id("Device-001", "2026-12-08T00:00:01+00:00"), "Device-001", "aa" * 32, True, 0.5, 0.163046, "2026-12-08T00:00:01+00:00"), 1, ledger.GENESIS_HASH)),
                "mnt_public_key": hf_mod.MNT_PUB_HEX,
            },
        })()
        orig_post = fabric_manager.requests.post
        try:
            monkeypatch.setattr(fabric_manager.requests, "post", lambda *a, **kw: bad_resp)
            res_forged_hash = fabric_manager.fabric_client.endorse_and_commit(
                ledger.make_record_id("Device-001", "2026-12-08T00:00:01+00:00"),
                "Device-001", "aa" * 32, True, 0.5, 0.163046,
                "2026-12-08T00:00:01+00:00", "00" * 64, mfr_pub,
            )
            assert res_forged_hash["status"] == "error"
            assert "forged block_hash" in res_forged_hash["error"]
        finally:
            monkeypatch.setattr(fabric_manager.requests, "post", orig_post)

        # Dual-signed local block missing on wiped Org 2 -> MISMATCH & NO_SHARED_BLOCKS fail closed
        dual_chain, _, _ = _make_signed_chain(count=1)
        backend_main.system_state["blockchain"]["all_blocks"] = dual_chain
        r_wiped_org2 = client.get("/api/blockchain/verify", headers=admin_headers).json()
        assert r_wiped_org2["verified"] is False
        assert r_wiped_org2["consortium_verified"] is False
        assert r_wiped_org2["status"] == "MISMATCH"
        assert any("missing on Org 2 peer" in i for i in r_wiped_org2["issues"])

        # Org 2 /api/verify pins MANUFACTURER_PUBLIC_KEY against block key mismatch (1.4)
        prop_ts = "2026-12-08T01:02:03+00:00"
        prop_ph = hashlib.sha256(b"pinned-check").hexdigest()
        prop_rid = ledger.make_record_id("Device-004", prop_ts)
        prop_msg = ledger.make_proposal_message(prop_rid, "Device-004", prop_ph, True, 0.9, 0.163046, prop_ts)
        prop_sig = ledger.sign_message(mfr_priv, prop_msg)
        assert hf_client.post("/api/endorse-and-commit", json={
            "record_id": prop_rid, "device_id": "Device-004", "payload_hash": prop_ph,
            "is_anomaly": True, "anomaly_score": 0.9, "threshold": 0.163046,
            "timestamp": prop_ts, "mfr_signature": prop_sig, "mfr_public_key": mfr_pub,
        }).status_code == 200
        monkeypatch.setenv("MANUFACTURER_PUBLIC_KEY", "ff" * 32)
        v_unpinned = hf_client.get("/api/verify").json()
        assert v_unpinned["verified"] is False
        assert any("Unpinned ManufacturerMSP" in issue for issue in v_unpinned["issues"])
        monkeypatch.delenv("MANUFACTURER_PUBLIC_KEY", raising=False)

        # MongoDB failure AFTER Org 2 commit fails loudly (HTTP 500) and leaves RAM/pending_hashes uncorrupted (DG-11)
        class _FailInsertBlocks:
            async def find_one(self, *a, **kw):
                return {"index": 0, "hash": ledger.GENESIS_HASH}
            async def insert_one(self, *a, **kw):
                raise RuntimeError("Simulated Mongo write outage")
            async def count_documents(self, *a, **kw):
                return 1

        class _NoopCol:
            def find(self, *a, **kw):
                class _C:
                    async def to_list(self, length=None):
                        return []
                return _C()
            async def insert_one(self, *a, **kw):
                return type("R", (), {"inserted_id": "s1"})()
            async def count_documents(self, *a, **kw):
                return 0
            def aggregate(self, *a, **kw):
                class _C:
                    async def to_list(self, *args, **kwargs):
                        return []
                return _C()

        class _MockFailDb:
            def __getitem__(self, name):
                return _FailInsertBlocks() if name == "blockchain_blocks" else _NoopCol()

        orig_db = db_mod.db
        orig_pending = list(backend_main.system_state["blockchain"]["pending_hashes"])
        orig_blocks = list(backend_main.system_state["blockchain"]["all_blocks"])
        backend_main.system_state["blockchain"]["pending_hashes"] = ["keep-hash"]
        monkeypatch.setattr(db_mod, "db", _MockFailDb())
        try:
            fail_sensor = backend_main.SensorData(
                device_id="Device-010", temperature=99.5, vibration=9.8,
                power_usage=49.0, pressure=245.0,
                timestamp=(datetime.now(timezone.utc) + timedelta(microseconds=91)).isoformat(), signature="",
            )
            fail_sensor.signature = backend_main._sensor_signature(fail_sensor)
            from fastapi import HTTPException as _HTTPExc
            with pytest.raises(_HTTPExc) as exc_db:
                asyncio.run(backend_main._execute_telemetry_pipeline(fail_sensor, anchor_ledger=True))
            assert exc_db.value.status_code == 500
            assert backend_main.system_state["blockchain"]["pending_hashes"] == ["keep-hash"]
            assert len(backend_main.system_state["blockchain"]["all_blocks"]) == len(orig_blocks)
        finally:
            monkeypatch.setattr(db_mod, "db", orig_db)
            backend_main.system_state["blockchain"]["pending_hashes"] = orig_pending
            backend_main.system_state["blockchain"]["all_blocks"] = orig_blocks
    finally:
        backend_main.system_state["blockchain"]["all_blocks"] = orig_all
        monkeypatch.setenv("FABRIC_GATEWAY_URL", orig_gw)
        fabric_manager.fabric_client._status_cache = None


def test_org2_record_id_tamper_concurrent_anchoring_and_coordinated_reset(client, tmp_path, monkeypatch):
    import asyncio
    import sqlite3
    import org2_peer_client as fabric_manager
    from routes import auth as auth_mod

    if hasattr(backend_main.limiter, "reset"):
        backend_main.limiter.reset()
    client.post("/api/signup", json={"email": "admin.concurrent@example.com", "password": "AdminPassword123", "full_name": "Admin"})
    auth_mod.fallback_users["admin.concurrent@example.com"]["role"] = "admin"
    admin_tok = client.post("/api/login", json={"email": "admin.concurrent@example.com", "password": "AdminPassword123"}).json()["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_tok}"}

    orig_all = list(backend_main.system_state["blockchain"]["all_blocks"])
    orig_pending = list(backend_main.system_state["blockchain"]["pending_hashes"])
    orig_gw = os.environ.get("FABRIC_GATEWAY_URL", "")
    orig_mfr_pub = os.environ.get("MANUFACTURER_PUBLIC_KEY", "")
    orig_mnt_pub = os.environ.get("MAINTENANCE_PUBLIC_KEY", "")
    mfr_priv, mfr_pub, _ = ledger.get_org1_identity("concurrent-mfr")

    db_file = str(tmp_path / "org2_concurrent.db")
    monkeypatch.setenv("ORG2_DATABASE_URL", "")
    monkeypatch.setenv("ORG2_SQLITE_PATH", db_file)
    monkeypatch.setenv("ORG2_SKIP_DDL", "false")
    hf_mod = _load_hf_org2_module(db_file)
    hf_mod.SQLITE_FALLBACK_PATH = db_file
    hf_mod.init_db()
    hf_client = TestClient(hf_mod.app)

    fake_base = "http://org2-concurrent.test"
    monkeypatch.setenv("FABRIC_GATEWAY_URL", fake_base)
    monkeypatch.setenv("MAINTENANCE_PUBLIC_KEY", hf_mod.MNT_PUB_HEX)
    monkeypatch.delenv("MANUFACTURER_PUBLIC_KEY", raising=False)
    monkeypatch.setattr(fabric_manager.requests, "get", lambda u, params=None, timeout=6.0: hf_client.get(u.replace(fake_base, ""), params=params))
    monkeypatch.setattr(fabric_manager.requests, "post", lambda u, json=None, headers=None, timeout=6.0: hf_client.post(u.replace(fake_base, ""), json=json, headers=headers))
    fabric_manager.fabric_client._status_cache = None

    try:
        # 1. Direct record_id tampering in Org 2 SQLite must fail /api/verify (7.4)
        prop_ts = "2026-12-08T02:03:04+00:00"
        prop_ph = hashlib.sha256(b"tamper-record-id").hexdigest()
        prop_rid = ledger.make_record_id("Device-005", prop_ts)
        prop_msg = ledger.make_proposal_message(prop_rid, "Device-005", prop_ph, True, 0.85, 0.163046, prop_ts)
        prop_sig = ledger.sign_message(mfr_priv, prop_msg)
        assert hf_client.post("/api/endorse-and-commit", json={
            "record_id": prop_rid, "device_id": "Device-005", "payload_hash": prop_ph,
            "is_anomaly": True, "anomaly_score": 0.85, "threshold": 0.163046,
            "timestamp": prop_ts, "mfr_signature": prop_sig, "mfr_public_key": mfr_pub,
        }).status_code == 200

        conn = sqlite3.connect(db_file)
        conn.execute("UPDATE ledger_blocks SET record_id = ? WHERE block_index = 1", ("ff" * 32,))
        conn.commit()
        conn.close()

        r_tampered = hf_client.get("/api/verify").json()
        assert r_tampered["verified"] is False
        assert any("record_id mismatch" in issue for issue in r_tampered["issues"])

        # 2. Coordinated full-success reset when BOTH peers allow reset (7.2)
        monkeypatch.setenv("ALLOW_PRODUCTION_RESET", "true")
        monkeypatch.setattr(hf_mod, "_is_reset_enabled", lambda: True)
        r_reset_ok = client.post("/api/data/reset", headers=admin_headers)
        assert r_reset_ok.status_code == 200
        assert len(backend_main.system_state["blockchain"]["all_blocks"]) == 1
        assert hf_client.get("/api/verify").json()["total_blocks"] == 1

        # 3. Concurrent asyncio.gather anomaly anchoring produces sequential blocks #1 and #2 (1.2)
        monkeypatch.setenv("MANUFACTURER_PUBLIC_KEY", backend_main.ORG1_PUB_HEX)
        backend_main.system_state["blockchain"]["pending_hashes"] = []
        s1 = backend_main.SensorData(
            device_id="Device-001", temperature=99.5, vibration=9.8, power_usage=49.0, pressure=245.0,
            timestamp=(datetime.now(timezone.utc) + timedelta(microseconds=101)).isoformat(), signature="",
        )
        s2 = backend_main.SensorData(
            device_id="Device-002", temperature=99.5, vibration=9.8, power_usage=49.0, pressure=245.0,
            timestamp=(datetime.now(timezone.utc) + timedelta(microseconds=202)).isoformat(), signature="",
        )
        s1.signature = backend_main._sensor_signature(s1)
        s2.signature = backend_main._sensor_signature(s2)

        async def _run_concurrent():
            return await asyncio.gather(
                backend_main._execute_telemetry_pipeline(s1, anchor_ledger=True),
                backend_main._execute_telemetry_pipeline(s2, anchor_ledger=True),
            )

        res1, res2 = asyncio.run(_run_concurrent())
        assert res1["anomaly"] is True and res2["anomaly"] is True

        blocks = backend_main.system_state["blockchain"]["all_blocks"]
        assert [b["index"] for b in blocks] == [0, 1, 2]
        assert blocks[1]["prev_hash"] == blocks[0]["hash"]
        assert blocks[2]["prev_hash"] == blocks[1]["hash"]

        v_live = client.get("/api/blockchain/verify", headers=admin_headers).json()
        assert v_live["verified"] is True
        assert v_live["consortium_verified"] is True
        assert v_live["checked_blocks"] == 3
        assert v_live["remote_blocks"] == 3
        assert v_live["cross_peer_matched"] == 2
    finally:
        backend_main.system_state["blockchain"]["all_blocks"] = orig_all
        backend_main.system_state["blockchain"]["pending_hashes"] = orig_pending
        monkeypatch.setenv("FABRIC_GATEWAY_URL", orig_gw)
        monkeypatch.setenv("MANUFACTURER_PUBLIC_KEY", orig_mfr_pub)
        monkeypatch.setenv("MAINTENANCE_PUBLIC_KEY", orig_mnt_pub)
        fabric_manager.fabric_client._status_cache = None


def test_telemetry_persistence_and_audit_failure_states(monkeypatch):
    import asyncio
    import pytest
    from fastapi import HTTPException
    import database as db_mod
    import org2_peer_client as fabric_manager

    def _signed_spike(offset_us: int):
        s = backend_main.SensorData(
            device_id="Device-003",
            temperature=95.0,
            vibration=12.0,
            power_usage=15.0,
            pressure=5.0,
            current_avg=5.0,
            voltage_avg=245.0,
            timestamp=(datetime.now(timezone.utc) + timedelta(microseconds=offset_us)).isoformat(),
            signature="",
        )
        s.signature = backend_main._sensor_signature(s)
        return s

    class _MemCursor:
        def __init__(self, rows):
            self._rows = list(rows)
        def sort(self, *a, **kw):
            return self
        def limit(self, n):
            self._rows = self._rows[:n]
            return self
        async def to_list(self, length=None):
            return list(self._rows[:length] if length is not None else self._rows)

    class _MemCol:
        def __init__(self, fail_insert=False, fail_update_many=False):
            self.docs = []
            self.fail_insert = fail_insert
            self.fail_update_many = fail_update_many
            self._seq = 1
        async def insert_one(self, doc):
            if self.fail_insert:
                raise RuntimeError("simulated insert outage")
            c = dict(doc)
            c.setdefault("_id", f"id-{self._seq}")
            self._seq += 1
            self.docs.append(c)
            return type("R", (), {"inserted_id": c["_id"]})()
        async def find_one(self, *a, **kw):
            return dict(self.docs[-1]) if self.docs else None
        def find(self, *a, **kw):
            return _MemCursor([d for d in self.docs if not d.get("anchored")])
        async def update_many(self, query, update):
            if self.fail_update_many:
                raise RuntimeError("simulated update_many outage")
            ids = set(query.get("_id", {}).get("$in", []))
            for d in self.docs:
                if d.get("_id") in ids:
                    d.update(update.get("$set", {}))
            return type("R", (), {"matched_count": len(ids)})()
        async def count_documents(self, query=None):
            return len(self.docs)
        def aggregate(self, pipeline):
            return _MemCursor([])

    class _FakeStoreDb:
        def __init__(self, sensor_fail=False, alert_fail=False, flag_fail=False):
            self.cols = {
                "sensor_data": _MemCol(fail_insert=sensor_fail),
                "fraud_alerts": _MemCol(fail_insert=alert_fail, fail_update_many=flag_fail),
                "blockchain_blocks": _MemCol(),
            }
        def __getitem__(self, name):
            return self.cols[name]

    orig_db = db_mod.db
    orig_client = db_mod.mongodb_client
    orig_all = list(backend_main.system_state["blockchain"]["all_blocks"])
    orig_recent = list(backend_main.system_state["blockchain"]["recent_blocks"])
    orig_pending = list(backend_main.system_state["blockchain"]["pending_hashes"])
    orig_gw = os.environ.get("FABRIC_GATEWAY_URL", "")
    monkeypatch.setenv("FABRIC_GATEWAY_URL", "")
    monkeypatch.setattr(db_mod, "mongodb_client", object())

    try:
        # 1. Sensor write failure -> HTTP 503 and no alert/block attempted
        fake_sfail = _FakeStoreDb(sensor_fail=True)
        monkeypatch.setattr(db_mod, "db", fake_sfail)
        with pytest.raises(HTTPException) as exc_s:
            asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(301), anchor_ledger=True))
        assert exc_s.value.status_code == 503
        assert len(fake_sfail.cols["fraud_alerts"].docs) == 0
        assert len(fake_sfail.cols["blockchain_blocks"].docs) == 0

        # 2. Alert write failure during cooldown -> sensor preserved, explicit Partial + alert_write_failed
        fake_afail = _FakeStoreDb(alert_fail=True)
        monkeypatch.setattr(db_mod, "db", fake_afail)
        res_afail = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(302), anchor_ledger=False))
        assert res_afail["status"] == "Partial"
        assert res_afail["sensor_saved"] is True
        assert res_afail["alert_saved"] is False
        assert res_afail["audit_status"] == "alert_write_failed"
        assert res_afail["ledger_anchored"] is False
        assert res_afail["consortium_verified"] is False
        assert len(fake_afail.cols["sensor_data"].docs) == 1

        # 3. Alert saved during cooldown -> pending_batch
        fake_ok = _FakeStoreDb()
        monkeypatch.setattr(db_mod, "db", fake_ok)
        res_pend = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(303), anchor_ledger=False))
        assert res_pend["status"] == "Processed"
        assert res_pend["alert_saved"] is True
        assert res_pend["audit_status"] == "pending_batch"
        assert res_pend["ledger_anchored"] is False
        assert len(fake_ok.cols["fraud_alerts"].docs) == 1

        # 4. Next eligible batch with Org 2 unconfigured -> local_only_org1 (NOT consortium_verified)
        res_local = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(304), anchor_ledger=True))
        assert res_local["status"] == "Processed"
        assert res_local["ledger_anchored"] is True
        assert res_local["local_only"] is True
        assert res_local["consortium_verified"] is False
        assert res_local["audit_status"] == "local_only_org1"
        assert fake_ok.cols["blockchain_blocks"].docs[0]["status"] == "local_only_org1"

        # 5. Org 2 configured but endorsement fails -> Partial + local_only_peer_failed
        monkeypatch.setenv("FABRIC_GATEWAY_URL", "https://org2.offline.test")
        monkeypatch.setattr(
            fabric_manager.fabric_client,
            "endorse_and_commit",
            lambda *a, **kw: {"status": "offline", "error": "connection refused"},
        )
        res_pfail = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(305), anchor_ledger=True))
        assert res_pfail["status"] == "Partial"
        assert res_pfail["ledger_anchored"] is True
        assert res_pfail["local_only"] is True
        assert res_pfail["consortium_verified"] is False
        assert res_pfail["audit_status"] == "local_only_peer_failed"

        # 6. Local block insert succeeds but alert anchored-flag update fails -> Partial + block preserved
        fake_ffail = _FakeStoreDb(flag_fail=True)
        monkeypatch.setattr(db_mod, "db", fake_ffail)
        monkeypatch.setenv("FABRIC_GATEWAY_URL", "")
        res_ffail = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(306), anchor_ledger=True))
        assert res_ffail["status"] == "Partial"
        assert res_ffail["ledger_anchored"] is True
        assert res_ffail["consortium_verified"] is False
        assert res_ffail["audit_status"] == "partial_flag_update_failed"
        assert len(fake_ffail.cols["blockchain_blocks"].docs) == 1

        # 7. _transform_history_docs must NOT fabricate missing hash or label normal reading as verified
        transformed = backend_main._transform_history_docs([
            {
                "_id": "h1",
                "device_id": "Device-001",
                "temperature": 22.0,
                "vibration": 0.2,
                "power_usage": 2.0,
                "pressure": 0.0,
                "is_anomaly": False,
                "status": "normal",
                "hash": "",
                "timestamp": "2026-12-27T00:00:00+00:00",
            }
        ])
        assert transformed[0]["hash"] is None
        assert transformed[0]["has_recorded_hash"] is False
        assert transformed[0]["status"] == "recorded"
        assert transformed[0]["record_status"] == "recorded"
    finally:
        monkeypatch.setattr(db_mod, "db", orig_db)
        monkeypatch.setattr(db_mod, "mongodb_client", orig_client)
        monkeypatch.setenv("FABRIC_GATEWAY_URL", orig_gw)
        backend_main.system_state["blockchain"]["all_blocks"] = orig_all
        backend_main.system_state["blockchain"]["recent_blocks"] = orig_recent
        backend_main.system_state["blockchain"]["pending_hashes"] = orig_pending


def test_batch_anchoring_skips_hashless_alert_and_labels_signature_scope(monkeypatch):
    import asyncio
    import database as db_mod
    import org2_peer_client as fabric_manager

    def _signed_spike(offset_us: int):
        s = backend_main.SensorData(
            device_id="Device-004",
            temperature=95.0,
            vibration=12.0,
            power_usage=15.0,
            pressure=5.0,
            current_avg=5.0,
            voltage_avg=245.0,
            timestamp=(datetime.now(timezone.utc) + timedelta(microseconds=offset_us)).isoformat(),
            signature="",
        )
        s.signature = backend_main._sensor_signature(s)
        return s

    class _MemCursor:
        def __init__(self, rows):
            self._rows = list(rows)
        def sort(self, *a, **kw):
            return self
        def limit(self, n):
            self._rows = self._rows[:n]
            return self
        async def to_list(self, length=None):
            return list(self._rows[:length] if length is not None else self._rows)

    class _MemCol:
        def __init__(self, fail_insert=False, fail_update_many=False):
            self.docs = []
            self.fail_insert = fail_insert
            self.fail_update_many = fail_update_many
            self._seq = 1
        async def insert_one(self, doc):
            if self.fail_insert:
                raise RuntimeError("simulated insert outage")
            c = dict(doc)
            c.setdefault("_id", f"id-{self._seq}")
            self._seq += 1
            self.docs.append(c)
            return type("R", (), {"inserted_id": c["_id"]})()
        async def find_one(self, *a, **kw):
            return dict(self.docs[-1]) if self.docs else None
        def find(self, *a, **kw):
            return _MemCursor([d for d in self.docs if not d.get("anchored")])
        async def update_many(self, query, update):
            if self.fail_update_many:
                raise RuntimeError("simulated update_many outage")
            ids = set(query.get("_id", {}).get("$in", []))
            for d in self.docs:
                if d.get("_id") in ids:
                    d.update(update.get("$set", {}))
            return type("R", (), {"matched_count": len(ids)})()
        async def count_documents(self, query=None):
            return len(self.docs)
        def aggregate(self, pipeline):
            return _MemCursor([])

    class _FakeDb:
        def __init__(self, alert_fail=False, flag_fail=False):
            self.cols = {
                "sensor_data": _MemCol(),
                "fraud_alerts": _MemCol(fail_insert=alert_fail, fail_update_many=flag_fail),
                "blockchain_blocks": _MemCol(),
            }
        def __getitem__(self, name):
            return self.cols[name]

    orig_db = db_mod.db
    orig_client = db_mod.mongodb_client
    orig_all = list(backend_main.system_state["blockchain"]["all_blocks"])
    orig_recent = list(backend_main.system_state["blockchain"]["recent_blocks"])
    orig_pending = list(backend_main.system_state["blockchain"]["pending_hashes"])
    orig_gw = os.environ.get("FABRIC_GATEWAY_URL", "")
    monkeypatch.setattr(db_mod, "mongodb_client", object())

    try:
        # 1. Valid alert + hashless alert in same pending batch: ONLY valid alert marked anchored
        fake_batch = _FakeDb()
        valid_hash = "11" * 32
        fake_batch.cols["fraud_alerts"].docs.extend([
            {"_id": "valid-1", "anchored": False, "anomaly_data": {"hash": valid_hash}},
            {"_id": "hashless-1", "anchored": False, "anomaly_data": {}},
        ])
        monkeypatch.setattr(db_mod, "db", fake_batch)
        monkeypatch.setenv("FABRIC_GATEWAY_URL", "")

        res_batch = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(501), anchor_ledger=True))
        assert res_batch["ledger_anchored"] is True
        by_id = {d["_id"]: d for d in fake_batch.cols["fraud_alerts"].docs}
        assert by_id["valid-1"]["anchored"] is True
        assert by_id["hashless-1"]["anchored"] is False
        assert res_batch["unanchored_missing_digest_count"] == 1
        assert fake_batch.cols["blockchain_blocks"].docs[0]["status"] == "local_only_org1"
        assert valid_hash in fake_batch.cols["blockchain_blocks"].docs[0]["batch_hashes"]

        # 2. Peer commits, alert insert fails -> block stored with signature scope dual_signed (NOT consortium_verified)
        fake_afail = _FakeDb(alert_fail=True)
        monkeypatch.setattr(db_mod, "db", fake_afail)
        monkeypatch.setenv("FABRIC_GATEWAY_URL", "https://org2.mock.test")
        monkeypatch.setattr(
            fabric_manager.fabric_client,
            "endorse_and_commit",
            lambda *a, **kw: {
                "status": "committed",
                "block": {"mnt_signature": "aa" * 64, "mnt_public_key": "bb" * 32, "hash": "cc" * 32},
            },
        )
        res_afail = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(502), anchor_ledger=True))
        assert res_afail["status"] == "Partial"
        assert res_afail["consortium_verified"] is False
        assert res_afail["audit_status"] == "partial_alert_write_failed"
        assert fake_afail.cols["blockchain_blocks"].docs[0]["status"] == "dual_signed"

        # 3. Peer commits, alert flag update fails -> block stored with signature scope dual_signed (NOT consortium_verified)
        fake_ffail = _FakeDb(flag_fail=True)
        monkeypatch.setattr(db_mod, "db", fake_ffail)
        res_ffail = asyncio.run(backend_main._execute_telemetry_pipeline(_signed_spike(503), anchor_ledger=True))
        assert res_ffail["status"] == "Partial"
        assert res_ffail["consortium_verified"] is False
        assert res_ffail["audit_status"] == "partial_flag_update_failed"
        assert fake_ffail.cols["blockchain_blocks"].docs[0]["status"] == "dual_signed"
    finally:
        monkeypatch.setattr(db_mod, "db", orig_db)
        monkeypatch.setattr(db_mod, "mongodb_client", orig_client)
        monkeypatch.setenv("FABRIC_GATEWAY_URL", orig_gw)
        backend_main.system_state["blockchain"]["all_blocks"] = orig_all
        backend_main.system_state["blockchain"]["recent_blocks"] = orig_recent
        backend_main.system_state["blockchain"]["pending_hashes"] = orig_pending
