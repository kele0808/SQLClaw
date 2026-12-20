"""Deterministic ticket data. Tuple positions follow ticket_demo/schema.sql."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from random import Random
from typing import Any

type Rows = dict[str, list[tuple[Any, ...]]]
TABLES = (
    "t_tenant",
    "t_industry",
    "t_department",
    "t_employee",
    "t_customer",
    "t_work_order",
    "t_work_process",
    "t_work_order_status_log",
    "t_tag",
    "t_work_order_tag",
    "t_sla_policy",
    "t_satisfaction",
    "t_customer_contact_note",
)
INDUSTRIES = (
    "制造",
    "金融",
    "医疗",
    "零售",
    "汽车",
    "教育",
    "物流",
    "能源",
    "通信",
    "建筑",
    "农业",
    "软件",
)
DEPARTMENTS = (
    "服务中心",
    "技术中心",
    "一线服务",
    "客户成功",
    "质量保障",
    "研发支持",
    "运维支持",
    "数据支持",
)
TAGS = (
    "升级",
    "回访",
    "退款",
    "维修",
    "投诉",
    "续约",
    "咨询",
    "故障",
    "紧急",
    "跨区",
    "安装",
    "培训",
    "试用",
    "发票",
    "质保",
)
RESOLVE_MINUTES = (2880, 1440, 480, 120)
HISTORY = {1: (1,), 2: (1, 2), 3: (1, 2, 3), 4: (1, 4), 5: (1, 2, 3, 5)}


@dataclass(frozen=True)
class GeneratorConfig:
    seed: int = 20261120
    tenants: tuple[int, ...] = (1001, 1002, 1003)
    start: date = date(2024, 1, 1)
    end: date = date(2026, 6, 30)
    work_orders_per_tenant: int = 8000


def generate(config: GeneratorConfig) -> Rows:
    if not config.tenants or tuple(sorted(set(config.tenants))) != config.tenants:
        raise ValueError("tenant ids must be unique and sorted")
    if config.end < config.start or config.work_orders_per_tenant < 1:
        raise ValueError("invalid date range or order count")
    rng = Random(config.seed)  # noqa: S311 - reproducible test data only
    rows: Rows = {name: [] for name in TABLES}
    for tenant in config.tenants:
        _tenant(rows, tenant, config, rng)
    return rows


def _tenant(rows: Rows, tenant: int, cfg: GeneratorConfig, rng: Random) -> None:
    def add(table: str, *fields: object) -> int:
        key = len(rows[table]) + 1
        rows[table].append((key, tenant, *fields))
        return key

    start = datetime.combine(cfg.start, time.min)
    rows["t_tenant"].append((tenant, f"T{tenant}", f"示例租户{tenant}"))
    industries = [add("t_industry", f"I{i:02}", name) for i, name in enumerate(INDUSTRIES)]
    departments: list[int] = []
    for i, name in enumerate(DEPARTMENTS):
        parent = None if i < 2 else departments[int(i >= 5)]
        departments.append(add("t_department", name, parent, int(i == 7)))
    staff: list[int] = []
    for i in range(60):
        staff.append(
            add(
                "t_employee",
                f"E{i:03}",
                f"员工{i:03}",
                departments[i % 8],
                f"000{tenant}{i:04}",
                f"e{i}@t{tenant}.example",
                1,
                int(i == 59),
                start - timedelta(days=i),
            )
        )
    tags = [add("t_tag", name) for name in TAGS]
    for priority, minutes in enumerate(RESOLVE_MINUTES, 1):
        add("t_sla_policy", priority, minutes // 8, minutes)

    # Sample within the chosen industry so growth trends are visible through
    # both join paths. Some customers deliberately have no recorded industry.
    customers: list[list[tuple[int, int, int | None]]] = [[] for _ in industries]
    for i in range(300):
        group = i % len(industries)
        industry = None if i % 33 == 0 else industries[group]
        level = rng.randint(1, 3)
        name = "华东精密有限公司" if i == 1 and tenant == 1001 else f"示例企业{i % 285:03}"
        customer = add(
            "t_customer",
            name,
            industry,
            level,
            f"000{tenant}{i:04}",
            INDUSTRIES[(group + 1) % 12],
            int(i % 71 == 0),
            start,
        )
        customers[group].append((customer, level, industry))
        add("t_customer_contact_note", customer, "已完成首次回访", start)

    for i in range(cfg.work_orders_per_tenant):
        created = start + timedelta(
            days=rng.randint(0, (cfg.end - cfg.start).days), seconds=rng.randrange(86400)
        )
        weights = [12 + j * (created.year - cfg.start.year) for j in range(12)]
        group = rng.choices(range(12), weights=weights)[0]
        customer, level, industry = rng.choice(customers[group])
        order_industry = industries[group]
        if industry is not None and rng.random() < 0.08:
            order_industry = industries[(group + rng.randint(1, 11)) % 12]
        status = rng.choices((1, 2, 3, 4, 5), weights=(10, 36 - level * 6, 30 + level * 6, 9, 15))[
            0
        ]
        creator = rng.choice(staff)
        handler = None if status == 1 else rng.choice(staff)
        priority = rng.randint(1, 4)
        deadline = created + timedelta(minutes=RESOLVE_MINUTES[priority - 1])
        elapsed = timedelta(minutes=rng.randint(30, 3000))
        completed = created + elapsed if status in (3, 5) else None
        closed = created + elapsed + timedelta(hours=1) if status == 5 else None
        work = add(
            "t_work_order",
            f"W{i:06}",
            f"服务请求{i:06}",
            customer,
            order_industry,
            creator,
            handler,
            priority,
            status,
            rng.choice(("phone", "web", "email", "wechat")),
            created,
            completed,
            closed,
            deadline,
            1 if created.year == 2024 else status,
            int(rng.random() < 0.02),
        )
        previous = None
        for step, state in enumerate(HISTORY[status]):
            when = {3: completed, 5: closed}.get(state, created + step * elapsed / 3)
            add(
                "t_work_order_status_log",
                work,
                previous,
                state,
                creator if not step else handler,
                when,
            )
            previous = state
        count = rng.randint(1, 5)
        for j in range(count):
            operator = rng.choice(staff)
            duration = None if rng.random() < 0.05 else rng.randint(2, 40) + (operator - 1) % 8 * 5
            action = (
                "resolve"
                if completed and j == count - 1
                else rng.choice(("reply", "assign", "transfer"))
            )
            add(
                "t_work_process",
                work,
                operator,
                action,
                duration,
                created + elapsed * (j + 1) / count,
            )
        if rng.random() >= 0.3:
            for tag in sorted(rng.sample(tags, rng.choice((1, 1, 2, 2, 3)))):
                rows["t_work_order_tag"].append((tenant, work, tag))
        if completed and rng.random() < 0.6:
            add(
                "t_satisfaction",
                work,
                rng.randint(1, 5),
                "服务评价",
                completed + timedelta(hours=2),
            )
