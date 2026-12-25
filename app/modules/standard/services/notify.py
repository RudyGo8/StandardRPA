"""日常/月度标准查新通知：统一转换为飞书 Interactive Card 并返回发送结果。"""

from __future__ import annotations

import datetime
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.adapters.feishu.card import (
    CardButton,
    CardField,
    CardLinkItem,
    CardSpec,
    CardStatus,
    build_card,
    format_beijing_time,
    is_valid_url,
    sanitize_dynamic_text,
)
from app.adapters.feishu.message import MessageClient
from app.core.errors import (
    LoginError,
    NoDownloadableFileError,
    OutcomeUnknownError,
    RecordNotFoundError,
)
from app.core.logger import get_logger
from app.modules.standard.models import SendOutcome

log = get_logger(__name__)

BUSINESS_DAILY = "日常标准检索"
BUSINESS_MONTHLY = "月度标准查新"
RESULT_SUCCESS = "查新成功"
RESULT_FAILED = "处理失败"
RESULT_REVIEW = "待人工处理"
RESULT_NO_DEMANDS = "无新增需求"

REASON_MULTIPLE = "检索到多个匹配结果"
REASON_NOT_FOUND = "未检索到代替标准"
REASON_NO_FILE = "标准无可下载文件"
REASON_EMPTY_REPLACEMENT = "代替标准号为空"
REASON_LOGIN = "登录失败"
REASON_DAILY_NOT_FOUND = "未检索到标准"
REASON_RECORD_NOT_FOUND = "未找到对应索取记录"
REASON_PROCESS = "处理失败"
REASON_PROCESS_UNEXPECTED = "处理异常"
RESULT_ARCHIVED = "已上传知识库"
RESULT_COMPLETED = "检索完成，已上传知识库"
NO_DEMANDS_TEXT = "当前暂无待处理的标准查新需求"

MAX_REASON_LENGTH = 160
MAX_NAME_LENGTH = 200


@dataclass(frozen=True)
class DailyCompletedItem:
    """日常查新批量成功卡片中的一条完成标准。"""

    std_no: str
    std_name: str = ""
    wiki_url: str = ""


@dataclass(frozen=True)
class MonthlyCompletedItem:
    """月度查新批量成功卡片中的一条完成记录。"""

    source_std_no: str
    replacement_std_no: str
    wiki_url: str = ""


def _single_wiki_url(urls: Sequence[str]) -> str:
    """仅当所有有效知识库链接一致时返回该链接，用于生成单个查看知识库按钮。"""
    valid = {url.strip() for url in urls if is_valid_url(url)}
    return next(iter(valid)) if len(valid) == 1 else ""


@dataclass(frozen=True)
class _QueuedAlert:
    """聚合模式下暂存的一条告警：保留单条卡片与合并展示文本。"""

    spec: CardSpec
    text: str
    wiki_url: str = ""


def _daily_entry(std_no: str, reason: str) -> str:
    """日常告警合并条目：标准编号｜原因；编号为空时只显示原因。"""
    std = _std_no(std_no)
    return f"{std}｜{reason}" if std else reason


def _monthly_entry(source_std_no: str, replacement_std_no: str, reason: str) -> str:
    """月度告警合并条目：源标准号 → 代替标准号｜原因；缺项自动省略。"""
    source = _std_no(source_std_no)
    replacement = _std_no(replacement_std_no)
    if source and replacement:
        pair = f"{source} → {replacement}"
    else:
        pair = source or replacement
    return f"{pair}｜{reason}" if pair else reason


_UNSAFE_DETAIL_RE = re.compile(
    r"(?i)(<|>|\{|\}|\[|\]|//|xpath|selector|css\s*[:=]|traceback|exception|"
    r"token|cookie|secret|webhook|bearer|sk-|code\s*=|https?|class\s*=)"
)


def _std_no(value: str) -> str:
    """标准编号保持完整，不做截断。"""
    return str(value or "").strip()


def _limited_text(value: str, max_length: int = MAX_NAME_LENGTH) -> str:
    return sanitize_dynamic_text(value, max_length)


def _reason_text(value: str, max_length: int = MAX_REASON_LENGTH) -> str:
    return sanitize_dynamic_text(value, max_length)


