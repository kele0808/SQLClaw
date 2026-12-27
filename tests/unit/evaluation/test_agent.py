from datetime import date
from unittest.mock import patch

import pytest

from text2sql.agent.service import QueryError, QueryResponse
from text2sql.evaluation.dataset import AcceptanceQuestion
from text2sql.evaluation.predictors.base import EvalItem, RunContext


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        ("completed", None, "ANSWER"),
        ("needs_clarification", None, "CLARIFY"),
        ("rejected", "INTENT_REJECTED", "REJECT"),
        ("failed", "OUT_OF_COVERAGE", "ABSTAIN"),
        ("failed", "TIMEOUT", "ERROR"),
    ],
)
def test_product_behavior(status: str, code: str | None, expected: str) -> None:
    from text2sql.evaluation.predictors.agent import behavior

    response = QueryResponse.model_validate(
        dict(
            query_id="q",
            trace_id="trace",
            metadata_release_id=1,
            status=status,
            plan_mode="IR",
            certified=True,
            sql=None,
            error=QueryError(code=code, message="message") if code else None,
        )
    )
    assert behavior(response) == expected


@pytest.mark.parametrize(("stop", "expected"), [(0, "REJECT"), (1, "CLARIFY"), (2, "ANSWER")])
def test_multi_turn_uses_last_reached_turn(stop: int, expected: str) -> None:
    from text2sql.agent.records import QueryExecution
    from text2sql.conversation.service import ContinueRequest
    from text2sql.core.config import get_settings
    from text2sql.evaluation.comparison import ResultSet
    from text2sql.evaluation.predictors.agent import AgentPredictor
    from text2sql.security.principals import Principal

    question = AcceptanceQuestion.model_construct(
        category="multi_turn", question="first", turns=("second", "third"), tenant_id=1001
    )
    ctx = RunContext("demo__d10", 7, date(2026, 6, 30), 1001, 10, "fingerprint")
    terminal = ["rejected", "needs_clarification", "completed"][stop]
    responses = [
        QueryResponse.model_validate(
            dict(
                query_id=f"q{i}",
                trace_id=f"trace{i}",
                metadata_release_id=7,
                status=terminal if i == stop else "completed",
                plan_mode="IR",
                certified=True,
                sql=None,
                columns=["n"],
                data=[[i]],
            )
        )
        for i in range(stop + 1)
    ]
    with (
        patch("text2sql.evaluation.predictors.agent.get_settings") as settings,
        patch("text2sql.evaluation.predictors.agent.session_scope") as scope,
        patch("text2sql.evaluation.predictors.agent.load_bundle") as load,
        patch("text2sql.evaluation.predictors.agent.run_query", return_value=responses[0]) as query,
        patch(
            "text2sql.conversation.service.continue_query", create=True, side_effect=responses[1:]
        ) as follow,
    ):
        settings.return_value = get_settings().model_copy(
            update=dict(
                env="test",
                datasource_id="demo",
                tenant_db_urls={"1001": "fixture"},
                eval_tenant_db_urls={"1001": "fixture"},
            )
        )
        load.return_value.datasource_id = ctx.datasource_id
        load.return_value.snapshot.target_key.return_value = "mysql57"
        session = scope.return_value.__enter__.return_value
        session.get.return_value = QueryExecution(
            query_id=f"q{stop}", trace_id=f"trace{stop}", tenant_id=1001, principal_id=0
        )
        pred = AgentPredictor().predict(EvalItem(question, "mysql57"), ctx)
    assert pred.behavior == expected
    assert pred.query_id == f"q{stop}"
    assert pred.result == (ResultSet(("n",), ((2,),)) if stop == 2 else None)
    principal = Principal(0, "eval", 1001, "analyst")
    request, actor = query.call_args.args
    assert request.question == "first" and actor == principal
    pinned = dict(
        release_id=7,
        as_of=ctx.as_of,
        evaluation_fingerprint="fingerprint",
        allow_distractor_release=True,
    )
    assert query.call_args.kwargs == dict(start_conversation=True, **pinned)
    assert follow.call_count == stop
    for i, call in enumerate(follow.call_args_list):
        assert call.args == (
            f"q{i}",
            ContinueRequest(message=question.turns[i], options=request.options),
            principal,
        )
        assert call.kwargs == pinned


@pytest.mark.parametrize("empty_result", [True, False])
@pytest.mark.parametrize("name", ["acc_001", "acc_042"])
def test_runner_never_executes_agent_text(empty_result: bool, name: str) -> None:
    from pathlib import Path
    from unittest.mock import Mock

    from text2sql.evaluation.comparison import ResultSet
    from text2sql.evaluation.models import EvalRun
    from text2sql.evaluation.predictors.base import Prediction
    from text2sql.evaluation.runner import _evaluate

    root = Path(__file__).resolve().parents[3] / "benchmarks" / "acceptance"
    import yaml

    question = AcceptanceQuestion.model_validate(
        yaml.safe_load((root / "questions" / f"{name}.yaml").read_text())
    )
    run = EvalRun(id=1, datasource_id="demo", release_id=1, distractors=0)
    empty = ResultSet(("work_order_count",), ())
    predictor = Mock()
    predictor.name = "agent"
    predictor.predict.return_value = Prediction(
        "ANSWER", result=empty if empty_result else None, sql="candidate"
    )
    executor = Mock()
    executor.execute.return_value = empty
    result = _evaluate(question, run, "mysql57", predictor, executor)
    executor.execute.assert_called_once_with(question.tenant_id, question.sql_for("mysql57"))
    assert result.actual_behavior == ("ANSWER" if empty_result else "ERROR")


@pytest.mark.parametrize("failure", ["production", "tenant", "source", "credentials", "version"])
def test_evaluation_rejects_wrong_fixture_before_service(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    from text2sql.core.config import get_settings
    from text2sql.evaluation.predictors.agent import AgentPredictor

    settings = get_settings()
    monkeypatch.setattr(settings, "env", "prod" if failure == "production" else "test")
    monkeypatch.setattr(settings, "datasource_id", "demo")
    monkeypatch.setattr(settings, "tenant_db_urls", {"1001": SecretStr("configured")})
    monkeypatch.setattr(
        settings, "eval_tenant_db_urls", {} if failure == "credentials" else settings.tenant_db_urls
    )
    item = EvalItem(
        AcceptanceQuestion.model_construct(
            category="single_table", tenant_id=1002 if failure == "tenant" else 1001
        ),
        "mysql57",
    )
    ctx = RunContext("other" if failure == "source" else "demo", 1, date(2026, 6, 30), 1001)
    with (
        patch("text2sql.evaluation.predictors.agent.run_query") as query,
        patch("text2sql.evaluation.predictors.agent.load_bundle") as load,
        pytest.raises(ValueError),
    ):
        load.return_value.datasource_id = "demo"
        load.return_value.snapshot.target_key.return_value = "mysql80"
        AgentPredictor().predict(item, ctx)
    query.assert_not_called()


def test_score_normalizes_ir_shorthand_and_preserves_real_differences() -> None:
    from text2sql.evaluation.runner import score_ir
    from text2sql.planner.query_ir import QueryIR

    expected = {
        "metrics": ["work_order_count"],
        "dimensions": ["customer"],
        "time_range": {"type": "RELATIVE", "unit": "DAY", "value": 30},
    }
    expanded = QueryIR.model_validate(expected).model_dump(mode="json")
    assert score_ir(expected, expanded) == {"metrics": True, "dimensions": True, "time": True}
    expanded["time_range"]["value"] = 7
    assert score_ir(expected, expanded) == {"metrics": True, "dimensions": True, "time": False}
