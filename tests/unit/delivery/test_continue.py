"""Untrusted follow-up bodies must choose exactly one permitted action."""

import pytest
from pydantic import ValidationError


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"message": "  "},
        {"message": "取消", "option_id": "opt_1"},
        {"option_id": ""},
        {"accept_default": False},
        {"accept_default": "yes"},
        {"message": "好", "accept_default": True},
        {"edits": []},
        {"edits": [{"op": "set_limit", "limit": 1}]},
        {"edits": [{"op": "set_metrics", "metrics": ["work_order_count"]}]},
        {"message": "上月", "tenant_id": 1002},
        {"message": "上月", "options": {"allow_distractor_release": True}},
    ],
)
def test_ambiguous_or_privileged_action_is_invalid(body: dict[str, object]) -> None:
    from text2sql.conversation.service import ContinueRequest

    with pytest.raises(ValidationError):
        ContinueRequest.model_validate(body)


@pytest.mark.parametrize(
    "body",
    [
        {"message": "按创建人统计"},
        {"option_id": "opt_1"},
        {"accept_default": True},
        {"edits": [{"op": "set_time_field", "time_field": "t_work_order.complete_time"}]},
        {
            "edits": [
                {"op": "set_join_role", "dimension": "employee", "join_role": "WORK_ORDER_HANDLER"}
            ]
        },
        {
            "edits": [
                {
                    "op": "set_time_range",
                    "time_range": {"type": "RELATIVE", "unit": "DAY", "value": 7},
                }
            ]
        },
    ],
)
def test_one_permitted_action(body: dict[str, object]) -> None:
    from text2sql.conversation.service import ContinueRequest

    ContinueRequest.model_validate(body)
