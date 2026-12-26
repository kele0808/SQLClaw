"""Offline ticket catalog for policy and connection tests."""

import pytest

from text2sql.graph.models import JoinGraph
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.loader import build_semantic_model
from text2sql.semantic.models import SemanticDefinitions


@pytest.fixture
def bundle(snapshot: SchemaSnapshot, graph: JoinGraph, defs: SemanticDefinitions) -> ReleaseBundle:
    model = build_semantic_model(defs, snapshot, graph)
    return ReleaseBundle(1, "demo", snapshot, graph, model, "mysql", (8, 0, 46))
