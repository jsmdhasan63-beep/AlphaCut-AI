"""Fail-closed NLE bridge authentication and adapter boundary."""
from __future__ import annotations

import hmac
import secrets
import time
from threading import RLock
from fastapi import Request
from .config import get_settings

VALID_HOSTS = {"resolve", "premiere", "ae", "capcut"}
AVAILABLE_TRACKS = [f"V{i}" for i in range(1, 7)]
SESSION_TTL_SECONDS = 60 * 60
_sessions: dict[str, tuple[str, float]] = {}
_lock = RLock()


def _trusted_host(request: Request) -> tuple[bool, str | None]:
    host = request.query_params.get("bridge", "").lower()
    supplied = request.query_params.get("bridge_token", "")
    expected = get_settings().bridge_shared_token
    trusted = bool(expected and supplied and hmac.compare_digest(supplied, expected))
    return host in VALID_HOSTS and trusted, host if host in VALID_HOSTS else None


def bridge_context(request: Request) -> dict:
    """Check launch credentials only; a valid host string alone is never trusted."""
    active, host = _trusted_host(request)
    return {
        "active": active,
        "host": host if active else None,
        "available_tracks": AVAILABLE_TRACKS.copy() if active else [],
        "adapter_available": False,
    }


def create_bridge_session(request: Request) -> dict:
    active, host = _trusted_host(request)
    if not active or host is None:
        return {"active": False, "host": None, "session_id": None, "available_tracks": [], "adapter_available": False}
    session_id = secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for key, (_, expires) in list(_sessions.items()):
            if expires <= now:
                _sessions.pop(key, None)
        _sessions[session_id] = (host, now + SESSION_TTL_SECONDS)
    return {
        "active": True,
        "host": host,
        "session_id": session_id,
        "available_tracks": AVAILABLE_TRACKS.copy(),
        "adapter_available": False,
    }


def verified_session(request: Request) -> dict | None:
    session_id = request.headers.get("X-Bridge-Session", "")
    if not session_id:
        return None
    with _lock:
        record = _sessions.get(session_id)
        if not record:
            return None
        host, expires = record
        if expires <= time.monotonic():
            _sessions.pop(session_id, None)
            return None
    # The browser/app's launch context must still carry valid host credentials.
    active, query_host = _trusted_host(request)
    if not active or query_host != host:
        return None
    return {"active": True, "host": host, "session_id": session_id}


def insert_asset(host: str, asset_path: str, track: str) -> dict:
    """Adapter contract. No host adapter ships in this build, so fail closed."""
    if host not in VALID_HOSTS:
        raise RuntimeError("Unsupported NLE host.")
    if track not in AVAILABLE_TRACKS:
        raise ValueError("Choose a valid timeline track (V1–V6).")
    # Never report success or silently stage a fake timeline insertion.
    raise NotImplementedError(
        f"The {host} timeline adapter is not installed. The processed asset was not inserted and no timeline change was made."
    )
