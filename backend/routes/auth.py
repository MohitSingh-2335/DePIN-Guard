import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
import bcrypt
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Depends, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from slowapi import Limiter
from slowapi.util import get_remote_address

try:
    from pymongo.errors import DuplicateKeyError
except ImportError:
    DuplicateKeyError = None

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
load_dotenv(os.path.join(ROOT_DIR, ".env"))

try:
    import database as db_module
except ImportError:
    from backend import database as db_module

router = APIRouter(tags=["Authentication"])
bearer_scheme = HTTPBearer(auto_error=True)
optional_bearer_scheme = HTTPBearer(auto_error=False)
limiter = Limiter(key_func=get_remote_address)

SECRET_KEY = os.getenv("JWT_SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError("JWT_SECRET_KEY must be set in .env")

ACCESS_TOKEN_EXPIRE_MINUTES = 60
REFRESH_TOKEN_EXPIRE_HOURS = 24
MAX_BCRYPT_PASSWORD_BYTES = 72

DEMO_USER_EMAIL = "demo@depinguard.local"
DEMO_USER_NAME = "Demo Reviewer"
DEMO_USER_ROLE = "demo"
DEMO_ACCESS_TOKEN_EXPIRE_MINUTES = 30
DEMO_ALLOWED_GET_PATHS = frozenset({
    "/api/dashboard",
    "/api/ai-analysis",
    "/api/history",
    "/api/history/all",
    "/api/blockchain",
    "/api/fraud-alerts",
})

fallback_users = {}


def is_public_signup_enabled() -> bool:
    raw = os.getenv("ALLOW_PUBLIC_SIGNUP")
    if raw is None or not raw.strip():
        return False
    return raw.strip().lower() in ("true", "1", "yes")


def is_demo_login_enabled() -> bool:
    raw = os.getenv("ALLOW_DEMO_LOGIN")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in ("false", "0", "no")


def _is_dev_mode() -> bool:
    return os.getenv("APP_ENV", "production").strip().lower() == "dev"


def _require_db_or_dev_fallback():
    mongo_db = db_module.db
    if mongo_db is None and not _is_dev_mode():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account database unavailable",
        )
    return mongo_db


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _validate_email_format(email_clean: str) -> None:
    if not email_clean or "@" not in email_clean or any(ch.isspace() for ch in email_clean):
        raise HTTPException(status_code=400, detail="Invalid email format")
    local, _, domain = email_clean.partition("@")
    if not local or not domain or "@" in domain:
        raise HTTPException(status_code=400, detail="Invalid email format")


def _validate_password_bytes(password: str, min_chars: Optional[int] = 8, label: str = "Password") -> None:
    if min_chars is not None and len(password) < min_chars:
        raise HTTPException(status_code=400, detail=f"{label} must be at least {min_chars} characters")
    if len(password.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"{label} must not exceed {MAX_BCRYPT_PASSWORD_BYTES} UTF-8 bytes",
        )


def _is_duplicate_key_error(exc: Exception) -> bool:
    return DuplicateKeyError is not None and isinstance(exc, DuplicateKeyError)


class UserSignup(BaseModel):
    email: str
    password: str
    full_name: Optional[str] = None
    phone: Optional[str] = None


class UserLogin(BaseModel):
    email: str
    password: str


