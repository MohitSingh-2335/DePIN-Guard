import json
import math
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
import database as db_mod
from database import get_canonical_stats

try:
    from ai_engine import normalize_advisory_fields
except ImportError:
    from backend.ai_engine import normalize_advisory_fields

try:
    from routes.auth import limiter, require_admin_jwt, require_user_jwt
except ImportError:
    from backend.routes.auth import limiter, require_admin_jwt, require_user_jwt

router = APIRouter()


class FraudAlert(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    device_id: str = Field(..., pattern=r"^Device-(?:0[0-2][0-9]|03[0-2])$")
    alert_type: Literal[
        "anomaly_excursion",
        "sensor_tampering",
        "intrusion_attempt",
        "frequency_anomaly",
        "spoofing_attempt",
        "maintenance_fault",
        "other",
    ]
    severity: Literal["low", "medium", "high", "critical"]
    message: str = Field(..., min_length=3, max_length=500)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    anomaly_data: Optional[Dict[str, Any]] = None

    @field_validator("message")
    @classmethod
    def _strip_message(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("message must contain at least 3 non-whitespace characters")
        return cleaned

    @field_validator("anomaly_data")
    @classmethod
    def _validate_anomaly_data(cls, value: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if value is None:
            return None
        if len(value) > 20:
            raise ValueError("anomaly_data cannot exceed 20 keys")
        raw = json.dumps(value, allow_nan=False)
        if len(raw.encode("utf-8")) > 4096:
            raise ValueError("anomaly_data payload exceeds 4096 bytes")
        return value


class ResolveAlertRequest(BaseModel):
    resolved: Optional[bool] = None
    resolution_note: Optional[str] = Field(default=None, max_length=500)


def _optional_float(val) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _compute_alert_confidence(doc: dict) -> float:
    conf = doc.get("confidence")
    if conf is None and isinstance(doc.get("anomaly_data"), dict):
        conf = doc["anomaly_data"].get("confidence")
    if conf is not None:
        try:
            c = float(conf)
            if 0.0 < c <= 1.0:
                c = round(c * 100.0, 1)
            if c not in (0.0, 95.0, 96.5, 92.0, 80.0):
                return round(min(99.4, max(55.0, c)), 1)
        except (ValueError, TypeError):
            pass

    anom_data = doc.get("anomaly_data") if isinstance(doc.get("anomaly_data"), dict) else {}
    raw_loss = doc["ai_loss"] if "ai_loss" in doc else anom_data.get("ai_loss")
    loss = _optional_float(raw_loss)
    if loss is None:
        loss = 0.0
    raw_thresh = doc["ai_threshold"] if "ai_threshold" in doc else anom_data.get("ai_threshold", 0.163046)
    thresh = _optional_float(raw_thresh)
    if thresh is None or thresh <= 0:
        thresh = 0.163046
    ratio = loss / max(thresh, 1e-6)
    raw_conf = 54.0 + 45.4 * (1.0 - math.exp(-0.75 * max(0.05, ratio - 1.0)))
    return round(min(99.4, max(55.0, raw_conf)), 1)


@router.post("/report-fraud", status_code=status.HTTP_201_CREATED)
@limiter.limit("20/minute")
async def report_fraud(request: Request, alert: FraudAlert, identity: dict = Depends(require_user_jwt)):
    mongo_db = db_mod.db
    if mongo_db is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database not connected")
    try:
        alert_dict = alert.model_dump() if hasattr(alert, "model_dump") else alert.dict()
        conf_val = _compute_alert_confidence(alert_dict)
        now_iso = datetime.now(timezone.utc).isoformat()
        doc = {
            "device_id": alert.device_id,
            "alert_type": alert.alert_type,
            "severity": alert.severity,
            "message": alert.message,
            "confidence": conf_val,
            "resolved": False,
            "source": "user_report",
            "reported_by": identity["user"],
            "anomaly_data": alert.anomaly_data or {},
            "timestamp": now_iso,
        }
        res = await mongo_db["fraud_alerts"].insert_one(doc)
        return {"status": "saved", "id": str(res.inserted_id), "reported_by": identity["user"]}
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[ReportFraud] Error ({type(exc).__name__})")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to save manual report")


@router.get("/fraud-alerts")
async def get_all_fraud_alerts(device_id: Optional[str] = None, limit: int = 100):
    """
    Returns recent sensor-anomaly records plus canonical counters for the same
    sensor_data anomaly population. Manual user reports are excluded from totals.
    """
    mongo_db = db_mod.db
    c_stats = await get_canonical_stats()
    base_stats = {
        "total_alerts": c_stats["anomalies"],
        "critical_alerts": c_stats["critical_anomalies"],
        "pending_alerts": c_stats["pending_alerts"],
        "resolved_alerts": c_stats["resolved_alerts"],
        "manual_reports_total": c_stats.get("manual_reports_total", 0),
        "manual_reports_resolved": c_stats.get("manual_reports_resolved", 0),
        "total_blocks": c_stats["total_blocks"],
    }
    if mongo_db is None:
        return {
            "alerts": [],
            "count": 0,
            "population": "sensor_data_anomalies",
            "returned_limit": max(1, min(limit, 200)),
            "is_recent_subset": False,
            "stats": base_stats,
            "source": "none",
        }

    try:
        # Query canonical anomaly records from sensor_data (single source of truth)
        s_query = {"$or": [{"is_anomaly": True}, {"status": "critical"}]}
        if device_id:
            s_query = {"$and": [{"device_id": device_id}, s_query]}

        capped_limit = max(1, min(limit, 200))
        sensor_anoms = await mongo_db["sensor_data"].find(s_query).sort("timestamp", -1).limit(capped_limit).to_list(length=capped_limit)

        allowed_severities = {"low", "medium", "high", "critical"}
        formatted_alerts = []
        for idx, sdoc in enumerate(sensor_anoms):
            sid = str(sdoc.get("_id", f"anom-{idx}"))
            ts = sdoc.get("timestamp", "")
            ts_iso = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
            conf_val = _compute_alert_confidence(sdoc)
            raw_loss = sdoc["ai_loss"] if "ai_loss" in sdoc else sdoc.get("loss")
            loss_val = _optional_float(raw_loss)
            raw_thresh = sdoc["ai_threshold"] if "ai_threshold" in sdoc else sdoc.get("threshold", 0.163046)
            thresh_val = _optional_float(raw_thresh)
            if thresh_val is None or thresh_val <= 0:
                thresh_val = 0.163046
            is_res = bool(sdoc.get("resolved", False))
            raw_sev = str(sdoc.get("severity") or "medium").strip().lower()
            sev = raw_sev if raw_sev in allowed_severities else "medium"

            _, safe_desc, safe_rec = normalize_advisory_fields(True, loss=loss_val, threshold=thresh_val)
            formatted_alerts.append({
                "id": sid,
                "type": "anomaly_excursion",
                "asset_id": sdoc.get("device_id", "Unknown"),
                "machine_name": sdoc.get("machine_name") or sdoc.get("device_id", "Unknown"),
                "confidence": conf_val,
                "loss": round(loss_val, 6) if loss_val is not None else None,
                "threshold": round(thresh_val, 6),
                "timestamp": ts_iso,
                "severity": sev,
                "resolved": is_res,
                "message": safe_desc,
                "recommendation": safe_rec,
            })

        return {
            "alerts": formatted_alerts,
            "count": len(formatted_alerts),
            "population": "sensor_data_anomalies",
            "returned_limit": capped_limit,
            "is_recent_subset": c_stats["anomalies"] > len(formatted_alerts) or bool(device_id),
            "stats": base_stats,
            "source": "mongodb",
        }
    except Exception as exc:
        print(f"[FraudAlerts] Query error ({type(exc).__name__})")
        return {
            "alerts": [],
            "count": 0,
            "population": "sensor_data_anomalies",
            "returned_limit": max(1, min(limit, 200)),
            "is_recent_subset": False,
            "stats": base_stats,
            "error": "Unable to retrieve alerts",
        }


@router.post("/fraud-alerts/{alert_id}/resolve")
async def resolve_fraud_alert(
    alert_id: str,
    body: Optional[ResolveAlertRequest] = None,
    identity: dict = Depends(require_admin_jwt),
):
    mongo_db = db_mod.db
    if mongo_db is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database not connected")
    try:
        from bson import ObjectId
        oid = ObjectId(alert_id) if ObjectId.is_valid(alert_id) else None
        id_query = {"_id": oid} if oid is not None else {"_id": alert_id}
        fraud_query = {"$or": [id_query, {"sensor_doc_id": alert_id}, {"id": alert_id}]}

        existing_sensor = await mongo_db["sensor_data"].find_one(id_query)
        existing_fraud = await mongo_db["fraud_alerts"].find_one(fraud_query)
        if existing_sensor is None and existing_fraud is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")

        current_doc = existing_sensor if existing_sensor is not None else existing_fraud
        current_resolved = bool(current_doc.get("resolved", False))
        if body is not None and body.resolved is not None:
            if bool(body.resolved) == current_resolved:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Alert is already {'resolved' if current_resolved else 'unresolved'}",
                )
            new_resolved = bool(body.resolved)
        else:
            new_resolved = not current_resolved

        now_iso = datetime.now(timezone.utc).isoformat()
        update_fields: Dict[str, Any] = {
            "resolved": new_resolved,
            "resolved_by": identity["user"] if new_resolved else None,
            "resolved_at": now_iso if new_resolved else None,
            "updated_by": identity["user"],
            "updated_at": now_iso,
        }
        if body is not None and body.resolution_note is not None and body.resolution_note.strip():
            update_fields["resolution_note"] = body.resolution_note.strip()

        if existing_sensor is not None:
            await mongo_db["sensor_data"].update_one(id_query, {"$set": update_fields})
        await mongo_db["fraud_alerts"].update_many(fraud_query, {"$set": update_fields})

        c_stats = await get_canonical_stats()
        return {
            "status": "success",
            "resolved": new_resolved,
            "alert_id": alert_id,
            "resolved_by": update_fields["resolved_by"],
            "resolved_at": update_fields["resolved_at"],
            "resolution_note": update_fields.get("resolution_note"),
            "stats": {
                "total_alerts": c_stats["anomalies"],
                "critical_alerts": c_stats["critical_anomalies"],
                "pending_alerts": c_stats["pending_alerts"],
                "resolved_alerts": c_stats["resolved_alerts"],
                "total_blocks": c_stats["total_blocks"],
            },
        }
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[ResolveAlert] Error ({type(exc).__name__})")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update alert resolution")
