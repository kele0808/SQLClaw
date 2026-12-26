from dataclasses import replace

import pytest

from text2sql.evaluation.synthetic.generator import GeneratorConfig, generate


def test_repeatable_and_consistent() -> None:
    cfg = GeneratorConfig(work_orders_per_tenant=120)
    data = generate(cfg)
    assert data == generate(cfg)
    assert data != generate(replace(cfg, seed=42))
    assert len(data) == 13
    assert len(data["t_customer"]) == 900
    assert len(data["t_work_order"]) == 360
    for table, rows in data.items():
        pk = [row[1:] if table == "t_work_order_tag" else row[:1] for row in rows]
        assert pk == sorted(set(pk)), table
    last: dict[tuple[int, int], int] = {}
    for _, tenant, work, before, after, _, _changed in data["t_work_order_status_log"]:
        assert last.get((tenant, work)) == before
        last[tenant, work] = after
    for row in data["t_work_order"]:
        status, start, end = row[9], row[11], row[12]
        assert last[row[1], row[0]] == status
        assert (end is not None) == (status in (3, 5))
        assert end is None or end >= start
        assert (row[7] is None) == (status == 1)
        assert cfg.start <= start.date() <= cfg.end


def test_invalid_seed_configuration() -> None:
    with pytest.raises(ValueError):
        generate(GeneratorConfig(tenants=(1001, 1001)))


def test_production_cannot_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    from text2sql.evaluation.synthetic.seed import seed

    monkeypatch.setenv("T2S_ENV", "prod")
    monkeypatch.setenv("T2S_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("T2S_LLM_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("T2S_LLM_MODEL", "fixture")
    with pytest.raises(ValueError, match="dev or test"):
        seed("mysql57")
