"""参数配置、系统设置与正式运行提示弹窗。"""

from __future__ import annotations

import datetime
import os
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QDate, Qt, QTime
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTimeEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.gui.autostart import set_autostart
from app.gui.styles import theme
from app.runtime.parameters import (
    ParameterDef,
    ParameterError,
    beijing_today,
    is_visible,
    validate_parameters,
    validate_partial,
)
from app.runtime.registry import TaskSpec
from app.runtime.settings_store import (
    SETTING_DEF_MAP,
    SETTING_DEFS,
    SettingsError,
    SettingsStore,
    apply_settings_to_config,
    coerce_setting,
    get_system_settings,
)
from app.scheduler.service import ScheduleService


def _qdate_to_date(value: QDate) -> datetime.date:
    return datetime.date(value.year(), value.month(), value.day())


class ParameterDialog(QDialog):
    """按 TaskSpec.parameters 动态生成表单，实时校验与条件显示。"""

    def __init__(
        self,
        task: TaskSpec,
        values: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.task = task
        self.definitions = task.parameters
        self.result_values: dict[str, Any] = {}
        self._controls: dict[str, QWidget] = {}
        self._error_labels: dict[str, QLabel] = {}
        self._containers: dict[str, QWidget] = {}
        self._value_getters: dict[str, Callable[[], Any]] = {}
        self._value_setters: dict[str, Callable[[Any], None]] = {}
        self.setWindowTitle(f"参数配置 · {task.label}")
        self.setModal(True)
        self.setMinimumWidth(520)
        self._build_ui()
        self._set_values(values or {})
        self._on_changed()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel(f"{self.task.label} · 执行参数")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("参数仅在下次执行时生效；运行中的任务不受修改影响。")
        subtitle.setObjectName("fieldLabel")
        layout.addWidget(subtitle)

        self.banner = QLabel("")
        self.banner.setWordWrap(True)
        self.banner.setObjectName("noticeDry")
        layout.addWidget(self.banner)

        panel = QFrame()
        panel.setObjectName("dialogPanel")
        form = QFormLayout(panel)
        form.setContentsMargins(16, 14, 16, 14)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        for defn in self.definitions:
            self._add_field(form, defn)
        layout.addWidget(panel)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("fieldLabel")
        layout.addWidget(self.hint_label)

        actions = QHBoxLayout()
        self.reset_button = QPushButton("恢复默认值")
        self.reset_button.setObjectName("ghostButton")
        self.reset_button.clicked.connect(self._reset_defaults)
        actions.addWidget(self.reset_button)
        actions.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondaryButton")
        cancel.clicked.connect(self.reject)
        self.save_button = QPushButton("保存参数")
        self.save_button.setObjectName("primaryButton")
        self.save_button.clicked.connect(self._save)
        actions.addWidget(cancel)
        actions.addWidget(self.save_button)
        layout.addLayout(actions)

    def _add_field(self, form: QFormLayout, defn: ParameterDef) -> None:
        label_text = defn.label + (" *" if defn.required else "")
        label = QLabel(label_text)
        label.setObjectName("fieldLabel")
        if defn.help:
            label.setToolTip(defn.help)

        container = QWidget()
        box = QVBoxLayout(container)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        control: QWidget
        if defn.type == "boolean":
            checkbox = QCheckBox("开启")
            control = checkbox
            self._value_getters[defn.name] = checkbox.isChecked
            self._value_setters[defn.name] = lambda value: checkbox.setChecked(
                bool(value)
            )
            checkbox.toggled.connect(self._on_changed)
        elif defn.type == "integer":
            edit = QLineEdit()
            edit.setPlaceholderText(defn.placeholder or "请输入整数")
            control = edit
            self._value_getters[defn.name] = lambda e=edit: e.text().strip() or None
            self._value_setters[defn.name] = lambda value, e=edit: e.setText(
                "" if value is None else str(value)
            )
            edit.textChanged.connect(self._on_changed)
        elif defn.type == "date":
            date_edit = QDateEdit()
            date_edit.setCalendarPopup(True)
            date_edit.setDisplayFormat("yyyy-MM-dd")
            date_edit.setDate(QDate.currentDate())
            control = date_edit
            self._value_getters[defn.name] = lambda e=date_edit: _qdate_to_date(
                e.date()
            )
            self._value_setters[defn.name] = lambda value, e=date_edit: e.setDate(
                QDate(value.year, value.month, value.day)
                if isinstance(value, datetime.date)
                else QDate.currentDate()
            )
            date_edit.dateChanged.connect(self._on_changed)
        elif defn.type == "time":
            time_edit = QTimeEdit()
            time_edit.setDisplayFormat("HH:mm")
            control = time_edit
            self._value_getters[defn.name] = lambda e=time_edit: e.time().toString(
                "HH:mm"
            )
            self._value_setters[defn.name] = lambda value, e=time_edit: e.setTime(
                QTime.fromString(str(value or "09:00"), "HH:mm")
            )
            time_edit.timeChanged.connect(self._on_changed)
        elif defn.type == "select":
            combo = QComboBox()
            for value, label_text in defn.choices:
                combo.addItem(label_text, value)
            control = combo
            self._value_getters[defn.name] = combo.currentData
            self._value_setters[defn.name] = lambda value, c=combo: c.setCurrentIndex(
                max(0, c.findData(value))
            )
            combo.currentIndexChanged.connect(self._on_changed)
        elif defn.type in ("file", "directory"):
            edit = QLineEdit()
            edit.setPlaceholderText(defn.placeholder)
            browse = QPushButton("选择目录" if defn.type == "directory" else "选择文件")
            browse.setObjectName("secondaryButton")
            browse.clicked.connect(lambda _=False, d=defn, e=edit: self._browse(d, e))
            row.addWidget(edit, 1)
            row.addWidget(browse)
            control = edit
            self._value_getters[defn.name] = edit.text
            self._value_setters[defn.name] = lambda value, e=edit: e.setText(
                str(value or "")
            )
            edit.textChanged.connect(self._on_changed)
        else:
            edit = QLineEdit()
            edit.setPlaceholderText(defn.placeholder)
            control = edit
            self._value_getters[defn.name] = edit.text
            self._value_setters[defn.name] = lambda value, e=edit: e.setText(
                str(value or "")
            )
            edit.textChanged.connect(self._on_changed)

        if defn.type not in ("file", "directory"):
            row.addWidget(control, 1)
        box.addLayout(row)
        error = QLabel("")
        error.setObjectName("errorText")
        error.hide()
        box.addWidget(error)
        self._controls[defn.name] = control
        self._error_labels[defn.name] = error
        self._containers[defn.name] = container
        form.addRow(label, container)

    def _browse(self, defn: ParameterDef, edit: QLineEdit) -> None:
        if defn.type == "directory":
            path = QFileDialog.getExistingDirectory(self, defn.label, edit.text())
        else:
            path, _ = QFileDialog.getOpenFileName(self, defn.label, edit.text())
        if path:
            edit.setText(path)

    def _set_values(self, values: dict[str, Any]) -> None:
        for defn in self.definitions:
            if defn.name in values and values[defn.name] is not None:
                self._value_setters[defn.name](values[defn.name])

    def values(self) -> dict[str, Any]:
        return {name: getter() for name, getter in self._value_getters.items()}

    def _reset_defaults(self) -> None:
        for defn in self.definitions:
            setter = self._value_setters[defn.name]
            if defn.type == "date":
                setter(
                    defn.default
                    if isinstance(defn.default, datetime.date)
                    else beijing_today()
                )
            elif defn.type == "integer":
                setter(defn.default)
            elif defn.type == "boolean":
                setter(bool(defn.default))
            else:
                setter(defn.default if defn.default is not None else "")
        self.hint_label.setText("已恢复默认值，点击「保存参数」后生效。")
        self._on_changed()

    def _on_changed(self, *args) -> None:
        values = self.values()
        for defn in self.definitions:
            visible = is_visible(defn, values)
            self._containers[defn.name].setVisible(visible)
        self._update_banner(bool(values.get("dry_run")))
        normalized, errors = validate_partial(self.definitions, values)
        for defn in self.definitions:
            visible = is_visible(defn, values)
            message = errors.get(defn.name, "") if visible else ""
            label = self._error_labels[defn.name]
            label.setText(message)
            label.setVisible(bool(message))
        self.save_button.setEnabled(not errors)
        self._latest_normalized = normalized
        self._latest_errors = errors

    def _update_banner(self, dry_run: bool) -> None:
        if dry_run:
            text = (
                "模拟运行：只读检索，不会下单、上传、回写、删除，也不会发送飞书通知。"
            )
            name = "noticeDry"
        elif self.task.schedule_kind == "monthly":
            text = (
                "正式运行：可能涉及标准网站下单、文件上传、飞书回写，"
                "以及删除旧托管记录。"
            )
            name = "noticeProduction"
        else:
            text = "正式运行：可能涉及标准网站下单、文件上传与飞书回写。"
            name = "noticeProduction"
        self.banner.setText(text)
        if self.banner.objectName() != name:
            self.banner.setObjectName(name)
            self.banner.style().unpolish(self.banner)
            self.banner.style().polish(self.banner)

    def _save(self) -> None:
        try:
            self.result_values = validate_parameters(self.definitions, self.values())
        except ParameterError as exc:
            for name, message in exc.errors.items():
                label = self._error_labels.get(name)
                if label is not None:
                    label.setText(message)
                    label.show()
            return
        self.accept()


class ProductionNoticeDialog(QDialog):
    """首次正式运行确认：明确列出可能的副作用。"""

    def __init__(
        self, task_label: str, monthly: bool = False, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("正式运行确认")
        self.setModal(True)
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(10)
        title = QLabel(f"即将正式执行{task_label}")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        body = QLabel("正式运行可能涉及以下操作，请确认已了解：")
        body.setWordWrap(True)
        layout.addWidget(body)
        risks = ["在标准服务平台下单索取", "上传文件到飞书知识库", "回写飞书多维表格"]
        if monthly:
            risks.append("删除旧的托管标准记录")
        self.risk_text = "\n".join(f"· {item}" for item in risks)
        risk_label = QLabel(self.risk_text)
        risk_label.setObjectName("noticeProduction")
        risk_label.setWordWrap(True)
        layout.addWidget(risk_label)
        note = QLabel("无人值守任务不会等待界面确认；本提示仅在手动正式运行时出现。")
        note.setObjectName("fieldLabel")
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondaryButton")
        cancel.clicked.connect(self.reject)
        confirm = QPushButton("继续运行")
        confirm.setObjectName("primaryButton")
        confirm.clicked.connect(self.accept)
        actions.addWidget(cancel)
        actions.addWidget(confirm)
        layout.addLayout(actions)


class SettingsDialog(QDialog):
    """系统设置集中弹窗：常规设置与可折叠高级设置。"""

    def __init__(
        self,
        store: SettingsStore,
        settings: Any,
        service: ScheduleService | None = None,
        *,
        autostart_fn: Callable[[bool], None] = set_autostart,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.settings = settings
        self.service = service
        self.autostart_fn = autostart_fn
        self._controls: dict[str, QWidget] = {}
        self._value_getters: dict[str, Callable[[], Any]] = {}
        self._value_setters: dict[str, Callable[[Any], None]] = {}
        self.setWindowTitle("系统设置")
        self.setModal(True)
        self.resize(600, 560)
        self._build_ui()
        self._load(get_system_settings(settings))

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        title = QLabel("系统设置")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 6, 0)
        content_layout.setSpacing(12)

        general = QFrame()
        general.setObjectName("dialogPanel")
        general_form = QFormLayout(general)
        general_form.setContentsMargins(16, 12, 16, 12)
        general_form.setHorizontalSpacing(16)
        general_form.setVerticalSpacing(10)
        general_title = QLabel("常规设置")
        general_title.setObjectName("sectionTitle")
        general_form.addRow(general_title)
        for defn in SETTING_DEFS:
            if defn.section != "general":
                continue
            self._add_setting(general_form, defn)
        general_form.addRow(self._key_status_label("AI 密钥："), self._ai_key_label)
        content_layout.addWidget(general)

        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setObjectName("advancedToggle")
        self.advanced_toggle.setText("高级设置")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.advanced_toggle.setIcon(theme.icon("chevron.svg"))
        self.advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        content_layout.addWidget(self.advanced_toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self.advanced_panel = QFrame()
        self.advanced_panel.setObjectName("dialogPanel")
        advanced_form = QFormLayout(self.advanced_panel)
        advanced_form.setContentsMargins(16, 12, 16, 12)
        advanced_form.setHorizontalSpacing(16)
        advanced_form.setVerticalSpacing(10)
        for defn in SETTING_DEFS:
            if defn.section != "advanced":
                continue
            self._add_setting(advanced_form, defn)
        ai_note = QLabel(
            "AI 密钥不保存到数据库或 settings.yaml，请通过环境变量 "
            "STANDARD_RPA_AI_API_KEY（或 OPENAI_API_KEY）配置。"
        )
        ai_note.setObjectName("fieldLabel")
        ai_note.setWordWrap(True)
        advanced_form.addRow(ai_note)
        self.advanced_panel.hide()
        content_layout.addWidget(self.advanced_panel)
        content_layout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("fieldLabel")
        layout.addWidget(self.hint_label)

        actions = QHBoxLayout()
        reset = QPushButton("恢复默认")
        reset.setObjectName("ghostButton")
        reset.clicked.connect(self._reset_defaults)
        actions.addWidget(reset)
        self.repair_button = QPushButton("修复调度")
        self.repair_button.setObjectName("secondaryButton")
        self.repair_button.setToolTip(
            "检查并按 SQLite 配置修复 StandardRPA 的 Windows 计划任务"
        )
        self.repair_button.clicked.connect(self._repair_schedule)
        actions.addWidget(self.repair_button)
        actions.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondaryButton")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存设置")
        save.setObjectName("primaryButton")
        save.clicked.connect(self._save)
        actions.addWidget(cancel)
        actions.addWidget(save)
        layout.addLayout(actions)

    @staticmethod
    def _key_status_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        return label

    @property
    def _ai_key_label(self) -> QLabel:
        if not hasattr(self, "_ai_key_status"):
            api_key = self._api_key()
            self._ai_key_status = QLabel(
                "已配置（环境变量）"
                if api_key
                else "未配置（需要环境变量 STANDARD_RPA_AI_API_KEY）"
            )
            self._ai_key_status.setObjectName("fieldValue" if api_key else "errorText")
        return self._ai_key_status

    def _api_key(self) -> str:
        return (
            os.getenv("STANDARD_RPA_AI_API_KEY", "").strip()
            or os.getenv("OPENAI_API_KEY", "").strip()
            or str(getattr(self.settings, "ai_api_key", "")).strip()
        )

    def _add_setting(self, form: QFormLayout, defn) -> None:
        label = QLabel(defn.label)
        label.setObjectName("fieldLabel")
        if defn.help:
            label.setToolTip(defn.help)
        if defn.type == "boolean":
            control = QCheckBox("开启")
            control.toggled.connect(self._on_ai_toggle)
            self._value_getters[defn.key] = control.isChecked
            self._value_setters[defn.key] = lambda value, c=control: c.setChecked(
                bool(value)
            )
        elif defn.type == "integer":
            spin = QSpinBox()
            spin.setRange(defn.minimum or 0, defn.maximum or 999999)
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setSuffix(" 天" if defn.key == "logging.retention_days" else " 秒")
            control = spin
            self._value_getters[defn.key] = spin.value
            self._value_setters[defn.key] = lambda value, s=spin: s.setValue(int(value))
        elif defn.type == "select":
            combo = QComboBox()
            for value, text in defn.choices:
                combo.addItem(text, value)
            control = combo
            self._value_getters[defn.key] = combo.currentData
            self._value_setters[defn.key] = lambda value, c=combo: c.setCurrentIndex(
                max(0, c.findData(value))
            )
        elif defn.type == "directory":
            edit = QLineEdit()
            browse = QPushButton("浏览")
            browse.setObjectName("secondaryButton")
            browse.clicked.connect(lambda _=False, e=edit: self._browse_dir(e))
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(6)
            row_layout.addWidget(edit, 1)
            row_layout.addWidget(browse)
            control = edit
            self._value_getters[defn.key] = edit.text
            self._value_setters[defn.key] = lambda value, e=edit: e.setText(
                str(value or "")
            )
            self._controls[defn.key] = control
            form.addRow(label, row)
            return
        else:
            edit = QLineEdit()
            edit.setPlaceholderText(defn.help or "")
            control = edit
            self._value_getters[defn.key] = edit.text
            self._value_setters[defn.key] = lambda value, e=edit: e.setText(
                str(value or "")
            )
        self._controls[defn.key] = control
        form.addRow(label, control)

    def _browse_dir(self, edit: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择下载目录", edit.text())
        if path:
            edit.setText(path)

    def _load(self, values: dict[str, Any]) -> None:
        for key, setter in self._value_setters.items():
            if key in values:
                setter(values[key])
        self.hint_label.setText("")
        self._update_ai_hint()

    def values(self) -> dict[str, Any]:
        return {key: getter() for key, getter in self._value_getters.items()}

    def _toggle_advanced(self, checked: bool) -> None:
        self.advanced_panel.setVisible(checked)

    def _on_ai_toggle(self, *args) -> None:
        self._update_ai_hint()

    def _update_ai_hint(self) -> None:
        if not hasattr(self, "_ai_key_status"):
            return
        enabled = bool(self._value_getters["ai.enabled"]())
        missing = not self._api_key()
        if enabled and missing:
            self.hint_label.setText("AI 辅助元素定位已开启，但尚未配置环境变量密钥。")
        else:
            self.hint_label.setText("")

    def _reset_defaults(self) -> None:
        for defn in SETTING_DEFS:
            setter = self._value_setters.get(defn.key)
            if setter is not None:
                setter(defn.default)
        self.hint_label.setText("已填入默认值，点击「保存设置」后生效。")

    def _save(self) -> None:
        raw = self.values()
        try:
            normalized = {
                key: coerce_setting(SETTING_DEF_MAP[key], value)
                for key, value in raw.items()
            }
            if normalized.get("ai.enabled"):
                if not normalized.get("ai.model"):
                    raise SettingsError("开启 AI 辅助元素定位前请填写模型名称")
                if not normalized.get("ai.base_url"):
                    raise SettingsError("开启 AI 辅助元素定位前请填写 AI 接口地址")
                if not self._api_key():
                    raise SettingsError(
                        "开启 AI 辅助元素定位前请配置环境变量 STANDARD_RPA_AI_API_KEY"
                    )
        except SettingsError as exc:
            QMessageBox.warning(self, "设置校验失败", str(exc))
            return
        desired_autostart = bool(normalized.get("gui.autostart", False))
        if desired_autostart != bool(getattr(self.settings, "gui_autostart", False)):
            try:
                self.autostart_fn(desired_autostart)
            except OSError as exc:
                QMessageBox.warning(self, "开机启动设置失败", str(exc))
                return
        try:
            self.store.set_settings(normalized)
        except SettingsError as exc:
            QMessageBox.warning(self, "设置保存失败", str(exc))
            return
        apply_settings_to_config(self.settings, normalized)
        self.accept()

    def _repair_schedule(self) -> None:
        if self.service is None:
            QMessageBox.information(self, "调度检查", "当前环境未初始化调度服务。")
            return
        before = self.service.check_consistency()
        errors = self.service.repair()
        after = self.service.check_consistency()
        if errors or after:
            details = "；".join(item.message for item in (*errors, *after))
            QMessageBox.warning(self, "调度修复失败", details)
        elif before:
            QMessageBox.information(
                self, "调度修复完成", f"已按计划配置修复 {len(before)} 项不一致。"
            )
        else:
            QMessageBox.information(
                self, "调度检查", "SQLite 与 Windows 计划任务状态一致。"
            )
