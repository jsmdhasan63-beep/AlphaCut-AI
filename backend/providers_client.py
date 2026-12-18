"""Unified multi-model router & smart switcher across Fast Mode and Better Mode.

Mode Defaults & Smart Switch Chains:
- Fast Mode default: Groq -> Leonardo v2 -> OpenAI -> Gemini -> AIML -> Local ONNX (isnet-general-use)
- Better Mode default: Bria AI -> Leonardo v2 -> OpenAI -> Gemini -> AIML -> Groq -> Local ONNX (birefnet-general)
- Image Enhancement: includes Bria AI + all supported providers + on-GPU local enhancement
- Failover: unavailability, rate limits (429), offline state, or missing keys automatically
  smart-switch to the next eligible model/provider, falling back to Local ONNX when an image
  is provided — never fabricating placeholder images.
"""
from __future__ import annotations

from io import BytesIO
import base64
import hashlib
import importlib.util
import os
from pathlib import Path
import sys
from threading import RLock
import time
from typing import Any, Callable
import uuid

import httpx

from .bria_client import BriaUnavailable, enhance_image_bria, remove_background_bria, run_bria_workflow
from .config import get_app_data_dir, get_bundle_root, get_settings, get_user_env_path
from .cutout_engine import (
    MODEL_BY_QUALITY,
    CutoutError,
    composite_rgba,
    decode_image_rgba,
    detect_aspect_ratio_label,
    enhance_image_local,
    frame_to_aspect_ratio,
    process_image_local,
)
from .leonardo_client import (
    LEONARDO_ALL_FAST_MODELS,
    LeonardoUnavailable,
    enhance_aurora_clean,
    generate_better_v2,
    generate_fast_v2,
)
from .kaggle_client import (
    KAGGLE_FAST_ONLY_ERROR,
    KaggleUnavailable,
    is_internet_connected,
    is_kaggle_eligible,
    kaggle_small_models_status,
    run_kaggle_small_model,
)
from .nvidia_local import (
    guide_with_nvidia,
    nvidia_local_status,
    register_model_change_hook,
)
from .supabase_client import (
    DATA_DIR,
    CloudStorageLimitError,
    sync_status,
    upload_cloud_file,
)
from .tinyfish_client import search_reference_sync

FAST_MODE_PROVIDERS = ("groq", "nvidia nim", "leonardo v2", "openai", "gemini", "aiml")
BETTER_MODE_PROVIDERS = ("bria", "nvidia nim", "openrouter", "leonardo v2", "openai", "gemini", "aiml", "groq")
ENHANCEMENT_PROVIDERS = ("bria", "groq", "nvidia nim", "leonardo v2", "openai", "gemini", "aiml", "local onnx")
ALL_SMART_PROVIDERS = (
    "bria",
    "groq",
    "nvidia nim",
    "openrouter",
    "leonardo v2",
    "openai",
    "gemini",
    "aiml",
    "kaggle",
    "nvidia online",
    "nvidia offline",
    "nvidia local",
    "local onnx",
)

DEFAULT_PROVIDER_BY_MODE = {"Fast": "groq", "Better": "bria"}
OPENROUTER_BETTER_ONLY_ERROR = "OpenRouter runs strictly in AI Mode Better tier and cannot be used in Fast mode."


_TRANSIENT_HTTP_STATUSES = {429, 502, 503, 504}
_PROVIDER_ALIAS_HINTS = {
    "auto",
    "groq",
    "bria",
    "openrouter",
    "leonardo v2",
    "openai",
    "gemini",
    "aiml",
    "kaggle",
    "nvidia nim",
    "nvidia local",
    "nvidia online",
    "nvidia offline",
    "local onnx",
    "local gpu",
}


class ProviderUnavailable(RuntimeError):
    pass


def _sanitize_sub_model(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val or val.startswith("slot-") or val.lower() in _PROVIDER_ALIAS_HINTS:
        return ""
    return val


def _extract_http_error_detail(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        resp = exc.response
        try:
            body = resp.json()
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict) and err.get("message"):
                    return f"HTTP {resp.status_code}: {err['message']}"
                for key in ("detail", "message", "error"):
                    if isinstance(body.get(key), str) and body[key].strip():
                        return f"HTTP {resp.status_code}: {body[key].strip()}"
        except Exception:
            pass
        snippet = (resp.text or "").strip()[:180]
        if snippet:
            return f"HTTP {resp.status_code}: {snippet}"
    return str(exc)


def _save_output_asset(raw_bytes: bytes, suffix: str = ".png") -> tuple[str, str]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{suffix}"
    (DATA_DIR / name).write_bytes(raw_bytes)
    return name, f"/api/download/{name}"


def _safe_error(exc: Exception, secret: str) -> str:
    msg = _extract_http_error_detail(exc)
    if secret and secret in msg:
        msg = msg.replace(secret, "[redacted]")
    return msg


def _http_request_with_retry(
    http: httpx.Client,
    method: str,
    url: str,
    *,
    max_attempts: int = 2,
    **kwargs: Any,
) -> httpx.Response:
    """Execute HTTP call with one clean backoff retry on transient 429/5xx or timeouts."""
    is_live_transport = isinstance(getattr(http, "_transport", None), httpx.HTTPTransport)
    last_exc: Exception | None = None
    for attempt in range(max(1, max_attempts)):
        try:
            resp = http.request(method, url, **kwargs)
            if resp.status_code in _TRANSIENT_HTTP_STATUSES and attempt + 1 < max_attempts:
                if is_live_transport:
                    retry_after = 0.45
                    raw_ra = resp.headers.get("retry-after", "")
                    if raw_ra.isdigit():
                        retry_after = min(float(raw_ra), 2.0)
                    time.sleep(retry_after)
                continue
            return resp
        except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            last_exc = exc
            if attempt + 1 < max_attempts:
                if is_live_transport:
                    time.sleep(0.35)
                continue
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("HTTP request aborted without a response.")


def _parse_json_body(resp: httpx.Response, provider_name: str) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception as exc:
        raise ProviderUnavailable(f"{provider_name} returned a non-JSON response ({resp.status_code}).") from exc
    if not isinstance(data, dict):
        raise ProviderUnavailable(f"{provider_name} returned an unexpected JSON shape.")
    return data


def _validate_media_bytes(raw_bytes: bytes, provider_name: str, *, is_video: bool = False) -> bytes:
    if not raw_bytes:
        raise ProviderUnavailable(f"{provider_name} returned empty media bytes.")
    head = raw_bytes[:256].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html", b'{"error"', b'{"detail"')):
        kind = "video" if is_video else "image"
        raise ProviderUnavailable(f"{provider_name} returned invalid {kind} data instead of media bytes.")
    return raw_bytes


def _extract_choice_text(choice: dict[str, Any]) -> str:
    msg = choice.get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [str(part.get("text") or "").strip() for part in content if isinstance(part, dict) and part.get("text")]
        return " ".join(p for p in parts if p).strip()
    return ""


def _stage_online_ai_output(
    out_bytes: bytes,
    filename: str,
    content_type: str,
    purpose: str,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Upload to Supabase Storage ONLY when cloud storage is configured for online AI output."""
    if not sync_status()["enabled"]:
        return {"uploaded": False, "mode": "local-only", "fallback": True}
    try:
        return upload_cloud_file(
            out_bytes,
            filename,
            content_type=content_type,
            purpose=purpose,
            local_filename=filename,
            client=client,
        )
    except CloudStorageLimitError as exc:
        raise ProviderUnavailable(str(exc)) from exc
    except Exception:
        return {"uploaded": False, "mode": "local-only", "fallback": True}


def _normalize_reference_png(raw_bytes: bytes) -> bytes:
    """Decode PNG/JPG/WEBP (including EXIF, LA, P, CMYK, I;16) to canonical RGBA PNG bytes."""
    if not raw_bytes:
        return raw_bytes
    try:
        img, _ = decode_image_rgba(raw_bytes)
        buf = BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return raw_bytes


def _stage_online_references(
    references: list[bytes] | None,
    purpose: str,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Stage AI Mode reference images to Supabase Storage only when cloud storage is enabled."""
    if not references or not sync_status()["enabled"]:
        return []
    staged: list[dict[str, Any]] = []
    for idx, ref_bytes in enumerate(references[:4]):
        try:
            staged.append(
                upload_cloud_file(
                    _normalize_reference_png(ref_bytes),
                    f"ai_ref_{idx}.png",
                    content_type="image/png",
                    purpose=f"{purpose}-ref",
                    client=client,
                )
            )
        except CloudStorageLimitError as exc:
            raise ProviderUnavailable(str(exc)) from exc
        except Exception:
            break
    return staged


def _openai_size(width: int, height: int) -> str:
    if width > height:
        return "1536x1024"
    if height > width:
        return "1024x1536"
    return "1024x1024"


def _run_openai_image(
    prompt: str,
    mode: str = "Fast",
    references: list[bytes] | None = None,
    width: int = 1024,
    height: int = 1024,
    quantity: int = 1,
    model_override: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    s = get_settings()
    key = s.openai_api_key.strip()
    if not key:
        raise ProviderUnavailable("OPENAI_API_KEY is not configured.")
    base = (s.openai_base_url or "https://api.openai.com/v1").strip().rstrip("/")
    chosen = _sanitize_sub_model(model_override)
    model = chosen or (
        (s.openai_better_model or "gpt-image-1") if mode == "Better" else (s.openai_fast_model or "gpt-image-1-mini")
    )
    headers = {"Authorization": f"Bearer {key}"}

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        if references:
            files = [("image[]", (f"ref_{i}.png", _normalize_reference_png(b), "image/png")) for i, b in enumerate(references[:4])]
            resp = _http_request_with_retry(
                http,
                "POST",
                f"{base}/images/edits",
                headers=headers,
                data={"model": model, "prompt": prompt, "n": str(max(1, min(quantity, 4))), "size": _openai_size(width, height)},
                files=files,
            )
        else:
            payload: dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "n": max(1, min(quantity, 4)),
                "size": _openai_size(width, height),
            }
            if mode == "Better":
                payload["quality"] = "high"
            resp = _http_request_with_retry(
                http,
                "POST",
                f"{base}/images/generations",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
        resp.raise_for_status()
        item = (_parse_json_body(resp, "OpenAI").get("data") or [{}])[0]
        if item.get("b64_json"):
            out_bytes = _validate_media_bytes(base64.b64decode(item["b64_json"]), "OpenAI")
        elif item.get("url"):
            dl = _http_request_with_retry(http, "GET", str(item["url"]))
            dl.raise_for_status()
            out_bytes = _validate_media_bytes(dl.content, "OpenAI")
        else:
            raise ProviderUnavailable("OpenAI returned no image payload.")
        return out_bytes, {"provider": "OpenAI", "model": model}
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"OpenAI ({mode}) failed: {_safe_error(exc, key)}") from exc
    finally:
        if own_client:
            http.close()


def _run_gemini_image(
    prompt: str,
    mode: str = "Fast",
    references: list[bytes] | None = None,
    model_override: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    s = get_settings()
    key = s.gemini_api_key.strip()
    if not key:
        raise ProviderUnavailable("GEMINI_API_KEY is not configured.")
    base = (s.gemini_base_url or "https://generativelanguage.googleapis.com/v1beta").strip().rstrip("/")
    chosen = _sanitize_sub_model(model_override)
    model = chosen or (
        (s.gemini_better_model or "gemini-2.5-flash-image") if mode == "Better" else (s.gemini_fast_model or "gemini-2.5-flash-image")
    )
    url = f"{base}/models/{model}:generateContent"

    parts: list[dict[str, Any]] = [{"text": prompt}]
    for ref in (references or [])[:4]:
        parts.append({"inlineData": {"mimeType": "image/png", "data": base64.b64encode(_normalize_reference_png(ref)).decode("ascii")}})

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
    }
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        resp = _http_request_with_retry(
            http,
            "POST",
            url,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        candidates = _parse_json_body(resp, "Gemini").get("candidates") or []
        for cand in candidates:
            for part in (cand.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    raw_img = _validate_media_bytes(base64.b64decode(inline["data"]), "Gemini")
                    return raw_img, {"provider": "Gemini", "model": model}
        raise ProviderUnavailable("Gemini did not return an image part.")
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"Gemini ({mode}) failed: {_safe_error(exc, key)}") from exc
    finally:
        if own_client:
            http.close()


def _run_aiml_image(
    prompt: str,
    mode: str = "Fast",
    workflow: str = "Generate & Motion",
    references: list[bytes] | None = None,
    width: int = 1024,
    height: int = 1024,
    quantity: int = 1,
    model_override: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    s = get_settings()
    key = s.aiml_api_key.strip()
    if not key:
        raise ProviderUnavailable("AIML_API_KEY is not configured.")
    base = (s.aiml_base_url or "https://api.aimlapi.com/v1").strip().rstrip("/")
    chosen = _sanitize_sub_model(model_override)
    is_subject = bool(references and any(k in prompt.lower() for k in ("remove background", "remove bg", "cutout")))
    if chosen:
        model = chosen
    elif is_subject and s.aiml_subject_model:
        model = s.aiml_subject_model
    elif mode == "Better":
        model = s.aiml_better_model or "flux-pro/v1.1"
    else:
        model = s.aiml_fast_model or "flux/schnell"

    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "n": max(1, min(quantity, 4)),
        "image_size": {"width": int(width), "height": int(height)},
    }
    if references:
        payload["image_url"] = f"data:image/png;base64,{base64.b64encode(_normalize_reference_png(references[0])).decode('ascii')}"

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        resp = _http_request_with_retry(
            http,
            "POST",
            f"{base}/images/generations",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        body = _parse_json_body(resp, "AIML")
        item = (body.get("data") or body.get("images") or [{}])[0]
        if item.get("b64_json"):
            out_bytes = _validate_media_bytes(base64.b64decode(item["b64_json"]), "AIML")
        elif item.get("url"):
            dl = _http_request_with_retry(http, "GET", str(item["url"]))
            dl.raise_for_status()
            out_bytes = _validate_media_bytes(dl.content, "AIML")
        else:
            raise ProviderUnavailable("AIML returned no image result.")
        return out_bytes, {"provider": "AIML", "model": model, "workflow": workflow}
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"AIML ({mode}) failed: {_safe_error(exc, key)}") from exc
    finally:
        if own_client:
            http.close()


def _run_groq_directive(
    prompt: str,
    mode: str = "Fast",
    workflow: str = "Generate & Motion",
    references: list[bytes] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Call Groq OpenAI-compatible vision/chat completions for fast or better visual direction."""
    s = get_settings()
    key = s.groq_api_key.strip()
    if not key:
        raise ProviderUnavailable("GROQ_API_KEY is not configured.")
    base = (s.groq_base_url or "https://api.groq.com/openai/v1").strip().rstrip("/")
    model = (s.groq_better_model if mode == "Better" else s.groq_fast_model) or "meta-llama/llama-4-scout-17b-16e-instruct"

    content_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Workflow: {workflow}. Mode: {mode}. "
                f"Refine this creative direction into one concise visual/editing specification for rendering: {prompt}"
            ),
        }
    ]
    if references:
        b64 = base64.b64encode(_normalize_reference_png(references[0])).decode("ascii")
        content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

    own_client = client is None
    http = client or httpx.Client(timeout=30.0)
    try:
        resp = _http_request_with_retry(
            http,
            "POST",
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": content_parts}],
                "max_tokens": 220,
                "temperature": 0.4,
            },
        )
        resp.raise_for_status()
        choices = _parse_json_body(resp, "Groq").get("choices") or []
        text = _extract_choice_text(choices[0]) if choices else ""
        return {"provider": "Groq", "model": model, "directive": text or prompt}
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"Groq ({mode}) failed: {_safe_error(exc, key)}") from exc
    finally:
        if own_client:
            http.close()


def _is_valid_model_id(raw: str | None) -> bool:
    """Reject empty, placeholder, whitespace, or accidentally pasted API-secret values."""
    val = (raw or "").strip()
    if not val or len(val) > 96 or any(ch.isspace() for ch in val):
        return False
    lower = val.lower()
    if lower.startswith(("slot-", "sk-", "aiza", "gsk_", "nvapi-", "sb_secret_", "sb_publishable_", "hf_", "eyj", "bearer ")):
        return False
    return True


def _nvidia_nim_configured_models(s: Any) -> list[tuple[str, str]]:
    """Build clean, deduplicated NVIDIA NIM model entries from .env and verified repo defaults."""
    candidates: list[tuple[str, str]] = []
    if _is_valid_model_id(s.nvidia_nim_fast_model):
        candidates.append((s.nvidia_nim_fast_model.strip(), "NVIDIA NIM Fast multimodal model"))
    if _is_valid_model_id(s.nvidia_nim_better_model):
        candidates.append((s.nvidia_nim_better_model.strip(), "NVIDIA NIM Better vision model"))
    for fallback_id, role in (
        (s.nvidia_fast_model, "NVIDIA NIM Fast Nemotron vision model"),
        (s.nvidia_better_model, "NVIDIA NIM Better Nano-VL multimodal model"),
    ):
        if _is_valid_model_id(fallback_id):
            candidates.append((fallback_id.strip(), role))
    for extra_raw in (s.nvidia_online_model_3, s.nvidia_online_model_4):
        if _is_valid_model_id(extra_raw):
            candidates.append((extra_raw.strip(), "Configured NVIDIA NIM model"))

    out: list[tuple[str, str]] = []
    seen_slugs: set[str] = set()
    for mid, role in candidates:
        slug = mid.split("/")[-1].lower()
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        out.append((mid, role))
    return out


def _run_nvidia_nim(
    prompt: str,
    *,
    mode: str = "Fast",
    workflow: str = "Generate & Motion",
    references: list[bytes] | None = None,
    model_override: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Call NVIDIA NIM OpenAI-compatible inference API using NVIDIA_API_KEY from .env."""
    s = get_settings()
    key = s.nvidia_api_key.strip()
    if not key:
        raise ProviderUnavailable("NVIDIA_API_KEY is not configured.")
    base = (s.nvidia_nim_base_url or "https://integrate.api.nvidia.com/v1").strip().rstrip("/")
    chosen = _sanitize_sub_model(model_override)
    if _is_valid_model_id(chosen):
        model = chosen
    elif mode == "Better":
        model = (s.nvidia_nim_better_model if _is_valid_model_id(s.nvidia_nim_better_model) else s.nvidia_better_model) or "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
    else:
        model = (s.nvidia_nim_fast_model if _is_valid_model_id(s.nvidia_nim_fast_model) else s.nvidia_fast_model) or "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"

    content_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Workflow: {workflow}. Mode: {mode}. "
                f"Provide concise subject/boundary analysis or creative visual specification: {prompt}"
            ),
        }
    ]
    if references:
        b64 = base64.b64encode(_normalize_reference_png(references[0])).decode("ascii")
        content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

    own_client = client is None
    http = client or httpx.Client(timeout=35.0)
    try:
        resp = _http_request_with_retry(
            http,
            "POST",
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": content_parts if references else content_parts[0]["text"]}],
                "max_tokens": 256,
                "temperature": 0.3,
            },
        )
        resp.raise_for_status()
        body = _parse_json_body(resp, "NVIDIA NIM")
        # Handle NIM endpoints that directly return image artifacts alongside OpenAI-compatible text responses.
        raw_data = body.get("data") or body.get("artifacts") or []
        if isinstance(raw_data, list) and raw_data and isinstance(raw_data[0], dict):
            item = raw_data[0]
            b64_img = item.get("b64_json") or item.get("base64") or item.get("image")
            if isinstance(b64_img, str) and b64_img.strip():
                return {"provider": "NVIDIA NIM", "model": model, "image_bytes": _validate_media_bytes(base64.b64decode(b64_img), "NVIDIA NIM"), "directive": prompt}
            if item.get("url"):
                dl = _http_request_with_retry(http, "GET", str(item["url"]))
                dl.raise_for_status()
                return {"provider": "NVIDIA NIM", "model": model, "image_bytes": _validate_media_bytes(dl.content, "NVIDIA NIM"), "directive": prompt}

        choices = body.get("choices") or []
        text = _extract_choice_text(choices[0]) if choices else ""
        return {"provider": "NVIDIA NIM", "model": model, "directive": text or prompt}
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"NVIDIA NIM ({mode}) failed: {_safe_error(exc, key)}") from exc
    finally:
        if own_client:
            http.close()


