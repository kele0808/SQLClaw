# 从 MVP 到企业试点的实施路线

基线为 feat/text2sql-mvp 的 a0cd60a。沿用[架构第 23 章](../architecture.md)的阶段划分。验证过的范围是 MySQL 5.7/8.0 合成数据、脚本模型与个人表审批。50 题仍未独立复核，模拟模型不提供业务准确率证据。下列优先级用于排期，未来能力仍需单独确认规格。

## 第一批：让权限决定与账号状态一致

依据[已确认的个人表授权](../specs/07-gateway.md)与[契约 I7、§8](../specs/00-contracts.md)。现有请求在独立事务中完成鉴权。管理员通过鉴权、随后被降权、最后提交审批，这三个动作可能发生在不同的事务。仅依赖入口返回的角色会把过期权限带进写事务。

1. 在 tests/integration/security/test_authentication.py 用两个连接，在更新 last_used_at 前提交停用。预期旧密钥返回 401，停用后不写使用时间。避免用固定 sleep 猜测执行顺序。
2. 在 tests/integration/metadata/test_access_lifecycle.py 复用两版工单夹具。模拟已取得身份后停用、角色变更、申请人失效、自审与撤销。失败后重新查库检查状态与审计字段。
3. 在 security/authentication.py 使用单条条件 UPDATE RETURNING 从实际写入的记录生成身份。申请与审批复核账号 ID、用户、租户、角色和活动状态，使用 PostgreSQL 共享行锁保持到事务结束。申请与审批不持锁等待模型或业务查询。
4. 保持已发出 SELECT 的处理语义。此项仅解决认证和个人申请、审批写入的并发边界。已经通过入口验证的其他管理操作需要逐处审计。
5. CI 保留安全专项，同时覆盖静态检查、完整单元测试、wheel 和隔离数据库集成测试。工作流通过不代表仓库已配置保护规则。

## 第二批：核对发布和回滚证据

按 [D3 实施计划 §5–7](09-publication.md)覆盖公开指针入口、评测 worker 配置与历史发布记录。升级前先盘点每个数据源的历史版本，再演练切换。重点区分两种时间语义。

- 发布新候选要看最近一次 agent 评测。新一轮错配失败后，旧的通过记录失效。
- 恢复历史版本要看当次发布绑定的运行。开发激活和事后补跑均不能证明当时完成了评审。

现有证据只能对照进程配置。模型别名解析、题集审核、备份恢复与生产审批仍需单独验证。

## 第三批：个人审批遇到目录变更

