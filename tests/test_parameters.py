"""P7 统一参数模型测试：默认值、类型、条件、日期边界、优先级与脱敏。"""

from __future__ import annotations

import argparse
import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.database import Database
from app.runtime.parameters import (
    DAILY_PARAMETERS,
    MONTHLY_PARAMETERS,
    ParameterDef,
    ParameterError,
    add_parameter_arguments,
    daily_start_end,
    masked_parameters,
    parameters_from_namespace,
    parameters_to_argv,
    resolve_parameters,
    validate_parameters,
    validate_partial,
)
from app.runtime.registry import get_tasks
from app.runtime.settings_store import (
    SettingsError,
    SettingsStore,
    resolve_task_parameters,
)


def _defs(*defs: ParameterDef) -> tuple[ParameterDef, ...]:
    return defs


def test_参数默认值_日常与月度():
    daily = validate_parameters(DAILY_PARAMETERS, {})
    assert daily == {
        "date_mode": "all",
        "start_date": None,
        "end_date": None,
        "limit": None,
        "headless": True,
        "dry_run": False,
        "notify": True,
    }
    monthly = validate_parameters(MONTHLY_PARAMETERS, {})
    assert monthly["limit"] is None
    assert monthly["headless"] is True
    assert monthly["dry_run"] is False
    assert monthly["notify"] is True


def test_参数元数据包含中文标签类型与帮助():
    for defn in (*DAILY_PARAMETERS, *MONTHLY_PARAMETERS):
        assert defn.label and defn.type and defn.help
    names = [defn.name for defn in DAILY_PARAMETERS]
    assert len(names) == len(set(names))
    end = next(defn for defn in DAILY_PARAMETERS if defn.name == "end_date")
    assert end.condition == "date_mode == 'custom'"
    # 任务卡片元数据来自同一 TaskSpec
    tasks = get_tasks()
    assert tasks["daily"].label == "日常查新"
    assert tasks["monthly"].schedule_kind == "monthly"
    assert tasks["daily"].parameters == DAILY_PARAMETERS


def test_参数类型校验_全部八种类型(tmp_path):
    file_path = tmp_path / "a.txt"
    file_path.write_text("x", encoding="utf-8")
    defs = _defs(
        ParameterDef("s", "文本", "string", default=""),
        ParameterDef("i", "整数", "integer", default=1, minimum=1, maximum=10),
        ParameterDef("b", "布尔", "boolean", default=False),
        ParameterDef("d", "日期", "date"),
        ParameterDef("t", "时间", "time", default="09:00"),
        ParameterDef(
            "c", "选择", "select", default="a", choices=(("a", "A"), ("b", "B"))
        ),
        ParameterDef("f", "文件", "file", default=str(file_path)),
        ParameterDef("dir", "目录", "directory", default=str(tmp_path)),
    )
    values = validate_parameters(
        defs,
        {
            "s": "中文",
            "i": "5",
            "b": "true",
            "d": "2026-12-22",
            "t": "07:05",
            "c": "b",
            "f": str(file_path),
            "dir": str(tmp_path),
        },
    )
    assert values["i"] == 5
    assert values["b"] is True
    assert values["d"] == datetime.date(2026, 12, 22)
    assert values["t"] == "07:05"
    assert values["c"] == "b"

    bad = [
        ({"i": 0}, "i"),
        ({"i": 11}, "i"),
        ({"i": "abc"}, "i"),
        ({"b": "maybe"}, "b"),
        ({"d": "2026/12/22"}, "d"),
        ({"t": "25:00"}, "t"),
        ({"c": "z"}, "c"),
        ({"f": str(tmp_path)}, "f"),
        ({"dir": str(file_path)}, "dir"),
    ]
    for patch, field in bad:
        with pytest.raises(ParameterError) as exc:
            validate_parameters(defs, {**values, **patch})
        assert field in exc.value.errors


def test_必填参数校验():
    defs = _defs(ParameterDef("name", "名称", "string", required=True))
    with pytest.raises(ParameterError) as exc:
        validate_parameters(defs, {"name": "  "})
    assert "name" in exc.value.errors
    assert validate_parameters(defs, {"name": "abc"})["name"] == "abc"


def test_条件显示与隐藏字段清理():
    values = validate_parameters(
        DAILY_PARAMETERS,
        {
            "date_mode": "today",
            "start_date": "2026-12-01",
            "end_date": "2026-12-31",
        },
    )
    assert values["start_date"] is None and values["end_date"] is None
    normalized, errors = validate_partial(
        DAILY_PARAMETERS,
        {"date_mode": "custom", "start_date": "2026-12-21", "end_date": "2026-12-01"},
    )
    assert "end_date" in errors
    assert normalized["date_mode"] == "custom"
    # 条件不满足时不校验隐藏字段
    _, hidden_errors = validate_partial(
        DAILY_PARAMETERS,
        {"date_mode": "all", "start_date": "bad-date", "end_date": "bad-date"},
    )
    assert hidden_errors == {}


