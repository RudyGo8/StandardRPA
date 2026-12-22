"""Windows 开机启动 GUI：只写当前用户注册表 Run 项，失败返回真实原因。"""

from __future__ import annotations

import sys
from pathlib import Path

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "StandardRPA"


def autostart_command() -> str:
    """返回开机启动命令行；开发环境和打包后的 exe 各自指向稳定入口。"""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    executable = pythonw if pythonw.is_file() else python
    return f'"{executable}" -m app.gui_main'


def set_autostart(enabled: bool) -> None:
    try:
        import winreg
    except ImportError as exc:  # 非 Windows 环境
        raise OSError("当前环境不支持 Windows 开机启动设置") from exc
    if sys.platform != "win32":
        raise OSError("当前环境不支持 Windows 开机启动设置")
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(
                    key, _VALUE_NAME, 0, winreg.REG_SZ, autostart_command()
                )
            else:
                try:
                    winreg.DeleteValue(key, _VALUE_NAME)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        raise OSError(f"设置开机启动失败: {exc}") from exc


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, _VALUE_NAME)
            return True
    except (ImportError, OSError):
        return False
