import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel

try:
    import psycopg2
except ImportError:
    psycopg2 = None

GENESIS_HASH = "0" * 64
GENESIS_MERKLE = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
SQLITE_FALLBACK_PATH = os.getenv("ORG2_SQLITE_PATH", os.path.join(tempfile.gettempdir(), "depin_org2_ledger.db"))
BLOCK_COLS = (
    "block_index, prev_hash, merkle_root, payload_hash, block_hash, record_id, device_id, "
    "is_anomaly, anomaly_score, threshold, org_msp, mfr_signature, mfr_public_key, "
    "mnt_signature, mnt_public_key, timestamp, committed_at"
)
_db_lock = threading.Lock()
_db_ready = False
_cached_summary: Optional[Tuple[int, str]] = None


def _canonical_json(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _sha256_json(payload: Dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _load_org2_identity() -> Tuple[Ed25519PrivateKey, str, str]:
    raw_hex = os.getenv("MAINTENANCE_PRIVATE_KEY", "").strip().lower()
    if raw_hex:
        if len(raw_hex) != 64:
            raise ValueError("MAINTENANCE_PRIVATE_KEY must be 64 hex characters (32-byte seed)")
        priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(raw_hex))
        source = "env_key"
    elif os.getenv("APP_ENV", "production").strip().lower() == "dev":
        priv = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"depin-org2-dev:maintenance-msp").digest())
        source = "derived_dev_key"
    else:
        raise RuntimeError("MAINTENANCE_PRIVATE_KEY is required when APP_ENV is not 'dev'")
    return priv, priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex(), source


MNT_PRIV_KEY, MNT_PUB_HEX, MNT_KEY_MODE = _load_org2_identity()


def _verify_sig(pub_hex: str, msg: str, sig_hex: str) -> bool:
    if not pub_hex or not sig_hex:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex.strip())).verify(
            bytes.fromhex(sig_hex.strip()), msg.encode("utf-8")
        )
        return True
    except (ValueError, InvalidSignature):
        return False


def make_record_id(device_id: str, timestamp: str) -> str:
    return hashlib.sha256(f"{device_id}:{timestamp}".encode("utf-8")).hexdigest()


def make_proposal_message(record_id: str, device_id: str, payload_hash: str, is_anomaly: bool, anomaly_score: float, threshold: float, timestamp: str) -> str:
    return _canonical_json({
        "record_id": record_id, "device_id": device_id, "payload_hash": payload_hash,
        "is_anomaly": int(bool(is_anomaly)), "anomaly_score": round(float(anomaly_score), 6),
        "threshold": round(float(threshold), 6), "timestamp": timestamp,
    })


def make_endorse_message(proposal_msg: str, index: int, prev_hash: str) -> str:
    return _canonical_json({"proposal": proposal_msg, "index": int(index), "prev_hash": prev_hash})


def compute_block_hash(index: int, prev_hash: str, merkle_root: str, payload_hash: str, timestamp: str, mfr_signature: str, mnt_signature: str = "") -> str:
    return _sha256_json({
        "index": int(index), "prev_hash": prev_hash, "merkle_root": merkle_root,
        "payload_hash": payload_hash, "timestamp": timestamp,
        "mfr_signature": mfr_signature, "mnt_signature": mnt_signature,
    })


def _use_postgres() -> bool:
    return bool(os.getenv("ORG2_DATABASE_URL", "").strip() and psycopg2 is not None)


def _storage_backend() -> str:
    return "neon_postgresql" if _use_postgres() else "sqlite_fallback"


def _ph() -> str:
    return "%s" if _use_postgres() else "?"


@contextmanager
def _db_cursor(commit: bool = False):
    with _db_lock:
        conn = psycopg2.connect(os.getenv("ORG2_DATABASE_URL", "").strip(), connect_timeout=10) if _use_postgres() else sqlite3.connect(SQLITE_FALLBACK_PATH, check_same_thread=False)
        try:
            cur = conn.cursor()
            yield cur
            if commit:
                conn.commit()
        except Exception:
            if commit:
                conn.rollback()
            raise
        finally:
            conn.close()