def test_日常相对日期_按北京时间动态计算():
    base = datetime.date(2026, 1, 1)  # 跨年边界
    assert daily_start_end({"date_mode": "all"}, today=base) == (None, None)
    assert daily_start_end({"date_mode": "today"}, today=base) == (base, base)
    assert daily_start_end({"date_mode": "yesterday"}, today=base) == (
        datetime.date(2025, 12, 31),
        datetime.date(2025, 12, 31),
    )
    assert daily_start_end({"date_mode": "last7"}, today=base) == (
        datetime.date(2025, 12, 26),
        base,
    )
    # 每次调用都基于传入/当前日期，不缓存
    leap = datetime.date(2028, 3, 1)
    assert daily_start_end({"date_mode": "yesterday"}, today=leap) == (
        datetime.date(2028, 2, 29),
        datetime.date(2028, 2, 29),
    )


def test_自定义日期边界与错误():
    start = datetime.date(2026, 12, 17)
    end = datetime.date(2026, 12, 21)
    assert daily_start_end(
        {"date_mode": "custom", "start_date": start, "end_date": end}
    ) == (start, end)
    with pytest.raises(ParameterError):
        daily_start_end({"date_mode": "custom", "start_date": None, "end_date": end})
    with pytest.raises(ParameterError):
        daily_start_end({"date_mode": "custom", "start_date": end, "end_date": start})


def test_数量限制校验():
    with pytest.raises(ParameterError) as exc:
        validate_parameters(DAILY_PARAMETERS, {"limit": 0})
    assert "limit" in exc.value.errors
    assert validate_parameters(DAILY_PARAMETERS, {"limit": "3"})["limit"] == 3
    assert validate_parameters(DAILY_PARAMETERS, {"limit": ""})["limit"] is None
    assert validate_parameters(DAILY_PARAMETERS, {"limit": None})["limit"] is None


def test_优先级_本次运行大于任务保存大于系统大于默认(tmp_path):
    db = Database(tmp_path / "state.db")
    store = SettingsStore(db)
    store.save_task_params(
        "daily",
        {"limit": 3, "dry_run": True, "date_mode": "yesterday", "headless": False},
    )
    saved = store.get_task_params("daily")
    system = {"headless": True, "notify": False}
    merged = resolve_parameters(
        DAILY_PARAMETERS,
        run_values={"limit": 5, "dry_run": False},
        saved_values=saved,
        system_values=system,
    )
    assert merged["limit"] == 5  # 本次运行
    assert merged["dry_run"] is False  # 本次运行 False 覆盖保存 True
    assert merged["date_mode"] == "yesterday"  # 任务保存
    assert merged["headless"] is False  # 任务保存覆盖系统
    assert merged["notify"] is False  # 系统配置覆盖默认
    db.close()


def test_任务参数持久化与恢复默认(tmp_path):
    db = Database(tmp_path / "state.db")
    store = SettingsStore(db)
    assert store.get_task_params("daily") == {}
    store.save_task_params("daily", {"limit": 2, "date_mode": "today"})
    assert store.get_task_params("daily") == {"limit": 2, "date_mode": "today"}
    store.save_task_params("daily", {"limit": 4, "date_mode": "last7"})
    assert store.get_task_params("daily")["limit"] == 4
    store.reset_task_params("daily")
    assert store.get_task_params("daily") == {}
    db.close()


def test_解析任务参数_命令行未提供时读取保存配置(tmp_path):
    db_path = tmp_path / "state.db"
    db = Database(db_path)
    SettingsStore(db).save_task_params("monthly", {"limit": 2, "notify": False})
    db.close()
    cfg = SimpleNamespace(database_path=db_path, headless=True, notify_enabled=True)
    params = resolve_task_parameters("monthly", settings=cfg)
    assert params["limit"] == 2
    assert params["headless"] is True
    assert params["notify"] is False
    # 不存在的数据库只读返回空，不会创建文件
    missing = tmp_path / "missing.db"
    cfg.database_path = missing
    params = resolve_task_parameters("monthly", settings=cfg)
    assert params["limit"] is None
    assert not missing.exists()


