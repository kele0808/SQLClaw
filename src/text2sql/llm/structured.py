"""A schema re-ask is independent of semantic query repair."""

from pydantic import BaseModel, ValidationError

from text2sql.core.errors import LLM_OUTPUT_INVALID, AppError
from text2sql.llm.base import LLMMessage, LLMProvider, LLMRequest, LLMResponse, LLMTask, QueryBudget


class LLMOutputError(AppError):
    def __init__(self) -> None:
        super().__init__(LLM_OUTPUT_INVALID, "模型输出不符合指定结构", 502)


def call_structured[T: BaseModel](
    provider: LLMProvider,
    task: LLMTask,
    messages: list[LLMMessage],
    output_model: type[T],
    *,
    max_output_tokens: int,
    temperature: float = 0.0,
) -> tuple[T, list[LLMResponse]]:
    request = LLMRequest(
        task=task,
        messages=messages,
        json_schema=output_model.model_json_schema(),
        max_output_tokens=max_output_tokens,
        temperature=temperature,
    )
    responses = []
    for index in range(2):
        response = provider.complete(request)
        responses.append(response)
        try:
            return output_model.model_validate_json(response.text), responses
        except ValidationError as error:
            # Error locations, custom messages and inputs may all contain
            # model-controlled data. Only send a fixed diagnostic class.
            malformed = (
                error.error_count() > 0
                and error.errors(include_input=False)[0]["type"] == "json_invalid"
            )
        budget = getattr(provider, "budget", None)
        if isinstance(budget, QueryBudget):
            budget.attempts[-1].error_category = LLM_OUTPUT_INVALID
            if budget.remaining() < budget.timeout:
                break
        if index == 0:
            reason = "JSON 语法错误" if malformed else "字段不符合 JSON Schema"
            request.messages.append(
                LLMMessage(role="user", content=f"{reason}，请仅返回符合要求的 JSON 对象。")
            )
    raise LLMOutputError()