def _is_reset_enabled() -> bool:
    return os.getenv("ALLOW_PRODUCTION_RESET", "false").strip().lower() in ("true", "1", "yes")


def _skip_ddl_enabled() -> bool:
    return os.getenv("ORG2_SKIP_DDL", "false").strip().lower() in ("true", "1", "yes")


def init_db():
    global _db_ready
    now_iso = datetime.now(timezone.utc).isoformat()
    p = _ph()
    genesis_vals = (
        0, "0", GENESIS_MERKLE, GENESIS_HASH, GENESIS_HASH, GENESIS_HASH, "Fleet-Genesis",
        0, 0.0, 0.0, "OrdererMSP", "", "", "", MNT_PUB_HEX, now_iso, now_iso,
    )
    if _skip_ddl_enabled():
        try:
            with _db_cursor() as cur:
                cur.execute("SELECT 1 FROM ledger_blocks WHERE block_index = 0")
                if cur.fetchone() is None:
                    raise RuntimeError("ORG2_SKIP_DDL=true requires pre-migrated ledger_blocks with Genesis (#0)")
                cur.execute("SELECT COUNT(*) FROM world_state")
                cur.fetchone()
                if _use_postgres():
                    cur.execute(
                        "SELECT t.tgname FROM pg_trigger t "
                        "JOIN pg_class c ON c.oid = t.tgrelid "
                        "WHERE c.relname = 'ledger_blocks' AND NOT t.tgisinternal"
                    )
                    triggers = {row[0] for row in cur.fetchall()}
                    required = {"trg_prevent_ledger_update", "trg_prevent_ledger_delete"}
                    if not required.issubset(triggers):
                        raise RuntimeError(f"ORG2_SKIP_DDL=true missing append-only triggers: {sorted(required - triggers)}")
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"ORG2_SKIP_DDL=true requires pre-migrated schema: {exc}") from exc
        _db_ready = True
        return

    with _db_cursor(commit=True) as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ledger_blocks (
                block_index BIGINT PRIMARY KEY, prev_hash TEXT NOT NULL, merkle_root TEXT NOT NULL,
                payload_hash TEXT NOT NULL, block_hash TEXT NOT NULL UNIQUE, record_id TEXT NOT NULL,
                device_id TEXT NOT NULL, is_anomaly INTEGER NOT NULL, anomaly_score DOUBLE PRECISION NOT NULL,
                threshold DOUBLE PRECISION NOT NULL, org_msp TEXT NOT NULL, mfr_signature TEXT NOT NULL,
                mfr_public_key TEXT NOT NULL, mnt_signature TEXT NOT NULL, mnt_public_key TEXT NOT NULL,
                timestamp TEXT NOT NULL, committed_at TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS world_state (
                record_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, is_anomaly INTEGER NOT NULL,
                anomaly_score DOUBLE PRECISION NOT NULL, data_hash TEXT NOT NULL,
                block_index BIGINT NOT NULL, committed_at TEXT NOT NULL
            )
        """)
        if _use_postgres():
            # Row-level triggers block UPDATE/DELETE mutations for non-DDL paths;
            # TRUNCATE still requires table ownership, so runtime should use a non-owner role + ALLOW_PRODUCTION_RESET=false.
            cur.execute("DROP RULE IF EXISTS prevent_block_update ON ledger_blocks")
            cur.execute("DROP RULE IF EXISTS prevent_block_delete ON ledger_blocks")
            cur.execute("""
                CREATE OR REPLACE FUNCTION prevent_ledger_mutation()
                RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'ledger_blocks is append-only; % is blocked', TG_OP;
                END;
                $$ LANGUAGE plpgsql;
            """)
            cur.execute("DROP TRIGGER IF EXISTS trg_prevent_ledger_update ON ledger_blocks")
            cur.execute("DROP TRIGGER IF EXISTS trg_prevent_ledger_delete ON ledger_blocks")
            cur.execute("CREATE TRIGGER trg_prevent_ledger_update BEFORE UPDATE ON ledger_blocks FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation()")
            cur.execute("CREATE TRIGGER trg_prevent_ledger_delete BEFORE DELETE ON ledger_blocks FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation()")

        cur.execute("SELECT 1 FROM ledger_blocks WHERE block_index = 0")
        if cur.fetchone() is None:
            try:
                cur.execute(f"INSERT INTO ledger_blocks ({BLOCK_COLS}) VALUES ({', '.join([p] * 17)})", genesis_vals)
            except Exception as exc:
                if "duplicate key" not in str(exc).lower() and "unique constraint" not in str(exc).lower():
                    raise
    _db_ready = True


def _ensure_db():
    if not _db_ready:
        init_db()


def _row_to_block(row) -> Dict[str, Any]:
    return {
        "index": int(row[0]), "prev_hash": row[1], "merkle_root": row[2], "payload_hash": row[3],
        "hash": row[4], "record_id": row[5], "device_id": row[6], "is_anomaly": bool(row[7]),
        "anomaly_score": float(row[8]), "threshold": float(row[9]), "orgMSP": row[10],
        "mfr_signature": row[11], "mfr_public_key": row[12], "mnt_signature": row[13],
        "mnt_public_key": row[14], "timestamp": row[15], "committed_at": row[16],
        "ledger_mode": "consortium_2org" if row[13] else "genesis", "status": "consortium_verified",
    }


def fetch_blocks(limit: int = 20, ascending: bool = False, min_index: int = 0) -> List[Dict[str, Any]]:
    _ensure_db()
    order, p = ("ASC" if ascending else "DESC"), _ph()
    safe_limit = max(1, min(int(limit), 5000))
    safe_min = max(0, int(min_index))
    with _db_cursor() as cur:
        cur.execute(
            f"SELECT {BLOCK_COLS} FROM ledger_blocks WHERE block_index >= {p} ORDER BY block_index {order} LIMIT {p}",
            (safe_min, safe_limit),
        )
        return [_row_to_block(r) for r in cur.fetchall()]


def fetch_summary() -> Tuple[int, str]:
    global _cached_summary
    _ensure_db()
    with _db_cursor() as cur:
        cur.execute("SELECT COUNT(*), COALESCE(MAX(block_index), 0) FROM ledger_blocks")
        cnt, max_idx = cur.fetchone()
        cur.execute(f"SELECT block_hash FROM ledger_blocks WHERE block_index = {_ph()}", (max_idx,))
        row = cur.fetchone()
        summary = (int(cnt), (row[0] if row else GENESIS_HASH))
        _cached_summary = summary
        return summary


app = FastAPI(title="DePIN-Guard MaintenanceMSP Consortium Validator", version="2.0.0")


class EndorseRequest(BaseModel):
    record_id: Optional[str] = None
    device_id: str
    asset_type: str = "Industrial Machine"
    payload_hash: str
    is_anomaly: bool = True
    anomaly_score: float = 0.0
    threshold: float = 0.163046
    timestamp: str
    mfr_signature: str
    mfr_public_key: str


@app.get("/")
def root_overview():
    return {
        "service": "DePIN-Guard MaintenanceMSP Consortium Validator",
        "org_msp": "MaintenanceMSP",
        "storage_backend": _storage_backend(),
        "endpoints": ["/health", "/api/public-key", "/api/network-status", "/api/endorse-and-commit", "/api/blocks", "/api/verify", "/api/reset"],
    }


@app.get("/health")
def health_check(live: bool = False):
    if live:
        total, latest_hash = fetch_summary()
        db_queried = True
        stats_source = "database"
    elif _cached_summary is not None:
        total, latest_hash = _cached_summary
        db_queried = False
        stats_source = "memory_cache"
    else:
        total, latest_hash = None, None
        db_queried = False
        stats_source = "skipped_lightweight"
    return {
        "status": "healthy", "org_msp": "MaintenanceMSP", "channel": "mychannel",
        "storage_backend": _storage_backend(), "key_mode": MNT_KEY_MODE,
        "mnt_public_key": MNT_PUB_HEX, "total_blocks": total, "latest_hash": latest_hash,
        "db_queried": db_queried, "stats_source": stats_source,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/public-key")
def get_public_key():
    return {"org_msp": "MaintenanceMSP", "algorithm": "Ed25519", "key_mode": MNT_KEY_MODE, "public_key": MNT_PUB_HEX}


@app.get("/api/network-status")
def network_status():
    total, latest_hash = fetch_summary()
    return {
        "network": "DePIN-Consortium", "channel": "mychannel",
        "endorsement_policy": "AND('ManufacturerMSP', 'MaintenanceMSP')",
        "contract_spec": "blockchain/chaincode-go/chaincode/smartcontract.go",
        "storage_backend": _storage_backend(), "key_mode": MNT_KEY_MODE,
        "mfr_key_pinned": bool(os.getenv("MANUFACTURER_PUBLIC_KEY", "").strip()),
        "reset_enabled": _is_reset_enabled(),
        "skip_ddl": _skip_ddl_enabled(),
        "mnt_public_key": MNT_PUB_HEX, "total_committed_blocks": total, "latest_block_hash": latest_hash,
    }


@app.post("/api/endorse-and-commit")
def endorse_and_commit(req: EndorseRequest):
    global _cached_summary
    if not req.device_id.strip() or not req.payload_hash.strip() or not req.timestamp.strip():
        raise HTTPException(status_code=422, detail="device_id, payload_hash, and timestamp are required")
    pinned_mfr = os.getenv("MANUFACTURER_PUBLIC_KEY", "").strip().lower()
    if not pinned_mfr and os.getenv("APP_ENV", "production").strip().lower() != "dev":
        raise HTTPException(status_code=503, detail="MANUFACTURER_PUBLIC_KEY is not configured")
    if pinned_mfr and req.mfr_public_key.strip().lower() != pinned_mfr:
        raise HTTPException(status_code=403, detail="Unauthorized ManufacturerMSP public key")

    record_id = (req.record_id or make_record_id(req.device_id, req.timestamp)).strip().lower()
    if record_id != make_record_id(req.device_id, req.timestamp):
        raise HTTPException(status_code=422, detail="record_id does not match sha256(device_id:timestamp)")

    normalized_mfr_pub = req.mfr_public_key.strip().lower()
    proposal_msg = make_proposal_message(record_id, req.device_id, req.payload_hash, req.is_anomaly, req.anomaly_score, req.threshold, req.timestamp)
    if not _verify_sig(normalized_mfr_pub, proposal_msg, req.mfr_signature):
        raise HTTPException(status_code=403, detail="Invalid ManufacturerMSP Ed25519 signature")

    _ensure_db()
    p = _ph()
    with _db_cursor(commit=True) as cur:
        if _use_postgres():
            # Serialize cross-container serverless commits via transaction-scoped PostgreSQL advisory lock
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('depin_org2_ledger_append'))")
        cur.execute(f"SELECT 1 FROM world_state WHERE record_id = {p}", (record_id,))
        if cur.fetchone() is not None:
            raise HTTPException(status_code=409, detail=f"Record {record_id} already exists in world_state")

        cur.execute("SELECT block_index, block_hash FROM ledger_blocks ORDER BY block_index DESC LIMIT 1")
        last = cur.fetchone()
        next_idx, prev_hash = (int(last[0]) + 1, last[1]) if last else (1, GENESIS_HASH)
        merkle_root = _sha256_json({"device_id": req.device_id, "payload_hash": req.payload_hash, "anomaly_score": round(float(req.anomaly_score), 6)})
        mnt_signature = MNT_PRIV_KEY.sign(make_endorse_message(proposal_msg, next_idx, prev_hash).encode("utf-8")).hex()
        block_hash = compute_block_hash(next_idx, prev_hash, merkle_root, req.payload_hash, req.timestamp, req.mfr_signature, mnt_signature)
        committed_at = datetime.now(timezone.utc).isoformat()

        cur.execute(
            f"INSERT INTO ledger_blocks ({BLOCK_COLS}) VALUES ({', '.join([p] * 17)})",
            (next_idx, prev_hash, merkle_root, req.payload_hash, block_hash, record_id, req.device_id,
             int(req.is_anomaly), float(req.anomaly_score), float(req.threshold), "ManufacturerMSP + MaintenanceMSP",
             req.mfr_signature, normalized_mfr_pub, mnt_signature, MNT_PUB_HEX, req.timestamp, committed_at),
        )
        cur.execute(
            f"INSERT INTO world_state (record_id, device_id, is_anomaly, anomaly_score, data_hash, block_index, committed_at) VALUES ({', '.join([p] * 7)})",
            (record_id, req.device_id, int(req.is_anomaly), float(req.anomaly_score), req.payload_hash, next_idx, committed_at),
        )
    _cached_summary = (next_idx + 1, block_hash)

    return {
        "status": "COMMITTED", "index": next_idx, "hash": block_hash, "prev_hash": prev_hash,
        "merkle_root": merkle_root, "payload_hash": req.payload_hash, "record_id": record_id,
        "mfr_signature": req.mfr_signature, "mfr_public_key": normalized_mfr_pub,
        "mnt_signature": mnt_signature, "mnt_public_key": MNT_PUB_HEX,
        "validator": "ManufacturerMSP + MaintenanceMSP", "channel": "mychannel", "storage_backend": _storage_backend(),
    }


@app.get("/api/blocks")
def get_blocks(
    limit: int = Query(50, ge=1, le=5000),
    order: str = "desc",
    min_index: int = Query(0, ge=0),
):
    total, _ = fetch_summary()
    ascending = str(order).strip().lower() == "asc"
    return {
        "total_blocks": total,
        "channel": "mychannel",
        "storage_backend": _storage_backend(),
        "order": "asc" if ascending else "desc",
        "blocks": fetch_blocks(limit=limit, ascending=ascending, min_index=min_index),
    }


@app.get("/api/verify")
def verify_org2_ledger(limit: Optional[int] = Query(default=None, ge=1, le=50000)):
    pinned_mfr = os.getenv("MANUFACTURER_PUBLIC_KEY", "").strip().lower()
    if not pinned_mfr and os.getenv("APP_ENV", "production").strip().lower() != "dev":
        raise HTTPException(status_code=503, detail="MANUFACTURER_PUBLIC_KEY is not configured")

    total_blocks, _ = fetch_summary()
    target_limit = min(limit, total_blocks) if limit is not None else total_blocks
    if total_blocks == 0 or target_limit == 0:
        return {
            "verified": False, "status": "EMPTY_LEDGER", "checked_blocks": 0,
            "total_blocks": total_blocks, "truncated": False, "issues": ["No blocks"],
        }

    blocks: List[Dict[str, Any]] = []
    min_index = 0
    while len(blocks) < target_limit:
        batch_size = min(2000, target_limit - len(blocks))
        batch = fetch_blocks(limit=batch_size, ascending=True, min_index=min_index)
        if not batch:
            break
        blocks.extend(batch)
        min_index = int(batch[-1]["index"]) + 1

    if not blocks:
        return {
            "verified": False, "status": "EMPTY_LEDGER", "checked_blocks": 0,
            "total_blocks": total_blocks, "truncated": False, "issues": ["No blocks"],
        }

    issues: List[str] = []
    if blocks[0]["index"] != 0 or blocks[0]["hash"] != GENESIS_HASH:
        issues.append("Invalid genesis block (#0)")
    for i in range(1, len(blocks)):
        prev_blk, blk = blocks[i - 1], blocks[i]
        idx = blk["index"]
        if idx != prev_blk["index"] + 1:
            issues.append(f"Index gap at block #{idx}")
        if blk["prev_hash"] != prev_blk["hash"]:
            issues.append(f"prev_hash mismatch at block #{idx}")
        expected_record_id = make_record_id(blk["device_id"], blk["timestamp"])
        if str(blk.get("record_id", "")).strip().lower() != expected_record_id:
            issues.append(f"record_id mismatch at block #{idx}")
        blk_mfr_pub = str(blk.get("mfr_public_key", "")).strip().lower()
        if pinned_mfr and blk_mfr_pub != pinned_mfr:
            issues.append(f"Unpinned ManufacturerMSP public key at block #{idx}")
        blk_mnt_pub = str(blk.get("mnt_public_key", "")).strip().lower()
        if blk_mnt_pub and blk_mnt_pub != MNT_PUB_HEX:
            issues.append(f"Unpinned MaintenanceMSP public key at block #{idx}")
        proposal_msg = make_proposal_message(expected_record_id, blk["device_id"], blk["payload_hash"], blk["is_anomaly"], blk["anomaly_score"], blk["threshold"], blk["timestamp"])
        if not _verify_sig(blk_mfr_pub, proposal_msg, blk["mfr_signature"]):
            issues.append(f"Invalid ManufacturerMSP signature at block #{idx}")
        if not _verify_sig(MNT_PUB_HEX, make_endorse_message(proposal_msg, idx, blk["prev_hash"]), blk["mnt_signature"]):
            issues.append(f"Invalid MaintenanceMSP signature at block #{idx}")
        expected_merkle = _sha256_json({
            "device_id": blk["device_id"],
            "payload_hash": blk["payload_hash"],
            "anomaly_score": round(float(blk["anomaly_score"]), 6),
        })
        if blk["merkle_root"] != expected_merkle:
            issues.append(f"Payload digest mismatch at block #{idx}")
        if blk["hash"] != compute_block_hash(idx, blk["prev_hash"], blk["merkle_root"], blk["payload_hash"], blk["timestamp"], blk["mfr_signature"], blk["mnt_signature"]):
            issues.append(f"Block hash mismatch at block #{idx}")

    truncated = len(blocks) < total_blocks
    verified = (not issues) and (not truncated)
    status = "TAMPERED" if issues else ("PARTIAL_RANGE" if truncated else "VERIFIED")
    return {
        "verified": verified, "status": status, "storage_backend": _storage_backend(),
        "checked_blocks": len(blocks), "total_blocks": total_blocks, "truncated": truncated,
        "verified_from_index": blocks[0]["index"], "verified_to_index": blocks[-1]["index"],
        "issues": issues[:20],
    }


@app.post("/api/reset")
def reset_org2_ledger(x_api_key: Optional[str] = Header(default=None)):
    global _cached_summary, _db_ready
    if not _is_reset_enabled():
        raise HTTPException(
            status_code=403,
            detail="Org 2 ledger reset is disabled by default; set ALLOW_PRODUCTION_RESET=true for break-glass maintenance",
        )
    expected_key = os.getenv("DEPIN_API_KEY", "").strip()
    if not expected_key:
        raise HTTPException(status_code=503, detail="DEPIN_API_KEY is not configured")
    if not x_api_key or not hmac.compare_digest(x_api_key, expected_key):
        raise HTTPException(status_code=403, detail="Valid X-API-Key required to reset Org 2 ledger")
    _ensure_db()
    now_iso = datetime.now(timezone.utc).isoformat()
    p = _ph()
    genesis_vals = (
        0, "0", GENESIS_MERKLE, GENESIS_HASH, GENESIS_HASH, GENESIS_HASH, "Fleet-Genesis",
        0, 0.0, 0.0, "OrdererMSP", "", "", "", MNT_PUB_HEX, now_iso, now_iso,
    )
    with _db_cursor(commit=True) as cur:
        if _use_postgres():
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('depin_org2_ledger_append'))")
            cur.execute("TRUNCATE TABLE world_state, ledger_blocks")
        else:
            cur.execute("DELETE FROM world_state")
            cur.execute("DELETE FROM ledger_blocks")
        cur.execute(f"INSERT INTO ledger_blocks ({BLOCK_COLS}) VALUES ({', '.join([p] * 17)})", genesis_vals)
    _cached_summary = (1, GENESIS_HASH)
    _db_ready = True
    total, latest_hash = fetch_summary()
    return {"status": "reset", "total_blocks": total, "latest_hash": latest_hash}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "7860")))
