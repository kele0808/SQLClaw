"""Deterministic metadata-only scale experiments. No MySQL access (Spec 03 E10)."""

import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from typing import Any, Literal

import yaml
from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot, save_snapshot
from text2sql.metadata.snapshot import SnapshotData, TableData
from text2sql.release.builder import build_candidate_release

_NEAR = {
    "t_work_order": ("t_service_ticket", "服务工单"),
    "t_work_process": ("t_service_action", "服务处理记录"),
    "t_customer": ("t_client", "客户档案"),
    "t_satisfaction": ("t_rating", "服务评价"),
    "t_employee": ("t_staff", "员工档案"),
}
_OTHER = (
    ("t_invoice", "财务发票"),
    ("t_stock_move", "库存调拨"),
    ("t_payroll", "人事薪资"),
    ("t_campaign", "营销活动"),
    ("t_purchase", "采购订单"),
)
_REVIEW = {
    "owner": "distractor-gen",
    "reviewer": "distractor-review",
    "reviewed_at": "2026-12-20",
    "status": "VERIFIED",
}


@dataclass(frozen=True)
class Distractor:
    kind: Literal["family", "near", "other"]
    table: TableData


def generate_tables(
    tables: Sequence[TableData], count: int, *, seed: int
) -> tuple[Distractor, ...]:
    if count <= 0:
        raise ValueError("positive distractor count required")
    candidates = sorted(
        (
            t
            for t in tables
            if t.table_type == "BASE TABLE" and {"id", "tenant_id"} <= {c.name for c in t.columns}
        ),
        key=lambda t: t.name,
    )
    dated = [
        t
        for t in candidates
        if any(c.data_type in ("date", "datetime", "timestamp") for c in t.columns)
    ]
    if not dated:
        raise ValueError("no dated ticket fixture tables")
    near = [t for t in dated if t.name in _NEAR] or dated
    rng = Random(seed)  # noqa: S311 - reproducible fixture only
    used = {t.name.lower() for t in tables}
    generated = []
    for i in range(count):
        kind: Literal["family", "near", "other"]
        if i < count // 5:
            kind = "family"
            template = rng.choice(candidates)
            stem = template.name
            label = f"{template.comment or '业务数据'}历史备份"
            suffix = f"_{2023 - i}"
        elif i < count * 3 // 5:
            kind = "near"
            template = rng.choice(near)
            stem, label = _NEAR.get(template.name, ("t_service", "服务记录"))
            suffix = ""
        else:
            kind = "other"
            template = rng.choice(dated)
            stem, label = rng.choice(_OTHER)
            suffix = ""
        name = stem[: 64 - len(suffix)] + suffix
        serial = 1
        while name.lower() in used:
            serial += 1
            suffix = f"_bak_{serial}" if kind == "family" else f"_v{serial}"
            name = stem[: 64 - len(suffix)] + suffix
        used.add(name.lower())
        columns = template.columns
        if kind != "family":
            # Keep identifiers and time for valid local metrics. Related tables
            # retain some vocabulary. Other domains only share generic fields.
            keep = {"id", "tenant_id"}
            time = next(c for c in columns if c.data_type in ("date", "timestamp", "datetime"))
            keep.add(time.name)
            if kind == "near":
                keep.update(
                    c.name
                    for c in columns
                    if c.name in {"status", "priority", "channel", "action", "score"}
                )
            columns = tuple(
                c.model_copy(update={"comment": label + " " + c.comment, "ordinal_position": pos})
                for pos, c in enumerate((c for c in columns if c.name in keep), 1)
            )
        table = template.model_copy(
            update=dict(
                name=name,
                comment=label,
                columns=columns,
                indexes=tuple(idx for idx in template.indexes if idx.is_primary),
                foreign_keys=(),
                row_estimate=0,
            )
        )
        generated.append(Distractor(kind, table))
    return tuple(generated)


def _write(path: Path, body: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(body, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _extend(directory: Path, items: tuple[Distractor, ...]) -> None:
    config = directory / "columns.yaml"
    annotations = yaml.safe_load(config.read_text(encoding="utf-8"))
    for item in items:
        annotations["columns"][item.table.name + ".tenant_id"] = {"role": "tenant_key"}
    _write(config, annotations)
    for i, item in enumerate(d for d in items if d.kind == "near"):
        table = item.table
        if i < len(items) // 5:
            name = f"service_count_{i}"
            time = next(
                c.name for c in table.columns if c.data_type in ("date", "datetime", "timestamp")
            )
            _write(
                directory / "metrics" / f"{name}.yaml",
                {
                    "metric": dict(
                        name=name,
                        display_name=f"{table.comment}量 {i}",
                        type="simple",
                        expression=dict(
                            aggregation="count_distinct", table=table.name, column="id"
                        ),
                        time_dimension=dict(column=time),
                        synonyms=[f"服务工单数量{i}"],
                        **_REVIEW,
                    )
                },
            )
        if i < len(items) // 10:
            name = f"service_group_{i}"
            column = next(
                (
                    c.name
                    for c in table.columns
                    if c.name in ("status", "channel", "priority", "action")
                ),
                "id",
            )
            _write(
                directory / "dimensions" / f"{name}.yaml",
                {
                    "dimension": dict(
                        name=name,
                        display_name=f"{table.comment}分类 {i}",
                        source=dict(table=table.name, column=column),
                        **_REVIEW,
                    )
                },
            )


def build_distractors(session: Session, *, count: int, seed: int = 7) -> int:
    settings = get_settings()
    source = settings.datasource_id
    derived = f"{source}__d{count}"
    if len(derived) > 64 or count <= 0:
        raise ValueError("invalid derived datasource")
    sid = latest_snapshot_id(session, source)
    if sid is None:
        raise ValueError("run metadata sync first")
    snapshot = load_snapshot(session, sid)
    # Drop database IDs and object UUIDs. The derived catalog owns its identities.
    data = SnapshotData.model_validate(snapshot.model_dump())
    items = generate_tables(data.tables, count, seed=seed)
    data = data.model_copy(
        update={"datasource_id": derived, "tables": data.tables + tuple(i.table for i in items)}
    )
    root = Path("build/distractors")
    root.mkdir(exist_ok=True, parents=True)
    with session.begin_nested(), TemporaryDirectory(dir=root) as stage:
        model = Path(stage) / derived
        shutil.copytree(settings.semantic_dir, model)
        _extend(model, items)
        saved = save_snapshot(session, data)
        rid = build_candidate_release(
            session,
            datasource_id=derived,
            snapshot_id=saved.snapshot_id,
            semantic_dir=model,
            created_by="distractor-gen",
            note=f"count={count} seed={seed}",
        )
        # Build from the clean staging tree. Previous exported files never
        # participate in validation when a definition is removed upstream.
        shutil.copytree(model, root / derived, dirs_exist_ok=True)
        return rid
