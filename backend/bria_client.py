"""Bria AI Better Mode, cutout/refinement (remove-bg.bria.ai), and enhancement client."""
from __future__ import annotations

import base64
from io import BytesIO
import time
from typing import Any

import httpx
from PIL import Image

from .config import get_settings
from .cutout_engine import decode_image_rgba

BRIA_BASE_URL = "https://engine.prod.bria-api.com"
BRIA_REMOVE_BG_WEB_URL = "https://remove-bg.bria.ai/"
BRIA_USER_AGENT = "BriaSkills/1.4.0"
BRIA_LOOK_STYLES = {"kodak_film", "hard_flash", "hazy_dreamy", "rough_realism"}


class BriaUnavailable(RuntimeError):
    pass


def _bria_origin() -> str:
    raw = (get_settings().bria_base_url or BRIA_BASE_URL).strip().rstrip("/")
    for suffix in ("/v2", "/v1"):
        if raw.endswith(suffix):
            return raw[: -len(suffix)]
    return raw


def _bria_headers(api_key: str) -> dict[str, str]:
    return {
        "api_token": api_key,
        "Content-Type": "application/json",
        "User-Agent": BRIA_USER_AGENT,
    }


def _safe_error(exc: Exception) -> str:
    msg = str(exc)
    key = get_settings().bria_api_key
    if key and key in msg:
        msg = msg.replace(key, "[redacted]")
    return msg


def _normalize_image_b64(image_bytes: bytes) -> tuple[str, int, int]:
    im, _ = decode_image_rgba(image_bytes)
    w, h = im.size
    buf = BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii"), w, h