def _stage_category(stage: str, monthly: bool) -> str:
    if stage in ("ordering", "ordered"):
        return "下单失败"
    if stage == "downloading":
        return "下载失败"
    if stage in ("downloaded", "archiving"):
        return "知识库归档失败"
    if stage in ("archived", "writing", "written"):
        return "飞书检索表回写失败"
    if stage in ("deleting", "deleted"):
        return "旧托管记录删除失败"
    return REASON_PROCESS


def _is_safe_detail(text: str) -> bool:
    compact = text.strip()
    if not compact or len(compact) > 80:
        return False
    if not re.search(r"[\u4e00-\u9fff]", compact):
        return False
    if "\n" in compact or "\r" in compact or "\t" in compact:
        return False
    return not _UNSAFE_DETAIL_RE.search(compact)


def describe_failure(
    exc: Exception,
    *,
    stage: str = "",
    monthly: bool = False,
    include_detail: bool = True,
) -> str:
    """把底层异常转换为用户可读且脱敏的失败原因。"""
    if isinstance(exc, LoginError):
        return REASON_LOGIN
    if isinstance(exc, NoDownloadableFileError):
        return REASON_NO_FILE
    if isinstance(exc, RecordNotFoundError):
        return REASON_NOT_FOUND if monthly else REASON_RECORD_NOT_FOUND

    message = str(exc or "")
    if "托管标准管理中未找到源标准" in message:
        return "托管标准管理中未找到源标准"
    if "标准页数为 0" in message or "等待「索取下载」" in message:
        return REASON_NO_FILE
    if "PDF 超过 20MB" in message:
        return "PDF 超过 20MB，暂不支持自动上传"
    if "文件不是有效的 PDF" in message:
        return "文件不是有效的 PDF"
    if "缺少本地 PDF 文件" in message:
        return REASON_NO_FILE
    if "等待知识库迁移结果超时" in message or "迁移结果" in message:
        return "知识库归档失败"
    if "登录失败" in message:
        return REASON_LOGIN

    category = _stage_category(stage, monthly)
    if category != REASON_PROCESS:
        return category
    if "托管标准管理" in message or "删除托管" in message:
        return "旧托管记录删除失败"
    if any(word in message for word in ("知识库", "上传", "迁移", "归档")):
        return "知识库归档失败"
    if "回写" in message or "检索表" in message:
        return "飞书检索表回写失败"
    if "下载" in message or "索取下载" in message:
        return "下载失败"
    if any(word in message for word in ("下单", "托管", "购物车", "结算", "索取")):
        return "下单失败"
    if include_detail and _is_safe_detail(message):
        return _reason_text(message)
    return REASON_PROCESS if include_detail else REASON_PROCESS_UNEXPECTED


def describe_review_reason(reason: str, *, stage: str = "") -> str:
    """把待人工核验原因转换为受控的用户可读文案。"""
    message = str(reason or "")
    if "未找到对应索取记录" in message:
        return "下单结果未确认，未找到对应索取记录"
    if "下单" in message:
        return "下单结果未确认"
    if any(word in message for word in ("归档", "上传", "移动", "文件夹", "节点")):
        return "知识库归档结果未确认"
    if "回写" in message or "检索表" in message:
        return "飞书检索表结果未确认"
    if "删除" in message or "托管" in message:
        return "旧托管记录删除结果未确认"
    category = _stage_category(stage, monthly=False)
    if category == "下单失败":
        return "下单结果未确认"
    if category == "下载失败":
        return "下载结果未确认"
    if category == "知识库归档失败":
        return "知识库归档结果未确认"
    if category == "飞书检索表回写失败":
        return "飞书检索表结果未确认"
    if category == "旧托管记录删除失败":
        return "旧托管记录删除结果未确认"
    return "操作结果未确认"


