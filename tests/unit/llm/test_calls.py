import pytest
from pydantic import BaseModel, ValidationError

from text2sql.core.config import Settings, get_settings
from text2sql.core.errors import AppError


@pytest.mark.parametrize(
    "change",
    [
        {"env": "prod"},
        {"llm_provider": "openai_compatible"},
        {"llm_provider": "openai_compatible", "llm_model": "demo"},
        {"llm_provider": "openai_compatible", "llm_base_url": "https://example.invalid"},
        {"understanding_samples": 0},
        {"understanding_samples_on_signal": 6},
        {"llm_max_tokens_per_query": 0},
        {"retrieval_example_k": 6},
    ],
)
def test_invalid_settings(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(get_settings().model_dump() | change)


class Answer(BaseModel):
    count: int


def test_reask_is_safe_and_accounted() -> None:
    from text2sql.llm.base import LLMMessage
    from text2sql.llm.providers.fake import FakeLLM
    from text2sql.llm.structured import call_structured

    provider = FakeLLM({"understand": ['{"count":"private-value"}', '{"count":2}']})
    messages = [LLMMessage(role="user", content="demo")]
    answer, responses = call_structured(
        provider, "understand", messages, Answer, max_output_tokens=20
    )
    assert answer.count == 2 and len(responses) == 2
    assert len(messages) == len(provider.requests[0].messages) == 1
    assert provider.requests[0].json_schema == Answer.model_json_schema()
    assert len(provider.requests[1].messages) == 2
    assert "private-value" not in str(provider.requests[1])
    assert [a.error_category for a in provider.budget.attempts] == ["LLM_OUTPUT_INVALID", None]


@pytest.mark.parametrize("task", ["fallback_sql", "repair_sql"])
def test_product_blocks_sql_before_dispatch(task: str) -> None:
    from text2sql.llm.base import LLMRequest
    from text2sql.llm.providers.fake import FakeLLM

    provider = FakeLLM()
    with pytest.raises(AppError) as caught:
        provider.complete(
            LLMRequest.model_validate(dict(task=task, messages=[], max_output_tokens=1))
        )
    assert caught.value.code == "OUT_OF_COVERAGE"
    assert not provider.requests


def test_isolated_evaluation_and_callback() -> None:
    from text2sql.llm.providers.fake import FakeLLM
    from text2sql.llm.structured import call_structured

    provider = FakeLLM({"fallback_sql": lambda req: '{"count":1}'}, isolated_evaluation=True)
    assert call_structured(provider, "fallback_sql", [], Answer, max_output_tokens=5)[0].count == 1
    settings = get_settings().model_copy(update={"env": "prod"})
    with pytest.raises(ValueError):
        FakeLLM(settings=settings, isolated_evaluation=True)


def test_invalid_output_stops_after_one_reask() -> None:
    from text2sql.llm.providers.fake import FakeLLM
    from text2sql.llm.structured import LLMOutputError, call_structured

    provider = FakeLLM({"understand": ["private", "private", "{}"]})
    with pytest.raises(LLMOutputError) as caught:
        call_structured(provider, "understand", [], Answer, max_output_tokens=10)
    assert caught.value.code == "LLM_OUTPUT_INVALID"
    assert "private" not in str(caught.value)
    assert len(provider.requests) == 2


def test_script_exhaustion_is_task_local() -> None:
    from text2sql.llm.base import LLMRequest
    from text2sql.llm.providers.fake import FakeLLM

    provider = FakeLLM({"explain": ["ok"]})
    request = LLMRequest(task="understand", messages=[], max_output_tokens=4)
    with pytest.raises(AppError) as caught:
        provider.complete(request)
    assert caught.value.code == "LLM_UNAVAILABLE"
    assert provider.complete(request.model_copy(update={"task": "explain"})).text == "ok"
    assert provider.budget.attempts[0].error_category == "LLM_UNAVAILABLE"


def test_parallel_calls_reserve_output_before_dispatch() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from text2sql.llm.base import LLMRequest
    from text2sql.llm.providers.fake import FakeLLM

    started, release = Event(), Event()

    def blocked(request: LLMRequest) -> str:
        started.set()
        assert release.wait(3)
        return "ok"

    settings = get_settings().model_copy(update={"llm_max_tokens_per_query": 10})
    provider = FakeLLM({"understand": blocked, "explain": ["ok"]}, settings=settings)
    request = LLMRequest(task="understand", messages=[], max_output_tokens=6)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(provider.complete, request)
        try:
            assert started.wait(2)
            with pytest.raises(AppError) as error:
                provider.complete(request.model_copy(update={"task": "explain"}))
            assert error.value.code == "LLM_BUDGET_EXCEEDED"
        finally:
            release.set()
        assert future.result().text == "ok"
    assert provider.complete(request.model_copy(update={"task": "explain"})).text == "ok"
