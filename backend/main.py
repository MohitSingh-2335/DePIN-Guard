import time as _time
import os
import sys
import threading
from collections import OrderedDict
from weakref import WeakKeyDictionary

# Limit mathematical library threads to prevent memory spikes on free-tier containers (Render 512MB)
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["TORCH_NUM_THREADS"] = "1"

import asyncio
import hashlib
import hmac
import json
import logging
import math
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, Optional

_backend_dir = os.path.dirname(os.path.abspath(__file__))
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from fastapi import FastAPI, HTTPException, Query, Security, status, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from dotenv import load_dotenv

import jwt
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from database import (
    connect_to_mongo, close_mongo_connection, SensorDataModel, FraudAlertModel,
    save_sensor_data, save_fraud_alert, get_canonical_stats,
    get_database_size, get_collection_stats, export_all_data,
    record_request_health, get_measured_uptime, is_mongo_connected, get_last_db_error,
)
from routes.stream import (
    broadcast_data,
    is_viewer_active,
    mark_viewer_activity,
    register_feeder_wakeup,
    router as stream_router,
)
from routes.fraud import router as fraud_router
from routes.security import router as security_router
from routes.auth import (
    is_demo_bearer_token,
    limiter,
    require_admin_jwt,
    require_user_jwt,
    router as auth_router,
    validate_active_access_token,
)
from ledger import (
    GENESIS_HASH,
    compute_block_hash,
    get_org1_identity,
    make_batch_digest,
    make_genesis_block,
    make_merkle_root,
    make_proposal_message,
    make_record_id,
    sign_message,
    verify_chain,
)

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
load_dotenv(os.path.join(ROOT_DIR, ".env"))

API_KEY = os.getenv("DEPIN_API_KEY")
SECRET_KEY = os.getenv("JWT_SECRET_KEY")
SENSOR_PAYLOAD_MAX_AGE_SECONDS = int(os.getenv("SENSOR_PAYLOAD_MAX_AGE_SECONDS", "300"))
ALLOWED_DEVICE_IDS = frozenset(f"Device-{i:03d}" for i in range(33))
_REPLAY_CACHE_MAX = max(100, int(os.getenv("TELEMETRY_REPLAY_CACHE_SIZE", "10000")))

try:
    from iot.data_ingestor import MACHINE_NAMES as CANONICAL_MACHINE_NAMES
except ImportError:
    CANONICAL_MACHINE_NAMES = {dev: dev for dev in ALLOWED_DEVICE_IDS}


def _is_reset_enabled() -> bool:
    return os.getenv("ALLOW_PRODUCTION_RESET", "false").strip().lower() in ("true", "1", "yes")


def _is_dev() -> bool:
    return os.getenv("APP_ENV", "production").strip().lower() == "dev"


# Process-local bounded TTL deduplication cache for (device_id, timestamp, signature).
# Assumes a single active ingestion writer (single Uvicorn worker); does not deduplicate across restarts or multiple workers.
_replay_cache: "OrderedDict[tuple, float]" = OrderedDict()
_replay_cache_lock = threading.Lock()
_anchor_locks: "WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = WeakKeyDictionary()


def _get_anchor_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _anchor_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _anchor_locks[loop] = lock
    return lock

APP_ENV = os.getenv("APP_ENV", "production").strip().lower()
IS_DEV = APP_ENV == "dev"

if not SECRET_KEY:
    raise RuntimeError("JWT_SECRET_KEY is required in .env before starting")
if not API_KEY:
    raise RuntimeError("DEPIN_API_KEY is required in root .env before starting")
if os.getenv("FABRIC_GATEWAY_URL", "").strip() and not os.getenv("MAINTENANCE_PUBLIC_KEY", "").strip() and not IS_DEV:
    raise RuntimeError("MAINTENANCE_PUBLIC_KEY is required when FABRIC_GATEWAY_URL is set outside APP_ENV=dev")

ORG1_PRIV_KEY, ORG1_PUB_HEX, ORG1_KEY_MODE = get_org1_identity(SECRET_KEY, allow_dev_key=IS_DEV)
if ORG1_KEY_MODE != "env_key":
    print("Notice: Using derived dev ManufacturerMSP Ed25519 key (APP_ENV=dev).")

# Initialize in-memory AI engine
from ai_engine import (
    ANOMALY_RECOMMENDATION_TEXT,
    ANOMALY_STATUS_TEXT,
    AnomalyDetector,
    NORMAL_RECOMMENDATION_TEXT,
    NORMAL_STATUS_TEXT,
    normalize_advisory_fields,
)
anomaly_detector = AnomalyDetector()
_ANOMALY_THRESHOLD = anomaly_detector.threshold

METRICS_PATH = os.path.join(ROOT_DIR, "ai-service", "metrics.json")


def load_ai_metrics() -> dict:
    if os.path.exists(METRICS_PATH):
        try:
            with open(METRICS_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "accuracy": 78.72,
        "lstm_accuracy": 78.72,
        "precision": 51.16,
        "recall": 17.96,
        "f1_score": 26.59,
        "threshold": _ANOMALY_THRESHOLD,
    }


_default_metrics = load_ai_metrics()

# ---------------------------------------------------------------------------
# In-memory fallback state (kept 100% synchronized with MongoDB)
# ---------------------------------------------------------------------------
system_state = {
    "dashboard": {
        "active_devices": 33,
        "total_scans": 0,
        "anomalies": 0,
        "normal_scans": 0,
        "uptime": 100.0,
    },
    "blockchain": {
        "total_blocks": 1,
        "transactions": 1,
        "recent_blocks": [],
        "all_blocks": [make_genesis_block("2026-01-01T00:00:00+00:00")],
        "pending_hashes": [],
    },
    "ai": {
        "total_analyses": 0,
        "anomalies_found": 0,
        "accuracy": _default_metrics.get("lstm_accuracy", 78.72),
        "active_models_count": 1,
        "available_models": [
            "PyTorch 6-Channel Temporal LSTM Autoencoder"
        ],
        "lstm_accuracy": _default_metrics.get("lstm_accuracy", 78.72),
        "lstm_precision": _default_metrics.get("precision", 51.16),
        "lstm_recall": _default_metrics.get("recall", 17.96),
        "lstm_f1": _default_metrics.get("f1_score", 26.59),
        "recent_results": [],
    },
    "latest_by_device": {},
    "history": [],
}


def _optional_float(val) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _compute_dynamic_confidence(doc: dict, is_anom: bool = True) -> float:
    conf_val = doc.get("confidence")
    if conf_val is not None:
        try:
            c = float(conf_val)
            if 0.0 < c <= 1.0:
                c = round(c * 100.0, 1)
            if c not in (0.0, 95.0, 96.5, 92.0, 80.0):
                return round(min(99.4, max(55.0, c)), 1)
        except (ValueError, TypeError):
            pass

    raw_loss = doc["ai_loss"] if "ai_loss" in doc else doc.get("loss")
    loss_v = _optional_float(raw_loss)
    if loss_v is None:
        loss_v = 0.0
    raw_thresh = doc["ai_threshold"] if "ai_threshold" in doc else doc.get("threshold", _ANOMALY_THRESHOLD)
    thresh_v = _optional_float(raw_thresh)
    if thresh_v is None or thresh_v <= 0:
        thresh_v = _ANOMALY_THRESHOLD
    ratio_v = loss_v / max(thresh_v, 1e-6)
    if is_anom:
        raw_conf = 54.0 + 45.4 * (1.0 - math.exp(-0.75 * max(0.05, ratio_v - 1.0)))
        return round(min(99.4, max(55.0, raw_conf)), 1)
    raw_conf = 99.0 - 35.0 * min(1.0, ratio_v)
    return round(min(99.2, max(62.0, raw_conf)), 1)


