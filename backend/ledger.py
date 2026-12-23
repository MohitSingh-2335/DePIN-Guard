import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

GENESIS_HASH = "0" * 64
GENESIS_MERKLE = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _canonical_json(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def public_key_hex(priv_key: Ed25519PrivateKey) -> str:
    return priv_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def get_org1_identity(fallback_secret: str = "", allow_dev_key: Optional[bool] = None) -> Tuple[Ed25519PrivateKey, str, str]:
    """Load ManufacturerMSP Ed25519 key from env, allowing derived dev keys only when APP_ENV=dev."""
    env_hex = os.getenv("MANUFACTURER_PRIVATE_KEY", "").strip().lower()
    if env_hex:
        if len(env_hex) != 64:
            raise ValueError("Ed25519 private seed must be 64 hex characters (32 bytes)")
        priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(env_hex))
        return priv, public_key_hex(priv), "env_key"

    if allow_dev_key is None:
        allow_dev_key = os.getenv("APP_ENV", "production").strip().lower() == "dev"
    if not allow_dev_key:
        raise RuntimeError("MANUFACTURER_PRIVATE_KEY is required when APP_ENV is not 'dev'")

    seed = hashlib.sha256(f"{fallback_secret or 'depin-dev'}:manufacturer-msp".encode("utf-8")).digest()
    priv = Ed25519PrivateKey.from_private_bytes(seed)
    return priv, public_key_hex(priv), "derived_dev_key"


def sign_message(priv_key: Ed25519PrivateKey, message: str) -> str:
    return priv_key.sign(message.encode("utf-8")).hex()


def verify_signature(pub_hex: str, message: str, sig_hex: str) -> bool:
    if not pub_hex or not sig_hex:
        return False
    try:
        pub_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex.strip()))
        pub_key.verify(bytes.fromhex(sig_hex.strip()), message.encode("utf-8"))
        return True
    except (ValueError, InvalidSignature):
        return False


def make_genesis_block(timestamp: Optional[str] = None) -> Dict[str, Any]:
    return {
        "index": 0,
        "id": 0,
        "hash": GENESIS_HASH,
        "prev_hash": "0",
        "merkle_root": GENESIS_MERKLE,
        "payload_hash": GENESIS_HASH,
        "record_id": GENESIS_HASH,
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        "device_id": "Fleet-Genesis",
        "anomaly_score": 0.0,
        "orgMSP": "OrdererMSP",
        "transactions": 1,
        "tx_count": 1,
        "ledger_mode": "genesis",
        "status": "consortium_verified",
        "validator": "Consortium-Genesis-Authority",
    }


def make_record_id(device_id: str, timestamp: str) -> str:
    return hashlib.sha256(f"{device_id}:{timestamp}".encode("utf-8")).hexdigest()


def make_proposal_message(
    record_id: str,
    device_id: str,
    payload_hash: str,
    is_anomaly: bool,
    anomaly_score: float,
    threshold: float,
    timestamp: str,
) -> str:
    return _canonical_json({
        "record_id": record_id,
        "device_id": device_id,
        "payload_hash": payload_hash,
        "is_anomaly": int(bool(is_anomaly)),
        "anomaly_score": round(float(anomaly_score), 6),
        "threshold": round(float(threshold), 6),
        "timestamp": timestamp,
    })


def make_merkle_root(device_id: str, payload_hash: str, anomaly_score: float) -> str:
    raw = _canonical_json({
        "device_id": device_id,
        "payload_hash": payload_hash,
        "anomaly_score": round(float(anomaly_score), 6),
    })
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def make_batch_digest(hashes: List[str]) -> str:
    """Compute deterministic SHA-256 digest over a list of anomaly payload hashes."""
    cleaned = [str(h).strip() for h in hashes if str(h).strip()]
    if not cleaned:
        return GENESIS_HASH
    if len(cleaned) == 1:
        return cleaned[0]
    return hashlib.sha256(_canonical_json({"batch_hashes": sorted(cleaned)}).encode("utf-8")).hexdigest()


def make_endorse_message(proposal_msg: str, index: int, prev_hash: str) -> str:
    return _canonical_json({"proposal": proposal_msg, "index": int(index), "prev_hash": prev_hash})


