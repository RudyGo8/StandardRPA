"""命令行入口：python -m app.main daily [--headful] [--dry-run]"""

from __future__ import annotations

import argparse
import sys

from app.core.logger import get_logger


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="standard-rpa", description="标准查新自动化")
    sub = parser.add_subparsers(dest="command", required=True)

    p_daily = sub.add_parser(
        "daily", help="日常查新：拉取需求 → 检索 → 下单 → 下载 → 回写"
    )
    p_daily.add_argument("--headful", action="store_true", help="有头模式，便于调试")
    p_daily.add_argument(
        "--dry-run", action="store_true", help="只检索不下单，不写飞书"
    )

    sub.add_parser("monthly", help="月度查新（未实现）")
    sub.add_parser("search", help="外部标准需求检索（未实现）")

    args = parser.parse_args(argv)
    log = get_logger(__name__)

    if args.command == "daily":
        from app.modules.standard.workflows.daily import run_daily

        return run_daily(dry_run=args.dry_run, headless=not args.headful)

    log.error("子命令 %s 尚未迁移，当前只实现了 daily", args.command)
    return 2


if __name__ == "__main__":
    sys.exit(main())