def _poll_bria_status(client: httpx.Client, status_url: str, headers: dict[str, str], timeout_s: float = 90.0) -> str:
    deadline = time.monotonic() + timeout_s
    delay = 1.0
    while True:
        resp = client.get(status_url, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        status = str(payload.get("status", "")).upper()
        if status == "COMPLETED":
            result = payload.get("result") or {}
            image_url = result.get("image_url")
            if not image_url:
                raise BriaUnavailable("Bria completed without returning an image_url.")
            return str(image_url)
        if status in {"FAILED", "ERROR", "CANCELLED"}:
            raise BriaUnavailable(f"Bria job failed ({status}).")
        if time.monotonic() >= deadline:
            raise BriaUnavailable("Bria request timed out before completion.")
        time.sleep(min(delay, 3.0))
        delay = min(delay * 1.4, 3.0)


def _extract_bria_image_bytes(http: httpx.Client, body: dict[str, Any], headers: dict[str, str]) -> tuple[bytes, str]:
    result_url: str | None = None
    if isinstance(body.get("result"), dict) and body["result"].get("image_url"):
        result_url = str(body["result"]["image_url"])
    elif isinstance(body.get("result"), list) and body["result"] and isinstance(body["result"][0], list) and body["result"][0]:
        result_url = str(body["result"][0][0])
    elif body.get("result_url"):
        result_url = str(body["result_url"])
    elif body.get("status_url"):
        result_url = _poll_bria_status(http, str(body["status_url"]), headers)
    elif body.get("image_url"):
        result_url = str(body["image_url"])

    if not result_url:
        raise BriaUnavailable("Bria response did not include an output image URL or status_url.")

    dl = http.get(result_url)
    dl.raise_for_status()
    content = dl.content
    head = content[:256].lstrip().lower()
    if not content or head.startswith((b"<!doctype", b"<html", b'{"error"', b'{"detail"')):
        raise BriaUnavailable("Bria output download returned an invalid or empty media payload.")
    return content, result_url


def enhance_image_bria(
    image_bytes: bytes,
    upscale_factor: float = 2.0,
    preserve_alpha: bool = True,
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run Bria image enhancement via /v2/image/upscale/exact or /v2/image/edit/enhance."""
    key = (api_key or get_settings().bria_api_key).strip()
    if not key:
        raise BriaUnavailable("BRIA_API_KEY is not configured.")
    if not image_bytes:
        raise BriaUnavailable("An image is required for Bria enhancement.")

    origin = _bria_origin()
    b64_img, w, h = _normalize_image_b64(image_bytes)
    pixels = w * h
    if pixels > 16_800_000:
        raise BriaUnavailable("Input exceeds Bria's 16.8 MP maximum image size.")

    factor = max(1.0, min(float(upscale_factor), 4.0))
    if pixels * (factor * factor) > 70_000_000:
        max_allowed = max(1.0, (70_000_000 / float(pixels)) ** 0.5)
        factor = round(min(factor, max_allowed), 2)

    use_exact = min(w, h) >= 256 and factor > 1.0
    endpoint = f"{origin}/v2/image/upscale/exact" if use_exact else f"{origin}/v2/image/edit/enhance"
    payload: dict[str, Any] = {"image": b64_img}
    if use_exact:
        payload.update({
            "model": "FIBO2",
            "upscale_factor": factor,
            "preserve_alpha": preserve_alpha,
            "sync": False,
        })

    headers = _bria_headers(key)
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        resp = http.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        body = resp.json()
        out_bytes, result_url = _extract_bria_image_bytes(http, body, headers)
        return out_bytes, {
            "provider": "Bria",
            "model": "FIBO2" if use_exact else "bria-enhance",
            "endpoint": endpoint,
            "upscale_factor": factor if use_exact else 1.0,
            "request_id": body.get("request_id"),
            "source_url": result_url,
        }
    except BriaUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        raise BriaUnavailable(f"Bria API error ({exc.response.status_code}): {_safe_error(exc)}") from exc
    except Exception as exc:
        raise BriaUnavailable(f"Bria connection failed: {_safe_error(exc)}") from exc
    finally:
        if own_client:
            http.close()


def remove_background_bria(
    image_bytes: bytes,
    prompt: str = "",
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run Bria RMBG-2.0 or guided background removal compatible with remove-bg.bria.ai workflows."""
    key = (api_key or get_settings().bria_api_key).strip()
    if not key:
        raise BriaUnavailable("BRIA_API_KEY is not configured.")
    origin = _bria_origin()
    b64_img, _, _ = _normalize_image_b64(image_bytes)
    headers = _bria_headers(key)
    guided_prompt = prompt.strip()

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        endpoint = f"{origin}/v2/image/edit/remove_background"
        payload: dict[str, Any] = {"image": b64_img}
        if guided_prompt:
            guided_url = f"{origin}/v2/image/edit/remove_background/guided"
            resp = http.post(guided_url, headers=headers, json={"image": b64_img, "prompt": guided_prompt})
            if resp.status_code == 404:
                resp = http.post(endpoint, headers=headers, json=payload)
            else:
                endpoint = guided_url
        else:
            resp = http.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        body = resp.json()
        out_bytes, result_url = _extract_bria_image_bytes(http, body, headers)
        return out_bytes, {
            "provider": "Bria",
            "model": "rmbg-2.0",
            "endpoint": endpoint,
            "remove_bg_web": get_settings().bria_remove_bg_web_url or BRIA_REMOVE_BG_WEB_URL,
            "source_url": result_url,
        }
    except BriaUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        raise BriaUnavailable(f"Bria API error ({exc.response.status_code}): {_safe_error(exc)}") from exc
    except Exception as exc:
        raise BriaUnavailable(f"Bria cutout failed: {_safe_error(exc)}") from exc
    finally:
        if own_client:
            http.close()


def run_bria_workflow(
    workflow: str,
    prompt: str,
    references: list[bytes] | None = None,
    *,
    aspect_ratio: str = "1:1",
    look: str | None = None,
    resolution: str = "1MP",
    upscale_factor: float = 2.0,
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Unified Better Mode Bria dispatcher covering cutout, Fibo 2 gen/edit, enhance, and product scenes."""
    key = (api_key or get_settings().bria_api_key).strip()
    if not key:
        raise BriaUnavailable("BRIA_API_KEY is not configured.")

    if workflow == "Upscale & Enhance":
        if not references:
            raise BriaUnavailable("Upload a reference image to run Bria Upscale & Enhance.")
        return enhance_image_bria(references[0], upscale_factor=upscale_factor, preserve_alpha=True, api_key=key, client=client)

    refs = references or []
    lower_prompt = prompt.lower()
    if refs and any(k in lower_prompt for k in ("remove background", "remove bg", "cutout", "transparent png")):
        return remove_background_bria(refs[0], prompt=prompt if "without" in lower_prompt or "only" in lower_prompt else "", api_key=key, client=client)

    origin = _bria_origin()
    headers = _bria_headers(key)
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        if workflow == "Smart Edit & Multi-Ref" and refs:
            endpoint = f"{origin}/v2/image/edit"
            payload: dict[str, Any] = {
                "images": [_normalize_image_b64(r)[0] for r in refs[:4]],
                "instruction": prompt or "Refine edit seamlessly preserving subject details.",
            }
            model_name = "fibo-2-edit"
        elif workflow == "Erase & Relight" and refs:
            if "erase" in lower_prompt and "foreground" in lower_prompt:
                endpoint = f"{origin}/v2/image/edit/erase_foreground"
                payload = {"image": _normalize_image_b64(refs[0])[0]}
            else:
                endpoint = f"{origin}/v2/image/edit/replace_background"
                payload = {"image": _normalize_image_b64(refs[0])[0], "prompt": prompt or "studio lighting background"}
            model_name = "fibo-2-relight"
        elif workflow == "Creator / Product Studio" and refs:
            endpoint = f"{origin}/v1/product/lifestyle_shot_by_text"
            payload = {
                "file": _normalize_image_b64(refs[0])[0],
                "scene_description": prompt or "clean modern studio surface, soft directional lighting",
                "placement_type": "automatic",
                "mode": "high_control",
                "sync": True,
            }
            model_name = "bria-product-studio"
        else:
            endpoint = f"{origin}/v2/image/generate"
            payload = {
                "prompt": prompt,
                "aspect_ratio": aspect_ratio if aspect_ratio in {"1:1", "16:9", "9:16", "4:5", "5:4"} else "1:1",
                "resolution": resolution if resolution in {"1MP", "4MP"} else "1MP",
            }
            if refs:
                payload["images"] = [_normalize_image_b64(refs[0])[0]]
            elif look and look in BRIA_LOOK_STYLES:
                payload["style"] = look
            if workflow == "Creator / Product Studio":
                payload["style_id"] = "photoreal"
            model_name = "fibo-2"

        resp = http.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        body = resp.json()
        out_bytes, result_url = _extract_bria_image_bytes(http, body, headers)
        return out_bytes, {
            "provider": "Bria",
            "model": model_name,
            "endpoint": endpoint,
            "request_id": body.get("request_id"),
            "source_url": result_url,
        }
    except BriaUnavailable:
        raise
    except httpx.HTTPStatusError as exc:
        raise BriaUnavailable(f"Bria API error ({exc.response.status_code}): {_safe_error(exc)}") from exc
    except Exception as exc:
        raise BriaUnavailable(f"Bria workflow failed: {_safe_error(exc)}") from exc
    finally:
        if own_client:
            http.close()
