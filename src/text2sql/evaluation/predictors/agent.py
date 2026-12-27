"""Measure the product route with the same authenticated gateway as local queries."""

from typing import Literal

from sqlalchemy import func, select

from text2sql.agent.records import QueryExecution, QueryTraceEvent
from text2sql.agent.service import QueryOptions, QueryRequest, QueryResponse, run_query
from text2sql.conversation import service as conversation
from text2sql.core.config import get_settings
from text2sql.core.errors import OUT_OF_COVERAGE
from text2sql.db.system import session_scope
from text2sql.evaluation.comparison import ResultSet
from text2sql.evaluation.predictors.base import EvalItem, Prediction, RetrievalTrace, RunContext
from text2sql.release.bundle import load_bundle
from text2sql.security.principals import Principal


def behavior(response: QueryResponse) -> Literal["ANSWER", "CLARIFY", "REJECT", "ABSTAIN", "ERROR"]:
    if response.status == "completed":
        return "ANSWER"
    if response.status == "needs_clarification":
        return "CLARIFY"
    if response.status == "rejected":
        return "REJECT"
    if response.error and response.error.code == OUT_OF_COVERAGE:
        return "ABSTAIN"
    return "ERROR"


class AgentPredictor:
    """Never pass expected behavior, gold SQL or annotated IR to the service."""

    name = "agent"

    def predict(self, item: EvalItem, ctx: RunContext) -> Prediction:
        settings = get_settings()
        tenant = str(ctx.tenant_id)
        source = settings.datasource_id
        expected = f"{source}__d{ctx.distractors}" if ctx.distractors else source
        if (
            settings.env == "prod"
            or ctx.tenant_id != item.question.tenant_id
            or ctx.datasource_id != expected
            or ctx.distractors < 0
            or tenant not in settings.eval_tenant_db_urls
            or settings.tenant_db_urls.get(tenant) != settings.eval_tenant_db_urls[tenant]
        ):
            raise ValueError("agent evaluation requires matching synthetic tenant settings")
        with session_scope() as session:
            bundle = load_bundle(session, ctx.release_id)
            if bundle.datasource_id != expected or bundle.snapshot.target_key() != item.target:
                raise ValueError("agent evaluation release mismatch")
        principal = Principal(0, "eval", ctx.tenant_id, "analyst")
        options = QueryOptions(max_rows=settings.max_rows)
        response = run_query(
            QueryRequest(datasource_id=source, question=item.question.question, options=options),
            principal,
            start_conversation=bool(item.question.turns),
            release_id=ctx.release_id,
            as_of=ctx.as_of,
            evaluation_fingerprint=ctx.data_fingerprint,
            allow_distractor_release=bool(ctx.distractors),
        )
        for message in item.question.turns:
            if response.status != "completed":
                break
            response = conversation.continue_query(
                response.query_id,
                conversation.ContinueRequest(message=message, options=options),
                principal,
                release_id=ctx.release_id,
                as_of=ctx.as_of,
                evaluation_fingerprint=ctx.data_fingerprint,
                allow_distractor_release=bool(ctx.distractors),
            )
        with session_scope() as session:
            row = session.get(QueryExecution, response.query_id)
            if (
                row is None
                or row.trace_id != response.trace_id
                or row.tenant_id != ctx.tenant_id
                or row.principal_id != 0
            ):
                raise ValueError("missing or mismatched query trace")
            context_tokens = session.scalar(
                select(func.sum(QueryTraceEvent.input_tokens)).filter_by(
                    query_id=response.query_id, llm_task="understand"
                )
            )
        evidence = row.retrieval
        retrieval = (
            RetrievalTrace(
                tuple(evidence["ranked_tables"]),
                tuple(evidence["metrics"]),
                tuple(evidence["dimensions"]),
            )
            if evidence
            else None
        )
        # A successful empty result is still a ResultSet. The runner must
        # never execute a candidate a second time using fixture credentials.
        result = (
            ResultSet(tuple(response.columns), tuple(tuple(r) for r in response.data))
            if response.status == "completed"
            else None
        )
        return Prediction(
            behavior(response),
            sql=response.sql,
            result=result,
            ir=row.ir,
            plan_mode=response.plan_mode,
            assumptions=tuple(response.assumptions),
            assumption_label=response.assumption_label,
            clarification_type=response.clarification.type if response.clarification else None,
            error_category=response.error.code if response.error else None,
            query_id=row.query_id,
            trace_id=row.trace_id,
            llm_input_tokens=row.llm_input_tokens,
            llm_output_tokens=row.llm_output_tokens,
            elapsed_ms=row.elapsed_ms,
            retrieval=retrieval,
            candidate_agreement=row.candidate_agreement,
            llm_calls=row.llm_calls,
            context_tokens=context_tokens or 0,
        )
