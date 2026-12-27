# Spec 09 实施计划

> 依据[已确认的交付规格](../specs/09-delivery.md)、[架构第 17.5、20、21 章](../architecture.md)与[跨模块契约](../specs/00-contracts.md)。按 Superpowers 的计划、先写失败测试、实现、复核和验收顺序在当前分支推进。待确认建议不替代已确认正文。

## 1　交付顺序与边界

按最新优先级先交付[个人表权限](personal-table-access.md)和 [D2 Schema 演进](09-evolution.md)。已完成的 D1 输入模型与测试继续保留。后续打通有身份校验的提问、历史查询和续问。D1 与 D4 共享同一套所有权规则，避免界面和服务各自解释权限边界。随后做 D3 的发布门禁和回滚，以及 D4 剩余管理接口。最后验证静态页面、Compose 应用容器、双版本评测和验收归档。每个阶段独立维护测试证据。演示夹具可重复构建，正式发布需要真实评测与独立业务确认。

**不在当前范围**　不同租户之间的会话共享、历史结果缓存、自动重命名、主动轮询同步与异步取消。服务继续只处理进程配置的数据源。未配置模型时允许跑脚本模型测试，不能用伪造的分数或临时绕过门禁开启正式发布。

## 2　D1 会话归属与并发

**验收场景**　用户甲发起一个只读查询，用户乙猜到 ID 仍不能继续。管理员可以查看同租户历史，不能代替原用户发起续问。用户甲的角色从 pii_viewer 改为 analyst 后，新的网关请求只携带本轮身份。任何一轮均不得继承 SQL、执行凭据、先前的许可判断或结果数据。

- [ ] tests/integration/delivery/test_conversation.py 先在专用 PostgreSQL 写同租户两人、异租户、不同数据源和不可见会话。验证读取规则与续问规则分离，跨边界统一返回 NOT_FOUND。确认会话元数据不包含角色、密钥或业务返回值。
- [ ] migrations/versions/0009_delivery.py 创建 conversation 并为 query_execution.conversation_id 增加可空外键。保留历史无会话记录。旧版本若已写入有效会话 ID，按现有归属回填。发生同 ID 跨租户冲突时不可合并。降级先解除外键。运行迁移往返与 ORM 一致性检查。
- [ ] conversation/models.py、conversation/store.py 绑定用户、租户和数据源。按 conversation_id 锁定会话行，只在创建查询的短事务内更新 last_query_id，避免响应先后顺序导致指针回退。首轮 turn_index 为 0，最多允许 20 轮。校验父记录必须在同一会话内，拒绝进行中的父查询。
- [ ] agent/service.py 在开始事务中关联会话，持久化失败时整体回滚。CLI 和历史内部调用允许无会话。公开 API 首轮必须得到会话 ID。查询执行期间不持有会话锁。

## 3　D1 口径调整、澄清与自然语言编辑

- [ ] tests/unit/delivery/test_continue.py 覆盖四选一输入、未知选项、实体无默认选项、跨角色调整、无效编辑、20 轮边界和父状态。ContinueRequest 的手工 edits 仅允许 set_time_field、set_time_range 与 set_join_role。页面不能通过传入复杂操作切换指标或注入原始 SQL。
- [ ] conversation/service.py 根据持久化的 pending_ir 与选项执行受限编辑。不能从请求中接收整份父计划。对已终止的失败或拒绝仅允许新问题，禁止重用旧 SQL。重新绑定当前活跃发布。旧口径失效时提示重新提问，不能让模型悄悄替换业务指标。
- [ ] prompts/edit_ir.yaml 与 conversation/edit_understanding.py 按明确的 EDIT、NEW_QUESTION、UNRESOLVABLE 分支处理自然语言。模型只接收允许的目录、父 IR、追问和必要的澄清文本。用户说“第一行的客户”时停止，不回传结果。统一记录本轮用量。
- [ ] conversation/adjustments.py 为有默认口径的查询返回可授权的替代路径与日期范围，排除过期、废弃与受限字段。使用固定基准日验证修改一项不会清空未修改的口径。

## 4　D4 查询与历史接口

- [ ] api/routes/query.py 复用 get_principal 和标准错误体。POST /query 的四种业务终态都返回 200。无身份或请求非法时在执行前返回 401 或 422。history 与 trace 只展示规格列出的元数据，禁止返回历史数据、提示词、原始驱动诊断或检索证据。
- [ ] 测试继续查询、反馈与历史读取的权限差异。通过 TestClient 与真实 PostgreSQL 记录核对请求 trace_id 与审计。确认没有 API Key 写入主表、日志和返回体。

## 5　后续交付检查点

| 范围 | 实施入口 | 关键验收 |
| --- | --- | --- |
| D2 | metadata/evolution | 显式重命名、重复 Diff、受影响依赖与 STALE 写入 |
| D3 | metadata/publisher | 评测版本一致、未解释退化拦截、回滚前检查和事务原子性 |
| D4 | api/routes | 普通用户与管理员授权、队列参数约束、指标分母与时间窗口 |
| D5 | apps/frontend | 查询、澄清、口径调整与反馈，业务文本按原文渲染 |
| D6 | deployment | 应用镜像、健康探针和独立 worker 连接验证 |
| D7 | 双版本验收 | 归档问题集版本、数据指纹、SQL 审计与评测结论，明确未满足的外部条件 |
