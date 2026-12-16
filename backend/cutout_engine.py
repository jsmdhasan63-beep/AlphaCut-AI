from __future__ import annotations

from io import BytesIO
from functools import lru_cache
import ctypes
from ctypes import wintypes
import gc
import os
import platform
import subprocess
from threading import RLock
from typing import Any

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

from .config import get_settings
from .nvidia_local import guide_with_nvidia

MODEL_BY_QUALITY = {"Fast": "isnet-general-use", "Better": "birefnet-general"}


def _resolve_onnx_model(quality: str) -> str:
    """Resolve active ONNX model dynamically from settings while preserving contract defaults."""
    s = get_settings()
    if quality == "Better":
        return (s.offline_better_model or MODEL_BY_QUALITY["Better"]).strip()
    return (s.offline_fast_model or MODEL_BY_QUALITY["Fast"]).strip()
_PREFERRED_PROVIDERS = (
    "CUDAExecutionProvider",
    "DmlExecutionProvider",
    "CoreMLExecutionProvider",
    "ROCMExecutionProvider",
    "OpenVINOExecutionProvider",
    "CPUExecutionProvider",
)
_GPU_PROVIDERS = {
    "CUDAExecutionProvider",
    "DmlExecutionProvider",
    "CoreMLExecutionProvider",
    "ROCMExecutionProvider",
    "OpenVINOExecutionProvider",
}

_SESSIONS: dict[tuple[str, tuple[str, ...]], Any] = {}
_SESSION_LOCK = RLock()


class CutoutError(RuntimeError):
    pass


def _detect_system_memory_gb() -> tuple[float, float]:
    """Return (total_ram_gb, available_ram_gb) cleanly across OSes."""
    if os.name == "nt":
        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        try:
            status = _MemoryStatusEx(dwLength=ctypes.sizeof(_MemoryStatusEx))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                div = float(1024**3)
                return round(status.ullTotalPhys / div, 2), round(status.ullAvailPhys / div, 2)
        except Exception:
            pass
    else:
        try:
            with open("/proc/meminfo", encoding="utf-8") as fh:
                info = {}
                for line in fh:
                    key, _, rest = line.partition(":")
                    val = rest.strip().split(" ")[0]
                    if val.isdigit():
                        info[key] = int(val)
                total = info.get("MemTotal", 0) / (1024 * 1024)
                avail = info.get("MemAvailable", info.get("MemFree", 0)) / (1024 * 1024)
                if total > 0:
                    return round(total, 2), round(avail, 2)
        except Exception:
            pass
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        total = round((pages * page_size) / float(1024**3), 2)
        return total, total
    except Exception:
        return 8.0, 4.0


@lru_cache(maxsize=1)
def _probe_nvidia_smi() -> tuple[str | None, float | None]:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            line = proc.stdout.strip().splitlines()[0]
            name, _, mem_mb = line.partition(",")
            mem_val = float(mem_mb.strip())
            return name.strip(), round(mem_val / 1024.0, 2)
    except Exception:
        pass
    return None, None


def _detect_gpu_vram(override_gb: float = 0.0) -> tuple[str | None, float | None]:
    """Detect NVIDIA/discrete VRAM when available without failing in CPU sandboxes."""
    if override_gb and override_gb > 0:
        return "Configured GPU Tier", round(float(override_gb), 2)
    return _probe_nvidia_smi()


