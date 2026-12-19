from tests.metadata_factories import make_column, make_table
from text2sql.metadata.snapshot import ColumnData, ForeignKeyInfo, IndexInfo, TableData
from text2sql.metadata.value_index import normalize_value, plan_value_columns, query_terms


def _text(name: str, position: int, length: int = 32, **overrides: object) -> ColumnData:
    values: dict[str, object] = {
        "data_type": "varchar",
        "column_type": f"varchar({length})",
        "character_set": "utf8mb4",
        "collation": "utf8mb4_general_ci",
    }
    values.update(overrides)
    return make_column(name, position, **values)


def _customer(**overrides: object) -> TableData:
    columns = (
        make_column("id", 1, is_primary=True, is_unique=True),
        make_column("tenant_id", 2),
        _text("region", 3, comment="所属大区"),
        _text("customer_name", 4, 64, comment="客户名称"),
        _text("customer_code", 5),
        _text("contact_name", 6, comment="联系人姓名"),
        _text("remark", 7, 500),
        _text("level", 8, data_type="enum", column_type="enum('A','B','C')"),
        _text("profile", 9, data_type="text", column_type="text"),
        _text("parent_ref", 10),
        _text("serial", 11, is_unique=True),
    )
    fk = ForeignKeyInfo(
        name="fk_parent",
        columns=("parent_ref",),
        ref_table="t_parent",
        ref_columns=("ref",),
        on_update="",
        on_delete="",
    )
    values: dict[str, object] = {"foreign_keys": (fk,), "row_estimate": 1000}
    values.update(overrides)
    return make_table("t_customer", columns, **values)


def _reasons(tables: tuple[TableData, ...], **kwargs: object) -> dict[str, str | None]:
    options: dict[str, object] = {"tenant_column": "tenant_id", "max_rows": 1_000_000}
    options.update(kwargs)
    decisions = plan_value_columns(tables, **options)  # type: ignore[arg-type]
    return {d.key: d.skip_reason for d in decisions}


def test_rules_per_column() -> None:
    assert _reasons((_customer(),)) == {
        "t_customer.region": None,
        "t_customer.customer_name": None,
        "t_customer.customer_code": "NAME_PATTERN",
        "t_customer.contact_name": "SENSITIVE_HINT",
        "t_customer.remark": "TYPE_TOO_LONG",
        "t_customer.level": None,
        "t_customer.profile": "TYPE_TOO_LONG",
        "t_customer.parent_ref": "KEY_COLUMN",
        "t_customer.serial": "KEY_COLUMN",
    }


def test_decisions_carry_the_tenant_column() -> None:
    (first, *_) = plan_value_columns((_customer(),), tenant_column="TENANT_ID", max_rows=10**6)
    assert first.tenant_column == "tenant_id"
    assert first.eligible
    assert first.path == "normal"


def test_table_level_reasons() -> None:
    no_tenant = make_table("t_tag", (make_column("id", 1, is_primary=True), _text("tag", 2)))
    view = make_table("v_customer", (_text("region", 1),), table_type="VIEW")
    assert _reasons((no_tenant, view)) == {
        "t_tag.tag": "NO_TENANT_KEY",
        "v_customer.region": "VIEW",
    }
    assert _reasons((no_tenant,), tenant_column=None) == {"t_tag.tag": None}


def _index(
    name: str,
    *columns: str,
    sub_parts: tuple[int | None, ...] = (),
    index_type: str = "BTREE",
) -> IndexInfo:
    return IndexInfo(
        name=name,
        is_primary=False,
        is_unique=False,
        columns=columns,
        sub_parts=sub_parts or (None,) * len(columns),
        index_type=index_type,
    )


def _big_customer() -> TableData:
    return _customer(
        row_estimate=5_000_000,
        indexes=(
            _index("ix_tenant_region", "tenant_id", "region"),
            _index("ix_tenant_name", "tenant_id", "customer_name", sub_parts=(None, 8)),
            _index("ix_level", "level"),
            _index("ft_profile", "profile", index_type="FULLTEXT"),
        ),
    )


