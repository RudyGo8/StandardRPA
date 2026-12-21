"""日常查新：飞书需求 → 登录 → 检索 → 下单 → 下载 PDF → 归档知识库 → 回写需求表/标准检索表。"""

from __future__ import annotations

from datetime import datetime

from playwright.sync_api import Error as PlaywrightError

from app.core.config import settings
from app.core.errors import BusinessError
from app.core.lock import run_lock
from app.core.logger import get_logger
from app.pages.cart import CartPage
from app.pages.detail import DetailPage
from app.pages.search import SearchPage
from app.services.browser import BrowserSession
from app.services.feishu import Demand, FeishuClient

log = get_logger(__name__)

# dry-run 下不向飞书发任何消息，避免调试时刷群
_DRY_RUN = False


def run_daily(dry_run: bool = False, headless: bool | None = None) -> int:
    global _DRY_RUN
    _DRY_RUN = dry_run
    log.info("日常查新开始 dry_run=%s", dry_run)
    with run_lock("daily"), FeishuClient() as feishu:
        demands = feishu.pending_demands()
        if not demands:
            _alert(
                feishu,
                f"日常外部国行标准{datetime.now():%Y-%m-%d %H:%M}已审查，无新标准需求出现！",
            )
            log.info("无待处理需求，结束")
            return 0

        log.info("待处理需求 %d 条", len(demands))
        stats = {"ok": 0, "fail": 0, "skip": 0}
        with BrowserSession(headless) as session:
            session.ensure_logged_in()
            search = SearchPage(session.page)
            cart = CartPage(session.page)
            detail = DetailPage(session.page)
            for demand in demands:
                _handle(feishu, search, cart, detail, demand, dry_run, stats)

    log.info(
        "日常查新结束 成功=%d 失败=%d 跳过=%d",
        stats["ok"],
        stats["fail"],
        stats["skip"],
    )
    return 0 if stats["fail"] == 0 else 1


def _handle(
    feishu: FeishuClient,
    search: SearchPage,
    cart: CartPage,
    detail: DetailPage,
    demand: Demand,
    dry_run: bool,
    stats: dict[str, int],
) -> None:
    std_no = (demand.std_no or "").strip()
    if not std_no:
        _alert(
            feishu,
            f"采集表提交时间为{demand.created:%Y-%m-%d %H:%M}的标准编号为空，请注意排查！",
        )
        stats["fail"] += 1
        return

    log.info("处理标准 %s（记录 %s）", std_no, demand.record_id)
    try:
        search.open_advanced()
        search.ensure_filters()
        count = search.search(std_no)
        log.info("%s 检索到服务按钮 %d 个", std_no, count)

        if count == 0:
            _alert(feishu, f"日常标准号{std_no}标准检索不到，请及时处理！")
            stats["fail"] += 1
            return
        if count > 1:
            _alert(
                feishu, f"日常标准号为 {std_no} 标准检索到多个服务，请人工审查执行！"
            )
            stats["fail"] += 1
            return
        if dry_run:
            log.info("[dry-run] %s 检索正常，跳过下单与回写", std_no)
            stats["skip"] += 1
            return

        search.click_service()
        result = cart.wait_service_result()
        if result == "added":
            cart.order(std_no)
        elif result == "requested":
            log.info("%s 已在索取列表，直接去索取记录", std_no)
        else:
            _alert(feishu, f"日常标准号{std_no}点击服务后未出现预期提示，请人工确认！")
            stats["fail"] += 1
            return

        cart.goto_request_records()
        info_no, info_name = detail.query(std_no)
        detail.wait_download_ready(settings.download_timeout_s)
        path = detail.download(settings.downloads_dir, f"{info_no}{info_name}.pdf")
        log.info("%s 下载完成 %s", std_no, path)

        wiki_url = feishu.upload_pdf_to_wiki(path)
        feishu.upsert_library_record(
            lookup_std_no=std_no,
            std_no=info_no,
            std_name=info_name,
            link_text=f"{info_no}{info_name}",
            link_url=wiki_url,
        )
        feishu.mark_done(demand.record_id, info_no, info_name)
        feishu.send_group_text(
            f"日常标准检索-标准号为 {info_no} 的标准检索完成并上传知识库，请及时关注！"
        )
        stats["ok"] += 1
    except (BusinessError, PlaywrightError) as exc:
        log.exception("%s 处理失败", std_no)
        _alert(feishu, f"日常标准号{std_no}处理失败：{exc}")
        stats["fail"] += 1
    except Exception as exc:  # 单条失败不能中断整批
        log.exception("%s 出现未预期异常", std_no)
        _alert(feishu, f"日常标准号{std_no}处理异常：{type(exc).__name__}")
        stats["fail"] += 1


def _alert(feishu: FeishuClient, text: str) -> None:
    """告警失败不能影响主流程；dry-run 下只记日志。"""
    if _DRY_RUN:
        log.info("[dry-run] 不发送飞书消息: %s", text)
        return
    try:
        feishu.send_group_text(text)
    except Exception:
        log.warning("飞书告警发送失败: %s", text, exc_info=True)