def test_命令行参数生成与往返():
    parser = argparse.ArgumentParser()
    add_parameter_arguments(parser, DAILY_PARAMETERS)
    ns = parser.parse_args(
        [
            "--date-mode",
            "custom",
            "--start-date",
            "2026-12-17",
            "--end-date",
            "2026-12-21",
            "--limit",
            "5",
            "--headful",
            "--dry-run",
            "--no-notify",
        ]
    )
    explicit = parameters_from_namespace(DAILY_PARAMETERS, ns)
    params = resolve_parameters(DAILY_PARAMETERS, run_values=explicit)
    assert params["headless"] is False
    assert params["dry_run"] is True
    assert params["notify"] is False
    assert params["limit"] == 5
    argv = parameters_to_argv(DAILY_PARAMETERS, params)
    ns2 = parser.parse_args(argv)
    explicit2 = parameters_from_namespace(DAILY_PARAMETERS, ns2)
    assert explicit2 == explicit
    # 未提供 --headful 时保持 None，以继承保存配置
    ns3 = parser.parse_args([])
    assert parameters_from_namespace(DAILY_PARAMETERS, ns3) == {}


def test_脱敏参数快照():
    masked = masked_parameters(
        {
            "limit": 3,
            "date": datetime.date(2026, 12, 22),
            "api_key": "sk-secret",
            "feishu_webhook": "https://example.invalid/hook",
            "password": "p@ss",
            "nested": Path("a/b"),
            "empty_token": None,
        }
    )
    assert masked["limit"] == 3
    assert masked["date"] == "2026-12-22"
    assert masked["api_key"] == "***"
    assert masked["feishu_webhook"] == "***"
    assert masked["password"] == "***"
    assert masked["empty_token"] is None
    assert masked["nested"] == str(Path("a/b"))
    assert "sk-secret" not in str(masked)


def test_系统设置校验与持久化_不保存密钥(tmp_path):
    db = Database(tmp_path / "state.db")
    store = SettingsStore(db)
    store.set_settings(
        {
            "browser.headless": False,
            "notify.enabled": False,
            "logging.retention_days": 14,
            "ai.timeout_s": 5,
            "scheduler.missed_policy": "skip",
        }
    )
    assert store.get_settings()["browser.headless"] is False
    with pytest.raises(SettingsError):
        store.set_setting("logging.retention_days", 0)
    with pytest.raises(SettingsError):
        store.set_setting("ai.base_url", "ftp://bad")
    with pytest.raises(SettingsError):
        store.set_setting("unknown.key", 1)
    with pytest.raises(SettingsError):
        store.set_setting("scheduler.missed_policy", "always")
    # 批量保存时校验失败不产生部分写入
    with pytest.raises(SettingsError):
        store.set_settings({"browser.headless": True, "task.download_timeout_s": 1})
    assert store.get_settings()["browser.headless"] is False
    store.reset_settings()
    assert store.get_settings()["browser.headless"] is True
    db.close()


def test_系统设置从SQLite覆盖配置并支持恢复默认(tmp_path, monkeypatch):
    import shutil

    from app.core import config as config_module
    from app.core.config import Settings, get_settings

    get_settings.cache_clear()
    source = config_module.BUNDLED_ROOT / "config" / "settings.yaml"
    (tmp_path / "config").mkdir()
    shutil.copy(source, tmp_path / "config" / "settings.yaml")
    monkeypatch.setattr(config_module, "ROOT", tmp_path)
    get_settings.cache_clear()
    try:
        db = Database(tmp_path / ".cache" / "state.db")
        store = SettingsStore(db)
        store.set_settings(
            {
                "browser.headless": False,
                "notify.enabled": False,
                "gui.autostart": True,
                "logging.retention_days": 15,
                "task.download_timeout_s": 240,
                "paths.downloads": "custom_dl",
                "ai.enabled": True,
                "ai.base_url": "https://llm.example/v1",
                "ai.model": "test-model",
                "ai.timeout_s": 12,
                "scheduler.missed_policy": "skip",
            }
        )
        db.close()
        cfg = Settings()
        assert cfg.headless is False
        assert cfg.notify_enabled is False
        assert cfg.gui_autostart is True
        assert cfg.logging_retention_days == 15
        assert cfg.download_timeout_s == 240
        assert cfg.downloads_dir == tmp_path / "custom_dl"
        assert cfg.ai_enabled is True
        assert cfg.ai_base_url == "https://llm.example/v1"
        assert cfg.ai_model == "test-model"
        assert cfg.ai_timeout_s == 12
        assert cfg.scheduler_missed_policy == "skip"
        # SQLite 中不允许保存密钥类字段
        assert "sk-" not in "".join(store.get_settings().keys())

        db = Database(tmp_path / ".cache" / "state.db")
        SettingsStore(db).reset_settings()
        db.close()
        restored = Settings()
        assert restored.headless is True
        assert restored.notify_enabled is True
        assert restored.logging_retention_days == 30
        assert restored.download_timeout_s == 180
        assert restored.ai_enabled is False
        assert restored.scheduler_missed_policy == "catch_up_once"
    finally:
        get_settings.cache_clear()
