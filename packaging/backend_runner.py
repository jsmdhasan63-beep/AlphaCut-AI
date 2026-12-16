"""Headless PyInstaller entrypoint for the AlphaCut AI Studio FastAPI backend."""
from __future__ import annotations

import io
import os
from pathlib import Path
import socket
import sys

if sys.stdout is None:
    sys.stdout = io.StringIO()
if sys.stderr is None:
    sys.stderr = io.StringIO()

# Ensure bundled root is importable when frozen or invoked directly.
_HERE = Path(__file__).resolve()
_ROOT = _HERE.parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import uvicorn  # noqa: E402

from backend.config import ensure_user_env_file, get_settings  # noqa: E402
from backend.main import app  # noqa: E402


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def main() -> int:
    ensure_user_env_file()
    settings = get_settings()
    host = settings.host or "127.0.0.1"
    port = int(settings.port or 49152)
    if _port_open(host, port):
        return 0
    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
