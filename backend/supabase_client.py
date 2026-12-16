"""Supabase Storage & S3-compatible client with 50 MB limit and 6-hour post-download cleanup."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from threading import RLock
import time
from typing import Any
from urllib.parse import urlparse
import uuid

import httpx

from .config import get_app_data_dir, get_settings

DATA_DIR = (
    (get_app_data_dir() / "data")
    if getattr(sys, "frozen", False)
    else (Path(__file__).resolve().parents[1] / "backend" / "data")
)
TRACKING_FILE = DATA_DIR / "cloud_downloads.json"
_REGISTRY_LOCK = RLock()

ALLOWED_BUCKET_MIMES = [
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "video/mp4",
    "video/quicktime",
    "video/webm",
]


class CloudStorageError(RuntimeError):
    pass


class CloudStorageLimitError(ValueError):
    pass


def derive_s3_endpoint(supabase_url: str, configured_endpoint: str = "") -> str:
    """Resolve the Supabase S3-compatible protocol endpoint URL."""
    explicit = configured_endpoint.strip().rstrip("/")
    if explicit:
        return explicit if explicit.endswith("/storage/v1/s3") else f"{explicit}/storage/v1/s3"
    url = supabase_url.strip().rstrip("/")
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.netloc
    if host.endswith(".supabase.co") and ".storage." not in host:
        ref = host.split(".", 1)[0]
        return f"{parsed.scheme or 'https'}://{ref}.storage.supabase.co/storage/v1/s3"
    return f"{url}/storage/v1/s3"


def _auth_key() -> str:
    s = get_settings()
    return (s.supabase_service_role_key or s.supabase_anon_key).strip()


def _storage_headers(content_type: str | None = None) -> dict[str, str]:
    key = _auth_key()
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def sync_status() -> dict[str, Any]:
    s = get_settings()
    configured = bool(s.supabase_url.strip() and _auth_key())
    return {
        "enabled": configured,
        "mode": "cloud-ready" if configured else "local-only",
        "bucket": s.supabase_bucket,
        "s3_endpoint": derive_s3_endpoint(s.supabase_url, s.supabase_s3_endpoint),
        "s3_configured": bool(s.supabase_s3_access_key_id and s.supabase_s3_secret_access_key),
        "max_cloud_file_bytes": s.max_cloud_file_bytes,
        "post_download_delete_hours": s.download_delete_hours,
    }


def validate_cloud_file_size(size_bytes: int) -> None:
    """Strictly enforce the 50 MB maximum per-file limit for cloud staging/uploads."""
    limit = get_settings().max_cloud_file_bytes
    if size_bytes <= 0:
        raise CloudStorageError("Cannot upload an empty file to cloud storage.")
    if size_bytes > limit:
        raise CloudStorageLimitError("Cloud storage file size exceeds the 50 MB limit.")


def _safe_filename(filename: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename or "asset.bin").name).strip("._")
    return cleaned or "asset.bin"


def _load_records() -> list[dict[str, Any]]:
    TRACKING_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not TRACKING_FILE.is_file():
        return []
    try:
        data = json.loads(TRACKING_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_records(records: list[dict[str, Any]]) -> None:
    TRACKING_FILE.parent.mkdir(parents=True, exist_ok=True)
    TRACKING_FILE.write_text(json.dumps(records, indent=2), encoding="utf-8")


def list_tracked_cloud_objects() -> list[dict[str, Any]]:
    with _REGISTRY_LOCK:
        return [dict(item) for item in _load_records()]


def ensure_bucket_exists(
    bucket: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Ensure the target Supabase Storage bucket exists with the 50 MB file_size_limit."""
    s = get_settings()
    target = (bucket or s.supabase_bucket or "alphacut-outputs").strip()
    key = _auth_key()
    base = s.supabase_url.strip().rstrip("/")
    if not base or not key:
        return {"ok": False, "configured": False, "mode": "local-only", "bucket": target}

    own_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        get_resp = http.get(f"{base}/storage/v1/bucket/{target}", headers=_storage_headers())
        if get_resp.status_code == 200:
            body = get_resp.json()
            return {
                "ok": True,
                "configured": True,
                "bucket": target,
                "created": False,
                "file_size_limit": body.get("file_size_limit", s.max_cloud_file_bytes),
            }
        if get_resp.status_code in {400, 404}:
            create_payload = {
                "id": target,
                "name": target,
                "public": False,
                "file_size_limit": s.max_cloud_file_bytes,
                "allowed_mime_types": ALLOWED_BUCKET_MIMES,
            }
            create_resp = http.post(
                f"{base}/storage/v1/bucket",
                headers=_storage_headers("application/json"),
                json=create_payload,
            )
            if create_resp.status_code in {200, 201, 409}:
                return {
                    "ok": True,
                    "configured": True,
                    "bucket": target,
                    "created": create_resp.status_code != 409,
                    "file_size_limit": s.max_cloud_file_bytes,
                }
            raise CloudStorageError(f"Bucket creation failed ({create_resp.status_code}).")
        raise CloudStorageError(f"Bucket inspection failed ({get_resp.status_code}).")
    except CloudStorageError:
        raise
    except Exception as exc:
        return {"ok": False, "configured": True, "mode": "local-only", "bucket": target, "error": str(exc)}
    finally:
        if own_client:
            http.close()


