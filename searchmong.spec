# -*- mode: python ; coding: utf-8 -*-
"""
CatchBox v1.0 - PyInstaller Build Specification
Run: pyinstaller catchbox.spec
"""

import sys
from pathlib import Path

block_cipher = None
base_dir = Path(SPECPATH)

a = Analysis(
    ['main.py'],
    pathex=[str(base_dir)],
    binaries=[],
    datas=[
        (str(base_dir / 'frontend'), 'frontend'),
        (str(base_dir / 'data'), 'data'),
    ],
    hiddenimports=[
        # FastAPI / Uvicorn / Starlette internals
        'uvicorn.logging',
        'uvicorn.loops.auto',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan.on',
        # pystray backend
        'pystray._win32',
        # winotify
        'winotify',
        # psutil (optional but bundled)
        'psutil',
        # Backend modules (ensure inclusion)
        'backend',
        'backend.api',
        'backend.notifier',
        'backend.tray',
        'backend.utils',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='CatchBox',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,       # No console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(base_dir / 'assets' / 'v2' / 'system' / 'app.ico'),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='CatchBox',
)