见[个人表权限实施计划](personal-table-access.md#并发审批与目录同步)。已确认的 Spec 07 要求避免冲突决策并按 UUID 校验表。企业试点应分别演练以下顺序。

1. 先拒绝再收到迟到的批准。保留原拒绝记录，迟到的管理员收到 409。对撤销重复同一流程。
2. 先切回旧版本再提交旧页面的表申请。新增表即使还存在于 MySQL，只要已从当前版本移除，就不能继续申请。两个版本共用的表 UUID 仍可申请。
3. 先申请或批准，再启动目录写入。监控同一数据源的锁等待，检查事务提交后同步能继续。撤销不依赖目录写锁。这个保证仅覆盖已观测到的目录状态，缺失的 DDL 事件仍属于下表的自动演进工作。

## 第四批：核实重命名与恢复记录

[演进计划](09-evolution.md#同名重建和人工映射)列出两个需要在试点中分开复核的问题。第一，重命名确认能否真正改变下一次 Diff 的解释。第二，管理员的冻结理由和关联的变更事件是否都能追溯。

- 同一快照对中某个名字既删除又新增时，保留两条事件。重命名只接受明确消失的旧名和明确新增的新名。人工映射不会更新表 UUID，也不向新表转移授权。
- 原删除事件改为重命名后，引用该删除事件的未解决记录改指向同一快照对、同一对象的重命名事件。保留原始事件和人工冻结。升级后可用计划中的只读查询发现旧引用。
- 在隔离环境用开发激活的两份版本复核普通回滚和强制回滚。验证旧权限仍然无效，且还原旧版本后不能批准新身份的申请。正式环境还须满足第二批的发布证据要求。

这批检查以采集系统已观测到的变更为前提。尚未接入迁移事件或定时采集，不能从相同的两份快照推断中间没有重建。

## 第五批：处理乱序采集和漏掉的影响分析

[采集顺序](09-evolution.md#并发采集的提交顺序)与[自动对账](10-schema-reconciliation.md)解决两个不同问题。前者阻止过期采集退役新身份，后者让没有新增快照的检查仍能对照活跃版本复核影响。生产定时调度默认关闭。试点先用手动请求，核验同一检查的 job_id、trace_id、版本、映射和冻结，再决定外部调度时间窗口。

## 后续阶段与验收门槛

| 顺序 | 实际风险 | 拟交付与验收证据 |
| --- | --- | --- |
| P0 业务可信度 | 模型能生成合法 SQL 仍可能算错业务指标 | 按 [D7](09-acceptance.md)独立复核 50 题、固定模型和题集、双版本完整报告。逐项解释退化，未通过不得正式发布 |
| P0 身份与数据治理 | 长期密钥泄露、离职后残留授权、跨部门审批范围过宽 | 明确企业身份源和离职同步，评审 OIDC、短期凭证、到期授权与定期复核。以撤权到生效时延、历史访问拒绝与可追溯审批作为验收证据 |
| P0 发布与恢复 | 旧评测覆盖新变更，系统库故障丢失审计或授权 | 评审绑定指定运行和依赖摘要，区分环境审批人。实测数据库恢复、迁移回退和已撤销权限不复活。由业务负责人确定 RPO、RTO |
| P1 自动演进 | 手动同步有漂移盲区，重建同名表可能被误认 | Migration Hook 加定时快照及每日对账。先观察、标记、告警，再生成待审候选。测试漏报、重复、乱序和停机补偿。禁止自动转移授权或发布 |
| P1 稳定性与成本 | 多副本下单进程额度不能限制全局流量 | 按个人和数据源做并发与 token 预算，定义排队超时与背压。压测连接耗尽、模型限流和 worker 崩溃，记录 P95、错误率、成本及恢复时间 |
| P1 正确性 | 题型覆盖不足，关联扇出导致重复统计 | 扩展到 200 题以上，按错误分布扩 IR，加入数据异常量级校验。画像只产出候选关联，证据和人工复核后才生效 |
| P2 规模与平台 | 检索质量下降、运维定位困难 | 扩展至 500 题并测干扰表召回率。按测量结果选择混合检索与重排，引入脱敏追踪、看板和告警。多数据源及其他方言单独验收权限隔离 |

## 企业化决策依据

- [PostgreSQL 行锁冲突矩阵](https://www.postgresql.org/docs/current/explicit-locking.html#LOCKING-ROWS)解释为什么只防删除的 KEY SHARE 不能阻止修改角色。
- [NIST SP 800-207](https://csrc.nist.gov/pubs/sp/800/207/final)用于梳理身份、执行点与策略评估边界。
- [OpenID Connect Core](https://openid.net/specs/openid-connect-core-1_0.html)与 [SCIM RFC 7644](https://www.rfc-editor.org/rfc/rfc7644)分别覆盖登录身份和账号生命周期，两者都不能替代表 UUID 的个人授权。
- [Google SRE 的 SLO 实践](https://sre.google/workbook/implementing-slos/)和 [OpenTelemetry Python](https://github.com/open-telemetry/opentelemetry-python)用于规划可验证的可靠性目标与脱敏观测。

## 可重复验证

在独立的本地 Compose 测试环境执行。启用 T2S_TEST_SEED_DEMO=1 会重建示例库，请勿指向业务环境。两组测试使用不同的本地报告文件，不归档包含报错原文的 XML。

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q --junitxml=/tmp/sqlclaw-unit.xml
uv run python -m tests.ci_report /tmp/sqlclaw-unit.xml
uv build --wheel
docker compose -f deployment/compose.yaml up -d --wait
set -a
source .env.example
set +a
export T2S_TEST_SEED_DEMO=1
uv run pytest -m integration -q --junitxml=/tmp/sqlclaw-integration.xml
uv run python -m tests.ci_report /tmp/sqlclaw-integration.xml
```

检查 XML 是为了发现整组夹具被跳过但 pytest 仍然返回零的情况。未被 -m 选中的另一组测试由对应任务执行。CI 不允许选中后跳过、空报告、失败或错误。测试报告检查不能判断题库是否经过业务复核。自动演进的信号与对账边界见[调研 08](../research/08-enterprise-evolution.md)。
