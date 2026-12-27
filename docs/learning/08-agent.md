# 从问题理解到可追溯的查询结果

本页解释 [Spec 08](../specs/08-agent.md) 的本地查询流程。临时 echo 接口已移除。下面的测试可直接验证检索、模型调用、规划投票、实体查找、澄清、修复与结果解释，不依赖公开模型服务。

## 例子：本月按处理人统计工单量

1. [关键词检索](../../src/text2sql/retrieval/keyword.py) 同时保留“工单量”命中的术语和指标。按字符片段长度优先，“已完成工单数”不会再局部命中“工单数”。命中后用空格覆盖片段，避免把左右两个无关的词拼成一个新实体。
2. “处理人”使 employee 维度进入候选。维度还有创建人等角色，词典不替用户决定外键。语义目录给出 WORK_ORDER_HANDLER 和 WORK_ORDER_CREATOR 的标签，模型提出结构化草稿。角色缺失且规划器没有默认值时，返回带可选路径的 AMBIGUOUS_JOIN_ROLE。
3. [结构投票](../../src/text2sql/agent/voting.py) 在规划之后进行。三份方案中一份规划失败、两份归一化后相同，一致率是 2/3。若三份各不相同，且前两份只有角色不同，则进入 JOIN_ROLE 澄清。其他无法归为单一差异的情况取最早成功方案，附 LOW_AGREEMENT。
4. [澄清](../../src/text2sql/clarify/ambiguity.py) 保存 pending_ir 与每个选项的 edits。选择“按工单处理人”应用 SetJoinRole。编辑后还需按当前权限重新规划、通过网关，不能复用上一次的执行结果。

## 为什么名称要再查一次

索引收录的“华东精密有限公司”可能已更名或被删除。检索命中的名字只能用于构造候选范围。EntityResolver 先检查模型引用的名称是否出现在本轮原文、维度是否声明 entity_lookup、依赖是否仍有效，再按租户和标签列检索。键与名称由 Gateway.execute 在租户视图读取。维度表的默认过滤和普通分析查询一样生效。

| 查找结果 | 处理 |
| --- | --- |
| 没有记录 | 返回未找到，停止后续分析 |
| 只有一个客户 | 将键写入过滤条件，名称仅用于显示。简称和实际名称不同时保留警告 |
| 多个同名客户 | 按键升序最多给出三个选项，每项携带具体 ID，禁止默认选择 |
| 结果被截断且只看见一行 | 无法证明唯一性，要求更完整的名称 |

同一题的多个候选共用一个 EntityResolver。命中缓存只避免重复查找同一维度与原文，不能跨问题、跨租户或跨身份复用。重名实体优先于口径和关联角色，每轮只问一个问题。

## 模型请求的三个计数

| 事件 | 传输尝试 | 候选数 | 语义修复 |
| --- | --- | --- | --- |
| 首次响应合法 | 1 | 1 | 0 |
| 首次 503，第二次成功 | 2 | 1 | 0 |
| 首次 JSON 不合格，重问成功 | 2 | 1 | 0 |
| 第一份草稿规划失败，另两份成功，各一次请求 | 3 | 3 | 0 |

每份结构化响应最多重问一次。校验错误只用固定分类描述，避免把模型输出、字段路径或错误原值复制到新请求。按 §4.2，重问后仍不合法时整题失败。规划失败可以参与补采判断，模型服务失败不可改算成规划失败。

QueryBudget 在锁内预留每次请求声明的最大输出量，网络等待在锁外进行。收到响应时把预留量替换为服务端报告的实际输入及输出，失败响应有用量也记账。输入费用要收到响应才知道，因此可能发生单次超额，超额后丢弃结果并禁止后续调用。缺失用量的成功响应按服务不可用处理。外部服务已计费但未报告的部分无法从客户端精确还原。

HTTPX 的读取超时只覆盖一次等待。一个持续分块的响应可能一直不触发读取超时。适配器另用 asyncio.timeout 包住整个请求。同步 complete 需从普通线程调用，sample 的线程池负责隔离事件循环。自定义异步测试传输若跨候选共享，须支持不同线程与事件循环。正式传输每次调用独立创建并释放客户端。

## 提示词和数据边界

- 默认 fake 只接受脚本，生产配置拒绝 fake。openai_compatible 要求配置地址和模型名。模型访问密钥只在发送时读取。
- 数据区与问题区共用本次调用的随机 nonce。区域名必须是受控标识符。内容中的分隔符前缀会被替换。分隔符不能代替执行层授权。
- 标记可疑的注释需要完全相同文本的 ALLOW 记录。敏感列仅显示字段名、基础类型和警告，避免 ENUM 类型定义夹带实际值。
- 尚无真实数据出境结论。理解阶段只有离线 fake 可见过滤后的值索引候选，外部适配器默认省略该区。自然语言问题仍可能包含用户主动输入的数据，获批前不要将真实问题发到外部模型。
- 创建候选版本时按文件名顺序对五份 YAML 原始内容计算版本，并记录适配器和模型名。安装包和源码包含同一份文件。版本标识能发现变化，不能从哈希还原旧文件，复现时仍需对应代码版本。

