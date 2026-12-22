"""公共页面定位与分级自愈：L1 原始 → L2 备用 → L3 历史 → L4 AI → L5 视觉 → L6 人工。

安全边界：AI 只返回候选 ID，选择器由本地代码生成；只允许低风险查询/检索/读取类操作，
提交订单、删除记录、覆盖业务数据、提交审批等高风险操作不会自动替换执行。
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator

from app.adapters.llm.client import CandidateChoice, LLMError
from app.core.database import Database
from app.core.errors import BusinessError, OutcomeUnknownError
from app.core.logger import get_logger

log = get_logger(__name__)

AUTO_HEAL_ACTIONS = frozenset({"search", "paginate", "read_table", "fill_query"})
BLOCKED_ACTIONS = frozenset(
    {"submit_order", "delete_record", "overwrite_data", "submit_approval"}
)
MAX_AI_FAILURES = 3
MAX_CANDIDATE_TEXT = 120
MAX_CONTAINER_TEXT = 100

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_URL_RE = re.compile(r"https?://\S+", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_TOKEN_RE = re.compile(
    r"(?i)(sk-[A-Za-z0-9_-]{4,}|bearer\s+\S+|"
    r"(?:password|passwd|token|cookie|secret|api[_-]?key)\s*[:=]\s*\S+)"
)


class LocatorReviewRequired(OutcomeUnknownError):
    """高风险元素无法通过常规/历史定位确认，进入现有 needs_review 流程。"""


@dataclass(frozen=True)
class LocatorSpec:
    """业务元素定位描述：供 L1-L6 共用，不包含任何 AI 生成代码。"""

    key: str
    description: str
    primary: tuple[str, ...]
    fallbacks: tuple[str, ...] = ()
    action: str = ""
    risk: str = "low"  # low / medium / high
    context: str = "mainFrame"
    expected_result: str = ""
    keywords: tuple[str, ...] = ()
    allowed_tags: tuple[str, ...] = ()
    check_standard_no: bool = False


@dataclass
class ResolvedLocator:
    """定位结果；AI/历史来源在操作后置校验通过时才写入历史。"""

    resolver: LocatorResolver
    spec: LocatorSpec
    frame: Frame
    locator: Locator
    source: str
    selector: str = ""
    _settled: bool = False

    def confirm(self, ok: bool) -> None:
        if self._settled:
            return
        self._settled = True
        if self.source not in ("ai", "history"):
            return
        if not self.resolver.has_history:
            return
        if ok:
            self.resolver.record_verified(self.spec, self.selector)
            log.info("定位自愈已通过后置校验: %s source=%s", self.spec.key, self.source)
        else:
            self.resolver.remove_history(self.spec, self.selector)
            log.warning("定位自愈后置校验失败，已撤销历史记录: %s", self.spec.key)

    def fill(self, value: str) -> None:
        """填写输入框并核验输入值等于目标值。"""
        self.locator.fill(value)
        ok = self.locator.input_value() == value
        self.confirm(ok)
        if not ok:
            raise BusinessError(f"输入框填写后置校验失败：{self.spec.description}")


class LocatorHistory:
    """已验证的历史定位记录（SQLite locator_history，仅由本地后置校验写入）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _now() -> str:
        return datetime.datetime.now().isoformat(timespec="seconds")

    def find(self, element_key: str, page_context: str, limit: int = 3) -> list[str]:
        rows = self._db.conn.execute(
            "SELECT selector FROM locator_history WHERE element_key = ? "
            "AND page_context = ? ORDER BY success_count DESC, last_verified_at DESC "
            "LIMIT ?",
            (element_key, page_context, limit),
        ).fetchall()
        return [str(row["selector"]) for row in rows]

    def record_success(
        self, element_key: str, page_context: str, selector: str
    ) -> None:
        now = self._now()
        with self._db.conn:
            self._db.conn.execute(
                "INSERT INTO locator_history "
                "(element_key, page_context, selector, success_count, created_at, "
                "last_verified_at) VALUES (?, ?, ?, 1, ?, ?) "
                "ON CONFLICT(element_key, page_context, selector) DO UPDATE SET "
                "success_count = success_count + 1, last_verified_at = excluded.last_verified_at",
                (element_key, page_context, selector, now, now),
            )

    def remove(self, element_key: str, page_context: str, selector: str) -> None:
        with self._db.conn:
            self._db.conn.execute(
                "DELETE FROM locator_history WHERE element_key = ? "
                "AND page_context = ? AND selector = ?",
                (element_key, page_context, selector),
            )


