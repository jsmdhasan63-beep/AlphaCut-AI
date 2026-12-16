# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent

hidden_imports = sorted(
    set(
        [
            "uvicorn.logging",
            "uvicorn.loops.auto",
            "uvicorn.protocols.http.auto",
            "uvicorn.protocols.websockets.auto",
            "uvicorn.lifespan.on",
            "pydantic_settings",
            "multipart",
            "python_multipart",
            "PIL",
            "scipy",
            "numpy",
            "httpx",
            "onnxruntime",
            "rembg",
        ]
        + collect_submodules("backend")
    )
)

datas = [
    (str(ROOT / "frontend"), "frontend"),
    (str(ROOT / "VERSION"), "."),
    (str(ROOT / ".env.example"), "."),
]
for pkg in ("rembg", "onnxruntime"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

a = Analysis(
    [str(ROOT / "packaging" / "backend_runner.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="alphacut-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="alphacut-backend",
)