def detect_hardware_profile() -> dict[str, Any]:
    """Select GPU/DirectML/CUDA or system-memory execution tier and safe bounds."""
    settings = get_settings()
    try:
        import onnxruntime as ort
        raw_providers = list(ort.get_available_providers())
    except Exception:
        raw_providers = ["CPUExecutionProvider"]

    device_pref = (settings.alphacut_device or "auto").lower()
    if device_pref == "cpu":
        ordered = ["CPUExecutionProvider"]
    else:
        ordered = [p for p in _PREFERRED_PROVIDERS if p in raw_providers]
        if device_pref == "cuda" and "CUDAExecutionProvider" in ordered:
            ordered = ["CUDAExecutionProvider", "CPUExecutionProvider"]
        elif device_pref == "dml" and "DmlExecutionProvider" in ordered:
            ordered = ["DmlExecutionProvider", "CPUExecutionProvider"]
        if "CPUExecutionProvider" not in ordered:
            ordered.append("CPUExecutionProvider")

    active_provider = ordered[0]
    gpu_accelerated = active_provider in _GPU_PROVIDERS
    gpu_name, vram_gb = _detect_gpu_vram(settings.alphacut_vram_gb)
    total_ram_gb, avail_ram_gb = _detect_system_memory_gb()

    # Enforce VRAM / system-memory operating tiers cleanly (4GB min, 6-8GB recommended, 12-16GB+ batch).
    effective_vram = vram_gb if vram_gb is not None else (6.0 if gpu_accelerated else 0.0)
    if effective_vram >= 12.0:
        tier = "12gb+-batch"
        max_dimension = 4096
        recommended_upscale_cap = 4096
        batch_capable = True
    elif effective_vram >= 6.0:
        tier = "6-8gb-recommended"
        max_dimension = 2560
        recommended_upscale_cap = 3200
        batch_capable = False
    elif effective_vram >= 4.0:
        tier = "4gb-minimum"
        max_dimension = 1600
        recommended_upscale_cap = 2400
        batch_capable = False
    else:
        tier = "system-memory"
        max_dimension = 2048 if avail_ram_gb >= 6.0 else 1536
        recommended_upscale_cap = 2560 if avail_ram_gb >= 6.0 else 1920
        batch_capable = False

    return {
        "os": platform.system(),
        "execution_providers": ordered,
        "available_ort_providers": raw_providers,
        "active_provider": active_provider,
        "gpu_accelerated": gpu_accelerated,
        "gpu_name": gpu_name or ("System CPU / Memory" if not gpu_accelerated else active_provider),
        "vram_gb": vram_gb,
        "system_ram_gb": total_ram_gb,
        "available_ram_gb": avail_ram_gb,
        "tier": tier,
        "max_dimension": max_dimension,
        "recommended_upscale_cap": recommended_upscale_cap,
        "batch_capable": batch_capable,
    }


def _get_session(model_name: str, providers: tuple[str, ...]) -> tuple[Any, list[str]]:
    """Load and cache rembg ONNX session, falling back cleanly to CPUExecutionProvider."""
    from rembg import new_session

    cache_key = (model_name, providers)
    with _SESSION_LOCK:
        if cache_key in _SESSIONS:
            return _SESSIONS[cache_key], list(providers)
        try:
            session = new_session(model_name, providers=list(providers))
            _SESSIONS[cache_key] = session
            return session, list(providers)
        except Exception:
            if providers == ("CPUExecutionProvider",):
                raise
            cpu_key = (model_name, ("CPUExecutionProvider",))
            if cpu_key not in _SESSIONS:
                _SESSIONS[cpu_key] = new_session(model_name, providers=["CPUExecutionProvider"])
            return _SESSIONS[cpu_key], ["CPUExecutionProvider"]


def _resize_to_max_dim(image: Image.Image, max_dim: int) -> tuple[Image.Image, bool]:
    w, h = image.size
    largest = max(w, h)
    if largest <= max_dim:
        return image, False
    scale = max_dim / float(largest)
    target = (max(1, round(w * scale)), max(1, round(h * scale)))
    return image.resize(target, Image.Resampling.LANCZOS), True


