"""Rank valid trees. A high score never settles an unhinted role conflict."""

from collections.abc import Collection

from text2sql.graph.models import CONSTRAINTS, JoinGraph, JoinStep

VERIFIED, ROLE, EVIDENCE, LENGTH, FANOUT = 1.0, 2.0, 0.5, 0.3, 1.0


def score(graph: JoinGraph, steps: tuple[JoinStep, ...], hints: Collection[str]) -> float:
    edges = [graph.edge(step.edge_id) for step in steps]
    hits = len({e.join_role for e in edges}.intersection(hints))
    coverage = hits / len(hints) if hints else 0
    evidence = (
        sum(bool(CONSTRAINTS.intersection(e.evidence)) for e in edges) / len(edges) if edges else 0
    )
    return (
        VERIFIED
        + ROLE * coverage
        + EVIDENCE * evidence
        - LENGTH * len(steps)
        - FANOUT * sum(step.fans_out for step in steps)
    )
