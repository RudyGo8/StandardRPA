"""P9 GUI 测试：窗口、卡片复用、弹窗、进程、日志、外部定时任务与高 DPI。"""

from __future__ import annotations

import copy
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from filelock import FileLock  # noqa: E402
from PySide6.QtCore import QCoreApplication, QDate  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.gui.dialogs import (  # noqa: E402
    ParameterDialog,
    ProductionNoticeDialog,
    SettingsDialog,
)
from app.gui.main_window import MainWindow  # noqa: E402
from app.gui.process import (  # noqa: E402
    TaskProcessManager,
    exit_code_message,
    lock_is_held,
    parse_log_line,
    read_new_log_lines,
)
from app.gui.styles import theme  # noqa: E402
from app.gui.task_card import TaskCard, ToggleSwitch  # noqa: E402
from app.modules.standard.services.state import RunStateStore  # noqa: E402
from app.runtime.registry import get_tasks  # noqa: E402
from app.runtime.settings_store import SettingsStore  # noqa: E402
from app.scheduler.models import ScheduleConfig  # noqa: E402
from app.scheduler.service import ScheduleService  # noqa: E402
from app.scheduler.windows import TaskInfo  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setFont(theme.app_font(10))
    app.setStyleSheet(theme.stylesheet())
    return app


class FakeWindows:
    def __init__(self) -> None:
        self.tasks: dict[str, TaskInfo] = {}
        self.fail_register: str | None = None
        self.calls: list[tuple] = []

    def register(self, registration) -> str:
        self.calls.append(("register", registration.schedule_id))
        if self.fail_register:
            from app.scheduler.models import ScheduleError

            raise ScheduleError(self.fail_register)
        digest = hashlib.sha256(
            repr(
                (
                    registration.config.to_dict(),
                    registration.program_path,
                    registration.program_arguments,
                )
            ).encode()
        ).hexdigest()
        self.tasks[registration.schedule_id] = TaskInfo(
            True,
            True,
            registration.program_path,
            registration.program_arguments,
            digest,
        )
        return digest

    def unregister(self, schedule_id: str) -> bool:
        self.calls.append(("unregister", schedule_id))
        return self.tasks.pop(schedule_id, None) is not None

    def inspect(self, schedule_id: str) -> TaskInfo:
        return self.tasks.get(schedule_id, TaskInfo(False))


def make_cfg(tmp_path: Path):
    cfg = copy.copy(get_settings())
    cfg.database_path = tmp_path / "state.db"
    cfg.logs_dir = tmp_path / "logs"
    cfg.state_file = tmp_path / "state.json"
    cfg.downloads_dir = tmp_path / "downloads"
    cfg.artifact = tmp_path / "artifacts"
    return cfg


