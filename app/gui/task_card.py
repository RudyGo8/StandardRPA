"""任务卡片公共组件：由任务定义与调度配置驱动日常/月度两类卡片。"""

from __future__ import annotations

import datetime

from PySide6.QtCore import QRectF, QSize, Qt, QTime, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from app.gui.styles import theme
from app.runtime.parameters import BEIJING_TZ
from app.runtime.registry import TaskSpec
from app.scheduler.models import ScheduleConfig, ScheduleError
from app.scheduler.service import ScheduleRecord

_WEEKDAY_LABELS = ("一", "二", "三", "四", "五", "六", "日")


class ToggleSwitch(QAbstractButton):
    """轻量开关控件（避免依赖平台样式差异，支持键盘切换）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(40, 22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("定时执行开关")

    def sizeHint(self) -> QSize:
        return QSize(40, 22)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        radius = rect.height() / 2
        if not self.isEnabled():
            track = theme.color("disabledBg")
        elif self.isChecked():
            track = theme.color("primary")
        else:
            track = theme.color("borderHover")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)
        knob_size = rect.height() - 4
        knob_x = rect.right() - knob_size - 2 if self.isChecked() else rect.left() + 2
        knob = QRectF(knob_x, rect.top() + 2, knob_size, knob_size)
        painter.setBrush(theme.color("white"))
        painter.setPen(QPen(theme.color("border"), 0.5))
        painter.drawEllipse(knob)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(theme.color("primary"), 1.2))
            painter.drawRoundedRect(rect.adjusted(0.6, 0.6, -0.6, -0.6), radius, radius)
        painter.end()


class TaskCard(QFrame):
    """日常/月度共用卡片；仅通过 schedule_kind 与任务定义差异渲染控件。"""

    schedule_change_requested = Signal(str, object, bool)
    configure_requested = Signal(str)
    run_requested = Signal(str)
    stop_requested = Signal(str)

    def __init__(self, task: TaskSpec, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.task = task
        self.schedule_id = task.name
        self._loading = True
        self._running = False
        self.setObjectName("taskCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._build_ui()
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(39, 49, 66, 18))
        self.setGraphicsEffect(shadow)
        self._loading = False

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        icon_tile = QFrame()
        icon_tile.setObjectName("iconTile")
        icon_tile.setFixedSize(42, 42)
        tile_layout = QHBoxLayout(icon_tile)
        tile_layout.setContentsMargins(0, 0, 0, 0)
        icon_label = QLabel()
        icon_label.setPixmap(theme.icon(f"{self.task.icon}.svg").pixmap(24, 24))
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tile_layout.addWidget(icon_label)
        header.addWidget(icon_tile)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel(self.task.label or self.task.name)
        title.setObjectName("cardTitle")
        desc = QLabel(self.task.description)
        desc.setObjectName("cardDescription")
        desc.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(desc)
        header.addLayout(titles, 1)

        switch_box = QVBoxLayout()
        switch_box.setSpacing(2)
        switch_box.setAlignment(Qt.AlignmentFlag.AlignRight)
        switch_label = QLabel("定时执行")
        switch_label.setObjectName("fieldLabel")
        switch_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.enabled_switch = ToggleSwitch()
        self.enabled_switch.setAccessibleName(f"{self.task.label}定时执行开关")
        switch_box.addWidget(switch_label)
        switch_box.addWidget(self.enabled_switch, 0, Qt.AlignmentFlag.AlignRight)
        header.addLayout(switch_box)
        layout.addLayout(header)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(7)
        form.setColumnStretch(1, 1)
        row = 0
        if self.task.schedule_kind == "daily":
            form.addWidget(self._form_label("执行周期"), row, 0)
            self.cycle_combo = QComboBox()
            self.cycle_combo.addItem("每天", "daily")
            self.cycle_combo.addItem("周一至周五", "weekdays")
            self.cycle_combo.addItem("每周指定日期", "weekly")
            form.addWidget(self.cycle_combo, row, 1)
            row += 1

            self.weekday_row = QWidget()
            weekday_layout = QHBoxLayout(self.weekday_row)
            weekday_layout.setContentsMargins(0, 0, 0, 0)
            weekday_layout.setSpacing(5)
            self.weekday_boxes: list[QCheckBox] = []
            for label in _WEEKDAY_LABELS:
                box = QCheckBox(label)
                box.setAccessibleName(f"周{label}")
                self.weekday_boxes.append(box)
                weekday_layout.addWidget(box)
            weekday_layout.addStretch(1)
            form.addWidget(self._form_label("每周日期"), row, 0)
            form.addWidget(self.weekday_row, row, 1)
            self.weekday_label = form.itemAtPosition(row, 0).widget()
            row += 1

            form.addWidget(self._form_label("执行时间"), row, 0)
            self.time_edit = QTimeEdit()
            self.time_edit.setDisplayFormat("HH:mm")
            self.time_edit.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            form.addWidget(self.time_edit, row, 1)
            row += 1
        else:
            form.addWidget(self._form_label("每月日期"), row, 0)
            self.day_combo = QComboBox()
            for day in range(1, 32):
                self.day_combo.addItem(f"每月 {day} 日", day)
            self.day_combo.addItem("每月最后一天", 0)
            form.addWidget(self.day_combo, row, 1)
            row += 1

            self.missing_row = QWidget()
            missing_layout = QHBoxLayout(self.missing_row)
            missing_layout.setContentsMargins(0, 0, 0, 0)
            missing_layout.setSpacing(8)
            self.missing_combo = QComboBox()
            self.missing_combo.addItem("跳过该月", "skip")
            self.missing_combo.addItem("当月最后一天执行", "last_day")
            missing_layout.addWidget(self.missing_combo, 1)
            self.missing_label = self._form_label("日期不存在时")
            form.addWidget(self.missing_label, row, 0)
            form.addWidget(self.missing_row, row, 1)
            row += 1

            form.addWidget(self._form_label("执行时间"), row, 0)
            self.time_edit = QTimeEdit()
            self.time_edit.setDisplayFormat("HH:mm")
            self.time_edit.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            form.addWidget(self.time_edit, row, 1)
            row += 1

        form.addWidget(self._form_label("下次执行"), row, 0)
        self.next_run_label = QLabel("未启用")
        self.next_run_label.setObjectName("nextRun")
        form.addWidget(self.next_run_label, row, 1)
        layout.addLayout(form)

        self.badge = QLabel("")
        self.badge.setObjectName("statusBadgeRunning")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.hide()
        layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignLeft)

        layout.addStretch(1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.configure_button = QPushButton("参数配置")
        self.configure_button.setObjectName("secondaryButton")
        self.configure_button.setCursor(Qt.CursorShape.PointingHandCursor)
        actions.addWidget(self.configure_button)
        actions.addStretch(1)
        self.stop_button = QPushButton("停止任务")
        self.stop_button.setObjectName("dangerButton")
        self.stop_button.setIcon(theme.icon("stop.svg"))
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.hide()
        actions.addWidget(self.stop_button)
        self.run_button = QPushButton("立即执行")
        self.run_button.setObjectName("primaryButton")
        self.run_button.setIcon(theme.icon("play.svg"))
        self.run_button.setCursor(Qt.CursorShape.PointingHandCursor)
        actions.addWidget(self.run_button)
        layout.addLayout(actions)

        self.configure_button.clicked.connect(
            lambda: self.configure_requested.emit(self.schedule_id)
        )
        self.run_button.clicked.connect(
            lambda: self.run_requested.emit(self.schedule_id)
        )
        self.stop_button.clicked.connect(
            lambda: self.stop_requested.emit(self.schedule_id)
        )
        self.enabled_switch.clicked.connect(self._emit_schedule_change)
        self.time_edit.timeChanged.connect(self._emit_schedule_change)
        if self.task.schedule_kind == "daily":
            self.cycle_combo.currentIndexChanged.connect(self._on_cycle_changed)
            for box in self.weekday_boxes:
                box.clicked.connect(self._emit_schedule_change)
        else:
            self.day_combo.currentIndexChanged.connect(self._on_day_changed)
            self.missing_combo.currentIndexChanged.connect(self._emit_schedule_change)
        self._refresh_conditional_rows()

    @staticmethod
    def _form_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        return label

    # ---- 调度配置回显与读取 ----

    def set_schedule(self, record: ScheduleRecord) -> None:
        """从数据库记录回显控件（加载时不触发保存信号）。"""
        self._loading = True
        try:
            cfg = record.config
            self.enabled_switch.setChecked(record.enabled)
            hour, minute = (int(part) for part in cfg.time.split(":"))
            self.time_edit.setTime(QTime(hour, minute))
            if self.task.schedule_kind == "daily":
                index = self.cycle_combo.findData(cfg.frequency)
                self.cycle_combo.setCurrentIndex(index if index >= 0 else 0)
                for day, box in enumerate(self.weekday_boxes):
                    box.setChecked(day in cfg.weekdays)
                self._refresh_conditional_rows(preserve_checks=True)
            else:
                index = self.day_combo.findData(cfg.day_of_month)
                self.day_combo.setCurrentIndex(index if index >= 0 else 0)
                miss_index = self.missing_combo.findData(cfg.missing_day_policy)
                self.missing_combo.setCurrentIndex(miss_index if miss_index >= 0 else 0)
                self._refresh_conditional_rows()
            self.set_next_run(record, None)
        finally:
            self._loading = False

    def set_next_run(
        self, record: ScheduleRecord | None, next_run: datetime.datetime | None
    ) -> None:
        enabled = bool(record and record.enabled)
        if not enabled or next_run is None:
            self.next_run_label.setText("未启用")
            return
        self.next_run_label.setText(
            next_run.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M")
        )

    def current_config(self) -> ScheduleConfig:
        hour = self.time_edit.time().hour()
        minute = self.time_edit.time().minute()
        time_text = f"{hour:02d}:{minute:02d}"
        if self.task.schedule_kind == "daily":
            frequency = str(self.cycle_combo.currentData())
            weekdays = tuple(
                day
                for day, box in enumerate(self.weekday_boxes)
                if box.isChecked() and box.isVisible()
            )
            return ScheduleConfig(
                frequency=frequency, time=time_text, weekdays=weekdays
            )
        return ScheduleConfig(
            frequency="monthly",
            time=time_text,
            day_of_month=int(self.day_combo.currentData()),
            missing_day_policy=str(self.missing_combo.currentData()),
        )

    def enabled(self) -> bool:
        return self.enabled_switch.isChecked()

    # ---- 运行状态 ----

    def set_running(self, running: bool, *, external: bool = False) -> None:
        self._running = running
        self.run_button.setEnabled(not running)
        self.run_button.setText("运行中…" if running else "立即执行")
        self.stop_button.setVisible(running)
        if running:
            self.badge.setText("定时任务运行中" if external else "任务运行中")
            self.badge.show()
        else:
            self.badge.hide()

    @property
    def is_running(self) -> bool:
        return self._running

    # ---- 内部交互 ----

    def _refresh_conditional_rows(self, preserve_checks: bool = False) -> None:
        if self.task.schedule_kind == "daily":
            weekly = self.cycle_combo.currentData() == "weekly"
            if (
                weekly
                and not preserve_checks
                and not any(box.isChecked() for box in self.weekday_boxes)
            ):
                self.weekday_boxes[0].setChecked(True)
            self.weekday_row.setVisible(weekly)
            self.weekday_label.setVisible(weekly)
        else:
            day = int(self.day_combo.currentData())
            show_missing = day in (29, 30, 31)
            self.missing_row.setVisible(show_missing)
            self.missing_label.setVisible(show_missing)

    def _on_cycle_changed(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._refresh_conditional_rows()
        self._loading = False
        self._emit_schedule_change()

    def _on_day_changed(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._refresh_conditional_rows()
        self._loading = False
        self._emit_schedule_change()

    def _emit_schedule_change(self, *args) -> None:
        if self._loading:
            return
        cfg = self.current_config()
        try:
            cfg.validate()
        except ScheduleError:
            return
        self.schedule_change_requested.emit(
            self.schedule_id, cfg, self.enabled_switch.isChecked()
        )
