"""One provider instance per query, including all candidates and repairs."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock, local
from time import monotonic
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from text2sql.core.config import Settings
from text2sql.core.errors import (
    AGENT_DEADLINE_EXCEEDED,
    LLM_BUDGET_EXCEEDED,
    LLM_OUTPUT_INVALID,
    OUT_OF_COVERAGE,
    AppError,
)

type LLMTask = Literal[
    "understand", "edit_ir", "fallback_sql", "repair_ir", "repair_sql", "explain"
]


class LLMMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    task: LLMTask
    messages: list[LLMMessage]
    json_schema: dict[str, Any] | None = None
    temperature: float = 0.0
    max_output_tokens: int = Field(gt=0)


class LLMResponse(BaseModel):
    text: str
    model: str
    input_tokens: int = Field(ge=0, strict=True)
    output_tokens: int = Field(ge=0, strict=True)
    latency_ms: int = Field(ge=0)


@dataclass(slots=True)
class Attempt:
    """Trace metadata only. Never persist questions, completions or HTTP bodies."""

    task: LLMTask
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    error_category: str | None = None
    started_at: datetime | None = None


class QueryBudget:
    """Concurrent candidates share a monotonic deadline and reported usage."""

    def __init__(
        self,
        settings: Settings,
        *,
        isolated_evaluation: bool = False,
        clock: Callable[[], float] = monotonic,
        deadline_monotonic: float | None = None,
    ):
        if isolated_evaluation and settings.env == "prod":
            raise ValueError("evaluation SQL is prohibited in production")
        self._allow_sql = isolated_evaluation
        self.clock = clock
        self.deadline = (
            clock() + settings.agent_deadline_s
            if deadline_monotonic is None
            else deadline_monotonic
        )
        self.timeout = settings.llm_timeout_s
        self.limit = settings.llm_max_tokens_per_query
        self.used = 0
        self._reserved = 0
        self._lock = Lock()
        self._worker = local()
        self.attempts: list[Attempt] = []

    def remaining(self) -> float:
        return self.deadline - self.clock()

    def fits(self, tokens: int) -> bool:
        with self._lock:
            return self.used + self._reserved + tokens <= self.limit

    @contextmanager
    def reserve(self, request: LLMRequest) -> Iterator[None]:
        # Only the admission decision is serialized. A slow model must not
        # prevent peers from checking their own deadline or recording usage.
        with self._lock:
            self._check(request)
            self._reserved += request.max_output_tokens
            self._worker.reservation = request.max_output_tokens
            # Each retry reserves separately. Wall time is for correlation only,
            # deadlines and durations always use the monotonic clock.
            self._worker.started_at = datetime.now(UTC)
        try:
            yield
        finally:
            with self._lock:
                self._reserved -= self._worker.reservation
                self._worker.reservation = 0

    def _check(self, request: LLMRequest) -> None:
        # Model intent never grants access to the evaluation-only SQL tasks.
        if request.task in ("fallback_sql", "repair_sql") and not self._allow_sql:
            raise AppError(OUT_OF_COVERAGE, "当前结构化查询无法表达该问题", 422)
        if self.remaining() <= 0:
            raise AppError(AGENT_DEADLINE_EXCEEDED, "查询已超时", 504)
        # Input usage is known only after completion. Reserve the maximum
        # requested output now and reconcile actual usage before returning.
        if self.used + self._reserved + request.max_output_tokens > self.limit:
            raise AppError(LLM_BUDGET_EXCEEDED, "模型用量超过本题预算", 422)

    def account(self, attempt: Attempt) -> int:
        with self._lock:
            # Replace this worker's reservation and charge the actual usage
            # atomically, so peers never see both amounts counted together.
            self._reserved -= self._worker.reservation
            self._worker.reservation = 0
            attempt.started_at = self._worker.started_at
            self.attempts.append(attempt)
            self.used += (attempt.input_tokens or 0) + (attempt.output_tokens or 0)
            self._worker.latest = attempt
            return self.used

    def mark_invalid(self) -> None:
        # Another worker may have finished since our response arrived.
        self._worker.latest.error_category = LLM_OUTPUT_INVALID

    def record(self, request: LLMRequest, response: LLMResponse) -> LLMResponse:
        attempt = Attempt(
            request.task, response.latency_ms, response.input_tokens, response.output_tokens
        )
        if self.account(attempt) > self.limit:
            attempt.error_category = LLM_BUDGET_EXCEEDED
            raise AppError(LLM_BUDGET_EXCEEDED, "模型用量超过本题预算", 422)
        if self.remaining() <= 0:
            attempt.error_category = AGENT_DEADLINE_EXCEEDED
            raise AppError(AGENT_DEADLINE_EXCEEDED, "查询已超时", 504)
        return response


class LLMProvider(Protocol):
    budget: QueryBudget
    name: str
    model: str

    def complete(self, request: LLMRequest) -> LLMResponse: ...


def get_llm_provider(settings: Settings, *, isolated_evaluation: bool = False) -> LLMProvider:
    from text2sql.llm.providers.fake import FakeLLM

    if settings.llm_provider == "fake":
        return FakeLLM(settings=settings, isolated_evaluation=isolated_evaluation)
    from text2sql.llm.providers.openai_compatible import OpenAICompatibleProvider

    return OpenAICompatibleProvider(settings, isolated_evaluation=isolated_evaluation)