class ProfileUpdate(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    bio: Optional[str] = None
    email_notifications: Optional[bool] = None
    sms_notifications: Optional[bool] = None
    alert_notifications: Optional[bool] = None
    auto_refresh: Optional[bool] = None
    refresh_interval: Optional[str] = None
    data_retention: Optional[str] = None
    theme: Optional[str] = None
    language: Optional[str] = None


def hash_password(password: str) -> str:
    pw_bytes = password.encode("utf-8")
    if len(pw_bytes) > MAX_BCRYPT_PASSWORD_BYTES:
        raise ValueError(f"Password must not exceed {MAX_BCRYPT_PASSWORD_BYTES} UTF-8 bytes")
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(pw_bytes, salt).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    pw_bytes = password.encode("utf-8")
    if len(pw_bytes) > MAX_BCRYPT_PASSWORD_BYTES:
        return False
    password_hash_bytes = password_hash.encode("utf-8") if isinstance(password_hash, str) else password_hash
    if not password_hash_bytes:
        return False
    try:
        return bcrypt.checkpw(pw_bytes, password_hash_bytes)
    except ValueError:
        return False


def create_access_token(
    email: str,
    expires_delta: Optional[timedelta] = None,
    token_version: int = 0,
    account_id: Optional[str] = None,
    role: Optional[str] = None,
) -> str:
    delta = expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    expire = datetime.now(timezone.utc) + delta
    payload = {
        "sub": _normalize_email(email),
        "type": "access",
        "ver": int(token_version),
        "exp": expire,
    }
    if account_id is not None:
        payload["aid"] = str(account_id)
    if role is not None:
        payload["role"] = str(role).strip().lower()
    return jwt.encode(payload, SECRET_KEY, algorithm="HS256")


def create_refresh_token(email: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(hours=REFRESH_TOKEN_EXPIRE_HOURS)
    payload = {"sub": _normalize_email(email), "type": "refresh", "exp": expire}
    return jwt.encode(payload, SECRET_KEY, algorithm="HS256")


def verify_access_token_payload(token: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=["HS256"],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

    if payload.get("type") != "access" or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Access token required")
    return payload


def verify_jwt_token(token: str) -> str:
    return verify_access_token_payload(token)["sub"]


async def get_user_record(email: str) -> Optional[dict]:
    email_clean = _normalize_email(email)
    mongo_db = _require_db_or_dev_fallback()
    if mongo_db is not None:
        try:
            return await mongo_db["users"].find_one({"email": email_clean})
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    return fallback_users.get(email_clean)


async def get_user_role(email: str) -> str:
    db_user = await get_user_record(email)
    if not db_user:
        return ""
    return str(db_user.get("role", "user")).strip().lower()


def _parse_token_version(raw_value, missing: bool = False, detail: str = "Invalid account session state") -> int:
    if missing:
        return 0
    if isinstance(raw_value, bool) or not isinstance(raw_value, int) or raw_value < 0:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)
    return raw_value


def is_demo_bearer_token(auth_header: str) -> bool:
    """Return True only when Authorization holds a valid signed demo access token."""
    if not auth_header or not auth_header.startswith("Bearer "):
        return False
    token = auth_header.split(" ", 1)[1].strip()
    if not token:
        return False
    try:
        payload = verify_access_token_payload(token)
    except Exception:
        return False
    return (
        _normalize_email(str(payload.get("sub", ""))) == DEMO_USER_EMAIL
        and str(payload.get("role", "")).strip().lower() == DEMO_USER_ROLE
    )


async def validate_active_access_token(token: str) -> dict:
    payload = verify_access_token_payload(token)
    email_clean = _normalize_email(str(payload["sub"]))
    token_role = str(payload.get("role", "")).strip().lower()
    if email_clean == DEMO_USER_EMAIL and token_role == DEMO_USER_ROLE:
        if not is_demo_login_enabled():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Demo session disabled",
            )
        return {
            "auth": "jwt",
            "user": DEMO_USER_EMAIL,
            "role": DEMO_USER_ROLE,
            "token_version": 0,
            "account_id": "demo",
        }

    db_user = await get_user_record(email_clean)
    if not db_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account not found or session revoked",
        )

    current_ver = _parse_token_version(
        db_user.get("token_version"),
        missing="token_version" not in db_user,
        detail="Invalid account session state",
    )
    token_ver = _parse_token_version(
        payload.get("ver"),
        missing="ver" not in payload,
        detail="Invalid session version",
    )

    if token_ver != current_ver:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session revoked")

    current_aid = db_user.get("account_id")
    token_aid = payload.get("aid")
    if token_aid != current_aid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session revoked")

    role = str(db_user.get("role", "user")).strip().lower()
    return {
        "auth": "jwt",
        "user": email_clean,
        "role": role,
        "token_version": current_ver,
        "account_id": current_aid,
    }


