"""配置加载：密钥走 .env，业务配置走 config/settings.yaml。"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

# 开发模式：代码目录即数据目录；打包后：资源在 _MEIPASS，可写数据在 %LOCALAPPDATA%\StandardRPA
BUNDLED_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
if getattr(sys, "frozen", False):
    ROOT = Path(
        os.getenv("STANDARD_RPA_HOME")
        or Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "StandardRPA"
    )
else:
    ROOT = Path(__file__).resolve().parents[2]

# SQLite app_settings 中允许覆盖到系统配置的键（不包含任何密钥）
_SETTING_OVERRIDES = {
    "browser.headless": ("headless", bool),
    "notify.enabled": ("notify_enabled", bool),
    "gui.autostart": ("gui_autostart", bool),
    "logging.retention_days": ("logging_retention_days", int),
    "task.download_timeout_s": ("download_timeout_s", int),
    "paths.downloads": ("downloads_dir", "path"),
    "ai.enabled": ("ai_enabled", bool),
    "ai.base_url": ("ai_base_url", str),
    "ai.model": ("ai_model", str),
    "ai.timeout_s": ("ai_timeout_s", int),
    "scheduler.missed_policy": ("scheduler_missed_policy", str),
}


def default_playwright_browsers_dir() -> Path | None:
    """Playwright 默认浏览器缓存目录（与 install-browser 安装位置保持一致）。"""
    env = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env and env != "0":
        return Path(env)
    if sys.platform == "win32":
        local = os.getenv("LOCALAPPDATA")
        if not local:
            return None
        return Path(local) / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def configure_frozen_playwright_browsers_path() -> None:
    """PyInstaller/Nuitka 冻结运行时 Playwright 默认查找包内 .local-browsers。

    在启动 driver 前显式指定用户缓存目录，使打包版与 install-browser 安装位置一致。
    """
    if not getattr(sys, "frozen", False):
        return
    if os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip():
        return
    directory = default_playwright_browsers_dir()
    if directory is not None:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(directory)


def _load_setting_overrides(database_path: Path) -> dict[str, Any]:
    """只读加载 SQLite 中保存的系统设置；数据库/表不存在时返回空。"""
    if not database_path.is_file():
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    except (sqlite3.Error, OSError):
        return {}
    finally:
        if conn is not None:
            conn.close()
    result: dict[str, Any] = {}
    for key, raw in rows:
        if key not in _SETTING_OVERRIDES:
            continue
        attr, kind = _SETTING_OVERRIDES[key]
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            continue
        try:
            if kind == "path":
                value = Path(str(value))
            else:
                value = kind(value)
        except (TypeError, ValueError):
            continue
        result[attr] = value
    return result


class Settings:
    """全局配置。密钥只从环境变量读，不允许写进 yaml 或代码。"""

    def __init__(self) -> None:
        # 以 .env 为准：避免系统/父进程遗留的旧环境变量覆盖当前项目配置
        load_dotenv(ROOT / ".env", override=True)
        yaml_path = ROOT / "config" / "settings.yaml"
        if not yaml_path.is_file():
            yaml_path = BUNDLED_ROOT / "config" / "settings.yaml"
        try:
            raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise RuntimeError(f"配置文件读取失败: {exc}") from exc
        if not isinstance(raw, dict):
            raise RuntimeError("配置格式错误: settings.yaml 应为映射")
        missing_sections = [
            name
            for name in ("site", "feishu", "paths", "browser", "task")
            if name not in raw
        ]
        if missing_sections:
            raise RuntimeError(f"配置缺少必要段落: {', '.join(missing_sections)}")

        site = raw["site"]
        feishu = raw["feishu"]
        paths = raw["paths"]
        browser = raw["browser"]
        task = raw["task"]
        monthly_cfg = raw.get("monthly") or {}
        cleanup = raw.get("cleanup") or {}
        logging_cfg = raw.get("logging") or {}
        artifacts_cfg = raw.get("artifacts") or {}
        notify_cfg = raw.get("notify") or {}
        gui_cfg = raw.get("gui") or {}
        scheduler_cfg = raw.get("scheduler") or {}
        ai_cfg = raw.get("ai") or {}

        # 密钥
        self.rpa_username: str = self._env("RPA_USERNAME")
        self.rpa_password: str = self._env("RPA_PASSWORD")
        self.feishu_app_id: str = self._env("FEISHU_APP_ID")
        self.feishu_app_secret: str = self._env("FEISHU_APP_SECRET")
        self.dashscope_api_key: str = self._env("DASHSCOPE_API_KEY")
        self.feishu_webhook: str = self._env("FEISHU_WEBHOOK")
        # AI 辅助定位密钥可选，不放在 yaml/SQLite
        self.ai_api_key: str = (
            os.getenv("STANDARD_RPA_AI_API_KEY", "").strip()
            or os.getenv("OPENAI_API_KEY", "").strip()
        )

        # 站点
        self.login_url: str = site["login_url"]
        self.root_url: str = site["root_url"]

        # 飞书
        self.feishu_app_token: str = feishu["app_token"]
        self.table_demand: str = feishu["table_demand"]
        self.table_library: str = feishu["table_library"]
        self.wiki_space_id: str = str(feishu["wiki_space_id"])
        self.wiki_parent_token: str = feishu["wiki_parent_token"]
        self.wiki_base_url: str = feishu["wiki_base_url"]
        self.upload_folder_name: str = feishu["upload_folder_name"]
        # 可选：通知卡片按钮跳转地址；未配置时隐藏对应按钮
        self.table_demand_url: str = str(feishu.get("table_demand_url", "")).strip()
        self.table_library_url: str = str(feishu.get("table_library_url", "")).strip()

        # 路径
        self.downloads_dir: Path = self._path(paths["downloads"])
        self.monthly_exports_dir: Path = self._path(
            paths.get("monthly_exports", "downloads/monthly")
        )
        self.logs_dir: Path = self._path(paths["logs"])
        self.state_file: Path = self._path(paths["state_file"])
        self.database_path: Path = self._path(paths.get("database", ".cache/state.db"))

        # 浏览器
        self.headless: bool = bool(browser.get("headless", True))
        self.slow_mo_ms: int = int(browser.get("slow_mo_ms", 0))
        # 默认开启 HTTPS 证书校验；确需访问证书异常站点时再显式关闭
        self.ignore_https_errors: bool = bool(browser.get("ignore_https_errors", False))

        # 任务
        self.hostel_days: int = int(task.get("hostel_days", 3))
        self.download_timeout_s: int = int(task.get("download_timeout_s", 180))
        self.record_wait_timeout_s: int = int(task.get("record_wait_timeout_s", 60))

        if (
            self.hostel_days <= 0
            or self.download_timeout_s <= 0
            or self.record_wait_timeout_s <= 0
        ):
            raise RuntimeError("task 超时/托管天数配置必须大于 0")

        # 月度查新
        self.monthly_cleanup_retention_days: int = int(
            monthly_cfg.get("cleanup_retention_days", 31)
        )
        self.monthly_excel_download_timeout_s: int = int(
            monthly_cfg.get("excel_download_timeout_s", 120)
        )
        self.monthly_record_wait_timeout_s: int = int(
            monthly_cfg.get("record_wait_timeout_s", 120)
        )
        self.monthly_download_timeout_s: int = int(
            monthly_cfg.get("download_timeout_s", 300)
        )
        if (
            self.monthly_cleanup_retention_days < 0
            or self.monthly_excel_download_timeout_s <= 0
            or self.monthly_record_wait_timeout_s <= 0
            or self.monthly_download_timeout_s <= 0
        ):
            raise RuntimeError("monthly 保留天数不能为负，超时配置必须大于 0")

        # 日志与异常现场
        self.logging_format: str = str(logging_cfg.get("format", "text")).lower()
        if self.logging_format not in ("text", "json"):
            raise RuntimeError("logging.format 配置仅支持 text 或 json")
        self.logging_retention_days: int = int(logging_cfg.get("retention_days", 30))
        self.artifacts_enabled: bool = bool(artifacts_cfg.get("enabled", True))
        self.artifacts_dir: Path = self._path(
            artifacts_cfg.get("dir", "logs/artifacts")
        )
        self.artifacts_retention_days: int = int(artifacts_cfg.get("retention_days", 7))
        self.artifacts_save_html: bool = bool(artifacts_cfg.get("save_html", False))

        # 清理策略：只清理归属明确且已完成处理的文件
        self.cleanup_enabled: bool = bool(cleanup.get("enabled", True))
        self.cleanup_retention_days: int = int(cleanup.get("retention_days", 7))
        # 远端临时文件夹清理默认关闭，需显式开启
        self.cleanup_remote_temp_folders: bool = bool(
            cleanup.get("remote_temp_folders", False)
        )
        # 通知 / GUI / 调度 / AI 辅助定位
        self.notify_enabled: bool = bool(notify_cfg.get("enabled", True))
        self.gui_autostart: bool = bool(gui_cfg.get("autostart", False))
        self.scheduler_missed_policy: str = str(
            scheduler_cfg.get("missed_policy", "catch_up_once")
        )
        if self.scheduler_missed_policy not in ("catch_up_once", "skip"):
            raise RuntimeError("scheduler.missed_policy 仅支持 catch_up_once 或 skip")
        self.ai_enabled: bool = bool(ai_cfg.get("enabled", False))
        self.ai_base_url: str = str(ai_cfg.get("base_url", "https://api.openai.com/v1"))
        self.ai_model: str = str(ai_cfg.get("model", ""))
        self.ai_timeout_s: int = int(ai_cfg.get("timeout_s", 8))
        self.ai_min_confidence: float = float(ai_cfg.get("min_confidence", 0.85))
        self.ai_max_candidates: int = int(ai_cfg.get("max_candidates", 40))
        if self.ai_timeout_s <= 0 or self.ai_max_candidates <= 0:
            raise RuntimeError("ai 超时与最大候选数必须大于 0")
        if not 0 < self.ai_min_confidence <= 1:
            raise RuntimeError("ai.min_confidence 必须在 (0, 1] 内")
        # GUI 保存的系统设置（SQLite）覆盖对应系统配置；环境变量/单次参数仍优先
        self._overrides = _load_setting_overrides(self.database_path)
        if "headless" in self._overrides:
            self.headless = bool(self._overrides["headless"])
        if "notify_enabled" in self._overrides:
            self.notify_enabled = bool(self._overrides["notify_enabled"])
        if "gui_autostart" in self._overrides:
            self.gui_autostart = bool(self._overrides["gui_autostart"])
        if "logging_retention_days" in self._overrides:
            self.logging_retention_days = int(self._overrides["logging_retention_days"])
        if "download_timeout_s" in self._overrides:
            self.download_timeout_s = int(self._overrides["download_timeout_s"])
        if "downloads_dir" in self._overrides:
            raw_downloads = self._overrides["downloads_dir"]
            self.downloads_dir = (
                raw_downloads if raw_downloads.is_absolute() else ROOT / raw_downloads
            )
        if "ai_enabled" in self._overrides:
            self.ai_enabled = bool(self._overrides["ai_enabled"])
        if "ai_base_url" in self._overrides:
            self.ai_base_url = str(self._overrides["ai_base_url"])
        if "ai_model" in self._overrides:
            self.ai_model = str(self._overrides["ai_model"])
        if "ai_timeout_s" in self._overrides:
            self.ai_timeout_s = int(self._overrides["ai_timeout_s"])
        if "scheduler_missed_policy" in self._overrides:
            policy = str(self._overrides["scheduler_missed_policy"])
            if policy in ("catch_up_once", "skip"):
                self.scheduler_missed_policy = policy
        if (
            self.cleanup_retention_days < 0
            or self.logging_retention_days < 0
            or self.artifacts_retention_days < 0
        ):
            raise RuntimeError("retention_days 配置不能为负数")
        if self.download_timeout_s <= 0:
            raise RuntimeError("task.download_timeout_s 必须大于 0")

    @staticmethod
    def _env(name: str) -> str:
        value = os.getenv(name, "").strip()
        if not value:
            raise RuntimeError(f"缺少环境变量 {name}，请检查 .env")
        return value

    @staticmethod
    def _path(value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else ROOT / p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """延迟加载并缓存配置；首次调用时才读取 .env 并校验密钥。"""
    return Settings()
