"""Only typed analytical proposals can reach entity resolution and planning."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from text2sql.agent.catalog import understanding_sections
from text2sql.core.config import get_settings
from text2sql.llm.base import LLMProvider
from text2sql.llm.context_builder import build_messages
from text2sql.llm.prompts import load_prompt
from text2sql.llm.structured import call_structured
from text2sql.planner.context import CompileContext
from text2sql.planner.query_ir import QueryIR
from text2sql.retrieval.keyword import RetrievalResult


class TermMention(BaseModel, extra="forbid"):
    text: str = Field(min_length=1)
    term: str = Field(min_length=1)


class EntityMention(BaseModel, extra="forbid"):
    dimension: str = Field(min_length=1)
    text: str = Field(min_length=1)


class UnderstandingOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal["ANALYTICAL_QUERY", "DATA_MODIFICATION", "OUT_OF_SCOPE", "OUT_OF_COVERAGE"]
    ir: QueryIR | None = None
    term_mentions: list[TermMention] = Field(default_factory=list)
    entity_mentions: list[EntityMention] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_query(self) -> Self:
        if self.intent == "ANALYTICAL_QUERY" and self.ir is None:
            raise ValueError("analytical intent requires an IR")
        return self


def understand_candidate(
    provider: LLMProvider,
    ctx: CompileContext,
    question: str,
    retrieval: RetrievalResult,
    *,
    index: int,
) -> UnderstandingOutput:
    """Produce one untrusted proposal. A proposal cannot authorize SQL."""
    settings = get_settings()
    sections = understanding_sections(ctx, retrieval, index)
    # Index values are tenant data. Until the deployment approves model
    # egress, only offline scripts can receive this optional context.
    if provider.name != "fake":
        sections.pop("value_hits", None)
    messages = build_messages(
        "understand",
        instructions=load_prompt("understand"),
        data_sections=sections,
        question=question,
    )
    output, _ = call_structured(
        provider,
        "understand",
        messages,
        UnderstandingOutput,
        max_output_tokens=settings.llm_max_output_tokens,
        temperature=settings.understanding_temperature if index else 0,
    )
    return output
