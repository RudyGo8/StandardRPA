"""统一任务参数模型：CLI、GUI 与定时调度共享同一份定义、校验与优先级解析。"""

from __future__ import annotations

import argparse
import datetime
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 北京时间固定 UTC+8（无夏令时），避免 Windows 缺少 tzdata 依赖
BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8), "Asia/Shanghai")

SUPPORTED_TYPES = (
    "string",
    "integer",
    "boolean",
    "date",
    "time",
    "select",
    "file",
    "directory",
)
_SECRET_KEY_RE = re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|webhook)")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CONDITION_RE = re.compile(r"^\s*([a-zA-Z_][\w]*)\s*(==|!=)\s*['\"]([^'\"]*)['\"]\s*$")


class ParameterError(ValueError):
    """参数校验失败；errors 保存按字段名归类的错误信息。"""

    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = errors
        super().__init__("；".join(f"{key}: {value}" for key, value in errors.items()))


@dataclass(frozen=True)
class ParameterDef:
    """单个任务参数的元数据；GUI 表单、CLI 参数与校验都由它驱动。"""

    name: str
    label: str
    type: str = "string"
    default: Any = None
    required: bool = False
    choices: tuple[tuple[str, str], ...] = ()
    minimum: int | float | None = None
    maximum: int | float | None = None
    help: str = ""
    condition: str = ""
    placeholder: str = ""

    def __post_init__(self) -> None:
        if self.type not in SUPPORTED_TYPES:
            raise ValueError(f"不支持的参数类型: {self.type}")
        if self.type == "select" and not self.choices:
            raise ValueError(f"select 参数 {self.name} 必须提供可选值")
        if self.condition and _CONDITION_RE.match(self.condition) is None:
            raise ValueError(f"参数 {self.name} 的条件表达式不支持: {self.condition}")


def beijing_now() -> datetime.datetime:
    """当前北京时间（带时区）。"""
    return datetime.datetime.now(BEIJING_TZ)


def beijing_today() -> datetime.date:
    return beijing_now().date()


def is_visible(defn: ParameterDef, values: Mapping[str, Any]) -> bool:
    """按简单条件（field == 'value' / field != 'value'）判断参数是否显示/生效。"""
    if not defn.condition:
        return True
    match = _CONDITION_RE.match(defn.condition)
    if match is None:
        return True
    field, op, expected = match.groups()
    actual = str(values.get(field, "") or "")
    return actual == expected if op == "==" else actual != expected


def coerce_value(defn: ParameterDef, value: Any) -> Any:
    """按定义把输入转换为规范值；空值返回 None 或空字符串。"""
    if value is None:
        return None if defn.type != "string" else ""
    if defn.type == "string":
        return str(value)
    if defn.type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off", ""):
            return False
        raise ValueError("必须为布尔值 true/false")
    if defn.type == "integer":
        if isinstance(value, bool):
            raise ValueError("必须为整数")
        if isinstance(value, float) and not value.is_integer():
            raise ValueError("必须为整数")
        text = str(value).strip()
        if text == "":
            return None
        try:
            return int(text)
        except ValueError as exc:
            raise ValueError("必须为整数") from exc
    if defn.type == "date":
        if isinstance(value, datetime.datetime):
            return value.date()
        if isinstance(value, datetime.date):
            return value
        text = str(value).strip()
        if not text:
            return None
        if not _DATE_RE.match(text):
            raise ValueError("日期格式应为 YYYY-MM-DD")
        try:
            return datetime.date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError("日期格式应为 YYYY-MM-DD") from exc
    if defn.type == "time":
        if isinstance(value, datetime.time):
            return value.strftime("%H:%M")
        text = str(value).strip()
        if not text:
            return ""
        if not _TIME_RE.match(text):
            raise ValueError("时间格式应为 HH:mm")
        return text
    if defn.type == "select":
        allowed = [choice[0] for choice in defn.choices]
        text = str(value).strip()
        if text == "":
            return None
        if text not in allowed:
            raise ValueError(f"可选值应为: {', '.join(allowed)}")
        return text
    if defn.type in ("file", "directory"):
        text = str(value).strip()
        if not text:
            return ""
        path = Path(text).expanduser()
        if defn.type == "file" and path.exists() and not path.is_file():
            raise ValueError("必须是文件路径")
        if defn.type == "directory" and path.exists() and not path.is_dir():
            raise ValueError("必须是目录路径")
        return str(path)
    raise ValueError(f"不支持的参数类型: {defn.type}")


