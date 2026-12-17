"""Leonardo.ai REST v2 & MCP client (Fast Mode, clean upscaling, and remove-bg)."""
from __future__ import annotations

from io import BytesIO
import os
import time
from typing import Any

import httpx
from PIL import Image

from .config import get_settings

ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".webm"}
LEONARDO_V2_SYNC_URL = "https://cloud.leonardo.ai/api/rest/v2/generationssync"
LEONARDO_V2_GEN_URL = "https://cloud.leonardo.ai/api/rest/v2/generations"
LEONARDO_V1_GEN_URL = "https://cloud.leonardo.ai/api/rest/v1/generations"
LEONARDO_V1_INIT_IMAGE_URL = "https://cloud.leonardo.ai/api/rest/v1/init-image"
LEONARDO_MCP_URL = "https://mcp.leonardo.ai/v2/mcp"

LEONARDO_FAST_IMAGE_MODELS = (
    "flux-schnell",
    "lightning-xl",
    "gemini-2.5-flash-image",
    "nano-banana-2-lite",
)
LEONARDO_FAST_VIDEO_MODELS = (
    "motion_2.0-fast",
    "veo-3.1-fast-generate-001",
    "ltxv-2.3-fast",
    "hailuo-2_3-fast",
)
LEONARDO_ALL_FAST_MODELS = LEONARDO_FAST_IMAGE_MODELS + LEONARDO_FAST_VIDEO_MODELS
LEONARDO_ENHANCE_MODEL = "aurora-upscaler-precise"
LEONARDO_REMOVE_BG_MODEL = "remove-bg"


class LeonardoUnavailable(RuntimeError):
    pass


def validate_media_extension(filename: str) -> str:
    ext = os.path.splitext(filename.lower())[1]
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("invalid file extension")
    return ext.lstrip(".")


def _headers(api_key: str) -> dict[str, str]:
    return {
        "accept": "application/json",
        "authorization": f"Bearer {api_key}",
        "content-type": "application/json",
    }


def _safe_error(exc: Exception) -> str:
    msg = str(exc)
    key = get_settings().leonardo_api_key
    if key and key in msg:
        msg = msg.replace(key, "[redacted]")
    return msg