class NotificationService:
    """统一封装业务通知卡片，返回发送结果（sent/failed/unknown/skipped）。"""

    def __init__(
        self,
        message: MessageClient,
        *,
        dry_run: bool = False,
        enabled: bool = True,
        demand_table_url: str = "",
        library_table_url: str = "",
    ) -> None:
        self._message = message
        self._dry_run = dry_run
        self._enabled = enabled
        self._demand_table_url = demand_table_url
        self._library_table_url = library_table_url
        self._batching_alerts = False
        self._alert_batch: dict[tuple[str, str], list[_QueuedAlert]] = {}

    @property
    def enabled(self) -> bool:
        """本次运行是否允许发送飞书通知（与 dry-run 独立）。"""
        return self._enabled

    def begin_alert_batch(self) -> None:
        """开启告警聚合：同业务同结果（待人工处理/处理失败）的卡片在 flush 时合并。"""
        self._batching_alerts = True
        self._alert_batch.clear()

    def flush_alert_batch(self) -> None:
        """发送本轮聚合告警：每类仅一条时保持原单条卡片，多条合并为一张。"""
        queued = self._alert_batch
        self._alert_batch = {}
        self._batching_alerts = False
        for (business, result), entries in queued.items():
            if not entries:
                continue
            if len(entries) == 1:
                self._send(entries[0].spec)
            else:
                self._send(self._merged_alert_spec(business, result, entries))

    def _send_alert(
        self, spec: CardSpec, text: str, *, wiki_url: str = ""
    ) -> SendOutcome:
        """发送单条告警；聚合模式下暂存，由 flush_alert_batch 统一发送。"""
        if self._batching_alerts:
            key = (spec.business, spec.result)
            self._alert_batch.setdefault(key, []).append(
                _QueuedAlert(spec=spec, text=text, wiki_url=wiki_url)
            )
            return SendOutcome.SKIPPED
        return self._send(spec)

    def _merged_alert_spec(
        self, business: str, result: str, entries: list[_QueuedAlert]
    ) -> CardSpec:
        """把同类多条告警合并为一张卡片：汇总行加逐条编号与原因清单。"""
        monthly = business == BUSINESS_MONTHLY
        if result == RESULT_REVIEW:
            status = CardStatus.REVIEW
            summary = f"本次共 {len(entries)} 条标准待人工处理"
        else:
            status = CardStatus.FAILED
            summary = f"本次共 {len(entries)} 条标准处理失败"
        if monthly:
            buttons = self._buttons(
                table_url=self._library_table_url, table_label="查看标准检索表"
            )
        else:
            buttons = self._buttons(
                table_url=self._demand_table_url, table_label="查看需求表"
            )
        items: list[CardLinkItem] = []
        for entry in entries:
            text = entry.text
            if is_valid_url(entry.wiki_url):
                text = f"{text}（已上传知识库）"
            items.append(CardLinkItem(text=text, url=entry.wiki_url))
        return CardSpec(
            business=business,
            result=result,
            status=status,
            fields=(CardField("处理结果", summary),),
            items=tuple(items),
            buttons=buttons,
            timestamp=entries[-1].spec.timestamp,
        )

    def _send(self, spec: CardSpec) -> SendOutcome:
        summary = f"{spec.business}｜{spec.result}"
        if self._dry_run:
            log.info("[dry-run] 不发送飞书卡片: %s", summary)
            return SendOutcome.SKIPPED
        if not self._enabled:
            log.info("飞书结果通知已关闭，不发送卡片: %s", summary)
            return SendOutcome.SKIPPED
        try:
            card = build_card(spec)
            self._message.send_card(card)
            return SendOutcome.SENT
        except OutcomeUnknownError:
            log.warning("飞书卡片通知发送结果未知: %s", summary, exc_info=True)
            return SendOutcome.UNKNOWN
        except Exception:
            log.warning("飞书卡片通知发送失败: %s", summary, exc_info=True)
            return SendOutcome.FAILED

    def _buttons(
        self,
        *,
        wiki_url: str = "",
        table_url: str = "",
        table_label: str = "",
    ) -> tuple[CardButton, ...]:
        buttons: list[CardButton] = []
        if is_valid_url(wiki_url):
            buttons.append(CardButton("查看知识库", wiki_url, primary=True))
        if is_valid_url(table_url) and table_label:
            buttons.append(CardButton(table_label, table_url, primary=False))
        return tuple(buttons)

    # ---- 日常查新 ----

    def no_demands(self, now: datetime.datetime) -> SendOutcome:
        return self._send(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_NO_DEMANDS,
                status=CardStatus.INFO,
                fields=(CardField("检查结果", NO_DEMANDS_TEXT),),
                timestamp=now,
            )
        )

    def empty_std_no(
        self,
        created: datetime.datetime,
        *,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        stamp = format_beijing_time(created)
        return self._send_alert(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=(
                    CardField("异常原因", "标准编号为空"),
                    CardField("提交时间", stamp),
                ),
                buttons=self._buttons(
                    table_url=self._demand_table_url, table_label="查看需求表"
                ),
                timestamp=timestamp,
            ),
            f"标准编号为空（提交时间 {stamp}）",
        )

    def not_found(
        self,
        std_no: str,
        *,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        return self._send_alert(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=(
                    CardField("标准编号", _std_no(std_no)),
                    CardField("异常原因", REASON_DAILY_NOT_FOUND),
                ),
                buttons=self._buttons(
                    table_url=self._demand_table_url, table_label="查看需求表"
                ),
                timestamp=timestamp,
            ),
            _daily_entry(std_no, REASON_DAILY_NOT_FOUND),
        )

    def multiple(
        self,
        std_no: str,
        *,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        return self._send_alert(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=(
                    CardField("标准编号", _std_no(std_no)),
                    CardField("异常原因", REASON_MULTIPLE),
                ),
                buttons=self._buttons(
                    table_url=self._demand_table_url, table_label="查看需求表"
                ),
                timestamp=timestamp,
            ),
            _daily_entry(std_no, REASON_MULTIPLE),
        )

    def unexpected_service(
        self,
        std_no: str,
        *,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        return self._send_alert(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=(
                    CardField("标准编号", _std_no(std_no)),
                    CardField("异常原因", "下单结果未确认，点击服务后未出现预期提示"),
                ),
                buttons=self._buttons(
                    table_url=self._demand_table_url, table_label="查看需求表"
                ),
                timestamp=timestamp,
            ),
            _daily_entry(std_no, "下单结果未确认，点击服务后未出现预期提示"),
        )

    def failed(
        self,
        std_no: str,
        exc: Exception,
        *,
        stage: str = "",
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        reason = describe_failure(exc, stage=stage)
        fields = [
            CardField("标准编号", _std_no(std_no)),
            CardField("失败原因", reason),
        ]
        if is_valid_url(wiki_url):
            fields.append(CardField("处理结果", RESULT_ARCHIVED))
        return self._send_alert(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_FAILED,
                status=CardStatus.FAILED,
                fields=tuple(fields),
                buttons=self._buttons(
                    wiki_url=wiki_url,
                    table_url=self._demand_table_url,
                    table_label="查看需求表",
                ),
                timestamp=timestamp,
            ),
            _daily_entry(std_no, reason),
            wiki_url=wiki_url,
        )

    def failed_unexpected(
        self,
        std_no: str,
        exc: Exception,
        *,
        stage: str = "",
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        reason = describe_failure(exc, stage=stage, include_detail=False)
        fields = [
            CardField("标准编号", _std_no(std_no)),
            CardField("失败原因", reason),
        ]
        if is_valid_url(wiki_url):
            fields.append(CardField("处理结果", RESULT_ARCHIVED))
        return self._send_alert(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_FAILED,
                status=CardStatus.FAILED,
                fields=tuple(fields),
                buttons=self._buttons(
                    wiki_url=wiki_url,
                    table_url=self._demand_table_url,
                    table_label="查看需求表",
                ),
                timestamp=timestamp,
            ),
            _daily_entry(std_no, reason),
            wiki_url=wiki_url,
        )

    def needs_review(
        self,
        std_no: str,
        reason: str,
        *,
        stage: str = "",
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        reason_text = describe_review_reason(reason, stage=stage)
        fields = [
            CardField("标准编号", _std_no(std_no)),
            CardField("异常原因", reason_text),
        ]
        if is_valid_url(wiki_url):
            fields.append(CardField("处理结果", RESULT_ARCHIVED))
        return self._send_alert(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=tuple(fields),
                buttons=self._buttons(
                    wiki_url=wiki_url,
                    table_url=self._demand_table_url,
                    table_label="查看需求表",
                ),
                timestamp=timestamp,
            ),
            _daily_entry(std_no, reason_text),
            wiki_url=wiki_url,
        )

    def completed(
        self,
        std_no: str,
        *,
        std_name: str = "",
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        fields = [CardField("标准编号", _std_no(std_no))]
        if str(std_name or "").strip():
            fields.append(CardField("标准名称", _limited_text(std_name)))
        fields.append(CardField("处理结果", RESULT_COMPLETED))
        return self._send(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_SUCCESS,
                status=CardStatus.SUCCESS,
                fields=tuple(fields),
                buttons=self._buttons(
                    wiki_url=wiki_url,
                    table_url=self._demand_table_url,
                    table_label="查看需求表",
                ),
                timestamp=timestamp,
            )
        )

    def completed_batch(
        self,
        items: Sequence[DailyCompletedItem],
        *,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        """一次运行的多个成功标准合并为一张绿色成功卡片。"""
        entries = list(items)
        if not entries:
            return SendOutcome.SKIPPED
        link_items: list[CardLinkItem] = []
        for entry in entries:
            std_no = _std_no(entry.std_no)
            text = std_no
            if str(entry.std_name or "").strip():
                text = f"{text}｜{_limited_text(entry.std_name)}"
            link_items.append(CardLinkItem(text=text, url=entry.wiki_url))
        return self._send(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_SUCCESS,
                status=CardStatus.SUCCESS,
                fields=(
                    CardField(
                        "处理结果",
                        f"本次完成 {len(entries)} 条标准，已上传知识库",
                    ),
                ),
                items=tuple(link_items),
                buttons=self._buttons(
                    wiki_url=_single_wiki_url([entry.wiki_url for entry in entries]),
                    table_url=self._demand_table_url,
                    table_label="查看需求表",
                ),
                timestamp=timestamp,
            )
        )

    def login_failed(
        self, *, timestamp: datetime.datetime | str | None = None
    ) -> SendOutcome:
        return self._send(
            CardSpec(
                business=BUSINESS_DAILY,
                result=RESULT_FAILED,
                status=CardStatus.FAILED,
                fields=(CardField("失败原因", REASON_LOGIN),),
                buttons=self._buttons(
                    table_url=self._demand_table_url, table_label="查看需求表"
                ),
                timestamp=timestamp,
            )
        )

    # ---- 月度查新 ----

    def monthly_login_failed(
        self, *, timestamp: datetime.datetime | str | None = None
    ) -> SendOutcome:
        return self._send(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_FAILED,
                status=CardStatus.FAILED,
                fields=(CardField("失败原因", REASON_LOGIN),),
                buttons=self._buttons(
                    table_url=self._library_table_url, table_label="查看标准检索表"
                ),
                timestamp=timestamp,
            )
        )

    def monthly_empty_replacement(
        self,
        source_std_no: str,
        *,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        return self._send_alert(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=(
                    CardField("源标准号", _std_no(source_std_no)),
                    CardField("异常原因", REASON_EMPTY_REPLACEMENT),
                ),
                buttons=self._buttons(
                    table_url=self._library_table_url, table_label="查看标准检索表"
                ),
                timestamp=timestamp,
            ),
            _monthly_entry(source_std_no, "", REASON_EMPTY_REPLACEMENT),
        )

    def monthly_multiple(
        self,
        replacement_std_no: str,
        *,
        source_std_no: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        fields = [
            CardField("源标准号", _std_no(source_std_no)),
            CardField("代替标准号", _std_no(replacement_std_no)),
            CardField("异常原因", REASON_MULTIPLE),
        ]
        return self._send_alert(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=tuple(fields),
                buttons=self._buttons(
                    table_url=self._library_table_url, table_label="查看标准检索表"
                ),
                timestamp=timestamp,
            ),
            _monthly_entry(source_std_no, replacement_std_no, REASON_MULTIPLE),
        )

    def monthly_not_found(
        self,
        source_std_no: str,
        replacement_std_no: str,
        *,
        reason: str = REASON_NOT_FOUND,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        reason_text = _reason_text(reason)
        fields = [
            CardField("源标准号", _std_no(source_std_no)),
            CardField("代替标准号", _std_no(replacement_std_no)),
            CardField("异常原因", reason_text),
        ]
        return self._send_alert(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=tuple(fields),
                buttons=self._buttons(
                    table_url=self._library_table_url, table_label="查看标准检索表"
                ),
                timestamp=timestamp,
            ),
            _monthly_entry(source_std_no, replacement_std_no, reason_text),
        )

    def monthly_unexpected_service(
        self,
        replacement_std_no: str,
        *,
        source_std_no: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        fields = [
            CardField("源标准号", _std_no(source_std_no)),
            CardField("代替标准号", _std_no(replacement_std_no)),
            CardField("异常原因", "下单结果未确认，点击服务后未出现预期提示"),
        ]
        return self._send_alert(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=tuple(fields),
                buttons=self._buttons(
                    table_url=self._library_table_url, table_label="查看标准检索表"
                ),
                timestamp=timestamp,
            ),
            _monthly_entry(
                source_std_no,
                replacement_std_no,
                "下单结果未确认，点击服务后未出现预期提示",
            ),
        )

    def _monthly_failure_card(
        self,
        source_std_no: str,
        replacement_std_no: str,
        exc: Exception,
        *,
        stage: str,
        wiki_url: str,
        timestamp: datetime.datetime | str | None,
        include_detail: bool,
    ) -> SendOutcome:
        reason = describe_failure(
            exc, stage=stage, monthly=True, include_detail=include_detail
        )
        fields = [
            CardField("源标准号", _std_no(source_std_no)),
            CardField("代替标准号", _std_no(replacement_std_no)),
            CardField("失败原因", reason),
        ]
        if is_valid_url(wiki_url):
            fields.append(CardField("处理结果", RESULT_ARCHIVED))
        return self._send_alert(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_FAILED,
                status=CardStatus.FAILED,
                fields=tuple(fields),
                buttons=self._buttons(
                    wiki_url=wiki_url,
                    table_url=self._library_table_url,
                    table_label="查看标准检索表",
                ),
                timestamp=timestamp,
            ),
            _monthly_entry(source_std_no, replacement_std_no, reason),
            wiki_url=wiki_url,
        )

    def monthly_failed(
        self,
        source_std_no: str,
        replacement_std_no: str,
        exc: Exception,
        *,
        stage: str = "",
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        return self._monthly_failure_card(
            source_std_no,
            replacement_std_no,
            exc,
            stage=stage,
            wiki_url=wiki_url,
            timestamp=timestamp,
            include_detail=True,
        )

    def monthly_failed_unexpected(
        self,
        source_std_no: str,
        replacement_std_no: str,
        exc: Exception,
        *,
        stage: str = "",
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        return self._monthly_failure_card(
            source_std_no,
            replacement_std_no,
            exc,
            stage=stage,
            wiki_url=wiki_url,
            timestamp=timestamp,
            include_detail=False,
        )

    def monthly_needs_review(
        self,
        source_std_no: str,
        replacement_std_no: str,
        reason: str,
        *,
        stage: str = "",
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        reason_text = describe_review_reason(reason, stage=stage)
        fields = [
            CardField("源标准号", _std_no(source_std_no)),
            CardField("代替标准号", _std_no(replacement_std_no)),
            CardField("异常原因", reason_text),
        ]
        if is_valid_url(wiki_url):
            fields.append(CardField("处理结果", RESULT_ARCHIVED))
        return self._send_alert(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_REVIEW,
                status=CardStatus.REVIEW,
                fields=tuple(fields),
                buttons=self._buttons(
                    wiki_url=wiki_url,
                    table_url=self._library_table_url,
                    table_label="查看标准检索表",
                ),
                timestamp=timestamp,
            ),
            _monthly_entry(source_std_no, replacement_std_no, reason_text),
            wiki_url=wiki_url,
        )

    def monthly_completed(
        self,
        source_std_no: str,
        replacement_std_no: str,
        *,
        wiki_url: str = "",
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        return self._send(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_SUCCESS,
                status=CardStatus.SUCCESS,
                fields=(
                    CardField("源标准号", _std_no(source_std_no)),
                    CardField("代替标准号", _std_no(replacement_std_no)),
                    CardField("处理结果", RESULT_COMPLETED),
                ),
                buttons=self._buttons(
                    wiki_url=wiki_url,
                    table_url=self._library_table_url,
                    table_label="查看标准检索表",
                ),
                timestamp=timestamp,
            )
        )

    def monthly_completed_batch(
        self,
        items: Sequence[MonthlyCompletedItem],
        *,
        timestamp: datetime.datetime | str | None = None,
    ) -> SendOutcome:
        """一次运行的多个月度成功记录合并为一张绿色成功卡片。"""
        entries = list(items)
        if not entries:
            return SendOutcome.SKIPPED
        link_items: list[CardLinkItem] = []
        for entry in entries:
            source = _std_no(entry.source_std_no)
            replacement = _std_no(entry.replacement_std_no)
            text = f"{source} → {replacement}" if replacement else source
            link_items.append(CardLinkItem(text=text, url=entry.wiki_url))
        return self._send(
            CardSpec(
                business=BUSINESS_MONTHLY,
                result=RESULT_SUCCESS,
                status=CardStatus.SUCCESS,
                fields=(
                    CardField(
                        "处理结果",
                        f"本次完成 {len(entries)} 条标准，已上传知识库",
                    ),
                ),
                items=tuple(link_items),
                buttons=self._buttons(
                    wiki_url=_single_wiki_url([entry.wiki_url for entry in entries]),
                    table_url=self._library_table_url,
                    table_label="查看标准检索表",
                ),
                timestamp=timestamp,
            )
        )