def _run_onnx_cutout(image: Image.Image, quality: str, profile: dict[str, Any]) -> tuple[Image.Image, list[str], str]:
    """Run local rembg inference with GPU/memory staging. No geometric fallback masks are permitted."""
    from rembg import remove

    settings = get_settings()
    model_name = _resolve_onnx_model(quality)
    orig_w, orig_h = image.size
    staged, was_scaled = _resize_to_max_dim(image, int(profile["max_dimension"]))
    staged_rgba = staged.convert("RGBA")

    buf = BytesIO()
    staged_rgba.save(buf, format="PNG")
    raw_bytes = buf.getvalue()

    session, active_providers = _get_session(model_name, tuple(profile["execution_providers"]))
    kwargs: dict[str, Any] = {"session": session}
    if quality == "Better" and settings.offline_alpha_matting:
        kwargs["alpha_matting"] = True

    result_bytes = remove(raw_bytes, **kwargs)
    cutout_rgba = Image.open(BytesIO(result_bytes)).convert("RGBA")

    if was_scaled:
        alpha = cutout_rgba.getchannel("A").resize((orig_w, orig_h), Image.Resampling.LANCZOS)
        full_rgba = image.convert("RGBA")
        full_rgba.putalpha(alpha)
        cutout_rgba = full_rgba

    if profile["tier"] in {"4gb-minimum", "system-memory"}:
        gc.collect()
    return cutout_rgba, active_providers, model_name


def _enhance_rgba(image: Image.Image, upscale_factor: float = 2.0, preserve_alpha: bool = True, clean_alpha_edges: bool = True, max_cap: int = 3200) -> tuple[Image.Image, float]:
    """Deterministic clarity, denoise, and super-sampling without hallucinated pixels."""
    rgba = image.convert("RGBA")
    orig_w, orig_h = rgba.size

    factor = max(1.0, min(float(upscale_factor), 4.0))
    largest = max(orig_w, orig_h)
    if largest * factor > max_cap:
        factor = max(1.0, max_cap / float(largest))
    new_w = max(1, round(orig_w * factor))
    new_h = max(1, round(orig_h * factor))
    actual_scale = round(new_w / float(orig_w), 2)

    alpha_channel = rgba.getchannel("A")
    alpha_arr = np.asarray(alpha_channel, dtype=np.uint8)
    has_transparency = preserve_alpha and int(alpha_arr.min()) < 252

    rgb_arr = np.asarray(rgba.convert("RGB"), dtype=np.float32)

    # BT.601 YCbCr decomposition: smooth chroma noise, boost local luma micro-contrast.
    y = 0.299 * rgb_arr[..., 0] + 0.587 * rgb_arr[..., 1] + 0.114 * rgb_arr[..., 2]
    cb = -0.168736 * rgb_arr[..., 0] - 0.331264 * rgb_arr[..., 1] + 0.5 * rgb_arr[..., 2] + 128.0
    cr = 0.5 * rgb_arr[..., 0] - 0.418688 * rgb_arr[..., 1] - 0.081312 * rgb_arr[..., 2] + 128.0

    cb_clean = 0.55 * cb + 0.45 * ndimage.median_filter(cb, size=3)
    cr_clean = 0.55 * cr + 0.45 * ndimage.median_filter(cr, size=3)

    y_blur = ndimage.gaussian_filter(y, sigma=1.1)
    y_detail = y + 0.24 * (y - y_blur)
    y_sharp = np.clip(y_detail, 0.0, 255.0)

    r_out = np.clip(y_sharp + 1.402 * (cr_clean - 128.0), 0.0, 255.0)
    g_out = np.clip(y_sharp - 0.344136 * (cb_clean - 128.0) - 0.714136 * (cr_clean - 128.0), 0.0, 255.0)
    b_out = np.clip(y_sharp + 1.772 * (cb_clean - 128.0), 0.0, 255.0)

    enhanced_rgb = Image.fromarray(np.stack([r_out, g_out, b_out], axis=-1).astype(np.uint8), mode="RGB")
    if (new_w, new_h) != (orig_w, orig_h):
        enhanced_rgb = enhanced_rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
    enhanced_rgb = enhanced_rgb.filter(ImageFilter.UnsharpMask(radius=1.1, percent=68, threshold=2))

    if has_transparency:
        resized_alpha = alpha_channel.resize((new_w, new_h), Image.Resampling.LANCZOS)
        if clean_alpha_edges:
            a_f = np.asarray(resized_alpha, dtype=np.float32) / 255.0
            # Gentle edge contrast refinement strictly inside semi-transparent fringe pixels.
            fringe = (a_f > 0.02) & (a_f < 0.98)
            a_f[fringe] = np.clip((a_f[fringe] - 0.08) / 0.84, 0.0, 1.0)
            resized_alpha = Image.fromarray((a_f * 255.0).astype(np.uint8), mode="L")
        out_img = enhanced_rgb.convert("RGBA")
        out_img.putalpha(resized_alpha)
        return out_img, actual_scale

    return enhanced_rgb.convert("RGBA"), actual_scale