def _raise_for_leonardo_response(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    body = resp.text[:400]
    lower = body.lower()
    if resp.status_code in {401, 403} or "access-denied" in lower:
        raise LeonardoUnavailable(f"Leonardo access-denied ({resp.status_code}). Check LEONARDO_API_KEY permissions.")
    if "invalid file extension" in lower:
        raise ValueError("invalid file extension")
    resp.raise_for_status()


def build_v2_generation_payload(
    *,
    model: str,
    prompt: str,
    width: int = 1024,
    height: int = 1024,
    quantity: int = 1,
    public: bool = False,
    guidances: dict[str, Any] | None = None,
    style_ids: list[str] | None = None,
    prompt_enhance: str | None = None,
    negative_prompt: str | None = None,
) -> dict[str, Any]:
    """Construct OpenAPI /v2/generations schema payload."""
    parameters: dict[str, Any] = {
        "prompt": prompt,
        "width": int(width),
        "height": int(height),
        "quantity": max(1, min(int(quantity), 4)),
    }
    if guidances:
        parameters["guidances"] = guidances
    if style_ids:
        parameters["style_ids"] = list(style_ids)
    if prompt_enhance is not None:
        parameters["prompt_enhance"] = prompt_enhance
    if negative_prompt:
        parameters["negative_prompt"] = negative_prompt
    return {
        "model": model,
        "public": bool(public),
        "parameters": parameters,
    }


def upload_init_image(
    image_bytes: bytes,
    filename: str = "reference.png",
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Upload image bytes via /v1/init-image and return image_id."""
    key = (api_key or get_settings().leonardo_api_key).strip()
    if not key:
        raise LeonardoUnavailable("LEONARDO_API_KEY is not configured.")
    ext = validate_media_extension(filename)
    if ext == "jpeg":
        ext = "jpg"

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        init_resp = http.post(LEONARDO_V1_INIT_IMAGE_URL, headers=_headers(key), json={"extension": ext})
        _raise_for_leonardo_response(init_resp)
        init_data = init_resp.json().get("uploadInitImage") or {}
        image_id = init_data.get("id")
        presigned_url = init_data.get("url")
        fields = init_data.get("fields") or {}
        if isinstance(fields, str):
            import json
            fields = json.loads(fields)
        if not image_id or not presigned_url:
            raise LeonardoUnavailable("Leonardo init-image upload response missing id or url.")

        upload_resp = http.post(
            str(presigned_url),
            data=fields,
            files={"file": (filename, image_bytes, f"image/{'jpeg' if ext == 'jpg' else ext}")},
        )
        _raise_for_leonardo_response(upload_resp)
        return str(image_id)
    except (LeonardoUnavailable, ValueError):
        raise
    except Exception as exc:
        raise LeonardoUnavailable(f"Leonardo init-image upload failed: {_safe_error(exc)}") from exc
    finally:
        if own_client:
            http.close()


def _extract_generation_id(payload: dict[str, Any]) -> str | None:
    if isinstance(payload.get("generate"), dict) and payload["generate"].get("generationId"):
        return str(payload["generate"]["generationId"])
    if isinstance(payload.get("sdGenerationJob"), dict) and payload["sdGenerationJob"].get("generationId"):
        return str(payload["sdGenerationJob"]["generationId"])
    if payload.get("generationId"):
        return str(payload["generationId"])
    return None


def poll_generation(
    generation_id: str,
    api_key: str | None = None,
    client: httpx.Client | None = None,
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    """Poll GET /api/rest/v1/generations/{generation_id} until COMPLETE."""
    key = (api_key or get_settings().leonardo_api_key).strip()
    if not key:
        raise LeonardoUnavailable("LEONARDO_API_KEY is not configured.")

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    deadline = time.monotonic() + timeout_s
    delay = 1.0
    try:
        while True:
            resp = http.get(f"{LEONARDO_V1_GEN_URL}/{generation_id}", headers=_headers(key))
            _raise_for_leonardo_response(resp)
            data = resp.json()
            record = data.get("generations_by_pk") or data
            status = str(record.get("status", "")).upper()
            if status == "COMPLETE":
                items = record.get("generated_images") or data.get("generated_images") or []
                if not items:
                    raise LeonardoUnavailable("Leonardo completed without generated_images.")
                first = items[0]
                media_url = first.get("motionMP4URL") or first.get("url")
                if not media_url:
                    raise LeonardoUnavailable("Leonardo generation output URL missing.")
                return {
                    "generation_id": generation_id,
                    "media_url": str(media_url),
                    "media_type": "video" if first.get("motionMP4URL") else "image",
                    "image_id": first.get("id"),
                }
            if status in {"FAILED", "CANCELLED"}:
                raise LeonardoUnavailable(f"Leonardo generation {generation_id} ended with {status}.")
            if time.monotonic() >= deadline:
                raise LeonardoUnavailable(f"Leonardo generation {generation_id} timed out.")
            time.sleep(min(delay, 3.0))
            delay = min(delay * 1.4, 3.0)
    finally:
        if own_client:
            http.close()


def _select_fast_model(prompt: str, workflow: str, requested_model: str | None = None) -> str:
    settings = get_settings()
    if requested_model and requested_model in LEONARDO_ALL_FAST_MODELS:
        return requested_model
    lower = f"{workflow} {prompt}".lower()
    if any(word in lower for word in ("video", "motion", "clip", "camera movement: dolly", "fpv")) and "image" not in lower:
        # Use fast video model only when explicit video generation is requested;
        # still-frame workflows use fast image models for preview compatibility.
        if requested_model in LEONARDO_FAST_VIDEO_MODELS:
            return requested_model
    return settings.leonardo_fast_model if settings.leonardo_fast_model in LEONARDO_ALL_FAST_MODELS else "flux-schnell"


def generate_fast_v2(
    prompt: str,
    *,
    references: list[bytes] | None = None,
    workflow: str = "Generate & Motion",
    fast_model: str | None = None,
    width: int = 1024,
    height: int = 1024,
    quantity: int = 1,
    style_ids: list[str] | None = None,
    prompt_enhance: str = "OFF",
    negative_prompt: str | None = None,
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run Fast Mode generation/edit via Leonardo v2 POST /generations and poll generationId."""
    key = (api_key or get_settings().leonardo_api_key).strip()
    if not key:
        raise LeonardoUnavailable("LEONARDO_API_KEY is not configured.")
    if not prompt.strip():
        raise LeonardoUnavailable("A creative prompt is required for Leonardo Fast generation.")

    model = _select_fast_model(prompt, workflow, fast_model)
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        guidances = None
        if references:
            ref_entries = []
            for idx, ref_bytes in enumerate(references[:4]):
                img_id = upload_init_image(ref_bytes, filename=f"ref_{idx}.png", api_key=key, client=http)
                ref_entries.append({"image": {"id": img_id, "type": "UPLOADED"}})
            guidances = {"image_reference": ref_entries}

        payload = build_v2_generation_payload(
            model=model,
            prompt=prompt,
            width=width,
            height=height,
            quantity=quantity,
            public=False,
            guidances=guidances,
            style_ids=style_ids,
            prompt_enhance=prompt_enhance,
            negative_prompt=negative_prompt,
        )
        resp = http.post(LEONARDO_V2_GEN_URL, headers=_headers(key), json=payload)
        _raise_for_leonardo_response(resp)
        body = resp.json()
        gen_id = _extract_generation_id(body)
        if not gen_id:
            raise LeonardoUnavailable("Leonardo v2 response did not include a generationId.")

        polled = poll_generation(gen_id, api_key=key, client=http)
        dl = http.get(polled["media_url"])
        _raise_for_leonardo_response(dl)
        head = dl.content[:256].lstrip().lower()
        if not dl.content or head.startswith((b"<!doctype", b"<html", b'{"error"', b'{"detail"')):
            raise LeonardoUnavailable("Leonardo media URL returned an invalid or empty payload.")
        return dl.content, {
            "provider": "Leonardo v2",
            "model": model,
            "generation_id": gen_id,
            "media_type": polled["media_type"],
            "source_url": polled["media_url"],
        }
    except (LeonardoUnavailable, ValueError):
        raise
    except Exception as exc:
        raise LeonardoUnavailable(f"Leonardo v2 request failed: {_safe_error(exc)}") from exc
    finally:
        if own_client:
            http.close()


def remove_bg_sync(
    image_id: str,
    api_key: str | None = None,
    sync: bool = True,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    key = (api_key or get_settings().leonardo_api_key).strip()
    if not key:
        raise LeonardoUnavailable("LEONARDO_API_KEY is not configured.")
    url = LEONARDO_V2_SYNC_URL if sync else LEONARDO_V2_GEN_URL
    payload: dict[str, Any] = {
        "model": LEONARDO_REMOVE_BG_MODEL,
        "public": False,
        "parameters": {
            "size": "auto",
            "type": "auto",
            "format": "png",
            "guidances": {"image_reference": [{"image": {"id": image_id, "type": "UPLOADED"}}]},
        },
    }
    if sync:
        payload["ephemeral"] = True

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        resp = http.post(url, headers=_headers(key), json=payload)
        _raise_for_leonardo_response(resp)
        return resp.json()
    finally:
        if own_client:
            http.close()


def enhance_aurora_clean(
    image_bytes: bytes,
    filename: str = "image.png",
    upscale_factor: float = 2.0,
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run clean image enhancement via Leonardo aurora-upscaler-precise."""
    key = (api_key or get_settings().leonardo_api_key).strip()
    if not key:
        raise LeonardoUnavailable("LEONARDO_API_KEY is not configured.")
    im = Image.open(BytesIO(image_bytes))
    w, h = im.size
    factor = max(1, min(round(upscale_factor), 2))
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        image_id = upload_init_image(image_bytes, filename=filename, api_key=key, client=http)
        payload = {
            "model": LEONARDO_ENHANCE_MODEL,
            "public": False,
            "parameters": {
                "height": h,
                "width": w,
                "upscale_factor": factor,
                "upscale_mode": "clean",
                "guidances": {"image_reference": [{"image": {"id": image_id, "type": "UPLOADED"}}]},
            },
        }
        resp = http.post(LEONARDO_V2_GEN_URL, headers=_headers(key), json=payload)
        _raise_for_leonardo_response(resp)
        gen_id = _extract_generation_id(resp.json())
        if not gen_id:
            raise LeonardoUnavailable("Leonardo aurora upscaler did not return generationId.")
        polled = poll_generation(gen_id, api_key=key, client=http)
        dl = http.get(polled["media_url"])
        _raise_for_leonardo_response(dl)
        head = dl.content[:256].lstrip().lower()
        if not dl.content or head.startswith((b"<!doctype", b"<html", b'{"error"', b'{"detail"')):
            raise LeonardoUnavailable("Leonardo upscaler returned an invalid or empty image payload.")
        return dl.content, {
            "provider": "Leonardo v2",
            "model": LEONARDO_ENHANCE_MODEL,
            "generation_id": gen_id,
            "source_url": polled["media_url"],
        }
    except (LeonardoUnavailable, ValueError):
        raise
    except Exception as exc:
        raise LeonardoUnavailable(f"Leonardo enhancement failed: {_safe_error(exc)}") from exc
    finally:
        if own_client:
            http.close()


def generate_better_v2(
    prompt: str,
    *,
    references: list[bytes] | None = None,
    workflow: str = "Generate & Motion",
    width: int = 1024,
    height: int = 1024,
    quantity: int = 1,
    style_ids: list[str] | None = None,
    negative_prompt: str | None = None,
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run high-precision Better Mode generation via Leonardo v2 with prompt enhancement enabled."""
    s = get_settings()
    better_model = s.leonardo_better_model or "lucid-origin"
    return generate_fast_v2(
        prompt,
        references=references,
        workflow=workflow,
        fast_model=better_model,
        width=width,
        height=height,
        quantity=quantity,
        style_ids=style_ids,
        prompt_enhance="ON",
        negative_prompt=negative_prompt,
        api_key=api_key,
        client=client,
    ) if better_model in LEONARDO_ALL_FAST_MODELS else _generate_v2_with_model(
        better_model,
        prompt,
        references=references,
        width=width,
        height=height,
        quantity=quantity,
        style_ids=style_ids,
        prompt_enhance="ON",
        negative_prompt=negative_prompt,
        api_key=api_key,
        client=client,
    )


def _generate_v2_with_model(
    model: str,
    prompt: str,
    *,
    references: list[bytes] | None = None,
    width: int = 1024,
    height: int = 1024,
    quantity: int = 1,
    style_ids: list[str] | None = None,
    prompt_enhance: str = "ON",
    negative_prompt: str | None = None,
    api_key: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[bytes, dict[str, Any]]:
    key = (api_key or get_settings().leonardo_api_key).strip()
    if not key:
        raise LeonardoUnavailable("LEONARDO_API_KEY is not configured.")
    if not prompt.strip():
        raise LeonardoUnavailable("A creative prompt is required for Leonardo generation.")

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        guidances = None
        if references:
            ref_entries = []
            for idx, ref_bytes in enumerate(references[:4]):
                img_id = upload_init_image(ref_bytes, filename=f"ref_{idx}.png", api_key=key, client=http)
                ref_entries.append({"image": {"id": img_id, "type": "UPLOADED"}})
            guidances = {"image_reference": ref_entries}

        payload = build_v2_generation_payload(
            model=model,
            prompt=prompt,
            width=width,
            height=height,
            quantity=quantity,
            public=False,
            guidances=guidances,
            style_ids=style_ids,
            prompt_enhance=prompt_enhance,
            negative_prompt=negative_prompt,
        )
        resp = http.post(LEONARDO_V2_GEN_URL, headers=_headers(key), json=payload)
        _raise_for_leonardo_response(resp)
        gen_id = _extract_generation_id(resp.json())
        if not gen_id:
            raise LeonardoUnavailable("Leonardo v2 response did not include a generationId.")
        polled = poll_generation(gen_id, api_key=key, client=http)
        dl = http.get(polled["media_url"])
        _raise_for_leonardo_response(dl)
        head = dl.content[:256].lstrip().lower()
        if not dl.content or head.startswith((b"<!doctype", b"<html", b'{"error"', b'{"detail"')):
            raise LeonardoUnavailable("Leonardo media URL returned an invalid or empty payload.")
        return dl.content, {
            "provider": "Leonardo v2",
            "model": model,
            "generation_id": gen_id,
            "media_type": polled["media_type"],
            "source_url": polled["media_url"],
        }
    except (LeonardoUnavailable, ValueError):
        raise
    except Exception as exc:
        raise LeonardoUnavailable(f"Leonardo Better v2 failed: {_safe_error(exc)}") from exc
    finally:
        if own_client:
            http.close()


def config_status() -> dict[str, Any]:
    s = get_settings()
    return {
        "configured": bool(s.leonardo_api_key),
        "mcp_url": s.leonardo_mcp_url,
        "fast_models": list(LEONARDO_ALL_FAST_MODELS),
        "better_model": s.leonardo_better_model,
        "supported_routes": ["/generations", "/generationssync", "v1/generations", "v1/init-image"],
        "implemented": True,
    }