def validate_parameter(defn: ParameterDef, value: Any) -> tuple[Any, str | None]:
    """校验单个参数，返回 (规范值, 错误信息或 None)。"""
    try:
        coerced = coerce_value(defn, value)
    except ValueError as exc:
        return value, str(exc)
    if defn.required:
        if defn.type == "boolean":
            if coerced is None:
                return coerced, "此项为必填"
        elif coerced is None or (isinstance(coerced, str) and not coerced.strip()):
            return coerced, "此项为必填"
    if defn.type == "integer" and coerced is not None:
        if defn.minimum is not None and coerced < defn.minimum:
            return coerced, f"不能小于 {defn.minimum}"
        if defn.maximum is not None and coerced > defn.maximum:
            return coerced, f"不能大于 {defn.maximum}"
    if defn.type in ("file", "directory") and coerced and defn.required:
        path = Path(coerced)
        if defn.type == "file" and not path.is_file():
            return coerced, "文件不存在"
        if defn.type == "directory" and not path.is_dir():
            return coerced, "目录不存在"
    return coerced, None


def validate_parameters(
    definitions: Sequence[ParameterDef],
    values: Mapping[str, Any],
    *,
    check_cross_fields: bool = True,
) -> dict[str, Any]:
    """校验并规范化参数集合；失败抛 ParameterError（含每个字段的错误）。"""
    view = {defn.name: values.get(defn.name, defn.default) for defn in definitions}
    normalized: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for defn in definitions:
        if not is_visible(defn, view):
            normalized[defn.name] = None
            continue
        coerced, error = validate_parameter(defn, view[defn.name])
        if error:
            errors[defn.name] = error
        normalized[defn.name] = coerced
    if check_cross_fields:
        errors.update(_cross_field_errors(definitions, normalized))
    if errors:
        raise ParameterError(errors)
    return normalized


def _cross_field_errors(
    definitions: Sequence[ParameterDef], values: Mapping[str, Any]
) -> dict[str, str]:
    names = {defn.name for defn in definitions}
    errors: dict[str, str] = {}
    if {"date_mode", "start_date", "end_date"} <= names:
        if is_visible(_find_def(definitions, "start_date"), values):
            start, end = values.get("start_date"), values.get("end_date")
            if start is not None and end is not None and end < start:
                errors["end_date"] = "结束日期不能早于开始日期"
    return errors


def _find_def(definitions: Sequence[ParameterDef], name: str) -> ParameterDef:
    for defn in definitions:
        if defn.name == name:
            return defn
    raise KeyError(name)


