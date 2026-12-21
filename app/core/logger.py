"""日志：同时写控制台和 logs/YYYYMMDD.log，统一 UTF-8。"""

from __future__ import annotations

import logging
import sys
from datetime import date

from app.core.config import get_settings

_configured = False


def _setup() -> None:
    global _configured
    if _configured:
        return

    get_settings().logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = get_settings().logs_dir / f"{date.today():%Y%m%d}.log"

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(fmt)

    root = logging.getLogger("standard_rpa")
    root.setLevel(logging.INFO)
    root.addHandler(console)
    root.addHandler(file_handler)
    root.propagate = False
    _configured = True


def get_logger(name: str = "standard_rpa") -> logging.Logger:
    _setup()
    # 统一挂在 standard_rpa 下面，避免第三方库日志混进来
    short = name.split(".")[-1] if name.startswith("app.") else name
    return logging.getLogger(f"standard_rpa.{short}")
