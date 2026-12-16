"""Local single-GPU NVIDIA 2-model installer & manifest manager for AlphaCut AI Studio.

Strictly allows ONLY:
1. nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B (HF: nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB)
2. nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1 (HF: nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1)
Heavy 30B/74B models and unapproved repos are explicitly rejected.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "models"
MANIFEST_PATH = MODELS_DIR / "manifest.json"

ALLOWED_MODELS: dict[str, dict[str, Any]] = {
    "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B": {
        "hf_repo": "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB",
        "quantized_alt_repo": "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB",
        "local_dir": "NVIDIA-Nemotron-3.5-Bolt-E4B",
        "role": "Fast",
        "port": 49160,
        "files": [
            "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf",
            "Nemotron-3.5-Bolt-E4B-mmproj-BF16.gguf",
            "README.md",
        ],
        "approx_gib": 6.71,
    },
    "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1": {
        "hf_repo": "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1",
        "quantized_alt_repo": "nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1-FP4-QAD",
        "local_dir": "Llama-3.1-Nemotron-Nano-VL-8B-V1",
        "role": "Better",
        "port": 49161,
        "files": [
            "config.json",
            "configuration.py",
            "image_processing.py",
            "modeling.py",
            "model.safetensors",
            "preprocessor_config.json",
            "special_tokens_map.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "README.md",
        ],
        "approx_gib": 16.26,
    },
}


def validate_requested_models(model_ids: list[str] | None = None) -> list[str]:
    """Ensure ONLY the two approved single-GPU NVIDIA models can be configured or installed."""
    targets = model_ids or list(ALLOWED_MODELS.keys())
    if len(targets) > 2:
        raise ValueError("Only the 2 approved NVIDIA models may be installed.")
    for mid in targets:
        if mid not in ALLOWED_MODELS:
            raise ValueError(
                f"Model '{mid}' is blocked. Only {', '.join(ALLOWED_MODELS.keys())} are permitted."
            )
    return targets


def check_environment() -> dict[str, Any]:
    """Inspect single-GPU NVIDIA CUDA availability, disk free space, and local servers."""
    free_bytes = shutil.disk_usage(ROOT).free
    nvidia_smi = shutil.which("nvidia-smi")
    gpu_name = None
    vram_mb = None
    if nvidia_smi:
        try:
            proc = subprocess.run(
                [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                line = proc.stdout.strip().splitlines()[0]
                name, _, mem = line.partition(",")
                gpu_name = name.strip()
                vram_mb = float(mem.strip())
        except Exception:
            pass
    return {
        "nvidia_gpu_detected": bool(gpu_name),
        "gpu_name": gpu_name,
        "vram_mb": vram_mb,
        "free_disk_gib": round(free_bytes / (1024**3), 2),
        "llama_server_path": shutil.which("llama-server"),
        "python_exe": sys.executable,
    }


def _existing_custom_paths() -> dict[str, str]:
    if not MANIFEST_PATH.is_file():
        return {}
    try:
        old = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        out = {}
        for mid, info in (old.get("models") or {}).items():
            if isinstance(info, dict) and info.get("custom_path"):
                out[mid] = str(info["custom_path"])
        return out
    except Exception:
        return {}


def _has_weights(canonical_id: str, subdir: Path, custom_path: str | None = None) -> tuple[bool, str | None]:
    candidates = [Path(custom_path)] if custom_path else []
    candidates.append(subdir)
    for base in candidates:
        if base.is_file() and base.stat().st_size > 0:
            return True, str(base)
        if base.is_dir():
            if "Bolt" in canonical_id:
                ggufs = [p for p in base.glob("*.gguf") if p.is_file() and p.stat().st_size > 0]
                if ggufs:
                    return True, str(ggufs[0])
            else:
                tensors = [p for p in base.glob("*.safetensors") if p.is_file() and p.stat().st_size > 0]
                if tensors:
                    return True, str(tensors[0])
    return False, None


def write_manifest(use_fp4_vl: bool = False) -> dict[str, Any]:
    """Create local models/ directory structure and manifest.json strictly for the 2 models."""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    env = check_environment()
    custom_paths = _existing_custom_paths()
    models_section: dict[str, Any] = {}
    installed_models: list[str] = []
    remaining_models: list[str] = []

    for canonical_id, spec in ALLOWED_MODELS.items():
        subdir = MODELS_DIR / spec["local_dir"]
        subdir.mkdir(parents=True, exist_ok=True)
        hf_repo = spec["quantized_alt_repo"] if (use_fp4_vl and "Nano-VL" in canonical_id) else spec["hf_repo"]
        custom_path = custom_paths.get(canonical_id)
        weights_present, resolved_path = _has_weights(canonical_id, subdir, custom_path)
        if weights_present:
            installed_models.append(canonical_id)
        else:
            remaining_models.append(canonical_id)
        models_section[canonical_id] = {
            "hf_repo": hf_repo,
            "local_dir": str(subdir),
            "custom_path": custom_path,
            "resolved_path": resolved_path,
            "role": spec["role"],
            "port": spec["port"],
            "endpoint": f"http://127.0.0.1:{spec['port']}/v1",
            "expected_files": spec["files"],
            "weights_present": weights_present,
            "approx_gib": spec["approx_gib"],
        }

    manifest = {
        "version": 1,
        "strict_two_model_lock": True,
        "allowed_models": list(ALLOWED_MODELS.keys()),
        "installed_count": len(installed_models),
        "total_count": len(ALLOWED_MODELS),
        "installed_ratio": f"{len(installed_models)} / {len(ALLOWED_MODELS)}",
        "installed_models": installed_models,
        "remaining_models": remaining_models,
        "models": models_section,
        "environment": env,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _download_hf_file(repo: str, filename: str, dest: Path, token: str | None = None) -> None:
    url = f"https://huggingface.co/{repo}/resolve/main/{filename}"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with httpx.Client(follow_redirects=True, timeout=120.0) as client:
        with client.stream("GET", url, headers=headers) as resp:
            if resp.status_code == 404 and filename == "model.safetensors":
                return  # Sharded/quantized repo variants may differ by filename.
            resp.raise_for_status()
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                    fh.write(chunk)
    tmp.replace(dest)


def install_models(model_ids: list[str] | None = None, *, download: bool = False, use_fp4_vl: bool = False) -> dict[str, Any]:
    targets = validate_requested_models(model_ids)
    manifest = write_manifest(use_fp4_vl=use_fp4_vl)
    if not download:
        return manifest

    missing = [mid for mid in targets if not manifest["models"][mid]["weights_present"]]
    if not missing:
        return manifest

    env = manifest["environment"]
    needed_gib = sum(manifest["models"][mid]["approx_gib"] for mid in missing) + 2.0
    if env["free_disk_gib"] < needed_gib:
        raise RuntimeError(f"Insufficient free disk space ({env['free_disk_gib']} GiB). At least {needed_gib:.1f} GiB needed.")

    hf_token = os.getenv("HF_TOKEN", "").strip() or None
    for canonical_id in missing:
        entry = manifest["models"][canonical_id]
        repo = entry["hf_repo"]
        target_dir = Path(entry["local_dir"])
        for fname in entry["expected_files"]:
            dest = target_dir / fname
            if dest.is_file() and dest.stat().st_size > 0:
                continue
            _download_hf_file(repo, fname, dest, token=hf_token)

    return write_manifest(use_fp4_vl=use_fp4_vl)


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure/install the 2 approved local single-GPU NVIDIA models.")
    parser.add_argument("--download", action="store_true", help="Download model weights into ./models/")
    parser.add_argument("--init-manifest", action="store_true", help="Initialize ./models/ directories and manifest.json")
    parser.add_argument("--fp4-vl", action="store_true", help="Target quantized Nano-VL-8B-V1-FP4-QAD repo")
    parser.add_argument("--model", action="append", help="Optional model ID filter (only the 2 approved IDs allowed)")
    args = parser.parse_args()

    try:
        validate_requested_models(args.model)
        result = install_models(args.model, download=args.download, use_fp4_vl=args.fp4_vl)
        print(json.dumps(result, indent=2))
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
