# Spec 08 Agent 实施计划

> 按 Superpowers writing-plans 与 executing-plans 在当前分支连续推进。依据 [Spec 08](../specs/08-agent.md)、[契约 §5](../specs/00-contracts.md) 与架构 §9.4、§11.6。每项先跑失败用例，记录实际通过范围。

**目标**　将用户问题经受限上下文、模型理解、确定性规划和网关变成可追溯回答。先实现无网络可验证的模型边界，待节点、持久化和授权齐备再替换 echo。

**已定边界**　产品对 Unsupported 弃答。只有隔离合成评测能生成和修复非认证 SQL。检索结果、模型意图、用户角色和历史查询均不授予评测资格。保留两版 MySQL 与既有审计链。

## 1　配置与模型契约（A1）

- [x] 在 tests/unit/llm/test_calls.py 构造缺模型、缺地址、生产 fake 和越界采样数。先观察拒绝缺失，再在 core/config.py 加 §4.1 字段及启动校验。原有模拟生产测试使用不可联网的占位模型地址，确保仍检验原有保护。
- [x] llm/base.py 定义 LLMRequest、LLMResponse、LLMProvider 和工厂。llm/providers/fake.py 按任务隔离脚本，保留请求副本，覆盖回调与队列耗尽。每个查询独立实例共享本题预算，禁止跨请求缓存。
- [x] llm/structured.py 用 output_model 的 JSON Schema 验证。先返回含私密值的错误 JSON 再返回有效值，断言重问只附安全错误、用量累计、原消息不变。连续失败只发两次，错误码 LLM_OUTPUT_INVALID。

## 2　传输、时限与用量（A1）

- [x] tests/unit/llm/test_http.py 通过 httpx.MockTransport 捕获路径、认证头和 JSON。llm/providers/openai_compatible.py 只调用 chat/completions，不引入 SDK，不在异常中回显上游响应。
- [x] 固定时钟测试 429 等一秒后成功、无 Retry-After、等待超出时限、5xx、连接超时和 4xx。传输最多两次；重问另算一次，任何重复前须容纳完整超时时间。
- [x] 以 10 token 总额测试首次用量为 7 后再次申请 4，被拒绝时请求数不增加。尝试记录只保留任务、用量、耗时、错误类别，供 A11 写入追踪表。缺失用量不可按零成本成功。
- [x] 运行 `uv run pytest tests/unit/llm -q`，无需外部模型，限流等待使用模拟时钟，流式取消使用短真实时限。

## 3　提示词与发布绑定（A1、A2）

