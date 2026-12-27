"""Ask one question at a time and persist replayable IR edits, never SQL."""

from typing import Literal

from pydantic import BaseModel

from text2sql.agent.entities import EntityChoice
from text2sql.agent.sampling import CandidateBatch
from text2sql.planner.context import CompileContext, PlanFailed, Planned
from text2sql.planner.ir_edit import AddFilter, IREditOp, RemoveFilter, SetJoinRole, SetMetrics
from text2sql.planner.query_ir import MetricRef, QueryIR
from text2sql.retrieval.keyword import semantic_available

type AmbiguityType = Literal["METRIC_DEFINITION", "JOIN_ROLE", "ENTITY_REFERENCE"]


class ClarificationOption(BaseModel, extra="forbid"):
    id: str
    label: str
    edits: list[IREditOp]


class Clarification(BaseModel, extra="forbid"):
    type: AmbiguityType
    question: str
    options: list[ClarificationOption]
    default_option_id: str | None
    pending_ir: QueryIR


def _question(
    kind: AmbiguityType, subject: str, ir: QueryIR, edits: list[tuple[str, list[IREditOp]]]
) -> Clarification:
    options = [
        ClarificationOption(id=f"opt_{i}", label=label, edits=ops)
        for i, (label, ops) in enumerate(edits[:3], 1)
    ]
    default = None if kind == "ENTITY_REFERENCE" else options[0]
    prompt = f"“{subject}”具体指哪一项？"
    if default:
        prompt += f"如不指定，将按{default.label}统计。"
    return Clarification(
        type=kind,
        question=prompt,
        options=options,
        default_option_id=default.id if default else None,
        pending_ir=ir.model_copy(deep=True),
    )


def _entity(ir: QueryIR, choice: EntityChoice) -> Clarification:
    target = choice.mention.dimension
    # EntityResolver requires exactly one matching filter. Preserve its role
    # when replacing only the unresolved label with the selected key.
    original = next(f for f in ir.filters if f.dimension == target)
    edits: list[tuple[str, list[IREditOp]]] = []
    for entity in choice.options:
        changed = original.model_copy(
            update={"values": [entity.key], "labels": [entity.label], "match_on": "key"}
        )
        edits.append(
            (
                f"{entity.label}（ID {entity.key}）",
                [
                    RemoveFilter(op="remove_filter", target=target),
                    AddFilter(op="add_filter", filter=changed),
                ],
            )
        )
    return _question("ENTITY_REFERENCE", choice.mention.text, ir, edits)


def _metrics(
    ctx: CompileContext, ir: QueryIR, subject: str, variants: list[list[MetricRef]]
) -> Clarification:
    names = {m.name: m.display_name for m in ctx.bundle.semantic.metrics()}
    edits: list[tuple[str, list[IREditOp]]] = []
    for metrics in variants:
        label = "、".join(names.get(m, m) if isinstance(m, str) else m.id for m in metrics)
        edits.append((label, [SetMetrics(op="set_metrics", metrics=metrics)]))
    return _question("METRIC_DEFINITION", subject, ir, edits)


def _roles(
    ctx: CompileContext, ir: QueryIR, dimension: str, roles: list[str]
) -> Clarification | None:
    definition = ctx.bundle.semantic.dimension(dimension)
    edits: list[tuple[str, list[IREditOp]]] = []
    for path in definition.join_paths:
        if path.role in roles and not any(ctx.stale.is_stale("EDGE", edge) for edge in path.edges):
            edits.append(
                (
                    path.label,
                    [SetJoinRole(op="set_join_role", dimension=dimension, join_role=path.role)],
                )
            )
    if len(edits) < 2:
        return None
    return _question("JOIN_ROLE", definition.display_name, ir, edits)


def clarify(ctx: CompileContext, batch: CandidateBatch) -> Clarification | None:
    """Resolve priority across pre-plan mentions and post-plan disagreements."""
    selection = batch.selection
    if selection is None:
        return None
    i = selection.index
    resolution = batch.resolutions[i]
    if not resolution:
        return None
    ir = resolution.ir
    if resolution.choices:
        return _entity(ir, resolution.choices[0])

    model = ctx.bundle.semantic
    terms = {term.term: term for term in model.terms()}
    available = {
        m.name: m
        for m in model.metrics()
        if semantic_available(model, ctx.stale, ("METRIC", m.name))
    }
    for mention in batch.proposals[i].term_mentions:
        term = terms.get(mention.term)
        if not term or term.default:
            continue
        refs = [c.ref for c in term.candidates if c.kind == "metric" and c.ref in available]
        refs.sort(key=lambda ref: available[ref].status != "VERIFIED")
        if len(refs) < 2:
            continue
        # Replace only the referenced metric. A second unrelated metric in
        # the question must survive the clarification round trip.
        targets = [j for j, m in enumerate(ir.metrics) if isinstance(m, str) and m in refs]
        if len(targets) == 1:
            j = targets[0]
            return _metrics(
                ctx, ir, term.term, [ir.metrics[:j] + [ref] + ir.metrics[j + 1 :] for ref in refs]
            )

    variants = [o.ir for j in selection.alternatives if isinstance(o := batch.outcomes[j], Planned)]
    if selection.ambiguity == "METRIC_DEFINITION":
        return _metrics(ctx, ir, "指标口径", [v.metrics for v in variants])
    if selection.ambiguity == "JOIN_ROLE" and selection.subject:
        roles = [
            d.join_role
            for v in variants
            for d in v.dimensions
            if d.id == selection.subject and d.join_role
        ]
        return _roles(ctx, ir, selection.subject, roles)

    outcome = batch.outcomes[i]
    return clarify_plan(ctx, ir, outcome) if isinstance(outcome, PlanFailed) else None


def clarify_plan(ctx: CompileContext, ir: QueryIR, outcome: PlanFailed) -> Clarification | None:
    """Initial IR and repair paths have no candidate batch to replay."""
    for error in outcome.errors:
        if error.code != "AMBIGUOUS_JOIN_ROLE" or not error.options:
            continue
        # Planner paths refer to the original IR arrays, not display
        # positions in the rendered SQL.
        parts = error.path.strip("/").split("/")
        if len(parts) != 2 or not parts[1].isdigit():
            continue
        index = int(parts[1])
        dimension: str | None
        if parts[0] == "dimensions" and index < len(ir.dimensions):
            dimension = ir.dimensions[index].id
        elif parts[0] == "filters" and index < len(ir.filters):
            dimension = ir.filters[index].dimension
        else:
            continue
        if dimension:
            return _roles(ctx, ir, dimension, [o.value for o in error.options])
    return None
