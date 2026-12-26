"""Chat completions adapter. The transport never receives database credentials."""

import asyncio
import json
import time
from collections.abc import Callable
from contextlib import suppress
from email.utils import parsedate_to_datetime

import httpx
from pydantic import BaseModel, Field

from text2sql.core.config import Settings
from text2sql.core.errors import LLM_BUDGET_EXCEEDED, LLM_RATE_LIMITED, LLM_UNAVAILABLE, AppError
from text2sql.llm.base import Attempt, LLMRequest, LLMResponse, QueryBudget


class _Usage(BaseModel):
    prompt_tokens: int = Field(strict=True, ge=0)
    completion_tokens: int = Field(strict=True, ge=0)


def _retry_after(value: str | None) -> float | None:
    """HTTP allows both delta seconds and an absolute HTTP date."""
    if not value:
        return None
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is not None:
            return max(0.0, when.timestamp() - time.time())
    except (ValueError, OverflowError, OSError):
        pass
    return None


class OpenAICompatibleProvider:
    name = "openai_compatible"

    def __init__(
        self,
        settings: Settings,
        *,
        isolated_evaluation: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not settings.llm_base_url or not settings.llm_model:
            raise ValueError("model endpoint and model name required")
        self.model = settings.llm_model
        self._url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        self._key = settings.llm_api_key
        self._transport = transport
        self._sleep = sleep
        self.budget = QueryBudget(settings, clock=clock, isolated_evaluation=isolated_evaluation)

    async def _send(self, request: LLMRequest) -> httpx.Response:
        headers = {}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key.get_secret_value()
        messages = [message.model_dump() for message in request.messages]
        if request.json_schema is not None:
            # JSON object mode alone does not constrain fields. Give the model
            # the local output contract and validate its reply independently.
            schema = json.dumps(request.json_schema, ensure_ascii=False)
            messages.insert(
                0, {"role": "system", "content": "仅返回符合此 JSON Schema 的对象：" + schema}
            )
        # A phase timeout cannot stop an endless trickle of short chunks.
        # Cancel the entire exchange and close the response before retrying.
        timeout = min(self.budget.timeout, self.budget.remaining())
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(transport=self._transport, follow_redirects=False) as client,
        ):
            return await client.post(
                self._url,
                headers=headers,
                json={
                    "model": self.model,
                    "messages": messages,
                    "temperature": request.temperature,
                    "max_tokens": request.max_output_tokens,
                    "response_format": {"type": "json_object"},
                },
                timeout=timeout,
            )

    def complete(self, request: LLMRequest) -> LLMResponse:
        budget = self.budget
        for index in range(2):
            with budget.reserve(request):
                started = budget.clock()
                response = None
                # Do not chain vendor exceptions into client-visible errors.
                with suppress(httpx.TransportError, TimeoutError):
                    response = asyncio.run(self._send(request))
                elapsed = int((budget.clock() - started) * 1000)
                code = LLM_UNAVAILABLE
                delay: float | None = None
                usage = None
                if response is not None:
                    # Some servers bill failed generations. Reconcile reported
                    # usage before deciding whether a second dispatch can fit.
                    with suppress(ValueError, KeyError, TypeError):
                        body = response.json()
                        usage = _Usage.model_validate(body["usage"])
                if response is None or response.is_server_error:
                    delay = 0
                elif response.status_code == 429:
                    code = LLM_RATE_LIMITED
                    delay = _retry_after(response.headers.get("Retry-After"))
                elif response.is_success and usage is not None:
                    try:
                        completion = LLMResponse(
                            text=body["choices"][0]["message"]["content"],
                            model=body["model"],
                            input_tokens=usage.prompt_tokens,
                            output_tokens=usage.completion_tokens,
                            latency_ms=elapsed,
                        )
                    except (KeyError, IndexError, TypeError, ValueError):
                        # A malformed envelope has no trustworthy accounting.
                        # Never treat missing usage as a free successful request.
                        pass
                    else:
                        return budget.record(request, completion)
                attempt = Attempt(request.task, elapsed, error_category=code)
                if usage is not None:
                    attempt.input_tokens = usage.prompt_tokens
                    attempt.output_tokens = usage.completion_tokens
                if budget.account(attempt) >= budget.limit:
                    raise AppError(LLM_BUDGET_EXCEEDED, "模型用量已耗尽", 422)
            if index or delay is None or delay + budget.timeout > budget.remaining():
                break
            if delay:
                self._sleep(delay)
            if budget.remaining() < budget.timeout:
                break
        if code == LLM_RATE_LIMITED:
            raise AppError(code, "模型服务限流", 429)
        raise AppError(code, "模型服务暂不可用", 503)
