"""Structural fan-out facts. Aggregation policy belongs to the compiler."""

from dataclasses import dataclass

from text2sql.graph.models import JoinStep
from text2sql.graph.path_finder import JoinTree


@dataclass(frozen=True)
class FanoutReport:
    fanout_steps: tuple[JoinStep, ...]
    chasm: bool


def analyze_fanout(tree: JoinTree) -> FanoutReport:
    # Independent fan-outs multiply each other's rows. A single chain has
    # a deepest endpoint that inherits every fan-out seen in the tree.
    depth = {tree.root: 0}
    fanouts = []
    for step in tree.steps:
        depth[step.to_table] = depth[step.from_table] + int(step.fans_out)
        if step.fans_out:
            fanouts.append(step)
    return FanoutReport(tuple(fanouts), max(depth.values()) < len(fanouts))
