@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set PY_EXE=.venv\Scripts\python.exe
if not exist "%PY_EXE%" set PY_EXE=python

if "%~1"=="--install" (
  echo [AlphaCut AI] Downloading approved 2-model NVIDIA stack into .\models\ ...
  "%PY_EXE%" scripts\install_nvidia_local.py --download
  if errorlevel 1 exit /b 1
) else (
  "%PY_EXE%" scripts\install_nvidia_local.py --init-manifest >nul
)

where nvidia-smi >nul 2>nul
if errorlevel 1 (
  echo [AlphaCut AI] NVIDIA GPU driver / nvidia-smi not found on this host.
  echo Local ONNX cutout & enhancement remain active; install NVIDIA CUDA drivers + llama-server to serve Bolt-E4B and Nano-VL-8B-V1 locally.
  exit /b 1
)

set BOLT_GGUF=models\NVIDIA-Nemotron-3.5-Bolt-E4B\Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf
set BOLT_MMPROJ=models\NVIDIA-Nemotron-3.5-Bolt-E4B\Nemotron-3.5-Bolt-E4B-mmproj-BF16.gguf
set VL_DIR=models\Llama-3.1-Nemotron-Nano-VL-8B-V1

if not exist "%BOLT_GGUF%" (
  echo [AlphaCut AI] Missing %BOLT_GGUF%. Run: Start_NVIDIA_Local_Models.bat --install
  exit /b 1
)

where llama-server >nul 2>nul
if not errorlevel 1 (
  echo [AlphaCut AI] Starting NVIDIA-Nemotron-3.5-Bolt-E4B on 127.0.0.1:49160 ...
  start "AlphaCut-Nemotron-Bolt-E4B" llama-server -m "%BOLT_GGUF%" --mmproj "%BOLT_MMPROJ%" -ngl 99 --host 127.0.0.1 --port 49160 --jinja --alias nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B
) else (
  echo [AlphaCut AI] llama-server not found on PATH; install llama.cpp to launch Bolt-E4B GGUF server on port 49160.
)

if exist "%VL_DIR%\model.safetensors" (
  "%PY_EXE%" -c "import torch, transformers" >nul 2>nul
  if not errorlevel 1 (
    echo [AlphaCut AI] Llama-3.1-Nemotron-Nano-VL-8B-V1 weights staged at %VL_DIR% (configure vLLM/NIM on port 49161 or direct CUDA).
  ) else (
    echo [AlphaCut AI] Install torch + transformers + accelerate to serve %VL_DIR% on single GPU port 49161.
  )
)

exit /b 0