def sanitize_candidate_text(value: Any, max_length: int) -> str:
    """裁剪并脱敏候选元素文本：去除 URL、邮箱与常见凭据样式。"""
    text = _CONTROL_RE.sub(" ", str(value or ""))
    text = _URL_RE.sub("[链接]", text)
    text = _EMAIL_RE.sub("[邮箱]", text)
    text = _TOKEN_RE.sub("[敏感内容]", text)
    text = " ".join(text.split())
    if len(text) > max_length:
        text = text[:max_length]
    return text


# 固定本地 JS：仅提取可见交互元素元数据，不返回完整 DOM/HTML
_COLLECT_CANDIDATES_JS = r"""
(maxCandidates) => {
  const clean = (v, max) => {
    let s = String(v ?? '').replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim();
    if (s.length > max) s = s.slice(0, max);
    return s;
  };
  const attr = (el, name) => { try { return clean(el.getAttribute(name) || '', 80); } catch (e) { return ''; } };
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const enabled = (el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
  const unique = (sel) => { try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; } };
  const escAttr = (v) => String(v).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  const selectorFor = (el) => {
    if (el.id && /^[A-Za-z][\w:.-]*$/.test(el.id)) {
      const sel = '#' + CSS.escape(el.id);
      if (unique(sel)) return sel;
    }
    for (const name of ['name', 'data-testid', 'aria-label', 'placeholder', 'title']) {
      const val = el.getAttribute(name);
      if (val && val.length <= 80) {
        const sel = el.tagName.toLowerCase() + '[' + name + '="' + escAttr(val) + '"]';
        if (unique(sel)) return sel;
      }
    }
    let node = el;
    const parts = [];
    while (node && node.nodeType === 1) {
      let part = node.tagName.toLowerCase();
      if (node.id && /^[A-Za-z][\w:.-]*$/.test(node.id)) {
        parts.unshift('#' + CSS.escape(node.id));
      } else {
        let idx = 1;
        let sib = node;
        while ((sib = sib.previousElementSibling)) {
          if (sib.tagName === node.tagName) idx++;
        }
        part += ':nth-of-type(' + idx + ')';
        parts.unshift(part);
      }
      const sel = parts.join(' > ');
      if (unique(sel)) return sel;
      node = node.parentElement;
    }
    return parts.join(' > ');
  };
  const nodes = Array.from(document.querySelectorAll(
    "input,button,a,select,textarea,[role=button],[role=link],[role=textbox],[role=combobox],table,[onclick]"
  ));
  const out = [];
  for (const el of nodes) {
    if (!visible(el)) continue;
    const tag = el.tagName.toLowerCase();
    let text = '';
    if (tag === 'table') {
      const headers = Array.from(el.querySelectorAll('th')).slice(0, 6)
        .map((x) => clean(x.innerText, 30)).join(' ');
      const body = clean(el.innerText, 160);
      text = clean(headers + ' ' + body, 180);
    } else if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      text = clean(el.innerText || el.value || el.getAttribute('placeholder') || '', 100);
      if (tag === 'select') {
        const opt = el.querySelector('option');
        if (opt) text = clean(text + ' ' + opt.innerText, 120);
      }
    } else {
      text = clean(el.innerText || el.value || '', 100);
    }
    let container = '';
    const row = el.closest('tr,li,form,table');
    if (row) container = clean(row.innerText, 220);
    out.push({
      candidate_id: 'c' + (out.length + 1),
      tag: tag,
      type: clean(el.getAttribute('type') || '', 20),
      role: clean(el.getAttribute('role') || '', 30),
      id_attr: clean(el.id || '', 60),
      name: attr(el, 'name'),
      aria_label: attr(el, 'aria-label'),
      placeholder: attr(el, 'placeholder'),
      title: attr(el, 'title'),
      text: text,
      container_text: container,
      visible: true,
      enabled: enabled(el),
      selector: selectorFor(el)
    });
    if (out.length >= maxCandidates) break;
  }
  return out;
}
"""