def enhance_image_local(
    image_bytes: bytes,
    upscale_factor: float = 2.0,
    preserve_alpha: bool = True,
    *,
    nvidia_client: Any = None,
) -> tuple[bytes, dict[str, Any]]:
    """Run offline GPU/system-memory image enhancement (Upscale / Clean) guided by Nano-VL-8B when active."""
    if not image_bytes:
        raise CutoutError("No image bytes supplied for enhancement.")
    profile = detect_hardware_profile()
    nv = guide_with_nvidia(
        workspace="enhance",
        mode="Upscale / Clean",
        image_bytes=image_bytes,
        force_probe=nvidia_client is not None,
        client=nvidia_client,
    )
    try:
        src = Image.open(BytesIO(image_bytes)).convert("RGBA")
        enhanced, actual_scale = _enhance_rgba(
            src,
            upscale_factor=upscale_factor,
            preserve_alpha=preserve_alpha,
            clean_alpha_edges=True,
            max_cap=int(profile["recommended_upscale_cap"]),
        )
        out = BytesIO()
        enhanced.save(out, format="PNG", optimize=True)
        if profile["tier"] in {"4gb-minimum", "system-memory"}:
            gc.collect()
        return out.getvalue(), {
            "method": "local-gpu-enhance",
            "scale_applied": actual_scale,
            "width": enhanced.size[0],
            "height": enhanced.size[1],
            "active_provider": profile["active_provider"],
            "tier": profile["tier"],
            "gpu_accelerated": profile["gpu_accelerated"],
            "nvidia_model": nv["model"],
            "nvidia_active": nv["available"],
            "nvidia_guidance": nv.get("guidance"),
        }
    except Exception as exc:
        raise CutoutError(f"Local image enhancement failed: {exc}") from exc


def remove_background(image_bytes: bytes, quality: str = "Fast") -> bytes:
    """Run local rembg inference (and optional Upscale / Clean). No geometric fallback masks are permitted."""
    if quality not in {*MODEL_BY_QUALITY.keys(), "Upscale / Clean"}:
        raise CutoutError("Unsupported quality mode")
    png_bytes, _ = process_image_local(image_bytes, quality=quality, backdrop="Alpha")
    return png_bytes


def _analyze_boundary_complexity(image: Image.Image) -> dict[str, Any]:
    """Classify image cutout boundary complexity cleanly from gradient density (no geometric masks)."""
    thumb = image.convert("L")
    if max(thumb.size) > 384:
        thumb.thumbnail((384, 384), Image.Resampling.BILINEAR)
    arr = np.asarray(thumb, dtype=np.float32) / 255.0
    gx = ndimage.sobel(arr, axis=1)
    gy = ndimage.sobel(arr, axis=0)
    mag = np.hypot(gx, gy)
    edge_density = float(np.mean(mag > 0.32))
    complexity = "complex" if edge_density >= 0.085 else "simple"
    return {
        "scene_complexity": complexity,
        "edge_density": round(edge_density, 4),
        "resolution": [image.size[0], image.size[1]],
    }


def _refine_alpha_edges(rgba: Image.Image, complexity: str) -> Image.Image:
    """Apply subtle fringe de-halo refinement while preserving full segmentation mask shape."""
    alpha_arr = np.asarray(rgba.getchannel("A"), dtype=np.float32) / 255.0
    fringe = (alpha_arr > 0.02) & (alpha_arr < 0.98)
    if not np.any(fringe):
        return rgba
    cutoff = 0.06 if complexity == "complex" else 0.04
    scale = 0.88 if complexity == "complex" else 0.92
    alpha_arr[fringe] = np.clip((alpha_arr[fringe] - cutoff) / scale, 0.0, 1.0)
    out = rgba.copy()
    out.putalpha(Image.fromarray((alpha_arr * 255.0).astype(np.uint8), mode="L"))
    return out


