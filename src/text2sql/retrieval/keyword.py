"""Deterministic Stage A retrieval. Evidence ranks tables but never grants access."""

import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.graph.models import JoinGraph
from text2sql.graph.path_finder import Found, connect_tables
from text2sql.llm.sanitizer import visible_comment
from text2sql.metadata.catalog.value_store import ValueHit, search_values
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.catalog import Key, SemanticModel
from text2sql.semantic.models import ExampleDef

type RetrievalSource = Literal["KEYWORD", "VALUE", "EXAMPLE", "EXPANSION"]


@dataclass(frozen=True)
class RetrievalResult:
    metrics: tuple[str, ...]
    dimensions: tuple[str, ...]
    terms: tuple[str, ...]
    enum_values: tuple[tuple[str, int | str], ...]
    tables: tuple[str, ...]
    matched_text: Mapping[str, str]
    value_hits: tuple[ValueHit, ...] = ()
    examples: tuple[str, ...] = ()
    ranked_tables: tuple[str, ...] = ()
    scores: Mapping[str, float] = field(default_factory=dict)
    sources: Mapping[str, tuple[RetrievalSource, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Entry:
    kind: Literal["metric", "dimension", "term", "schema", "enum"]
    key: str
    code: int | str | None = None


def semantic_available(model: SemanticModel, stale: StaleSet, key: Key) -> bool:
    for kind, name in (key, *model.dependencies().get(key, ())):
        if stale.is_stale(kind, name):
            return False
        if kind == "COLUMN" and (
            stale.column_or_table_stale(name) or model.column(name).deprecated
        ):
            return False
    return True


class _Dictionary:
    """Build vocabulary from the bound release, consulting live review decisions."""

    def __init__(self, bundle: ReleaseBundle, stale: StaleSet, session: Session):
        self.entries: dict[str, list[_Entry]] = defaultdict(list)
        self.anchors: dict[_Entry, str] = {}
        self.columns: set[str] = set()
        self.dimensions: dict[str, list[_Entry]] = defaultdict(list)
        self.enum_codes: dict[tuple[str, str], _Entry] = {}
        model = bundle.semantic
        for metric in model.metrics():
            if semantic_available(model, stale, ("METRIC", metric.name)):
                entry = _Entry("metric", metric.name)
                self.anchors[entry] = model.anchor_table(metric.name)
                self._add(entry, metric.name, metric.display_name, *metric.synonyms)
        for dim in model.dimensions():
            if semantic_available(model, stale, ("DIMENSION", dim.name)):
                entry = _Entry("dimension", dim.name)
                self.anchors[entry] = dim.source.table
                self.dimensions[f"{dim.source.table}.{dim.source.column}"].append(entry)
                self._add(entry, dim.name, dim.display_name, *dim.synonyms)
        for term in model.terms():
            self._add(_Entry("term", term.term), term.term)
            # A table alias is retrieval evidence only. In particular, an
            # existence condition does not imply a request to count records.
            for candidate in term.candidates:
                if candidate.kind == "table" and not stale.is_stale("TABLE", candidate.ref):
                    self._add(_Entry("schema", candidate.ref), term.term)
        for table in bundle.snapshot.tables:
            if stale.is_stale("TABLE", table.name):
                continue
            comment = visible_comment(session, bundle.datasource_id, table.name, table)
            self._add(_Entry("schema", table.name), table.name, *re.findall(r"\w+", comment))
            for column in table.columns:
                key = f"{table.name}.{column.name}"
                annotation = model.column(key)
                if stale.is_stale("COLUMN", key) or annotation.deprecated or annotation.private:
                    continue
                if annotation.value_index is not False:
                    self.columns.add(key)
                comment = visible_comment(session, bundle.datasource_id, key, column)
                self._add(_Entry("schema", key), column.name, *re.findall(r"\w+", comment))
                enum = model.enum(key)
                if enum and enum.status != "DEPRECATED" and not stale.is_stale("ENUM", key):
                    for value in enum.values:
                        entry = _Entry("enum", key, value.code)
                        self._add(entry, value.label, *value.synonyms)
                        self.enum_codes[key, str(value.code)] = entry
                        self.enum_codes[key, value.label] = entry

    def _add(self, entry: _Entry, *words: str) -> None:
        for word in words:
            if word:
                self.entries[word.lower()].append(entry)

    def match(self, question: str) -> tuple[dict[_Entry, str], str]:
        # Competing spans use longest-first selection. Keep *all* semantic
        # meanings of an accepted span for downstream ambiguity handling.
        spans = []
        for word in self.entries:
            for match in re.finditer(re.escape(word), question, re.IGNORECASE):
                spans.append((-len(word), match.start(), word))
        occupied: set[int] = set()
        residual = list(question)
        matches: dict[_Entry, str] = {}
        for _, start, word in sorted(spans):
            end = start + len(word)
            positions = range(start, end)
            if not occupied.isdisjoint(positions):
                continue
            occupied.update(positions)
            residual[start:end] = " " * len(word)
            for entry in self.entries[word]:
                matches.setdefault(entry, question[start:end])
        return matches, "".join(residual).strip()


def _bigrams(text: str) -> set[str]:
    normalized = text.lower()
    return {normalized[i : i + 2] for i in range(len(normalized) - 1)}


def _examples(question: str, examples: tuple[ExampleDef, ...], limit: int) -> tuple[str, ...]:
    query = _bigrams(question)
    if not query or not limit:
        return ()
    scores = []
    for example in examples:
        candidates = (_bigrams(text) for text in (example.question, *example.paraphrases))
        score = max(len(query & other) / len(query | other) for other in candidates)
        if score >= 0.2:
            scores.append((-score, example.id))
    return tuple(key for _, key in sorted(scores)[:limit])


def _expand(ranked: tuple[str, ...], rows: Mapping[str, int], graph: JoinGraph) -> tuple[str, ...]:
    """Keep the largest unambiguous ranked prefix that fits with its bridges.

    A connected tree of eight tables needs seven edges. A low-ranked,
    disconnected table must not suppress expansion for all earlier hits.
    Unused slots still carry the best remaining evidence for clarification.
    """
    candidates = ranked[:8]
    for count in range(len(candidates), 1, -1):
        prefix = candidates[:count]
        root = max(prefix, key=lambda t: rows[t])
        result = connect_tables(graph, root, [t for t in prefix if t != root], max_steps=7)
        if isinstance(result, Found):
            bridges = sorted(result.trees[0].tables.difference(prefix))
            return tuple(dict.fromkeys((*prefix, *bridges, *candidates[count:])))[:8]
    return candidates


def retrieve(
    question: str,
    bundle: ReleaseBundle,
    stale: StaleSet,
    *,
    tenant_key: str | None,
    session: Session,
) -> RetrievalResult:
    settings = get_settings()
    vocabulary = _Dictionary(bundle, stale, session)
    matches, residual = vocabulary.match(question)
    evidence: dict[_Entry, set[RetrievalSource]] = defaultdict(set)
    sources: dict[str, set[RetrievalSource]] = defaultdict(set)
    scores: Counter[str] = Counter()
    for entry in matches:
        evidence[entry].add("KEYWORD")

    # Missing tenant identity must never broaden an index lookup to all tenants.
    # Recheck returned keys against the release even if the index is older.
    hits: tuple[ValueHit, ...] = ()
    if tenant_key and residual and vocabulary.columns:
        found = search_values(
            session,
            datasource_id=settings.datasource_id,
            text_value=residual,
            tenant_key=tenant_key,
            limit=10,
            columns=vocabulary.columns,
        )
        hits = tuple(h for h in found if h.column_key in vocabulary.columns)[:10]
        for hit in hits:
            table = hit.column_key.split(".")[0]
            scores[table] += 2
            sources[table].add("VALUE")
            sources[hit.column_key].add("VALUE")
            for entry in vocabulary.dimensions[hit.column_key]:
                evidence[entry].add("VALUE")
            enum = vocabulary.enum_codes.get((hit.column_key, hit.value))
            if enum:
                evidence[enum].add("VALUE")

    model = bundle.semantic
    examples = _examples(question, model.examples(stale), settings.retrieval_example_k)
    for example_id in examples:
        referenced = set()
        for kind, name in sorted(model.example_dependencies(example_id)):
            if kind not in ("METRIC", "DIMENSION"):
                continue
            entry = _Entry("metric" if kind == "METRIC" else "dimension", name)
            if entry in vocabulary.anchors:
                evidence[entry].add("EXAMPLE")
                referenced.add(vocabulary.anchors[entry])
        scores.update(referenced)

    # Award the anchor bonus once per semantic object, even if the question,
    # a value and an example all identified the same dimension.
    for entry, origins in evidence.items():
        sources[entry.key].update(origins)
        anchor = vocabulary.anchors.get(entry)
        if anchor:
            scores[anchor] += 3
            sources[anchor].update(origins)
        elif entry.kind in ("schema", "enum"):
            table = entry.key.split(".")[0]
            scores[table] += int("KEYWORD" in origins)
            sources[table].update(origins)

    rows = {t.name: t.row_estimate or 0 for t in bundle.snapshot.tables}
    ranked = tuple(sorted(scores, key=lambda t: (-scores[t], -rows[t], t)))
    tables = _expand(ranked, rows, bundle.join_graph.without(stale))
    for bridge in set(tables).difference(ranked[:8]):
        sources[bridge].add("EXPANSION")

    return RetrievalResult(
        metrics=tuple(e.key for e in evidence if e.kind == "metric")[:15],
        dimensions=tuple(e.key for e in evidence if e.kind == "dimension")[:15],
        terms=tuple(e.key for e in evidence if e.kind == "term"),
        enum_values=tuple((e.key, e.code) for e in evidence if e.code is not None),
        tables=tables,
        matched_text={e.key: text for e, text in matches.items()},
        value_hits=hits,
        examples=examples,
        ranked_tables=ranked,
        scores=dict(scores),
        sources={name: tuple(sorted(origins)) for name, origins in sources.items()},
    )
