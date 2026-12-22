"""离线环境自检命令：不访问真实站点/飞书，不输出敏感配置的实际值。"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from filelock import FileLock, Timeout

from app.core.config import ROOT, Settings, get_settings
from app.core.database import DEFAULT_MIGRATIONS
from app.core.exit_codes import EXIT_CONFIG_ERROR, EXIT_FAILURE, EXIT_OK

_ENV_NAMES = (
    "RPA_USERNAME",
    "RPA_PASSWORD",
    "FEISHU_APP_ID",
    "FEISHU_APP_SECRET",
    "DASHSCOPE_API_KEY",
    "FEISHU_WEBHOOK",
)
_DEPENDENCIES = ("playwright", "httpx", "tenacity", "filelock", "yaml", "dotenv")
_MIN_FREE_MB = 200


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # OK / WARN / FAIL
    detail: str


def default_browsers_dir() -> Path | None:
    env = os.getenv("PLAYWRIGHT_BROWSERS_PATH")
    if env:
        return Path(env)
    if sys.platform == "win32":
        local = os.getenv("LOCALAPPDATA")
        return Path(local) / "ms-playwright" if local else None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def chromium_installed(browsers_dir: Path | None) -> bool:
    if browsers_dir is None or not browsers_dir.is_dir():
        return False
    return any(
        entry.is_dir() and entry.name.startswith("chromium")
        for entry in browsers_dir.iterdir()
    )


def _dir_writable(path: Path) -> bool:
    parent = path if path.exists() else path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return parent.exists() and os.access(parent, os.W_OK)


def check_environment(
    cfg: Settings,
    *,
    browsers_dir: Path | None = None,
    lock_file: Path | None = None,
    project_root: Path | None = None,
) -> list[CheckResult]:
    """执行离线自检，返回检查项与状态。"""
    results: list[CheckResult] = []

    def add(name: str, ok: bool, detail: str) -> None:
        results.append(CheckResult(name, "OK" if ok else "FAIL", detail))

    py = sys.version_info
    add("python", py >= (3, 12), f"{py.major}.{py.minor}.{py.micro}")
    missing_deps = [
        name for name in _DEPENDENCIES if importlib.util.find_spec(name) is None
    ]
    add(
        "dependencies",
        not missing_deps,
        "ok" if not missing_deps else f"缺少: {', '.join(missing_deps)}",
    )
    missing_env = [name for name in _ENV_NAMES if not os.getenv(name, "").strip()]
    add(
        "env",
        not missing_env,
        "ok" if not missing_env else f"缺少环境变量: {', '.join(missing_env)}",
    )

    browsers = browsers_dir if browsers_dir is not None else default_browsers_dir()
    chromium_ok = chromium_installed(browsers)
    add(
        "chromium",
        chromium_ok,
        "已安装"
        if chromium_ok
        else "未检测到 Chromium（执行 playwright install chromium 或检查 PLAYWRIGHT_BROWSERS_PATH）",
    )

    for name, path in (
        ("downloads", cfg.downloads_dir),
        ("logs", cfg.logs_dir),
        ("artifacts", cfg.artifacts_dir),
        ("database", cfg.database_path),
    ):
        writable = _dir_writable(path)
        add(f"dir_{name}", writable, f"{path}" if writable else f"不可写: {path}")

    if cfg.database_path.exists():
        try:
            conn = sqlite3.connect(str(cfg.database_path))
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            finally:
                conn.close()
            integrity_ok = bool(integrity) and str(integrity[0]).lower() == "ok"
            add(
                "sqlite",
                integrity_ok,
                f"完整性={'ok' if integrity_ok else '异常'} 版本={version}",
            )
            if version == len(DEFAULT_MIGRATIONS):
                add("sqlite_schema", True, f"版本={version}")
            elif version < len(DEFAULT_MIGRATIONS):
                results.append(
                    CheckResult(
                        "sqlite_schema",
                        "WARN",
                        f"版本={version}，下次访问将迁移到 {len(DEFAULT_MIGRATIONS)}",
                    )
                )
            else:
                add(
                    "sqlite_schema",
                    False,
                    f"数据库版本 {version} 高于程序支持 {len(DEFAULT_MIGRATIONS)}",
                )
        except sqlite3.Error as exc:
            add("sqlite", False, f"无法打开: {type(exc).__name__}")
    else:
        add("sqlite", True, "未初始化（首次运行自动创建）")

    try:
        free_mb = shutil.disk_usage(project_root or ROOT).free // (1024 * 1024)
        if free_mb < _MIN_FREE_MB:
            results.append(CheckResult("disk", "WARN", f"可用空间偏低: {free_mb} MB"))
        else:
            results.append(CheckResult("disk", "OK", f"可用 {free_mb} MB"))
    except OSError as exc:
        results.append(CheckResult("disk", "WARN", f"无法读取磁盘信息: {exc}"))

    lock_path = (
        lock_file if lock_file is not None else cfg.state_file.parent / "daily.lock"
    )
    try:
        lock = FileLock(str(lock_path))
        lock.acquire(timeout=0)
        lock.release()
        results.append(CheckResult("lock", "OK", "空闲"))
    except Timeout:
        results.append(CheckResult("lock", "WARN", "daily 任务正在运行（锁被占用）"))
    except OSError as exc:
        results.append(CheckResult("lock", "WARN", f"无法检查锁: {type(exc).__name__}"))
    return results


def _emit(results: list[CheckResult], as_json: bool) -> None:
    if as_json:
        sys.stdout.write(
            json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2)
            + "\n"
        )
        return
    for result in results:
        sys.stdout.write(f"[{result.status}] {result.name}: {result.detail}\n")


def run_doctor(args) -> int:
    """执行离线环境自检，存在 FAIL 时返回非 0。"""
    try:
        cfg = get_settings()
    except RuntimeError as exc:
        _emit(
            [CheckResult("config", "FAIL", str(exc))],
            bool(getattr(args, "json", False)),
        )
        return EXIT_CONFIG_ERROR
    results = check_environment(cfg)
    _emit(results, bool(getattr(args, "json", False)))
    return EXIT_FAILURE if any(r.status == "FAIL" for r in results) else EXIT_OK
