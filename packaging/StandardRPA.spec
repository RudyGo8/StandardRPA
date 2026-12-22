# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 配置：同一 EXE 双击启动 GUI，带子命令时走 CLI。

- PySide6 / Playwright driver 打包进程序目录；Chromium 浏览器由 install-browser 安装到用户缓存。
- config/settings.yaml 与 .env.example 作为只读模板打包，不包含 .env、登录态、日志或真实密钥。
- 可写数据目录由 app.core.config 解析为 %LOCALAPPDATA%\\StandardRPA（或 STANDARD_RPA_HOME）。
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_ROOT = Path(SPECPATH).parent

datas = [
    (str(PROJECT_ROOT / "config" / "settings.yaml"), "config"),
    (str(PROJECT_ROOT / ".env.example"), "config"),
    (str(PROJECT_ROOT / "app" / "gui" / "styles" / "theme.qss"), "app/gui/styles"),
    (str(PROJECT_ROOT / "app" / "gui" / "assets"), "app/gui/assets"),
]
datas += collect_data_files("playwright")

hiddenimports = [
    "pythoncom",
    "pywintypes",
    "win32api",
    "winreg",
    *collect_submodules("win32com"),
]

a = Analysis(
    [str(PROJECT_ROOT / "app" / "entry.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "pytest",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtPdf",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.Qt3DCore",
        "PySide6.QtMultimedia",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="StandardRPA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="StandardRPA",
)