async def require_user_jwt(
    request: Request,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(optional_bearer_scheme),
) -> dict:
    token = None
    if auth and auth.credentials:
        token = auth.credentials
    else:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1].strip()

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer access token required",
        )
    identity = await validate_active_access_token(token)
    if identity.get("role") == DEMO_USER_ROLE:
        normalized_path = request.url.path.rstrip("/") or "/"
        if request.method != "GET" or normalized_path not in DEMO_ALLOWED_GET_PATHS:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Read-only demo mode",
            )
    return identity


async def require_admin_jwt(
    identity: dict = Depends(require_user_jwt),
) -> dict:
    if identity.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin role required",
        )
    return identity


@router.post("/signup")
@router.post("/register")
@limiter.limit("10/minute")
async def signup(request: Request, user: UserSignup):
    if not is_public_signup_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public registration is disabled",
        )

    email_clean = _normalize_email(user.email)
    _validate_email_format(email_clean)
    _validate_password_bytes(user.password, min_chars=8, label="Password")

    full_name = (user.full_name or "").strip() or email_clean.split("@")[0]
    hashed = hash_password(user.password)
    account_id = secrets.token_hex(12)
    new_user = {
        "email": email_clean,
        "password_hash": hashed,
        "full_name": full_name,
        "phone": user.phone,
        "bio": "",
        "role": "user",
        "account_id": account_id,
        "token_version": 0,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "last_login": None,
        "settings": {},
    }

    mongo_db = _require_db_or_dev_fallback()
    if mongo_db is not None:
        if not _is_dev_mode() and not getattr(db_module, "users_email_unique_index_ready", False):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Public registration unavailable until unique email index is verified",
            )
        try:
            existing = await mongo_db["users"].find_one({"email": email_clean})
            if existing:
                raise HTTPException(status_code=409, detail="Email already registered")
            res = await mongo_db["users"].insert_one(new_user)
            user_id = str(res.inserted_id)
        except HTTPException:
            raise
        except Exception as exc:
            if _is_duplicate_key_error(exc):
                raise HTTPException(status_code=409, detail="Email already registered")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        if email_clean in fallback_users:
            raise HTTPException(status_code=409, detail="Email already registered")
        fallback_users[email_clean] = new_user
        user_id = email_clean

    return {
        "message": f"Account created successfully for {full_name}",
        "email": email_clean,
        "user_id": user_id,
    }


@router.post("/demo-login")
@limiter.limit("10/minute")
async def demo_login(request: Request):
    if not is_demo_login_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo login is disabled",
        )
    access_token = create_access_token(
        DEMO_USER_EMAIL,
        expires_delta=timedelta(minutes=DEMO_ACCESS_TOKEN_EXPIRE_MINUTES),
        token_version=0,
        account_id="demo",
        role=DEMO_USER_ROLE,
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": DEMO_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        "user_email": DEMO_USER_EMAIL,
        "full_name": DEMO_USER_NAME,
        "role": DEMO_USER_ROLE,
    }


@router.post("/login")
@limiter.limit("10/minute")
async def login(request: Request, user: UserLogin):
    email_clean = _normalize_email(user.email)
    _validate_password_bytes(user.password, min_chars=None, label="Password")

    mongo_db = _require_db_or_dev_fallback()
    if mongo_db is not None:
        try:
            db_user = await mongo_db["users"].find_one({"email": email_clean})
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        db_user = fallback_users.get(email_clean)

    if not db_user:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    raw_hash = db_user.get("password_hash", "")
    if isinstance(raw_hash, bytes):
        raw_hash = raw_hash.decode("utf-8", errors="ignore")
    if not verify_password(user.password, raw_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    now_iso = datetime.now(timezone.utc).isoformat()
    if mongo_db is not None:
        try:
            await mongo_db["users"].update_one({"_id": db_user["_id"]}, {"$set": {"last_login": now_iso}})
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        db_user["last_login"] = now_iso

    token_version = _parse_token_version(
        db_user.get("token_version"),
        missing="token_version" not in db_user,
        detail="Invalid account session state",
    )
    account_id = db_user.get("account_id")
    access_token = create_access_token(
        email_clean,
        token_version=token_version,
        account_id=account_id,
    )
    refresh_token = create_refresh_token(email_clean)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        "user_email": email_clean,
        "full_name": db_user.get("full_name") or email_clean,
        "role": db_user.get("role", "user"),
    }


