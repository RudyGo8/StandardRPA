"""主窗口：单窗口、两张任务卡片、统一日志面板与底部运行状态。"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.core.config import Settings
from app.core.database import Database
from app.gui.autostart import set_autostart
from app.gui.dialogs import ParameterDialog, ProductionNoticeDialog, SettingsDialog
from app.gui.process import (
    LogEntry,
    TaskProcessManager,
    lock_is_held,
    parse_log_line,
    read_new_log_lines,
)
from app.gui.styles import theme
from app.gui.task_card import TaskCard
from app.runtime.parameters import ParameterError
from app.runtime.registry import get_tasks
from app.runtime.settings_store import SettingsStore, resolve_task_parameters
from app.scheduler.models import ScheduleConfig, ScheduleError
from app.scheduler.service import ScheduleService


class LogPanel(QFrame):
    """统一运行日志面板：实时输出、语义颜色、暂停滚动、清空显示与打开日志目录。"""

    MAX_BLOCKS = 2000

    def __init__(self, logs_dir: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.logs_dir = logs_dir
        self.auto_scroll = True
        self.setObjectName("logPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QHBoxLayout()
        header.setContentsMargins(14, 8, 10, 6)
        header.setSpacing(4)
        title = QLabel("运行日志")
        title.setObjectName("sectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.scroll_button = QPushButton("暂停自动滚动")
        self.scroll_button.setObjectName("ghostButton")
        self.scroll_button.setCheckable(True)
        self.scroll_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scroll_button.toggled.connect(self._toggle_scroll)
        header.addWidget(self.scroll_button)
        self.clear_button = QPushButton("清空显示")
        self.clear_button.setObjectName("ghostButton")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self.clear_display)
        header.addWidget(self.clear_button)
        self.open_button = QPushButton("打开日志目录")
        self.open_button.setObjectName("ghostButton")
        self.open_button.setIcon(theme.icon("folder.svg"))
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_button.clicked.connect(self._open_logs_dir)
        header.addWidget(self.open_button)
        layout.addLayout(header)

        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)

        self.view = QPlainTextEdit()
        self.view.setObjectName("logView")
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(self.MAX_BLOCKS)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(theme.log_font(10))
        self.view.setPlaceholderText("任务输出将在这里实时显示。")
        layout.addWidget(self.view, 1)

    def _toggle_scroll(self, paused: bool) -> None:
        self.auto_scroll = not paused
        self.scroll_button.setText("恢复自动滚动" if paused else "暂停自动滚动")
        if self.auto_scroll:
            self._scroll_to_bottom()

    def _scroll_to_bottom(self) -> None:
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def append_entry(self, entry: LogEntry) -> None:
        stamp = entry.time or datetime.datetime.now().strftime("%H:%M:%S")
        text = f"{stamp} [{entry.level}] {entry.message}"
        cursor = self.view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if self.view.document().blockCount() > 1 or self.view.toPlainText():
            cursor.insertText("\n")
        fmt = QTextCharFormat()
        fmt.setForeground(
            QColor(theme.LOG_LEVEL_COLORS.get(entry.level, theme.COLORS["text"]))
        )
        cursor.insertText(text, fmt)
        if self.auto_scroll:
            self._scroll_to_bottom()

    def clear_display(self) -> None:
        """仅清空界面显示，不删除任何历史日志文件。"""
        self.view.clear()

    def _open_logs_dir(self) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.logs_dir)))

    def plain_text(self) -> str:
        return self.view.toPlainText()


class MainWindow(QMainWindow):
    """StandardRPA 标准查新助手主窗口。"""

    MONITOR_INTERVAL_MS = 2000

    def __init__(
        self,
        *,
        cfg: Settings | Any,
        db: Database,
        windows: Any | None = None,
        autostart_fn=set_autostart,
        process_manager: TaskProcessManager | None = None,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.db = db
        self.store = SettingsStore(db)
        self.service = ScheduleService(db, windows=windows, settings=cfg)
        self._autostart_fn = autostart_fn
        self._process = process_manager or TaskProcessManager(
            self, cancel_dir=cfg.state_file.parent
        )
        self._process.task_started.connect(self._on_task_started)
        self._process.task_finished.connect(self._on_task_finished)
        self._process.log_received.connect(self._on_process_line)
        self._cards: dict[str, TaskCard] = {}
        self._schedule_issues: dict[str, Any] = {}
        self._current_task = ""
        self._external_runs: dict[str, dict[str, Any]] = {}
        self._external_tail: dict[str, tuple[Path, int]] = {}
        self._stale_counts: dict[tuple[str, int], int] = {}
        self._stale_warned: set[tuple[str, int]] = set()
        self._closing = False

        self.setWindowTitle("StandardRPA · 标准查新助手")
        self.resize(840, 600)
        self.setMinimumSize(760, 540)
        self._build_ui()
        self._refresh_cards(check_health=True)
        self._append_synthetic("信息", "StandardRPA 已启动，等待任务执行。")
        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(self.MONITOR_INTERVAL_MS)
        self._monitor_timer.timeout.connect(self._poll_external)
        self._monitor_timer.start()
        self._poll_external()

    # ---- 界面搭建 ----

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(22, 16, 22, 12)
        layout.setSpacing(12)

        header = QFrame()
        header.setObjectName("header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(2, 0, 2, 0)
        header_layout.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(theme.icon("logo.svg").pixmap(34, 34))
        logo.setFixedSize(36, 36)
        header_layout.addWidget(logo)
        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        name = QLabel("StandardRPA")
        name.setObjectName("productName")
        subtitle = QLabel("标准查新助手")
        subtitle.setObjectName("productSubtitle")
        title_box.addWidget(name)
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)
        header_layout.addStretch(1)
        self.settings_button = QToolButton()
        self.settings_button.setObjectName("settingsButton")
        self.settings_button.setText("系统设置")
        self.settings_button.setIcon(theme.icon("settings.svg"))
        self.settings_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self.open_settings)
        header_layout.addWidget(self.settings_button)
        layout.addWidget(header)

        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(14)
        tasks = get_tasks()
        for task_name in ("daily", "monthly"):
            card = TaskCard(tasks[task_name])
            card.schedule_change_requested.connect(self._on_schedule_change)
            card.configure_requested.connect(self.open_parameters)
            card.run_requested.connect(self.run_task)
            card.stop_requested.connect(self.stop_task)
            self._cards[task_name] = card
            cards_layout.addWidget(card, 1)
        layout.addLayout(cards_layout)

        self.log_panel = LogPanel(self.cfg.logs_dir)
        self.log_panel.setMinimumHeight(140)
        layout.addWidget(self.log_panel, 1)

        footer = QFrame()
        footer.setObjectName("footer")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(2, 0, 2, 0)
        footer_layout.setSpacing(10)
        self.status_badge = QLabel("空闲")
        self.status_badge.setObjectName("statusBadge")
        footer_layout.addWidget(self.status_badge)
        self.status_label = QLabel("系统运行状态：空闲")
        self.status_label.setObjectName("footerText")
        footer_layout.addWidget(self.status_label)
        footer_layout.addStretch(1)
        self.plan_count_label = QLabel("已启用计划：0 个")
        self.plan_count_label.setObjectName("footerText")
        footer_layout.addWidget(self.plan_count_label)
        version = QLabel(f"v{__version__}")
        version.setObjectName("footerText")
        version.setToolTip("StandardRPA 标准查新助手")
        footer_layout.addWidget(version)
        layout.addWidget(footer)

    # ---- 卡片与计划状态 ----

    def _refresh_cards(self, *, check_health: bool = False) -> None:
        if check_health:
            try:
                issues = self.service.check_consistency()
            except Exception:
                issues = []
            self._schedule_issues = {issue.schedule_id: issue for issue in issues}
            for issue in issues:
                record = self.service.get(issue.schedule_id)
                if issue.code == "unavailable" or record is None:
                    continue
                if record.enabled or issue.code == "orphan_task":
                    self._append_synthetic(
                        "警告",
                        f"{self._task_label(record.task_name)}定时计划状态异常："
                        f"{issue.message}（请在系统设置中「修复调度」）",
                    )
        for schedule_id, card in self._cards.items():
            record = self.service.get(schedule_id)
            if record is not None:
                card.set_schedule(record)
                card.set_next_run(record, self.service.next_execution(schedule_id))
                issue = self._schedule_issues.get(schedule_id)
                if issue is not None and issue.code != "unavailable":
                    if record.enabled:
                        card.next_run_label.setText("计划状态异常，请修复调度")
                    elif issue.code == "orphan_task":
                        card.next_run_label.setText("存在残留计划任务，请修复调度")
        self._refresh_footer()

    def _refresh_footer(self) -> None:
        enabled = sum(1 for record in self.service.list() if record.enabled)
        self.plan_count_label.setText(f"已启用计划：{enabled} 个")
        running_task = self._process.running_task
        external = list(self._external_runs)
        if running_task:
            label = self._task_label(running_task)
            self.status_badge.setText("运行中")
            self.status_badge.setObjectName("statusBadgeRunning")
            self.status_label.setText(f"系统运行状态：运行中 · {label}")
        elif external:
            label = self._task_label(external[0])
            self.status_badge.setText("后台运行中")
            self.status_badge.setObjectName("statusBadgeRunning")
            self.status_label.setText(f"系统运行状态：后台任务运行中 · {label}")
        else:
            self.status_badge.setText("空闲")
            self.status_badge.setObjectName("statusBadge")
            self.status_label.setText("系统运行状态：空闲")
        self.status_badge.style().unpolish(self.status_badge)
        self.status_badge.style().polish(self.status_badge)

    def _task_label(self, task_name: str) -> str:
        task = get_tasks().get(task_name)
        return task.label if task is not None else task_name

    def _append_synthetic(self, level: str, message: str) -> None:
        self.log_panel.append_entry(
            LogEntry(datetime.datetime.now().strftime("%H:%M:%S"), level, message)
        )

    # ---- 弹窗 ----

    def _ensure_production_ack(self, task) -> bool:
        if self.store.get_settings().get("gui.production_notice_ack"):
            return True
        dialog = ProductionNoticeDialog(
            task.label, monthly=task.schedule_kind == "monthly", parent=self
        )
        if dialog.exec() != ProductionNoticeDialog.DialogCode.Accepted:
            return False
        try:
            self.store.set_setting("gui.production_notice_ack", True)
        except Exception:
            pass
        return True

    def open_parameters(self, task_name: str) -> None:
        card = self._cards.get(task_name)
        if card is None:
            return
        try:
            values = resolve_task_parameters(
                task_name,
                saved_values=self.store.get_task_params(task_name),
                settings=self.cfg,
            )
        except ParameterError as exc:
            QMessageBox.warning(self, "参数读取失败", str(exc))
            return
        dialog = ParameterDialog(card.task, values, parent=self)
        if dialog.exec() == ParameterDialog.DialogCode.Accepted:
            self.store.save_task_params(task_name, dialog.result_values)
            self._append_synthetic(
                "信息", f"{card.task.label}参数已保存，将在下次执行时生效。"
            )

    def _on_schedule_change(
        self, schedule_id: str, config: ScheduleConfig, enabled: bool
    ) -> None:
        card = self._cards.get(schedule_id)
        if card is None:
            return
        previous = self.service.get(schedule_id)
        if enabled and (previous is None or not previous.enabled):
            if not self._ensure_production_ack(card.task):
                self._refresh_cards()
                return
        try:
            record = self.service.update(schedule_id, config, enabled=enabled)
        except ScheduleError as exc:
            self._append_synthetic("错误", f"定时设置保存失败：{exc}")
            # 先恢复真实状态再弹窗，避免失败期间界面显示虚假的“已启用”
            self._refresh_cards()
            QMessageBox.warning(self, "定时设置失败", str(exc))
            return
        self._schedule_issues.pop(schedule_id, None)
        card.set_schedule(record)
        card.set_next_run(record, self.service.next_execution(schedule_id))
        self._refresh_footer()
        state = "已开启" if record.enabled else "已关闭"
        cycle = self._describe_config(record.config)
        self._append_synthetic("信息", f"{card.task.label}定时计划{state}：{cycle}")

    @staticmethod
    def _describe_config(config: ScheduleConfig) -> str:
        if config.frequency == "daily":
            return f"每天 {config.time}"
        if config.frequency == "weekdays":
            return f"周一至周五 {config.time}"
        if config.frequency == "weekly":
            labels = "、".join("一二三四五六日"[day] for day in config.weekdays)
            return f"每周{labels} {config.time}"
        day = "最后一天" if config.day_of_month == 0 else f"{config.day_of_month} 日"
        return f"每月{day} {config.time}"

    def open_settings(self) -> None:
        dialog = SettingsDialog(
            self.store,
            self.cfg,
            self.service,
            autostart_fn=self._autostart_fn,
            parent=self,
        )
        if dialog.exec() == SettingsDialog.DialogCode.Accepted:
            self._after_settings_saved()

    def _after_settings_saved(self) -> None:
        # 已启用计划的 missed_policy 等变化需要同步到 Windows 计划任务
        enabled_records = [r for r in self.service.list() if r.enabled]
        if enabled_records:
            issues = self.service.repair()
            for issue in issues:
                self._append_synthetic("警告", f"调度同步失败：{issue.message}")
        self._refresh_cards(check_health=True)
        self._append_synthetic("信息", "系统设置已保存，将在下次执行时生效。")

    # ---- 任务执行与停止 ----

    def _settings_snapshot(self, task_name: str) -> dict[str, Any]:
        params = resolve_task_parameters(
            task_name,
            saved_values=self.store.get_task_params(task_name),
            settings=self.cfg,
        )
        return params

    def run_task(self, task_name: str) -> None:
        card = self._cards.get(task_name)
        if card is None:
            return
        if self._process.is_running or self._external_runs:
            self._append_synthetic("警告", "已有任务正在运行，请等待完成后再执行。")
            return
        try:
            params = self._settings_snapshot(task_name)
        except ParameterError as exc:
            self._append_synthetic("错误", f"参数校验失败：{exc}")
            QMessageBox.warning(self, "参数校验失败", str(exc))
            return
        if not params.get("dry_run", False) and not self._ensure_production_ack(
            card.task
        ):
            return
        card.set_running(True)
        self._current_task = task_name
        self._append_synthetic("信息", f"{card.task.label}任务开始执行")
        self._refresh_footer()
        if not self._process.start_task(task_name, params):
            card.set_running(False)
            self._current_task = ""
            self._append_synthetic("错误", "任务进程启动失败")
            self._refresh_footer()

    def stop_task(self, task_name: str | None = None) -> None:
        running = self._process.running_task
        if not running or (task_name and running != task_name):
            return
        card = self._cards.get(running)
        if card is not None:
            card.badge.setText("正在停止…")
            card.stop_button.setEnabled(False)
        self._append_synthetic("警告", "已请求停止任务，正在安全收尾…")
        self._process.stop_task()

    def _on_task_started(self, task_name: str) -> None:
        self._refresh_footer()

    def _on_process_line(self, line: str) -> None:
        entry = parse_log_line(line)
        if entry is not None:
            self.log_panel.append_entry(entry)

    def _on_task_finished(self, task_name: str, code: int, message: str) -> None:
        card = self._cards.get(task_name)
        if card is not None:
            card.set_running(False)
            card.stop_button.setEnabled(True)
        self._current_task = ""
        if code == 0:
            level = "成功"
        elif code == 130:
            level = "警告"
        else:
            level = "错误"
        label = self._task_label(task_name)
        self._append_synthetic(level, f"{label}：{message}（退出码 {code}）")
        self._refresh_footer()
        QTimer.singleShot(0, self._poll_external)

    # ---- 识别 Windows 调度/外部后台任务并恢复界面状态 ----

    def _run_log_path(self, started_at: str) -> Path:
        try:
            day = datetime.datetime.fromisoformat(started_at).strftime("%Y%m%d")
        except (TypeError, ValueError):
            day = datetime.datetime.now().strftime("%Y%m%d")
        return Path(self.cfg.logs_dir) / f"{day}.log"

    def _poll_external(self) -> None:
        if self._closing:
            return
        try:
            rows = self.db.conn.execute(
                "SELECT * FROM runs WHERE status = 'running' AND dry_run = 0 "
                "ORDER BY id DESC"
            ).fetchall()
        except Exception:
            rows = []
        state_dir = Path(self.cfg.state_file).parent
        active: dict[str, dict[str, Any]] = {}
        own_task = self._process.running_task
        for row in rows:
            item = dict(row)
            task_name = item.get("task_name", "")
            if task_name not in self._cards or task_name == own_task:
                continue
            key = (task_name, int(item.get("id", 0)))
            if lock_is_held(state_dir, task_name):
                self._stale_counts.pop(key, None)
                active[task_name] = item
            else:
                count = self._stale_counts.get(key, 0) + 1
                self._stale_counts[key] = count
                if count >= 2 and key not in self._stale_warned:
                    self._stale_warned.add(key)
                    self._append_synthetic(
                        "警告",
                        f"检测到上次{self._task_label(task_name)}任务状态为运行中，"
                        "但未持有任务锁（可能异常退出）。",
                    )

        # 结束的后台任务：恢复卡片与状态提示
        for task_name in list(self._external_runs):
            if task_name in active or task_name == own_task:
                continue
            old = self._external_runs.pop(task_name)
            self._external_tail.pop(task_name, None)
            self._tail_external_log(task_name)  # 读取最后几行
            card = self._cards[task_name]
            card.set_running(False)
            message, level = self._external_finish_message(task_name, old)
            self._append_synthetic(level, message)

        # 新发现的后台任务
        for task_name, row in active.items():
            if task_name in self._external_runs:
                self._tail_external_log(task_name)
                continue
            self._external_runs[task_name] = row
            card = self._cards[task_name]
            card.set_running(True, external=True)
            source = (
                "定时调度" if row.get("trigger_source") == "schedule" else "后台任务"
            )
            self._append_synthetic(
                "信息", f"检测到{self._task_label(task_name)}运行中（来源：{source}）"
            )
            log_path = self._run_log_path(str(row.get("started_at", "")))
            offset = log_path.stat().st_size if log_path.is_file() else 0
            self._external_tail[task_name] = (log_path, offset)
            self._tail_external_log(task_name)
        self._refresh_footer()

    def _tail_external_log(self, task_name: str) -> None:
        state = self._external_tail.get(task_name)
        if state is None:
            return
        path, offset = state
        lines, new_offset = read_new_log_lines(path, offset)
        self._external_tail[task_name] = (path, new_offset)
        for line in lines:
            entry = parse_log_line(line)
            if entry is not None:
                self.log_panel.append_entry(entry)

    def _external_finish_message(
        self, task_name: str, old_row: dict[str, Any]
    ) -> tuple[str, str]:
        label = self._task_label(task_name)
        try:
            row = self.db.conn.execute(
                "SELECT status FROM runs WHERE id = ?", (int(old_row.get("id", 0)),)
            ).fetchone()
            status = row["status"] if row is not None else ""
        except Exception:
            status = ""
        if status == "completed":
            return f"后台{label}任务已完成。", "成功"
        if status == "cancelled":
            return f"后台{label}任务已取消。", "警告"
        if status == "failed":
            return f"后台{label}任务异常结束，请查看日志或状态记录。", "错误"
        return f"后台{label}任务已结束（状态：{status or '未知'}）。", "信息"

    # ---- 窗口关闭 ----

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._process.is_running:
            reply = QMessageBox.question(
                self,
                "任务正在运行",
                "任务正在运行。是否停止任务并退出？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._closing = True
            self._monitor_timer.stop()
            self._process.stop_and_wait()
        elif self._external_runs:
            reply = QMessageBox.question(
                self,
                "后台任务运行中",
                "Windows 调度或后台任务仍在独立进程运行，退出界面不会中断该任务。是否退出？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._closing = True
            self._monitor_timer.stop()
        else:
            self._closing = True
            self._monitor_timer.stop()
        event.accept()
