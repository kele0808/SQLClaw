"""Generate bounded candidate batches and vote on deterministic plans."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal

from text2sql.agent.entities import EntityResolver, Resolution
from text2sql.agent.understanding import UnderstandingOutput, understand_candidate
from text2sql.agent.visibility import TableScope
from text2sql.agent.voting import Vote, vote
from text2sql.core.config import get_settings
from text2sql.llm.base import LLMProvider, QueryBudget
from text2sql.planner.context import CompileContext, PlanError, PlanFailed, PlanOutcome, Unsupported
from text2sql.planner.planner import plan_query
from text2sql.retrieval.keyword import RetrievalResult


@dataclass(frozen=True)
class CandidateBatch:
    intent: Literal["ANALYTICAL_QUERY", "REJECT", "OUT_OF_COVERAGE"]
    proposals: tuple[UnderstandingOutput, ...]
    outcomes: tuple[PlanOutcome | None, ...]
    selection: Vote | None
    resolutions: tuple[Resolution | None, ...] = ()


def sample(
    provider: LLMProvider,
    ctx: CompileContext,
    question: str,
    retrieval: RetrievalResult,
    *,
    scope: TableScope | None = None,
    entities: EntityResolver | None = None,
) -> CandidateBatch:
    """Use one shared budget, preserving candidate indices across both batches.

    Only model calls run concurrently. The entity resolver and its database
    session remain on the caller's thread, with one cache for this question.
    """
    if entities and (entities.ctx is not ctx or entities.question != question):
        raise ValueError("entity resolver belongs to another query")
    settings = get_settings()
    resolutions: list[Resolution | None] = []
    proposals: list[UnderstandingOutput] = []
    outcomes: list[PlanOutcome | None] = []

    def generate(index: int) -> UnderstandingOutput:
        return understand_candidate(provider, ctx, question, retrieval, index=index)

    for target in (settings.understanding_samples, settings.understanding_samples_on_signal):
        missing = target - len(proposals)
        if missing <= 0:
            break
        budget = getattr(provider, "budget", None)
        if (
            proposals
            and isinstance(budget, QueryBudget)
            and (
                budget.remaining() < budget.timeout
                or not budget.fits(missing * settings.llm_max_output_tokens)
            )
        ):
            break
        # Spec 08 §4.2 makes exhausted LLM failures terminal for the query.
        # Only planning failures participate as failed slots in the vote.
        # map returns results in submission order, not completion order.
        with ThreadPoolExecutor(max_workers=missing) as pool:
            proposals.extend(pool.map(generate, range(len(proposals), target)))
        rejected = sum(p.intent in ("DATA_MODIFICATION", "OUT_OF_SCOPE") for p in proposals)
        if rejected * 2 > len(proposals):
            return CandidateBatch("REJECT", tuple(proposals), (), None)
        if not any(p.intent == "ANALYTICAL_QUERY" for p in proposals):
            return CandidateBatch("OUT_OF_COVERAGE", tuple(proposals), (), None)
        for proposal in proposals[len(outcomes) :]:
            if proposal.intent != "ANALYTICAL_QUERY" or proposal.ir is None:
                outcomes.append(None)
                resolutions.append(None)
                continue
            if scope:
                scope.check(proposal.ir)
            if proposal.entity_mentions and not entities:
                raise ValueError("entity mentions require gateway-backed resolution")
            resolved = (
                entities.resolve(proposal.ir, proposal.entity_mentions)
                if entities
                else Resolution(proposal.ir, (), ())
            )
            resolutions.append(resolved)
            if resolved.choices:
                # Never plan an unrestricted query while waiting for a key.
                outcomes.append(
                    PlanFailed(
                        (
                            PlanError(
                                "CLARIFICATION_PENDING", "需确认实体", "/filters", repairable=False
                            ),
                        )
                    )
                )
            else:
                outcomes.append(plan_query(resolved.ir, ctx))
        if resolutions[0] and resolutions[0].choices:
            break
        if not isinstance(outcomes[0], (PlanFailed, Unsupported)):
            break
    selection = vote(outcomes)
    return CandidateBatch(
        "ANALYTICAL_QUERY", tuple(proposals), tuple(outcomes), selection, tuple(resolutions)
    )
