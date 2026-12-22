"""安装 Chromium 运行资源：复用 Playwright 自带 driver，供打包后的 EXE 初始化使用。"""

from __future__ import annotations

import subprocess
import sys

from app.core.exit_codes import EXIT_FAILURE, EXIT_OK


def run_install_browser(args=None) -> int:
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    try:
        node_path, cli_path = compute_driver_executable()
    except Exception as exc:
        sys.stderr.write(f"无法定位 Playwright 驱动: {exc}\n")
        return EXIT_FAILURE
    env = get_driver_env()
    env.setdefault("PYTHONUTF8", "1")
    sys.stdout.write("正在安装 Chromium（Playwright 浏览器运行资源）...\n")
    try:
        result = subprocess.run(
            [node_path, cli_path, "install", "chromium"],
            env=env,
            check=False,
        )
    except OSError as exc:
        sys.stderr.write(f"启动浏览器安装失败: {exc}\n")
        return EXIT_FAILURE
    if result.returncode != 0:
        sys.stderr.write(f"Chromium 安装失败，退出码 {result.returncode}\n")
        return result.returncode or EXIT_FAILURE
    sys.stdout.write("Chromium 安装完成。\n")
    return EXIT_OK


__all__ = ["run_install_browser"]