def test_big_tables_need_a_full_leading_index() -> None:
    decisions = {
        d.key: d
        for d in plan_value_columns((_big_customer(),), tenant_column="tenant_id", max_rows=10**6)
    }
    assert decisions["t_customer.region"].skip_reason is None
    assert decisions["t_customer.region"].path == "big_table"
    # Prefix index: MySQL cannot loose-scan `customer_name(8)`.
    assert decisions["t_customer.customer_name"].skip_reason == "BIG_TABLE_NO_INDEX"
    # `level` leads its own index, but the tenant column has to come first.
    assert decisions["t_customer.level"].skip_reason == "BIG_TABLE_NO_INDEX"
    # Other rules are reported first; only an index can fix BIG_TABLE_NO_INDEX.
    assert decisions["t_customer.customer_code"].skip_reason == "NAME_PATTERN"
    assert decisions["t_customer.remark"].skip_reason == "TYPE_TOO_LONG"
    assert decisions["t_customer.parent_ref"].skip_reason == "KEY_COLUMN"


def test_big_table_rule_without_tenant_and_with_include() -> None:
    single = _reasons((_big_customer(),), tenant_column=None)
    assert single["t_customer.level"] is None
    assert single["t_customer.region"] == "BIG_TABLE_NO_INDEX"  # second column of its index
    lifted = _reasons((_big_customer(),), include={"t_customer.remark", "t_customer.profile"})
    assert lifted["t_customer.remark"] == "BIG_TABLE_NO_INDEX"
    assert lifted["t_customer.profile"] == "BIG_TABLE_NO_INDEX"  # FULLTEXT is not BTREE


def test_live_row_estimates_override_the_snapshot() -> None:
    tag = make_table("t_tag", (make_column("tenant_id", 1), _text("tag", 2)), row_estimate=10)
    view = make_table("v_customer", (_text("region", 1),), table_type="VIEW")
    tables = (_customer(row_estimate=1000), tag, view)

    live = {
        d.key: d
        for d in plan_value_columns(
            tables,
            tenant_column="tenant_id",
            max_rows=10**6,
            row_estimates={"t_customer": 5_000_000},  # t_tag dropped since the snapshot
        )
    }
    assert live["t_customer.region"].path == "big_table"
    assert live["t_customer.region"].skip_reason == "BIG_TABLE_NO_INDEX"
    assert live["t_tag.tag"].skip_reason == "TABLE_GONE"
    assert live["v_customer.region"].skip_reason == "VIEW"  # views are not in TABLE_ROWS

    fallback = _reasons(tables, row_estimates={"t_customer": None, "t_tag": 10})
    assert fallback["t_customer.region"] is None  # NULL TABLE_ROWS -> snapshot's 1000
    assert fallback["t_tag.tag"] is None


def test_include_lifts_soft_rules_and_exclude_always_wins() -> None:
    reasons = _reasons(
        (_customer(),),
        include={"t_customer.contact_name", "t_customer.customer_code", "t_customer.serial"},
        exclude={"t_customer.region"},
    )
    assert reasons["t_customer.contact_name"] is None
    assert reasons["t_customer.customer_code"] is None
    assert reasons["t_customer.serial"] == "KEY_COLUMN"
    assert reasons["t_customer.region"] == "EXCLUDED"


def test_normalize_value() -> None:
    assert normalize_value("  ＷeChat \t 支付 ") == "wechat 支付"
    assert normalize_value("华东区") == "华东区"


def test_query_terms_cover_every_substring_longest_first() -> None:
    terms = query_terms("华东区，上月 WeChat")
    assert terms.spans == ("华东区", "上月", "wechat")
    assert terms.grams[0] == normalize_value("华东区，上月 WeChat")
    assert terms.grams.index("wechat") < terms.grams.index("chat")
    assert {"华东区", "华东", "东区", "上月", "chat"} <= set(terms.grams)
    assert "华" not in terms.grams


def test_query_terms_are_capped() -> None:
    assert len(query_terms("一二三四五六七八九十" * 20, max_grams=50).grams) == 50


def test_sensitive_suffixes_without_separator() -> None:
    table = make_table("t", (_text("userPassword", 1), _text("accessToken", 2)))
    assert _reasons((table,), tenant_column=None) == {
        "t.userPassword": "NAME_PATTERN",
        "t.accessToken": "NAME_PATTERN",
    }


def test_exact_terms_include_multiword_and_punctuated_values() -> None:
    assert {"new york", "a-10"} <= set(query_terms("查 New   York 的 A-10").grams)
