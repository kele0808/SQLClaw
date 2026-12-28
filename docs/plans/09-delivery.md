# Spec 09 实施计划

> 依据[已确认的交付规格](../specs/09-delivery.md)、[架构第 17.5、20、21 章](../architecture.md)与[跨模块契约](../specs/00-contracts.md)。按 Superpowers 的计划、先写失败测试、实现、复核和验收顺序在当前分支推进。待确认建议不替代已确认正文。

## 1　交付顺序与边界

按最新优先级先交付[个人表权限](personal-table-access.md)和 [D2 Schema 演进](09-evolution.md)。D1 与 D4 的第一批接口打通有身份校验的提问、历史查询和续问。D1 与 D4 共享同一套所有权规则，避免界面和服务各自解释权限边界。随后做 D3 的发布门禁和回滚，以及 D4 剩余管理接口。最后验证静态页面、Compose 应用容器、双版本评测和验收归档。每个阶段独立维护测试证据。演示夹具可重复构建，正式发布需要真实评测与独立业务确认。

**不在当前范围**　不同租户之间的会话共享、历史结果缓存、自动重命名、主动轮询同步与异步取消。服务继续只处理进程配置的数据源。未配置模型时允许跑脚本模型测试，不能用伪造的分数或临时绕过门禁开启正式发布。

## 2　D1 会话归属与并发

**验收场景**　用户甲发起一个只读查询，用户乙猜到 ID 仍不能继续。管理员可以查看同租户历史，不能代替原用户发起续问。用户甲的角色从 pii_viewer 改为 analyst 后，新的网关请求只携带本轮身份。任何一轮均不得继承 SQL、执行凭据、先前的许可判断或结果数据。

- [x] tests/integration/delivery/test_conversation.py 先在专用 PostgreSQL 写同租户两人、异租户、不同数据源和不可见会话。验证读取规则与续问规则分离，跨边界统一返回 NOT_FOUND。确认会话元数据不包含角色、密钥或业务返回值。
- [x] migrations/versions/0009_delivery.py 创建 conversation 并为 query_execution.conversation_id 增加可空外键。保留历史无会话记录。旧版本若已写入有效会话 ID，按现有归属回填。发生同 ID 跨租户冲突时不可合并。降级先解除外键。运行迁移往返与 ORM 一致性检查。
- [x] conversation/models.py、conversation/store.py 绑定用户、租户和数据源。按 conversation_id 锁定会话行，只在创建查询的短事务内更新 last_query_id，避免响应先后顺序导致指针回退。首轮 turn_index 为 0，最多允许 20 轮。校验父记录必须在同一会话内，拒绝进行中的父查询。
- [x] agent/service.py 在开始事务中关联会话，持久化失败时整体回滚。CLI 和历史内部调用允许无会话。公开 API 首轮必须得到会话 ID。查询执行期间不持有会话锁。

## 3　D1 口径调整、澄清与自然语言编辑

- [x] tests/unit/delivery/ 和 tests/integration/delivery/ 覆盖四选一输入、未知选项、实体无默认选项、跨角色调整、无效编辑、20 轮边界和父状态。ContinueRequest 的手工 edits 仅允许 set_time_field、set_time_range 与 set_join_role。页面不能通过传入复杂操作切换指标或注入原始 SQL。
- [x] conversation/service.py 和 conversation/edit_understanding.py 根据持久化的 pending_ir 与选项执行受限编辑。不能从请求中接收整份父计划。对已终止的失败或拒绝仅允许新问题，禁止重用旧 SQL。重新绑定当前活跃发布。旧口径失效时提示重新提问，不能让模型悄悄替换业务指标。
- [x] prompts/edit_ir.yaml 与 conversation/edit_understanding.py 按明确的 EDIT、NEW_QUESTION、UNRESOLVABLE 分支处理自然语言。模型只接收允许的目录、父 IR、追问和必要的澄清文本。用户说“第一行的客户”时停止，不回传结果。统一记录本轮用量。
- [x] conversation/adjustments.py 为有默认口径的查询返回可授权的替代路径与日期范围，排除过期、废弃与受限字段。使用固定基准日验证修改一项不会清空未修改的口径。

## 4　D4 查询与历史接口

- [x] api/routes/query.py 复用 get_principal 和标准错误体。POST /query 的四种业务终态都返回 200。无身份或请求非法时在执行前返回 401 或 422。history 与 trace 只展示规格列出的元数据，禁止返回历史数据、提示词、原始驱动诊断或检索证据。
- [x] 测试继续查询、反馈与历史读取的权限差异。通过 TestClient 与真实 PostgreSQL 记录核对请求 trace_id 与审计。确认没有 API Key 写入主表、日志和返回体。

## 5　后续交付检查点

| 范围 | 实施入口 | 关键验收 |
| --- | --- | --- |
| D2 | metadata/evolution | 显式重命名、重复 Diff、受影响依赖与 STALE 写入 |
| D3 | metadata/publisher | 评测版本一致、未解释退化拦截、回滚前检查和事务原子性 |
| D4 | api/routes | 普通用户与管理员授权、队列参数约束、指标分母与时间窗口 |
| D5 | apps/frontend | 查询、澄清、口径调整与反馈，业务文本按原文渲染 |
| D6 | deployment | 应用镜像、健康探针和独立 worker 连接验证 |
| D7 | 双版本验收 | 归档问题集版本、数据指纹、SQL 审计与评测结论，明确未满足的外部条件 |


## 6　D1 与 D4 首批接口的验证记录

### 从失败用例到实现

