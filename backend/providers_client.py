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
from .cutout_engine import MODEL_BY_QUALITY, CutoutError, enhance_image_local, process_image_local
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

FAST_MODE_PROVIDERS = ("groq", "leonardo v2", "openai", "gemini", "aiml")
BETTER_MODE_PROVIDERS = ("bria", "leonardo v2", "openai", "gemini", "aiml", "groq")
ENHANCEMENT_PROVIDERS = ("bria", "groq", "leonardo v2", "openai", "gemini", "aiml", "local onnx")
ALL_SMART_PROVIDERS = (
    "bria",
    "groq",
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


class ProviderUnavailable(RuntimeError):
    pass


def _save_output_asset(raw_bytes: bytes, suffix: str = ".png") -> tuple[str, str]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{suffix}"
    (DATA_DIR / name).write_bytes(raw_bytes)
    return name, f"/api/download/{name}"


def _safe_error(exc: Exception, secret: str) -> str:
    msg = str(exc)
    if secret and secret in msg:
        msg = msg.replace(secret, "[redacted]")
    return msg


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
                    ref_bytes,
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
    chosen = (model_override or "").strip()
    model = chosen if chosen and not chosen.startswith("slot-") else (
        (s.openai_better_model or "gpt-image-1") if mode == "Better" else (s.openai_fast_model or "gpt-image-1-mini")
    )
    headers = {"Authorization": f"Bearer {key}"}

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        if references:
            files = [("image[]", (f"ref_{i}.png", b, "image/png")) for i, b in enumerate(references[:4])]
            resp = http.post(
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
            resp = http.post(
                f"{base}/images/generations",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
        resp.raise_for_status()
        item = (resp.json().get("data") or [{}])[0]
        if item.get("b64_json"):
            out_bytes = base64.b64decode(item["b64_json"])
        elif item.get("url"):
            dl = http.get(str(item["url"]))
            dl.raise_for_status()
            out_bytes = dl.content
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
    chosen = (model_override or "").strip()
    model = chosen if chosen and not chosen.startswith("slot-") else (
        (s.gemini_better_model or "gemini-2.5-flash-image") if mode == "Better" else (s.gemini_fast_model or "gemini-2.5-flash-image")
    )
    url = f"{base}/models/{model}:generateContent"

    parts: list[dict[str, Any]] = [{"text": prompt}]
    for ref in (references or [])[:4]:
        parts.append({"inlineData": {"mimeType": "image/png", "data": base64.b64encode(ref).decode("ascii")}})

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
    }
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        resp = http.post(
            url,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        candidates = resp.json().get("candidates") or []
        for cand in candidates:
            for part in (cand.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    return base64.b64decode(inline["data"]), {"provider": "Gemini", "model": model}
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
    chosen = (model_override or "").strip()
    is_subject = bool(references and any(k in prompt.lower() for k in ("remove background", "remove bg", "cutout")))
    if chosen and not chosen.startswith("slot-"):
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
        payload["image_url"] = f"data:image/png;base64,{base64.b64encode(references[0]).decode('ascii')}"

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        resp = http.post(
            f"{base}/images/generations",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        body = resp.json()
        item = (body.get("data") or body.get("images") or [{}])[0]
        if item.get("b64_json"):
            out_bytes = base64.b64decode(item["b64_json"])
        elif item.get("url"):
            dl = http.get(str(item["url"]))
            dl.raise_for_status()
            out_bytes = dl.content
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
        b64 = base64.b64encode(references[0]).decode("ascii")
        content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

    own_client = client is None
    http = client or httpx.Client(timeout=30.0)
    try:
        resp = http.post(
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
        choices = resp.json().get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        return {"provider": "Groq", "model": model, "directive": text or prompt}
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise ProviderUnavailable(f"Groq ({mode}) failed: {_safe_error(exc, key)}") from exc
    finally:
        if own_client:
            http.close()


def _configured_keys() -> dict[str, str]:
    s = get_settings()
    kaggle_ready = "configured" if (s.kaggle_small_models_enabled and s.kaggle_api_key.strip() and s.kaggle_inference_url.strip()) else ""
    return {
        "bria": s.bria_api_key.strip(),
        "groq": s.groq_api_key.strip(),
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


def _local_onnx_fallback(
    mode: str,
    workflow: str,
    references: list[bytes] | None,
    upscale_factor: float,
    switched_from: list[dict[str, str]],
    *,
    groq_info: dict[str, Any] | None = None,
    nvidia_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run genuine local ONNX processing when an image exists, or fail cleanly without fabricating."""
    nv_active = bool(nvidia_info and nvidia_info.get("available"))
    if not references:
        reasons = "; ".join(f"{s['provider']}: {s['reason']}" for s in switched_from) or "No online provider available"
        extra_parts = []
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
        model_label = local_meta["active_provider"]
    else:
        quality = "Better" if mode == "Better" else "Fast"
        out_bytes, local_meta = process_image_local(references[0], quality=quality, backdrop="Alpha")
        model_label = MODEL_BY_QUALITY[quality]

    name, url = _save_output_asset(out_bytes)
    prefixes = []
    if nv_active:
        prefixes.append("NVIDIA Local")
    if groq_info:
        prefixes.append("Groq")
    prefixes.append("Local ONNX")
    provider_label = " + ".join(prefixes)
    return {
        "ok": True,
        "provider": provider_label,
        "model": nvidia_info["model"] if nv_active and nvidia_info else model_label,
        "onnx_model": model_label,
        "nvidia_model": nvidia_info["model"] if nvidia_info else None,
        "nvidia_active": nv_active,
        "nvidia_guidance": nvidia_info.get("guidance") if nvidia_info else None,
        "mode": mode,
        "engine_used": local_meta.get("tier", "local-onnx"),
        "offline_fallback": True,
        "switched_from": switched_from,
        "groq_directive": groq_info["directive"] if groq_info else None,
        "download": url,
        "image_url": url,
        "filename": name,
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
        chosen_leo = sub_model if sub_model and not sub_model.startswith("slot-") else fast_model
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
        nv_info = guide_with_nvidia(
            workspace="ai",
            mode="Upscale / Clean" if workflow == "Upscale & Enhance" else normalized_mode,
            prompt=prompt,
            image_bytes=references[0] if references else None,
            client=client,
        )
        return _local_onnx_fallback(normalized_mode, workflow, references, upscale_factor, [], nvidia_info=nv_info)

    if p == "kaggle" and normalized_mode != "Fast":
        raise ProviderUnavailable(KAGGLE_FAST_ONLY_ERROR)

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
                return _local_onnx_fallback(normalized_mode, workflow, references, upscale_factor, [], nvidia_info=nvidia_info)
    else:
        order = _smart_order(p, normalized_mode, workflow)
        switched_from_init = []

    if not smart_switch and order:
        order = [order[0]]

    keys = _configured_keys()
    tinyfish_ctx = search_reference_sync(prompt, client=client) if prompt.strip() else {"available": False, "offline": True, "results": []}
    switched_from: list[dict[str, str]] = list(switched_from_init)
    groq_info: dict[str, Any] | None = None
    effective_prompt = nvidia_info["guidance"] if nvidia_info.get("available") and nvidia_info.get("guidance") else prompt

    for candidate in order:
        if candidate == "local onnx":
            continue
        if not keys.get(candidate):
            switched_from.append({"provider": candidate, "reason": "API key not configured"})
            continue

        if candidate == "groq":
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

        if candidate == "bria" and normalized_mode == "Fast" and workflow != "Upscale & Enhance":
            switched_from.append({"provider": "bria", "reason": "Excluded from general Fast Mode; routing cleanly"})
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
                sub_model=sub_model,
                width=width,
                height=height,
                quantity=quantity,
                style_ids=style_ids,
                prompt_enhance=prompt_enhance,
                negative_prompt=negative_prompt,
                upscale_factor=upscale_factor,
                aspect_ratio=aspect_ratio,
                look=look,
                client=client,
            )
            is_video = meta.get("media_type") == "video"
            ext = ".mp4" if is_video else ".png"
            mime = "video/mp4" if is_video else "image/png"
            name, url = _save_output_asset(out_bytes, suffix=ext)
            storage_info = _stage_online_ai_output(out_bytes, name, mime, "ai-mode-output", client=client)

            prefixes = []
            if nvidia_info.get("available"):
                prefixes.append("NVIDIA Local")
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
                "mode": normalized_mode,
                "engine_used": f"cloud-{normalized_mode.lower()}",
                "offline_fallback": False,
                "switched_from": switched_from,
                "groq_directive": groq_info["directive"] if groq_info else None,
                "tinyfish": tinyfish_ctx,
                "download": url,
                "image_url": url,
                "filename": name,
                "meta": meta,
                "storage": storage_info,
                "staged_references": staged_refs,
                "status": f"{normalized_mode} Mode · {active_label} ({meta['model']}){switch_note}",
            }
        except (BriaUnavailable, LeonardoUnavailable, KaggleUnavailable, ProviderUnavailable) as exc:
            switched_from.append({"provider": candidate, "reason": str(exc)})

    return _local_onnx_fallback(normalized_mode, workflow, references, upscale_factor, switched_from, groq_info=groq_info, nvidia_info=nvidia_info)


def enhance_image(
    image_bytes: bytes,
    provider: str = "Auto",
    upscale_factor: float = 2.0,
    preserve_alpha: bool = True,
    prompt: str = "",
    mode: str = "Fast",
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    return route_ai(
        provider,
        mode,
        prompt or "Upscale and enhance sharpness and detail clarity cleanly.",
        [image_bytes],
        workflow="Upscale & Enhance",
        upscale_factor=upscale_factor,
        client=client,
    )


AI_GENERATION_PROVIDERS = ("Auto", "Groq", "Bria", "Leonardo v2", "OpenAI", "Gemini", "AIML")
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
) -> dict[str, Any]:
    return {
        "id": model_id,
        "label": label,
        "role": role,
        "default": is_default,
        "enabled": enabled,
        "configurable": configurable,
        "source": source,
    }


def _provider_sub_models_map(online: bool, nv_status: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    s = get_settings()
    nv_online_slot3 = s.nvidia_online_model_3.strip()
    nv_online_slot4 = s.nvidia_online_model_4.strip()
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
    if s.gemini_extra_model.strip():
        gemini_subs.append(_sub_model_entry(s.gemini_extra_model.strip(), s.gemini_extra_model.strip(), "Configured GEMINI_EXTRA_MODEL"))
    else:
        gemini_subs.append(_sub_model_entry("slot-gemini-extra", "Set GEMINI_EXTRA_MODEL in .env", "Optional configurable Gemini model", enabled=False, configurable=True, source="env"))

    openai_subs = [
        _sub_model_entry(s.openai_fast_model, s.openai_fast_model, "Fast OpenAI image generation", is_default=True),
        _sub_model_entry(s.openai_better_model, s.openai_better_model, "Better OpenAI image generation"),
    ]
    if s.openai_extra_model.strip():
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

    return {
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
    extra_nv_online = bool(s.nvidia_online_model_3.strip() or s.nvidia_online_model_4.strip())

    fast_image_video = [
        _model_entry("Groq", "Groq", "Default · Fast boundary & subject detection", is_default=True, capabilities=["boundary", "fast"], sub_models=sub_map["Groq"]),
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
        _model_entry("Groq", "Groq", "Complex edge vision verification", capabilities=["analysis", "refine"], sub_models=sub_map["Groq"]),
        _model_entry("NVIDIA Offline", "NVIDIA Offline", "Local Nano-VL-8B-V1 multimodal refinement", capabilities=["analysis", "offline"], sub_models=sub_map["NVIDIA Offline"]),
        _model_entry("Local ONNX", "Local ONNX", f"{s.offline_better_model} alpha matting", capabilities=["cutout", "offline"], sub_models=sub_map["Local ONNX"]),
    ]
    better_hidden = ["NVIDIA Online"]

    upscale_image_video = [
        _model_entry("Bria", "Bria", "Default · FIBO2 / exact upscale", is_default=True, capabilities=["enhance"], sub_models=sub_map["Bria"]),
        _model_entry("NVIDIA Offline", "NVIDIA Offline", "Local Nano-VL-8B-V1 clarity guidance", capabilities=["analysis", "offline"], sub_models=sub_map["NVIDIA Offline"]),
        _model_entry("Groq", "Groq", "Fast directive refinement", capabilities=["analysis"], sub_models=sub_map["Groq"]),
        _model_entry("Local ONNX", "Local ONNX", "On-GPU YCbCr & alpha clean", capabilities=["enhance", "offline"], sub_models=sub_map["Local ONNX"]),
    ]

    ai_fast = [
        _model_entry("Groq", "Groq", "Default · Fast orchestration + generation chain", is_default=True, capabilities=["directive->gen"], sub_models=sub_map["Groq"]),
        _model_entry("Leonardo v2", "Leonardo v2", "Image & Motion video generation", capabilities=["image-gen", "video-gen"], sub_models=sub_map["Leonardo v2"]),
        _model_entry("OpenAI", "OpenAI", f"{s.openai_fast_model} fast image generation", capabilities=["image-gen"], sub_models=sub_map["OpenAI"]),
        _model_entry("Gemini", "Gemini", f"{s.gemini_fast_model} fast image generation", capabilities=["image-gen"], sub_models=sub_map["Gemini"]),
        _model_entry("AIML", "AIML", f"{s.aiml_fast_model} fast image generation", capabilities=["image-gen"], sub_models=sub_map["AIML"]),
        *([_model_entry("NVIDIA Online", "NVIDIA Online", "Configured extra NVIDIA Online model", capabilities=["image-gen", "online-only"], sub_models=sub_map["NVIDIA Online"])] if extra_nv_online else []),
        _model_entry("Auto", "Auto", "Smart router (Groq fast default)", capabilities=["router"], sub_models=sub_map["Auto"]),
    ]
    ai_better = [
        _model_entry("Bria", "Bria", "Default · Studio image generation & edit", is_default=True, capabilities=["image-gen", "studio"], sub_models=sub_map["Bria"]),
        _model_entry("Groq", "Groq", "Vision reasoning & directive chain", capabilities=["directive->gen"], sub_models=sub_map["Groq"]),
        _model_entry("Leonardo v2", "Leonardo v2", "lucid-origin & motion generation", capabilities=["image-gen", "video-gen"], sub_models=sub_map["Leonardo v2"]),
        _model_entry("OpenAI", "OpenAI", f"{s.openai_better_model} high-quality image generation", capabilities=["image-gen"], sub_models=sub_map["OpenAI"]),
        _model_entry("Gemini", "Gemini", f"{s.gemini_better_model} generation", capabilities=["image-gen"], sub_models=sub_map["Gemini"]),
        _model_entry("AIML", "AIML", f"{s.aiml_better_model} studio generation", capabilities=["image-gen"], sub_models=sub_map["AIML"]),
        *([_model_entry("NVIDIA Online", "NVIDIA Online", "Configured extra NVIDIA Online model", capabilities=["image-gen", "online-only"], sub_models=sub_map["NVIDIA Online"])] if extra_nv_online else []),
        _model_entry("Auto", "Auto", "Smart router (Bria default)", capabilities=["router"], sub_models=sub_map["Auto"]),
    ]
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
                    "hidden_models": ai_hidden,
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
    "Bria": {"image_cutout": True, "video_cutout": True, "upscale": True, "generation": True, "online_required": True, "fast_allowed": False, "better_allowed": True},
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
    if models_cfg.is_absolute():
        models_root = models_cfg
    elif getattr(sys, "frozen", False):
        models_root = get_app_data_dir() / models_cfg
    else:
        models_root = get_bundle_root() / models_cfg
    u2net_dir = Path(os.getenv("U2NET_HOME") or (Path.home() / ".u2net"))

    found_stems: list[str] = []
    seen: set[str] = set()
    for base_dir in (u2net_dir, models_root):
        if not base_dir.is_dir():
            continue
        for onnx_file in sorted(base_dir.glob("*.onnx")):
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


def _query_model_list(
    url: str,
    headers: dict[str, str],
    extract_ids: Callable[[dict[str, Any]], list[str]],
    filter_id: Callable[[str], bool],
    configured: list[tuple[str, str]],
    *,
    client: httpx.Client | None = None,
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
            mid.split("/")[-1] if mid.startswith(("meta-llama/", "nvidia/")) else mid,
            cfg_map.get(mid, f"Live verified ({source})"),
            is_default=(idx == 0),
            enabled=True,
            configurable=False,
            source=source,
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
) -> dict[str, Any]:
    if force_live or client is not None:
        subs, live_ok = _query_model_list(url, headers, extract_ids, filter_id, configured, client=client)
    else:
        subs = [
            _sub_model_entry(
                m,
                m.split("/")[-1] if m.startswith(("meta-llama/", "nvidia/")) else m,
                role,
                is_default=(i == 0),
                source="config",
            )
            for i, (m, role) in enumerate(configured)
        ]
        live_ok = False
    return {"live_verified": live_ok, "source": "live" if live_ok else "config", "sub_models": subs}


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

    if online and s.openai_api_key.strip():
        cfg = [
            (s.openai_fast_model, "Fast OpenAI image generation"),
            (s.openai_better_model, "Better OpenAI image generation"),
        ]
        if s.openai_extra_model.strip():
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
        if s.gemini_extra_model.strip():
            cfg.append((s.gemini_extra_model.strip(), "Configured Gemini image/video model"))
        base = (s.gemini_base_url or "https://generativelanguage.googleapis.com/v1beta").strip().rstrip("/")
        providers["Gemini"] = _resolve_online_provider(
            f"{base}/models?key={s.gemini_api_key.strip()}",
            {},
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
        for extra in (s.nvidia_online_model_3.strip(), s.nvidia_online_model_4.strip()):
            if extra:
                k_subs.append(_sub_model_entry(extra, extra.split("/")[-1], "Configured NVIDIA Online model", source="config"))
        providers["NVIDIA Online"] = {"live_verified": False, "source": "config", "sub_models": k_subs}

    nv_subs: list[dict[str, Any]] = []
    if nv_status.get("fast_model", {}).get("weights_present"):
        fid = str(nv_status["fast_model"]["id"])
        nv_subs.append(
            _sub_model_entry(
                fid,
                fid.split("/")[-1],
                "Installed offline Fast single-GPU model",
                is_default=(nv_status.get("active_model") in {None, fid}),
                source="local",
            )
        )
    if nv_status.get("better_model", {}).get("weights_present"):
        bid = str(nv_status["better_model"]["id"])
        nv_subs.append(
            _sub_model_entry(
                bid,
                bid.split("/")[-1],
                "Installed offline Better / VL model",
                is_default=(nv_status.get("active_model") == bid or not nv_subs),
                source="local",
            )
        )
    if nv_subs:
        providers["NVIDIA Offline"] = {"live_verified": False, "source": "local", "sub_models": nv_subs}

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
            order = ["Bria", "Groq", "Leonardo v2", "OpenAI", "Gemini", "AIML"]
            preferred_default = "Bria"
        else:
            order = ["Groq", "Leonardo v2", "OpenAI", "Gemini", "AIML"]
            preferred_default = "Groq"
    elif quality == "Fast":
        order = ["Groq", "NVIDIA Online", "NVIDIA Offline", "Local ONNX"]
        preferred_default = "Groq"
    elif quality == "Upscale / Clean":
        order = ["Bria", "NVIDIA Offline", "Groq", "Local ONNX"]
        preferred_default = "Bria"
    else:
        order = ["Bria", "Groq", "NVIDIA Offline", "Local ONNX"]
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
        entries.append({
            "id": pid,
            "label": pid,
            "default": False,
            "live_verified": pdata["live_verified"],
            "source": pdata["source"],
            "sub_models": subs,
        })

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

    default_id = next((e["id"] for e in entries if e["id"] == preferred_default), entries[0]["id"] if entries else None)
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
        f"nv={','.join(nv_status.get('installed_models') or [])}:{nv_status.get('active_model')}",
        f"onnx={','.join(m['id'] for m in onnx_entries)}",
        f"models={s.groq_fast_model},{s.groq_better_model},{s.openai_fast_model},{s.openai_better_model},{s.openai_extra_model},{s.gemini_fast_model},{s.gemini_better_model},{s.gemini_extra_model},{s.nvidia_online_model_3},{s.nvidia_online_model_4}",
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
        "local_weights": {
            "nvidia": list(nv_status.get("installed_models") or []),
            "onnx": [m["id"] for m in onnx_entries],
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
