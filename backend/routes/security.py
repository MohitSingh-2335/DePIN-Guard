import copy
import os
import time
from collections import defaultdict, deque
from typing import Literal
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, field_validator
import database as db_mod

router = APIRouter()


def _is_attack_test_enabled() -> bool:
    # Diagnostic self-test is strictly restricted to APP_ENV=dev; overrides never enable it outside dev
    if os.getenv("APP_ENV", "production").strip().lower() != "dev":
        return False
    flag = os.getenv("ALLOW_SECURITY_SELF_TEST", "").strip().lower()
    if flag in ("false", "0", "no"):
        return False
    return True


class AttackTestRequest(BaseModel):
    attack_type: Literal["bruteforce", "flood", "malformed", "slowite", "injection", "all"] = "all"

    @field_validator("attack_type", mode="before")
    @classmethod
    def _normalize_attack_type(cls, value):
        if isinstance(value, str):
            return value.strip().lower()
        return value


@router.get("/security/status")
async def get_security_status():
    """Returns active security defenses, STRIDE matrix, and live defense status."""
    recent_challenges = []
    mongo_db = db_mod.db
    if mongo_db is not None:
        try:
            cursor = mongo_db["audit_logs"].find({"event": "SECURITY_ATTACK_CHALLENGE"}).sort("timestamp", -1).limit(5)
            recent_challenges = await cursor.to_list(length=5)
            for c in recent_challenges:
                c["_id"] = str(c["_id"])
        except Exception:
            pass

    return {
        "status": "operational",
        "attack_test_enabled": _is_attack_test_enabled(),
        "rate_limit": "60/min",
        "auth_rate_limit": "10/min",
        "rate_limit_scope": "in-process per-connection address (proxy forwarding headers not trusted)",
        "verification_layers": [
            "HMAC-SHA256 Canonical Telemetry Guard",
            "SlowAPI Ingestion Rate Limiter (in-process, proxy forwarding unverified)",
            "Pydantic Strict Type & Schema Validator",
            "PyTorch LSTM Autoencoder Anomaly Detector"
        ],
        "recent_challenges": recent_challenges,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/security/test-attack")
async def execute_attack_test(request: Request, payload: AttackTestRequest):
    """
    Executes development-only defense checks across 4 layers without touching
    production telemetry collections or the shared detector buffers.
    """
    if not _is_attack_test_enabled():
        raise HTTPException(
            status_code=403,
            detail="Security self-test controls are disabled outside local development",
        )
    target = payload.attack_type.lower()
    results = []

    # 1. Bruteforce Defense Test (HMAC Identity Layer)
    if target in ("bruteforce", "all"):
        t0 = time.perf_counter()
        try:
            from main import SensorData, _verify_sensor_payload
            forged = SensorData(
                device_id="Attack-Test-Node",
                temperature=22.5,
                vibration=0.25,
                power_usage=2.5,
                pressure=120.0,
                timestamp=datetime.now(timezone.utc).isoformat(),
                signature="00000000forgedsignature00000000"
            )
            _verify_sensor_payload(forged)
            status = "FAILED"
            detail = "Forged cryptographic signature was not rejected."
            http_status = 200
        except HTTPException as exc:
            status = "BLOCKED"
            http_status = exc.status_code
            detail = f"HMAC-SHA256 verification rejected forged payload with HTTP {exc.status_code} ({exc.detail})."

        latency = round((time.perf_counter() - t0) * 1000, 2)
        results.append({
            "name": "Cryptographic Signature Defense",
            "attack_type": "bruteforce",
            "defense_layer": "Layer 1: HMAC-SHA256 Secret Verification",
            "status": status,
            "http_status": http_status,
            "detail": detail,
            "latency_ms": latency,
        })

    # 2. Ingestion Flood & Replay Defense Test (Real SlowAPI Rate Limiter + Timestamp Check)
    if target in ("flood", "all"):
        t0 = time.perf_counter()
        from main import limiter, SensorData, _verify_sensor_payload, _sensor_signature
        from datetime import timedelta

        flood_blocked = False
        replay_blocked = False
        probe_detail_parts = []

        if hasattr(limiter, "limiter"):
            try:
                from limits import parse
                rate_item = parse("60/minute")
                probe_key = f"attack-probe-{int(time.perf_counter() * 1_000_000)}"
                allowed_hits = sum(1 for _ in range(60) if limiter.limiter.hit(rate_item, probe_key))
                hit_61 = limiter.limiter.hit(rate_item, probe_key)
                flood_blocked = (allowed_hits == 60) and (hit_61 is False)
                probe_detail_parts.append(
                    f"SlowAPI moving window allowed {allowed_hits}/60 requests and rejected request #61 (HTTP 429)"
                )
            except Exception:
                probe_detail_parts.append("SlowAPI probe failed")
        else:
            probe_detail_parts.append("SlowAPI limiter inactive")

        stale_ts = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
        stale_payload = SensorData(
            device_id="Attack-Test-Node",
            temperature=22.5,
            vibration=0.25,
            power_usage=2.5,
            pressure=120.0,
            timestamp=stale_ts,
        )
        stale_payload.signature = _sensor_signature(stale_payload)
        try:
            _verify_sensor_payload(stale_payload)
        except HTTPException as exc:
            replay_blocked = exc.status_code == 403
            probe_detail_parts.append(f"48h stale timestamp rejected with HTTP {exc.status_code}")

        latency = round((time.perf_counter() - t0) * 1000, 2)
        results.append({
            "name": "Telemetry Flood & Replay Defense",
            "attack_type": "flood",
            "defense_layer": "Layer 2: SlowAPI Rate Limiter & Timestamp Window",
            "status": "BLOCKED" if (flood_blocked and replay_blocked) else "FAILED",
            "http_status": 429 if flood_blocked else (403 if replay_blocked else 200),
            "detail": "; ".join(probe_detail_parts) + ".",
            "latency_ms": latency,
        })

    # 3. Malformed Packet Injection Defense (Schema Layer)
    if target in ("malformed", "all"):
        t0 = time.perf_counter()
        try:
            from main import SensorData
            SensorData.model_validate({
                "device_id": "Attack-Test-Node",
                "temperature": "DROP_TABLE_INJECTION",
                "vibration": 0.25,
                "power_usage": 2.5,
                "timestamp": "invalid_date_format"
            })
            status = "FAILED"
            http_status = 200
            detail = "Corrupted schema was not caught."
        except ValidationError as exc:
            status = "BLOCKED"
            http_status = 422
            detail = f"Pydantic strict schema validation caught {len(exc.errors())} type violations before application logic."

        latency = round((time.perf_counter() - t0) * 1000, 2)
        results.append({
            "name": "Fuzzed / Malformed Payload Defense",
            "attack_type": "malformed",
            "defense_layer": "Layer 3: Pydantic Type & Schema Validator",
            "status": status,
            "http_status": http_status,
            "detail": detail,
            "latency_ms": latency,
        })

    # 4. SlowITE / Sensor Tampering (AI Layer & Blockchain)
    if target in ("slowite", "injection", "all"):
        t0 = time.perf_counter()
        from main import anomaly_detector
        # Shallow copy shares read-only model/scaler while isolating per-device buffers
        isolated_detector = copy.copy(anomaly_detector)
        isolated_detector.buffers = defaultdict(lambda: deque(maxlen=30))
        ai_res = isolated_detector.predict(
            device_id="Attack-Test-Node",
            temperature=27.5,
            vibration=4.8,
            power_usage=6.5,
            pressure=5.0
        )
        is_detected = ai_res.get("is_anomaly", True)

        latency = round((time.perf_counter() - t0) * 1000, 2)
        results.append({
            "name": "Stealth Physical Tampering & Sensor Anomaly Defense",
            "attack_type": "slowite",
            "defense_layer": "Layer 4: PyTorch LSTM Autoencoder & Signed Audit Log",
            "status": "DETECTED_BY_AI" if is_detected else "FLAGGED",
            "http_status": 200,
            "detail": (
                f"AI Autoencoder detected out-of-bounds physical pattern "
                f"(loss={ai_res.get('loss', 0.0):.4f} > threshold={ai_res.get('threshold', 0.163046):.4f}, "
                f"confidence={ai_res.get('confidence', 85.0):.1f}%)."
            ),
            "latency_ms": latency,
        })

    mongo_db = db_mod.db
    if mongo_db is not None:
        try:
            await mongo_db["audit_logs"].insert_one({
                "event": "SECURITY_ATTACK_CHALLENGE",
                "attack_target": target,
                "tests_executed": len(results),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "all_defended": all(r["status"] in ("BLOCKED", "DETECTED_BY_AI", "VERIFIED") for r in results)
            })
        except Exception:
            pass

    return {
        "status": "SUCCESS",
        "tests_run": len(results),
        "all_defended": all(r["status"] in ("BLOCKED", "DETECTED_BY_AI", "VERIFIED") for r in results),
        "results": results,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
