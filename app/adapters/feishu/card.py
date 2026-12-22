"""通用飞书 Interactive Card 2.0 构建：标题、状态色、字段、按钮与北京时间。

不依赖具体业务模块，可供其他自动化业务复用。
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import quote, urlparse

BEIJING_TZ = dt.timezone(dt.timedelta(hours=8))


class CardStatus(StrEnum):
    """卡片状态：映射到飞书原生标题栏颜色。"""

    SUCCESS = "success"
    FAILED = "failed"
    REVIEW = "review"
    INFO = "info"


STATUS_TEMPLATES: dict[CardStatus, str] = {
    CardStatus.SUCCESS: "green",
    CardStatus.FAILED: "red",
    CardStatus.REVIEW: "orange",
    CardStatus.INFO: "blue",
}


@dataclass(frozen=True)
class CardField:
    """字段行：字段名称加粗、字段值正常显示。"""

    label: str
    value: str


@dataclass(frozen=True)
class CardLinkItem:
    """完成清单条目：文本可带有效链接（如标准知识库地址）。"""

    text: str
    url: str = ""


@dataclass(frozen=True)
class CardButton:
    """底部跳转按钮；primary 对应飞书主按钮，否则为次按钮。"""

    text: str
    url: str
    primary: bool = False


@dataclass(frozen=True)
class CardSpec:
    """一张业务结果卡片的内容描述。"""

    business: str
    result: str
    status: CardStatus
    fields: tuple[CardField, ...] = ()
    items: tuple[CardLinkItem, ...] = ()
    buttons: tuple[CardButton, ...] = ()
    timestamp: dt.datetime | str | None = None


_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9._-]{4,}\b")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+\S+")
_SECRET_KV_RE = re.compile(
    r"(?i)(access_token|refresh_token|app_secret|appsecret|api_key|apikey|"
    r"webhook|token|cookie|secret|password|authorization)\s*[:=]\s*\S+"
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MARKDOWN_ESCAPES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "*": "&#42;",
    "_": "&#95;",
    "~": "&#126;",
    "`": "&#96;",
    "[": "&#91;",
    "]": "&#93;",
    "|": "&#124;",
    "#": "&#35;",
}


def sanitize_dynamic_text(value: object, max_length: int | None = None) -> str:
    """清理动态文本：去控制字符、隐藏链接/密钥样片段、限制长度。"""
    text = "" if value is None else str(value)
    text = _CONTROL_RE.sub(" ", text)
    text = _URL_RE.sub("[链接已隐藏]", text)
    text = _SK_RE.sub("[已隐藏]", text)
    text = _BEARER_RE.sub("Bearer [已隐藏]", text)
    text = _SECRET_KV_RE.sub(lambda m: f"{m.group(1)}=[已隐藏]", text)
    text = re.sub(r"\s+", " ", text).strip()
    if max_length is not None and len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def escape_markdown(value: object, max_length: int | None = None) -> str:
    """把动态值转义为飞书 Markdown 安全文本（HTML 实体转义）。"""
    text = sanitize_dynamic_text(value, max_length)
    return "".join(_MARKDOWN_ESCAPES.get(ch, ch) for ch in text)


def format_beijing_time(value: dt.datetime | str | None = None) -> str:
    """格式化为北京时间 YYYY-MM-DD HH:mm:ss；无时区输入按北京时间处理。"""
    if value is None or value == "":
        moment = dt.datetime.now(BEIJING_TZ)
    elif isinstance(value, str):
        try:
            moment = dt.datetime.fromisoformat(value.strip())
        except ValueError:
            try:
                moment = dt.datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                moment = dt.datetime.now(BEIJING_TZ)
    else:
        moment = value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=BEIJING_TZ)
    else:
        moment = moment.astimezone(BEIJING_TZ)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def is_valid_url(url: object) -> bool:
    """仅接受 http/https 绝对 URL，非法/空链接不生成按钮。"""
    text = "" if url is None else str(url).strip()
    if not text:
        return False
    try:
        parsed = urlparse(text)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    return "/bot/v2/hook/" not in parsed.path


def _plain_text(value: object) -> str:
    return re.sub(r"\s+", " ", _CONTROL_RE.sub(" ", str(value or ""))).strip()


def _field_element(fields: tuple[CardField, ...]) -> dict | None:
    lines: list[str] = []
    for field in fields:
        if not str(field.value or "").strip():
            continue
        label = escape_markdown(field.label)
        value = escape_markdown(field.value)
        if not label or not value:
            continue
        lines.append(f"**{label}**：{value}")
    if not lines:
        return None
    return {"tag": "markdown", "content": "\n".join(lines)}


def _link_list_element(items: tuple[CardLinkItem, ...]) -> dict | None:
    lines: list[str] = []
    for item in items:
        text = escape_markdown(item.text)
        if not text:
            continue
        url = str(item.url or "").strip()
        if is_valid_url(url):
            safe_url = quote(url, safe=":/?&=#%.-_+")
            lines.append(f"- [{text}]({safe_url})")
        else:
            lines.append(f"- {text}")
    if not lines:
        return None
    return {"tag": "markdown", "content": "\n".join(lines)}


def _button_elements(buttons: tuple[CardButton, ...]) -> list[dict]:
    elements: list[dict] = []
    for button in buttons:
        if not is_valid_url(button.url):
            continue
        label = _plain_text(button.text)
        if not label:
            continue
        url = str(button.url).strip()
        elements.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": label},
                "type": "primary" if button.primary else "default",
                "behaviors": [
                    {
                        "type": "open_url",
                        "default_url": url,
                        "pc_url": url,
                        "ios_url": url,
                        "android_url": url,
                    }
                ],
            }
        )
    return elements


def build_card(spec: CardSpec) -> dict:
    """构建飞书卡片 JSON 2.0 对象（作为消息体 card 字段）。"""
    title = f"{_plain_text(spec.business)}｜{_plain_text(spec.result)}"
    elements: list[dict] = []
    field_element = _field_element(spec.fields)
    if field_element is not None:
        elements.append(field_element)
    link_element = _link_list_element(spec.items)
    if link_element is not None:
        elements.append(link_element)

    button_elements = _button_elements(spec.buttons)
    footer = {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
            "tag": "plain_text",
            "content": f"北京时间 {format_beijing_time(spec.timestamp)}",
            "text_size": "notation",
        },
    }
    if elements and (button_elements or footer):
        elements.append({"tag": "hr", "margin": "4px 0px 4px 0px"})
    if len(button_elements) > 1:
        elements.append(
            {
                "tag": "column_set",
                "flex_mode": "flow",
                "horizontal_spacing": "8px",
                "horizontal_align": "left",
                "columns": [
                    {"tag": "column", "width": "auto", "elements": [button]}
                    for button in button_elements
                ],
            }
        )
    elif button_elements:
        elements.extend(button_elements)
    elements.append(footer)

    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": STATUS_TEMPLATES[spec.status],
        },
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 12px 12px",
            "vertical_spacing": "8px",
            "elements": elements,
        },
    }