def _run_openrouter(
    prompt: str,
    *,
    mode: str = "Better",
    workflow: str = "Generate & Motion",
    references: list[bytes] | None = None,
    model_override: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Call OpenRouter OpenAI-compatible multimodal/image endpoint strictly in AI Mode Better tier."""
    if mode.strip().title() != "Better":
        raise ProviderUnavailable(OPENROUTER_BETTER_ONLY_ERROR)
    s = get_settings()
    key = s.openrouter_api_key.strip()
    if not key:
        raise ProviderUnavailable("OPENROUTER_API_KEY is not configured.")
    base = (s.openrouter_base_url or "https://openrouter.ai/api/v1").strip().rstrip("/")
    chosen = _sanitize_sub_model(model_override)
    model = chosen if _is_valid_model_id(chosen) else (
        (s.openrouter_better_model if _is_valid_model_id(s.openrouter_better_model) else "")
        or "google/gemini-2.5-flash-image-preview"
    )

    content_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Workflow: {workflow}. Mode: Better. "
                f"Generate or refine high-precision creative visual output / direction: {prompt}"
            ),
        }
    ]
    for ref in (references or [])[:4]:
        b64 = base64.b64encode(_normalize_reference_png(ref)).decode("ascii")
        content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Title": "AlphaCut AI Studio",
    }
    base_payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content_parts if references else content_parts[0]["text"]}],
        "max_tokens": 384,
        "temperature": 0.4,
    }
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        resp = _http_request_with_retry(
            http,
            "POST",
            f"{base}/chat/completions",
            headers=headers,
            json={**base_payload, "modalities": ["image", "text"]},
        )
        if resp.status_code == 400 and "modalit" in (resp.text or "").lower():
            resp = _http_request_with_retry(
                http,
                "POST",
                f"{base}/chat/completions",
                headers=headers,
                json=base_payload,
            )
        resp.raise_for_status()
        body = _parse_json_body(resp, "OpenRouter")

        # 1. Check OpenAI/OpenRouter image arrays first.
        raw_data = body.get("data") or body.get("artifacts") or []
        if isinstance(raw_data, list) and raw_data and isinstance(raw_data[0], dict):
            item = raw_data[0]
            b64_img = item.get("b64_json") or item.get("base64") or item.get("image")
            if isinstance(b64_img, str) and b64_img.strip():
                return {"provider": "OpenRouter", "model": model, "image_bytes": _validate_media_bytes(base64.b64decode(b64_img), "OpenRouter"), "directive": prompt}
            if item.get("url"):
                dl = _http_request_with_retry(http, "GET", str(item["url"]))
                dl.raise_for_status()
                return {"provider": "OpenRouter", "model": model, "image_bytes": _validate_media_bytes(dl.content, "OpenRouter"), "directive": prompt}

        choices = body.get("choices") or []
        first_msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
        images = first_msg.get("images") or []
        if isinstance(images, list) and images:
            for img_item in images:
                img_url = (img_item.get("image_url") or {}).get("url") if isinstance(img_item, dict) else None
                if not isinstance(img_url, str) or not img_url.strip():
                    continue
                if img_url.startswith("data:image/") and ";base64," in img_url:
                    raw_b64 = img_url.split(";base64,", 1)[1]
                    return {"provider": "OpenRouter", "model": model, "image_bytes": _validate_media_bytes(base64.b64decode(raw_b64), "OpenRouter"), "directive": prompt}
                if img_url.startswith(("http://", "https://")):
                    dl = _http_request_with_retry(http, "GET", img_url)
                    dl.raise_for_status()
                    return {"provider": "OpenRouter", "model": model, "image_bytes": _validate_media_bytes(dl.content, "OpenRouter"), "directive": prompt}

        text = _extract_choice_text(choices[0]) if choices else ""
        return {"provider": "OpenRouter", "model": model, "directive": text or prompt}
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"OpenRouter (Better) failed: {_safe_error(exc, key)}") from exc
    finally:
        if own_client:
            http.close()


def _configured_keys() -> dict[str, str]:
    s = get_settings()
    kaggle_ready = "configured" if (s.kaggle_small_models_enabled and s.kaggle_api_key.strip() and s.kaggle_inference_url.strip()) else ""
    return {
        "bria": s.bria_api_key.strip(),
        "groq": s.groq_api_key.strip(),
        "nvidia nim": s.nvidia_api_key.strip(),
        "openrouter": s.openrouter_api_key.strip(),
        "leonardo v2": s.leonardo_api_key.strip(),
        "openai": s.openai_api_key.strip(),
        "gemini": s.gemini_api_key.strip(),
        "aiml": s.aiml_api_key.strip(),
        "kaggle": kaggle_ready,
    }


def _smart_order(requested: str, mode: str, workflow: str) -> list[str]:
    s = get_settings()
    if workflow == "Upscale & Enhance":
        base_chain = list(ENHANCEMENT_PROVIDERS)
    elif mode == "Better":
        base_chain = list(BETTER_MODE_PROVIDERS)
        ai_default = (s.ai_mode_default_provider or "bria").strip().lower()
        if ai_default in base_chain and base_chain[0] != ai_default:
            base_chain.remove(ai_default)
            base_chain.insert(0, ai_default)
    else:
        base_chain = list(FAST_MODE_PROVIDERS)
        fast_default = (s.fast_mode_default_provider or "groq").strip().lower()
        if fast_default in base_chain and fast_default != "bria" and base_chain[0] != fast_default:
            base_chain.remove(fast_default)
            base_chain.insert(0, fast_default)
        # Kaggle 2 small models are enabled strictly in Fast Mode when configured & online.
        if s.kaggle_small_models_enabled and "kaggle" not in base_chain:
            base_chain.append("kaggle")

    req = requested.lower().strip()
    if req in {"", "auto"}:
        return base_chain
    if req in {"local onnx", "local gpu"}:
        return ["local onnx"]
    ordered = [req]
    for item in base_chain:
        if item != req and item != "local onnx":
            ordered.append(item)
    return ordered


_AI_RATIO_DIMENSIONS: dict[str, tuple[int, int]] = {
    "1:1": (1024, 1024),
    "16:9": (1344, 768),
    "9:16": (768, 1344),
    "4:5": (896, 1120),
    "5:4": (1120, 896),
    "4:3": (1152, 864),
    "3:4": (864, 1152),
}


def _resolve_ai_dimensions(
    width: int,
    height: int,
    aspect_ratio: str,
    references: list[bytes] | None,
) -> tuple[int, int, str, str | None]:
    """Resolve effective target dimensions and aspect ratio from explicit selection or first reference image."""
    clean_ratio = (aspect_ratio or "").strip()
    detected_ratio: str | None = None
    ref_size: tuple[int, int] | None = None
    if references:
        try:
            ref_img, _ = decode_image_rgba(references[0])
            ref_size = ref_img.size
            detected_ratio = detect_aspect_ratio_label(ref_size[0], ref_size[1])
        except Exception:
            ref_size = None
            detected_ratio = None

    eff_w = max(256, int(width or 1024))
    eff_h = max(256, int(height or 1024))
    is_default_square = eff_w == 1024 and eff_h == 1024

    if clean_ratio.lower() in {"", "original", "auto"}:
        if detected_ratio and detected_ratio in _AI_RATIO_DIMENSIONS:
            eff_ratio = detected_ratio
            if is_default_square:
                eff_w, eff_h = _AI_RATIO_DIMENSIONS[detected_ratio]
        elif ref_size and ref_size[0] > 0 and ref_size[1] > 0:
            eff_ratio = "Original"
            if is_default_square:
                rw, rh = ref_size
                long_edge = max(rw, rh)
                scale = 1024.0 / float(long_edge) if long_edge else 1.0
                eff_w = max(512, min(1344, int(round((rw * scale) / 8.0) * 8)))
                eff_h = max(512, min(1344, int(round((rh * scale) / 8.0) * 8)))
        else:
            eff_ratio = "1:1"
    else:
        eff_ratio = clean_ratio
        if is_default_square and eff_ratio in _AI_RATIO_DIMENSIONS:
            eff_w, eff_h = _AI_RATIO_DIMENSIONS[eff_ratio]

    return eff_w, eff_h, eff_ratio, detected_ratio


def _apply_ai_output_framing(
    image_bytes: bytes,
    effective_ratio: str,
    target_w: int | None = None,
    target_h: int | None = None,
) -> tuple[bytes, int, int, str]:
    """Ensure AI output PNG matches target aspect ratio edge-to-edge without letterboxing."""
    img, _ = decode_image_rgba(image_bytes)
    if effective_ratio in _AI_RATIO_DIMENSIONS:
        framed = frame_to_aspect_ratio(img, effective_ratio)
    elif target_w and target_h and target_w > 0 and target_h > 0 and effective_ratio == "Original":
        src_w, src_h = img.size
        target_ratio = target_w / target_h
        src_ratio = src_w / max(1, src_h)
        if abs(src_ratio - target_ratio) / max(0.01, target_ratio) > 0.035:
            if src_ratio > target_ratio:
                crop_w = max(1, round(src_h * target_ratio))
                left = max(0, (src_w - crop_w) // 2)
                framed = img.crop((left, 0, left + crop_w, src_h))
            else:
                crop_h = max(1, round(src_w / target_ratio))
                top = max(0, (src_h - crop_h) // 2)
                framed = img.crop((0, top, src_w, top + crop_h))
        else:
            framed = img
    else:
        framed = img

    if framed is not img:
        buf = BytesIO()
        framed.save(buf, format="PNG", optimize=True)
        image_bytes = buf.getvalue()
    out_w, out_h = framed.size
    return image_bytes, out_w, out_h, detect_aspect_ratio_label(out_w, out_h)


def _local_onnx_fallback(
    mode: str,
    workflow: str,
    references: list[bytes] | None,
    upscale_factor: float,
    switched_from: list[dict[str, str]],
    *,
    aspect_ratio: str = "Original",
    target_width: int = 1024,
    target_height: int = 1024,
    detected_aspect_ratio: str | None = None,
    groq_info: dict[str, Any] | None = None,
    nim_info: dict[str, Any] | None = None,
    openrouter_info: dict[str, Any] | None = None,
    nvidia_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run genuine local ONNX processing when an image exists, or fail cleanly without fabricating."""
    nv_active = bool(nvidia_info and nvidia_info.get("available"))
    if not references:
        reasons = "; ".join(f"{s['provider']}: {s['reason']}" for s in switched_from) or "No online provider available"
        extra_parts = []
        if openrouter_info:
            extra_parts.append(f"OpenRouter analyzed direction ({openrouter_info['model']})")
        if nim_info:
            extra_parts.append(f"NVIDIA NIM analyzed direction ({nim_info['model']})")
        if nv_active and nvidia_info:
            extra_parts.append(f"NVIDIA {nvidia_info['model']} expanded creative direction")
        if groq_info:
            extra_parts.append(f"Groq analyzed direction ({groq_info['model']})")
        extra = f" {' & '.join(extra_parts)}, and" if extra_parts else ""
        raise ProviderUnavailable(
            f"All online providers unavailable or unconfigured.{extra} ({reasons}). "
            "No offline diffusion or video-synthesis model is loaded for text-to-image or text-to-video generation. "
            "Upload an image for offline Local ONNX cutout/enhancement, or configure a provider API key."
        )

    if workflow == "Upscale & Enhance":
        out_bytes, local_meta = enhance_image_local(references[0], upscale_factor=upscale_factor, preserve_alpha=True)
        out_bytes, out_w, out_h, out_ratio = _apply_ai_output_framing(out_bytes, aspect_ratio, target_width, target_height)
        local_meta["width"] = out_w
        local_meta["height"] = out_h
        local_meta["aspect_ratio"] = out_ratio
        model_label = local_meta["active_provider"]
    else:
        quality = "Better" if mode == "Better" else "Fast"
        out_bytes, local_meta = process_image_local(references[0], quality=quality, backdrop="Alpha")
        out_bytes, out_w, out_h, out_ratio = _apply_ai_output_framing(out_bytes, aspect_ratio, target_width, target_height)
        local_meta["width"] = out_w
        local_meta["height"] = out_h
        local_meta["aspect_ratio"] = out_ratio
        model_label = MODEL_BY_QUALITY[quality]

    name, url = _save_output_asset(out_bytes)
    prefixes = []
    if nv_active:
        prefixes.append("NVIDIA Local")
    if openrouter_info:
        prefixes.append("OpenRouter")
    if nim_info:
        prefixes.append("NVIDIA NIM")
    if groq_info:
        prefixes.append("Groq")
    prefixes.append("Local ONNX")
    provider_label = " + ".join(prefixes)
    return {
        "ok": True,
        "provider": provider_label,
        "model": nvidia_info["model"] if nv_active and nvidia_info else (openrouter_info["model"] if openrouter_info else (nim_info["model"] if nim_info else model_label)),
        "onnx_model": model_label,
        "nvidia_model": nvidia_info["model"] if nvidia_info else None,
        "nvidia_active": nv_active,
        "nvidia_guidance": nvidia_info.get("guidance") if nvidia_info else None,
        "nvidia_nim_model": nim_info["model"] if nim_info else None,
        "nvidia_nim_directive": nim_info.get("directive") if nim_info else None,
        "openrouter_model": openrouter_info["model"] if openrouter_info else None,
        "openrouter_directive": openrouter_info.get("directive") if openrouter_info else None,
        "mode": mode,
        "engine_used": local_meta.get("tier", "local-onnx"),
        "offline_fallback": True,
        "switched_from": switched_from,
        "groq_directive": groq_info["directive"] if groq_info else None,
        "download": url,
        "image_url": url,
        "filename": name,
        "aspect_ratio": out_ratio,
        "requested_aspect_ratio": aspect_ratio,
        "detected_aspect_ratio": detected_aspect_ratio or out_ratio,
        "width": out_w,
        "height": out_h,
        "meta": local_meta,
        "status": f"Smart-switched to {provider_label} ({model_label}).",
    }


def _execute_pixel_provider(
    candidate: str,
    *,
    mode: str,
    workflow: str,
    prompt: str,
    references: list[bytes] | None,
    fast_model: str | None,
    sub_model: str | None,
    width: int,
    height: int,
    quantity: int,
    style_ids: list[str] | None,
    prompt_enhance: str,
    negative_prompt: str | None,
    upscale_factor: float,
    aspect_ratio: str,
    look: str | None,
    client: httpx.Client | None,
) -> tuple[bytes, dict[str, Any]]:
    if candidate == "bria":
        if mode == "Fast" and workflow != "Upscale & Enhance":
            raise ProviderUnavailable("Bria AI skipped in general Fast Mode chain; routing to Fast providers.")
        return run_bria_workflow(
            workflow,
            prompt,
            references,
            aspect_ratio=aspect_ratio,
            look=look,
            resolution="4MP" if mode == "Better" and workflow == "Generate & Motion" else "1MP",
            upscale_factor=upscale_factor,
            client=client,
        )
    if candidate == "leonardo v2":
        if workflow == "Upscale & Enhance" and references:
            return enhance_aurora_clean(references[0], upscale_factor=upscale_factor, client=client)
        clean_sub = _sanitize_sub_model(sub_model)
        chosen_leo = clean_sub or fast_model
        if mode == "Better":
            return generate_better_v2(
                prompt,
                references=references,
                workflow=workflow,
                width=width,
                height=height,
                quantity=quantity,
                style_ids=style_ids,
                negative_prompt=negative_prompt,
                client=client,
            )
        return generate_fast_v2(
            prompt,
            references=references,
            workflow=workflow,
            fast_model=chosen_leo,
            width=width,
            height=height,
            quantity=quantity,
            style_ids=style_ids,
            prompt_enhance=prompt_enhance,
            negative_prompt=negative_prompt,
            client=client,
        )
    if candidate == "openai":
        eff_prompt = prompt or "Restore sharpness, detail clarity, and balanced lighting without distorting subject."
        return _run_openai_image(eff_prompt, mode=mode, references=references, width=width, height=height, quantity=quantity, model_override=sub_model, client=client)
    if candidate == "gemini":
        eff_prompt = prompt or "Enhance image sharpness, texture fidelity, and natural lighting without artifacts."
        return _run_gemini_image(eff_prompt, mode=mode, references=references, model_override=sub_model, client=client)
    if candidate == "aiml":
        eff_prompt = prompt or "Restore high-resolution detail clarity cleanly."
        return _run_aiml_image(eff_prompt, mode=mode, workflow=workflow, references=references, width=width, height=height, quantity=quantity, model_override=sub_model, client=client)
    if candidate == "kaggle":
        eff_prompt = prompt or "Fast Mode lightweight creative generation."
        return run_kaggle_small_model(eff_prompt, mode=mode, workflow=workflow, references=references, width=width, height=height, model_override=sub_model, client=client)
    raise ProviderUnavailable(f"Unknown pixel provider: {candidate}")


def route_ai(
    provider: str,
    mode: str,
    prompt: str,
    references: list[bytes] | None = None,
    *,
    workflow: str = "Generate & Motion",
    fast_model: str | None = None,
    sub_model: str | None = None,
    width: int = 1024,
    height: int = 1024,
    quantity: int = 1,
    style_ids: list[str] | None = None,
    prompt_enhance: str = "OFF",
    negative_prompt: str | None = None,
    upscale_factor: float = 2.0,
    aspect_ratio: str = "1:1",
    look: str | None = None,
    smart_switch: bool = True,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Unified Smart Switcher across Fast Mode (default Groq) and Better Mode (default Bria AI)."""
    p = provider.lower().strip()
    clean_sub = _sanitize_sub_model(sub_model)
    # Handle "Auto" + Smart Route provider hints ("Gemini", "OpenAI", etc.) cleanly without leaking provider names as model IDs.
    if p in {"", "auto"} and (sub_model or "").strip().lower() in (_PROVIDER_ALIAS_HINTS - {"auto"}):
        p = (sub_model or "").strip().lower()
    if p == "nvidia online":
        p = "kaggle"
    elif p == "nvidia offline":
        p = "nvidia local"
    normalized_mode = mode.strip().title()
    if normalized_mode not in {"Fast", "Better"}:
        raise ProviderUnavailable("Mode must be Fast or Better")

    valid_inputs = {"", "auto", *ALL_SMART_PROVIDERS, "local gpu"}
    if p not in valid_inputs:
        raise ProviderUnavailable("Unknown provider")

    if p in {"local onnx", "local gpu"}:
        eff_w, eff_h, eff_ratio, detected_ratio = _resolve_ai_dimensions(width, height, aspect_ratio, references)
        nv_info = guide_with_nvidia(
            workspace="ai",
            mode="Upscale / Clean" if workflow == "Upscale & Enhance" else normalized_mode,
            prompt=prompt,
            image_bytes=references[0] if references else None,
            client=client,
        )
        return _local_onnx_fallback(
            normalized_mode,
            workflow,
            references,
            upscale_factor,
            [],
            aspect_ratio=eff_ratio,
            target_width=eff_w,
            target_height=eff_h,
            detected_aspect_ratio=detected_ratio,
            nvidia_info=nv_info,
        )

    eff_w, eff_h, eff_ratio, detected_ratio = _resolve_ai_dimensions(width, height, aspect_ratio, references)

    if p == "kaggle" and normalized_mode != "Fast":
        raise ProviderUnavailable(KAGGLE_FAST_ONLY_ERROR)
    if p == "openrouter" and normalized_mode != "Better":
        raise ProviderUnavailable(OPENROUTER_BETTER_ONLY_ERROR)

    chosen_nv_mode = (
        "Better"
        if sub_model and "Nano-VL" in sub_model
        else ("Fast" if sub_model and "Bolt" in sub_model else ("Upscale / Clean" if workflow == "Upscale & Enhance" else normalized_mode))
    )
    nvidia_info = guide_with_nvidia(
        workspace="ai",
        mode=chosen_nv_mode,
        prompt=prompt,
        image_bytes=references[0] if references else None,
        force_probe=(p == "nvidia local"),
        client=client,
    )

    if p == "nvidia local":
        order = (
            list(ENHANCEMENT_PROVIDERS)
            if workflow == "Upscale & Enhance"
            else list(BETTER_MODE_PROVIDERS if normalized_mode == "Better" else FAST_MODE_PROVIDERS)
        )
        if not nvidia_info.get("available"):
            switched_from_init = [{"provider": "nvidia local", "reason": str(nvidia_info.get("reason") or "Local NVIDIA server offline")}]
        else:
            switched_from_init = []
            if references and not any(_configured_keys().values()):
                return _local_onnx_fallback(
                    normalized_mode,
                    workflow,
                    references,
                    upscale_factor,
                    [],
                    aspect_ratio=eff_ratio,
                    target_width=eff_w,
                    target_height=eff_h,
                    detected_aspect_ratio=detected_ratio,
                    nvidia_info=nvidia_info,
                )
    else:
        order = _smart_order(p, normalized_mode, workflow)
        switched_from_init = []

    if not smart_switch and order:
        order = [order[0]]

    keys = _configured_keys()
    tinyfish_ctx = search_reference_sync(prompt, client=client) if prompt.strip() else {"available": False, "offline": True, "results": []}
    switched_from: list[dict[str, str]] = list(switched_from_init)
    groq_info: dict[str, Any] | None = None
    nim_info: dict[str, Any] | None = None
    openrouter_info: dict[str, Any] | None = None
    effective_prompt = nvidia_info["guidance"] if nvidia_info.get("available") and nvidia_info.get("guidance") else prompt

    for candidate in order:
        if candidate == "local onnx":
            continue
        if not keys.get(candidate):
            switched_from.append({"provider": candidate, "reason": "API key not configured"})
            continue

        if candidate == "groq":
            if nim_info and p == "nvidia nim":
                continue
            try:
                groq_info = _run_groq_directive(
                    prompt or f"Analyze and guide {workflow}",
                    mode=normalized_mode,
                    workflow=workflow,
                    references=references,
                    client=client,
                )
                effective_prompt = groq_info["directive"]
                continue  # Forward enriched Groq directive cleanly to pixel model or Local ONNX below.
            except ProviderUnavailable as exc:
                switched_from.append({"provider": "groq", "reason": str(exc)})
                continue

        if candidate == "nvidia nim":
            if groq_info and p != "nvidia nim":
                continue
            try:
                nim_res = _run_nvidia_nim(
                    effective_prompt or f"Analyze and guide {workflow}",
                    mode=normalized_mode,
                    workflow=workflow,
                    references=references,
                    model_override=clean_sub or None,
                    client=client,
                )
                if nim_res.get("image_bytes"):
                    out_bytes, out_w, out_h, out_ratio = _apply_ai_output_framing(nim_res["image_bytes"], eff_ratio, eff_w, eff_h)
                    staged_refs = _stage_online_references(references, "ai-mode", client=client)
                    name, url = _save_output_asset(out_bytes, suffix=".png")
                    storage_info = _stage_online_ai_output(out_bytes, name, "image/png", "ai-mode-output", client=client)
                    prefixes = []
                    if nvidia_info.get("available"):
                        prefixes.append("NVIDIA Local")
                    if groq_info:
                        prefixes.append("Groq")
                    prefixes.append("NVIDIA NIM")
                    active_label = " + ".join(prefixes)
                    return {
                        "ok": True,
                        "provider": active_label,
                        "model": nim_res["model"],
                        "nvidia_model": nvidia_info["model"],
                        "nvidia_active": bool(nvidia_info.get("available")),
                        "nvidia_guidance": nvidia_info.get("guidance"),
                        "nvidia_nim_model": nim_res["model"],
                        "mode": normalized_mode,
                        "engine_used": f"cloud-{normalized_mode.lower()}",
                        "offline_fallback": False,
                        "switched_from": switched_from,
                        "groq_directive": groq_info["directive"] if groq_info else None,
                        "tinyfish": tinyfish_ctx,
                        "download": url,
                        "image_url": url,
                        "filename": name,
                        "aspect_ratio": out_ratio,
                        "requested_aspect_ratio": eff_ratio,
                        "detected_aspect_ratio": detected_ratio or out_ratio,
                        "width": out_w,
                        "height": out_h,
                        "meta": {"provider": "NVIDIA NIM", "model": nim_res["model"], "workflow": workflow, "width": out_w, "height": out_h, "aspect_ratio": out_ratio},
                        "storage": storage_info,
                        "staged_references": staged_refs,
                        "status": f"{normalized_mode} Mode · {active_label} ({nim_res['model']})",
                    }
                nim_info = nim_res
                effective_prompt = nim_res["directive"]
                continue  # Forward NVIDIA NIM directive cleanly to pixel model or Local ONNX below.
            except ProviderUnavailable as exc:
                if p == "nvidia nim" and not smart_switch:
                    raise
                switched_from.append({"provider": "nvidia nim", "reason": str(exc)})
                continue

        if candidate == "bria" and normalized_mode == "Fast" and workflow != "Upscale & Enhance":
            switched_from.append({"provider": "bria", "reason": "Excluded from general Fast Mode; routing cleanly"})
            continue

        if candidate == "openrouter":
            if normalized_mode != "Better":
                switched_from.append({"provider": "openrouter", "reason": OPENROUTER_BETTER_ONLY_ERROR})
                continue
            try:
                or_res = _run_openrouter(
                    effective_prompt or f"Analyze and guide {workflow}",
                    mode=normalized_mode,
                    workflow=workflow,
                    references=references,
                    model_override=clean_sub or None,
                    client=client,
                )
                if or_res.get("image_bytes"):
                    out_bytes, out_w, out_h, out_ratio = _apply_ai_output_framing(or_res["image_bytes"], eff_ratio, eff_w, eff_h)
                    staged_refs = _stage_online_references(references, "ai-mode", client=client)
                    name, url = _save_output_asset(out_bytes, suffix=".png")
                    storage_info = _stage_online_ai_output(out_bytes, name, "image/png", "ai-mode-output", client=client)
                    prefixes = []
                    if nvidia_info.get("available"):
                        prefixes.append("NVIDIA Local")
                    if groq_info:
                        prefixes.append("Groq")
                    prefixes.append("OpenRouter")
                    active_label = " + ".join(prefixes)
                    return {
                        "ok": True,
                        "provider": active_label,
                        "model": or_res["model"],
                        "openrouter_model": or_res["model"],
                        "nvidia_model": nvidia_info["model"],
                        "nvidia_active": bool(nvidia_info.get("available")),
                        "nvidia_guidance": nvidia_info.get("guidance"),
                        "mode": normalized_mode,
                        "engine_used": f"cloud-{normalized_mode.lower()}",
                        "offline_fallback": False,
                        "switched_from": switched_from,
                        "groq_directive": groq_info["directive"] if groq_info else None,
                        "tinyfish": tinyfish_ctx,
                        "download": url,
                        "image_url": url,
                        "filename": name,
                        "aspect_ratio": out_ratio,
                        "requested_aspect_ratio": eff_ratio,
                        "detected_aspect_ratio": detected_ratio or out_ratio,
                        "width": out_w,
                        "height": out_h,
                        "meta": {"provider": "OpenRouter", "model": or_res["model"], "workflow": workflow, "width": out_w, "height": out_h, "aspect_ratio": out_ratio},
                        "storage": storage_info,
                        "staged_references": staged_refs,
                        "status": f"{normalized_mode} Mode · {active_label} ({or_res['model']})",
                    }
                openrouter_info = or_res
                effective_prompt = or_res["directive"]
                continue
            except ProviderUnavailable as exc:
                if p == "openrouter" and not smart_switch:
                    raise
                switched_from.append({"provider": "openrouter", "reason": str(exc)})
                continue

        if candidate == "kaggle":
            eligible, reason = is_kaggle_eligible(normalized_mode, client=client)
            if not eligible:
                if p == "kaggle" and not smart_switch:
                    raise ProviderUnavailable(reason or KAGGLE_FAST_ONLY_ERROR)
                switched_from.append({"provider": "kaggle", "reason": reason or KAGGLE_FAST_ONLY_ERROR})
                continue

        try:
            staged_refs = _stage_online_references(references, "ai-mode", client=client)
            out_bytes, meta = _execute_pixel_provider(
                candidate,
                mode=normalized_mode,
                workflow=workflow,
                prompt=effective_prompt,
                references=references,
                fast_model=fast_model,
                sub_model=clean_sub or None,
                width=eff_w,
                height=eff_h,
                quantity=quantity,
                style_ids=style_ids,
                prompt_enhance=prompt_enhance,
                negative_prompt=negative_prompt,
                upscale_factor=upscale_factor,
                aspect_ratio=eff_ratio,
                look=look,
                client=client,
            )
            is_video = meta.get("media_type") == "video"
            out_w, out_h, out_ratio = eff_w, eff_h, eff_ratio
            if not is_video:
                out_bytes, out_w, out_h, out_ratio = _apply_ai_output_framing(out_bytes, eff_ratio, eff_w, eff_h)
                meta["width"] = out_w
                meta["height"] = out_h
                meta["aspect_ratio"] = out_ratio
            ext = ".mp4" if is_video else ".png"
            mime = "video/mp4" if is_video else "image/png"
            name, url = _save_output_asset(out_bytes, suffix=ext)
            storage_info = _stage_online_ai_output(out_bytes, name, mime, "ai-mode-output", client=client)

            prefixes = []
            if nvidia_info.get("available"):
                prefixes.append("NVIDIA Local")
            if openrouter_info:
                prefixes.append("OpenRouter")
            if nim_info:
                prefixes.append("NVIDIA NIM")
            if groq_info:
                prefixes.append("Groq")
            prefixes.append(meta["provider"])
            active_label = " + ".join(prefixes)
            switch_note = f" (smart-switched past {len(switched_from)})" if switched_from else ""
            return {
                "ok": True,
                "provider": active_label,
                "model": meta["model"],
                "nvidia_model": nvidia_info["model"],
                "nvidia_active": bool(nvidia_info.get("available")),
                "nvidia_guidance": nvidia_info.get("guidance"),
                "nvidia_nim_model": nim_info["model"] if nim_info else None,
                "nvidia_nim_directive": nim_info.get("directive") if nim_info else None,
                "openrouter_model": openrouter_info["model"] if openrouter_info else None,
                "openrouter_directive": openrouter_info.get("directive") if openrouter_info else None,
                "mode": normalized_mode,
                "engine_used": f"cloud-{normalized_mode.lower()}",
                "offline_fallback": False,
                "switched_from": switched_from,
                "groq_directive": groq_info["directive"] if groq_info else None,
                "tinyfish": tinyfish_ctx,
                "download": url,
                "image_url": url,
                "filename": name,
                "aspect_ratio": out_ratio,
                "requested_aspect_ratio": eff_ratio,
                "detected_aspect_ratio": detected_ratio or out_ratio,
                "width": out_w,
                "height": out_h,
                "meta": meta,
                "storage": storage_info,
                "staged_references": staged_refs,
                "status": f"{normalized_mode} Mode · {active_label} ({meta['model']}){switch_note}",
            }
        except (BriaUnavailable, LeonardoUnavailable, KaggleUnavailable, ProviderUnavailable) as exc:
            switched_from.append({"provider": candidate, "reason": str(exc)})

    return _local_onnx_fallback(
        normalized_mode,
        workflow,
        references,
        upscale_factor,
        switched_from,
        aspect_ratio=eff_ratio,
        target_width=eff_w,
        target_height=eff_h,
        detected_aspect_ratio=detected_ratio,
        groq_info=groq_info,
        nim_info=nim_info,
        openrouter_info=openrouter_info,
        nvidia_info=nvidia_info,
    )


def enhance_image(
    image_bytes: bytes,
    provider: str = "Auto",
    upscale_factor: float = 2.0,
    preserve_alpha: bool = True,
    prompt: str = "",
    mode: str = "Fast",
    aspect_ratio: str = "Original",
    backdrop: str = "Alpha",
    sub_model: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    normalized_mode = "Better" if str(mode).strip().title() == "Better" else "Fast"
    result = route_ai(
        provider,
        normalized_mode,
        prompt or "Upscale and enhance sharpness and detail clarity cleanly.",
        [image_bytes],
        workflow="Upscale & Enhance",
        sub_model=sub_model,
        upscale_factor=upscale_factor,
        aspect_ratio=aspect_ratio or "Original",
        client=client,
    )
    if backdrop and backdrop != "Alpha" and result.get("filename"):
        out_path = DATA_DIR / result["filename"]
        if out_path.is_file():
            composited = composite_rgba(out_path.read_bytes(), backdrop)
            out_path.write_bytes(composited)
            if isinstance(result.get("meta"), dict):
                result["meta"]["backdrop"] = backdrop
    return result


AI_GENERATION_PROVIDERS = ("Auto", "Groq", "Bria", "OpenRouter", "Leonardo v2", "OpenAI", "Gemini", "AIML")
NON_GENERATION_PROVIDERS = ("NVIDIA Local", "Kaggle", "Local ONNX")


def _sub_model_entry(
    model_id: str,
    label: str,
    role: str,
    *,
    is_default: bool = False,
    enabled: bool = True,
    configurable: bool = False,
    source: str = "config",
    weights_present: bool | None = None,
    approx_gib: float | None = None,
    model_role: str | None = None,
    status_badge: str | None = None,
    download_endpoint: str | None = None,
    mode_tier: str | None = None,
    ai_mode_only: bool = False,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": model_id,
        "label": label,
        "role": role,
        "default": is_default,
        "enabled": enabled,
        "configurable": configurable,
        "source": source,
    }
    if weights_present is not None:
        entry["weights_present"] = weights_present
    if approx_gib is not None:
        entry["approx_gib"] = approx_gib
    if model_role is not None:
        entry["model_role"] = model_role
    if status_badge is not None:
        entry["status_badge"] = status_badge
    if download_endpoint is not None:
        entry["download_endpoint"] = download_endpoint
    if mode_tier is not None:
        entry["mode_tier"] = mode_tier
    if ai_mode_only:
        entry["ai_mode_only"] = True
    return entry


def _provider_sub_models_map(online: bool, nv_status: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    s = get_settings()
    nv_online_slot3 = s.nvidia_online_model_3.strip() if _is_valid_model_id(s.nvidia_online_model_3) else ""
    nv_online_slot4 = s.nvidia_online_model_4.strip() if _is_valid_model_id(s.nvidia_online_model_4) else ""
    bolt_installed = bool(nv_status.get("fast_model", {}).get("weights_present"))
    vl_installed = bool(nv_status.get("better_model", {}).get("weights_present"))

    kaggle_fast_1 = s.kaggle_small_model_1 or "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"
    kaggle_fast_2 = s.kaggle_small_model_2 or "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"

    nvidia_online_subs = [
        _sub_model_entry(
            kaggle_fast_1,
            kaggle_fast_1.split("/")[-1],
            "Kaggle Fast Mode · Online Required",
            is_default=True,
            enabled=online and bool(s.kaggle_small_models_enabled),
            source="kaggle",
        ),
        _sub_model_entry(
            kaggle_fast_2,
            kaggle_fast_2.split("/")[-1],
            "Kaggle Fast Mode · Online Required",
            enabled=online and bool(s.kaggle_small_models_enabled),
            source="kaggle",
        ),
        _sub_model_entry(
            nv_online_slot3 or "slot-nvidia-online-3",
            nv_online_slot3.split("/")[-1] if nv_online_slot3 else "Slot 3 · Configure NVIDIA_ONLINE_MODEL_3",
            "Configured NVIDIA Online slot" if nv_online_slot3 else "Unconfigured (.env: NVIDIA_ONLINE_MODEL_3)",
            enabled=bool(nv_online_slot3) and online,
            configurable=not bool(nv_online_slot3),
            source="env",
        ),
        _sub_model_entry(
            nv_online_slot4 or "slot-nvidia-online-4",
            nv_online_slot4.split("/")[-1] if nv_online_slot4 else "Slot 4 · Configure NVIDIA_ONLINE_MODEL_4",
            "Configured NVIDIA Online slot" if nv_online_slot4 else "Unconfigured (.env: NVIDIA_ONLINE_MODEL_4)",
            enabled=bool(nv_online_slot4) and online,
            configurable=not bool(nv_online_slot4),
            source="env",
        ),
    ]

    nvidia_offline_subs = [
        _sub_model_entry(
            s.nvidia_fast_model,
            s.nvidia_fast_model.split("/")[-1],
            f"Local Offline Fast · {'Installed' if bolt_installed else 'Downloadable'}",
            is_default=True,
            enabled=True,
            source="local-manifest",
        ),
        _sub_model_entry(
            s.nvidia_better_model,
            s.nvidia_better_model.split("/")[-1],
            f"Local Offline Better · {'Installed' if vl_installed else 'Downloadable'}",
            enabled=True,
            source="local-manifest",
        ),
    ]

    gemini_subs = [
        _sub_model_entry(s.gemini_fast_model, s.gemini_fast_model, "Configured Gemini Image model", is_default=True),
    ]
    if s.gemini_better_model and s.gemini_better_model != s.gemini_fast_model:
        gemini_subs.append(_sub_model_entry(s.gemini_better_model, s.gemini_better_model, "Gemini Better model"))
    if _is_valid_model_id(s.gemini_extra_model):
        gemini_subs.append(_sub_model_entry(s.gemini_extra_model.strip(), s.gemini_extra_model.strip(), "Configured GEMINI_EXTRA_MODEL"))
    else:
        gemini_subs.append(_sub_model_entry("slot-gemini-extra", "Set GEMINI_EXTRA_MODEL in .env", "Optional configurable Gemini model", enabled=False, configurable=True, source="env"))

    openai_subs = [
        _sub_model_entry(s.openai_fast_model, s.openai_fast_model, "Fast OpenAI image generation", is_default=True),
        _sub_model_entry(s.openai_better_model, s.openai_better_model, "Better OpenAI image generation"),
    ]
    if _is_valid_model_id(s.openai_extra_model):
        openai_subs.append(_sub_model_entry(s.openai_extra_model.strip(), s.openai_extra_model.strip(), "Configured OPENAI_EXTRA_MODEL"))

    groq_subs = [
        _sub_model_entry(s.groq_fast_model, s.groq_fast_model.split("/")[-1], "Fast Groq directive & edge reasoning", is_default=True),
    ]
    if s.groq_better_model and s.groq_better_model != s.groq_fast_model:
        groq_subs.append(_sub_model_entry(s.groq_better_model, s.groq_better_model.split("/")[-1], "Better Groq vision critique"))

    bria_subs = [
        _sub_model_entry("rmbg-2.0", "rmbg-2.0", "remove-bg.bria.ai precision cutout", is_default=True),
        _sub_model_entry("FIBO2", "FIBO2", "Bria studio generation & exact upscale"),
    ]

    aiml_subs = [
        _sub_model_entry(s.aiml_fast_model, s.aiml_fast_model, "AIML Fast image generation", is_default=True),
        _sub_model_entry(s.aiml_better_model, s.aiml_better_model, "AIML Better studio generation"),
        _sub_model_entry(s.aiml_subject_model, s.aiml_subject_model, "AIML subject removal"),
    ]

    leo_subs = [_sub_model_entry(m, m, "Leonardo v2 Fast model", is_default=(idx == 0)) for idx, m in enumerate(LEONARDO_ALL_FAST_MODELS)]
    leo_subs.append(_sub_model_entry(s.leonardo_better_model, s.leonardo_better_model, "Leonardo Better studio generation"))

    onnx_subs = [
        _sub_model_entry(s.offline_fast_model, s.offline_fast_model, "Fast local ONNX cutout", is_default=True),
        _sub_model_entry(s.offline_better_model, s.offline_better_model, "Better ONNX alpha matting"),
    ]

    auto_subs = [
        _sub_model_entry("external-fast", "External Fast (Groq -> AIML/Leonardo)", "2 external/online routes · Fast default", is_default=True),
        _sub_model_entry("external-better", "External Better (Bria -> OpenAI/Gemini)", "2 external/online routes · Better default"),
    ]

    nim_subs = [
        _sub_model_entry(
            mid,
            mid.split("/")[-1],
            role,
            is_default=(idx == 0),
            enabled=online and bool(s.nvidia_api_key.strip()),
            source="nvidia-nim",
        )
        for idx, (mid, role) in enumerate(_nvidia_nim_configured_models(s))
    ]

    openrouter_model = (
        s.openrouter_better_model.strip()
        if _is_valid_model_id(s.openrouter_better_model)
        else "google/gemini-2.5-flash-image-preview"
    )
    openrouter_subs = [
        _sub_model_entry(
            openrouter_model,
            openrouter_model.split("/")[-1],
            "OpenRouter Better AI Mode model",
            is_default=True,
            enabled=online and bool(s.openrouter_api_key.strip()),
            source="openrouter",
            mode_tier="Better",
            ai_mode_only=True,
        )
    ]

    return {
        "NVIDIA NIM": nim_subs,
        "OpenRouter": openrouter_subs,
        "NVIDIA Online": nvidia_online_subs,
        "NVIDIA Offline": nvidia_offline_subs,
        "Groq": groq_subs,
        "Bria": bria_subs,
        "Gemini": gemini_subs,
        "OpenAI": openai_subs,
        "AIML": aiml_subs,
        "Leonardo v2": leo_subs,
        "Local ONNX": onnx_subs,
        "Auto": auto_subs,
    }


def _model_entry(
    model_id: str,
    label: str,
    role: str,
    *,
    is_default: bool = False,
    active: bool = True,
    capabilities: list[str] | None = None,
    sub_models: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": model_id,
        "label": label,
        "role": role,
        "default": is_default,
        "active": active,
        "capabilities": capabilities or [],
        "sub_models": sub_models or [],
    }


def get_mode_model_matrix(
    *,
    internet_online: bool | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Compute exact dynamic visible/hidden/default providers & sub-models across Image, Video, and AI Mode."""
    s = get_settings()
    online = bool(is_internet_connected(client=client)) if internet_online is None else bool(internet_online)
    kaggle_fast_active = bool(s.kaggle_small_models_enabled) and (not s.kaggle_requires_internet or online)
    nv_status = nvidia_local_status()
    sub_map = _provider_sub_models_map(online, nv_status)
    extra_nv_online = bool(
        (_is_valid_model_id(s.nvidia_online_model_3) or _is_valid_model_id(s.nvidia_online_model_4))
        and s.kaggle_api_key.strip()
        and s.kaggle_inference_url.strip()
    )
    nim_active = online and bool(s.nvidia_api_key.strip())
    nim_entry = (
        [_model_entry("NVIDIA NIM", "NVIDIA NIM", "NVIDIA NIM cloud inference via NVIDIA_API_KEY", capabilities=["analysis", "image-gen", "online-only"], sub_models=sub_map["NVIDIA NIM"])]
        if nim_active
        else []
    )

    fast_image_video = [
        _model_entry("Groq", "Groq", "Default · Fast boundary & subject detection", is_default=True, capabilities=["boundary", "fast"], sub_models=sub_map["Groq"]),
        *nim_entry,
        *(
            [_model_entry("NVIDIA Online", "NVIDIA Online", "Kaggle-hosted NVIDIA small models (Fast Mode · Internet Required)", capabilities=["fast", "online-only"], sub_models=sub_map["NVIDIA Online"])]
            if kaggle_fast_active
            else []
        ),
        _model_entry("NVIDIA Offline", "NVIDIA Offline", "Local NVIDIA-Nemotron-3.5-Bolt-E4B & Nano-VL-8B-V1", capabilities=["analysis", "offline"], sub_models=sub_map["NVIDIA Offline"]),
        _model_entry("Local ONNX", "Local ONNX", f"{s.offline_fast_model} fast cutout", capabilities=["cutout", "offline"], sub_models=sub_map["Local ONNX"]),
    ]
    fast_hidden = ["Bria"] + ([] if kaggle_fast_active else ["NVIDIA Online"])

    better_image_video = [
        _model_entry("Bria", "Bria", "Default · remove-bg.bria.ai high-precision cutout", is_default=True, capabilities=["cutout", "refine"], sub_models=sub_map["Bria"]),
        *nim_entry,
        _model_entry("Groq", "Groq", "Complex edge vision verification", capabilities=["analysis", "refine"], sub_models=sub_map["Groq"]),
        _model_entry("NVIDIA Offline", "NVIDIA Offline", "Local Nano-VL-8B-V1 multimodal refinement", capabilities=["analysis", "offline"], sub_models=sub_map["NVIDIA Offline"]),
        _model_entry("Local ONNX", "Local ONNX", f"{s.offline_better_model} alpha matting", capabilities=["cutout", "offline"], sub_models=sub_map["Local ONNX"]),
    ]
    better_hidden = ["NVIDIA Online"]

    upscale_image_video = [
        _model_entry("Bria", "Bria", "Default · FIBO2 / exact upscale", is_default=True, capabilities=["enhance"], sub_models=sub_map["Bria"]),
        *nim_entry,
        _model_entry("NVIDIA Offline", "NVIDIA Offline", "Local Nano-VL-8B-V1 clarity guidance", capabilities=["analysis", "offline"], sub_models=sub_map["NVIDIA Offline"]),
        _model_entry("Groq", "Groq", "Fast directive refinement", capabilities=["analysis"], sub_models=sub_map["Groq"]),
        _model_entry("Local ONNX", "Local ONNX", "On-GPU YCbCr & alpha clean", capabilities=["enhance", "offline"], sub_models=sub_map["Local ONNX"]),
    ]

    ai_fast = [
        _model_entry("Groq", "Groq", "Default · Fast orchestration + generation chain", is_default=True, capabilities=["directive->gen"], sub_models=sub_map["Groq"]),
        *nim_entry,
        _model_entry("Leonardo v2", "Leonardo v2", "Image & Motion video generation", capabilities=["image-gen", "video-gen"], sub_models=sub_map["Leonardo v2"]),
        _model_entry("OpenAI", "OpenAI", f"{s.openai_fast_model} fast image generation", capabilities=["image-gen"], sub_models=sub_map["OpenAI"]),
        _model_entry("Gemini", "Gemini", f"{s.gemini_fast_model} fast image generation", capabilities=["image-gen"], sub_models=sub_map["Gemini"]),
        _model_entry("AIML", "AIML", f"{s.aiml_fast_model} fast image generation", capabilities=["image-gen"], sub_models=sub_map["AIML"]),
        *([_model_entry("NVIDIA Online", "NVIDIA Online", "Configured extra NVIDIA Online model", capabilities=["image-gen", "online-only"], sub_models=sub_map["NVIDIA Online"])] if extra_nv_online else []),
        _model_entry("Auto", "Auto", "Smart router (Groq fast default)", capabilities=["router"], sub_models=sub_map["Auto"]),
    ]
    ai_better = [
        _model_entry("Bria", "Bria", "Default · Studio image generation & edit", is_default=True, capabilities=["image-gen", "studio"], sub_models=sub_map["Bria"]),
        *nim_entry,
        *(
            [_model_entry("OpenRouter", "OpenRouter", "Better AI Mode only · multimodal & studio models", capabilities=["image-gen", "vision", "better-only"], sub_models=sub_map["OpenRouter"])]
            if online and s.openrouter_api_key.strip()
            else []
        ),
        _model_entry("Groq", "Groq", "Vision reasoning & directive chain", capabilities=["directive->gen"], sub_models=sub_map["Groq"]),
        _model_entry("Leonardo v2", "Leonardo v2", "lucid-origin & motion generation", capabilities=["image-gen", "video-gen"], sub_models=sub_map["Leonardo v2"]),
        _model_entry("OpenAI", "OpenAI", f"{s.openai_better_model} high-quality image generation", capabilities=["image-gen"], sub_models=sub_map["OpenAI"]),
        _model_entry("Gemini", "Gemini", f"{s.gemini_better_model} generation", capabilities=["image-gen"], sub_models=sub_map["Gemini"]),
        _model_entry("AIML", "AIML", f"{s.aiml_better_model} studio generation", capabilities=["image-gen"], sub_models=sub_map["AIML"]),
        *([_model_entry("NVIDIA Online", "NVIDIA Online", "Configured extra NVIDIA Online model", capabilities=["image-gen", "online-only"], sub_models=sub_map["NVIDIA Online"])] if extra_nv_online else []),
        _model_entry("Auto", "Auto", "Smart router (Bria default)", capabilities=["router"], sub_models=sub_map["Auto"]),
    ]
    ai_fast_hidden = ["Bria", "OpenRouter", "NVIDIA Offline", "Local ONNX"] + ([] if extra_nv_online else ["NVIDIA Online"])
    ai_hidden = ["NVIDIA Offline", "Local ONNX"] + ([] if extra_nv_online else ["NVIDIA Online"])

    return {
        "internet_connected": online,
        "defaults": {
            "Fast": "Groq",
            "Better": "Bria",
            "Upscale / Clean": "Bria",
        },
        "provider_sub_models": sub_map,
        "sections": {
            "image": {
                "Fast": {"default": "Groq", "visible_models": fast_image_video, "hidden_models": fast_hidden},
                "Better": {"default": "Bria", "visible_models": better_image_video, "hidden_models": better_hidden},
                "Upscale / Clean": {"default": "Bria", "visible_models": upscale_image_video, "hidden_models": ["NVIDIA Online"]},
            },
            "video": {
                "Fast": {"default": "Groq", "visible_models": fast_image_video, "hidden_models": fast_hidden},
                "Better": {"default": "Bria", "visible_models": better_image_video, "hidden_models": better_hidden},
                "Upscale / Clean": {"default": "Bria", "visible_models": upscale_image_video, "hidden_models": ["NVIDIA Online"]},
            },
            "ai": {
                "Fast": {
                    "default": "Groq",
                    "visible_models": ai_fast,
                    "hidden_models": ai_fast_hidden,
                    "generation_only": True,
                },
                "Better": {
                    "default": "Bria",
                    "visible_models": ai_better,
                    "hidden_models": ai_hidden,
                    "generation_only": True,
                },
            },
        },
    }


def smart_switch_status() -> dict[str, Any]:
    s = get_settings()
    keys = _configured_keys()
    return {
        "defaults": {
            "Fast": (s.fast_mode_default_provider or "groq").title(),
            "Better": (s.ai_mode_default_provider or "bria").title(),
        },
        "chains": {
            "Fast": [*FAST_MODE_PROVIDERS, *(["kaggle"] if s.kaggle_small_models_enabled else []), "local onnx"],
            "Better": [*BETTER_MODE_PROVIDERS, "local onnx"],
            "Enhance": list(ENHANCEMENT_PROVIDERS),
        },
        "configured": {k: bool(v) for k, v in keys.items()},
        "local_onnx_models": {
            "Fast": (s.offline_fast_model or MODEL_BY_QUALITY["Fast"]).strip(),
            "Better": (s.offline_better_model or MODEL_BY_QUALITY["Better"]).strip(),
        },
        "kaggle_small_models": kaggle_small_models_status(),
        "nvidia_local": nvidia_local_status(),
        "mode_matrix": get_mode_model_matrix(),
    }


_SYNC_LOCK = RLock()
_LIVE_MODEL_CACHE: dict[str, Any] = {
    "signature": None,
    "env_mtime": 0.0,
    "synced_at": 0.0,
    "internet_connected": False,
    "providers": {},
}

PROVIDER_CAPABILITIES: dict[str, dict[str, Any]] = {
    "Groq": {"image_cutout": True, "video_cutout": True, "upscale": True, "generation": True, "online_required": True, "better_allowed": True},
    "NVIDIA NIM": {"image_cutout": True, "video_cutout": True, "upscale": True, "generation": True, "online_required": True, "better_allowed": True},
    "Bria": {"image_cutout": True, "video_cutout": True, "upscale": True, "generation": True, "online_required": True, "fast_allowed": False, "better_allowed": True},
    "OpenRouter": {"image_cutout": False, "video_cutout": False, "upscale": False, "generation": True, "online_required": True, "fast_allowed": False, "better_allowed": True, "ai_mode_only": True},
    "Leonardo v2": {"image_cutout": False, "video_cutout": False, "upscale": True, "generation": True, "online_required": True, "better_allowed": True},
    "OpenAI": {"image_cutout": False, "video_cutout": False, "upscale": False, "generation": True, "online_required": True, "better_allowed": True},
    "Gemini": {"image_cutout": False, "video_cutout": False, "upscale": False, "generation": True, "online_required": True, "better_allowed": True},
    "AIML": {"image_cutout": False, "video_cutout": False, "upscale": True, "generation": True, "online_required": True, "better_allowed": True},
    "NVIDIA Online": {"image_cutout": True, "video_cutout": True, "upscale": False, "generation": False, "online_required": True, "fast_only": True},
    "NVIDIA Offline": {"image_cutout": True, "video_cutout": True, "upscale": True, "generation": False, "online_required": False, "better_allowed": True},
    "Local ONNX": {"image_cutout": True, "video_cutout": True, "upscale": True, "generation": False, "online_required": False, "better_allowed": True},
}


def _env_mtime() -> float:
    mtimes = [0.0]
    for path in (get_bundle_root() / ".env", get_user_env_path()):
        try:
            mtimes.append(path.stat().st_mtime)
        except OSError:
            continue
    return max(mtimes)


def invalidate_model_sync_cache() -> None:
    """Force the next model discovery call to inspect keys, connectivity, and weights fresh."""
    with _SYNC_LOCK:
        _LIVE_MODEL_CACHE["signature"] = None


register_model_change_hook(invalidate_model_sync_cache)


def _detect_installed_onnx_models() -> list[dict[str, Any]]:
    """Return ONLY local ONNX cutout models whose .onnx weights are present on disk."""
    if importlib.util.find_spec("rembg") is None or importlib.util.find_spec("onnxruntime") is None:
        return []
    s = get_settings()
    fast_id = (s.offline_fast_model or MODEL_BY_QUALITY["Fast"]).strip()
    better_id = (s.offline_better_model or MODEL_BY_QUALITY["Better"]).strip()

    models_cfg = Path(s.nvidia_models_dir or "models")
    extra_model_dirs: list[Path] = []
    if models_cfg.is_absolute():
        models_root = models_cfg
    elif getattr(sys, "frozen", False):
        models_root = get_app_data_dir() / models_cfg
        exe_dir = Path(sys.executable).resolve().parent
        extra_model_dirs.extend([exe_dir / models_cfg, exe_dir.parent / models_cfg])
    else:
        models_root = get_bundle_root() / models_cfg
    u2net_override = os.getenv("U2NET_HOME")
    u2net_dir = Path(u2net_override or (Path.home() / ".u2net"))
    rembg_dir = Path(os.getenv("REMBG_HOME") or (Path.home() / ".rembg" / "models"))

    found_stems: list[str] = []
    seen: set[str] = set()
    scan_dirs = [u2net_dir, models_root, *extra_model_dirs] if u2net_override else [u2net_dir, rembg_dir, models_root, *extra_model_dirs]
    for base_dir in scan_dirs:
        if not base_dir.is_dir():
            continue
        for onnx_file in sorted(base_dir.rglob("*.onnx")):
            try:
                if onnx_file.is_file() and onnx_file.stat().st_size > 0 and onnx_file.stem not in seen:
                    seen.add(onnx_file.stem)
                    found_stems.append(onnx_file.stem)
            except OSError:
                continue

    ordered_ids = [mid for mid in (fast_id, better_id) if mid in seen] + [m for m in found_stems if m not in {fast_id, better_id}]
    entries: list[dict[str, Any]] = []
    for mid in ordered_ids:
        role = (
            "Fast local ONNX cutout"
            if mid == fast_id
            else ("Better ONNX alpha matting" if mid == better_id else "Local ONNX segmentation weights")
        )
        entries.append(
            _sub_model_entry(
                mid,
                mid,
                role,
                is_default=(mid == fast_id),
                enabled=True,
                configurable=False,
                source="local",
            )
        )
    return entries


def _extract_openrouter_model_ids(payload: dict[str, Any]) -> list[str]:
    """Select image-capable / flagship multimodal models from OpenRouter /models response."""
    items = payload.get("data") or []
    preferred: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        arch = item.get("architecture") or {}
        out_mods = [str(m).lower() for m in (arch.get("output_modalities") or [])]
        in_mods = [str(m).lower() for m in (arch.get("input_modalities") or [])]
        lower = mid.lower()
        if "image" in out_mods or "image" in in_mods or any(
            tok in lower
            for tok in ("image", "flux", "imagen", "gemini", "gpt-image", "gpt-5", "gpt-4o", "claude", "ideogram", "recraft", "seedream")
        ):
            preferred.append(mid)
    return preferred


def _query_model_list(
    url: str,
    headers: dict[str, str],
    extract_ids: Callable[[dict[str, Any]], list[str]],
    filter_id: Callable[[str], bool],
    configured: list[tuple[str, str]],
    *,
    client: httpx.Client | None = None,
    mode_tier: str | None = None,
    ai_mode_only: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Query a provider model-list endpoint, falling back cleanly to verified configured models."""
    own_client = client is None
    http = client or httpx.Client(timeout=2.5)
    discovered_ids: list[str] = []
    live_verified = False
    try:
        resp = http.get(url, headers=headers)
        if resp.status_code == 200:
            raw_ids = [mid.strip() for mid in extract_ids(resp.json()) if mid and mid.strip()]
            live_verified = True
            cfg_set = {mid for mid, _ in configured}
            discovered_ids = [mid for mid in raw_ids if mid in cfg_set or filter_id(mid)]
    except Exception:
        live_verified = False
    finally:
        if own_client:
            http.close()

    cfg_map = dict(configured)
    ordered_ids: list[str] = []
    for mid, _ in configured:
        if (not live_verified or not discovered_ids or mid in discovered_ids) and mid not in ordered_ids:
            ordered_ids.append(mid)
    for mid in discovered_ids:
        if mid not in ordered_ids:
            ordered_ids.append(mid)
        if len(ordered_ids) >= 8:
            break
    if not ordered_ids:
        ordered_ids = [mid for mid, _ in configured]

    source = "live" if live_verified else "config"
    entries = [
        _sub_model_entry(
            mid,
            mid.split("/")[-1] if mid.startswith(("meta-llama/", "nvidia/", "meta/", "black-forest-labs/", "stabilityai/")) else mid,
            cfg_map.get(mid, f"Live verified ({source})"),
            is_default=(idx == 0),
            enabled=True,
            configurable=False,
            source=source,
            mode_tier=mode_tier,
            ai_mode_only=ai_mode_only,
        )
        for idx, mid in enumerate(ordered_ids)
    ]
    return entries, live_verified


def _resolve_online_provider(
    url: str,
    headers: dict[str, str],
    extract_ids: Callable[[dict[str, Any]], list[str]],
    filter_id: Callable[[str], bool],
    configured: list[tuple[str, str]],
    *,
    force_live: bool,
    client: httpx.Client | None,
    auto_live: bool = False,
    mode_tier: str | None = None,
    ai_mode_only: bool = False,
) -> dict[str, Any]:
    if force_live or auto_live or client is not None:
        subs, live_ok = _query_model_list(
            url,
            headers,
            extract_ids,
            filter_id,
            configured,
            client=client,
            mode_tier=mode_tier,
            ai_mode_only=ai_mode_only,
        )
    else:
        subs = [
            _sub_model_entry(
                m,
                m.split("/")[-1] if m.startswith(("meta-llama/", "nvidia/")) else m,
                role,
                is_default=(i == 0),
                source="config",
                mode_tier=mode_tier,
                ai_mode_only=ai_mode_only,
            )
            for i, (m, role) in enumerate(configured)
        ]
        live_ok = False
    res: dict[str, Any] = {"live_verified": live_ok, "source": "live" if live_ok else "config", "sub_models": subs}
    if mode_tier is not None:
        res["mode_tier"] = mode_tier
    if ai_mode_only:
        res["ai_mode_only"] = True
    return res


def _build_available_provider_submodels(
    *,
    online: bool,
    nv_status: dict[str, Any],
    onnx_entries: list[dict[str, Any]],
    force_live: bool,
    client: httpx.Client | None = None,
) -> dict[str, dict[str, Any]]:
    """Build ONLY usable providers and sub-models from keys, connectivity, and installed weights."""
    s = get_settings()
    providers: dict[str, dict[str, Any]] = {}

    if online and s.groq_api_key.strip():
        cfg = [(s.groq_fast_model, "Fast Groq vision & directive model")]
        if s.groq_better_model and s.groq_better_model != s.groq_fast_model:
            cfg.append((s.groq_better_model, "Better Groq vision model"))
        base = (s.groq_base_url or "https://api.groq.com/openai/v1").strip().rstrip("/")
        providers["Groq"] = _resolve_online_provider(
            f"{base}/models",
            {"Authorization": f"Bearer {s.groq_api_key.strip()}"},
            lambda d: [str(item.get("id") or "") for item in (d.get("data") or [])],
            lambda m: any(tok in m.lower() for tok in ("llama-4", "scout", "maverick", "vision", "llama-3.3")),
            cfg,
            force_live=force_live,
            client=client,
        )

    if online and s.bria_api_key.strip():
        providers["Bria"] = {
            "live_verified": False,
            "source": "config",
            "sub_models": [
                _sub_model_entry("rmbg-2.0", "rmbg-2.0", "remove-bg.bria.ai precision cutout", is_default=True, source="config"),
                _sub_model_entry("FIBO2", "FIBO2", "Bria studio generation & exact upscale", source="config"),
            ],
        }

    if online and s.nvidia_api_key.strip():
        nim_cfg = _nvidia_nim_configured_models(s)
        nim_base = (s.nvidia_nim_base_url or "https://integrate.api.nvidia.com/v1").strip().rstrip("/")
        providers["NVIDIA NIM"] = _resolve_online_provider(
            f"{nim_base}/models",
            {"Authorization": f"Bearer {s.nvidia_api_key.strip()}"},
            lambda d: [str(item.get("id") or "") for item in (d.get("data") or [])],
            lambda m: any(
                tok in m.lower()
                for tok in (
                    "nemotron",
                    "vila",
                    "kosmos",
                    "vision",
                    "flux",
                    "sdxl",
                    "stable-diffusion",
                    "edify",
                    "cosmos",
                    "llama-3.2",
                    "llama-4",
                    "nvclip",
                )
            ),
            nim_cfg,
            force_live=force_live,
            client=client,
        )

    if online and s.openai_api_key.strip():
        cfg = [
            (s.openai_fast_model, "Fast OpenAI image generation"),
            (s.openai_better_model, "Better OpenAI image generation"),
        ]
        if _is_valid_model_id(s.openai_extra_model):
            cfg.append((s.openai_extra_model.strip(), "Configured OpenAI image model"))
        base = (s.openai_base_url or "https://api.openai.com/v1").strip().rstrip("/")
        providers["OpenAI"] = _resolve_online_provider(
            f"{base}/models",
            {"Authorization": f"Bearer {s.openai_api_key.strip()}"},
            lambda d: [str(item.get("id") or "") for item in (d.get("data") or [])],
            lambda m: any(tok in m.lower() for tok in ("gpt-image", "dall-e", "chatgpt-image")),
            cfg,
            force_live=force_live,
            client=client,
        )

    if online and s.gemini_api_key.strip():
        cfg = [(s.gemini_fast_model, "Fast Gemini image generation")]
        if s.gemini_better_model and s.gemini_better_model != s.gemini_fast_model:
            cfg.append((s.gemini_better_model, "Better Gemini model"))
        if _is_valid_model_id(s.gemini_extra_model):
            cfg.append((s.gemini_extra_model.strip(), "Configured Gemini image/video model"))
        base = (s.gemini_base_url or "https://generativelanguage.googleapis.com/v1beta").strip().rstrip("/")
        providers["Gemini"] = _resolve_online_provider(
            f"{base}/models",
            {"x-goog-api-key": s.gemini_api_key.strip()},
            lambda d: [str(item.get("name") or "").removeprefix("models/") for item in (d.get("models") or [])],
            lambda m: any(tok in m.lower() for tok in ("image", "imagen", "veo")),
            cfg,
            force_live=force_live,
            client=client,
        )

    if online and s.aiml_api_key.strip():
        cfg = [
            (s.aiml_fast_model, "AIML Fast image generation"),
            (s.aiml_better_model, "AIML Better studio generation"),
            (s.aiml_subject_model, "AIML subject removal"),
        ]
        base = (s.aiml_base_url or "https://api.aimlapi.com/v1").strip().rstrip("/")
        providers["AIML"] = _resolve_online_provider(
            f"{base}/models",
            {"Authorization": f"Bearer {s.aiml_api_key.strip()}"},
            lambda d: [str(item.get("id") or "") for item in (d.get("data") or [])],
            lambda m: any(tok in m.lower() for tok in ("flux", "bria", "kling", "veo", "luma", "wan")),
            cfg,
            force_live=force_live,
            client=client,
        )

    if online and s.leonardo_api_key.strip():
        cfg = [(m, "Leonardo v2 model") for m in (*LEONARDO_ALL_FAST_MODELS, s.leonardo_better_model)]
        v1 = (s.leonardo_v1_url or "https://cloud.leonardo.ai/api/rest/v1").strip().rstrip("/")
        providers["Leonardo v2"] = _resolve_online_provider(
            f"{v1}/platformModels",
            {"Authorization": f"Bearer {s.leonardo_api_key.strip()}"},
            lambda d: [str(item.get("id") or item.get("name") or "") for item in (d.get("custom_models") or d.get("data") or [])],
            lambda _m: False,
            cfg,
            force_live=force_live,
            client=client,
        )

    if online and s.openrouter_api_key.strip():
        or_default = (
            s.openrouter_better_model.strip()
            if _is_valid_model_id(s.openrouter_better_model)
            else "google/gemini-2.5-flash-image-preview"
        )
        or_cfg = [(or_default, "OpenRouter Better AI Mode model")]
        or_base = (s.openrouter_base_url or "https://openrouter.ai/api/v1").strip().rstrip("/")
        providers["OpenRouter"] = _resolve_online_provider(
            f"{or_base}/models",
            {"Authorization": f"Bearer {s.openrouter_api_key.strip()}"},
            _extract_openrouter_model_ids,
            lambda m: any(
                tok in m.lower()
                for tok in ("image", "flux", "imagen", "gemini", "gpt-image", "gpt-5", "gpt-4o", "claude", "ideogram", "recraft", "seedream")
            ),
            or_cfg,
            force_live=force_live,
            client=client,
            auto_live=True,
            mode_tier="Better",
            ai_mode_only=True,
        )

    if online and s.kaggle_small_models_enabled and s.kaggle_api_key.strip() and s.kaggle_inference_url.strip():
        k_subs = [
            _sub_model_entry(
                s.kaggle_small_model_1 or "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B",
                (s.kaggle_small_model_1 or "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B").split("/")[-1],
                "Kaggle Fast small model · Online required",
                is_default=True,
                source="config",
            ),
            _sub_model_entry(
                s.kaggle_small_model_2 or "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1",
                (s.kaggle_small_model_2 or "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1").split("/")[-1],
                "Kaggle Fast small model · Online required",
                source="config",
            ),
        ]
        for extra in (s.nvidia_online_model_3, s.nvidia_online_model_4):
            if _is_valid_model_id(extra):
                clean_extra = extra.strip()
                k_subs.append(_sub_model_entry(clean_extra, clean_extra.split("/")[-1], "Configured NVIDIA Online model", source="config"))
        providers["NVIDIA Online"] = {"live_verified": False, "source": "config", "sub_models": k_subs}

    fast_info = nv_status.get("fast_model") or {}
    better_info = nv_status.get("better_model") or {}
    fast_present = bool(fast_info.get("weights_present"))
    vl_present = bool(better_info.get("weights_present"))
    fast_id = str(fast_info.get("id") or s.nvidia_fast_model or "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B")
    better_id = str(better_info.get("id") or s.nvidia_better_model or "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1")
    fast_gib = float(fast_info.get("approx_gib") or 6.71)
    vl_gib = float(better_info.get("approx_gib") or 16.26)
    fast_role = str(fast_info.get("role") or "Fast")
    vl_role = str(better_info.get("role") or "Better")
    dl_job = nv_status.get("download_job") or {}
    dl_running = bool(dl_job.get("running"))
    dl_targets = set(dl_job.get("target_models") or [])

    # Always expose both manifest-declared NVIDIA models even when weights_present is False (0 / 2 installed).
    nv_subs: list[dict[str, Any]] = [
        _sub_model_entry(
            fast_id,
            fast_id.split("/")[-1],
            f"{fast_role} · Local Single-GPU (~{fast_gib:.2f} GiB)",
            is_default=(nv_status.get("active_model") in {None, fast_id} or not vl_present),
            enabled=fast_present,
            configurable=not fast_present,
            source="local",
            weights_present=fast_present,
            approx_gib=fast_gib,
            model_role=fast_role,
            status_badge=(
                "Installed locally"
                if fast_present
                else ("Downloading…" if dl_running and fast_id in dl_targets else "Weights not downloaded")
            ),
            download_endpoint="/api/nvidia/download",
        ),
        _sub_model_entry(
            better_id,
            better_id.split("/")[-1],
            f"{vl_role} · Multimodal VL (~{vl_gib:.2f} GiB)",
            is_default=(nv_status.get("active_model") == better_id and vl_present),
            enabled=vl_present,
            configurable=not vl_present,
            source="local",
            weights_present=vl_present,
            approx_gib=vl_gib,
            model_role=vl_role,
            status_badge=(
                "Installed locally"
                if vl_present
                else ("Downloading…" if dl_running and better_id in dl_targets else "Weights not downloaded")
            ),
            download_endpoint="/api/nvidia/download",
        ),
    ]
    providers["NVIDIA Offline"] = {
        "live_verified": False,
        "source": "local",
        "installed_count": int(nv_status.get("installed_count", 0)),
        "total_count": int(nv_status.get("total_count", 2)),
        "weights_present": fast_present or vl_present,
        "download_endpoint": "/api/nvidia/download",
        "sub_models": nv_subs,
    }

    if onnx_entries:
        providers["Local ONNX"] = {"live_verified": False, "source": "local", "sub_models": onnx_entries}

    return providers


def _filter_section_available(
    all_providers: dict[str, dict[str, Any]],
    section: str,
    quality: str,
) -> dict[str, Any]:
    if section == "ai":
        if quality == "Better":
            order = ["Bria", "NVIDIA NIM", "OpenRouter", "Groq", "Leonardo v2", "OpenAI", "Gemini", "AIML"]
            preferred_default = "Bria"
        else:
            order = ["Groq", "NVIDIA NIM", "Leonardo v2", "OpenAI", "Gemini", "AIML"]
            preferred_default = "Groq"
    elif quality == "Fast":
        order = ["Groq", "NVIDIA NIM", "NVIDIA Online", "NVIDIA Offline", "Local ONNX"]
        preferred_default = "Groq"
    elif quality == "Upscale / Clean":
        order = ["Bria", "NVIDIA NIM", "NVIDIA Offline", "Groq", "Local ONNX"]
        preferred_default = "Bria"
    else:
        order = ["Bria", "NVIDIA NIM", "Groq", "NVIDIA Offline", "Local ONNX"]
        preferred_default = "Bria"

    entries: list[dict[str, Any]] = []
    for pid in order:
        pdata = all_providers.get(pid)
        if not pdata:
            continue
        subs = list(pdata["sub_models"])
        if not subs:
            continue
        if pid == "Local ONNX" and quality == "Better":
            # Prefer Better ONNX weight first when entering Better quality.
            subs = sorted(subs, key=lambda m: (0 if "birefnet" in m["id"] else 1))
            subs = [{**m, "default": i == 0} for i, m in enumerate(subs)]
        elif pid == "NVIDIA Offline" and quality in {"Better", "Upscale / Clean"}:
            subs = sorted(subs, key=lambda m: (0 if "Nano-VL" in m["id"] else 1))
            subs = [{**m, "default": i == 0} for i, m in enumerate(subs)]
        prov_entry: dict[str, Any] = {
            "id": pid,
            "label": pid,
            "default": False,
            "live_verified": pdata["live_verified"],
            "source": pdata["source"],
            "sub_models": subs,
        }
        if "weights_present" in pdata:
            prov_entry["weights_present"] = pdata["weights_present"]
        if "installed_count" in pdata:
            prov_entry["installed_count"] = pdata["installed_count"]
        if "total_count" in pdata:
            prov_entry["total_count"] = pdata["total_count"]
        if "download_endpoint" in pdata:
            prov_entry["download_endpoint"] = pdata["download_endpoint"]
        if "mode_tier" in pdata:
            prov_entry["mode_tier"] = pdata["mode_tier"]
        if "ai_mode_only" in pdata:
            prov_entry["ai_mode_only"] = pdata["ai_mode_only"]
        entries.append(prov_entry)

    if section == "ai" and len(entries) >= 2:
        auto_subs = [
            _sub_model_entry(e["id"], f"Smart Route · {e['id']}", f"Routes via available {e['id']}", is_default=(i == 0), source=e["source"])
            for i, e in enumerate(entries)
        ]
        entries.append({
            "id": "Auto",
            "label": "Auto",
            "default": False,
            "live_verified": any(e["live_verified"] for e in entries),
            "source": "router",
            "sub_models": auto_subs,
        })

    ready_fallback = next(
        (e["id"] for e in entries if e.get("weights_present", True) is not False),
        entries[0]["id"] if entries else None,
    )
    default_id = next(
        (e["id"] for e in entries if e["id"] == preferred_default and e.get("weights_present", True) is not False),
        ready_fallback,
    )
    for e in entries:
        e["default"] = e["id"] == default_id

    return {
        "default": default_id,
        "empty": len(entries) == 0,
        "providers": entries,
    }


def _sync_signature(s: Settings, online: bool, nv_status: dict[str, Any], onnx_entries: list[dict[str, Any]]) -> str:
    raw = "|".join([
        f"env={_env_mtime()}",
        f"online={online}",
        f"keys={','.join(f'{k}:{bool(v)}' for k, v in _configured_keys().items())}",
        f"nv={','.join(nv_status.get('installed_models') or [])}:{nv_status.get('active_model')}:dl={bool((nv_status.get('download_job') or {}).get('running'))}",
        f"onnx={','.join(m['id'] for m in onnx_entries)}",
        f"models={s.groq_fast_model},{s.groq_better_model},{s.nvidia_nim_fast_model},{s.nvidia_nim_better_model},{s.openrouter_better_model},{s.openai_fast_model},{s.openai_better_model},{s.openai_extra_model},{s.gemini_fast_model},{s.gemini_better_model},{s.gemini_extra_model},{s.nvidia_online_model_3},{s.nvidia_online_model_4}",
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sync_available_models(
    *,
    force_live: bool = False,
    internet_online: bool | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Inspect .env keys, connectivity, and installed weights to return ONLY usable providers/sub-models."""
    if force_live or _env_mtime() != _LIVE_MODEL_CACHE.get("env_mtime", 0.0):
        get_settings.cache_clear()

    s = get_settings()
    online = bool(is_internet_connected(client=client)) if internet_online is None else bool(internet_online)
    nv_status = nvidia_local_status()
    onnx_entries = _detect_installed_onnx_models()
    sig = _sync_signature(s, online, nv_status, onnx_entries)

    with _SYNC_LOCK:
        cache_hit = not force_live and client is None and _LIVE_MODEL_CACHE.get("signature") == sig
        if cache_hit:
            providers_map = _LIVE_MODEL_CACHE["providers"]
            synced_at = _LIVE_MODEL_CACHE["synced_at"]
        else:
            providers_map = _build_available_provider_submodels(
                online=online,
                nv_status=nv_status,
                onnx_entries=onnx_entries,
                force_live=force_live,
                client=client,
            )
            synced_at = time.time()
            _LIVE_MODEL_CACHE.update({
                "signature": sig,
                "env_mtime": _env_mtime(),
                "synced_at": synced_at,
                "internet_connected": online,
                "providers": providers_map,
            })

    sections = {
        "image": {
            q: _filter_section_available(providers_map, "image", q)
            for q in ("Fast", "Better", "Upscale / Clean")
        },
        "video": {
            q: _filter_section_available(providers_map, "video", q)
            for q in ("Fast", "Better", "Upscale / Clean")
        },
        "ai": {
            q: _filter_section_available(providers_map, "ai", q)
            for q in ("Fast", "Better")
        },
    }
    nv_offline_subs = list((providers_map.get("NVIDIA Offline") or {}).get("sub_models") or [])
    openrouter_info = providers_map.get("OpenRouter") or {}
    return {
        "ok": True,
        "synced": True,
        "live_queried": bool(force_live),
        "synced_at": synced_at,
        "internet_connected": online,
        "available_count": len(providers_map),
        "empty": len(providers_map) == 0,
        "empty_message": "Add an API key or install a local model to unlock models",
        "configured_keys": {k: bool(v) for k, v in _configured_keys().items()},
        "openrouter": {
            "configured": bool(s.openrouter_api_key.strip()),
            "enabled": bool(openrouter_info),
            "mode_tier": "Better",
            "ai_mode_only": True,
            "models": list(openrouter_info.get("sub_models") or []),
        },
        "local_weights": {
            "nvidia": list(nv_status.get("installed_models") or []),
            "nvidia_installed_count": int(nv_status.get("installed_count", 0)),
            "nvidia_total_count": int(nv_status.get("total_count", 2)),
            "nvidia_models": nv_offline_subs,
            "onnx": [m["id"] for m in onnx_entries],
        },
        "nvidia_offline": {
            "installed_count": int(nv_status.get("installed_count", 0)),
            "total_count": int(nv_status.get("total_count", 2)),
            "installed_ratio": nv_status.get("installed_ratio", "0 / 2"),
            "download_endpoint": "/api/nvidia/download",
            "download_job": nv_status.get("download_job", {}),
            "sub_models": nv_offline_subs,
        },
        "available_providers": list(providers_map.keys()),
        "sections": sections,
    }


def get_available_models(
    *,
    internet_online: bool | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Return currently usable providers and sub-models, auto-syncing when settings or local weights change."""
    return sync_available_models(force_live=False, internet_online=internet_online, client=client)