async def _hydrate_system_state():
    """Hydrate system state from MongoDB and ensure Genesis block exists."""
    import database as db_mod
    mongo_db = db_mod.db
    mongodb_client = db_mod.mongodb_client

    try:
        if mongo_db is not None and mongodb_client is not None:
            # 1. Ensure genesis block exists in blockchain_blocks
            block_count = await mongo_db["blockchain_blocks"].count_documents({})
            if block_count == 0:
                await mongo_db["blockchain_blocks"].insert_one(make_genesis_block())

            # 3. Hydrate canonical stats
            c_stats = await get_canonical_stats(system_state)
            ai_metrics = load_ai_metrics()

            system_state["dashboard"]["active_devices"] = 33
            system_state["dashboard"]["total_scans"] = c_stats["total_scans"]
            system_state["dashboard"]["anomalies"] = c_stats["anomalies"]
            system_state["dashboard"]["normal_scans"] = c_stats["normal_scans"]
            system_state["dashboard"]["uptime"] = c_stats["uptime"]

            system_state["ai"]["total_analyses"] = c_stats["total_scans"]
            system_state["ai"]["anomalies_found"] = c_stats["anomalies"]
            system_state["ai"]["accuracy"] = ai_metrics.get("lstm_accuracy", 78.72)
            system_state["ai"]["lstm_accuracy"] = ai_metrics.get("lstm_accuracy", 78.72)
            system_state["ai"]["lstm_precision"] = ai_metrics.get("precision", 51.16)
            system_state["ai"]["lstm_recall"] = ai_metrics.get("recall", 17.96)
            system_state["ai"]["lstm_f1"] = ai_metrics.get("f1_score", 26.59)

            system_state["blockchain"]["total_blocks"] = c_stats["total_blocks"]
            system_state["blockchain"]["transactions"] = c_stats["transactions"]
            recent_blocks = await mongo_db["blockchain_blocks"].find({}, {"_id": 0}).sort("index", -1).limit(20).to_list(20)
            system_state["blockchain"]["recent_blocks"] = recent_blocks

            # 4. Hydrate latest telemetry per device directly from MongoDB
            pipeline = [
                {"$sort": {"timestamp": -1}},
                {"$group": {"_id": "$device_id", "doc": {"$first": "$$ROOT"}}},
            ]
            latest_docs = await mongo_db["sensor_data"].aggregate(pipeline).to_list(length=50)
            for item in latest_docs:
                doc = item.get("doc", {})
                dev_id = doc.get("device_id")
                if not dev_id or not str(dev_id).startswith("Device-"):
                    continue
                is_anom = bool(doc.get("is_anomaly") or doc.get("status") == "critical")
                ts_val = doc.get("timestamp", "")
                ts_iso = ts_val.isoformat() if hasattr(ts_val, "isoformat") else str(ts_val)
                safe_status, _, safe_rec = normalize_advisory_fields(
                    is_anom,
                    loss=_optional_float(doc.get("ai_loss")),
                    threshold=_optional_float(doc.get("ai_threshold")) or _ANOMALY_THRESHOLD,
                )
                system_state["latest_by_device"][dev_id] = {
                    "id": str(doc.get("_id", dev_id)),
                    "device": dev_id,
                    "machine_name": doc.get("machine_name") or dev_id,
                    "temp": _optional_float(doc.get("temperature")),
                    "vib": _optional_float(doc.get("vibration")),
                    "pwr": _optional_float(doc.get("power_usage")),
                    "pressure": _optional_float(doc.get("pressure")),
                    "current_avg": _optional_float(doc.get("current_avg")),
                    "voltage_avg": _optional_float(doc.get("voltage_avg")),
                    "status": "critical" if is_anom else "normal",
                    "status_short": safe_status,
                    "recommendations": [safe_rec],
                    "loss": float(doc.get("ai_loss", 0.0)),
                    "threshold": float(doc.get("ai_threshold", _ANOMALY_THRESHOLD)),
                    "confidence": _compute_dynamic_confidence(doc, is_anom),
                    "severity": doc.get("severity", "critical" if is_anom else "low"),
                    "timestamp": ts_iso,
                    "data_origin": "persisted",
                }

            print(
                f"[SystemState] Hydrated from MongoDB: {c_stats['total_scans']} scans, "
                f"{c_stats['anomalies']} anomalies, {len(system_state['latest_by_device'])} devices, "
                f"{c_stats['total_blocks']} blocks"
            )
        else:
            print("[SystemState] MongoDB not connected; using local in-memory state.")
    except Exception as e:
        print(f"[SystemState] Hydration notice: {e}")


async def _setup_system_state():
    """Hydrate from MongoDB and ensure all 33 factory machines have initial real CSV telemetry."""
    await _hydrate_system_state()
    if len(system_state["latest_by_device"]) < 33:
        try:
            from iot.data_ingestor import load_industrial_datasets, MACHINE_NAMES
            records = load_industrial_datasets(start_ts_offset=275, max_timestamps=60)
            for dev_idx in range(33):
                dev_id = f"Device-{dev_idx:03d}"
                if dev_id in system_state["latest_by_device"]:
                    continue
                rec = records[dev_idx % len(records)]
                ai_res = anomaly_detector.predict(
                    device_id=dev_id,
                    temperature=rec["temperature"],
                    vibration=rec["vibration"],
                    power_usage=rec["power_usage"],
                    pressure=rec["pressure"],
                    current_avg=rec.get("current_avg", 0.12),
                    voltage_avg=rec.get("voltage_avg", 217.5),
                )
                is_anom = bool(ai_res.get("is_anomaly", False))
                system_state["latest_by_device"][dev_id] = {
                    "id": dev_id,
                    "device": dev_id,
                    "machine_name": MACHINE_NAMES.get(dev_id, f"Factory Machine #{dev_idx + 1}"),
                    "temp": float(rec["temperature"]),
                    "vib": float(rec["vibration"]),
                    "pwr": float(rec["power_usage"]),
                    "pressure": float(rec["pressure"]),
                    "current_avg": float(rec.get("current_avg", 0.12)),
                    "voltage_avg": float(rec.get("voltage_avg", 217.5)),
                    "status": "critical" if is_anom else "normal",
                    "status_short": ai_res.get("description", NORMAL_STATUS_TEXT),
                    "recommendations": [ai_res.get("recommendation", NORMAL_RECOMMENDATION_TEXT)],
                    "loss": float(ai_res.get("loss", 0.05)),
                    "threshold": float(ai_res.get("threshold", _ANOMALY_THRESHOLD)),
                    "confidence": float(ai_res.get("confidence", 85.0)),
                    "severity": ai_res.get("severity", "low"),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "data_origin": "seeded_preview",
                }
        except Exception as exc:
            print(f"[SystemState] Fleet seed notice: {exc}")


# ---------------------------------------------------------------------------
# Consortium Ledger Integration (Org 1 ManufacturerMSP + Org 2 MaintenanceMSP)
# ---------------------------------------------------------------------------
try:
    from org2_peer_client import fabric_client
    BLOCKCHAIN_ACTIVE = True
    print(f"Consortium Ledger active | Org1 ManufacturerMSP pub={ORG1_PUB_HEX[:16]}... ({ORG1_KEY_MODE})")
except ImportError as e:
    fabric_client = None
    BLOCKCHAIN_ACTIVE = False
    print(f"Blockchain mode: Org1 SHA-256 Hash-Chain Ledger ({e})")

_org2_probe_task: Optional[asyncio.Task] = None
_org2_probe_last_attempt: float = 0.0
ORG2_PROBE_COOLDOWN_SECONDS = float(os.getenv("FABRIC_PROBE_COOLDOWN_SECONDS", "30.0"))


async def _run_org2_initial_probe() -> None:
    try:
        # Always keep force_refresh=False so Org 2 serves /health without waking Neon DB.
        await asyncio.to_thread(fabric_client.network_status, False)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        print(f"[ConsortiumClient] Background probe notice ({type(exc).__name__})")


def _schedule_org2_probe_if_needed() -> None:
    global _org2_probe_task, _org2_probe_last_attempt
    if not (BLOCKCHAIN_ACTIVE and fabric_client is not None and fabric_client.is_configured()):
        return
    if fabric_client.has_cached_status():
        return
    if _org2_probe_task is not None and not _org2_probe_task.done():
        return
    now = _time.monotonic()
    if _org2_probe_last_attempt > 0.0 and (now - _org2_probe_last_attempt) < ORG2_PROBE_COOLDOWN_SECONDS:
        return
    _org2_probe_last_attempt = now
    _org2_probe_task = asyncio.create_task(_run_org2_initial_probe())


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _org2_probe_task, _org2_probe_last_attempt
    await connect_to_mongo()
    print("MongoDB connection check complete.")
    await _setup_system_state()

    feeder_task = asyncio.create_task(autonomous_feeder_loop())
    _schedule_org2_probe_if_needed()

    yield

    feeder_task.cancel()
    try:
        await feeder_task
    except asyncio.CancelledError:
        pass

    if _org2_probe_task is not None and not _org2_probe_task.done():
        _org2_probe_task.cancel()
        try:
            await _org2_probe_task
        except asyncio.CancelledError:
            pass
    _org2_probe_task = None
    _org2_probe_last_attempt = 0.0

    await close_mongo_connection()
    print("[Backend] Stopped cleanly")


# ---------------------------------------------------------------------------
# App & rate limiting
# ---------------------------------------------------------------------------
app = FastAPI(title="DePIN-Guard API", version="1.0.0", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


def _sanitize_validation_errors(obj):
    if isinstance(obj, float) and not math.isfinite(obj):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _sanitize_validation_errors(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_validation_errors(v) for v in obj]
    if isinstance(obj, BaseException):
        return str(obj)
    return obj


@app.exception_handler(RequestValidationError)
async def _safe_validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": _sanitize_validation_errors(exc.errors())})
app.include_router(stream_router)
app.include_router(auth_router)
app.include_router(auth_router, prefix="/api")

# ---------------------------------------------------------------------------
# Security helpers (Strict Role & Credential Separation)
# ---------------------------------------------------------------------------
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
bearer_scheme = HTTPBearer(auto_error=False)


async def require_ingest_or_admin(
    request: Request,
    api_key: Optional[str] = Security(api_key_header),
    auth: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
):
    if api_key and API_KEY and hmac.compare_digest(api_key, API_KEY):
        return {"auth": "ingest_api_key"}

    token = None
    if auth and auth.credentials:
        token = auth.credentials
    else:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1].strip()

    if token:
        identity = await validate_active_access_token(token)
        if identity["role"] != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Telemetry ingestion requires trusted ingestion API key or admin role",
            )
        return identity

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Valid ingestion API key or admin authorization token required",
    )