def process_image_local(
    image_bytes: bytes,
    quality: str = "Fast",
    backdrop: str = "Alpha",
    *,
    nvidia_client: Any = None,
) -> tuple[bytes, dict[str, Any]]:
    """Execute Fast cutout (Bolt-E4B guided), Better cutout (Nano-VL-8B guided), or Upscale / Clean."""
    if quality not in {*MODEL_BY_QUALITY.keys(), "Upscale / Clean"}:
        raise CutoutError("Unsupported quality mode")
    profile = detect_hardware_profile()
    nv = guide_with_nvidia(
        workspace="image",
        mode=quality,
        image_bytes=image_bytes,
        force_probe=nvidia_client is not None,
        client=nvidia_client,
    )
    try:
        src = Image.open(BytesIO(image_bytes)).convert("RGBA")
        boundary = _analyze_boundary_complexity(src)
        if quality == "Upscale / Clean":
            alpha_min = int(np.asarray(src.getchannel("A"), dtype=np.uint8).min())
            if alpha_min >= 252:
                cutout_img, providers, used_model = _run_onnx_cutout(src, "Fast", profile)
            else:
                cutout_img = src
                providers = [profile["active_provider"]]
                used_model = _resolve_onnx_model("Fast")
            enhanced_img, actual_scale = _enhance_rgba(
                cutout_img,
                upscale_factor=2.0,
                preserve_alpha=True,
                clean_alpha_edges=True,
                max_cap=int(profile["recommended_upscale_cap"]),
            )
            buf = BytesIO()
            enhanced_img.save(buf, format="PNG", optimize=True)
            result_png = composite_rgba(buf.getvalue(), backdrop)
            return result_png, {
                "quality": "Upscale / Clean",
                "model": used_model,
                "alpha_matting": False,
                "boundary": boundary,
                "providers": providers,
                "tier": profile["tier"],
                "gpu_accelerated": profile["gpu_accelerated"],
                "scale_applied": actual_scale,
                "width": enhanced_img.size[0],
                "height": enhanced_img.size[1],
                "nvidia_model": nv["model"],
                "nvidia_active": nv["available"],
                "nvidia_guidance": nv.get("guidance"),
            }

        cutout_img, providers, used_model = _run_onnx_cutout(src, quality, profile)
        if boundary["scene_complexity"] == "complex":
            cutout_img = _refine_alpha_edges(cutout_img, boundary["scene_complexity"])
        out = BytesIO()
        cutout_img.save(out, format="PNG", optimize=True)
        result_png = composite_rgba(out.getvalue(), backdrop)
        return result_png, {
            "quality": quality,
            "model": used_model,
            "alpha_matting": quality == "Better" and bool(get_settings().offline_alpha_matting),
            "boundary": boundary,
            "providers": providers,
            "tier": profile["tier"],
            "gpu_accelerated": profile["gpu_accelerated"],
            "width": cutout_img.size[0],
            "height": cutout_img.size[1],
            "nvidia_model": nv["model"],
            "nvidia_active": nv["available"],
            "nvidia_guidance": nv.get("guidance"),
        }
    except CutoutError:
        raise
    except Exception as exc:
        raise CutoutError(f"Local ONNX cutout failed: {exc}") from exc


def composite_rgba(png_bytes: bytes, backdrop: str) -> bytes:
    colors = {"Green": (0, 177, 64, 255), "White": (255, 255, 255, 255), "Black": (0, 0, 0, 255)}
    if backdrop == "Alpha":
        return png_bytes
    if backdrop not in colors:
        raise CutoutError("Unsupported backdrop")
    foreground = Image.open(BytesIO(png_bytes)).convert("RGBA")
    bg = Image.new("RGBA", foreground.size, colors[backdrop])
    bg.alpha_composite(foreground)
    out = BytesIO()
    bg.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()