def resolve_parameters(
    definitions: Sequence[ParameterDef],
    *,
    run_values: Mapping[str, Any] | None = None,
    saved_values: Mapping[str, Any] | None = None,
    system_values: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """按 本次运行 > 任务保存 > 系统配置 > 代码默认值 合并并校验参数。"""
    layers = (run_values or {}, saved_values or {}, system_values or {})
    merged: dict[str, Any] = {}
    for defn in definitions:
        value: Any = None
        found = False
        for layer in layers:
            if defn.name in layer and layer[defn.name] is not None:
                value = layer[defn.name]
                found = True
                break
        if not found:
            value = defn.default
        merged[defn.name] = value
    # 先做类型校验，再按条件清理不可见字段，避免隐藏字段的旧值触发校验错误
    normalized: dict[str, Any] = {}
    for defn in definitions:
        value = merged.get(defn.name)
        if not is_visible(defn, merged):
            normalized[defn.name] = None
            continue
        coerced, error = validate_parameter(defn, value)
        if error:
            # 保留错误，统一在 validate_parameters 汇总
            normalized[defn.name] = value
        else:
            normalized[defn.name] = coerced
    return validate_parameters(definitions, normalized)


def validate_partial(
    definitions: Sequence[ParameterDef],
    values: Mapping[str, Any],
    dirty: Iterable[str] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """GUI 实时校验：返回规范值与字段错误，不抛异常。"""
    selected = set(dirty) if dirty is not None else {d.name for d in definitions}
    normalized: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for defn in definitions:
        raw = values.get(defn.name, defn.default)
        if not is_visible(defn, values):
            normalized[defn.name] = None
            continue
        coerced, error = validate_parameter(defn, raw)
        normalized[defn.name] = coerced
        if error and defn.name in selected:
            errors[defn.name] = error
    errors.update(_cross_field_errors(definitions, normalized))
    return normalized, errors


def masked_parameters(values: Mapping[str, Any]) -> dict[str, Any]:
    """生成用于日志/数据库快照的脱敏参数；敏感键只保留掩码。"""
    masked: dict[str, Any] = {}
    for key, value in values.items():
        if _SECRET_KEY_RE.search(str(key)) and value not in (None, ""):
            masked[key] = "***"
            continue
        if isinstance(value, datetime.date):
            masked[key] = value.isoformat()
        elif isinstance(value, (str, int, float, bool)) or value is None:
            masked[key] = value
        else:
            masked[key] = str(value)
    return masked


def daily_start_end(
    values: Mapping[str, Any], *, today: datetime.date | None = None
) -> tuple[datetime.date | None, datetime.date | None]:
    """把日常查新相对日期参数解析为含首尾的日期范围；all 返回 (None, None)。"""
    mode = str(values.get("date_mode") or "all")
    base = today or beijing_today()
    if mode == "all":
        return None, None
    if mode == "today":
        return base, base
    if mode == "yesterday":
        day = base - datetime.timedelta(days=1)
        return day, day
    if mode == "last7":
        return base - datetime.timedelta(days=6), base
    if mode == "custom":
        start = coerce_value(_DATE_DEF, values.get("start_date"))
        end = coerce_value(_DATE_DEF, values.get("end_date"))
        if start is None or end is None:
            raise ParameterError({"start_date": "自定义范围必须填写开始和结束日期"})
        if end < start:
            raise ParameterError({"end_date": "结束日期不能早于开始日期"})
        return start, end
    raise ParameterError({"date_mode": f"不支持的日期模式: {mode}"})


_DATE_DEF = ParameterDef("value", "日期", "date", required=True)


# ---- 共享参数定义（GUI 与 CLI 唯一来源） ----

COMMON_RUN_PARAMETERS: tuple[ParameterDef, ...] = (
    ParameterDef(
        "limit",
        "最大处理数量",
        "integer",
        default=None,
        minimum=1,
        help="留空表示不限制本次处理条数",
        placeholder="不限制",
    ),
    ParameterDef(
        "headless",
        "无头浏览器模式",
        "boolean",
        default=True,
        help="开启后在后台运行浏览器；关闭后显示浏览器窗口",
    ),
    ParameterDef(
        "dry_run",
        "模拟运行",
        "boolean",
        default=False,
        help="只读执行，不下单、不上传、不回写、不删除、不发通知",
    ),
    ParameterDef(
        "notify",
        "飞书结果通知",
        "boolean",
        default=True,
        help="关闭后本次运行不发送飞书结果卡片",
    ),
)

DAILY_PARAMETERS: tuple[ParameterDef, ...] = (
    ParameterDef(
        "date_mode",
        "需求范围",
        "select",
        default="all",
        choices=(
            ("all", "全部待处理需求"),
            ("today", "今天"),
            ("yesterday", "昨天"),
            ("last7", "最近7天"),
            ("custom", "自定义日期范围"),
        ),
        help="按需求提交日期筛选；相对日期在每次执行时按北京时间动态计算",
    ),
    ParameterDef(
        "start_date",
        "开始日期",
        "date",
        default=None,
        condition="date_mode == 'custom'",
        help="包含当天（北京时间）",
    ),
    ParameterDef(
        "end_date",
        "结束日期",
        "date",
        default=None,
        condition="date_mode == 'custom'",
        help="包含当天（北京时间）",
    ),
    *COMMON_RUN_PARAMETERS,
)

MONTHLY_PARAMETERS: tuple[ParameterDef, ...] = COMMON_RUN_PARAMETERS


def system_parameter_values(settings: Any) -> dict[str, Any]:
    """从系统配置读取可作为任务参数默认来源的值（低于任务保存参数）。"""
    return {
        "headless": bool(getattr(settings, "headless", True)),
        "notify": bool(getattr(settings, "notify_enabled", True)),
    }


def _iso_date(value: str) -> datetime.date:
    coerced = coerce_value(_DATE_DEF, value)
    assert isinstance(coerced, datetime.date)
    return coerced


def _iso_time(value: str) -> str:
    return str(coerce_value(ParameterDef("value", "时间", "time"), value))


def add_parameter_arguments(parser: Any, definitions: Sequence[ParameterDef]) -> None:
    """按参数定义生成 CLI 选项，保持 argv 与定义同步。"""
    for defn in definitions:
        flag = "--" + defn.name.replace("_", "-")
        help_text = defn.help or defn.label
        if defn.type == "boolean":
            if defn.name == "headless":
                parser.add_argument(
                    "--headless",
                    dest="headless",
                    action="store_true",
                    default=None,
                    help="无头模式：后台运行浏览器",
                )
                parser.add_argument(
                    "--headful",
                    dest="headless",
                    action="store_false",
                    default=None,
                    help="有头模式：显示浏览器窗口（便于调试）",
                )
            elif defn.name == "notify":
                parser.add_argument(
                    "--notify",
                    dest="notify",
                    action="store_true",
                    default=None,
                    help="本次运行发送飞书结果通知",
                )
                parser.add_argument(
                    "--no-notify",
                    dest="notify",
                    action="store_false",
                    default=None,
                    help="本次运行不发送飞书结果通知",
                )
            else:
                parser.add_argument(
                    flag,
                    dest=defn.name,
                    action="store_true",
                    default=None,
                    help=help_text,
                )
                parser.add_argument(
                    "--no-" + defn.name.replace("_", "-"),
                    dest=defn.name,
                    action="store_false",
                    default=None,
                    help=argparse.SUPPRESS,
                )
        elif defn.type == "integer":
            parser.add_argument(
                flag, dest=defn.name, type=int, default=None, help=help_text
            )
        elif defn.type == "date":
            parser.add_argument(
                flag, dest=defn.name, type=_iso_date, default=None, help=help_text
            )
        elif defn.type == "time":
            parser.add_argument(
                flag, dest=defn.name, type=_iso_time, default=None, help=help_text
            )
        elif defn.type == "select":
            parser.add_argument(
                flag,
                dest=defn.name,
                choices=[choice[0] for choice in defn.choices],
                default=None,
                help=help_text,
            )
        else:
            parser.add_argument(flag, dest=defn.name, default=None, help=help_text)


def parameters_from_namespace(
    definitions: Sequence[ParameterDef], namespace: Any
) -> dict[str, Any]:
    """从 argparse 结果提取显式提供的参数（未提供的保持 None 以继承保存配置）。"""
    return {
        defn.name: getattr(namespace, defn.name)
        for defn in definitions
        if getattr(namespace, defn.name, None) is not None
    }


def parameters_to_argv(
    definitions: Sequence[ParameterDef], values: Mapping[str, Any]
) -> list[str]:
    """把参数值转换为可直接追加到 CLI 的 argv（供 GUI 子进程复用 CLI 入口）。"""
    argv: list[str] = []
    for defn in definitions:
        value = values.get(defn.name)
        if value is None or (
            defn.type in ("string", "file", "directory", "time") and value == ""
        ):
            continue
        flag = "--" + defn.name.replace("_", "-")
        if defn.type == "boolean":
            if defn.name == "headless":
                if not value:
                    argv.append("--headful")
            elif defn.name == "notify":
                if not value:
                    argv.append("--no-notify")
            elif value:
                argv.append(flag)
            else:
                argv.append("--no-" + defn.name.replace("_", "-"))
        elif defn.type == "date":
            argv.extend(
                [
                    flag,
                    value.isoformat()
                    if isinstance(value, datetime.date)
                    else str(value),
                ]
            )
        else:
            argv.extend([flag, str(value)])
    return argv
