"""Kaggle 2 small models client — Fast Mode ONLY & Internet-Required.

Strictly excludes Kaggle small models from Better / AI Mode heavy pipelines and
requires active internet connectivity (`KAGGLE_REQUIRES_INTERNET=true`).
"""
from __future__ import annotations

import base64
from typing import Any

import httpx

from .config import get_settings

KAGGLE_FAST_ONLY_ERROR = (
    "Kaggle-hosted small NVIDIA models (NVIDIA-Nemotron-3.5-Bolt-E4B & "
    "Llama-3.1-Nemotron-Nano-VL-8B-V1) run ONLY in Fast Mode when internet is connected "
    "and are strictly disabled in AI Mode / Better Mode."
)


class KaggleUnavailable(RuntimeError):
    pass


def is_internet_connected(client: httpx.Client | None = None) -> bool:
    """Verify internet connectivity cleanly using injected HTTP client when supplied or fast probe."""
    s = get_settings()
    probe_target = (s.kaggle_base_url or "https://www.kaggle.com/api/v1").strip().rstrip("/")
    own_client = client is None
    http = client or httpx.Client(timeout=2.5)
    try:
        resp = http.head(probe_target, follow_redirects=True)
        return resp.status_code < 500
    except Exception:
        return False
    finally:
        if own_client:
            http.close()


def kaggle_small_models_status() -> dict[str, Any]:
    s = get_settings()
    configured = bool(s.kaggle_api_key.strip() and s.kaggle_inference_url.strip())
    return {
        "enabled": bool(s.kaggle_small_models_enabled),
        "fast_mode_only": bool(s.kaggle_fast_mode_only),
        "requires_internet": bool(s.kaggle_requires_internet),
        "models": [s.kaggle_small_model_1, s.kaggle_small_model_2],
        "configured": configured,
        "ai_mode_allowed": not bool(s.kaggle_fast_mode_only),
    }


def _select_kaggle_small_model(workflow: str, has_references: bool, model_override: str | None = None) -> str:
    s = get_settings()
    if model_override and model_override.strip() and not model_override.startswith("slot-"):
        return model_override.strip()
    if workflow == "Generate & Motion" and not has_references:
        return s.kaggle_small_model_1 or "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"
    if has_references or workflow in {"Smart Edit & Multi-Ref", "Upscale & Enhance"}:
        return s.kaggle_small_model_2 or "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
    return s.kaggle_small_model_1 or "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"


def is_kaggle_eligible(mode: str, *, client: httpx.Client | None = None) -> tuple[bool, str | None]:
    """Allow Kaggle small models strictly in Fast Mode when internet connectivity is present."""
    s = get_settings()
    if not s.kaggle_small_models_enabled:
        return False, "Kaggle small models are disabled in configuration."
    if s.kaggle_fast_mode_only and mode.strip().title() != "Fast":
        return False, KAGGLE_FAST_ONLY_ERROR
    if not (s.kaggle_api_key.strip() and s.kaggle_inference_url.strip()):
        return False, "KAGGLE_API_KEY and KAGGLE_INFERENCE_URL are not configured."
    if s.kaggle_requires_internet and not is_internet_connected(client=client):
        return False, "Kaggle small models require an active internet connection."
    return True, None


def run_kaggle_small_model(
    prompt: str,
    *,
    mode: str = "Fast",
    workflow: str = "Generate & Motion",
    references: list[bytes] | None = None,
    width: int = 1024,
    height: int = 1024,
    model_override: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run one of the 2 configured Kaggle-hosted NVIDIA models strictly in Fast Mode while online."""
    s = get_settings()
    eligible, reason = is_kaggle_eligible(mode, client=client)
    if not eligible:
        raise KaggleUnavailable(reason or KAGGLE_FAST_ONLY_ERROR)

    endpoint = s.kaggle_inference_url.strip().rstrip("/")
    model_id = _select_kaggle_small_model(workflow, bool(references), model_override=model_override)
    key = s.kaggle_api_key.strip()

    headers: dict[str, str] = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if s.kaggle_username.strip():
        headers["X-Kaggle-Username"] = s.kaggle_username.strip()

    payload: dict[str, Any] = {
        "model": model_id,
        "prompt": prompt,
        "width": int(width),
        "height": int(height),
        "fast_mode_only": True,
    }
    if references:
        payload["image_base64"] = base64.b64encode(references[0]).decode("ascii")

    own_client = client is None
    http = client or httpx.Client(timeout=45.0)
    try:
        resp = http.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        if "image/" in content_type:
            out_bytes = resp.content
        else:
            body = resp.json()
            if body.get("b64_json"):
                out_bytes = base64.b64decode(body["b64_json"])
            elif body.get("image_url"):
                dl = http.get(str(body["image_url"]))
                dl.raise_for_status()
                out_bytes = dl.content
            else:
                raise KaggleUnavailable("Kaggle small model endpoint returned no image output.")
        return out_bytes, {
            "provider": "Kaggle",
            "model": model_id,
            "fast_mode_only": True,
            "online_only": True,
        }
    except KaggleUnavailable:
        raise
    except Exception as exc:
        msg = str(exc)
        if key and key in msg:
            msg = msg.replace(key, "[redacted]")
        raise KaggleUnavailable(f"Kaggle small model failed: {msg}") from exc
    finally:
        if own_client:
            http.close()
