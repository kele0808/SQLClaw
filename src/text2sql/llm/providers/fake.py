"""Scripted completions for offline graph tests. Never contacts a model."""

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from threading import Lock

from text2sql.core.config import Settings, get_settings
from text2sql.core.errors import LLM_UNAVAILABLE, AppError
from text2sql.llm.base import Attempt, LLMRequest, LLMResponse, LLMTask, QueryBudget

type Reply = str | LLMResponse
type Script = Sequence[Reply] | Callable[[LLMRequest], Reply]


class FakeLLM:
    name = "fake"
    model = "scripted"

    def __init__(
        self,
        scripts: Mapping[LLMTask, Script] | None = None,
        *,
        settings: Settings | None = None,
        isolated_evaluation: bool = False,
    ):
        settings = settings or get_settings()
        if settings.env == "prod":
            raise ValueError("fake LLM is prohibited in production")
        self.budget = QueryBudget(settings, isolated_evaluation=isolated_evaluation)
        self._lock = Lock()
        self.requests: list[LLMRequest] = []
        self._scripts: dict[LLMTask, deque[Reply] | Callable[[LLMRequest], Reply]] = {}
        for task, script in (scripts or {}).items():
            self._scripts[task] = (
                script
                if callable(script)
                else deque([script] if isinstance(script, str) else script)
            )

    def complete(self, request: LLMRequest) -> LLMResponse:
        with self.budget.reserve(request):
            with self._lock:
                self.requests.append(request.model_copy(deep=True))
                script = self._scripts.get(request.task)
                if not script:
                    self.budget.account(Attempt(request.task, 0, error_category=LLM_UNAVAILABLE))
                    raise AppError(LLM_UNAVAILABLE, "缺少本次任务的模拟响应", 503)
                item = script if callable(script) else script.popleft()
            reply = item(request) if callable(item) else item
            # Tests that exercise budgets supply explicit usage via LLMResponse.
            if isinstance(reply, str):
                reply = LLMResponse(
                    text=reply, model=self.model, input_tokens=0, output_tokens=0, latency_ms=0
                )
            return self.budget.record(request, reply)
