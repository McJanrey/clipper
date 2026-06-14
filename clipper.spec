# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the Clipper GUI (light launcher).
# Bundles only the GUI + pipeline source + uv.exe. The heavy whisper/CUDA
# runtime is provisioned on first launch by gui.bootstrap().
import os

icon = "assets/clipper.ico" if os.path.isfile("assets/clipper.ico") else None

a = Analysis(
    ["gui.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("clipper", "clipper"),
        ("web", "web"),
        ("clip.py", "."),
        ("app.py", "."),
        ("vendor/uv.exe", "vendor"),
    ],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["numpy", "ctranslate2", "faster_whisper", "torch", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Clipper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=icon,
    version="version_info.txt" if os.path.isfile("version_info.txt") else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Clipper",
)