def upload_cloud_file(
    file_bytes: bytes,
    filename: str,
    *,
    content_type: str = "image/png",
    purpose: str = "ai-mode",
    local_filename: str | None = None,
    bucket: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Upload an online-mode file (<= 50 MB) to Supabase Storage and register 6h cleanup tracking."""
    validate_cloud_file_size(len(file_bytes))
    s = get_settings()
    target = (bucket or s.supabase_bucket or "alphacut-outputs").strip()
    key = _auth_key()
    base = s.supabase_url.strip().rstrip("/")
    if not base or not key:
        return {
            "uploaded": False,
            "mode": "local-only",
            "fallback": True,
            "bucket": target,
            "size_bytes": len(file_bytes),
        }

    safe_name = _safe_filename(filename)
    object_path = f"{purpose}/{uuid.uuid4().hex}_{safe_name}"
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        bucket_info = ensure_bucket_exists(target, client=http)
        if not bucket_info.get("ok"):
            return {
                "uploaded": False,
                "mode": "local-only",
                "fallback": True,
                "bucket": target,
                "size_bytes": len(file_bytes),
                "error": bucket_info.get("error", "Bucket unavailable"),
            }

        up_headers = _storage_headers(content_type)
        up_headers["x-upsert"] = "true"
        up_resp = http.post(
            f"{base}/storage/v1/object/{target}/{object_path}",
            headers=up_headers,
            content=file_bytes,
        )
        if up_resp.status_code >= 400:
            raise CloudStorageError(f"Supabase upload failed ({up_resp.status_code}).")

        signed_url = None
        ttl_seconds = max(3600, s.download_delete_hours * 3600)
        sign_resp = http.post(
            f"{base}/storage/v1/object/sign/{target}/{object_path}",
            headers=_storage_headers("application/json"),
            json={"expiresIn": ttl_seconds},
        )
        if 200 <= sign_resp.status_code < 300:
            raw_signed = sign_resp.json().get("signedURL") or sign_resp.json().get("signedUrl")
            if raw_signed:
                signed_url = f"{base}/storage/v1{raw_signed}" if str(raw_signed).startswith("/") else str(raw_signed)

        now = time.time()
        entry = {
            "id": uuid.uuid4().hex,
            "bucket": target,
            "object_path": object_path,
            "local_filename": local_filename,
            "purpose": purpose,
            "content_type": content_type,
            "size_bytes": len(file_bytes),
            "uploaded_at": now,
            "downloaded_at": None,
            "delete_after_hours": s.download_delete_hours,
            "s3_uri": f"s3://{target}/{object_path}",
        }
        with _REGISTRY_LOCK:
            records = _load_records()
            records.append(entry)
            _save_records(records)

        return {
            "uploaded": True,
            "mode": "cloud-ready",
            "fallback": False,
            "id": entry["id"],
            "bucket": target,
            "object_path": object_path,
            "s3_uri": entry["s3_uri"],
            "signed_url": signed_url,
            "size_bytes": len(file_bytes),
            "delete_after_download_hours": s.download_delete_hours,
        }
    except CloudStorageError:
        raise
    except Exception as exc:
        return {
            "uploaded": False,
            "mode": "local-only",
            "fallback": True,
            "bucket": target,
            "size_bytes": len(file_bytes),
            "error": str(exc),
        }
    finally:
        if own_client:
            http.close()


def record_download(identifier: str, downloaded_at: float | None = None) -> dict[str, Any] | None:
    """Stamp `downloaded_at` so the cloud object is auto-deleted 6 hours after download."""
    if not identifier:
        return None
    ts = float(downloaded_at if downloaded_at is not None else time.time())
    with _REGISTRY_LOCK:
        records = _load_records()
        matched: dict[str, Any] | None = None
        for rec in records:
            if identifier in {rec.get("local_filename"), rec.get("object_path"), rec.get("id")}:
                if rec.get("downloaded_at") is None or downloaded_at is not None:
                    rec["downloaded_at"] = ts
                rec["delete_at"] = float(rec["downloaded_at"]) + rec.get("delete_after_hours", get_settings().download_delete_hours) * 3600.0
                matched = dict(rec)
        if matched is not None:
            _save_records(records)
        return matched


def delete_cloud_object(
    bucket: str,
    object_path: str,
    client: httpx.Client | None = None,
) -> bool:
    """Remove an object from Supabase Storage using the REST batch object removal endpoint."""
    s = get_settings()
    base = s.supabase_url.strip().rstrip("/")
    key = _auth_key()
    if not base or not key:
        return True

    own_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        resp = http.request(
            "DELETE",
            f"{base}/storage/v1/object/{bucket}",
            headers=_storage_headers("application/json"),
            json={"prefixes": [object_path]},
        )
        if 200 <= resp.status_code < 300 or resp.status_code == 404:
            return True
        fallback_resp = http.delete(
            f"{base}/storage/v1/object/{bucket}/{object_path}",
            headers=_storage_headers(),
        )
        return 200 <= fallback_resp.status_code < 300 or fallback_resp.status_code == 404
    except Exception:
        return False
    finally:
        if own_client:
            http.close()


def cleanup_expired_cloud_downloads(
    delete_after_hours: float | None = None,
    *,
    now: float | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Delete cloud objects (and any matching local cache) 6 hours after download."""
    s = get_settings()
    hours = float(delete_after_hours if delete_after_hours is not None else s.download_delete_hours)
    cutoff_seconds = hours * 3600.0
    current = float(now if now is not None else time.time())

    with _REGISTRY_LOCK:
        records = _load_records()
        if not records:
            return {"checked": 0, "deleted": 0, "deleted_objects": [], "remaining": 0, "delete_after_hours": hours}

        remaining: list[dict[str, Any]] = []
        deleted_objects: list[str] = []
        failed = 0

        for rec in records:
            dl_ts = rec.get("downloaded_at")
            if dl_ts is None or (current - float(dl_ts)) < cutoff_seconds:
                remaining.append(rec)
                continue

            removed = delete_cloud_object(str(rec["bucket"]), str(rec["object_path"]), client=client)
            if removed:
                local_name = rec.get("local_filename")
                if local_name:
                    (DATA_DIR / Path(str(local_name)).name).unlink(missing_ok=True)
                deleted_objects.append(str(rec["object_path"]))
            else:
                failed += 1
                remaining.append(rec)

        _save_records(remaining)

    return {
        "checked": len(records),
        "deleted": len(deleted_objects),
        "failed": failed,
        "deleted_objects": deleted_objects,
        "remaining": len(remaining),
        "delete_after_hours": hours,
    }


def record_job(
    job_type: str,
    mode: str,
    provider: str,
    status: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record optional job telemetry to Supabase REST with silent local-only fallback."""
    s = get_settings()
    api_key = _auth_key()
    base = s.supabase_url.strip().rstrip("/")
    if not base or not api_key:
        return {"recorded": False, "mode": "local-only", "fallback": True}

    endpoint = f"{base}/rest/v1/alphacut_jobs"
    headers = _storage_headers("application/json")
    headers["Prefer"] = "return=minimal"
    payload = {
        "job_type": job_type,
        "mode": mode,
        "provider": provider,
        "status": status,
        "metadata": metadata or {},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        with httpx.Client(timeout=2.5) as client:
            resp = client.post(endpoint, headers=headers, json=payload)
            if 200 <= resp.status_code < 300:
                return {"recorded": True, "mode": "cloud-ready", "fallback": False}
    except Exception:
        pass
    return {"recorded": False, "mode": "local-only", "fallback": True}