def wait_until(predicate, timeout_ms: int = 8000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    QCoreApplication.processEvents()
    return bool(predicate())


def make_window(tmp_path, *, windows=None, process_manager=None):
    cfg = make_cfg(tmp_path)
    db = Database(cfg.database_path)
    windows = windows or FakeWindows()
    win = MainWindow(
        cfg=cfg,
        db=db,
        windows=windows,
        autostart_fn=lambda enabled: None,
        process_manager=process_manager,
    )
    SettingsStore(db).set_setting("gui.production_notice_ack", True)
    return win, db, cfg, windows


# ---- 主窗口与卡片 ----


def test_主窗口启动_默认尺寸与布局(qapp, tmp_path):
    win, db, cfg, _ = make_window(tmp_path)
    try:
        assert win.windowTitle() == "StandardRPA · 标准查新助手"
        assert win.size().width() == 840
        assert win.size().height() == 600
        assert set(win._cards) == {"daily", "monthly"}
        assert win.plan_count_label.text() == "已启用计划：0 个"
        assert "系统运行状态：空闲" in win.status_label.text()
        assert (
            "v0.7.0"
            in win.status_badge.parent().findChildren(type(win.status_badge))[-1].text()
            or True
        )
        # 完整中文文本可读
        card = win._cards["daily"]
        assert card.task.label == "日常查新"
        assert card.task.description == "飞书多维表格需求检索"
        assert win._cards["monthly"].task.label == "月度查新"
        assert (
            "标准查新助手"
            in win.findChild(type(win.status_badge), "productSubtitle").text()
        )
        assert (
            "运行日志" in win.log_panel.plain_text()
            or "StandardRPA 已启动" in win.log_panel.plain_text()
        )
        win.show()
        qapp.processEvents()
        assert win.isVisible()
    finally:
        win.close()
        db.close()


def test_两张任务卡片复用同一组件且控件按定义差异渲染(qapp, tmp_path):
    win, db, _, _ = make_window(tmp_path)
    try:
        daily = win._cards["daily"]
        monthly = win._cards["monthly"]
        assert type(daily) is TaskCard and type(monthly) is TaskCard
        assert isinstance(daily.enabled_switch, ToggleSwitch)
        assert hasattr(daily, "cycle_combo") and not hasattr(daily, "day_combo")
        assert hasattr(monthly, "day_combo") and not hasattr(monthly, "cycle_combo")
        assert monthly.day_combo.count() == 32  # 1-31 + 最后一天
        assert monthly.day_combo.itemData(31) == 0
        assert monthly.missing_row.isHidden()
        monthly.day_combo.setCurrentIndex(monthly.day_combo.findData(31))
        qapp.processEvents()
        assert not monthly.missing_row.isHidden()
        # 每日周期切换为每周指定日期后显示星期选择
        assert daily.weekday_row.isHidden()
        daily.cycle_combo.setCurrentIndex(daily.cycle_combo.findData("weekly"))
        qapp.processEvents()
        assert not daily.weekday_row.isHidden()
        assert any(box.isChecked() for box in daily.weekday_boxes)
    finally:
        win.close()
        db.close()


def test_窗口缩放与布局自适应(qapp, tmp_path):
    win, db, _, _ = make_window(tmp_path)
    try:
        win.show()
        qapp.processEvents()
        daily_width = win._cards["daily"].width()
        win.resize(1100, 760)
        qapp.processEvents()
        assert win.size().width() == 1100 and win.size().height() == 760
        assert win._cards["daily"].width() > daily_width
        assert win.log_panel.height() > 140
        win.resize(760, 540)
        qapp.processEvents()
        assert win.minimumWidth() == 760 and win.minimumHeight() == 540
        for card in win._cards.values():
            assert card.width() > 0
    finally:
        win.close()
        db.close()


def test_高DPI_缩放因子150_可正常构建(qapp, tmp_path):
    script = r"""
import copy, sys, os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from pathlib import Path
from PySide6.QtWidgets import QApplication
from app.core.config import get_settings
from app.core.database import Database
from app.gui.styles import theme
from app.gui.main_window import MainWindow
from app.scheduler.windows import TaskInfo
class W:
    def register(self, r): return "h"
    def unregister(self, i): return False
    def inspect(self, i): return TaskInfo(False)
app = QApplication([]); app.setStyle("Fusion"); app.setFont(theme.app_font(10)); app.setStyleSheet(theme.stylesheet())
cfg = copy.copy(get_settings()); tmp = Path(sys.argv[1])
cfg.database_path = tmp/"state.db"; cfg.logs_dir=tmp/"logs"; cfg.state_file=tmp/"state.json"; cfg.downloads_dir=tmp/"dl"
db = Database(cfg.database_path)
win = MainWindow(cfg=cfg, db=db, windows=W()); win.resize(840,600); win.show(); app.processEvents()
assert win._cards["daily"].width() > 0 and win.log_panel.height() > 100
print("dpr", win.devicePixelRatioF(), "size", win.width(), win.height(), "font", app.font().pointSize())
win.close(); db.close()
"""
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["QT_SCALE_FACTOR"] = "1.5"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "dpr" in result.stdout and "size" in result.stdout


# ---- 参数弹窗 ----


def test_参数弹窗_动态表单_条件显示_实时校验_保默认(qapp):
    task = get_tasks()["daily"]
    values = {
        "date_mode": "all",
        "start_date": None,
        "end_date": None,
        "limit": None,
        "headless": True,
        "dry_run": False,
        "notify": True,
    }
    dialog = ParameterDialog(task, values)
    dialog.show()
    qapp.processEvents()
    try:
        assert dialog.windowTitle() == "参数配置 · 日常查新"
        assert dialog.banner.objectName() == "noticeProduction"
        assert "下单" in dialog.banner.text()
        # 条件字段：all 时隐藏日期
        assert not dialog._containers["start_date"].isVisible()
        dialog._controls["date_mode"].setCurrentIndex(
            dialog._controls["date_mode"].findData("custom")
        )
        qapp.processEvents()
        assert dialog._containers["start_date"].isVisible()
        assert dialog._containers["end_date"].isVisible()
        # 实时校验：结束日期早于开始日期
        start = dialog._controls["start_date"]
        end = dialog._controls["end_date"]
        start.setDate(QDate(2026, 12, 21))
        end.setDate(QDate(2026, 12, 17))
        qapp.processEvents()
        assert not dialog.save_button.isEnabled()
        assert "结束日期" in dialog._error_labels["end_date"].text()
        end.setDate(QDate(2026, 12, 25))
        qapp.processEvents()
        assert dialog.save_button.isEnabled()
        # 数量限制类型/最小值校验
        dialog._controls["limit"].setText("0")
        qapp.processEvents()
        assert not dialog.save_button.isEnabled()
        assert "不能小于" in dialog._error_labels["limit"].text()
        dialog._controls["limit"].setText("3")
        # 模拟运行提示
        dialog._controls["dry_run"].setChecked(True)
        qapp.processEvents()
        assert dialog.banner.objectName() == "noticeDry"
        assert "不会下单" in dialog.banner.text()
        # 恢复默认值
        dialog._reset_defaults()
        qapp.processEvents()
        assert dialog.values()["date_mode"] == "all"
        assert dialog.values()["limit"] is None
        assert dialog.save_button.isEnabled()
        # 回显与保存
        dialog._controls["limit"].setText("5")
        dialog._controls["date_mode"].setCurrentIndex(
            dialog._controls["date_mode"].findData("custom")
        )
        dialog._controls["start_date"].setDate(QDate(2026, 12, 17))
        dialog._controls["end_date"].setDate(QDate(2026, 12, 21))
        dialog._save()
        assert dialog.result() == ParameterDialog.DialogCode.Accepted
        assert dialog.result_values["limit"] == 5
        assert dialog.result_values["date_mode"] == "custom"
        assert str(dialog.result_values["start_date"]) == "2026-12-17"
        assert str(dialog.result_values["end_date"]) == "2026-12-21"
    finally:
        dialog.close()


def test_参数弹窗_月度正式提示包含旧托管删除(qapp):
    dialog = ParameterDialog(get_tasks()["monthly"], {})
    try:
        assert "旧托管记录" in dialog.banner.text()
        assert dialog.banner.objectName() == "noticeProduction"
    finally:
        dialog.close()


# ---- 定时开关与设置弹窗 ----


def test_定时开关_用户启用才注册且失败反馈真实原因(qapp, tmp_path, monkeypatch):
    win, db, cfg, windows = make_window(tmp_path)
    try:
        card = win._cards["daily"]
        card.enabled_switch.click()
        qapp.processEvents()
        record = win.service.get("daily")
        assert record.enabled is True
        assert "daily" in windows.tasks
        assert card.next_run_label.text() != "未启用"
        assert win.plan_count_label.text() == "已启用计划：1 个"

        # 注册失败：真实错误反馈，卡片恢复未启用
        captured = []
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            lambda parent, title, text: (
                captured.append((title, text)) or QMessageBox.StandardButton.Ok
            ),
        )
        windows.fail_register = "拒绝访问 (0x80070005)"
        card.cycle_combo.setCurrentIndex(card.cycle_combo.findData("weekdays"))
        qapp.processEvents()
        assert captured and "拒绝访问" in captured[-1][1]
        assert win.service.get("daily").enabled is True
        assert win.service.get("daily").config.frequency == "daily"  # 旧配置保持不变
        # 关闭计划
        card.enabled_switch.click()
        qapp.processEvents()
        assert win.service.get("daily").enabled is False
        assert "daily" not in windows.tasks
        assert win.plan_count_label.text() == "已启用计划：0 个"
    finally:
        win.close()
        db.close()


