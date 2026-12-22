"""配置延迟初始化与校验测试。"""

from __future__ import annotations

import pytest

from app.core import config as config_module
from app.core.config import Settings, get_settings
from app.main import main

_ENV_NAMES = (
    "RPA_USERNAME",
    "RPA_PASSWORD",
    "FEISHU_APP_ID",
    "FEISHU_APP_SECRET",
    "DASHSCOPE_API_KEY",
    "FEISHU_WEBHOOK",
)


def test_cli_help_不触发配置加载(monkeypatch, capsys):
    get_settings.cache_clear()

    def _fail(self):
        raise AssertionError("--help 不应实例化 Settings")

    monkeypatch.setattr(Settings, "__init__", _fail)
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "standard-rpa" in capsys.readouterr().out
    assert get_settings.cache_info().currsize == 0


def test_缺少环境变量时配置校验失败(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setattr(config_module, "load_dotenv", lambda *a, **k: False)
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="缺少环境变量"):
        Settings()


def test_get_settings_延迟加载并缓存():
    get_settings.cache_clear()
    first = get_settings()
    second = get_settings()
    assert first is second
    get_settings.cache_clear()
    assert get_settings() is not first


def test_settings_包含新增配置项():
    cfg = Settings()
    assert cfg.database_path.name == "state.db"
    assert cfg.ignore_https_errors is False
    assert cfg.cleanup_enabled is True
    assert cfg.cleanup_retention_days == 7
    assert cfg.cleanup_remote_temp_folders is False
    assert cfg.logging_format == "text"
    assert cfg.logging_retention_days == 30
    assert cfg.artifacts_enabled is True
    assert cfg.artifacts_save_html is False
    assert cfg.monthly_exports_dir.name == "monthly"
    assert cfg.monthly_cleanup_retention_days == 31
    assert cfg.monthly_excel_download_timeout_s == 120
    assert cfg.monthly_record_wait_timeout_s == 120
    assert cfg.monthly_download_timeout_s == 300
    assert cfg.table_demand_url.startswith("https://")
    assert cfg.table_library_url.startswith("https://")