## 复核入口与资料

```bash
uv run pytest tests/unit/llm tests/unit/retrieval tests/unit/agent -q
uv build --wheel
```

双版本测试会重建演示数据，仅在一次性 Compose 实例运行。

```bash
set -a
source .env.example
set +a
export T2S_TEST_SEED_DEMO=1
uv run pytest -m integration tests/integration/semantic/test_release.py tests/integration/evaluation/test_runner.py -q
```

- [检索实测与复现脚本](../research/07-retrieval-baseline.md) 给出了前八名与桥表补入后两种分母相同的指标。
- [HTTPX 超时文档](https://www.python-httpx.org/advanced/timeouts/) 和 [Python asyncio.timeout](https://docs.python.org/3.12/library/asyncio-task.html#timeouts) 说明分阶段超时与协程整体取消的区别。
- [DAIL-SQL](https://arxiv.org/abs/2308.15363) 讨论上下文示例选择，[CHASE-SQL](https://arxiv.org/abs/2410.01943) 讨论多候选生成与选择。SQLClaw 使用经复核的 IR 样例与有限次结构投票，成本收益仍需真实运行验证。

## 一条查询为什么会有多条审计记录

考虑只召回工单表的问题。隔离评测的脚本模型首次生成了从派生表读取员工编号的语句。只看最外层 SELECT 看不到员工表。网关先用正常规则解析物理来源，再将结果与本题的允许表、允许边求差集。即使租户账号本身有权读取员工编号，超出本题范围仍会留下 EDGE_NOT_VERIFIED 记录。修复后的 COUNT(*) 又要完整检查一次，成功才出现第二条执行记录。

[双版本用例](../../tests/integration/evaluation/fallback_checks.py) 还用同一关联 ID 发起一次独立的受限列查询，期望第三条记录为 PERMISSION_DENIED。这个请求没有触发修复。该用例曾发现默认过滤中残留了未召回表名。现在默认过滤、指标的锚点表与三级摘要都受检索范围约束。测试同时检查发给模型的首条请求和数据库中的审计记录，两处独立验证。

产品遇到 Unsupported 就返回 OUT_OF_COVERAGE。普通 Gateway 也拒绝 FALLBACK_SQL，即便调用人自称评测用户。只有本地运行器创建的 [EvaluationGateway](../../src/text2sql/evaluation/fallback.py) 接受这类请求。它核对合成数据指纹、租户凭据、数据库位置、版本及 release 对象。评测结果始终标为未经认证，不能作为正式口径导出。

## 修复如何停止

| 现象 | 下一步 | 原因 |
| --- | --- | --- |
| 指标名不存在 | 有额度时提出一份新 IR 并重新编译 | 新草稿仍可能引用受限字段 |
| 修复后加入 tenant_id 过滤 | 立即终止 | 租户由登录身份和数据库视图决定 |
| 连接版本与发布快照不符 | 保留 VERSION_UNSUPPORTED | 改写 SQL 无法恢复版本一致性 |
| 已通过校验，数据库报告字段消失 | 记录 EXECUTION_DRIFT | 只有在引用表范围内唯一命中才标字段，其他情况标相关表 |
| 返回零行 | 给出 EMPTY_RESULT | 改写过滤条件可能改变问题含义 |

[修复输入](../../src/text2sql/agent/repair.py) 去掉展示标签、说明、澄清选项和旧兜底信息。嵌套 IR 中识别到的实体标签若在其他字符串或规划诊断中再次出现，也会在编码前替换。原始用户问题仍作为独立数据区发送。语义修复共用一份额度，结构化 JSON 校验的重问另计。两者都消耗同一个查询的时间和 token 预算。

## 阅读结果报告

- 两位客户都叫“华东工贸”，客户键分别为 11 和 12。按名称检测重复会误报。校验器优先用客户键，键被脱敏时跳过这项判断。没有 IR 证据时，兜底结果不会擅自把文本列当成分组键。
- 完成率为 1 时合法，Decimal 的 1.000000000000000001 已经越界。不能先转换成 float。偏移列通过引用中的 @ 前缀部分找到原始定义，按相同范围检查。零行和整列 NULL 分开处理。
- 当 SQL 条件是 6 月 1 日零点至 7 月 1 日零点且不含结束时刻，中文显示为 6 月 1 日至 6 月 30 日。非零点的窗口保留时分秒。展示时不重新计算“本月”，避免历史查询跨月后发生变化。
- IR 的血缘复用编译器记录。评测 SQL 则解析网关实际执行的语句。COUNT(*) 没有具体列叶子，需要沿 FROM 和 JOIN 展开所使用的关系，排除未被引用的 CTE。没有可信时间窗口时不推断日期。
- 默认模板只说明维度、指标、行数和口径。可选解释任务默认关闭。单元测试仅用 FakeLLM 检查脱敏列排除、数值维度排除和统计量。开启前仍需项目的数据出域审查。

### 复现与延伸阅读

```bash
uv run pytest -q tests/security/test_fallback.py tests/security/test_nl_injection.py tests/unit/agent/test_repair.py tests/unit/agent/test_results.py
```

[SQLGlot lineage 源码与接口](https://sqlglot.com/sqlglot/lineage.html) 展示了如何从投影追溯列依赖。[Scope 实现](https://sqlglot.com/sqlglot/optimizer/scope.html) 解释了 selected_sources 的选择范围。对照 [SQLGlot 仓库](https://github.com/tobymao/sqlglot) 阅读时以项目 uv.lock 锁定版本为准。Python 的 [Decimal 文档](https://docs.python.org/3/library/decimal.html) 给出了浮点转换对边界判断的影响。

## 从 trace_id 还原一次查询

先找到主记录，再按 query_id 分别读事件与审计。不能把两张明细表直接按 query_id 拼起来统计。一次修复加一次成功理解可能有两条模型事件，预检和执行又有两条审计，直接连接会得到四行，重复计算 token 和执行次数。

| 表 | 每条记录代表什么 | 如何核查 |
| --- | --- | --- |
| query_execution | 一次提问 | 看 status、release_id、计划模式、调用次数与最终行数 |
| query_trace_event | 一个确定性节点或一次模型尝试 | 按 seq 查看错误类别和已报告用量 |
| query_audit | 一次网关预检或执行 | 看 action、outcome 和网关实际执行的语句 |

下面的只读示例在开发环境的系统库执行，使用 psql 变量传入查询 ID。示例刻意不读取问题、IR 和 SQL，这些字段可能含用户输入或业务字面量。

```sql
SELECT query_id, trace_id, release_id, status, llm_calls, repair_count,
       auto_execute, row_count, truncated
FROM query_execution WHERE query_id = :'query_id';

SELECT seq, node, status, llm_task, error_category, input_tokens, output_tokens
FROM query_trace_event WHERE query_id = :'query_id' ORDER BY seq;

SELECT action, outcome, error_category, row_count
FROM query_audit WHERE query_id = :'query_id' ORDER BY id;
```

### 追踪时间和事务

并发候选可能以不同顺序完成。seq 表示落库时的事件顺序，started_at 表示各次调用的真实开始时间。模型重试重新申请预算并记录新的 UTC 时间，超时判断使用单调时钟。没有返回 token 数的失败尝试仍然计入 llm_calls，事件中用量为 NULL。主记录的用量是已报告部分的和，不能据此推断失败免费。

[存储接口](../../src/text2sql/agent/store.py) 要求调用方管理事务。创建 running 记录后尽快提交。耗时的网络和业务库工作在事务外完成。写入节点时用 lock_running_query 获取行锁并刷新 ORM 身份映射，确保累计值来自最新记录。数据库还约束同一 query_id 的 seq 唯一。完成、预检、失败、拒绝或澄清后，后续写入不能重新打开该问题。

预检通过时保留网关限定后的 SQL 和口径，row_count 为 NULL。执行成功但没有命中时 row_count 为 0。完整数据只在同步调用栈返回。[存储集成测试](../../tests/integration/agent/test_store.py) 给结果行和生成解释放入同一个标记，再从新会话重新读取主表，确认标记未被复制。检索命中只记录列键。主记录中的问题、IR、澄清选项和 SQL 仍需按租户与身份保护，不可当成公开日志。

参考 [PostgreSQL 行锁](https://www.postgresql.org/docs/current/explicit-locking.html#LOCKING-ROWS) 与 [SQLAlchemy Session.get](https://docs.sqlalchemy.org/en/20/orm/session_api.html#sqlalchemy.orm.Session.get)。前者解释锁何时释放，后者说明 populate_existing 如何绕开身份映射的旧值。

## 通过本地命令执行一次预检

仅限已有系统库访问权的本地操作人员使用。先迁移到 0008，确保数据源有活跃发布、启用的身份、匹配的租户只读连接和独立 EXPLAIN 连接。示例中的 demo-user 需要换成已存在的身份。命令行用身份表决定角色和租户，不能作为面向用户的认证接口。

```bash
uv run python -m text2sql.agent ask --help
uv run python -m text2sql.agent ask "本月工单量" --user demo-user --as-of 2026-06-30 --dry-run
```

默认 fake 供应商需要测试代码注入脚本。空脚本会返回 LLM_UNAVAILABLE。要在线提问需配置已获准使用的模型服务。预检仍要理解问题、编译、校验和执行 EXPLAIN，涉及实体时也会进行授权的候选查找。去掉 --dry-run 才执行最终统计查询。终端最多展示前 20 行，execution.row_count 与 truncated 保留网关语义。问题和 SQL 可能含业务信息，请勿将完整输出贴入公共 issue。

### 节点与终止条件

[查询服务](../../src/text2sql/agent/service.py) 在入口建立主记录并固定发布版本。[图](../../src/text2sql/agent/graph.py) 通过条件边连接检索、理解、规划、执行和解释。每次提问构建独立的运行环境，模型、会话与连接池都不进入图状态。角色不明会返回澄清。后续传入修改后的完整 IR 时直接进入规划，仍要检查当前用户、发布版本和 STALE。

每次模型尝试只计入所属节点。一个节点可能对应多条事件。网关按绝对截止时间在排队、EXPLAIN、SELECT 前分别计算剩余时间，图在节点返回后再次检查。连接建立、驱动清理和审计提交仍可能占用额外时间，因此截止时间限制结果是否可交付，并不保证进程在该时刻停止。失败时服务另开短事务结束主记录。如果系统库也不可用，调用方只能收到脱敏错误。

### 无需线上模型的验证方式

在测试专用 Compose 环境执行下列命令。集成套件会重建演示数据。脚本模型固定返回工单量 IR，测试比较服务返回值与同一版本的编译执行结果，并检查关闭 explain_sql 后，响应隐藏 SQL、审计仍可关联。

```bash
uv run pytest tests/unit/agent tests/security/test_nl_injection.py -q
set -a
source .env.example
set +a
export T2S_TEST_SEED_DEMO=1
uv run pytest -m integration tests/integration/agent tests/integration/evaluation/test_runner.py -q
```

进一步阅读可参考 [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) 的状态更新和条件边，以及 [SQLAlchemy 事务管理](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html)。这套联调覆盖固定模型输出后的系统行为，模型对业务问题的理解准确率仍待独立评测。

### 将查询导出为本地 DRAFT

```bash
uv run python -m text2sql.agent export-example "$QUERY_ID" --by "$AUTHOR"
```

使用已实际执行并完成的 IR 查询 ID。--by 填写样例作者，不承担身份验证。工具仅供持有本地系统库权限的维护者使用。输出文件位于配置的语义目录下的 examples/ex_<查询 ID>.yaml。重复执行不会覆盖原文件。预检、失败、兜底或其他数据源的查询无法导出。

导出逻辑逐层遍历 source.ir，去掉假设、旧澄清和兜底说明，根据绑定版本中的实体定义清空实体过滤值，并清空展示标签。原始问题和其他过滤字面量会保留。**这份草稿仍可能包含客户名称、业务标识或其他敏感信息。** 共享前先人工改写问题并逐项检查过滤条件，再核对业务定义、验收题重复风险与审核人。DRAFT 不参与检索。导出不会自动提交文件，也不会更改原查询。

## 使用 AgentPredictor 对照服务结果

```bash
uv run python -m text2sql.evaluation run --help
uv run python -m text2sql.evaluation run --target mysql80 --predictor agent --questions acc_001
```

第二条命令在隔离的演示环境中运行。需要配置对应目标的完整活跃版本（或 --release 指定候选）、同一租户的评测与产品只读连接、独立成本检查连接，以及可用的模型适配器。脚本模型的复现入口是 tests/integration/evaluation/test_runner.py。命令行不会自动把验收答案填进模型响应。

- gold_sql 可以检查夹具和比较器，gold_ir 可以检查确定性编译器。agent 需要从原问题得到 IR。预测器不会把目标 SQL、标准 IR 或期望行为发给服务。
- ANSWER 直接使用服务返回的列名和结果行。零行仍然是有效结果。如果预测器只交回候选 SQL，运行器报错，禁止用夹具凭据重新执行。CLARIFY 还要比较澄清类型。产品的 OUT_OF_COVERAGE 对应 ABSTAIN，多轮题暂记 SKIPPED。
- 用量以持久化的尝试为准。llm_calls 统计所有模型请求，context_tokens 只累计理解任务报告的输入 token。重问与修复会产生额外尝试，不能直接把候选个数当成调用次数。
- 干扰表实验加载派生候选版本，保留快照的派生数据源标识。读值索引、成本检查和业务取数仍走原租户。派生快照中的表在真实库不存在时，不会写入原库的漂移标记。候选发布对象保持不变，避免污染后续缓存命中。

本入口测量产品默认行为。单独的隔离 SQL 兜底实验没有并入这份得分。脚本模型通过一题只说明数据、调用和审计路径联通，不能推导整个验收集的模型准确率。