verify_api_key = require_user_jwt

app.include_router(fraud_router, prefix="/api", dependencies=[Depends(require_user_jwt)])
app.include_router(security_router, prefix="/api", dependencies=[Depends(require_user_jwt)])

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
default_origins = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
    "https://frontend-zeta-seven-1vermysdae.vercel.app",
]
cors_env = os.getenv("CORS_ALLOWED_ORIGINS", "")
cors_regex_env = os.getenv("CORS_ALLOWED_ORIGIN_REGEX", "").strip() or None
trusted_origins = (
    [o.strip() for o in cors_env.split(",") if o.strip()]
    or default_origins
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=trusted_origins,
    allow_origin_regex=cors_regex_env,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

http_logger = logging.getLogger("depin.http")
if not http_logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    http_logger.addHandler(_handler)
    http_logger.setLevel(logging.INFO)
    http_logger.propagate = False


@app.middleware("http")
async def audit_logger(request: Request, call_next):
    start = _time.time()
    response = await call_next(request)
    if request.url.path not in ("/", "/health", "/ready", "/api/health", "/favicon.ico", "/demo-login", "/api/demo-login"):
        if not is_demo_bearer_token(request.headers.get("Authorization", "")):
            mark_viewer_activity()
    record_request_health(response.status_code)
    duration = (_time.time() - start) * 1000
    http_logger.info(
        "%s|%s|%s|%s|%.1fms",
        datetime.now(timezone.utc).isoformat(),
        request.method,
        request.url.path,
        response.status_code,
        duration,
    )
    return response


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
class SensorData(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    device_id: str = Field(..., min_length=3, max_length=32)
    temperature: float
    vibration: float
    power_usage: float
    pressure: float = 0.0
    current_avg: float = 0.12
    voltage_avg: float = 217.5
    timestamp: str = Field(..., min_length=10, max_length=64)
    signature: str = Field(default="", max_length=128)
    machine_name: str = Field(default="", max_length=200)
    alert_level: str = Field(default="", max_length=32)
    status_short: str = Field(default="", max_length=200)
    recommendations: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=10)


def _sensor_signature(data: SensorData) -> str:
    secret = (API_KEY or "").encode("utf-8")
    message = json.dumps({
        "v": 1,
        "device_id": str(data.device_id),
        "temperature": float(data.temperature),
        "vibration": float(data.vibration),
        "power_usage": float(data.power_usage),
        "pressure": float(data.pressure),
        "current_avg": float(data.current_avg),
        "voltage_avg": float(data.voltage_avg),
        "timestamp": str(data.timestamp),
    }, sort_keys=True, separators=(",", ":"))
    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()


def _check_and_record_replay(device_id: str, timestamp: str, signature: str):
    ttl = max(300, SENSOR_PAYLOAD_MAX_AGE_SECONDS) if SENSOR_PAYLOAD_MAX_AGE_SECONDS > 0 else 300
    now_mono = _time.monotonic()
    key = (device_id, timestamp, signature)
    with _replay_cache_lock:
        expired_keys = [k for k, ts in _replay_cache.items() if (now_mono - ts) > ttl]
        for k in expired_keys:
            _replay_cache.pop(k, None)
        if key in _replay_cache:
            raise HTTPException(status_code=409, detail="Duplicate telemetry payload replay rejected")
        _replay_cache[key] = now_mono
        while len(_replay_cache) > _REPLAY_CACHE_MAX:
            _replay_cache.popitem(last=False)


def _verify_sensor_payload(data: SensorData):
    if not data.signature:
        raise HTTPException(status_code=403, detail="Unsigned sensor payload rejected")

    expected = _sensor_signature(data)
    if not hmac.compare_digest(expected, data.signature):
        raise HTTPException(status_code=403, detail="Invalid sensor payload signature")

    try:
        received_at = datetime.fromisoformat(data.timestamp.replace("Z", "+00:00"))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid timestamp format")

    current_time = datetime.now(timezone.utc)
    received_at_utc = received_at.astimezone(timezone.utc) if received_at.tzinfo else received_at.replace(tzinfo=timezone.utc)
    if SENSOR_PAYLOAD_MAX_AGE_SECONDS > 0 and abs((current_time - received_at_utc).total_seconds()) > SENSOR_PAYLOAD_MAX_AGE_SECONDS:
        raise HTTPException(status_code=403, detail="Sensor payload is stale")

    if data.device_id not in ALLOWED_DEVICE_IDS:
        raise HTTPException(status_code=403, detail="Unauthorized device_id")

    _check_and_record_replay(data.device_id, data.timestamp, data.signature)


# ---------------------------------------------------------------------------
# Core Routes (All Powered by get_canonical_stats Single Source of Truth)
# ---------------------------------------------------------------------------
@app.get("/")
def read_root():
    return {
        "status": "DePIN-Guard API is live",
        "blockchain_active": BLOCKCHAIN_ACTIVE,
        "threshold": _ANOMALY_THRESHOLD,
    }


@app.get("/health")
async def health_check():
    """Neon-safe health summary using cached Org 2 status (never triggers live Neon pings)."""
    blockchain_status = {"ready": False, "reason": "peer client unavailable", "cache_age_seconds": None}
    org2_configured = bool(fabric_client is not None and fabric_client.is_configured())
    if BLOCKCHAIN_ACTIVE and fabric_client is not None:
        if org2_configured and not fabric_client.has_cached_status():
            _schedule_org2_probe_if_needed()
        blockchain_status = fabric_client.get_cached_status()
    public_peer_status = {
        k: blockchain_status[k]
        for k in (
            "ready",
            "mode",
            "storage_backend",
            "remote_blocks",
            "db_queried",
            "checks",
            "reason",
            "cache_age_seconds",
        )
        if k in blockchain_status
    }
    mongo_ok = is_mongo_connected()
    ready = bool(mongo_ok or _is_dev())
    degraded = bool((not mongo_ok) or (org2_configured and not public_peer_status.get("ready")))
    return {
        "status": "degraded" if degraded else "healthy",
        "ready": ready,
        "service": "backend",
        "mongodb_connected": mongo_ok,
        "org2_configured": org2_configured,
        "blockchain_active": BLOCKCHAIN_ACTIVE,
        "blockchain_status": public_peer_status,
        "cache_age_seconds": public_peer_status.get("cache_age_seconds"),
    }


@app.get("/ready")
async def readiness_check():
    """Machine-readable readiness probe; returns 503 when production MongoDB is disconnected."""
    org2_configured = bool(fabric_client is not None and fabric_client.is_configured())
    if BLOCKCHAIN_ACTIVE and fabric_client is not None:
        if org2_configured and not fabric_client.has_cached_status():
            _schedule_org2_probe_if_needed()
        blockchain_status = fabric_client.get_cached_status()
    else:
        blockchain_status = {"ready": False, "reason": "peer client unavailable", "cache_age_seconds": None}
    mongo_ok = is_mongo_connected()
    org2_ready = bool(blockchain_status.get("ready")) if org2_configured else None
    ready = bool(mongo_ok or _is_dev())
    degraded = bool((not mongo_ok) or (org2_configured and not org2_ready))
    payload = {
        "ready": ready,
        "degraded": degraded,
        "app_env": "dev" if _is_dev() else "production",
        "mongodb_connected": mongo_ok,
        "mongodb_error": None if mongo_ok else ("database unavailable" if get_last_db_error() else "not connected"),
        "org2_configured": org2_configured,
        "org2_ready": org2_ready,
        "org2_cache_age_seconds": blockchain_status.get("cache_age_seconds"),
    }
    if not ready:
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=payload)
    return payload


