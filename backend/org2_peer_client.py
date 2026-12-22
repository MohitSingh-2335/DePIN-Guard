import os
import time
from typing import Any, Dict, Optional
import requests

from ledger import make_endorse_message, make_proposal_message, verify_signature


class ConsortiumClient:
    """HTTP client coordinating Org 1 (ManufacturerMSP) with Org 2 (MaintenanceMSP) peer."""

    def __init__(self):
        self.timeout_seconds = float(os.getenv("FABRIC_GATEWAY_TIMEOUT", "6.0"))
        self._status_cache: Optional[Dict[str, Any]] = None
        self._status_cache_ts: float = 0.0
        self._status_ttl: float = float(os.getenv("FABRIC_STATUS_CACHE_SECONDS", "300.0"))

    def gateway_url(self) -> str:
        return os.getenv("FABRIC_GATEWAY_URL", "").strip().rstrip("/")

    def pinned_mnt_public_key(self) -> str:
        return os.getenv("MAINTENANCE_PUBLIC_KEY", "").strip().lower()

    def is_configured(self) -> bool:
        return bool(self.gateway_url())

    def _cache_status(self, result: Dict[str, Any], now: float) -> Dict[str, Any]:
        self._status_cache = result
        self._status_cache_ts = now
        return result

    def _offline_status(self, reason: str, url: str = "") -> Dict[str, Any]:
        out = {"ready": False, "mode": "org1_local_chain", "checks": {"gateway": False}, "reason": reason}
        if url:
            out["url"] = url
        return out

    def network_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        url = self.gateway_url()
        if not url:
            return self._offline_status("FABRIC_GATEWAY_URL not configured")
        now = time.monotonic()
        if not force_refresh and self._status_cache is not None and (now - self._status_cache_ts) < self._status_ttl:
            return self._status_cache
        health_url = f"{url}/health?live=true" if force_refresh else f"{url}/health"
        try:
            res = requests.get(health_url, timeout=self.timeout_seconds)
            if res.status_code == 200:
                data = res.json()
                if data.get("status") == "healthy" and data.get("org_msp") == "MaintenanceMSP":
                    return self._cache_status({
                        "ready": True, "mode": "consortium_2org", "url": url,
                        "storage_backend": data.get("storage_backend", "unknown"),
                        "mnt_public_key": data.get("mnt_public_key", ""),
                        "remote_blocks": data.get("total_blocks"),
                        "db_queried": data.get("db_queried", False),
                        "checks": {"gateway": True},
                    }, now)
            return self._cache_status(self._offline_status(f"Gateway /health returned HTTP {res.status_code}", url), now)
        except Exception as exc:
            return self._cache_status(self._offline_status(str(exc), url), now)

    def endorse_and_commit(
        self,
        record_id: str,
        device_id: str,
        payload_hash: str,
        is_anomaly: bool,
        anomaly_score: float,
        threshold: float,
        timestamp: str,
        mfr_signature: str,
        mfr_public_key: str,
        asset_type: str = "Industrial Machine",
    ) -> Dict[str, Any]:
        url = self.gateway_url()
        if not url:
            return {"status": "unconfigured"}

        payload = {
            "record_id": record_id, "device_id": device_id, "asset_type": asset_type,
            "payload_hash": payload_hash, "is_anomaly": bool(is_anomaly),
            "anomaly_score": float(anomaly_score), "threshold": float(threshold),
            "timestamp": timestamp, "mfr_signature": mfr_signature, "mfr_public_key": mfr_public_key,
        }
        try:
            res = requests.post(f"{url}/api/endorse-and-commit", json=payload, timeout=self.timeout_seconds)
            if res.status_code != 200:
                return {"status": "error", "http_status": res.status_code, "error": res.text[:200]}

            data = res.json()
            remote_pub = str(data.get("mnt_public_key", "")).strip().lower()
            pinned_pub = self.pinned_mnt_public_key()
            if pinned_pub and remote_pub != pinned_pub:
                return {"status": "error", "error": "Gateway MaintenanceMSP public key mismatch"}

            proposal_msg = make_proposal_message(
                record_id, device_id, payload_hash, is_anomaly, anomaly_score, threshold, timestamp
            )
            endorse_msg = make_endorse_message(proposal_msg, int(data["index"]), str(data["prev_hash"]))
            if not verify_signature(remote_pub, endorse_msg, str(data.get("mnt_signature", ""))):
                return {"status": "error", "error": "Invalid MaintenanceMSP endorsement signature"}

            return {"status": "committed", "block": data}
        except Exception as exc:
            return {"status": "offline", "error": str(exc)}

    def fetch_remote_blocks(self, limit: int = 500) -> Optional[Dict[str, Any]]:
        url = self.gateway_url()
        if not url:
            return None
        try:
            res = requests.get(f"{url}/api/blocks", params={"limit": limit}, timeout=self.timeout_seconds)
            return res.json() if res.status_code == 200 else None
        except Exception:
            return None

    def reset_remote(self, api_key: str) -> Dict[str, Any]:
        url = self.gateway_url()
        if not url:
            return {"status": "unconfigured"}
        try:
            res = requests.post(f"{url}/api/reset", headers={"X-API-Key": api_key}, timeout=self.timeout_seconds)
            return res.json() if res.status_code == 200 else {"status": "error", "http_status": res.status_code, "error": res.text[:200]}
        except Exception as exc:
            return {"status": "offline", "error": str(exc)}


fabric_client = ConsortiumClient()