def compute_block_hash(
    index: int,
    prev_hash: str,
    merkle_root: str,
    payload_hash: str,
    timestamp: str,
    mfr_signature: str,
    mnt_signature: str = "",
) -> str:
    raw = _canonical_json({
        "index": int(index),
        "prev_hash": prev_hash,
        "merkle_root": merkle_root,
        "payload_hash": payload_hash,
        "timestamp": timestamp,
        "mfr_signature": mfr_signature,
        "mnt_signature": mnt_signature,
    })
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_chain(
    blocks_asc: List[Dict[str, Any]],
    pinned_mfr_pub: Optional[str] = None,
    pinned_mnt_pub: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify hash continuity, SHA-256 digests, and Ed25519 signatures from Block #0."""
    if not blocks_asc:
        msg = "No blocks found in ledger"
        return {
            "verified": False, "status": "EMPTY_LEDGER", "reason": msg, "checked_blocks": 0,
            "dual_signed_blocks": 0, "org1_only_blocks": 0, "legacy_unsigned_blocks": 0,
            "issues": [msg],
        }

    norm_pinned_mfr = (pinned_mfr_pub or "").strip().lower()
    norm_pinned_mnt = (pinned_mnt_pub or "").strip().lower()

    issues: List[str] = []
    dual_signed = org1_only = legacy_unsigned = 0
    if int(blocks_asc[0].get("index", -1)) != 0 or blocks_asc[0].get("hash") != GENESIS_HASH:
        issues.append("Genesis block (#0) missing or invalid genesis hash")

    for i in range(1, len(blocks_asc)):
        prev_blk, blk = blocks_asc[i - 1], blocks_asc[i]
        idx, prev_idx = int(blk.get("index", -1)), int(prev_blk.get("index", -1))
        if idx != prev_idx + 1:
            issues.append(f"Non-contiguous block index: expected {prev_idx + 1}, got {idx}")
        if blk.get("prev_hash") != prev_blk.get("hash"):
            issues.append(f"Block #{idx} prev_hash does not match Block #{prev_idx} hash")

        ts, device_id = str(blk.get("timestamp", "")), str(blk.get("device_id", ""))
        expected_record_id = make_record_id(device_id, ts)
        raw_record_id = blk.get("record_id")
        if raw_record_id and str(raw_record_id).strip().lower() != expected_record_id:
            issues.append(f"Block #{idx} record_id mismatch")
        record_id = str(raw_record_id).strip().lower() if raw_record_id else expected_record_id

        payload_hash, merkle_root = blk.get("payload_hash", ""), blk.get("merkle_root", "")
        batch_hashes = blk.get("batch_hashes")
        if isinstance(batch_hashes, list) and batch_hashes:
            if make_batch_digest(batch_hashes) != payload_hash:
                issues.append(f"Block #{idx} batch payload digest mismatch")

        mfr_sig = str(blk.get("mfr_signature", "") or "").strip()
        if not mfr_sig:
            # Verify digest and hash integrity if legacy block carries digest fields
            if payload_hash or merkle_root:
                expected_merkle = make_merkle_root(
                    device_id, payload_hash, float(blk.get("anomaly_score", 0.0) or 0.0)
                )
                if merkle_root != expected_merkle:
                    issues.append(f"Block #{idx} legacy payload digest (merkle_root) mismatch")
                expected_legacy_hash = compute_block_hash(
                    idx, blk.get("prev_hash", ""), merkle_root, payload_hash, ts, "", ""
                )
                if blk.get("hash") != expected_legacy_hash:
                    issues.append(f"Block #{idx} legacy SHA-256 block hash tampered or corrupted")
            elif not blk.get("hash"):
                issues.append(f"Block #{idx} missing block hash")
            legacy_unsigned += 1
            continue

        mfr_pub = str(blk.get("mfr_public_key", "") or "").strip().lower()
        if norm_pinned_mfr and mfr_pub != norm_pinned_mfr:
            issues.append(f"Block #{idx} ManufacturerMSP public key mismatch")

        expected_merkle = make_merkle_root(
            device_id, payload_hash, float(blk.get("anomaly_score", 0.0) or 0.0)
        )
        if merkle_root != expected_merkle:
            issues.append(f"Block #{idx} payload digest (merkle_root) mismatch")

        proposal_msg = make_proposal_message(
            record_id, device_id, payload_hash, bool(blk.get("is_anomaly", True)),
            float(blk.get("anomaly_score", 0.0) or 0.0), float(blk.get("threshold", 0.163046) or 0.163046), ts,
        )
        if not verify_signature(mfr_pub, proposal_msg, mfr_sig):
            issues.append(f"Block #{idx} failed ManufacturerMSP Ed25519 signature check")

        mnt_sig = str(blk.get("mnt_signature", "") or "").strip()
        mnt_pub = str(blk.get("mnt_public_key", "") or "").strip().lower()
        expected_hash = compute_block_hash(idx, blk.get("prev_hash", ""), merkle_root, payload_hash, ts, mfr_sig, mnt_sig)
        if blk.get("hash") != expected_hash:
            issues.append(f"Block #{idx} SHA-256 block hash tampered or corrupted")

        if blk.get("ledger_mode") == "consortium_2org" or mnt_sig:
            if norm_pinned_mnt and mnt_pub != norm_pinned_mnt:
                issues.append(f"Block #{idx} MaintenanceMSP public key mismatch")
            if not verify_signature(mnt_pub, make_endorse_message(proposal_msg, idx, blk.get("prev_hash", "")), mnt_sig):
                issues.append(f"Block #{idx} failed MaintenanceMSP Ed25519 signature check")
            dual_signed += 1
        else:
            org1_only += 1

    if issues:
        status, verified, reason = "TAMPERED", False, issues[0]
    elif legacy_unsigned > 0 and dual_signed == 0 and org1_only == 0:
        reason = "Ledger contains unsigned legacy blocks without ManufacturerMSP Ed25519 signatures"
        status, verified = "LEGACY_UNSIGNED", False
        issues.append(reason)
    elif legacy_unsigned > 0:
        reason = f"Ledger mixes {legacy_unsigned} unsigned legacy block(s) with signed blocks; clean reset required"
        status, verified = "PARTIALLY_UNSIGNED", False
        issues.append(reason)
    elif org1_only > 0 and dual_signed == 0:
        reason = "All non-genesis blocks verified with ManufacturerMSP Ed25519 signatures (Org 2 absent)"
        status, verified = "ORG1_ONLY", True
    elif org1_only > 0 and dual_signed > 0:
        reason = "All non-genesis blocks signed by ManufacturerMSP, but some lack MaintenanceMSP endorsement"
        status, verified = "PARTIAL_ENDORSEMENT", True
    elif dual_signed == 0:
        reason = "Genesis block verified (no telemetry anomaly blocks committed yet)"
        status, verified = "VERIFIED", True
    else:
        reason = "All blocks verified with SHA-256 digests and dual-org Ed25519 signatures"
        status, verified = "VERIFIED", True

    return {
        "verified": verified, "status": status, "reason": reason, "checked_blocks": len(blocks_asc),
        "dual_signed_blocks": dual_signed, "org1_only_blocks": org1_only,
        "legacy_unsigned_blocks": legacy_unsigned, "issues": issues[:20],
    }
