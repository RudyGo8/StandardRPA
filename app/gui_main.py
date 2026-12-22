"""GUI 入口：python -m app.gui_main；延迟导入 PySide6，不影响 CLI/核心模块。"""

from __future__ import annotations

import sys


def _hide_own_console() -> None:
    """Windows 双击启动 GUI 时隐藏仅属于本进程的控制台；从终端启动时保留。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        window = kernel32.GetConsoleWindow()
        if not window:
            return
        buffer = (ctypes.c_uint * 4)()
        count = kernel32.GetConsoleProcessList(buffer, 4)
        if count <= 1:
            user32.ShowWindow(window, 0)
    except Exception:
        pass


def run_gui(argv: list[str] | None = None) -> int:
    """启动 StandardRPA 桌面主窗口，返回 Qt 事件循环退出码。"""
    _hide_own_console()
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication.instance() or QApplication(
        argv if argv is not None else sys.argv
    )
    app.setApplicationName("StandardRPA")
    app.setOrganizationName("StandardRPA")
    app.setStyle("Fusion")

    from app.gui.styles import theme

    app.setFont(theme.app_font(10))
    app.setStyleSheet(theme.stylesheet())

    from app.core.config import get_settings
    from app.core.database import Database
    from app.gui.main_window import MainWindow

    try:
        cfg = get_settings()
    except Exception as exc:
        QMessageBox.critical(
            None,
            "配置错误",
            f"无法加载配置：{exc}\n\n请检查数据目录下的 .env 与 config/settings.yaml。",
        )
        return 3
    db = Database(cfg.database_path)
    try:
        window = MainWindow(cfg=cfg, db=db)
        window.show()
        return int(app.exec())
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(run_gui())