@router.get("/profile")
async def get_profile(identity: dict = Depends(require_user_jwt)):
    email = identity["user"]
    mongo_db = _require_db_or_dev_fallback()
    if mongo_db is not None:
        try:
            db_user = await mongo_db["users"].find_one({"email": email})
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        db_user = fallback_users.get(email)

    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")

    return {
        "profile": {
            "email": db_user["email"],
            "full_name": db_user.get("full_name"),
            "phone": db_user.get("phone"),
            "bio": db_user.get("bio", ""),
            "created_at": db_user.get("created_at"),
            "last_login": db_user.get("last_login"),
            "role": db_user.get("role", "user"),
            "settings": db_user.get("settings", {}),
        }
    }


@router.post("/profile")
async def update_profile(update_data: ProfileUpdate, identity: dict = Depends(require_user_jwt)):
    email = identity["user"]
    mongo_db = _require_db_or_dev_fallback()
    if mongo_db is not None:
        try:
            db_user = await mongo_db["users"].find_one({"email": email})
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        db_user = fallback_users.get(email)

    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")

    updates = {}
    if update_data.full_name is not None:
        updates["full_name"] = update_data.full_name
    if update_data.phone is not None:
        updates["phone"] = update_data.phone
    if update_data.bio is not None:
        updates["bio"] = update_data.bio

    settings_updates = {}
    for field in [
        "email_notifications", "sms_notifications", "alert_notifications",
        "auto_refresh", "refresh_interval", "data_retention", "theme", "language"
    ]:
        val = getattr(update_data, field)
        if val is not None:
            settings_updates[field] = val

    if settings_updates:
        current_settings = dict(db_user.get("settings", {}))
        current_settings.update(settings_updates)
        updates["settings"] = current_settings

    if updates:
        if mongo_db is not None:
            try:
                await mongo_db["users"].update_one({"_id": db_user["_id"]}, {"$set": updates})
            except Exception:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Account database unavailable",
                )
        db_user.update(updates)

    return {
        "message": "Profile updated successfully",
        "profile": {
            "email": db_user["email"],
            "full_name": db_user.get("full_name"),
            "phone": db_user.get("phone"),
            "bio": db_user.get("bio", ""),
            "settings": db_user.get("settings", {}),
        },
    }


class ChangePassword(BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
@limiter.limit("10/minute")
async def change_password(
    request: Request,
    data: ChangePassword,
    identity: dict = Depends(require_user_jwt),
):
    email = identity["user"]
    _validate_password_bytes(data.current_password, min_chars=None, label="Current password")
    _validate_password_bytes(data.new_password, min_chars=8, label="New password")

    mongo_db = _require_db_or_dev_fallback()
    if mongo_db is not None:
        try:
            db_user = await mongo_db["users"].find_one({"email": email})
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        db_user = fallback_users.get(email)

    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")

    raw_hash = db_user.get("password_hash", "")
    if isinstance(raw_hash, bytes):
        raw_hash = raw_hash.decode("utf-8", errors="ignore")
    if not verify_password(data.current_password, raw_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    new_hash = hash_password(data.new_password)
    if mongo_db is not None:
        try:
            await mongo_db["users"].update_one(
                {"_id": db_user["_id"]},
                {"$set": {"password_hash": new_hash}, "$inc": {"token_version": 1}},
            )
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        db_user["password_hash"] = new_hash
        db_user["token_version"] = int(db_user.get("token_version", 0)) + 1

    return {"status": "success", "message": "Password updated successfully. Please sign in again."}


@router.delete("/profile")
async def delete_profile(identity: dict = Depends(require_user_jwt)):
    email = identity["user"]
    mongo_db = _require_db_or_dev_fallback()
    if mongo_db is not None:
        try:
            res = await mongo_db["users"].delete_one({"email": email})
            if getattr(res, "deleted_count", 1) == 0:
                raise HTTPException(status_code=404, detail="User not found")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database unavailable",
            )
    else:
        if email not in fallback_users:
            raise HTTPException(status_code=404, detail="User not found")
        fallback_users.pop(email, None)
    return {"status": "success", "message": "Account deleted permanently"}
