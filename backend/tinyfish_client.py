"""Optional TinyFish creative reference lookup (offline-safe)."""
from __future__ import annotations

import httpx

from .config import get_settings


def search_reference_sync(query: str, client: httpx.Client | None = None) -> dict:
    s = get_settings()
    if not s.tinyfish_api_key.strip() or not s.tinyfish_base_url.strip():
        return {"available": False, "offline": True, "results": []}

    base = s.tinyfish_base_url.strip().rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=10.0)
    try:
        resp = http.post(
            f"{base}/search",
            headers={"Authorization": f"Bearer {s.tinyfish_api_key.strip()}", "Content-Type": "application/json"},
            json={"query": query, "limit": 3},
        )
        if 200 <= resp.status_code < 300:
            data = resp.json()
            results = data.get("results") or data.get("items") or []
            return {"available": True, "offline": False, "results": results}
        return {"available": False, "offline": False, "results": [], "status_code": resp.status_code}
    except Exception:
        return {"available": False, "offline": True, "results": []}
    finally:
        if own_client:
            http.close()


async def search_reference(query: str):
    return search_reference_sync(query)
