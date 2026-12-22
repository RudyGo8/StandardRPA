"""配置加载：密钥走 .env，业务配置走 config/settings.yaml。"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


class Settings:
    """全局配置。密钥只从环境变量读，不允许写进 yaml 或代码。"""

    def __init__(self) -> None:
        # 以 .env 为准：避免系统/父进程遗留的旧环境变量覆盖当前项目配置
        load_dotenv(ROOT / ".env", override=True)
        try:
            raw = yaml.safe_load(
                (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
            )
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

        # 密钥
        self.rpa_username: str = self._env("RPA_USERNAME")
        self.rpa_password: str = self._env("RPA_PASSWORD")
        self.feishu_app_id: str = self._env("FEISHU_APP_ID")
        self.feishu_app_secret: str = self._env("FEISHU_APP_SECRET")
        self.dashscope_api_key: str = self._env("DASHSCOPE_API_KEY")
        self.feishu_webhook: str = self._env("FEISHU_WEBHOOK")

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
        if (
            self.cleanup_retention_days < 0
            or self.logging_retention_days < 0
            or self.artifacts_retention_days < 0
        ):
            raise RuntimeError("retention_days 配置不能为负数")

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
