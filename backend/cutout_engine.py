from __future__ import annotations

from io import BytesIO
from functools import lru_cache
import ctypes
from ctypes import wintypes
import gc
import os
import platform
import shutil
import struct
import subprocess
import tempfile
from threading import RLock
from typing import Any

import numpy as np
from PIL import Image, ImageFile, ImageFilter, ImageOps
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


def _probe_nvidia_smi() -> tuple[str | None, float | None, float | None]:
    """Query NVIDIA GPU name, total VRAM (GB), and live free VRAM (GB)."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            line = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 3:
                return parts[0], round(float(parts[1]) / 1024.0, 2), round(float(parts[2]) / 1024.0, 2)
            if len(parts) == 2:
                total_gb = round(float(parts[1]) / 1024.0, 2)
                return parts[0], total_gb, None
    except Exception:
        pass
    return None, None, None


@lru_cache(maxsize=1)
def _probe_windows_display_gpu() -> tuple[str | None, float | None]:
    """Detect discrete/integrated GPU VRAM from Windows registry when DirectML is available without CUDA."""
    if os.name != "nt":
        return None, None
    try:
        import winreg
        best_name: str | None = None
        best_gb = -1.0
        for idx in range(8):
            sub = rf"SYSTEM\CurrentControlSet\Control\Class\{{4d36e968-e325-11ce-bfc1-08002be10318}}\{idx:04d}"
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub) as gk:
                    desc = str(winreg.QueryValueEx(gk, "DriverDesc")[0]).strip()
                    try:
                        mem_raw, _ = winreg.QueryValueEx(gk, "HardwareInformation.qwMemorySize")
                        mem_b = int.from_bytes(mem_raw, "little") if isinstance(mem_raw, bytes) else int(mem_raw)
                        mem_gb = round(mem_b / float(1024**3), 2)
                    except Exception:
                        mem_gb = 0.0
                    if mem_gb > best_gb:
                        best_gb = mem_gb
                        best_name = desc
            except OSError:
                break
        if best_name and best_gb > 0:
            return best_name, best_gb
    except Exception:
        pass
    return None, None


def _detect_gpu_vram(override_gb: float = 0.0, *, gpu_accelerated: bool = False) -> tuple[str | None, float | None, float | None]:
    """Detect GPU name, total VRAM (GB), and free VRAM (GB) without failing in CPU sandboxes."""
    if override_gb and override_gb > 0:
        val = round(float(override_gb), 2)
        return "Configured GPU Tier", val, val
    name, total_gb, free_gb = _probe_nvidia_smi()
    if name:
        return name, total_gb, free_gb
    if gpu_accelerated:
        dml_name, dml_vram = _probe_windows_display_gpu()
        if dml_name:
            return dml_name, dml_vram, dml_vram
    return None, None, None


def detect_hardware_profile() -> dict[str, Any]:
    """Select GPU/DirectML/CUDA or system-memory execution tier and safe VRAM/RAM bounds."""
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
    gpu_name, vram_gb, vram_free_gb = _detect_gpu_vram(settings.alphacut_vram_gb, gpu_accelerated=gpu_accelerated)
    total_ram_gb, avail_ram_gb = _detect_system_memory_gb()

    # Use total VRAM for tier classification, and bound runtime dimensions against live free VRAM / RAM to avoid OOM.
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

    if vram_free_gb is not None and vram_free_gb > 0:
        if vram_free_gb < 1.8:
            max_dimension = min(max_dimension, 1280)
            recommended_upscale_cap = min(recommended_upscale_cap, 1920)
            batch_capable = False
        elif vram_free_gb < 3.5:
            max_dimension = min(max_dimension, 1600)
            recommended_upscale_cap = min(recommended_upscale_cap, 2400)

    if active_provider == "CUDAExecutionProvider":
        execution_mode = "gpu-cuda"
    elif active_provider == "DmlExecutionProvider":
        execution_mode = "gpu-dml"
    elif gpu_accelerated:
        execution_mode = "gpu-accelerated"
    else:
        execution_mode = "system-memory"

    return {
        "os": platform.system(),
        "execution_providers": ordered,
        "available_ort_providers": raw_providers,
        "active_provider": active_provider,
        "execution_mode": execution_mode,
        "gpu_accelerated": gpu_accelerated,
        "gpu_name": gpu_name or ("System CPU / Memory" if not gpu_accelerated else active_provider),
        "vram_gb": vram_gb,
        "vram_free_gb": vram_free_gb,
        "system_ram_gb": total_ram_gb,
        "available_ram_gb": avail_ram_gb,
        "tier": tier,
        "max_dimension": max_dimension,
        "recommended_upscale_cap": recommended_upscale_cap,
        "batch_capable": batch_capable,
    }


def _build_session_options(profile: dict[str, Any] | None = None) -> Any:
    """Create memory-safe ONNX Runtime SessionOptions tuned for GPU VRAM / CPU stability."""
    try:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.enable_mem_pattern = True
        opts.enable_cpu_mem_arena = True
        return opts
    except Exception:
        return None


def _evict_other_sessions(keep_key: tuple[str, tuple[str, ...]] | None = None) -> None:
    """Release other cached ONNX sessions so heavy weights do not co-reside and exhaust VRAM."""
    removed = False
    with _SESSION_LOCK:
        for k in list(_SESSIONS.keys()):
            if keep_key is not None and k == keep_key:
                continue
            _SESSIONS.pop(k, None)
            removed = True
    if removed:
        gc.collect()


def _get_session(model_name: str, providers: tuple[str, ...], profile: dict[str, Any] | None = None) -> tuple[Any, list[str]]:
    """Load and cache rembg ONNX session with VRAM-safe eviction and clean CPU fallback."""
    from rembg import new_session

    cache_key = (model_name, providers)
    vram_total = float((profile or {}).get("vram_gb") or 0.0)
    avail_ram = float((profile or {}).get("available_ram_gb") or 8.0)
    tight_memory = (vram_total > 0 and vram_total < 10.0) or avail_ram < 6.0
    sess_opts = _build_session_options(profile)

    with _SESSION_LOCK:
        if cache_key in _SESSIONS:
            return _SESSIONS[cache_key], list(providers)
        if tight_memory:
            _evict_other_sessions(keep_key=cache_key)
        kwargs: dict[str, Any] = {"providers": list(providers)}
        if sess_opts is not None:
            kwargs["sess_options"] = sess_opts
        try:
            session = new_session(model_name, **kwargs)
            _SESSIONS[cache_key] = session
            return session, list(providers)
        except Exception:
            if providers == ("CPUExecutionProvider",):
                raise
            cpu_key = (model_name, ("CPUExecutionProvider",))
            if cpu_key not in _SESSIONS:
                cpu_kwargs: dict[str, Any] = {"providers": ["CPUExecutionProvider"]}
                if sess_opts is not None:
                    cpu_kwargs["sess_options"] = sess_opts
                _SESSIONS[cpu_key] = new_session(model_name, **cpu_kwargs)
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
    """Run local rembg inference GPU-first with VRAM OOM retry and CPU fallback (zero geometric masks)."""
    from rembg import remove

    settings = get_settings()
    model_name = _resolve_onnx_model(quality)
    orig_w, orig_h = image.size
    max_dim = int(profile["max_dimension"])
    staged, was_scaled = _resize_to_max_dim(image, max_dim)

    def _encode(im: Image.Image) -> bytes:
        b = BytesIO()
        im.convert("RGBA").save(b, format="PNG")
        return b.getvalue()

    def _run_remove(sess: Any, img_bytes: bytes, use_matting: bool) -> bytes:
        if use_matting:
            try:
                return remove(img_bytes, session=sess, alpha_matting=True)
            except Exception:
                # PyMatting can fail on flat/uniform or fully opaque frames; keep the same ONNX model without matting.
                return remove(img_bytes, session=sess)
        return remove(img_bytes, session=sess)

    # Upscale tiny images cleanly for ONNX stride stability, then map mask back to original size.
    infer_img = staged
    if min(infer_img.size) < 128:
        scale_up = 128.0 / float(max(1, min(infer_img.size)))
        up_size = (max(128, round(infer_img.width * scale_up)), max(128, round(infer_img.height * scale_up)))
        infer_img = infer_img.resize(up_size, Image.Resampling.LANCZOS)
        was_scaled = True

    raw_bytes = _encode(infer_img)
    session, active_providers = _get_session(model_name, tuple(profile["execution_providers"]), profile=profile)
    want_matting = quality == "Better" and bool(settings.offline_alpha_matting)

    try:
        result_bytes = _run_remove(session, raw_bytes, want_matting)
    except Exception:
        result_bytes = None
        if active_providers != ["CPUExecutionProvider"]:
            # GPU/VRAM failure during inference: clear sessions, downscale safely on GPU, then fall back to CPU.
            _evict_other_sessions()
            safe_dim = min(max_dim, 1280)
            if safe_dim < max_dim:
                staged, was_scaled = _resize_to_max_dim(image, safe_dim)
                raw_bytes = _encode(staged)
            try:
                session, active_providers = _get_session(model_name, tuple(profile["execution_providers"]), profile=profile)
                result_bytes = _run_remove(session, raw_bytes, want_matting)
            except Exception:
                try:
                    _evict_other_sessions()
                    session, active_providers = _get_session(model_name, ("CPUExecutionProvider",), profile=profile)
                    result_bytes = _run_remove(session, raw_bytes, want_matting)
                except Exception:
                    result_bytes = None

        if result_bytes is None:
            fast_model = _resolve_onnx_model("Fast")
            if model_name != fast_model:
                # Recover cleanly using standard ONNX segmentation model if deformable ASPP fails on a shape/op.
                _evict_other_sessions()
                session, active_providers = _get_session(fast_model, tuple(profile["execution_providers"]), profile=profile)
                result_bytes = _run_remove(session, raw_bytes, False)
                model_name = fast_model
            else:
                raise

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


_ASPECT_RATIOS: dict[str, float] = {
    "1:1": 1.0,
    "16:9": 16.0 / 9.0,
    "9:16": 9.0 / 16.0,
    "4:5": 4.0 / 5.0,
    "5:4": 5.0 / 4.0,
    "4:3": 4.0 / 3.0,
    "3:4": 3.0 / 4.0,
}


def detect_aspect_ratio_label(width: int, height: int) -> str:
    """Return closest standard aspect ratio label within 3.5% tolerance, else 'Original'."""
    if width <= 0 or height <= 0:
        return "Original"
    actual = width / float(height)
    best_label = "Original"
    best_diff = 0.035
    for label, ratio in _ASPECT_RATIOS.items():
        rel_diff = abs(actual - ratio) / ratio
        if rel_diff <= best_diff:
            best_diff = rel_diff
            best_label = label
    return best_label


def decode_image_rgba(image_bytes: bytes) -> tuple[Image.Image, str]:
    """Decode PNG/JPG/WEBP (RGBA, LA, P, RGB, CMYK, I;16, EXIF, animated) cleanly to RGBA."""
    if not image_bytes:
        raise CutoutError("No image data supplied.")
    prev_trunc = ImageFile.LOAD_TRUNCATED_IMAGES
    try:
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        im = Image.open(BytesIO(image_bytes))
        fmt = (im.format or "PNG").upper()
        if getattr(im, "is_animated", False):
            im.seek(0)
        im.load()
        if im.mode in {"I;16", "I;16B", "I;16L", "I"}:
            arr = np.asarray(im, dtype=np.float32)
            scaled = np.clip(arr / 257.0, 0.0, 255.0).astype(np.uint8)
            im = Image.fromarray(scaled, mode="L")
        elif im.mode in {"P", "PA", "LA", "CMYK", "YCbCr", "1", "L"}:
            im = im.convert("RGBA")
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
        if im.mode != "RGBA":
            im = im.convert("RGBA")
        return im, fmt
    except CutoutError:
        raise
    except Exception as exc:
        raise CutoutError(f"Unreadable or unsupported image file ({exc}).") from exc
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = prev_trunc


def frame_to_aspect_ratio(image: Image.Image, target_ratio: str) -> Image.Image:
    """Center fit-to-fill crop only when user picks a distinct aspect ratio (> 3.5% difference)."""
    label = (target_ratio or "Original").strip()
    ratio = _ASPECT_RATIOS.get(label)
    if ratio is None:
        return image
    w, h = image.size
    if w <= 0 or h <= 0:
        return image
    current = w / float(h)
    if abs(current - ratio) / ratio <= 0.035:
        return image
    if current > ratio:
        crop_w = max(1, round(h * ratio))
        left = max(0, (w - crop_w) // 2)
        return image.crop((left, 0, left + crop_w, h))
    crop_h = max(1, round(w / ratio))
    top = max(0, (h - crop_h) // 2)
    return image.crop((0, top, w, top + crop_h))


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
        src, src_fmt = decode_image_rgba(image_bytes)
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
            "source_format": src_fmt,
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
    except CutoutError:
        raise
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
    aspect_ratio: str = "Original",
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
        src, src_fmt = decode_image_rgba(image_bytes)
        detected_ratio = detect_aspect_ratio_label(src.size[0], src.size[1])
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
            framed = frame_to_aspect_ratio(enhanced_img, aspect_ratio)
            buf = BytesIO()
            framed.save(buf, format="PNG", optimize=True)
            result_png = composite_rgba(buf.getvalue(), backdrop)
            return result_png, {
                "quality": "Upscale / Clean",
                "model": used_model,
                "source_format": src_fmt,
                "detected_aspect_ratio": detected_ratio,
                "aspect_ratio": aspect_ratio or "Original",
                "alpha_matting": False,
                "boundary": boundary,
                "providers": providers,
                "active_provider": providers[0] if providers else profile["active_provider"],
                "execution_mode": profile["execution_mode"],
                "gpu_fallback_used": profile["gpu_accelerated"] and providers == ["CPUExecutionProvider"],
                "tier": profile["tier"],
                "gpu_accelerated": providers[0] in _GPU_PROVIDERS if providers else profile["gpu_accelerated"],
                "scale_applied": actual_scale,
                "width": framed.size[0],
                "height": framed.size[1],
                "nvidia_model": nv["model"],
                "nvidia_active": nv["available"],
                "nvidia_guidance": nv.get("guidance"),
            }

        cutout_img, providers, used_model = _run_onnx_cutout(src, quality, profile)
        if boundary["scene_complexity"] == "complex":
            cutout_img = _refine_alpha_edges(cutout_img, boundary["scene_complexity"])
        framed = frame_to_aspect_ratio(cutout_img, aspect_ratio)
        out = BytesIO()
        framed.save(out, format="PNG", optimize=True)
        result_png = composite_rgba(out.getvalue(), backdrop)
        return result_png, {
            "quality": quality,
            "model": used_model,
            "source_format": src_fmt,
            "detected_aspect_ratio": detected_ratio,
            "aspect_ratio": aspect_ratio or "Original",
            "alpha_matting": quality == "Better" and bool(get_settings().offline_alpha_matting),
            "boundary": boundary,
            "providers": providers,
            "active_provider": providers[0] if providers else profile["active_provider"],
            "execution_mode": profile["execution_mode"],
            "gpu_fallback_used": profile["gpu_accelerated"] and providers == ["CPUExecutionProvider"],
            "tier": profile["tier"],
            "gpu_accelerated": providers[0] in _GPU_PROVIDERS if providers else profile["gpu_accelerated"],
            "width": framed.size[0],
            "height": framed.size[1],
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
    foreground, _ = decode_image_rgba(png_bytes)
    bg = Image.new("RGBA", foreground.size, colors[backdrop])
    bg.alpha_composite(foreground)
    out = BytesIO()
    bg.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def probe_video_dimensions(raw_bytes: bytes, filename: str = "") -> tuple[int, int] | None:
    """Detect natural pixel (width, height) of MP4/MOV/WEBM clips purely from binary headers or ffprobe."""
    if not raw_bytes or len(raw_bytes) < 8:
        return None
    ext = os.path.splitext(filename or "")[1].lower()
    # 1. Pure-Python ISO BMFF tkhd scan for MP4 / MOV
    if ext in {".mp4", ".mov", ""} or b"ftyp" in raw_bytes[:64] or b"moov" in raw_bytes:
        pos = 0
        while True:
            idx = raw_bytes.find(b"tkhd", pos)
            if idx < 0:
                break
            payload = idx + 4
            if payload < len(raw_bytes):
                version = raw_bytes[payload]
                dim_off = payload + (88 if version == 1 else 76)
                if dim_off + 8 <= len(raw_bytes):
                    w_fp, h_fp = struct.unpack(">II", raw_bytes[dim_off : dim_off + 8])
                    w, h = int(w_fp >> 16), int(h_fp >> 16)
                    if 16 <= w <= 16384 and 16 <= h <= 16384:
                        return w, h
            pos = idx + 4

    # 2. Pure-Python EBML PixelWidth (0xB0) / PixelHeight (0xBA) scan for WEBM
    if ext == ".webm" or raw_bytes.startswith(b"\x1a\x45\xdf\xa3"):
        pos = 0
        while True:
            idx = raw_bytes.find(b"\xb0", pos)
            if idx < 0 or idx + 4 >= len(raw_bytes):
                break
            sz_b = raw_bytes[idx + 1]
            if 0x81 <= sz_b <= 0x84:
                nbytes = sz_b & 0x7F
                w_end = idx + 2 + nbytes
                if w_end + 3 <= len(raw_bytes) and raw_bytes[w_end] == 0xBA:
                    h_sz = raw_bytes[w_end + 1]
                    if 0x81 <= h_sz <= 0x84:
                        hn = h_sz & 0x7F
                        h_end = w_end + 2 + hn
                        if h_end <= len(raw_bytes):
                            w = int.from_bytes(raw_bytes[idx + 2 : w_end], "big")
                            h = int.from_bytes(raw_bytes[w_end + 2 : h_end], "big")
                            if 16 <= w <= 16384 and 16 <= h <= 16384:
                                return w, h
            pos = idx + 1

    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=ext or ".mp4") as tmp:
                tmp.write(raw_bytes)
                tmp_path = tmp.name
            proc = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", tmp_path],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode == 0 and "x" in proc.stdout:
                parts = proc.stdout.strip().splitlines()[0].split("x", 1)
                w, h = int(parts[0]), int(parts[1])
                if 16 <= w <= 16384 and 16 <= h <= 16384:
                    return w, h
        except Exception:
            pass
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    return None


def extract_video_first_frame(raw_bytes: bytes, suffix: str = ".mp4") -> bytes | None:
    """Extract first video frame as PNG when ffmpeg is present on PATH; returns None cleanly otherwise."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not raw_bytes:
        return None
    in_path = None
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix or ".mp4") as tmp_in:
            tmp_in.write(raw_bytes)
            in_path = tmp_in.name
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp_out:
            out_path = tmp_out.name
        proc = subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", in_path, "-vframes", "1", "-f", "image2", out_path],
            capture_output=True,
            timeout=12,
        )
        if proc.returncode == 0 and os.path.isfile(out_path):
            data = open(out_path, "rb").read()
            if data.startswith(b"\x89PNG"):
                return data
    except Exception:
        return None
    finally:
        for p in (in_path, out_path):
            if p and os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass
    return None
