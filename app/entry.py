"""打包入口：无参数启动 GUI，有参数走统一 CLI（StandardRPA.exe <task> ...）。"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args:
        from app.main import main as cli_main

        return cli_main(args)
    from app.gui_main import run_gui

    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
