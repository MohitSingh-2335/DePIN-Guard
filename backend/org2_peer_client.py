import os
import time
from typing import Any, Dict, Optional
import requests

from ledger import (
    compute_block_hash,
    make_endorse_message,
    make_merkle_root,
    make_proposal_message,
    verify_signature,
)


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

    def has_cached_status(self) -> bool:
        return self._status_cache is not None

    def _cache_status(self, result: Dict[str, Any], now: float) -> Dict[str, Any]:
        self._status_cache = dict(result)
        self._status_cache_ts = now
        return {**self._status_cache, "cache_age_seconds": 0.0}

    def get_cached_status(self) -> Dict[str, Any]:
        """Return cached Org 2 status and its age without triggering any network or Neon query."""
        if not self.is_configured():
            return {**self._offline_status("FABRIC_GATEWAY_URL not configured"), "cache_age_seconds": None}
        if self._status_cache is None:
            return {"ready": False, "mode": "consortium_2org", "checks": {"gateway": False}, "reason": "not yet probed", "cache_age_seconds": None}
        age = max(0.0, round(time.monotonic() - self._status_cache_ts, 1))
        return {**self._status_cache, "cache_age_seconds": age}

    def _offline_status(self, reason: str, url: str = "") -> Dict[str, Any]:
        # Omit raw gateway URL from cached status exposed on public /health
        return {"ready": False, "mode": "org1_local_chain", "checks": {"gateway": False}, "reason": reason}

    def network_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        url = self.gateway_url()
        if not url:
            return {**self._offline_status("FABRIC_GATEWAY_URL not configured"), "cache_age_seconds": None}
        now = time.monotonic()
        if not force_refresh and self._status_cache is not None and (now - self._status_cache_ts) < self._status_ttl:
            return {**self._status_cache, "cache_age_seconds": max(0.0, round(now - self._status_cache_ts, 1))}
        health_url = f"{url}/health?live=true" if force_refresh else f"{url}/health"
        try:
            res = requests.get(health_url, timeout=self.timeout_seconds)
            if res.status_code == 200:
                data = res.json()
                if data.get("status") == "healthy" and data.get("org_msp") == "MaintenanceMSP":
                    return self._cache_status({
                        "ready": True, "mode": "consortium_2org",
                        "storage_backend": data.get("storage_backend", "unknown"),
                        "mnt_public_key": data.get("mnt_public_key", ""),
                        "remote_blocks": data.get("total_blocks"),
                        "db_queried": data.get("db_queried", False),
                        "checks": {"gateway": True},
                    }, now)
            return self._cache_status(self._offline_status(f"peer returned HTTP {res.status_code}"), now)
        except Exception as exc:
            print(f"[ConsortiumClient] Peer status probe failed ({type(exc).__name__})")
            return self._cache_status(self._offline_status("peer unreachable"), now)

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
        expected_index: Optional[int] = None,
        expected_prev_hash: Optional[str] = None,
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

            remote_idx = int(data["index"])
            remote_prev_hash = str(data["prev_hash"])
            if expected_index is not None and remote_idx != int(expected_index):
                return {"status": "error", "error": f"Org 2 block index mismatch: expected {expected_index}, got {remote_idx}"}
            if expected_prev_hash is not None and remote_prev_hash != str(expected_prev_hash):
                return {"status": "error", "error": f"Org 2 prev_hash mismatch at block #{remote_idx}"}

            remote_rec = str(data.get("record_id", "")).strip().lower()
            if remote_rec and remote_rec != str(record_id).strip().lower():
                return {"status": "error", "error": f"Org 2 record_id mismatch at block #{remote_idx}"}

            expected_merkle = make_merkle_root(device_id, payload_hash, anomaly_score)
            remote_merkle = str(data.get("merkle_root", "")).strip().lower()
            if remote_merkle != expected_merkle:
                return {"status": "error", "error": f"Org 2 merkle_root digest mismatch at block #{remote_idx}"}

            mnt_sig = str(data.get("mnt_signature", "")).strip()
            proposal_msg = make_proposal_message(
                record_id, device_id, payload_hash, is_anomaly, anomaly_score, threshold, timestamp
            )
            endorse_msg = make_endorse_message(proposal_msg, remote_idx, remote_prev_hash)
            if not verify_signature(remote_pub, endorse_msg, mnt_sig):
                return {"status": "error", "error": "Invalid MaintenanceMSP endorsement signature"}

            expected_block_hash = compute_block_hash(
                remote_idx, remote_prev_hash, expected_merkle, payload_hash, timestamp, mfr_signature, mnt_sig
            )
            if str(data.get("hash", "")).strip().lower() != expected_block_hash:
                return {"status": "error", "error": f"Org 2 returned forged block_hash at block #{remote_idx}"}

            return {"status": "committed", "block": data}
        except Exception as exc:
            return {"status": "offline", "error": str(exc)}

    def fetch_remote_blocks(self, limit: int = 500, ascending: bool = True, min_index: int = 0) -> Optional[Dict[str, Any]]:
        url = self.gateway_url()
        if not url:
            return None
        try:
            params = {
                "limit": max(1, min(int(limit), 5000)),
                "order": "asc" if ascending else "desc",
                "min_index": max(0, int(min_index)),
            }
            res = requests.get(f"{url}/api/blocks", params=params, timeout=self.timeout_seconds)
            return res.json() if res.status_code == 200 else None
        except Exception:
            return None

    def fetch_all_remote_blocks(self, batch_size: int = 1000, max_pages: int = 20) -> Optional[Dict[str, Any]]:
        """Fetch Org 2 blocks in ascending index order across pages to avoid window truncation."""
        all_blocks: list = []
        min_index = 0
        total_blocks = 0
        storage_backend = "unknown"

        for _ in range(max_pages):
            page = self.fetch_remote_blocks(limit=batch_size, ascending=True, min_index=min_index)
            if not page or not isinstance(page.get("blocks"), list):
                return None if not all_blocks else {
                    "blocks": all_blocks,
                    "total_blocks": total_blocks,
                    "storage_backend": storage_backend,
                    "incomplete": True,
                }
            total_blocks = int(page.get("total_blocks", total_blocks))
            storage_backend = page.get("storage_backend", storage_backend)
            rows = page["blocks"]
            if not rows:
                break
            all_blocks.extend(rows)
            last_idx = int(rows[-1]["index"])
            if len(rows) < batch_size or len(all_blocks) >= total_blocks:
                return {
                    "blocks": all_blocks,
                    "total_blocks": total_blocks,
                    "storage_backend": storage_backend,
                    "incomplete": False,
                }
            min_index = last_idx + 1

        return {
            "blocks": all_blocks,
            "total_blocks": total_blocks,
            "storage_backend": storage_backend,
            "incomplete": len(all_blocks) < total_blocks,
        }

    def check_reset_preflight(self) -> Dict[str, Any]:
        url = self.gateway_url()
        if not url:
            return {"status": "unconfigured", "reset_enabled": True}
        try:
            res = requests.get(f"{url}/api/network-status", timeout=self.timeout_seconds)
            if res.status_code != 200:
                return {"status": "error", "http_status": res.status_code, "reset_enabled": False, "error": res.text[:200]}
            data = res.json()
            return {"status": "ok", "reset_enabled": bool(data.get("reset_enabled", False))}
        except Exception as exc:
            return {"status": "offline", "reset_enabled": False, "error": str(exc)}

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