_TEXT_FIELDS = ("text", "aria_label", "placeholder", "title", "name", "id_attr", "role")


def _standard_digits(value: str) -> str:
    return re.sub(r"[^0-9A-Z\u4e00-\u9fff]", "", str(value).upper())


def _semantic_text(candidate: dict[str, Any]) -> str:
    return " ".join(
        str(candidate.get(field, "") or "") for field in _TEXT_FIELDS
    ).lower()


class LocatorResolver:
    """公共定位器，由页面对象复用；默认不调用任何 AI。"""

    def __init__(
        self,
        *,
        history: Any | None = None,
        llm: Any | None = None,
        min_confidence: float = 0.85,
        max_candidates: int = 40,
        visual_matcher: Any | None = None,
    ) -> None:
        self._history = history
        self._llm = llm
        self._min_confidence = min_confidence
        self._max_candidates = max_candidates
        self._visual_matcher = visual_matcher
        self._ai_failures = 0
        self._llm_paused = False

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        *,
        history: Any | None = None,
        llm: Any | None = None,
        visual_matcher: Any | None = None,
    ) -> LocatorResolver:
        """按系统配置构建；AI 默认关闭，缺少配置/密钥时仅保留 L1-L3。"""
        enabled = bool(getattr(settings, "ai_enabled", False))
        base_url = str(getattr(settings, "ai_base_url", "") or "").strip()
        model = str(getattr(settings, "ai_model", "") or "").strip()
        api_key = str(getattr(settings, "ai_api_key", "") or "").strip()
        if llm is None and enabled and base_url and model and api_key:
            from app.adapters.llm.client import OpenAICompatibleClient

            llm = OpenAICompatibleClient(
                base_url,
                api_key,
                model,
                timeout_s=float(getattr(settings, "ai_timeout_s", 8)),
            )
        return cls(
            history=history,
            llm=llm,
            min_confidence=float(getattr(settings, "ai_min_confidence", 0.85)),
            max_candidates=int(getattr(settings, "ai_max_candidates", 40)),
            visual_matcher=visual_matcher,
        )

    @property
    def has_history(self) -> bool:
        return self._history is not None

    def record_verified(self, spec: LocatorSpec, selector: str) -> None:
        if self._history is not None and selector:
            self._history.record_success(spec.key, spec.context, selector)

    def remove_history(self, spec: LocatorSpec, selector: str) -> None:
        if self._history is not None and selector:
            self._history.remove(spec.key, spec.context, selector)

    # ---- 主定位流程 ----

    def locate(
        self, frame: Frame, spec: LocatorSpec, *, standard_no: str = ""
    ) -> ResolvedLocator:
        """按 L1 → L2 → L3 → L4 → L5 顺序定位并做确定性校验。"""
        for source, selectors in (
            ("primary", spec.primary),
            ("fallback", spec.fallbacks),
        ):
            for selector in selectors:
                locator = self._try_selector(frame, selector)
                if locator is not None:
                    return ResolvedLocator(self, spec, frame, locator, source, selector)

        if self._history is not None:
            for selector in self._history.find(spec.key, spec.context):
                locator = self._try_selector(frame, selector)
                if locator is None:
                    self._history.remove(spec.key, spec.context, selector)
                    continue
                return ResolvedLocator(self, spec, frame, locator, "history", selector)

        has_matcher = self._llm is not None or self._visual_matcher is not None
        if spec.risk == "high" or spec.action in BLOCKED_ACTIONS:
            # 高风险元素常规/历史定位失败：AI 只能给候选，不能自动替换执行
            candidate = (
                self._candidates_and_choice(frame, spec, standard_no)
                if has_matcher
                else None
            )
            if candidate is not None:
                raise LocatorReviewRequired(
                    f"高风险操作元素定位待人工核验：{spec.description}"
                )
            raise BusinessError(f"未找到页面元素：{spec.description}（{spec.key}）")

        if self._auto_heal_allowed(spec) and has_matcher:
            candidate = self._candidates_and_choice(frame, spec, standard_no)
            if candidate is not None:
                selector, _confidence = candidate
                locator = frame.locator(selector)
                return ResolvedLocator(self, spec, frame, locator, "ai", selector)
        raise BusinessError(f"未找到页面元素：{spec.description}（{spec.key}）")

    @staticmethod
    def _auto_heal_allowed(spec: LocatorSpec) -> bool:
        return (
            spec.risk == "low"
            and spec.action in AUTO_HEAL_ACTIONS
            and spec.action not in BLOCKED_ACTIONS
        )

    @staticmethod
    def _try_selector(frame: Frame, selector: str) -> Locator | None:
        try:
            locator = frame.locator(selector)
            if locator.count() != 1:
                return None
            if not locator.is_visible() or not locator.is_enabled():
                return None
            return locator
        except PlaywrightError:
            return None

    # ---- 候选提取与 AI 调用 ----

    def _extract_candidates(
        self, frame: Frame
    ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """返回 (本地元数据含选择器, 脱敏后发送给 AI 的候选)。"""
        try:
            raw_items = frame.evaluate(_COLLECT_CANDIDATES_JS, self._max_candidates)
        except PlaywrightError as exc:
            raise BusinessError("无法读取页面候选元素") from exc
        if not isinstance(raw_items, list):
            return []
        result: list[tuple[dict[str, Any], dict[str, Any]]] = []
        seen_ids: set[str] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            candidate_id = str(item.get("candidate_id", ""))
            selector = str(item.get("selector", "") or "").strip()
            if not re.fullmatch(r"c\d+", candidate_id) or not selector:
                continue
            if candidate_id in seen_ids:
                continue
            seen_ids.add(candidate_id)
            raw = {
                "candidate_id": candidate_id,
                "tag": str(item.get("tag", "") or "").lower()[:20],
                "type": str(item.get("type", "") or "").lower()[:20],
                "role": str(item.get("role", "") or "").lower()[:30],
                "id_attr": str(item.get("id_attr", "") or "")[:60],
                "name": str(item.get("name", "") or "")[:60],
                "aria_label": str(item.get("aria_label", "") or "")[:80],
                "placeholder": str(item.get("placeholder", "") or "")[:80],
                "title": str(item.get("title", "") or "")[:80],
                "text": str(item.get("text", "") or ""),
                "container_text": str(item.get("container_text", "") or ""),
                "visible": bool(item.get("visible", True)),
                "enabled": bool(item.get("enabled", True)),
                "selector": selector,
            }
            sanitized = {
                "candidate_id": candidate_id,
                "tag": raw["tag"],
                "type": raw["type"],
                "role": raw["role"],
                "id": sanitize_candidate_text(raw["id_attr"], 40),
                "name": sanitize_candidate_text(raw["name"], 40),
                "aria_label": sanitize_candidate_text(raw["aria_label"], 60),
                "placeholder": sanitize_candidate_text(raw["placeholder"], 60),
                "title": sanitize_candidate_text(raw["title"], 60),
                "text": sanitize_candidate_text(raw["text"], MAX_CANDIDATE_TEXT),
                "container_text": sanitize_candidate_text(
                    raw["container_text"], MAX_CONTAINER_TEXT
                ),
            }
            result.append((raw, sanitized))
        return result

    def _eligible_ids(
        self,
        spec: LocatorSpec,
        pairs: list[tuple[dict[str, Any], dict[str, Any]]],
        standard_no: str,
    ) -> list[str]:
        """无需 AI 即可判定的确定性条件：可见、可用、标签、业务语义、标准编号。"""
        eligible: list[str] = []
        for raw, sanitized in pairs:
            if not raw.get("visible") or not raw.get("enabled"):
                continue
            tags = spec.allowed_tags or ("input", "textarea", "select")
            tag = raw.get("tag", "")
            if tag not in tags:
                continue
            if tag == "input" and raw.get("type") in ("hidden", "checkbox", "radio"):
                continue
            if spec.keywords:
                metadata = _semantic_text(sanitized)
                if not any(keyword.lower() in metadata for keyword in spec.keywords):
                    continue
            if spec.check_standard_no and standard_no:
                haystack = _standard_digits(
                    sanitized.get("container_text", "")
                    + " "
                    + sanitized.get("text", "")
                )
                if _standard_digits(standard_no) not in haystack:
                    continue
            eligible.append(str(raw["candidate_id"]))
        return eligible

    def _validate_choice(
        self,
        frame: Frame,
        spec: LocatorSpec,
        pairs: list[tuple[dict[str, Any], dict[str, Any]]],
        choices: list[CandidateChoice],
        standard_no: str,
    ) -> tuple[str, float] | None:
        if not choices:
            return None
        top = choices[0]
        if top.confidence < self._min_confidence:
            log.warning(
                "定位候选置信度不足: %s confidence=%.2f", spec.key, top.confidence
            )
            return None
        eligible = self._eligible_ids(spec, pairs, standard_no)
        if len(eligible) != 1:
            # 多个相似候选或没有候选：绝不凭置信度执行
            return None
        if top.candidate_id != eligible[0]:
            return None
        raw_by_id = {str(raw["candidate_id"]): raw for raw, _ in pairs}
        raw = raw_by_id.get(top.candidate_id)
        if raw is None:
            return None
        selector = str(raw["selector"])
        # 同一 frame 上下文内再次核验唯一性/可见性/可用性
        locator = self._try_selector(frame, selector)
        if locator is None:
            return None
        return selector, top.confidence

    def _candidates_and_choice(
        self, frame: Frame, spec: LocatorSpec, standard_no: str
    ) -> tuple[str, float] | None:
        pairs = self._extract_candidates(frame)
        if not pairs:
            return None
        candidates_payload = [sanitized for _, sanitized in pairs]
        element_payload = {
            "key": spec.key,
            "description": spec.description,
            "action": spec.action,
            "expected_result": spec.expected_result,
            "keywords": list(spec.keywords),
            "standard_no": standard_no,
        }
        matchers: list[tuple[str, Any]] = []
        if self._llm is not None and not self._llm_paused:
            matchers.append(("ai", self._llm))
        if self._visual_matcher is not None:
            matchers.append(("visual", self._visual_matcher))
        for source, matcher in matchers:
            try:
                choices = matcher.propose(element_payload, candidates_payload)
            except LLMError as exc:
                log.warning("AI 定位不可用，已降级: %s", exc)
                if source == "ai":
                    self._ai_failures += 1
                    if self._ai_failures >= MAX_AI_FAILURES:
                        self._llm_paused = True
                        log.warning("AI 定位连续失败达到上限，本次运行剩余时间暂停调用")
                continue
            except Exception as exc:  # 任何 AI 异常都必须降级
                log.warning("AI 定位异常，已降级: %s", type(exc).__name__)
                if source == "ai":
                    self._ai_failures += 1
                    if self._ai_failures >= MAX_AI_FAILURES:
                        self._llm_paused = True
                continue
            validated = self._validate_choice(frame, spec, pairs, choices, standard_no)
            if validated is None:
                log.warning(
                    "AI 定位候选未通过确定性校验，已拒绝: %s source=%s",
                    spec.key,
                    source,
                )
                continue
            selector, confidence = validated
            log.info(
                "元素定位自愈命中: key=%s source=%s confidence=%.2f",
                spec.key,
                source,
                confidence,
            )
            return selector, confidence
        return None
