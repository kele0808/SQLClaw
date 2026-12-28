from unittest.mock import patch

import pytest

from text2sql.evaluation.cli import main
from text2sql.evaluation.jobs import handle_run
from text2sql.jobs.queue import NonRetryableJobError
from text2sql.jobs.worker import load_handler_modules, registered_kinds


def test_only_trusted_predictors_in_jobs() -> None:
    load_handler_modules()
    assert "evaluation.run" in registered_kinds()
    payload = dict(target="mysql57", release_id=2, predictor="gold_sql", requested_by="local")
    with patch("text2sql.evaluation.jobs.run") as evaluate:
        handle_run(payload)
        evaluate.assert_called_once_with(target="mysql57", release_id=2, requested_by="local")
        for extra in (
            {"predictor": "raw"},
            {"sql": "SELECT 1"},
            {"release_id": True},
            {"requested_by": ""},
        ):
            with pytest.raises(NonRetryableJobError):
                handle_run(payload | extra)
        assert evaluate.call_count == 1


def test_cli_selection() -> None:
    with patch("text2sql.evaluation.cli.run") as evaluate:
        assert (
            main(
                [
                    "run",
                    "--target",
                    "mysql80",
                    "--predictor",
                    "gold_sql",
                    "--questions",
                    "acc_001,acc_003",
                ]
            )
            == 0
        )
        assert evaluate.call_args.kwargs["questions"] == ["acc_001", "acc_003"]
    assert main(["run", "--target", "mysql80", "--predictor", "gold_sql", "--release", "bad"]) == 1


def test_agent_job_uses_the_same_predictor_as_cli() -> None:
    from text2sql.evaluation.predictors.agent import AgentPredictor

    with patch("text2sql.evaluation.jobs.run") as evaluate:
        handle_run(dict(target="mysql80", release_id=2, predictor="agent", requested_by="ops"))
        assert isinstance(evaluate.call_args.kwargs["predictor"], AgentPredictor)
