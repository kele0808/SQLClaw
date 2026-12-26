import json

import httpx
import pytest
from pydantic import SecretStr

from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.llm.base import LLMRequest
from text2sql.llm.providers.openai_compatible import OpenAICompatibleProvider

REQUEST = LLMRequest(
    task="understand", messages=[], max_output_tokens=4, json_schema={"type": "object"}
)
VALID = {
    "model": "demo",
    "choices": [{"message": {"content": "{}"}}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 2},
}


class Server:
    def __init__(self, *script: httpx.Response | httpx.TransportError, deadline: int = 90):
        self.requests: list[httpx.Request] = []
        self.now = 0.0
        self.script = iter(script)
        settings = get_settings().model_copy(
            update={
                "llm_provider": "openai_compatible",
                "llm_model": "demo",
                "llm_api_key": SecretStr("fixture"),
                "llm_base_url": "https://example.invalid/v1/",
                "agent_deadline_s": deadline,
                "llm_max_tokens_per_query": 10,
            }
        )
        self.provider = OpenAICompatibleProvider(
            settings,
            transport=httpx.MockTransport(self.dispatch),
            clock=lambda: self.now,
            sleep=self.advance,
        )

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def dispatch(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = next(self.script)
        if isinstance(result, httpx.TransportError):
            raise result
        return result


def test_retry_after_and_budget() -> None:
    server = Server(
        httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(200, json=VALID)
    )
    provider = server.provider
    assert provider.complete(REQUEST).text == "{}"
    assert server.now == 1
    first = server.requests[0]
    assert first.method == "POST" and first.url.path == "/v1/chat/completions"
    assert first.headers["Authorization"] == "Bearer fixture"
    payload = json.loads(first.content)
    assert payload["max_tokens"] == 4 and payload["response_format"] == {"type": "json_object"}
    assert "JSON" in payload["messages"][0]["content"]
    assert provider.budget.used == 7
    with pytest.raises(AppError) as caught:
        provider.complete(REQUEST)
    assert caught.value.code == "LLM_BUDGET_EXCEEDED"
    assert len(server.requests) == 2
    assert [a.error_category for a in provider.budget.attempts] == ["LLM_RATE_LIMITED", None]
    first_attempt, retry = provider.budget.attempts
    assert first_attempt.started_at and retry.started_at
    assert first_attempt.started_at < retry.started_at


@pytest.mark.parametrize(
    ("reply", "deadline", "calls", "code"),
    [
        (httpx.Response(429), 90, 1, "LLM_RATE_LIMITED"),
        (httpx.Response(429, headers={"Retry-After": "31"}), 90, 1, "LLM_RATE_LIMITED"),
        (httpx.Response(429, headers={"Retry-After": "bad"}), 90, 1, "LLM_RATE_LIMITED"),
        (httpx.Response(401, text="private"), 90, 1, "LLM_UNAVAILABLE"),
        (httpx.Response(503), 90, 2, "LLM_UNAVAILABLE"),
        (httpx.ConnectError("private"), 90, 2, "LLM_UNAVAILABLE"),
        (httpx.ReadTimeout("private"), 59, 1, "LLM_UNAVAILABLE"),
        (httpx.Response(200, json={"choices": VALID["choices"]}), 90, 1, "LLM_UNAVAILABLE"),
    ],
)
def test_failure_bounds(
    reply: httpx.Response | httpx.TransportError, deadline: int, calls: int, code: str
) -> None:
    server = Server(reply, reply, deadline=deadline)
    with pytest.raises(AppError) as caught:
        server.provider.complete(REQUEST)
    assert caught.value.code == code
    assert "private" not in str(caught.value)
    assert len(server.requests) == len(server.provider.budget.attempts) == calls
    assert server.now == 0


def test_failed_attempt_with_reported_usage_constrains_retry() -> None:
    server = Server(
        httpx.Response(503, json={"usage": VALID["usage"]}), httpx.Response(200, json=VALID)
    )
    with pytest.raises(AppError) as caught:
        server.provider.complete(REQUEST)
    assert caught.value.code == "LLM_BUDGET_EXCEEDED"
    assert server.provider.budget.used == 7
    assert len(server.requests) == 1


def test_product_http_guard_and_production_override() -> None:
    server = Server()
    with pytest.raises(AppError) as caught:
        server.provider.complete(REQUEST.model_copy(update={"task": "repair_sql"}))
    assert caught.value.code == "OUT_OF_COVERAGE"
    assert not server.requests
    with pytest.raises(ValueError, match="production"):
        OpenAICompatibleProvider(
            get_settings().model_copy(
                update={
                    "env": "prod",
                    "llm_base_url": "https://example.invalid",
                    "llm_model": "demo",
                }
            ),
            isolated_evaluation=True,
        )


def test_final_error_exhausts_budget() -> None:
    server = Server(
        httpx.Response(401, json={"usage": {"prompt_tokens": 9, "completion_tokens": 1}})
    )
    with pytest.raises(AppError) as caught:
        server.provider.complete(REQUEST)
    assert caught.value.code == "LLM_BUDGET_EXCEEDED"
    assert len(server.requests) == 1


def test_slow_stream_is_cancelled_before_deadline() -> None:
    import asyncio
    from collections.abc import AsyncIterator

    closed = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(100):
                await asyncio.sleep(0.01)
                yield b" "

        async def aclose(self) -> None:
            closed.append(True)

    settings = get_settings().model_copy(
        update={
            "llm_base_url": "https://example.invalid",
            "llm_model": "demo",
            "agent_deadline_s": 0.1,
        }
    )
    transport = httpx.MockTransport(lambda req: httpx.Response(200, stream=Stream()))
    provider = OpenAICompatibleProvider(settings, transport=transport)
    with pytest.raises(AppError) as caught:
        provider.complete(REQUEST)
    assert caught.value.code == "LLM_UNAVAILABLE"
    assert closed == [True]
    assert provider.budget.attempts[0].latency_ms < 800
