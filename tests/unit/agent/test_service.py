from unittest.mock import patch

import pytest
from pydantic import ValidationError

from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.security.principals import Principal


@pytest.mark.parametrize(
    "options", [{"max_rows": 0}, {"max_rows": 1000000}, {"isolated_evaluation": True}]
)
def test_invalid_query_options(options: dict[str, object]) -> None:
    from text2sql.agent.service import QueryRequest

    with pytest.raises(ValidationError):
        QueryRequest.model_validate(
            {"datasource_id": "demo", "question": "工单量", "options": options}
        )


def test_blank_and_cross_source_requests_stop_before_io() -> None:
    from text2sql.agent.service import QueryRequest, run_query

    with pytest.raises(ValidationError):
        QueryRequest(datasource_id="demo", question="  ")
    request = QueryRequest(datasource_id=get_settings().datasource_id + "_other", question="工单量")
    with patch("text2sql.agent.service.session_scope") as db, pytest.raises(AppError):
        run_query(request, Principal(1, "fixture", 1001, "analyst"))
    db.assert_not_called()


def test_distractor_mode_requires_an_evaluation_identity() -> None:
    from text2sql.agent.service import QueryRequest, run_query

    request = QueryRequest(datasource_id=get_settings().datasource_id, question="工单量")
    with patch("text2sql.agent.service.session_scope") as db, pytest.raises(AppError):
        run_query(
            request,
            Principal(1, "fixture", 1001, "analyst"),
            release_id=4,
            allow_distractor_release=True,
        )
    db.assert_not_called()
