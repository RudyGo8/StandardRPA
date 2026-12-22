"""设计令牌与 QSS 加载：颜色、字体与图标集中管理，页面不硬编码样式。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from string import Template

from PySide6.QtGui import QColor, QFont, QIcon

GUI_DIR = Path(__file__).resolve().parents[1]
ASSETS_DIR = GUI_DIR / "assets"
QSS_PATH = Path(__file__).resolve().parent / "theme.qss"

COLORS: dict[str, str] = {
    "primary": "#F56822",
    "primaryHover": "#E85A16",
    "primaryPressed": "#D24E10",
    "primarySoft": "#FFF1E8",
    "primarySoftPressed": "#FFE3D2",
    "bg": "#F6F7F9",
    "card": "#FFFFFF",
    "text": "#273142",
    "muted": "#8C96A6",
    "border": "#E6E9EF",
    "borderHover": "#CBD2DC",
    "success": "#10A574",
    "successSoft": "#E8F7F1",
    "successBorder": "#BFE8D9",
    "warning": "#E98B20",
    "warningText": "#A55E0C",
    "warningSoft": "#FFF5E8",
    "warningBorder": "#F6DAB6",
    "error": "#E65353",
    "errorSoft": "#FDECEC",
    "errorBorder": "#F4C4C4",
    "white": "#FFFFFF",
    "inputBg": "#FBFCFD",
    "logBg": "#FBFCFD",
    "hoverBg": "#F1F3F6",
    "disabledBg": "#F3F4F6",
    "disabledText": "#B3BBC7",
    "scrollbar": "#D9DEE6",
    "scrollbarHover": "#BFC7D2",
}

# 日志语义颜色
LOG_LEVEL_COLORS: dict[str, str] = {
    "信息": COLORS["text"],
    "成功": COLORS["success"],
    "警告": COLORS["warning"],
    "错误": COLORS["error"],
}


@lru_cache(maxsize=1)
def stylesheet() -> str:
    template = Template(QSS_PATH.read_text(encoding="utf-8"))
    return template.substitute(COLORS)


def color(name: str) -> QColor:
    return QColor(COLORS[name])


def app_font(point_size: int = 10) -> QFont:
    """英文/数字优先 Segoe UI，中文回退 Microsoft YaHei UI。"""
    font = QFont()
    font.setFamilies(["Segoe UI", "Microsoft YaHei UI"])
    font.setPointSize(point_size)
    return font


def log_font(point_size: int = 10) -> QFont:
    font = QFont()
    font.setFamilies(["Consolas", "Microsoft YaHei UI"])
    font.setPointSize(point_size)
    return font


def asset_path(name: str) -> str:
    return str(ASSETS_DIR / name)


def icon(name: str) -> QIcon:
    return QIcon(asset_path(name))
