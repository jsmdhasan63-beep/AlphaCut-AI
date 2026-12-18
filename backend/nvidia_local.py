"""Local single-GPU NVIDIA 2-model runtime interface for AlphaCut AI Studio.

Strictly locked to ONLY:
1. nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B (Fast prompt expansion & subject detection)
2. nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1 (Multimodal VL inspection, Better & Upscale/Clean)
Heavy 30B/74B models and unapproved repos are disallowed.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from functools import lru_cache
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from threading import RLock, Thread
from typing import Any

import httpx

from .config import get_app_data_dir, get_bundle_root, get_settings

ROOT = get_bundle_root()

NVIDIA_FAST_MODEL = "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"
NVIDIA_BETTER_MODEL = "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"
ALLOWED_NVIDIA_MODELS = (NVIDIA_FAST_MODEL, NVIDIA_BETTER_MODEL)

MODEL_REQUIREMENTS: dict[str, dict[str, Any]] = {
    NVIDIA_FAST_MODEL: {
        "role": "Fast",
        "download_gib": 6.71,
        "min_vram_gb": 4.0,
        "recommended_vram_gb": 6.0,
        "required_ram_gb": 16.0,
        "min_cores": 4,
        "required_gpu": "Single NVIDIA GPU (CUDA, 6–8 GB VRAM recommended)",
        "required_cpu": "4+ physical cores, 16 GB RAM",
    },
    NVIDIA_BETTER_MODEL: {
        "role": "Better",
        "download_gib": 16.26,
        "min_vram_gb": 8.0,
        "recommended_vram_gb": 12.0,
        "required_ram_gb": 24.0,
        "min_cores": 6,
        "required_gpu": "Single NVIDIA GPU (CUDA, 12–16 GB VRAM recommended)",
        "required_cpu": "6+ physical cores, 24 GB RAM",
    },
}

_DOWNLOAD_LOCK = RLock()
_DOWNLOAD_STATE: dict[str, Any] = {
    "running": False,
    "target_models": [],
    "skipped_already_installed": [],
    "completed_models": [],
    "auto_activated_model": None,
    "error": None,
    "message": "",
}
_LAST_ACTIVATION: dict[str, Any] = {
    "activated": False,
    "model_id": None,
    "role": None,
    "recommended_provider": None,
    "recommended_quality": None,
    "endpoint": None,
    "endpoint_status": "not-started",
    "auto_triggered": False,
}
_MODEL_CHANGE_HOOKS: list[Any] = []


def register_model_change_hook(hook: Any) -> None:
    """Register callback invoked whenever local NVIDIA model weights or active state change."""
    with _DOWNLOAD_LOCK:
        if hook not in _MODEL_CHANGE_HOOKS:
            _MODEL_CHANGE_HOOKS.append(hook)


def _notify_model_change() -> None:
    with _DOWNLOAD_LOCK:
        hooks = list(_MODEL_CHANGE_HOOKS)
    for hook in hooks:
        try:
            hook()
        except Exception:
            pass


class NvidiaLocalError(ValueError):
    pass


def validate_nvidia_model(model_id: str) -> str:
    cleaned = (model_id or "").strip()
    if cleaned not in ALLOWED_NVIDIA_MODELS:
        raise NvidiaLocalError(
            f"Unsupported local NVIDIA model '{cleaned}'. Only {', '.join(ALLOWED_NVIDIA_MODELS)} are allowed."
        )
    return cleaned


def _models_root() -> Path:
    cfg = Path(get_settings().nvidia_models_dir or "models")
    if cfg.is_absolute():
        return cfg
    if getattr(sys, "frozen", False):
        app_models = get_app_data_dir() / cfg
        if app_models.is_dir() and any(p.is_dir() for p in app_models.iterdir()):
            return app_models
        exe_dir = Path(sys.executable).resolve().parent
        for candidate in (exe_dir / cfg, exe_dir.parent / cfg):
            if candidate.is_dir() and any(p.is_dir() for p in candidate.iterdir()):
                return candidate
        return app_models
    return ROOT / cfg


def _manifest_path() -> Path:
    return _models_root() / "manifest.json"


def _read_manifest() -> dict[str, Any]:
    path = _manifest_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_manifest(data: dict[str, Any]) -> None:
    path = _manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _detect_weights(model_id: str, default_dir: Path, custom_path: str | None = None) -> tuple[bool, str | None]:
    candidates = [Path(custom_path)] if custom_path else []
    candidates.append(default_dir)
    for base in candidates:
        if base.is_file() and base.stat().st_size > 0:
            return True, str(base)
        if base.is_dir():
            if model_id == NVIDIA_FAST_MODEL:
                ggufs = [p for p in base.glob("*.gguf") if p.is_file() and p.stat().st_size > 0]
                if ggufs:
                    return True, str(ggufs[0])
            else:
                tensors = [p for p in base.glob("*.safetensors") if p.is_file() and p.stat().st_size > 0]
                if tensors:
                    return True, str(tensors[0])
    return False, None


def _detect_ram_gb() -> tuple[float, float]:
    if os.name == "nt":
        class _MS(ctypes.Structure):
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
            st = _MS(dwLength=ctypes.sizeof(_MS))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                d = float(1024**3)
                return round(st.ullTotalPhys / d, 2), round(st.ullAvailPhys / d, 2)
        except Exception:
            pass
    else:
        try:
            with open("/proc/meminfo", encoding="utf-8") as fh:
                vals = {}
                for line in fh:
                    k, _, r = line.partition(":")
                    num = r.strip().split(" ")[0]
                    if num.isdigit():
                        vals[k] = int(num)
                t = vals.get("MemTotal", 0) / (1024 * 1024)
                a = vals.get("MemAvailable", vals.get("MemFree", 0)) / (1024 * 1024)
                if t > 0:
                    return round(t, 2), round(a, 2)
        except Exception:
            pass
    return 8.0, 4.0


@lru_cache(maxsize=1)
def _probe_cpu_and_gpu_static() -> dict[str, Any]:
    cpu_name = platform.processor() or platform.machine() or "CPU"
    physical_cores: int | None = None
    logical_cores = os.cpu_count() or 1
    gpu_name = "None"
    gpu_vendor = "None"
    vram_gb = 0.0
    cuda_available = False

    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                val, _ = winreg.QueryValueEx(k, "ProcessorNameString")
                if str(val).strip():
                    cpu_name = str(val).strip()
        except Exception:
            pass
        try:
            class _SLPI(ctypes.Structure):
                _fields_ = [("ProcessorMask", ctypes.c_size_t), ("Relationship", ctypes.c_int), ("Reserved", ctypes.c_uint64 * 2)]
            sz = wintypes.DWORD(0)
            ctypes.windll.kernel32.GetLogicalProcessorInformation(None, ctypes.byref(sz))
            if sz.value:
                buf = (ctypes.c_ubyte * sz.value)()
                if ctypes.windll.kernel32.GetLogicalProcessorInformation(buf, ctypes.byref(sz)):
                    c = sum(1 for i in range(0, sz.value, ctypes.sizeof(_SLPI)) if ctypes.cast(ctypes.byref(buf, i), ctypes.POINTER(_SLPI)).contents.Relationship == 0)
                    if c > 0:
                        physical_cores = c
        except Exception:
            pass
    else:
        try:
            with open("/proc/cpuinfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.lower().startswith("model name"):
                        cpu_name = line.split(":", 1)[1].strip()
                        break
        except Exception:
            pass

    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            proc = subprocess.run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                line = proc.stdout.strip().splitlines()[0]
                name, _, mem_mb = line.partition(",")
                gpu_name = name.strip()
                gpu_vendor = "NVIDIA"
                vram_gb = round(float(mem_mb.strip()) / 1024.0, 2)
                cuda_available = True
        except Exception:
            pass

    if gpu_vendor == "None" and os.name == "nt":
        try:
            import winreg
            best_vram = -1.0
            for idx in range(8):
                sub = rf"SYSTEM\CurrentControlSet\Control\Class\{{4d36e968-e325-11ce-bfc1-08002be10318}}\{idx:04d}"
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub) as gk:
                        desc = str(winreg.QueryValueEx(gk, "DriverDesc")[0]).strip()
                        try:
                            mem_raw, _ = winreg.QueryValueEx(gk, "HardwareInformation.qwMemorySize")
                            if isinstance(mem_raw, bytes):
                                mem_b = int.from_bytes(mem_raw, "little")
                            else:
                                mem_b = int(mem_raw)
                            mem_gb = round(mem_b / float(1024**3), 2)
                        except Exception:
                            mem_gb = 0.0
                        if mem_gb > best_vram:
                            best_vram = mem_gb
                            gpu_name = desc
                            vram_gb = mem_gb
                            upper = desc.upper()
                            gpu_vendor = "NVIDIA" if "NVIDIA" in upper else ("AMD" if "AMD" in upper or "RADEON" in upper else ("Intel" if "INTEL" in upper else "Other"))
                except OSError:
                    break
        except Exception:
            pass

    if gpu_vendor == "None" and platform.system() == "Darwin":
        gpu_vendor = "Apple"
        gpu_name = "Apple Metal GPU"

    return {
        "cpu_name": cpu_name,
        "architecture": platform.machine() or "unknown",
        "physical_cores": physical_cores or max(1, logical_cores // 2),
        "logical_cores": logical_cores,
        "gpu_name": gpu_name,
        "gpu_vendor": gpu_vendor,
        "vram_gb": vram_gb,
        "cuda_available": cuda_available,
    }


def assess_model_compatibility(caps: dict[str, Any], model_id: str) -> dict[str, Any]:
    canonical = validate_nvidia_model(model_id)
    req = MODEL_REQUIREMENTS[canonical]
    gpu = caps["gpu"]
    cpu = caps["cpu"]
    free_disk = float(caps["disk"]["free_gib"])
    vram = float(gpu.get("vram_gb") or 0.0)
    vendor = str(gpu.get("vendor") or "None")
    cuda = bool(gpu.get("cuda_available"))
    ram = float(cpu.get("total_ram_gb") or 0.0)

    if free_disk < (req["download_gib"] + 2.0):
        status = "incompatible"
        badge = f"Low Disk Space ({free_disk:.1f} GiB free)"
        reason = f"Requires at least {req['download_gib'] + 2.0:.1f} GiB free disk space; {free_disk:.1f} GiB available."
    elif (vendor == "NVIDIA" or cuda) and vram >= req["recommended_vram_gb"]:
        status = "compatible"
        badge = "Matched — Ready for Single GPU"
        reason = f"{gpu['name']} ({vram:.1f} GB VRAM) & {ram:.1f} GB RAM meet {req['recommended_vram_gb']:.0f}+ GB recommendation."
    elif (vendor == "NVIDIA" or cuda) and vram >= req["min_vram_gb"]:
        status = "partial_warning"
        badge = f"Warning — Low VRAM ({vram:.1f} GB vs {req['recommended_vram_gb']:.0f} GB rec.)"
        reason = f"May require quantized offload or tight batching on {vram:.1f} GB VRAM."
    else:
        status = "incompatible"
        badge = f"Incompatible — No NVIDIA CUDA GPU ({gpu['name']})"
        reason = (
            f"Detected {gpu['name']} ({vendor}, {vram:.1f} GB VRAM). Requires {req['required_gpu']}. "
            "Local ONNX cutout & enhancement continue working offline without this model."
        )

    return {
        "model_id": canonical,
        "match_status": status,
        "match_badge": badge,
        "reason": reason,
        "requirements": dict(req),
    }


def detect_system_capabilities() -> dict[str, Any]:
    """Detect real CPU, RAM, GPU, VRAM, disk, and per-model NVIDIA compatibility."""
    static = _probe_cpu_and_gpu_static()
    s = get_settings()
    total_ram, avail_ram = _detect_ram_gb()
    free_disk = round(shutil.disk_usage(_models_root().parent if _models_root().parent.exists() else ROOT).free / float(1024**3), 2)

    try:
        import onnxruntime as ort
        ort_providers = list(ort.get_available_providers())
    except Exception:
        ort_providers = ["CPUExecutionProvider"]

    gpu_info = {
        "name": static["gpu_name"],
        "vendor": static["gpu_vendor"],
        "vram_gb": static["vram_gb"],
        "cuda_available": static["cuda_available"] or ("CUDAExecutionProvider" in ort_providers),
        "dml_available": "DmlExecutionProvider" in ort_providers,
        "onnx_providers": ort_providers,
    }
    if s.alphacut_vram_gb and s.alphacut_vram_gb > 0:
        gpu_info["name"] = f"Configured GPU ({s.alphacut_vram_gb:.1f} GB)"
        gpu_info["vendor"] = "NVIDIA"
        gpu_info["vram_gb"] = round(float(s.alphacut_vram_gb), 2)
        gpu_info["cuda_available"] = True

    caps: dict[str, Any] = {
        "os": platform.system(),
        "cpu": {
            "name": static["cpu_name"],
            "architecture": static["architecture"],
            "physical_cores": static["physical_cores"],
            "logical_cores": static["logical_cores"],
            "total_ram_gb": total_ram,
            "available_ram_gb": avail_ram,
        },
        "gpu": gpu_info,
        "disk": {"free_gib": free_disk},
    }
    caps["models"] = {mid: assess_model_compatibility(caps, mid) for mid in ALLOWED_NVIDIA_MODELS}
    return caps


def _ensure_manifest_skeleton(manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    data = dict(manifest) if isinstance(manifest, dict) else {}
    data.setdefault("version", 1)
    data["strict_two_model_lock"] = True
    data["allowed_models"] = list(ALLOWED_NVIDIA_MODELS)
    if not isinstance(data.get("models"), dict):
        data["models"] = {}
    return data


def _probe_local_endpoint(base_url: str, client: httpx.Client | None = None) -> bool:
    ep = f"{base_url.strip().rstrip('/')}/models"
    own_client = client is None
    http = client or httpx.Client(timeout=0.4)
    try:
        resp = http.get(ep)
        return resp.status_code < 500
    except Exception:
        return False
    finally:
        if own_client:
            http.close()


def _try_start_local_endpoint(canonical_id: str, resolved_path: str | None, base_url: str) -> str:
    """Verify local OpenAI-compatible runtime; start llama-server automatically when present."""
    if _probe_local_endpoint(base_url):
        return "online"
    static = _probe_cpu_and_gpu_static()
    has_gpu = static.get("gpu_vendor") == "NVIDIA" or static.get("cuda_available")
    if canonical_id == NVIDIA_FAST_MODEL and resolved_path and has_gpu:
        llama_bin = shutil.which("llama-server")
        if llama_bin and Path(resolved_path).is_file():
            try:
                cmd = [
                    llama_bin,
                    "-m",
                    resolved_path,
                    "-ngl",
                    "99",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "49160",
                    "--jinja",
                    "--alias",
                    canonical_id,
                ]
                popen_kwargs: dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
                if os.name == "nt":
                    popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) | getattr(
                        subprocess, "DETACHED_PROCESS", 0x008
                    )
                else:
                    popen_kwargs["start_new_session"] = True
                subprocess.Popen(cmd, **popen_kwargs)
                return "started"
            except Exception:
                return "weights-ready-server-offline"
    return "weights-ready-server-offline"


def activate_nvidia_model(model_id: str, *, auto_triggered: bool = True) -> dict[str, Any]:
    """Activate a locally installed/located NVIDIA model automatically without manual switching."""
    canonical_id = validate_nvidia_model(model_id)
    s = get_settings()
    models_root = _models_root()
    manifest = _ensure_manifest_skeleton(_read_manifest())
    models_map = manifest["models"]

    default_dir = models_root / ("NVIDIA-Nemotron-3.5-Bolt-E4B" if canonical_id == NVIDIA_FAST_MODEL else "Llama-3.1-Nemotron-Nano-VL-8B-V1")
    entry = models_map.get(canonical_id) if isinstance(models_map.get(canonical_id), dict) else {}
    present, resolved = _detect_weights(canonical_id, default_dir, entry.get("custom_path"))
    if not present:
        raise NvidiaLocalError(f"Cannot activate {canonical_id}: weights not found locally yet.")

    role = "Fast" if canonical_id == NVIDIA_FAST_MODEL else "Better"
    endpoint = s.nvidia_bolt_base_url if canonical_id == NVIDIA_FAST_MODEL else s.nvidia_vl_base_url
    for mid in ALLOWED_NVIDIA_MODELS:
        cur = models_map.get(mid) if isinstance(models_map.get(mid), dict) else {}
        cur["active"] = mid == canonical_id
        models_map[mid] = cur

    manifest["active_model"] = canonical_id
    manifest["active_role"] = role
    manifest["auto_activated"] = bool(auto_triggered)
    models_map[canonical_id]["weights_present"] = True
    models_map[canonical_id]["resolved_path"] = resolved
    models_map[canonical_id]["endpoint"] = endpoint
    _write_manifest(manifest)

    ep_status = _try_start_local_endpoint(canonical_id, resolved, endpoint)
    activation = {
        "activated": True,
        "model_id": canonical_id,
        "role": role,
        "recommended_provider": "NVIDIA Local",
        "recommended_quality": role,
        "endpoint": endpoint,
        "endpoint_status": ep_status,
        "auto_triggered": bool(auto_triggered),
    }
    with _DOWNLOAD_LOCK:
        _LAST_ACTIVATION.update(activation)
    _notify_model_change()
    return dict(activation)


def nvidia_local_status() -> dict[str, Any]:
    s = get_settings()
    models_root = _models_root()
    fast_id = validate_nvidia_model(s.nvidia_fast_model)
    better_id = validate_nvidia_model(s.nvidia_better_model)

    manifest = _read_manifest()
    m_entries = manifest.get("models") if isinstance(manifest.get("models"), dict) else {}

    bolt_entry = m_entries.get(fast_id) if isinstance(m_entries.get(fast_id), dict) else {}
    vl_entry = m_entries.get(better_id) if isinstance(m_entries.get(better_id), dict) else {}

    bolt_default = models_root / "NVIDIA-Nemotron-3.5-Bolt-E4B"
    vl_default = models_root / "Llama-3.1-Nemotron-Nano-VL-8B-V1"

    bolt_custom = bolt_entry.get("custom_path")
    vl_custom = vl_entry.get("custom_path")

    bolt_present, bolt_resolved = _detect_weights(fast_id, bolt_default, bolt_custom)
    vl_present, vl_resolved = _detect_weights(better_id, vl_default, vl_custom)

    installed_models: list[str] = []
    remaining_models: list[str] = []
    if bolt_present:
        installed_models.append(fast_id)
    else:
        remaining_models.append(fast_id)
    if vl_present:
        installed_models.append(better_id)
    else:
        remaining_models.append(better_id)

    active_model = manifest.get("active_model")
    if active_model not in installed_models:
        active_model = installed_models[0] if installed_models else None
    active_role = ("Fast" if active_model == fast_id else "Better") if active_model else None

    installed_count = len(installed_models)
    total_count = len(ALLOWED_NVIDIA_MODELS)

    with _DOWNLOAD_LOCK:
        dl_job = dict(_DOWNLOAD_STATE)
        last_act = dict(_LAST_ACTIVATION)

    bolt_role = str(bolt_entry.get("role") or "Fast")
    vl_role = str(vl_entry.get("role") or "Better")
    bolt_gib = float(bolt_entry.get("approx_gib") or 6.71)
    vl_gib = float(vl_entry.get("approx_gib") or 16.26)
    bolt_badge = "Installed locally" if bolt_present else "Weights not downloaded"
    vl_badge = "Installed locally" if vl_present else "Weights not downloaded"

    caps = detect_system_capabilities()

    fast_dict = {
        "id": fast_id,
        "role": bolt_role,
        "hf_repo": str(bolt_entry.get("hf_repo") or s.nvidia_fast_repo),
        "endpoint": str(bolt_entry.get("endpoint") or s.nvidia_bolt_base_url),
        "local_dir": str(bolt_default),
        "custom_path": bolt_custom,
        "resolved_path": bolt_resolved,
        "weights_present": bolt_present,
        "active": active_model == fast_id,
        "approx_gib": bolt_gib,
        "status_badge": bolt_badge,
        "download_endpoint": "/api/nvidia/download",
        "compatibility": caps["models"][fast_id],
    }
    better_dict = {
        "id": better_id,
        "role": vl_role,
        "hf_repo": str(vl_entry.get("hf_repo") or better_id),
        "endpoint": str(vl_entry.get("endpoint") or s.nvidia_vl_base_url),
        "local_dir": str(vl_default),
        "custom_path": vl_custom,
        "resolved_path": vl_resolved,
        "weights_present": vl_present,
        "active": active_model == better_id,
        "approx_gib": vl_gib,
        "status_badge": vl_badge,
        "download_endpoint": "/api/nvidia/download",
        "compatibility": caps["models"][better_id],
    }

    return {
        "enabled": bool(s.nvidia_local_enabled),
        "auto_activate_on_download": bool(s.nvidia_auto_activate_on_download),
        "strict_two_model_lock": True,
        "allowed_models": list(ALLOWED_NVIDIA_MODELS),
        "models_dir": str(models_root),
        "installed_count": installed_count,
        "total_count": total_count,
        "installed_ratio": f"{installed_count} / {total_count}",
        "installed_models": installed_models,
        "remaining_models": remaining_models,
        "active_model": active_model,
        "active_role": active_role,
        "auto_activation": last_act,
        "download_job": dl_job,
        "capabilities": caps,
        "manifest_models": [fast_dict, better_dict],
        "fast_model": fast_dict,
        "better_model": better_dict,
    }


def locate_nvidia_model(model_id: str, local_path: str) -> dict[str, Any]:
    """Attach an existing local directory or weight file to one of the 2 allowed NVIDIA models."""
    canonical_id = validate_nvidia_model(model_id)
    raw = (local_path or "").strip().strip('"').strip("'")
    if not raw:
        raise NvidiaLocalError("Enter or select the folder or model file path to locate.")
    target = Path(raw).expanduser().resolve()
    if not target.exists():
        raise NvidiaLocalError(f"Path not found on disk: {target}")

    if target.is_file():
        suffix = target.suffix.lower()
        allowed_ext = {".gguf"} if canonical_id == NVIDIA_FAST_MODEL else {".safetensors", ".json", ".bin"}
        if suffix not in allowed_ext or target.stat().st_size <= 0:
            raise NvidiaLocalError(f"Selected file does not match {canonical_id} weights.")
        resolved_dir = target.parent
    else:
        has_weights, _ = _detect_weights(canonical_id, target)
        if not has_weights:
            expected = "*.gguf" if canonical_id == NVIDIA_FAST_MODEL else "*.safetensors"
            raise NvidiaLocalError(f"No {expected} weight files found inside {target}.")
        resolved_dir = target

    manifest = _ensure_manifest_skeleton(_read_manifest())
    models_map = manifest["models"]
    entry = models_map.get(canonical_id) if isinstance(models_map.get(canonical_id), dict) else {}
    entry["custom_path"] = str(target if target.is_file() else resolved_dir)
    entry["weights_present"] = True
    entry["resolved_path"] = str(target)
    models_map[canonical_id] = entry
    _write_manifest(manifest)

    activation = None
    if get_settings().nvidia_auto_activate_on_download:
        activation = activate_nvidia_model(canonical_id, auto_triggered=True)
    else:
        _notify_model_change()

    return {
        "ok": True,
        "located_model": canonical_id,
        "custom_path": entry["custom_path"],
        "auto_activated": bool(activation and activation.get("activated")),
        "activation": activation,
        "status": nvidia_local_status(),
    }


def start_download_missing_models(
    model_id: str | None = None,
    *,
    use_fp4_vl: bool = False,
    run_async: bool = True,
) -> dict[str, Any]:
    """Download ONLY missing/remaining approved NVIDIA models while keeping existing ones intact."""
    requested = [validate_nvidia_model(model_id)] if (model_id and model_id.strip()) else list(ALLOWED_NVIDIA_MODELS)
    current = nvidia_local_status()
    remaining_set = set(current["remaining_models"])

    targets = [mid for mid in requested if mid in remaining_set]
    skipped = [mid for mid in requested if mid not in remaining_set]

    if not targets:
        msg = f"{current['installed_ratio']} NVIDIA models already installed locally; existing models preserved."
        with _DOWNLOAD_LOCK:
            _DOWNLOAD_STATE.update({
                "running": False,
                "target_models": [],
                "skipped_already_installed": skipped,
                "completed_models": list(current["installed_models"]),
                "error": None,
                "message": msg,
            })
        return {
            "ok": True,
            "started": False,
            "already_complete": True,
            "target_models": [],
            "skipped_already_installed": skipped,
            "message": msg,
            **current,
        }

    with _DOWNLOAD_LOCK:
        if _DOWNLOAD_STATE["running"]:
            return {
                "ok": True,
                "started": False,
                "already_running": True,
                "target_models": list(_DOWNLOAD_STATE["target_models"]),
                "skipped_already_installed": list(_DOWNLOAD_STATE["skipped_already_installed"]),
                "message": _DOWNLOAD_STATE["message"],
                **current,
            }
        _DOWNLOAD_STATE.update({
            "running": True,
            "target_models": targets,
            "skipped_already_installed": skipped,
            "completed_models": list(current["installed_models"]),
            "error": None,
            "message": f"Installing remaining model(s): {', '.join(targets)}",
        })
    _notify_model_change()

    def _worker() -> None:
        try:
            from scripts.install_nvidia_local import install_models
            install_models(targets, download=True, use_fp4_vl=use_fp4_vl)
            activated_info = None
            if get_settings().nvidia_auto_activate_on_download:
                for mid in reversed(targets):
                    try:
                        activated_info = activate_nvidia_model(mid, auto_triggered=True)
                        break
                    except NvidiaLocalError:
                        continue
            updated = nvidia_local_status()
            act_note = f" Auto-activated {activated_info['model_id']}." if activated_info else ""
            with _DOWNLOAD_LOCK:
                _DOWNLOAD_STATE.update({
                    "running": False,
                    "completed_models": list(updated["installed_models"]),
                    "auto_activated_model": activated_info["model_id"] if activated_info else None,
                    "error": None,
                    "message": f"Installed cleanly ({updated['installed_ratio']}).{act_note}",
                })
            _notify_model_change()
        except Exception as exc:
            with _DOWNLOAD_LOCK:
                _DOWNLOAD_STATE.update({
                    "running": False,
                    "error": str(exc),
                    "message": str(exc),
                })
            _notify_model_change()

    if run_async:
        Thread(target=_worker, daemon=True).start()
    else:
        _worker()

    latest = nvidia_local_status()
    return {
        "ok": _DOWNLOAD_STATE.get("error") is None,
        "started": run_async,
        "already_complete": False,
        "target_models": targets,
        "skipped_already_installed": skipped,
        "message": _DOWNLOAD_STATE.get("message", ""),
        **latest,
    }


def _call_local_openai_chat(
    *,
    base_url: str,
    model_id: str,
    prompt: str,
    image_bytes: bytes | None = None,
    force_probe: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    validate_nvidia_model(model_id)
    s = get_settings()
    if not s.nvidia_local_enabled:
        return {"available": False, "model": model_id, "guidance": None, "reason": "NVIDIA local mode disabled"}

    status = nvidia_local_status()
    slot = status["fast_model"] if model_id == NVIDIA_FAST_MODEL else status["better_model"]
    default_ep = "http://127.0.0.1:49160/v1" if model_id == NVIDIA_FAST_MODEL else "http://127.0.0.1:49161/v1"
    if not slot["weights_present"] and base_url.strip() == default_ep and not force_probe:
        return {
            "available": False,
            "model": model_id,
            "guidance": None,
            "reason": "Local NVIDIA model weights not installed in ./models/ yet.",
            "endpoint": f"{base_url.strip().rstrip('/')}/chat/completions",
        }

    endpoint = f"{base_url.strip().rstrip('/')}/chat/completions"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if s.nvidia_local_api_key.strip():
        headers["Authorization"] = f"Bearer {s.nvidia_local_api_key.strip()}"

    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    if image_bytes:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": parts if len(parts) > 1 else prompt}],
        "max_tokens": 220,
        "temperature": 0.3,
    }

    own_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(connect=1.2, read=30.0, write=10.0, pool=2.0))
    try:
        resp = http.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        choices = resp.json().get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        if not text:
            return {"available": False, "model": model_id, "guidance": None, "reason": "Empty completion"}
        return {"available": True, "model": model_id, "guidance": text, "endpoint": endpoint}
    except Exception as exc:
        return {"available": False, "model": model_id, "guidance": None, "reason": str(exc), "endpoint": endpoint}
    finally:
        if own_client:
            http.close()


def select_nvidia_model_for_mode(mode: str) -> tuple[str, str]:
    """Map every workspace mode cleanly to ONLY the 2 approved local NVIDIA models."""
    s = get_settings()
    normalized = (mode or "Fast").strip().lower()
    if normalized == "fast":
        return validate_nvidia_model(s.nvidia_fast_model), s.nvidia_bolt_base_url
    return validate_nvidia_model(s.nvidia_better_model), s.nvidia_vl_base_url


def guide_with_nvidia(
    *,
    workspace: str,
    mode: str,
    prompt: str = "",
    image_bytes: bytes | None = None,
    force_probe: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Run local single-GPU guidance via Bolt-E4B (Fast) or Nano-VL-8B-V1 (Better / Upscale / Clean)."""
    model_id, base_url = select_nvidia_model_for_mode(mode)
    directive = prompt.strip() or (
        f"Inspect this {workspace} media for {mode} processing. "
        "Identify the foreground subject cleanly, edge hair/transparent details, sharpness targets, and scene lighting."
    )
    use_image = image_bytes if model_id == NVIDIA_BETTER_MODEL or image_bytes else None
    result = _call_local_openai_chat(
        base_url=base_url,
        model_id=model_id,
        prompt=directive,
        image_bytes=use_image,
        force_probe=force_probe,
        client=client,
    )
    result["workspace"] = workspace
    result["mode"] = mode
    return result
