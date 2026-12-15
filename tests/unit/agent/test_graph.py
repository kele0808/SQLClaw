from text2sql.agent.graph import build_graph, run_echo

QUESTION = "最近30天各行业工单数"


def test_graph_copies_question_to_answer() -> None:
    result = build_graph().invoke({"question": QUESTION, "answer": ""})
    assert result["answer"] == QUESTION
    assert run_echo(QUESTION) == QUESTION
