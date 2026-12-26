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
- [ ] A4–A6 在 agent/nodes 和 clarify 下实现结构化理解、信号补采、实体确认与澄清。用 FakeLLM 固定首轮失败和后两轮同一哈希，验证补采上限、投票和澄清优先级。
- [ ] A7–A10 绑定产品弃答与隔离评测入口、有限修复、结果校验和血缘。tests/security/test_nl_injection.py 验证恶意意图与权限错误绝不进入修复。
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