- 初次调用 POST /query 时路由缺失。先用真实 PostgreSQL 写入同一租户的两个普通用户和一位管理员，再用另一个租户的管理员验证边界。并发测试通过 Barrier 让两个客户端同时从同一父查询续问。有效结果必须恰好一条，另一条为 409，数据库里不能有多建的 running 查询。
- 已规划 IR 中时间范围有值，旧实现再次规划时会丢失 DEFAULT_TIME_RANGE。单元测试先复现丢失，再验证继承的范围仍须与当前定义相同。只复用标记，展示文案由本轮重新生成。用户选择明确的时间范围时移除标记。
- 口径调整的测试目录含完成时间、关闭时间和 SLA 截止时间。完成时间失效后仍可选择其他两个日期字段。调整建议按本轮目录逐项试规划，不能向用户展示已失效的边。
- HTTP 链路使用脚本模型和真实 MySQL，分别询问各渠道工单数、只看已完成的、按数量倒序，再按完成时间统计。最后一步不发模型请求。管理员撤销工单表权限后，读取历史得到 403，再次续问得到 rejected，模型调用计数为零。
- 评测执行 acc_042、acc_043、acc_044。两版 MySQL 各验证原始目录和附加 10 张干扰表的版本。以执行结果为准，脚本化回复只用于复现链路，不计作真实模型准确率。

### 版本和运维

0009 创建会话并回填历史归属，0009a 单独创建反馈表。迁移以完整归属分组；同一会话号对应多个主体时会触发主键冲突并回滚，部署人员必须先核实原始记录。explain_sql 旧记录默认关闭。降级之前备份会话与反馈，避免丢失追踪信息。

本轮增加数据源查询、管理员触发同步和任务状态读取。同步的操作者、数据源和任务类型都由服务端确定。任务状态仅返回摘要与追踪编号，驱动原文和 payload 留在系统库。使用示例见[多轮修改与追踪](../learning/10-conversation.md)。

### 参考资料

- [PostgreSQL 行级锁](https://www.postgresql.org/docs/current/explicit-locking.html#LOCKING-ROWS)说明并发更新的等待和锁释放条件。
- [SParC](https://aclanthology.org/P19-1443/) 与 [CoSQL](https://aclanthology.org/D19-1204/) 讨论上下文相关问题和对话式查询评测。
- [FastAPI 响应模型](https://fastapi.tiangolo.com/tutorial/response-model/)说明如何限制返回字段。应用还需单独执行对象归属和当前授权检查。

## 7　发布、管理接口与交付验证

- D3 的[发布计划](09-publication.md)解释如何选择对照运行、检查当前结构、处理重复漂移和记录强制回滚。管理入口共用同一个事务服务。测试结果不能充当正式发布凭证。
- D4 的管理接口覆盖候选构建、查询、发布、回滚与评测入队。评测任务只收 predictor、release_id。目标版本从快照推导，requested_by 取登录身份，查询任务时重新验证 release 的来源。
- D5 的[查询页面计划](09-query-ui.md)覆盖个人表申请与查询交互。D6 的[容器计划](09-container.md)说明进程启动顺序与开发凭证边界。
- D7 仍需业务审核全部 50 题、配置已批准的模型并在两个目标库获得真实通过结论。禁止把单元测试、模拟模型调用或 gold_sql 跑分归档为验收通过。

### D4 指标计算计划与样例

先在 PostgreSQL 插入八条记录。排除其他租户、窗口外记录和离线评测主体后剩五条。一条失败的兜底也进入分子，fallback_ratio 为 1/5。三次澄清里仅两次已等待满 24 小时，其中一次有及时回复，放弃率为 1/2。同一个问题在同一类别下修复两次只算一次，防止多次调用放大成功率。让 P95 对 100、200、300、400、500 毫秒返回 480，验证连续分位数插值。

GET /api/v1/metrics?days=7 是管理员接口。days 可取 1 到 3650，按请求时间向前滚动。一个 PostgreSQL 语句读取同一快照。结果只包含计数、比例和耗时，不返回问题、SQL、执行结果或主体标识。

| 字段 | 口径 |
| --- | --- |
| total、by_status | 本租户、本数据源的在线请求，包括尚未结束的请求 |
| fallback_ratio、fallback_by_reason | 总兜底数或某个原因的兜底数除以全部请求，缺少原因归入 UNKNOWN |
| clarification_ratio、abandonment_ratio | 澄清数除以全部请求。放弃率只统计结束满 24 小时的澄清，检查同一人在随后 24 小时内有无直接续问 |
| adjustment_ratio | 携带 edits 的续问占已记录该信号的续问比例。自然语言中出现“调整统计口径”不算结构化操作 |
| repair_success | 按追踪中的 repair_category 分组，发生修复且最终完成的查询占该类别已结束查询的比例 |
| p50_ms、p95_ms、llm_tokens、trace_coverage | 已结束查询耗时分位数、输入输出 token 总和、有非空 trace_id 的请求占比 |
| open_stale | 数据源当前所有未解决标记。这个值不受时间窗口限制 |
| draft_ratio | 有实际执行结果且记录了口径状态的查询中，使用 DRAFT 指标、维度或枚举的比例。零行结果也计入，预览排除 |

分母为空返回 null，分组没有样本返回空对象。迁移 0009b 为历史请求保留未知值，不从问题文本反推操作，也不使用当前语义定义改写历史。DRAFT 与 REVIEWING 同样可能显示未确认提示，指标只计 DRAFT。

参考 [PostgreSQL 聚合函数](https://www.postgresql.org/docs/current/functions-aggregate.html)和 [时间函数](https://www.postgresql.org/docs/current/functions-datetime.html)。now() 适用于统计窗口。重复漂移与候选创建的先后顺序使用 clock_timestamp()，因为一个事务里的 now() 始终相同。
