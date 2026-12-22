import hashlib
import importlib.util
import inspect
import os
import sqlite3
from datetime import datetime, timezone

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

    # API-key authenticated reset restores Genesis-only state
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
        r_proc = client.post("/api/process_data", json=payload, headers=api_headers)
        assert r_proc.status_code == 200
        assert r_proc.json()["anomaly"] is True

        r_chain = client.get("/api/blockchain", headers=api_headers)
        assert r_chain.status_code == 200
        chain_body = r_chain.json()
        assert chain_body["gateway_status"]["ready"] is True
        assert chain_body["gateway_status"]["mode"] == "consortium_2org"
        assert chain_body["org1_public_key"]

        r_verify = client.get("/api/blockchain/verify", headers=api_headers)
        assert r_verify.status_code == 200
        v_body = r_verify.json()
        assert v_body["verified"] is True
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

        r_verify_cd = client.get("/api/blockchain/verify", headers=api_headers)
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

        r_chain_batch = client.get("/api/blockchain", headers=api_headers)
        assert r_chain_batch.status_code == 200
        assert r_chain_batch.json()["total_blocks"] == 3
        assert r_chain_batch.json()["transactions"] == 4
        assert r_chain_batch.json()["anomalies_anchored"] == 3

        r_verify_batch = client.get("/api/blockchain/verify", headers=api_headers)
        assert r_verify_batch.status_code == 200
        assert r_verify_batch.json()["verified"] is True
        assert r_verify_batch.json()["dual_signed_blocks"] == 2
        assert r_verify_batch.json()["cross_peer_status"] == "SYNCED"
        assert r_verify_batch.json()["cross_peer_matched"] == 2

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

        r_mismatch = client.get("/api/blockchain/verify", headers=api_headers)
        assert r_mismatch.status_code == 200
        m_body = r_mismatch.json()
        assert m_body["verified"] is False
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
    api_headers = {"X-API-Key": os.environ["DEPIN_API_KEY"]}
    resp = client.get("/api/fraud-alerts", headers=api_headers)
    assert resp.status_code == 200
    assert "total_blocks" in resp.json()["stats"]


