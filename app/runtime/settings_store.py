"""SQLite 配置存储：系统设置与任务保存参数（不含任何密钥）。"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import Settings, get_settings
from app.core.database import Database
from app.runtime.parameters import masked_parameters

_URL_RE = re.compile(r"^https?://", re.I)


class SettingsError(ValueError):
    """系统设置校验失败。"""


@dataclass(frozen=True)
class SettingDef:
    """GUI 系统设置项定义；也是 settings.yaml/SQLite 覆盖键的唯一说明。"""

    key: str
    label: str
    type: str  # boolean / integer / string / directory / select
    default: Any
    section: str = "general"  # general / advanced
    minimum: int | None = None
    maximum: int | None = None
    choices: tuple[tuple[str, str], ...] = ()
    help: str = ""


SETTING_DEFS: tuple[SettingDef, ...] = (
    SettingDef(
        "browser.headless",
        "浏览器后台运行",
        "boolean",
        True,
        "general",
        help="开启后浏览器无窗口运行；关闭后显示浏览器窗口",
    ),
    SettingDef(
        "notify.enabled",
        "飞书结果通知",
        "boolean",
        True,
        "general",
        help="默认发送飞书结果卡片，可在单次执行参数中覆盖",
    ),
    SettingDef(
        "gui.autostart",
        "开机启动 GUI",
        "boolean",
        False,
        "general",
        help="登录 Windows 后自动启动标准查新助手",
    ),
    SettingDef(
        "ai.enabled",
        "AI 辅助元素定位",
        "boolean",
        False,
        "general",
        help="仅在常规定位失败时启用；需要配置模型与 STANDARD_RPA_AI_API_KEY",
    ),
    SettingDef(
        "logging.retention_days",
        "日志保留天数",
        "integer",
        30,
        "advanced",
        minimum=1,
        maximum=3650,
    ),
    SettingDef(
        "task.download_timeout_s",
        "下载等待超时（秒）",
        "integer",
        180,
        "advanced",
        minimum=10,
        maximum=3600,
    ),
    SettingDef(
        "paths.downloads",
        "下载目录",
        "directory",
        "downloads",
        "advanced",
        help="相对路径以数据目录为基准；可填写绝对路径",
    ),
    SettingDef(
        "ai.base_url",
        "AI 接口地址",
        "string",
        "https://api.openai.com/v1",
        "advanced",
        help="OpenAI 兼容 API 的 Base URL",
    ),
    SettingDef(
        "ai.model",
        "AI 模型名称",
        "string",
        "",
        "advanced",
    ),
    SettingDef(
        "ai.timeout_s",
        "AI 请求超时（秒）",
        "integer",
        8,
        "advanced",
        minimum=1,
        maximum=120,
    ),
    SettingDef(
        "gui.production_notice_ack",
        "正式运行提示已确认",
        "boolean",
        False,
        "internal",
        help="内部状态：首次正式运行提示只显示一次",
    ),
    SettingDef(
        "scheduler.missed_policy",
        "调度异常补执行策略",
        "select",
        "catch_up_once",
        "advanced",
        choices=(("catch_up_once", "错过计划后补执行一次"), ("skip", "错过计划后跳过")),
        help="电脑休眠/关机导致错过计划时的处理方式",
    ),
)
SETTING_DEF_MAP = {defn.key: defn for defn in SETTING_DEFS}


# 旧数据库缺少 app_settings 时返回空；不在这里做迁移
def _read_only_rows(db_path: Path) -> dict[str, Any]:
    if not db_path.is_file():
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    except (sqlite3.Error, OSError):
        return {}
    finally:
        if conn is not None:
            conn.close()
    result: dict[str, Any] = {}
    for key, raw in rows:
        if key not in SETTING_DEF_MAP:
            continue
        try:
            result[key] = json.loads(raw)
        except (TypeError, ValueError):
            continue
    return result


def coerce_setting(defn: SettingDef, value: Any) -> Any:
    """校验并规范化单个系统设置值。"""
    if defn.type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
        raise SettingsError(f"{defn.label} 必须为布尔值")
    if defn.type == "integer":
        if isinstance(value, bool):
            raise SettingsError(f"{defn.label} 必须为整数")
        try:
            number = int(str(value).strip())
        except ValueError as exc:
            raise SettingsError(f"{defn.label} 必须为整数") from exc
        if defn.minimum is not None and number < defn.minimum:
            raise SettingsError(f"{defn.label} 不能小于 {defn.minimum}")
        if defn.maximum is not None and number > defn.maximum:
            raise SettingsError(f"{defn.label} 不能大于 {defn.maximum}")
        return number
    if defn.type == "select":
        text = str(value).strip()
        allowed = [choice[0] for choice in defn.choices]
        if text not in allowed:
            raise SettingsError(f"{defn.label} 可选值应为: {', '.join(allowed)}")
        return text
    if defn.type == "directory":
        text = str(value).strip()
        if not text:
            raise SettingsError(f"{defn.label} 不能为空")
        return text
    text = str(value).strip()
    if defn.key == "ai.base_url" and text and not _URL_RE.match(text):
        raise SettingsError("AI 接口地址必须以 http:// 或 https:// 开头")
    return text


def get_system_settings(settings: Settings | None = None) -> dict[str, Any]:
    """读取生效中的系统设置（代码默认 < settings.yaml < SQLite 覆盖）。"""
    cfg = settings or get_settings()
    values = {defn.key: defn.default for defn in SETTING_DEFS}
    values.update(
        {
            "browser.headless": cfg.headless,
            "notify.enabled": cfg.notify_enabled,
            "gui.autostart": cfg.gui_autostart,
            "logging.retention_days": cfg.logging_retention_days,
            "task.download_timeout_s": cfg.download_timeout_s,
            "paths.downloads": str(cfg.downloads_dir),
            "ai.enabled": cfg.ai_enabled,
            "ai.base_url": cfg.ai_base_url,
            "ai.model": cfg.ai_model,
            "ai.timeout_s": cfg.ai_timeout_s,
            "scheduler.missed_policy": cfg.scheduler_missed_policy,
        }
    )
    return values


class SettingsStore:
    """系统设置与任务参数持久化；值以 JSON 写入现有 SQLite。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="seconds")

    def get_settings(self) -> dict[str, Any]:
        stored = _read_only_rows(self._db.path)
        values = {defn.key: defn.default for defn in SETTING_DEFS}
        for key, value in stored.items():
            values[key] = value
        return values

    def set_setting(self, key: str, value: Any) -> Any:
        if key not in SETTING_DEF_MAP:
            raise SettingsError(f"未知系统设置: {key}")
        coerced = coerce_setting(SETTING_DEF_MAP[key], value)
        with self._db.conn:
            self._db.conn.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (key, json.dumps(coerced, ensure_ascii=False), self._now()),
            )
        return coerced

    def set_settings(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """批量校验后一次事务保存，任一校验失败不写入任何项。"""
        normalized = {
            key: coerce_setting(SETTING_DEF_MAP[key], value)
            for key, value in values.items()
            if key in SETTING_DEF_MAP
        }
        unknown = set(values) - set(SETTING_DEF_MAP)
        if unknown:
            raise SettingsError(f"未知系统设置: {', '.join(sorted(unknown))}")
        now = self._now()
        with self._db.conn:
            for key, value in normalized.items():
                self._db.conn.execute(
                    "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "updated_at = excluded.updated_at",
                    (key, json.dumps(value, ensure_ascii=False), now),
                )
        return normalized

    def reset_settings(self) -> None:
        with self._db.conn:
            self._db.conn.execute("DELETE FROM app_settings")

    def get_task_params(self, task_name: str) -> dict[str, Any]:
        row = self._db.conn.execute(
            "SELECT params_json FROM task_params WHERE task_name = ?", (task_name,)
        ).fetchone()
        if row is None:
            return {}
        try:
            value = json.loads(row[0])
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def save_task_params(self, task_name: str, params: Mapping[str, Any]) -> None:
        payload = json.dumps(dict(params), ensure_ascii=False, default=str)
        with self._db.conn:
            self._db.conn.execute(
                "INSERT INTO task_params (task_name, params_json, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(task_name) DO UPDATE SET "
                "params_json = excluded.params_json, updated_at = excluded.updated_at",
                (task_name, payload, self._now()),
            )

    def reset_task_params(self, task_name: str) -> None:
        with self._db.conn:
            self._db.conn.execute(
                "DELETE FROM task_params WHERE task_name = ?", (task_name,)
            )


def load_saved_task_params(db_path: Path, task_name: str) -> dict[str, Any]:
    """只读读取任务保存参数；数据库或表不存在时返回空，不产生副作用。"""
    if not db_path.is_file():
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
        row = conn.execute(
            "SELECT params_json FROM task_params WHERE task_name = ?", (task_name,)
        ).fetchone()
    except (sqlite3.Error, OSError):
        return {}
    finally:
        if conn is not None:
            conn.close()
    if row is None:
        return {}
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _date_to_text(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value.isoformat() if hasattr(value, "isoformat") else value
        for key, value in values.items()
    }


def resolve_task_parameters(
    task_name: str,
    *,
    run_values: Mapping[str, Any] | None = None,
    saved_values: Mapping[str, Any] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """解析任务参数（CLI/GUI/调度共用）：本次 > 任务保存 > 系统设置 > 默认。"""
    from app.runtime.registry import get_tasks

    spec = get_tasks()[task_name]
    cfg = settings or get_settings()
    if saved_values is None:
        saved_values = load_saved_task_params(cfg.database_path, task_name)
    from app.runtime.parameters import resolve_parameters, system_parameter_values

    return resolve_parameters(
        spec.parameters,
        run_values=run_values,
        saved_values=_date_to_text(saved_values or {}),
        system_values=system_parameter_values(cfg),
    )


def apply_settings_to_config(cfg: Any, values: Mapping[str, Any]) -> None:
    """把已保存的系统设置应用到当前进程的配置对象（下次进程启动读库同样生效）。"""
    if "browser.headless" in values:
        cfg.headless = bool(values["browser.headless"])
    if "notify.enabled" in values:
        cfg.notify_enabled = bool(values["notify.enabled"])
    if "gui.autostart" in values:
        cfg.gui_autostart = bool(values["gui.autostart"])
    if "logging.retention_days" in values:
        cfg.logging_retention_days = int(values["logging.retention_days"])
    if "task.download_timeout_s" in values:
        cfg.download_timeout_s = int(values["task.download_timeout_s"])
    if "paths.downloads" in values:
        from app.core.config import ROOT

        raw = Path(str(values["paths.downloads"]))
        cfg.downloads_dir = raw if raw.is_absolute() else ROOT / raw
    if "ai.enabled" in values:
        cfg.ai_enabled = bool(values["ai.enabled"])
    if "ai.base_url" in values:
        cfg.ai_base_url = str(values["ai.base_url"])
    if "ai.model" in values:
        cfg.ai_model = str(values["ai.model"])
    if "ai.timeout_s" in values:
        cfg.ai_timeout_s = int(values["ai.timeout_s"])
    if "scheduler.missed_policy" in values:
        cfg.scheduler_missed_policy = str(values["scheduler.missed_policy"])


def ai_available(settings: Settings | None = None) -> bool:
    cfg = settings or get_settings()
    return bool(cfg.ai_enabled and cfg.ai_base_url and cfg.ai_model and cfg.ai_api_key)


def mask_for_snapshot(params: Mapping[str, Any]) -> str:
    """脱敏参数快照 JSON（数据库与日志使用）。"""
    return json.dumps(masked_parameters(params), ensure_ascii=False, sort_keys=True)


__all__ = [
    "SETTING_DEFS",
    "SETTING_DEF_MAP",
    "SettingDef",
    "SettingsError",
    "SettingsStore",
    "ai_available",
    "apply_settings_to_config",
    "coerce_setting",
    "get_system_settings",
    "load_saved_task_params",
    "mask_for_snapshot",
    "resolve_task_parameters",
]