- [x] prompts/*.yaml 对应五类任务，llm/prompts.py 按文件名排序、原始字节哈希，源码和 wheel 均能读取。测试改动任一文件会改变 p_ 前缀版本。
- [x] release/builder.py 在候选事务中记录 prompt_version 和 model_version，创建候选不发网络请求。运行 `uv run pytest -m integration tests/integration/semantic/test_release.py -q`，验证两版快照与不可变版本复用。
- [x] llm/context_builder.py 将指令与数据分离，问题单独封装。tests/unit/llm/test_context.py 注入伪造结束符和非法区名，断言随机边界、转义、无指令拼接。llm/sanitizer.py 限制敏感列与未复核注释，禁止传入原始数据库异常。
- [x] 验证产品无法调用 fallback_sql 或 repair_sql，隔离评测才可显式启用。用 FakeLLM 的零请求断言证明在模型调用前拒绝。

## 4　后续依赖和验收入口

- [x] A3 在 retrieval/keyword.py、schema_summary.py 复用语义对象、STALE、租户值索引、可见注释和 Join Graph。验证最长匹配、来源、表族折叠与 top 8。用 acc_022 检查跨表召回，不把金标准放进提示词。
- [x] A4–A6 在 agent 和 clarify 下实现结构化理解、信号补采、实体确认与澄清。用 FakeLLM 固定首轮失败和后两轮同一哈希，验证补采上限、投票和澄清优先级。
- [x] A7–A10 绑定产品弃答与隔离评测入口、有限修复、结果校验和血缘。tests/security/test_nl_injection.py 验证恶意意图与权限错误绝不进入修复。
- [ ] A11–A12 增加 migrations/versions/0008_agent.py、agent/store.py、graph.py、service.py 与 evaluation/predictors/agent.py。验证每次尝试追踪、结果不落库、续问重新鉴权和 50 题行为分母。产品路由交 Spec 09。

## 复核重点

预算、重试和追踪以同一用户问题为单位。上游未返回用量时不得虚构 token 数。模型不具备授权能力。每次交付运行 Ruff、格式、mypy、单元与数据库集成，检查构建产物中提示词可读。合成脚本通过不能代替实际模型评测。

## 5　三级 Schema 摘要的执行细节（A3）

- [x] tests/unit/retrieval/test_schema_summary.py 先复制一份处理记录表模拟年度分表。Level 1 应保留代表表与同构数量，公共列仅列一次。标记代表表 STALE 后重新计算表族，避免从旧代表泄露失效对象。
- [x] retrieval/schema_summary.py 先过滤表和列，再调用 Spec 02 的 summarize_structure，按语义域分组。无可用复核会话时隐藏带标记注释，禁止自行猜测其复核状态。
- [x] Level 2 只公开选中范围内的有效主键、VERIFIED 边和角色。Level 3 复用 describe_column。验证失效字段同时移除对应边，敏感列仅保留名称、类型与警告。
- [x] 运行 `uv run pytest tests/unit/retrieval tests/unit/llm -q`。摘要不决定访问权限，执行仍需经过网关。

## 6　关键词、租户值和样例（A3）

- [x] tests/unit/retrieval/test_keyword.py 用“已完成工单数”验证最长片段胜过“工单数”，等长术语与指标都保留。标记依赖字段 STALE 后再查询，旧指标不得返回。
- [x] retrieval/keyword.py 构建本轮可见词典。已匹配片段以空格替换，保留原文坐标并避免把左右片段拼成伪实体。传入 Settings.datasource_id 与本轮租户，缺租户时跳过值检索。
- [x] 测试值命中附加维度的 3+2 分、已审核样例二元组召回、阈值和关闭开关。表排序保留截断前快照，展开桥表不改变原始排序。多路径有歧义时不擅自决定业务角色。
- [x] 在 tests/integration/semantic/test_release.py 已有双版本演示索引上检查“制造”对两租户的公开声明值召回。运行全量回归后再记录实测结果。

## 7　理解输出与投票（A4）

- [x] tests/unit/agent/test_voting.py 用真实 plan_query 产生结果。首个指标不存在、随后两份结构相同，选第二份，一致率 2/3。两份失败加一份成功时保留警告，禁止用成功数缩小分母。
- [x] agent/understanding.py 拒绝缺 IR 的分析意图和未知字段。不同意图分开路由，写入与无关意图合计过半则拒绝。产品不执行模型声明的兜底计划。
- [x] agent/voting.py 仅使用规划后的 canonical_ir_hash。两个成功组差异仅在指标或一个维度角色时输出可供澄清的候选，其他分歧保留 LOW_AGREEMENT。无成功组时保留首次结果供错误分类。
- [x] 在 tests/unit/agent/test_understanding.py 验证小目录全量、默认值、候选值提示和样例轮换。后续接入 A5 实体确认后再把候选送入规划。

## 8　并发候选和共享预算

- [x] 用阻塞的 FakeLLM 回调复现并发争用。剩余 10 token，两次申请各 6 时最多一次进入回调。llm/base.py 按尝试预留输出量，返回及异常都释放，网络等待不能持有锁。
- [x] agent/sampling.py 通过有界线程池生成同一批候选，主线程按编号处理返回值。模型任务与数据库会话隔离，实体确认和规划由调用方在主线程完成。重试、重问不改变候选分母。
- [x] 首次成功只有一条请求。首次 PlanFailed 或 Unsupported 且预算足够才补齐缺少的候选，生成后重新判断多数意图。用 Barrier 确认同批并发并验证调用温度、原始编号和一致率。

## 9　实体名称确认（A5）

- [x] tests/unit/agent/test_entities.py 在检索前拒绝未声明 entity_lookup、失效维度和问题原文中不存在的名称。用重复候选验证查找只做一次，补入的键只能取自网关返回值。
- [x] agent/entities.py 的 EntityResolver 生命周期限定为单次问题。按标签列与当前租户查值索引，使用 SQLGlot 构建查询，复用编译器的文字编码、LIKE 转义和默认过滤。结果按键排序后截断，绝不把前缀当唯一实体。
- [x] 用名为“华东精密有限公司”的合成客户及“示例企业002”重名夹具走真实 Gateway.execute，检查单个结果、歧义选项、无匹配与默认软删除。两版数据库均需通过。

## 10　澄清选项与可重放编辑（A6）

- [x] tests/unit/agent/test_clarification.py 构造同一问题中重名客户、处理效率、员工角色三种歧义，断言每次只问一项，实体无默认选项。逐个使用 apply_edits 重放并重新规划，确认原 IR 未变。
- [x] clarify/ambiguity.py 使用结构化 Clarification 和 ClarificationOption，不保存 SQL。术语从版本内的定义取标签，角色从规划错误或结构投票取选项，重名实体从网关返回的键生成选项。未知术语不得触发虚构选项。
- [x] 覆盖有默认术语不澄清、投票分歧保留原条件、角色默认取第一项。命令 `uv run pytest tests/unit/agent -q`。

## 11　执行证据与复核结论（2026-12-26）

| 提交 | 实际变更 | 观察到的失败与修正 |
| --- | --- | --- |
| d170192 | 同步架构 §9.4、§24 与 Spec 08，建立计划 | 旧文档把产品兜底列为待决策，现按用户确认限制在隔离评测 |
| e8081cf | A1、A2 的适配器、预算、数据区、提示词和发布字段 | 初始 8 个配置用例未拒绝，原候选 prompt_version 为空。修正后两版 release 测试通过。慢速分块模拟在 100ms 预算下曾持续 1044ms，增加整次取消后流关闭断言通过 |
| 30b8a41 | A3 三级摘要、词典与索引、样例、表排名 | 八个候选占满时桥表遗漏。保留原始排名，同时为能连通的最高排名前缀留出桥表位置 |
| 6c860e1 | 合成库的角色同义词、表别名 | [41 道单轮诊断](../research/07-retrieval-baseline.md)发现 17 道缺表。调整后仍有 1 道原始排名缺桥表，扩展后找全。相同题集调优，不能外推模型效果 |
| 7393170 | A4–A6 的候选、投票、实体与澄清模块 | 两个并发请求曾能重复占用同一份预算，改为锁内预留和结算。三种指标分歧原先遗漏第三项，现最多保留三项 |

**独立审阅处理**

- 对失败响应报告的 token 也收费，达到上限即拒绝。无法预知外部服务端实际输入消耗，预算约束以回报为准。
- Spec 08 §4.4 同时要求关联扩展和 tables 最多八张。保留 ranked_tables 完整序列，单独调整上下文名额。Spec 05 §4.1 中 source.column 就是标签列，key_column 为分组键。客户名命中测试已覆盖对应关系，不将 ID 列作为补充名称索引。
- 评审建议在某个候选耗尽结构重问时继续使用其他候选。§4.2 明确要求 LLM_OUTPUT_INVALID 使整题失败，保留此行为并增加并发回归。只有已经返回合格结构的规划失败才进入投票分母。
- 对外部模型关闭值索引候选区，离线 FakeLLM 用合成值验证数据区。真实服务的模型选择、数据出境和日志留存仍待确认。未连接外部模型，未将真实数据发往第三方。

**本地验证**

在仓库根目录运行下列命令。集成命令仅用于可重建的测试数据库，.env 须明确启用 T2S_TEST_SEED_DEMO。结果依次为 Ruff 通过、279 文件格式通过、273 文件类型通过、566 单元通过、151 集成通过。集成运行期间新增的三条纯单元澄清测试由单元命令验证。

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
set -a
source .env
set +a
uv run pytest -m integration -q
uv build --wheel
```

解压 wheel 后从临时目录导入 text2sql.llm.prompts，五类提示词均可读，prompt_version 与源码相同，均为 p_1da689d1edb2。本地日志位于 .superpowers/sdd/agent，不随仓库分发。

## 12　后续接线顺序

1. 先在 A7 路由验证产品的 Unsupported 转为 OUT_OF_COVERAGE，且未调用任何生成 SQL 的模型任务。隔离评测还需验证数据源与合成凭据，不能把调用适配器的开关暴露给 HTTP 请求。
2. A8 限制修复次数，区分可修复规划失败、不可修复权限错误与需要标记 STALE 的漂移。调用前检查预算，修复后经网关重新验证。
3. A9、A10 对实际返回列、空集、截断、指标范围和血缘给出说明，不把业务数据写进追踪。
4. A11 接线时将 sample 和 clarify 包装为图节点，保持仅第一次理解采样。追踪表只持久化 Attempt 的安全字段。A12 再以 AgentPredictor 运行正式路由，不把本轮检索基线当作执行准确率。

## 13　A7 与 A8 实施清单

**边界**　评测执行对象由受信任的本地运行器创建。用户请求、模型 JSON、普通 CLI、历史状态都不能开启评测模式。每次模型 SQL 都从 Gateway.execute 进入，原始拒绝和修复尝试各自审计。禁止以 FixtureExecutor 执行模型输出。

- [x] tests/security/test_fallback.py 先构造产品 Unsupported、伪造的 allowed_tables、生产配置和不匹配的租户。产品在调用模型前弃答，普通 Gateway 即使拿到 FALLBACK_SQL 也拒绝且留审计。检查测试使用的连接不接触生产数据。
- [x] evaluation/fallback.py 将评测许可绑定到合成数据指纹、用户、租户连接、数据源、版本与 release。使用运行器的既有指纹，与同一 MySQL 实例上读取的夹具指纹比较，缺失或改变均失败。禁止从模型指定库名、账号、评测开关。
- [x] agent/fallback.py 从当前检索前八名和已展开表重算允许表、边，排除 STALE。写入 FallbackInfo，提供三级摘要、目标版本、时间和默认过滤。产品入口缺少评测执行对象直接 OUT_OF_COVERAGE。
- [x] 将表和边范围放在网关审计范围内检查。用现有已验证对象列表检查 CTE 和派生表，避免只检查最外层表名。网关拒绝的禁止、权限、超时和成本错误不得进入修复。
- [x] agent/repair.py 对单题共享修复额度。只有全部可修复的 PlanFailed 触发 repair_ir，兜底 SQL 只按可重试的网关错误触发 repair_sql。成功后必须重新规划或经过完整网关。
- [x] tests/integration/evaluation/test_runner.py 在两版真实夹具中分别验证正常兜底、越界后修复、产品拒绝、审计。测试仅使用脚本模型，合成数据运行不能证明模型路由质量。
- [x] DB_UNKNOWN_TABLE 与 DB_UNKNOWN_COLUMN 使用净化后的对象及当前版本定位，写入 EXECUTION_DRIFT。干扰表评测不得修改真实元数据。失败后停止重试。
- [x] 验证 `uv run pytest tests/security tests/unit/agent -q`、双版本集成、Ruff、mypy 和全量单元。文档记录审阅结论和取舍。

## 14　A9 与 A10 结果契约实施计划

**输入与信任边界**　只接收网关完成审计、截断和脱敏后的 ExecutionResult。编译器给出了有序列契约和时间窗口，不能让模型重猜。合成评测没有编译器契约，必须从 executed_sql 追溯物理表。结果检查不持有数据库连接、模型或修复额度，出现异常值不会再次执行查询。

- [x] 在 tests/unit/agent/test_results.py 构造同名不同 ID 的分组、NULL、Decimal 边界与偏移指标。对照错误列顺序与空结果，确保先检查列契约，再判断空集。先运行单文件确认失败。
- [x] execution/result_validator.py 按列位置匹配返回值，偏移引用去掉 @ 后缀再查定义。每个维度优先用稳定键去重，缺键用标签。仅从显式 IR 识别兜底分组，避免把任意文本列猜成维度。指标范围支持单侧界限，NULL 不按零处理。
- [x] agent/lineage.py 覆盖派生表、CTE、UNION 与 COUNT(*)。对行计数沿实际使用的来源展开，避免将 CTE 别名或未引用的表计为物理来源。保留 release ID，不根据模型摘要臆造时间过滤。
- [x] clarify/assumptions.py 从编译后的半开时间区间生成中文说明，保留偏移窗口并去重。测试无时间限制、兜底与默认过滤。解释只包含行数、展示名与时间信息，不推断趋势。
- [x] 组合结果校验、血缘和解释。用双版本真实网关结果检查兜底警示及来源。模型解释默认关闭，显式开启时只提供未脱敏指标的统计量，禁止传入结果行、SQL 和问题文本。
- [x] 运行静态检查、单元和集成测试。将可复现步骤、边界样例及未接入的工作流节点记入学习笔记。

## 15　A11 的规划与执行节点

**交付顺序**　先固定两个可独立测试的函数，后续由 LangGraph 绑定单题依赖。运行环境的数据库连接、网关和模型均由调用方持有，不放进 State。只有已选定、无需澄清的 IR 可以调用规划节点。执行节点接收 IR 的编译结果，不能从上次请求复制 SQL。

- [x] tests/security/test_nl_injection.py 让模型产生修改数据的意图、带租户过滤的 IR 和修复后越权的 IR。断言停止在规划前或权限错误，修复调用不超过一次。对照未知指标改为合法指标的成功路径。
- [x] agent/nodes/plan.py 从 compile_ir 开始，每次修复后重新完整编译。返回最新 IR 和结果，交给图决定澄清、弃答或执行。不能将修复后的 Unsupported 当成可执行计划。
- [x] agent/nodes/execute.py 按 auto_execute 选择 check 或 execute。验证 dry run 不取数，编译 SQL 在 AST、对象、语义校验失败时报告内部错误。保留独立的权限、版本、STALE、成本与超时类别。
- [x] 在已配置两版数据库的评测夹具验证编译、预检、真实执行与口径，使用独立 query_id 检查审计。持久化与图编排另行验证。

### 15.1　检查记录

- 第一次双版本联调发现未召回的员工表仍在默认过滤上下文中。限制默认规则后重新运行，派生表越界、正常修复与敏感列拒绝各留下独立审计。
- 独立审阅发现版本不匹配仍允许模型修复、展示名可在 IR 的其他字段重复出现。先复现两例并补充干扰表保护，再修复。后续审阅补上非整日窗口和派生、窗口数值摘要用例。
- `uv run pytest -q` 599 项通过。全量集成 151 项通过，之后补了节点预检和执行断言，两个版本单独复跑均通过。Ruff、mypy 与 wheel 构建通过。验证使用本地合成数据与脚本模型，不提供模型准确率或业务认证结论。

## 16　A11 查询记录与节点追踪

**数据边界**　query_audit 按网关调用计数，query_execution 按问题计数，query_trace_event 在同一问题内排序。即使一次理解发生结构重问，调用总数也要包含失败尝试。可回放的提问、IR、实际 SQL 仅在受限主记录或专用审计表保存。追踪明细不复制原文，检索证据不复制命中值，返回行始终留在进程内。

- [x] tests/integration/agent/test_store.py 在已迁移的测试 PostgreSQL 上写入失败后重问成功的两次尝试，校验外键、顺序、空用量、最终计数和脱敏。另用重复序号验证数据库拒绝覆盖。直接检查表结构不含 rows。
- [x] agent/records.py 与 migrations/versions/0008_agent.py 定义主表与事件表，保持独立于早期网关审计。父查询和会话保留 ID，后续会话约束归 Spec 09。先建主表，逆序回退。migrations/env.py 注册 ORM 元数据。
- [x] agent/store.py 仅从类型化参数投影检索证据和模型尝试，节点 detail 只开放计数和修复类别。调用方持有事务，必须先提交问题，再开始耗时模型和数据库工作。独立事务更新节点计数，避免长事务。
- [x] 用真正的 PostgreSQL 运行定向测试和迁移回归，检查模型与迁移一致性。追踪写入与 LangGraph 的节点封装分开验证，不把存储层通过等同于工作流已经上线。

### 16.1　审阅后追加验收

- [x] 为写事件或结束查询提供统一的行锁入口。读取最新计数后再分配序号，避免并发写丢失。已终结的问题不可继续追加事件。
- [x] 测试无返回行的预检与失败。预检保存经过校验的 SQL、血缘和口径，row_count 保持空值。失败仅保存 AppError 对外错误，不能写入网关的 safe_detail 或原始驱动消息。澄清保存 pending_ir 与选项，不伪造结果。
- [x] 额外检查响应模板本身包含空集和截断说明，避免调用端只展示 explanation 时误解前 N 行就是全部数据。

### 16.2　验证证据

首次 PostgreSQL 用例因缺少 records 模块失败。增加 0008 迁移后，主表与事件表可跨事务读取，重复序号触发唯一约束，迁移到 head 的数据库与 Base.metadata 的差集为空。追加唯一标记用例覆盖结果行和解释，两者都不会写入完成记录。HTTP 429 重试时间戳在改动前不存在，改动后可分别关联两次请求。单元与安全测试 604 项通过，集成 153 项通过。行锁与终态辅助函数补齐后重跑存储、迁移与两版网关联调。wheel 构建后从压缩包导入 store 与 results 成功。
