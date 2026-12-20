"""Cross-version checksums of the synthetic fixture only (Spec 03 §4.2)."""

import hashlib
import json

from sqlalchemy import Connection, DateTime, MetaData, Table, case, func, select, text

from text2sql.evaluation.synthetic.generator import TABLES

type Fingerprint = dict[str, tuple[int, int]]


def compute(conn: Connection) -> Fingerprint:
    result: Fingerprint = {}
    metadata = MetaData()
    for name in TABLES:
        table = Table(name, metadata, autoload_with=conn)
        # CONCAT_WS silently discards NULLs. Preserve their position explicitly.
        fields = [
            case(
                (c.is_(None), r"\N"),
                else_=func.date_format(c, "%Y-%m-%d %H:%i:%s")
                if isinstance(c.type, DateTime)
                else func.convert(c, text("CHAR")),
            )
            for c in table.c
        ]
        count, checksum = conn.execute(
            select(func.count(), func.sum(func.crc32(func.concat_ws("|", *fields)))).select_from(
                table
            )
        ).one()
        result[name] = int(count), int(checksum or 0)
    return result


def read_fingerprint(conn: Connection) -> str:
    rows = conn.execute(
        text("SELECT table_name, row_count, checksum FROM _t2s_fingerprint ORDER BY table_name")
    )
    data = [(name, int(n), int(checksum)) for name, n, checksum in rows]
    if [name for name, _, _ in data] != sorted(TABLES):
        raise ValueError("incomplete fixture fingerprint")
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()
