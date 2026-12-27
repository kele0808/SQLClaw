"""The demo examples must compile without borrowing acceptance questions."""

from datetime import date
from pathlib import Path
from unittest.mock import Mock

import yaml
from sqlalchemy.orm import Session

from tests.demo_bundle import bundle as bundle
from text2sql.agent.catalog import understanding_sections
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Compiled
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.keyword import retrieve
from text2sql.semantic.examples import near_acceptance
from text2sql.sql.generator.compiler import compile_ir


def test_reviewed_examples_are_independent_and_compilable(bundle: ReleaseBundle) -> None:
    root = Path(__file__).resolve().parents[3] / "benchmarks/acceptance/questions"
    acceptance = tuple(yaml.safe_load(path.read_text())["question"] for path in root.glob("*.yaml"))
    assert len(acceptance) == 50
    examples = bundle.semantic.examples()
    assert len(examples) >= 15
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 100)
    for example in examples:
        assert example.status == "VERIFIED" and example.owner != example.reviewer
        for text in (example.question, *example.paraphrases):
            assert not near_acceptance(text, acceptance), example.id
        outcome = compile_ir(QueryIR.model_validate(example.ir), ctx)
        assert isinstance(outcome, Compiled), (example.id, outcome)


def test_actual_example_is_removed_when_dependency_turns_stale(bundle: ReleaseBundle) -> None:
    selected = "ex_customer_industry_mix"
    question = "全部客户按行业分别有多少家？"
    for stale in (StaleSet(frozenset()), StaleSet(frozenset({("DIMENSION", "industry")}))):
        ctx = CompileContext(bundle, stale, date(2026, 6, 30), 100)
        evidence = retrieve(question, bundle, stale, tenant_key=None, session=Mock(spec=Session))
        sections = understanding_sections(ctx, evidence, 0)
        assert (selected in evidence.examples) == (not stale.keys)
        assert ("全部客户按行业" in sections.get("examples", "")) == (not stale.keys)
