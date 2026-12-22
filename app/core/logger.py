"""日志：控制台 + logs/YYYYMMDD.log，支持文本/JSON 与结构化上下文。"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from pathlib import Path

from app.core.config import get_settings

_configured = False
_CONTEXT: ContextVar[dict[str, object] | None] = ContextVar(
    "standard_rpa_log_context", default=None
)


def _current_context() -> dict[str, object]:
    return dict(_CONTEXT.get() or {})


_CTX_KEYS = ("run_id", "task_name", "record_id", "standard_no")
_EXTRA_KEYS = (
    "event",
    "stage",
    "status",
    "duration_ms",
    "retry_count",
    "error_type",
    "error_code",
)
_LOG_FILE_RE = re.compile(r"^\d{8}\.log$")


@contextmanager
def log_context(**fields):
    """在当前协程/线程上下文绑定结构化日志字段。"""
    current = _current_context()
    current.update(
        {key: value for key, value in fields.items() if value not in (None, "")}
    )
    token = _CONTEXT.set(current)
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def current_log_context() -> dict[str, object]:
    return _current_context()


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _CONTEXT.get() or {}
        for key in _CTX_KEYS:
            if not getattr(record, key, None):
                setattr(record, key, ctx.get(key, ""))
        return True


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = []
        for key in (*_CTX_KEYS, *_EXTRA_KEYS):
            value = getattr(record, key, "")
            if value not in ("", None):
                extras.append(f"{key}={value}")
        return f"{base} [{' '.join(extras)}]" if extras else base


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": self.formatTime(record, "%Y-%m-%d %H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in (*_CTX_KEYS, *_EXTRA_KEYS):
            value = getattr(record, key, None)
            if value not in ("", None):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    message: str = "",
    **fields,
) -> None:
    """输出带 event 及结构化字段的日志。"""
    logger.log(level, message or event, extra={"event": event, **fields})


def cleanup_old_logs(
    logs_dir: Path, retention_days: int, today: date | None = None
) -> int:
    """删除超过保留天数的 YYYYMMDD.log 日志文件，返回删除数量。"""
    if retention_days <= 0 or not logs_dir.is_dir():
        return 0
    today = today or date.today()
    cutoff = today - timedelta(days=retention_days)
    removed = 0
    for path in logs_dir.iterdir():
        if not path.is_file() or not _LOG_FILE_RE.match(path.name):
            continue
        try:
            log_date = datetime.strptime(path.stem, "%Y%m%d").date()
        except ValueError:
            continue
        if log_date < cutoff:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


class GuiConsoleFormatter(logging.Formatter):
    """GUI 子进程输出：HH:MM:SS [级别] 消息，不含 logger 名/上下文/堆栈。"""

    LEVEL_LABELS = {
        logging.DEBUG: "信息",
        logging.INFO: "信息",
        logging.WARNING: "警告",
        logging.ERROR: "错误",
        logging.CRITICAL: "错误",
    }

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        label = self.LEVEL_LABELS.get(record.levelno, "信息")
        if (
            record.levelno == logging.INFO
            and ("成功" in message or "完成" in message)
            and not any(word in message for word in ("失败", "异常", "取消", "未"))
        ):
            label = "成功"
        return f"{self.formatTime(record, '%H:%M:%S')} [{label}] {message}"


def _setup() -> None:
    global _configured
    if _configured:
        return

    try:
        cfg = get_settings()
    except Exception:
        # 配置缺失时降级为仅控制台日志，便于 doctor/配置错误路径输出诊断信息
        cfg = None

    base_fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    if cfg is not None and cfg.logging_format == "json":
        formatter: logging.Formatter = JsonFormatter()
    else:
        formatter = TextFormatter(base_fmt, "%Y-%m-%d %H:%M:%S")
    ctx_filter = _ContextFilter()

    console = logging.StreamHandler(sys.stdout)
    if os.getenv("STANDARD_RPA_GUI_CONSOLE") == "1":
        console.setFormatter(GuiConsoleFormatter())
    else:
        console.setFormatter(formatter)
    console.addFilter(ctx_filter)

    root = logging.getLogger("standard_rpa")
    root.setLevel(logging.INFO)
    root.addHandler(console)
    if cfg is not None:
        cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        cleanup_old_logs(cfg.logs_dir, cfg.logging_retention_days)
        log_file = cfg.logs_dir / f"{date.today():%Y%m%d}.log"
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler.addFilter(ctx_filter)
        root.addHandler(file_handler)
    root.propagate = False
    _configured = True


def get_logger(name: str = "standard_rpa") -> logging.Logger:
    _setup()
    # 统一挂在 standard_rpa 下面，避免第三方库日志混进来
    short = name.split(".")[-1] if name.startswith("app.") else name
    return logging.getLogger(f"standard_rpa.{short}")