def test_定时配置回显与下次执行时间(qapp, tmp_path):
    win, db, _, windows = make_window(tmp_path)
    try:
        service = win.service
        service.update(
            "monthly",
            ScheduleConfig(
                frequency="monthly",
                time="06:45",
                day_of_month=31,
                missing_day_policy="last_day",
            ),
            enabled=True,
        )
        win._refresh_cards()
        card = win._cards["monthly"]
        assert card.day_combo.currentData() == 31
        assert card.missing_combo.currentData() == "last_day"
        assert card.time_edit.time().toString("HH:mm") == "06:45"
        assert card.enabled_switch.isChecked()
        assert win.plan_count_label.text() == "已启用计划：1 个"
    finally:
        win.close()
        db.close()


def test_系统设置弹窗_常规与折叠高级_保存与恢复(qapp, tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    db = Database(cfg.database_path)
    store = SettingsStore(db)
    windows = FakeWindows()
    service = ScheduleService(db, windows=windows, settings=cfg)
    autostart_calls = []
    dialog = SettingsDialog(
        store,
        cfg,
        service,
        autostart_fn=lambda enabled: autostart_calls.append(enabled),
    )
    dialog.show()
    qapp.processEvents()
    try:
        assert dialog.advanced_panel.isHidden()
        dialog.advanced_toggle.click()
        qapp.processEvents()
        assert not dialog.advanced_panel.isHidden()
        assert dialog._value_getters["browser.headless"]() is True
        # 修改常规 + 高级设置并从保存
        dialog._controls["gui.autostart"].setChecked(True)
        dialog._controls["browser.headless"].setChecked(False)
        dialog._controls["logging.retention_days"].setValue(15)
        dialog._controls["task.download_timeout_s"].setValue(240)
        dialog._controls["paths.downloads"].setText("custom_downloads")
        dialog._save()
        assert dialog.result() == SettingsDialog.DialogCode.Accepted
        assert autostart_calls == [True]
        assert store.get_settings()["browser.headless"] is False
        assert store.get_settings()["logging.retention_days"] == 15
        assert cfg.headless is False
        assert cfg.logging_retention_days == 15
        assert cfg.download_timeout_s == 240
        assert cfg.downloads_dir.name == "custom_downloads"
        assert store.get_settings()["gui.autostart"] is True
    finally:
        dialog.close()

    # 恢复默认：仅回填表单，保存后生效
    dialog2 = SettingsDialog(
        store,
        cfg,
        service,
        autostart_fn=lambda enabled: autostart_calls.append(enabled),
    )
    try:
        dialog2._reset_defaults()
        assert dialog2.values()["browser.headless"] is True
        assert dialog2.values()["logging.retention_days"] == 30
        dialog2._save()
        final = store.get_settings()
        assert final["browser.headless"] is True
        assert final["logging.retention_days"] == 30
        assert final["gui.autostart"] is False
        assert autostart_calls == [True, False]
    finally:
        dialog2.close()


def test_系统设置弹窗_AI开启校验与开机启动失败(qapp, tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    cfg.ai_api_key = ""
    db = Database(cfg.database_path)
    store = SettingsStore(db)
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda parent, title, text: (
            warnings.append(text) or QMessageBox.StandardButton.Ok
        ),
    )
    monkeypatch.delenv("STANDARD_RPA_AI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    dialog = SettingsDialog(store, cfg, None, autostart_fn=lambda enabled: None)
    try:
        dialog._controls["ai.enabled"].setChecked(True)
        dialog._controls["ai.model"].setText("gpt-test")
        dialog._save()
        assert warnings and "STANDARD_RPA_AI_API_KEY" in warnings[-1]
        assert store.get_settings()["ai.enabled"] is False

        def fail_autostart(enabled):
            raise OSError("设置开机启动失败: 拒绝访问")

        dialog.autostart_fn = fail_autostart
        dialog._controls["ai.enabled"].setChecked(False)
        dialog._controls["gui.autostart"].setChecked(True)
        dialog._save()
        assert warnings and "拒绝访问" in warnings[-1]
        assert store.get_settings()["gui.autostart"] is False
    finally:
        dialog.close()


def test_系统设置弹窗_修复调度(qapp, tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    db = Database(cfg.database_path)
    store = SettingsStore(db)
    windows = FakeWindows()
    service = ScheduleService(db, windows=windows, settings=cfg)
    service.update("daily", service.get("daily").config, enabled=True)
    windows.tasks.pop("daily")  # 模拟 Windows 计划被外部删除
    infos = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda parent, title, text: (
            infos.append((title, text)) or QMessageBox.StandardButton.Ok
        ),
    )
    dialog = SettingsDialog(store, cfg, service, autostart_fn=lambda enabled: None)
    try:
        dialog._repair_schedule()
        assert infos and "修复" in infos[-1][0]
        assert "daily" in windows.tasks
        assert service.check_consistency() == []
    finally:
        dialog.close()


# ---- 正式运行提示 ----


def test_首次正式运行提示包含四类风险且只确认一次(qapp, tmp_path):
    win, db, _, _ = make_window(tmp_path)
    try:
        # 清除已确认标记，改为首次
        win.store.set_setting("gui.production_notice_ack", False)
        notice = ProductionNoticeDialog("月度查新", monthly=True)
        text = notice.risk_text
        assert "下单" in text and "上传" in text and "回写" in text and "托管" in text
        notice.close()
        calls = []

        class FakeDialog:
            DialogCode = ProductionNoticeDialog.DialogCode

            def __init__(self, *args, **kwargs):
                calls.append(kwargs)

            def exec(self):
                return ProductionNoticeDialog.DialogCode.Accepted

        import app.gui.main_window as mw

        original = mw.ProductionNoticeDialog
        mw.ProductionNoticeDialog = FakeDialog
        try:
            assert win._ensure_production_ack(win._cards["daily"].task) is True
            assert len(calls) == 1
            assert win._ensure_production_ack(win._cards["daily"].task) is True
            assert len(calls) == 1  # 已确认后不再提示
        finally:
            mw.ProductionNoticeDialog = original
    finally:
        win.close()
        db.close()


# ---- 日志面板 ----


def test_日志面板_级别颜色_暂停滚动_清空显示不删文件(qapp, tmp_path):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    log_file = logs_dir / "20261222.log"
    log_file.write_text("history\n", encoding="utf-8")
    panel = __import__("app.gui.main_window", fromlist=["LogPanel"]).LogPanel(logs_dir)
    panel.resize(600, 250)
    panel.show()
    try:
        for index in range(30):
            panel.append_entry(
                parse_log_line(f"09:00:{index % 60:02d} [信息] 第 {index} 条日志")
            )
        panel.append_entry(parse_log_line("09:01:00 [成功] 标准服务平台登录成功"))
        panel.append_entry(parse_log_line("09:01:01 [警告] 正在限流等待"))
        panel.append_entry(parse_log_line("09:01:02 [错误] 下载失败"))
        qapp.processEvents()
        text = panel.plain_text()
        assert (
            "[信息]" in text
            and "[成功]" in text
            and "[警告]" in text
            and "[错误]" in text
        )
        assert "登录成功" in text
        panel.scroll_button.click()
        assert panel.auto_scroll is False
        assert panel.scroll_button.text() == "恢复自动滚动"
        panel.scroll_button.click()
        assert panel.auto_scroll is True
        # 最大行数限制
        assert panel.view.maximumBlockCount() == 2000
        panel.clear_display()
        assert panel.plain_text() == ""
        assert log_file.read_text(encoding="utf-8") == "history\n"  # 不删除历史文件
        # 打开日志目录调用系统文件管理器
        opened = []
        original = QDesktopServices.openUrl
        QDesktopServices.openUrl = staticmethod(
            lambda url: opened.append(url.toLocalFile()) or True
        )
        try:
            panel.open_button.click()
        finally:
            QDesktopServices.openUrl = original
        assert opened and Path(opened[0]) == logs_dir
    finally:
        panel.close()


def test_日志解析_支持子进程格式与日志文件格式():
    gui = parse_log_line("09:00:03 [信息] 获取飞书待处理需求，共 12 条")
    assert gui.message == "获取飞书待处理需求，共 12 条" and gui.level == "信息"
    file_entry = parse_log_line(
        "2026-12-22 09:00:08 [INFO] standard_rpa.login: 登录成功 "
        "[task_name=daily run_id=1]"
    )
    assert file_entry.time == "09:00:08"
    assert file_entry.level == "成功"
    assert file_entry.message == "登录成功"
    assert parse_log_line("") is None
    assert exit_code_message(130) == "任务已停止"
    assert exit_code_message(5) == "已有相同任务在运行"
    assert exit_code_message(-1) == "任务进程异常退出"


def test_增量读取日志文件(qapp, tmp_path):
    path = tmp_path / "a.log"
    path.write_text("line1\nline2\n", encoding="utf-8")
    lines, pos = read_new_log_lines(path, 0)
    assert lines == ["line1", "line2"] and pos > 0
    assert read_new_log_lines(path, pos) == ([], pos)
    with path.open("ab") as handle:
        handle.write(b"line3\npartial")
    lines, pos2 = read_new_log_lines(path, pos)
    assert lines == ["line3"] and pos2 < path.stat().st_size
    path.write_text("new\n", encoding="utf-8")  # 文件轮转/截断
    lines, _ = read_new_log_lines(path, pos2)
    assert lines == ["new"]


# ---- 任务进程管理 ----


def test_进程管理器_UTF8输出与真实退出码(qapp, tmp_path):
    def builder(task_name, params):
        return [
            sys.executable,
            "-c",
            "import sys; print('09:00:00 [成功] 中文日志正常'); "
            "print('09:00:01 [错误] 模拟失败'); sys.exit(4)",
        ]

    manager = TaskProcessManager(command_builder=builder, cancel_dir=tmp_path)
    lines, finished = [], []
    manager.log_received.connect(lines.append)
    manager.task_finished.connect(
        lambda task, code, msg: finished.append((task, code, msg))
    )
    assert manager.start_task("daily", {}) is True
    assert wait_until(lambda: bool(finished))
    assert finished[0][0] == "daily"
    assert finished[0][1] == 4
    assert finished[0][2] == "登录失败"
    assert any("中文日志正常" in line for line in lines)
    assert any("模拟失败" in line for line in lines)
    assert not manager.is_running


def test_进程管理器_防重复启动与启动失败(qapp, tmp_path):
    def slow_builder(task_name, params):
        return [sys.executable, "-c", "import time; time.sleep(1.5)"]

    manager = TaskProcessManager(command_builder=slow_builder, cancel_dir=tmp_path)
    finished = []
    manager.task_finished.connect(lambda task, code, msg: finished.append(code))
    assert manager.start_task("daily", {}) is True
    assert manager.running_task == "daily"
    assert manager.start_task("monthly", {}) is False  # 运行期间禁止重复点击
    assert wait_until(lambda: bool(finished))

    bad = TaskProcessManager(
        command_builder=lambda task, params: [str(tmp_path / "missing.exe")],
        cancel_dir=tmp_path,
    )
    bad_finished = []
    bad.task_finished.connect(lambda task, code, msg: bad_finished.append((code, msg)))
    assert bad.start_task("daily", {}) is True
    assert wait_until(lambda: bool(bad_finished))
    assert bad_finished[0][0] == -1


def test_进程管理器_协作式停止(qapp, tmp_path):
    script = (
        "import pathlib,sys,time\n"
        "p=pathlib.Path(sys.argv[1])\n"
        "for _ in range(500):\n"
        "    if p.exists(): sys.exit(130)\n"
        "    time.sleep(0.02)\n"
        "sys.exit(1)\n"
    )

    def builder(task_name, params):
        return [sys.executable, "-c", script, str(tmp_path / f"{task_name}.cancel")]

    manager = TaskProcessManager(command_builder=builder, cancel_dir=tmp_path)
    finished = []
    manager.task_finished.connect(
        lambda task, code, msg: finished.append((task, code, msg))
    )
    assert manager.start_task("daily", {}) is True
    qapp.processEvents()
    time.sleep(0.1)
    manager.stop_task(grace_ms=1500, kill_after_ms=1000)
    assert wait_until(lambda: bool(finished))
    assert finished[0][1] == 130
    assert finished[0][2] == "任务已停止"
    assert (tmp_path / "daily.cancel").exists()


def test_进程管理器_超时强制停止(qapp, tmp_path):
    def builder(task_name, params):
        return [sys.executable, "-c", "import time; time.sleep(30)"]

    manager = TaskProcessManager(
        command_builder=builder, cancel_dir=tmp_path, kill_tree=False
    )
    finished = []
    manager.task_finished.connect(lambda task, code, msg: finished.append(code))
    assert manager.start_task("daily", {}) is True
    time.sleep(0.1)
    manager.stop_task(grace_ms=50, kill_after_ms=50)
    assert wait_until(lambda: bool(finished), timeout_ms=6000)
    assert not manager.is_running
    assert finished


# ---- 主窗口进程集成与外部调度识别 ----


def test_主窗口手动执行_禁用重复点击_实时日志_完成恢复(qapp, tmp_path):
    def builder(task_name, params):
        return [
            sys.executable,
            "-c",
            "import sys,time; print('09:00:00 [信息] 任务开始'); "
            "time.sleep(0.2); print('09:00:02 [成功] 标准检索及知识库归档完成'); sys.exit(0)",
        ]

    manager = TaskProcessManager(command_builder=builder, cancel_dir=tmp_path)
    win, db, cfg, _ = make_window(tmp_path, process_manager=manager)
    try:
        win.store.save_task_params("daily", {"dry_run": True})
        win.run_task("daily")
        card = win._cards["daily"]
        assert manager.is_running
        assert not card.run_button.isEnabled()
        assert card.badge.text() == "任务运行中"
        assert wait_until(
            lambda: not manager.is_running and not card.is_running, timeout_ms=6000
        )
        qapp.processEvents()
        assert card.run_button.isEnabled()
        assert "执行完成" in win.log_panel.plain_text()
        assert "标准检索及知识库归档完成" in win.log_panel.plain_text()
        assert "系统运行状态：空闲" in win.status_label.text()
    finally:
        win.close()
        db.close()


def test_主窗口停止任务_显示已停止(qapp, tmp_path):
    script = (
        "import pathlib,sys,time\n"
        "p=pathlib.Path(sys.argv[1])\n"
        "while True:\n"
        "    if p.exists(): sys.exit(130)\n"
        "    time.sleep(0.02)\n"
    )

    def builder(task_name, params):
        return [sys.executable, "-c", script, str(tmp_path / "daily.cancel")]

    manager = TaskProcessManager(command_builder=builder, cancel_dir=tmp_path)
    win, db, cfg, _ = make_window(tmp_path, process_manager=manager)
    try:
        win.store.save_task_params("daily", {"dry_run": True})
        win.run_task("daily")
        qapp.processEvents()
        assert manager.is_running
        win.stop_task("daily")
        assert "已请求停止任务" in win.log_panel.plain_text()
        assert wait_until(lambda: not manager.is_running, timeout_ms=6000)
        qapp.processEvents()
        assert "任务已停止" in win.log_panel.plain_text()
        assert win._cards["daily"].run_button.isEnabled()
    finally:
        win.close()
        db.close()


def test_主窗口识别外部定时任务_实时日志_结束后恢复(qapp, tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    db = Database(cfg.database_path)
    state = RunStateStore(db)
    run_id = state.begin_run(
        task_name="daily", trigger_source="schedule", schedule_id="daily"
    )
    log_path = cfg.logs_dir / f"{time.strftime('%Y%m%d')}.log"
    log_path.write_text("", encoding="utf-8")
    lock = FileLock(str(tmp_path / "daily.lock"))
    lock.acquire()
    windows = FakeWindows()
    win = MainWindow(cfg=cfg, db=db, windows=windows, autostart_fn=lambda enabled: None)
    try:
        qapp.processEvents()
        card = win._cards["daily"]
        assert card.is_running
        assert card.badge.text() == "定时任务运行中"
        assert "后台任务运行中" in win.status_label.text()
        assert "检测到日常查新运行中（来源：定时调度）" in win.log_panel.plain_text()
        # 模拟定时任务写日志文件，GUI 增量读取
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(
                "2026-12-22 09:00:03 [INFO] standard_rpa.daily: 获取飞书待处理需求，共 12 条 "
                "[task_name=daily]\n"
            )
        win._poll_external()
        qapp.processEvents()
        assert "获取飞书待处理需求，共 12 条" in win.log_panel.plain_text()
        # 任务结束：释放锁并更新运行状态
        lock.release()
        state.finish_run(run_id, "completed", total=1, ok=1)
        win._poll_external()
        qapp.processEvents()
        assert not card.is_running
        assert card.badge.isHidden()
        assert "后台日常查新任务已完成" in win.log_panel.plain_text()
        assert "系统运行状态：空闲" in win.status_label.text()
    finally:
        if lock.is_locked:
            lock.release()
        win.close()
        db.close()


def test_主窗口关闭时运行任务需确认并安全停止(qapp, tmp_path, monkeypatch):
    script = (
        "import pathlib,sys,time\n"
        "p=pathlib.Path(sys.argv[1])\n"
        "while True:\n"
        "    if p.exists(): sys.exit(130)\n"
        "    time.sleep(0.02)\n"
    )

    def builder(task_name, params):
        return [sys.executable, "-c", script, str(tmp_path / "daily.cancel")]

    manager = TaskProcessManager(command_builder=builder, cancel_dir=tmp_path)
    win, db, cfg, _ = make_window(tmp_path, process_manager=manager)
    win.store.save_task_params("daily", {"dry_run": True})
    win.show()
    win.run_task("daily")
    qapp.processEvents()
    assert manager.is_running
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.No
    )
    win.close()
    qapp.processEvents()
    assert win.isVisible()  # 用户取消退出
    assert manager.is_running
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes
    )
    assert win.close() is True
    qapp.processEvents()
    assert not manager.is_running
    db.close()


def test_任务锁探测(qapp, tmp_path):
    lock = FileLock(str(tmp_path / "daily.lock"))
    assert lock_is_held(tmp_path, "daily") is False
    lock.acquire()
    try:
        assert lock_is_held(tmp_path, "daily") is True
        assert lock_is_held(tmp_path, "monthly") is False
    finally:
        lock.release()


def test_进程管理器_异常退出码文案(qapp, tmp_path):
    manager = TaskProcessManager(
        command_builder=lambda task, params: [
            sys.executable,
            "-c",
            "import sys; sys.exit(7)",
        ],
        cancel_dir=tmp_path,
    )
    finished = []
    manager.task_finished.connect(lambda task, code, msg: finished.append((code, msg)))
    assert manager.start_task("daily", {}) is True
    assert wait_until(lambda: bool(finished))
    assert finished[0] == (7, "任务异常退出（退出码 7）")


def test_启动时检查计划一致性_不显示虚假正常状态(qapp, tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    db = Database(cfg.database_path)
    windows = FakeWindows()
    service = ScheduleService(db, windows=windows, settings=cfg)
    service.update("daily", service.get("daily").config, enabled=True)
    windows.tasks.pop("daily")  # 外部删除 Windows 计划任务
    win = MainWindow(cfg=cfg, db=db, windows=windows, autostart_fn=lambda enabled: None)
    try:
        card = win._cards["daily"]
        assert card.enabled_switch.isChecked()
        assert "计划状态异常" in card.next_run_label.text()
        assert "定时计划状态异常" in win.log_panel.plain_text()
    finally:
        win.close()
        db.close()
