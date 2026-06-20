# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.hooks import collect_all

datas = [('C:\\SearchMong\\v1\\frontend', 'frontend'), ('C:\\SearchMong\\v1\\assets\\v2\\system\\tray.ico', 'assets/v2/system'), ('C:\\SearchMong\\v1\\assets\\v2\\system\\app.ico', 'assets/v2/system'), ('C:\\SearchMong\\v1\\assets\\v2\\system\\favicon.ico', 'assets/v2/system'), ('C:\\SearchMong\\v1\\assets\\v2\\logo\\logo-symbol.png', 'assets/v2/logo'), ('C:\\SearchMong\\v1\\assets\\v2\\logo\\logo-primary-black.svg', 'assets/v2/logo'), ('C:\\SearchMong\\v1\\assets\\alert.wav', 'assets'), ('C:\\SearchMong\\v1\\assets\\filetype_icons', 'filetype_icons'), ('C:\\SearchMong\\v1\\installer\\terms.txt', 'legal'), ('C:\\SearchMong\\v1\\installer\\privacy.txt', 'legal'), ('C:\\SearchMong\\v1\\assets\\chat-steps', 'assets/chat-steps'), ('C:\\SearchMong\\v1\\ffmpeg\\bin\\ffmpeg.exe', 'ffmpeg/bin'), ('C:\\SearchMong\\v1\\mpv', 'mpv')]
binaries = [('C:\\Users\\han_l\\AppData\\Local\\Programs\\Python\\Python310\\Lib\\site-packages\\_pillow_heif.cp310-win_amd64.pyd', '.'), ('C:\\Users\\han_l\\AppData\\Local\\Programs\\Python\\Python310\\Lib\\site-packages\\libheif-b635e78a7344f62641d67e07394f8251.dll', '.')]
hiddenimports = ['pystray', 'pystray._win32', 'PIL', 'PIL.Image', 'PIL.ImageDraw', 'PIL.ImageOps', 'PIL.ImageFile', 'PIL.WebPImagePlugin', 'PIL.JpegImagePlugin', 'PIL.PngImagePlugin', 'PIL.GifImagePlugin', 'PIL.BmpImagePlugin', 'PIL.TiffImagePlugin', 'PIL._webp', 'pillow_heif', '_pillow_heif', 'pillow_heif.HeifImagePlugin', 'winotify', 'win11toast', 'webview', 'clr_loader', 'pythonnet', 'uvicorn', 'uvicorn.logging', 'uvicorn.loops', 'uvicorn.loops.auto', 'uvicorn.protocols', 'uvicorn.protocols.http', 'uvicorn.protocols.http.auto', 'uvicorn.protocols.websockets', 'uvicorn.protocols.websockets.auto', 'uvicorn.lifespan', 'uvicorn.lifespan.on', 'websockets', 'qrcode', 'psutil', 'requests', '_cffi_backend', 'metadata_parser', 'backend', 'backend.api', 'backend.config', 'backend.tray', 'backend.notifier', 'backend.native_notify', 'backend.mobile_transfer', 'backend.utils', 'backend.updater']
hiddenimports += collect_submodules('PIL')
tmp_ret = collect_all('pillow_heif')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('curl_cffi')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['C:\\SearchMong\\v1\\main.py'],
    pathex=['C:\\SearchMong\\v1'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['numpy', 'scipy', 'pandas', 'matplotlib', 'cryptography', 'h2', 'hpack', 'hyperframe', 'tornado', 'watchfiles', 'setuptools', 'wheel', 'pkg_resources', 'pip', 'distutils', 'ensurepip', 'venv', 'unittest', 'test', 'tests', 'pytest', 'lib2to3', 'idlelib', 'turtledemo', 'turtle', 'pydoc', 'doctest', 'tzdata', 'pygments', 'tkinter', '_tkinter', 'Tkinter', 'mutagen', 'feedparser'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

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
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='C:\\SearchMong\\v1\\installer\\version_info.txt',
    icon=['C:\\SearchMong\\v1\\assets\\v2\\system\\app.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='CatchBox',
)
