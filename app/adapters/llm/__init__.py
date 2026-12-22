"""AI 辅助定位适配层：OpenAI 兼容接口，默认关闭。"""

from app.adapters.llm.client import (
    CandidateChoice,
    CandidateMatcher,
    LLMError,
    OpenAICompatibleClient,
    parse_choices,
)

__all__ = [
    "CandidateChoice",
    "CandidateMatcher",
    "LLMError",
    "OpenAICompatibleClient",
    "parse_choices",
]