@app.get("/api/health")
def api_health_check():
    """Lightweight liveness probe with zero database or peer network calls."""
    return {
        "status": "healthy",
        "service": "depin-guard-backend",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/public/stats")
async def get_public_stats():
    """Real dynamic telemetry metrics for the landing page, synchronized with MongoDB."""
    c_stats = await get_canonical_stats(system_state)
    return {
        "devices": c_stats["active_devices"],
        "scans": c_stats["total_scans"],
        "threats": c_stats["anomalies"],
        "blocks": c_stats["total_blocks"],
        "uptime": c_stats["uptime"],
        "source": c_stats["source"],
    }


@app.get("/api/dashboard", dependencies=[Depends(verify_api_key)])
async def get_dashboard():
    """Get dashboard data from MongoDB with canonical counters and 33-device fleet state."""
    import database as db_mod
    mongo_db = db_mod.db
    mongodb_client = db_mod.mongodb_client

    c_stats = await get_canonical_stats(system_state)
    system_state["dashboard"].update({
        "active_devices": c_stats["active_devices"],
        "total_scans": c_stats["total_scans"],
        "anomalies": c_stats["anomalies"],
        "normal_scans": c_stats["normal_scans"],
        "uptime": c_stats["uptime"],
    })

    recent_data = []
    if mongo_db is not None and mongodb_client is not None:
        try:
            recent_raw = await mongo_db["sensor_data"].find({}).sort("timestamp", -1).limit(25).to_list(length=25)
            for idx, doc in enumerate(recent_raw):
                ts = doc.get("timestamp", "")
                ts_iso = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
                is_anom = bool(doc.get("is_anomaly") or doc.get("status") == "critical")
                safe_status, _, _ = normalize_advisory_fields(
                    is_anom,
                    loss=_optional_float(doc.get("ai_loss")),
                    threshold=_optional_float(doc.get("ai_threshold")) or _ANOMALY_THRESHOLD,
                )
                recent_data.append({
                    "id": str(doc.get("_id", idx)),
                    "device": doc.get("device_id", "unknown"),
                    "machine_name": doc.get("machine_name") or doc.get("device_id", "unknown"),
                    "temp": _optional_float(doc.get("temperature")),
                    "vib": _optional_float(doc.get("vibration")),
                    "pwr": _optional_float(doc.get("power_usage")),
                    "pressure": _optional_float(doc.get("pressure")),
                    "current_avg": _optional_float(doc.get("current_avg")),
                    "voltage_avg": _optional_float(doc.get("voltage_avg")),
                    "loss": float(doc.get("ai_loss", 0.0)),
                    "threshold": float(doc.get("ai_threshold", _ANOMALY_THRESHOLD)),
                    "confidence": _compute_dynamic_confidence(doc, is_anom),
                    "status": "critical" if is_anom else "normal",
                    "status_short": safe_status,
                    "timestamp": ts_iso,
                    "data_origin": "persisted",
                })
        except Exception as e:
            print(f"[Dashboard] MongoDB read notice: {e}")

    latest_devices = list(system_state["latest_by_device"].values())

    return {
        "stats": {
            "active_devices": c_stats["active_devices"],
            "total_scans": c_stats["total_scans"],
            "anomalies": c_stats["anomalies"],
            "normal_scans": c_stats["normal_scans"],
            "total_blocks": c_stats["total_blocks"],
            "uptime": c_stats["uptime"],
        },
        "recent_data": recent_data,
        "latest_devices": latest_devices,
        "blockchain_active": BLOCKCHAIN_ACTIVE,
        "source": c_stats["source"],
    }


@app.get("/api/blockchain", dependencies=[Depends(verify_api_key)])
async def get_blockchain():
    import database as db_mod
    mongo_db = db_mod.db
    c_stats = await get_canonical_stats(system_state)
    gateway_status = (
        await asyncio.to_thread(fabric_client.network_status)
        if fabric_client is not None
        else {"ready": False, "mode": "org1_local_chain"}
    )
    if gateway_status.get("ready"):
        net_label = f"2-Org Consortium ({gateway_status.get('storage_backend', 'neon')})"
    else:
        net_label = "Org1 Ed25519 + SHA-256 Chain"

    if mongo_db is not None:
        try:
            recent_blocks = await mongo_db["blockchain_blocks"].find({}, {"_id": 0}).sort("index", -1).limit(50).to_list(50)
            return {
                "total_blocks": c_stats["total_blocks"],
                "transactions": c_stats["transactions"],
                "anomalies_anchored": max(0, c_stats["transactions"] - 1),
                "net_status": net_label,
                "gateway_status": gateway_status,
                "org1_public_key": ORG1_PUB_HEX,
                "recent_blocks": recent_blocks,
                "source": c_stats["source"],
            }
        except Exception:
            pass
    return {
        "total_blocks": c_stats["total_blocks"],
        "transactions": c_stats["transactions"],
        "anomalies_anchored": max(0, c_stats["transactions"] - 1),
        "net_status": net_label,
        "gateway_status": gateway_status,
        "org1_public_key": ORG1_PUB_HEX,
        "recent_blocks": system_state["blockchain"]["recent_blocks"],
        "source": c_stats["source"],
    }


@app.get("/api/blockchain/verify", dependencies=[Depends(verify_api_key)])
async def verify_blockchain_integrity(limit: int = Query(default=5000, ge=1, le=5000)):
    """Verify hash-chain, Ed25519 signatures, and two-way cross-peer Org 2 agreement."""
    import database as db_mod
    mongo_db = db_mod.db

    if mongo_db is not None:
        local_total = await mongo_db["blockchain_blocks"].count_documents({})
        blocks_asc = await mongo_db["blockchain_blocks"].find({}, {"_id": 0}).sort("index", 1).limit(limit).to_list(limit)
    else:
        all_mem = list(system_state["blockchain"]["all_blocks"])
        local_total = len(all_mem)
        blocks_asc = all_mem[:limit]

    local_truncated = local_total > len(blocks_asc)
    pinned_mnt = fabric_client.pinned_mnt_public_key() if fabric_client is not None else ""
    gateway_status = (
        await asyncio.to_thread(fabric_client.network_status, True)
        if fabric_client is not None
        else {"ready": False, "mode": "org1_local_chain"}
    )
    local_audit = verify_chain(
        blocks_asc,
        pinned_mfr_pub=ORG1_PUB_HEX,
        pinned_mnt_pub=pinned_mnt or None,
    )

    org2_configured = bool(fabric_client is not None and fabric_client.is_configured())
    cross_peer_status = "UNCONFIGURED"
    cross_peer_matched = 0
    cross_peer_mismatches = []
    remote_total = 0
    remote_truncated = False

    if org2_configured:
        remote_data = await asyncio.to_thread(fabric_client.fetch_remote_blocks, limit, True)
        if remote_data and isinstance(remote_data.get("blocks"), list):
            remote_blocks = {int(b["index"]): b for b in remote_data["blocks"]}
            remote_total = int(remote_data.get("total_blocks", len(remote_blocks)))
            remote_truncated = remote_total > len(remote_blocks)
            local_by_idx = {int(b["index"]): b for b in blocks_asc if int(b.get("index", -1)) > 0}

            # Check 1: every non-genesis block on Org 2 exists in Org 1 with matching hash
            for idx, r_blk in sorted(remote_blocks.items()):
                if idx == 0:
                    continue
                l_blk = local_by_idx.get(idx)
                if l_blk is None:
                    cross_peer_mismatches.append(f"Org 2 block #{idx} missing in Org 1 MongoDB")
                elif l_blk.get("hash") != r_blk.get("hash"):
                    cross_peer_mismatches.append(
                        f"Consensus hash divergence at Block #{idx} (Org1 != Org2)"
                    )
                else:
                    cross_peer_matched += 1

            # Check 2: every local dual-signed block in Org 1 exists on Org 2 with matching hash
            for idx, l_blk in sorted(local_by_idx.items()):
                is_dual = bool(l_blk.get("ledger_mode") == "consortium_2org" or l_blk.get("mnt_signature"))
                if is_dual and idx not in remote_blocks:
                    cross_peer_mismatches.append(f"Org 1 dual-signed block #{idx} missing on Org 2 peer")

            if cross_peer_mismatches:
                cross_peer_status = "MISMATCH"
            elif local_total == 1 and remote_total == 1 and 0 in remote_blocks:
                cross_peer_status = "SYNCED"
            elif (
                local_audit["dual_signed_blocks"] > 0
                and local_audit["org1_only_blocks"] == 0
                and cross_peer_matched == local_audit["dual_signed_blocks"]
                and not (local_truncated or remote_truncated)
            ):
                cross_peer_status = "SYNCED"
            elif cross_peer_matched > 0 or local_audit["org1_only_blocks"] > 0:
                cross_peer_status = "PARTIAL_SYNC"
            else:
                cross_peer_status = "NO_SHARED_BLOCKS"
        else:
            cross_peer_status = "OFFLINE"

    range_truncated = bool(local_truncated or remote_truncated)
    local_verified = bool(local_audit["verified"])
    org2_reachable = bool(org2_configured and cross_peer_status not in ("UNCONFIGURED", "OFFLINE"))
    consortium_verified = bool(org2_configured and local_verified and cross_peer_status == "SYNCED" and not range_truncated)

    if org2_configured:
        overall_verified = consortium_verified
    else:
        overall_verified = bool(local_verified and not local_truncated)

    combined_issues = list(local_audit["issues"]) + cross_peer_mismatches
    if cross_peer_mismatches:
        overall_status = "MISMATCH"
        overall_reason = cross_peer_mismatches[0]
    elif range_truncated:
        overall_status = "PARTIAL_RANGE"
        overall_reason = f"Verification window truncated at {limit} blocks (local={local_total}, remote={remote_total})"
        combined_issues.append(overall_reason)
    elif org2_configured and not local_verified:
        overall_status = local_audit["status"]
        overall_reason = local_audit.get("reason", overall_status)
    elif org2_configured and cross_peer_status in ("OFFLINE", "NO_SHARED_BLOCKS", "PARTIAL_SYNC"):
        overall_status = cross_peer_status
        overall_reason = f"Local chain ok, but consortium cross-peer state is {cross_peer_status}"
        combined_issues.append(overall_reason)
    else:
        overall_status = local_audit["status"]
        overall_reason = local_audit.get("reason", overall_status)

    verified_range = {
        "from_index": int(blocks_asc[0]["index"]) if blocks_asc else None,
        "to_index": int(blocks_asc[-1]["index"]) if blocks_asc else None,
    }

    return {
        "verified": overall_verified,
        "local_integrity_verified": local_verified,
        "org2_configured": org2_configured,
        "org2_reachable": org2_reachable,
        "consortium_verified": consortium_verified,
        "status": overall_status,
        "reason": overall_reason,
        "truncated": range_truncated,
        "verified_range": verified_range,
        "checked_blocks": local_audit["checked_blocks"],
        "dual_signed_blocks": local_audit["dual_signed_blocks"],
        "org1_only_blocks": local_audit["org1_only_blocks"],
        "legacy_unsigned_blocks": local_audit["legacy_unsigned_blocks"],
        "cross_peer_status": cross_peer_status,
        "cross_peer_matched": cross_peer_matched,
        "remote_blocks": remote_total,
        "gateway_status": gateway_status,
        "issues": combined_issues[:20],
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/ai-analysis", dependencies=[Depends(verify_api_key)])
async def get_ai_analysis():
    ai_metrics = load_ai_metrics()
    import database as db_mod
    mongo_db = db_mod.db
    c_stats = await get_canonical_stats(system_state)

    if mongo_db is not None:
        try:
            recent_anoms = await mongo_db["sensor_data"].find(
                {"$or": [{"is_anomaly": True}, {"status": "critical"}]}
            ).sort("timestamp", -1).limit(50).to_list(50)

            results = []
            for i, a in enumerate(recent_anoms):
                ts = a.get("timestamp", "")
                ts_iso = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
                conf_float = _compute_dynamic_confidence(a, True)
                raw_loss = a["ai_loss"] if "ai_loss" in a else a.get("loss")
                loss_v = _optional_float(raw_loss)
                raw_thresh = a["ai_threshold"] if "ai_threshold" in a else a.get("threshold", _ANOMALY_THRESHOLD)
                thresh_v = _optional_float(raw_thresh)
                if thresh_v is None or thresh_v <= 0:
                    thresh_v = _ANOMALY_THRESHOLD
                _, safe_desc, safe_rec = normalize_advisory_fields(True, loss=loss_v, threshold=thresh_v)
                results.append({
                    "id": str(a.get("_id", f"ai-{a.get('device_id', 'dev')}-{i}")),
                    "device": a.get("device_id", "Unknown"),
                    "machine_name": a.get("machine_name") or a.get("device_id", "Unknown"),
                    "analysis_type": "6-Channel Temporal Reconstruction",
                    "severity": a.get("severity", "high"),
                    "confidence": conf_float,
                    "loss": round(loss_v, 6) if loss_v is not None else None,
                    "threshold": round(thresh_v, 6),
                    "timestamp": ts_iso,
                    "description": safe_desc,
                    "recommendation": safe_rec,
                    "model_name": "PyTorch 6-Channel Temporal LSTM Autoencoder",
                })

            return {
                "total_analyses": c_stats["total_scans"],
                "anomalies_found": c_stats["anomalies"],
                "normal_scans": c_stats["normal_scans"],
                "accuracy": ai_metrics.get("lstm_accuracy", 78.72),
                "active_models_count": 1,
                "available_models": [
                    "PyTorch 6-Channel Temporal LSTM Autoencoder"
                ],
                "lstm_accuracy": ai_metrics.get("lstm_accuracy", 78.72),
                "lstm_precision": ai_metrics.get("precision", 51.16),
                "lstm_recall": ai_metrics.get("recall", 17.96),
                "lstm_f1": ai_metrics.get("f1_score", 26.59),
                "recent_results": results,
                "source": c_stats["source"],
            }
        except Exception as exc:
            print(f"[AIAnalysis] Query notice: {exc}")

    return {
        **system_state["ai"],
        "total_analyses": c_stats["total_scans"],
        "anomalies_found": c_stats["anomalies"],
    }


def _transform_history_docs(raw_history: list) -> list:
    history = []
    for idx, doc in enumerate(raw_history):
        doc_id = str(doc.get("_id", idx))
        dev_id = doc.get("device_id", "unknown")
        ts = doc.get("timestamp", "")
        ts_iso = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
        is_anom = bool(doc.get("is_anomaly") or doc.get("anomaly") or doc.get("status") == "critical")
        status_val = "critical" if is_anom else "recorded"

        raw_hash_val = doc.get("hash")
        raw_hash = str(raw_hash_val).strip() if raw_hash_val is not None and str(raw_hash_val).strip() else None

        raw_loss = doc["ai_loss"] if "ai_loss" in doc else doc.get("loss")
        loss_val = _optional_float(raw_loss)
        raw_thresh = doc["ai_threshold"] if "ai_threshold" in doc else doc.get("threshold", _ANOMALY_THRESHOLD)
        thresh_val = _optional_float(raw_thresh)
        if thresh_val is None or thresh_val <= 0:
            thresh_val = _ANOMALY_THRESHOLD
        conf_float = _compute_dynamic_confidence(doc, is_anom)

        temp_val = _optional_float(doc.get("temperature"))
        vib_val = _optional_float(doc.get("vibration"))
        pwr_val = _optional_float(doc.get("power_usage"))
        pressure_val = _optional_float(doc.get("pressure"))
        current_val = _optional_float(doc.get("current_avg"))
        voltage_val = _optional_float(doc.get("voltage_avg"))

        safe_status, safe_desc, safe_rec = normalize_advisory_fields(
            is_anom,
            loss=loss_val,
            threshold=thresh_val,
        )

        history.append({
            "id": doc_id,
            "device": dev_id,
            "device_id": dev_id,
            "machine_name": doc.get("machine_name") or dev_id,
            "status_short": safe_status,
            "hash": raw_hash,
            "has_recorded_hash": bool(raw_hash),
            "record_status": "anomaly_detected" if is_anom else "recorded",
            "value": f"{temp_val}°C" if temp_val is not None else "—",
            "timestamp": ts_iso,
            "status": status_val,
            "temp": temp_val,
            "temperature": temp_val,
            "vib": vib_val,
            "vibration": vib_val,
            "pwr": pwr_val,
            "power_usage": pwr_val,
            "pressure": pressure_val,
            "current_avg": current_val,
            "voltage_avg": voltage_val,
            "loss": round(loss_val, 6) if loss_val is not None else None,
            "threshold": round(thresh_val, 6),
            "confidence": round(conf_float, 1),
            "severity": doc.get("severity", "critical" if is_anom else "low"),
            "description": safe_desc,
            "anomaly": 1 if is_anom else 0,
            "is_anomaly": is_anom,
            "ai_source": doc.get("ai_source", "PyTorch 6-Channel LSTM Autoencoder"),
            "ai_error": doc.get("ai_error", ""),
            "recommendation": safe_rec,
            "recorded_at": ts_iso,
        })
    return history


@app.get("/api/history", dependencies=[Depends(verify_api_key)])
async def get_history(limit: int = 100, offset: int = 0):
    """Get sensor readings from MongoDB with server-side pagination and canonical totals."""
    import database as db_mod
    mongo_db = db_mod.db
    mongodb_client = db_mod.mongodb_client
    c_stats = await get_canonical_stats(system_state)
    capped_limit = max(1, min(limit, 250))
    safe_offset = max(0, offset)

    if mongo_db is not None and mongodb_client is not None:
        try:
            raw_history = (
                await mongo_db["sensor_data"]
                .find({})
                .sort("timestamp", -1)
                .skip(safe_offset)
                .limit(capped_limit)
                .to_list(length=capped_limit)
            )
            history = _transform_history_docs(raw_history)
            return {
                "history": history,
                "total_scans": c_stats["total_scans"],
                "total_anomalies": c_stats["anomalies"],
                "total_normal": c_stats["normal_scans"],
                "count": len(history),
                "offset": safe_offset,
                "limit": capped_limit,
                "source": "mongodb",
            }
        except Exception as e:
            print(f"[History] Error: {e}")

    rev_mem = list(reversed(system_state["history"]))
    sliced = rev_mem[safe_offset : safe_offset + capped_limit]
    return {
        "history": sliced,
        "total_scans": c_stats["total_scans"],
        "total_anomalies": c_stats["anomalies"],
        "total_normal": c_stats["normal_scans"],
        "count": len(sliced),
        "offset": safe_offset,
        "limit": capped_limit,
        "source": "in_memory",
    }


@app.get("/api/history/all", dependencies=[Depends(verify_api_key)])
async def get_all_history(limit: int = 200, offset: int = 0):
    """Get paginated sensor readings for History table with canonical MongoDB totals."""
    return await get_history(limit=limit, offset=offset)


async def _execute_telemetry_pipeline(data: SensorData, anchor_ledger: bool = True) -> dict:
    # 0. Enforce full-payload HMAC signature and freshness on every ingestion path
    _verify_sensor_payload(data)

    import database as db_mod
    if not _is_dev() and db_mod.db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable; persistence-dependent write rejected",
        )

    # 1. Real 6-channel PyTorch LSTM Autoencoder inference
    ai_result = anomaly_detector.predict(
        device_id=data.device_id,
        temperature=data.temperature,
        vibration=data.vibration,
        power_usage=data.power_usage,
        pressure=data.pressure,
        current_avg=getattr(data, "current_avg", 0.12),
        voltage_avg=getattr(data, "voltage_avg", 217.5),
    )
    is_anomaly = bool(ai_result.get("is_anomaly", False))
    recommendation = ai_result.get("recommendation", ANOMALY_RECOMMENDATION_TEXT if is_anomaly else NORMAL_RECOMMENDATION_TEXT)
    description = ai_result.get("description", ANOMALY_STATUS_TEXT if is_anomaly else NORMAL_STATUS_TEXT)
    loss_val = float(ai_result.get("loss", 0.0))
    threshold_val = float(ai_result.get("threshold", _ANOMALY_THRESHOLD))
    confidence_val = float(ai_result.get("confidence", 85.0))
    severity_val = ai_result.get("severity", "critical" if is_anomaly else "low")
    ai_source = "PyTorch 6-Channel LSTM Autoencoder"

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    canonical_machine_name = CANONICAL_MACHINE_NAMES.get(data.device_id, data.device_id)
    canonical_status_short = description if is_anomaly else NORMAL_STATUS_TEXT
    canonical_tx_payload = {
        "device_id": data.device_id,
        "machine_name": canonical_machine_name,
        "temperature": float(data.temperature),
        "vibration": float(data.vibration),
        "power_usage": float(data.power_usage),
        "pressure": float(data.pressure),
        "current_avg": float(getattr(data, "current_avg", 0.12)),
        "voltage_avg": float(getattr(data, "voltage_avg", 217.5)),
        "timestamp": data.timestamp,
    }
    tx_hash = hashlib.sha256(json.dumps(canonical_tx_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    # 2. Save reading to MongoDB sensor_data
    sensor_doc = SensorDataModel(
        device_id=data.device_id,
        temperature=data.temperature,
        vibration=data.vibration,
        power_usage=data.power_usage,
        current_avg=getattr(data, "current_avg", 0.12),
        voltage_avg=getattr(data, "voltage_avg", 217.5),
        pressure=data.pressure,
        is_anomaly=is_anomaly,
        status="critical" if is_anomaly else "normal",
        ai_loss=loss_val,
        ai_threshold=threshold_val,
        confidence=confidence_val,
        severity=severity_val,
        description=description,
        recommendation=recommendation,
        machine_name=canonical_machine_name,
        status_short=canonical_status_short,
        hash=tx_hash,
        timestamp=now_dt,
    )
    inserted_sensor_id = await save_sensor_data(sensor_doc)
    if db_mod.db is not None and inserted_sensor_id is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to persist sensor telemetry",
        )

    # 3. If anomaly, save alert to fraud_alerts; anchor batched consortium block unless cooldown skipped it
    tx_count = 1
    alert_saved = None
    inserted_alert_id = None
    peer_failed = False
    flag_update_failed = False
    block_persisted = False
    ledger_mode = "org1_hash_chain"
    block_record = None
    if is_anomaly:
        fraud_alert = FraudAlertModel(
            device_id=data.device_id,
            alert_type="anomaly_excursion",
            severity=severity_val,
            message=description,
            recommendation=recommendation,
            confidence=confidence_val,
            resolved=False,
            anchored=False,
            anchored_block=None,
            sensor_doc_id=inserted_sensor_id,
            anomaly_data={
                "temperature": data.temperature,
                "vibration": data.vibration,
                "power_usage": data.power_usage,
                "current_avg": getattr(data, "current_avg", 0.12),
                "voltage_avg": getattr(data, "voltage_avg", 217.5),
                "pressure": data.pressure,
                "ai_loss": loss_val,
                "ai_threshold": threshold_val,
                "confidence": confidence_val,
                "recommendation": recommendation,
                "hash": tx_hash,
            },
            timestamp=now_dt,
        )
        inserted_alert_id = await save_fraud_alert(fraud_alert)
        if db_mod.db is not None and inserted_alert_id is None:
            alert_saved = False
            print(f"[TelemetryPipeline] Alert write failed for sensor={inserted_sensor_id} device={data.device_id}")
        else:
            alert_saved = True
        if not anchor_ledger and db_mod.db is None:
            system_state["blockchain"]["pending_hashes"].append(tx_hash)

    if is_anomaly and anchor_ledger:
        import database as db_mod
        mongo_db = db_mod.db
        async with _get_anchor_lock():
            pending_ids = []
            unanchored_missing_digest_ids = []
            batch_hashes = []
            if mongo_db is not None:
                latest_blk = await mongo_db["blockchain_blocks"].find_one({}, {"_id": 0, "index": 1, "hash": 1}, sort=[("index", -1)])
                if latest_blk:
                    next_block_idx = int(latest_blk.get("index", 0)) + 1
                    previous_hash = str(latest_blk.get("hash", GENESIS_HASH))
                else:
                    next_block_idx = 1
                    previous_hash = GENESIS_HASH
                pending_docs = await mongo_db["fraud_alerts"].find(
                    {"anchored": False}, {"_id": 1, "anomaly_data.hash": 1}
                ).to_list(length=5000)
                for pdoc in pending_docs:
                    raw_p_hash = (pdoc.get("anomaly_data") or {}).get("hash")
                    p_hash = raw_p_hash.strip() if isinstance(raw_p_hash, str) else ""
                    if p_hash:
                        pending_ids.append(pdoc["_id"])
                        if p_hash not in batch_hashes:
                            batch_hashes.append(p_hash)
                    else:
                        unanchored_missing_digest_ids.append(pdoc["_id"])
                if tx_hash not in batch_hashes:
                    batch_hashes.append(tx_hash)
            else:
                last_mem = system_state["blockchain"]["all_blocks"][-1] if system_state["blockchain"]["all_blocks"] else {"index": 0, "hash": GENESIS_HASH}
                next_block_idx = int(last_mem.get("index", 0)) + 1
                previous_hash = str(last_mem.get("hash", GENESIS_HASH))
                batch_hashes = list(dict.fromkeys([*system_state["blockchain"]["pending_hashes"], tx_hash]))

            batch_payload_hash = make_batch_digest(batch_hashes)
            tx_count = len(batch_hashes)

            record_id = make_record_id(data.device_id, now_iso)
            merkle_root = make_merkle_root(data.device_id, batch_payload_hash, loss_val)
            proposal_msg = make_proposal_message(
                record_id, data.device_id, batch_payload_hash, is_anomaly, loss_val, threshold_val, now_iso
            )
            mfr_signature = sign_message(ORG1_PRIV_KEY, proposal_msg)

            mnt_signature = ""
            mnt_public_key = ""
            ledger_mode = "org1_hash_chain"
            block_status = "local_only_org1"
            org_msp = "ManufacturerMSP"
            validator_name = "ManufacturerMSP-Org1"
            org2_extra = {}

            if fabric_client is not None and fabric_client.is_configured():
                try:
                    tx_result = await asyncio.to_thread(
                        fabric_client.endorse_and_commit,
                        record_id,
                        data.device_id,
                        batch_payload_hash,
                        is_anomaly,
                        loss_val,
                        threshold_val,
                        now_iso,
                        mfr_signature,
                        ORG1_PUB_HEX,
                        canonical_machine_name,
                        next_block_idx,
                        previous_hash,
                    )
                    if tx_result.get("status") == "committed":
                        remote_blk = tx_result["block"]
                        mnt_signature = remote_blk["mnt_signature"]
                        mnt_public_key = remote_blk["mnt_public_key"]
                        block_hash = remote_blk["hash"]
                        ledger_mode = "consortium_2org"
                        # Store signature scope; verification status requires a live verifier check
                        block_status = "dual_signed"
                        org_msp = "ManufacturerMSP + MaintenanceMSP"
                        validator_name = "ManufacturerMSP + MaintenanceMSP"
                    else:
                        peer_failed = True
                        print(f"Consortium peer notice: {tx_result.get('error') or tx_result.get('status')}")
                except Exception as exc:
                    peer_failed = True
                    print(f"Consortium peer notice: {exc}")

            if ledger_mode != "consortium_2org":
                block_hash = compute_block_hash(
                    next_block_idx, previous_hash, merkle_root, batch_payload_hash, now_iso, mfr_signature, ""
                )

            block_record = {
                "index": next_block_idx,
                "id": next_block_idx,
                "hash": block_hash,
                "prev_hash": previous_hash,
                "merkle_root": merkle_root,
                "payload_hash": batch_payload_hash,
                "batch_hashes": batch_hashes,
                "record_id": record_id,
                "device_id": data.device_id,
                "machine_name": canonical_machine_name,
                "is_anomaly": is_anomaly,
                "anomaly_score": round(loss_val, 6),
                "threshold": round(threshold_val, 6),
                "confidence": confidence_val,
                "orgMSP": org_msp,
                "mfr_signature": mfr_signature,
                "mfr_public_key": ORG1_PUB_HEX,
                "mnt_signature": mnt_signature,
                "mnt_public_key": mnt_public_key,
                "ledger_mode": ledger_mode,
                "timestamp": now_iso,
                "status": block_status,
                "validator": validator_name,
                "transactions": tx_count,
                "tx_count": tx_count,
                **org2_extra,
            }

            if mongo_db is not None:
                try:
                    await mongo_db["blockchain_blocks"].insert_one(dict(block_record))
                    block_persisted = True
                except Exception as exc:
                    print(f"MongoDB block insert error after ledger assembly: {exc}")
                    detail_msg = (
                        "Local ledger persistence failed after Org 2 commit; cross-peer reconciliation required"
                        if ledger_mode == "consortium_2org"
                        else "Local ledger block persistence failed"
                    )
                    raise HTTPException(status_code=500, detail=detail_msg)

                if pending_ids:
                    try:
                        await mongo_db["fraud_alerts"].update_many(
                            {"_id": {"$in": pending_ids}},
                            {"$set": {"anchored": True, "anchored_block": next_block_idx}},
                        )
                    except Exception as exc:
                        flag_update_failed = True
                        print(f"MongoDB alert anchor-flag update error for block #{next_block_idx}: {type(exc).__name__}")
            else:
                block_persisted = True

            system_state["blockchain"]["all_blocks"].append(block_record)
            system_state["blockchain"]["recent_blocks"].insert(0, block_record)
            system_state["blockchain"]["recent_blocks"] = system_state["blockchain"]["recent_blocks"][:20]
            system_state["blockchain"]["pending_hashes"].clear()

    # 4. Update in-memory fallback counters and synchronize with canonical MongoDB counts
    system_state["dashboard"]["total_scans"] += 1
    system_state["ai"]["total_analyses"] += 1
    if is_anomaly:
        system_state["dashboard"]["anomalies"] += 1
        system_state["ai"]["anomalies_found"] += 1
        if anchor_ledger:
            system_state["blockchain"]["total_blocks"] += 1
            system_state["blockchain"]["transactions"] += tx_count

    c_stats = await get_canonical_stats(system_state)
    system_state["dashboard"].update({
        "active_devices": 33,
        "total_scans": c_stats["total_scans"],
        "anomalies": c_stats["anomalies"],
        "normal_scans": c_stats["normal_scans"],
        "uptime": c_stats["uptime"],
    })
    system_state["ai"]["total_analyses"] = c_stats["total_scans"]
    system_state["ai"]["anomalies_found"] = c_stats["anomalies"]
    system_state["blockchain"]["total_blocks"] = c_stats["total_blocks"]
    system_state["blockchain"]["transactions"] = c_stats["transactions"]

    # 5. Update latest_by_device
    system_state["latest_by_device"][data.device_id] = {
        "id": inserted_sensor_id or data.device_id,
        "device": data.device_id,
        "machine_name": canonical_machine_name,
        "temp": data.temperature,
        "vib": data.vibration,
        "pwr": data.power_usage,
        "pressure": data.pressure,
        "current_avg": getattr(data, "current_avg", 0.12),
        "voltage_avg": getattr(data, "voltage_avg", 217.5),
        "status": "critical" if is_anomaly else "normal",
        "status_short": canonical_status_short,
        "recommendations": [recommendation],
        "loss": loss_val,
        "threshold": threshold_val,
        "confidence": confidence_val,
        "severity": severity_val,
        "timestamp": now_iso,
        "data_origin": "ingested",
    }

    # 6. Broadcast to WebSocket clients with canonical MongoDB counters
    await broadcast_data({
        "id": inserted_sensor_id or f"{data.device_id}-{int(_time.time() * 1000)}",
        "device_id": data.device_id,
        "machine_name": canonical_machine_name,
        "temperature": data.temperature,
        "vibration": data.vibration,
        "power_usage": data.power_usage,
        "current_avg": getattr(data, "current_avg", 0.12),
        "voltage_avg": getattr(data, "voltage_avg", 217.5),
        "pressure": data.pressure,
        "is_anomaly": is_anomaly,
        "loss": loss_val,
        "threshold": threshold_val,
        "confidence": confidence_val,
        "severity": severity_val,
        "status": "critical" if is_anomaly else "normal",
        "status_short": canonical_status_short,
        "recommendation": recommendation,
        "hash": tx_hash,
        "timestamp": now_iso,
        "total_scans": c_stats["total_scans"],
        "anomalies": c_stats["anomalies"],
        "normal_scans": c_stats["normal_scans"],
        "total_blocks": c_stats["total_blocks"],
    })

    # 7. Keep bounded in-memory history list
    system_state["history"].append({
        "id": inserted_sensor_id or str(c_stats["total_scans"]),
        "device": data.device_id,
        "machine_name": canonical_machine_name,
        "hash": tx_hash,
        "has_recorded_hash": bool(tx_hash),
        "record_status": "anomaly_detected" if is_anomaly else "recorded",
        "value": f"{data.temperature}°C",
        "timestamp": now_iso,
        "status": "critical" if is_anomaly else "recorded",
        "temp": data.temperature,
        "vib": data.vibration,
        "pwr": data.power_usage,
        "pressure": data.pressure,
        "current_avg": getattr(data, "current_avg", 0.12),
        "voltage_avg": getattr(data, "voltage_avg", 217.5),
        "loss": loss_val,
        "threshold": threshold_val,
        "confidence": confidence_val,
        "severity": severity_val,
        "description": description,
        "anomaly": 1 if is_anomaly else 0,
        "ai_source": ai_source,
        "recommendation": recommendation,
    })
    if len(system_state["history"]) > 100:
        system_state["history"].pop(0)

    storage_mode = "durable_mongodb" if db_mod.db is not None else "volatile_memory"
    sensor_saved = bool(inserted_sensor_id is not None)
    alert_saved_flag = (alert_saved if is_anomaly else None)
    missing_digest_count = len(unanchored_missing_digest_ids) if (is_anomaly and anchor_ledger) else 0
    anchored = bool(is_anomaly and anchor_ledger and block_persisted)
    consortium_ok = bool(
        anchored
        and ledger_mode == "consortium_2org"
        and not flag_update_failed
        and alert_saved is not False
    )
    if not is_anomaly:
        audit_status = "not_required"
        outcome_status = "Processed"
    elif not anchor_ledger:
        audit_status = "alert_write_failed" if alert_saved is False else "pending_batch"
        outcome_status = "Partial" if alert_saved is False else "Processed"
    elif alert_saved is False:
        audit_status = "partial_alert_write_failed"
        outcome_status = "Partial"
    elif flag_update_failed:
        audit_status = "partial_flag_update_failed"
        outcome_status = "Partial"
    elif ledger_mode == "consortium_2org":
        audit_status = "consortium_verified"
        outcome_status = "Processed"
    elif peer_failed:
        audit_status = "local_only_peer_failed"
        outcome_status = "Partial"
    else:
        audit_status = "local_only_org1"
        outcome_status = "Processed"

    return {
        "status": outcome_status,
        "storage_mode": storage_mode,
        "sensor_saved": sensor_saved if db_mod.db is not None else None,
        "sensor_id": inserted_sensor_id,
        "anomaly": is_anomaly,
        "alert_saved": (alert_saved_flag if db_mod.db is not None else None),
        "alert_id": inserted_alert_id,
        "audit_status": audit_status,
        "unanchored_missing_digest_count": missing_digest_count,
        "missing_digest_review_required": missing_digest_count > 0,
        "loss": loss_val,
        "threshold": threshold_val,
        "confidence": confidence_val,
        "total_scans": c_stats["total_scans"],
        "anomalies": c_stats["anomalies"],
        "ai_source": ai_source,
        "ledger_anchored": anchored,
        "consortium_verified": consortium_ok,
        "local_only": bool(anchored and ledger_mode != "consortium_2org"),
        "tx_hash": tx_hash if anchored else None,
        "block_hash": block_record["hash"] if (anchored and block_record is not None) else None,
    }


_last_ledger_anchor_ts: float = 0.0


async def autonomous_feeder_loop():
    global _last_ledger_anchor_ts
    if os.getenv("AUTONOMOUS_FEEDER", "true").lower() not in ("true", "1", "yes"):
        print("[AutonomousFeeder] Feeder disabled via AUTONOMOUS_FEEDER=false")
        return

    interval = float(os.getenv("FEEDER_INTERVAL_SECONDS", "5.0"))
    idle_interval = float(os.getenv("FEEDER_IDLE_INTERVAL_SECONDS", "3600.0"))
    active_window = float(os.getenv("FEEDER_ACTIVE_WINDOW_SECONDS", "300.0"))
    anchor_cooldown = float(os.getenv("LEDGER_ANCHOR_COOLDOWN_SECONDS", "1800.0"))
    try:
        from iot.data_ingestor import load_industrial_datasets, DEVICES, format_status
        records = load_industrial_datasets(start_ts_offset=275, max_timestamps=300)
    except Exception as exc:
        print(f"[AutonomousFeeder] Notice loading industrial datasets ({exc})")
        records = []

    if not records:
        print("[AutonomousFeeder] Critical: No industrial dataset records available.")
        return

    print(
        f"[AutonomousFeeder] Idle-aware loop online ({len(records)} records | "
        f"active={interval}s, idle={idle_interval}s, anchor_cooldown={anchor_cooldown}s)"
    )
    rec_idx = 0
    dev_idx = 0
    wakeup_event = asyncio.Event()
    register_feeder_wakeup(asyncio.get_running_loop(), wakeup_event)

    try:
        while True:
            try:
                wakeup_event.clear()
                if is_viewer_active(active_window):
                    await asyncio.sleep(interval)
                else:
                    try:
                        await asyncio.wait_for(wakeup_event.wait(), timeout=idle_interval)
                    except asyncio.TimeoutError:
                        pass

                rec = records[rec_idx]
                device_id = DEVICES[dev_idx % len(DEVICES)]
                rec_idx = (rec_idx + 1) % len(records)
                dev_idx += 1

                meta = format_status(
                    device_id,
                    rec["temperature"],
                    rec["vibration"],
                    rec["power_usage"],
                    rec.get("pressure", 0.0),
                    rec.get("fault_type", "none"),
                )
                sensor_obj = SensorData(
                    device_id=device_id,
                    temperature=rec["temperature"],
                    vibration=rec["vibration"],
                    power_usage=rec["power_usage"],
                    pressure=rec.get("pressure", 0.0),
                    current_avg=rec.get("current_avg", 0.12),
                    voltage_avg=rec.get("voltage_avg", 217.5),
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    machine_name=meta.get("machine_name", "Industrial Machine"),
                    status_short=NORMAL_STATUS_TEXT,
                    recommendations=[NORMAL_RECOMMENDATION_TEXT],
                    signature="",
                )
                sensor_obj.signature = _sensor_signature(sensor_obj)
                now_mono = _time.monotonic()
                should_anchor = (_last_ledger_anchor_ts == 0.0) or ((now_mono - _last_ledger_anchor_ts) >= anchor_cooldown)
                result = await _execute_telemetry_pipeline(sensor_obj, anchor_ledger=should_anchor)
                if result.get("ledger_anchored"):
                    _last_ledger_anchor_ts = _time.monotonic()
                if result.get("anomaly"):
                    if result.get("status") == "Partial":
                        print(
                            f"[AutonomousFeeder] ANOMALY PARTIAL on {device_id} "
                            f"(audit_status={result.get('audit_status')}, alert_saved={result.get('alert_saved')})"
                        )
                    elif result.get("ledger_anchored"):
                        print(
                            f"[AutonomousFeeder] ANOMALY on {device_id} (conf={result.get('confidence')}%, "
                            f"loss={result.get('loss')}) -> Block: {str(result.get('tx_hash'))[:16]}..."
                        )
                    else:
                        print(
                            f"[AutonomousFeeder] ANOMALY on {device_id} (conf={result.get('confidence')}%, "
                            f"loss={result.get('loss')}) [alert pending batch; ledger cooldown active]"
                        )
                if dev_idx % 30 == 0:
                    print(f"[AutonomousFeeder] Pulse | total_scans={result.get('total_scans')} | anomalies={result.get('anomalies')}")
            except asyncio.CancelledError:
                print("[AutonomousFeeder] Stopped cleanly.")
                break
            except Exception as exc:
                print(f"[AutonomousFeeder] Stream notice: {exc}")
                await asyncio.sleep(interval)
    finally:
        register_feeder_wakeup(None, None)


@app.post("/api/process_data", dependencies=[Depends(require_ingest_or_admin)])
@app.post("/api/process-data", dependencies=[Depends(require_ingest_or_admin)])
@limiter.limit("60/minute")
async def process_data(request: Request, data: SensorData):
    try:
        return await _execute_telemetry_pipeline(data)
    except HTTPException:
        raise
    except Exception as exc:
        import traceback
        error_msg = str(exc) if str(exc) else repr(exc)
        print(f"process_data unhandled error: {error_msg}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Internal telemetry processing error")


@app.post("/api/data/reset", dependencies=[Depends(require_admin_jwt)])
@limiter.limit("10/minute")
async def reset_telemetry_data(request: Request):
    """Coordinated, default-deny reset of Org 2 and Org 1 telemetry, alerts, and ledger."""
    if not _is_reset_enabled():
        raise HTTPException(
            status_code=403,
            detail="Ledger/telemetry reset is disabled by default; set ALLOW_PRODUCTION_RESET=true for maintenance",
        )

    import database as db_mod
    if not _is_dev() and db_mod.db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable; reset aborted",
        )

    global _last_ledger_anchor_ts
    remote_reset = None
    org2_configured = bool(fabric_client is not None and fabric_client.is_configured())
    if org2_configured:
        preflight = await asyncio.to_thread(fabric_client.check_reset_preflight)
        if preflight.get("status") != "ok" or not preflight.get("reset_enabled"):
            print(f"[Reset] Org 2 preflight declined: {preflight}")
            raise HTTPException(
                status_code=409,
                detail="Org 2 peer reset preflight declined; Org 1 left untouched",
            )
        remote_reset = await asyncio.to_thread(fabric_client.reset_remote, API_KEY)
        if remote_reset.get("status") != "reset":
            print(f"[Reset] Org 2 reset failed: {remote_reset}")
            raise HTTPException(
                status_code=502,
                detail="Org 2 peer reset failed; Org 1 left untouched",
            )

    import database as db_mod
    mongo_db = db_mod.db
    if mongo_db is not None:
        try:
            await mongo_db["sensor_data"].delete_many({})
            await mongo_db["fraud_alerts"].delete_many({})
            await mongo_db["blockchain_blocks"].delete_many({})
        except Exception as exc:
            print(f"[Reset] Org 1 MongoDB wipe failed ({type(exc).__name__}): {exc}")
            raise HTTPException(
                status_code=500,
                detail=f"PARTIAL_RESET: Org 2 reset={'ok' if remote_reset else 'skipped'}, Org 1 MongoDB wipe failed",
            )

    _last_ledger_anchor_ts = 0.0
    system_state["dashboard"].update({"total_scans": 0, "anomalies": 0, "normal_scans": 0, "uptime": get_measured_uptime()})
    system_state["ai"].update({"total_analyses": 0, "anomalies_found": 0, "recent_results": []})
    system_state["blockchain"].update({
        "total_blocks": 1,
        "transactions": 1,
        "recent_blocks": [],
        "all_blocks": [make_genesis_block()],
        "pending_hashes": [],
    })
    system_state["history"].clear()
    await _setup_system_state()
    c_stats = await get_canonical_stats(system_state)
    return {
        "status": "success",
        "message": "All telemetry, alerts, and ledger blocks reset.",
        "stats": c_stats,
        "remote_reset": remote_reset,
    }


@app.get("/api/storage/status", dependencies=[Depends(verify_api_key)])
async def get_storage_status():
    try:
        db_size_mb = await get_database_size()
        collection_stats = await get_collection_stats()
        limit_mb = 500
        threshold_mb = 450
        used_percentage = (db_size_mb / limit_mb) * 100

        if db_size_mb >= threshold_mb:
            status_str = "CRITICAL"
            message = f"Storage nearly full! {db_size_mb:.2f}MB of {limit_mb}MB used."
        elif db_size_mb >= (threshold_mb * 0.8):
            status_str = "WARNING"
            message = f"Storage usage high: {db_size_mb:.2f}MB of {limit_mb}MB."
        else:
            status_str = "OK"
            message = f"Storage usage healthy: {db_size_mb:.2f}MB of {limit_mb}MB."

        return {
            "status": status_str,
            "used_mb": round(db_size_mb, 2),
            "limit_mb": limit_mb,
            "remaining_mb": round(max(0, limit_mb - db_size_mb), 2),
            "percentage_used": round(used_percentage, 2),
            "message": message,
            "collections": collection_stats,
            "alert": db_size_mb >= threshold_mb,
            "export_recommended": db_size_mb >= (threshold_mb * 0.9),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        print(f"[StorageStatus] Error ({type(e).__name__}): {e}")
        return {"status": "ERROR", "message": "Unable to read storage status", "error": True}


@app.get("/api/data/export", dependencies=[Depends(require_admin_jwt)])
@limiter.limit("10/minute")
async def export_data(request: Request):
    try:
        export_data_dict = await export_all_data()
        return {
            "status": "SUCCESS",
            "export_timestamp": export_data_dict["export_timestamp"],
            "total_readings": export_data_dict["total_readings"],
            "total_alerts": export_data_dict["total_alerts"],
            "sensor_data": export_data_dict["sensor_data"],
            "fraud_alerts": export_data_dict["fraud_alerts"],
            "export_size_mb": round(len(json.dumps(export_data_dict)) / (1024 * 1024), 2),
        }
    except Exception as e:
        print(f"[ExportData] Error ({type(e).__name__}): {e}")
        return {"status": "ERROR", "message": "Unable to export telemetry data", "error": True}


@app.get("/api/statistics/summary", dependencies=[Depends(verify_api_key)])
async def get_statistics_summary():
    try:
        c_stats = await get_canonical_stats(system_state)
        collection_stats = await get_collection_stats()
        db_size_mb = await get_database_size()
        total_readings = c_stats["total_scans"]
        total_alerts = c_stats["anomalies"]
        days_of_data = total_readings / 17280.0 if total_readings > 0 else 0

        return {
            "status": "OK",
            "summary": {
                "total_readings_collected": total_readings,
                "total_anomalies_detected": total_alerts,
                "total_storage_mb": round(db_size_mb, 2),
                "estimated_days": round(days_of_data, 2),
                "reading_rate": "1 reading / 5.0 seconds",
                "collection_breakdown": collection_stats,
            },
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        print(f"[StatsSummary] Error ({type(e).__name__}): {e}")
        return {"status": "ERROR", "message": "Unable to compute statistics summary", "error": True}