# Spec 08 Agent 实施计划

> 按 Superpowers writing-plans 与 executing-plans 在当前分支连续推进。依据 [Spec 08](../specs/08-agent.md)、[契约 §5](../specs/00-contracts.md) 与架构 §9.4、§11.6。每项先跑失败用例，记录实际通过范围。

**目标**　将用户问题经受限上下文、模型理解、确定性规划和网关变成可追溯回答。先实现无网络可验证的模型边界，待节点、持久化和授权齐备再替换 echo。

**已定边界**　产品对 Unsupported 弃答。只有隔离合成评测能生成和修复非认证 SQL。检索结果、模型意图、用户角色和历史查询均不授予评测资格。保留两版 MySQL 与既有审计链。

## 1　配置与模型契约（A1）

- [ ] 在 tests/unit/llm/test_calls.py 构造缺模型、缺地址、生产 fake 和越界采样数。先观察拒绝缺失，再在 core/config.py 加 §4.1 字段及启动校验。原有模拟生产测试使用不可联网的占位模型地址，确保仍检验原有保护。
- [ ] llm/base.py 定义 LLMRequest、LLMResponse、LLMProvider 和工厂。llm/providers/fake.py 按任务隔离脚本，保留请求副本，覆盖回调与队列耗尽。每个查询独立实例共享本题预算，禁止跨请求缓存。
- [ ] llm/structured.py 用 output_model 的 JSON Schema 验证。先返回含私密值的错误 JSON 再返回有效值，断言重问只附安全错误、用量累计、原消息不变。连续失败只发两次，错误码 LLM_OUTPUT_INVALID。

## 2　传输、时限与用量（A1）

- [ ] tests/unit/llm/test_http.py 通过 httpx.MockTransport 捕获路径、认证头和 JSON。llm/providers/openai_compatible.py 只调用 chat/completions，不引入 SDK，不在异常中回显上游响应。
- [ ] 固定时钟测试 429 等一秒后成功、无 Retry-After、等待超出时限、5xx、连接超时和 4xx。传输最多两次；重问另算一次，任何重复前须容纳完整超时时间。
- [ ] 以 10 token 总额测试首次用量为 7 后再次申请 4，被拒绝时请求数不增加。尝试记录只保留任务、用量、耗时、错误类别，供 A11 写入追踪表。缺失用量不可按零成本成功。
- [ ] 运行 `uv run pytest tests/unit/llm -q`，无外部模型、无真实等待。

## 3　提示词与发布绑定（A1、A2）

- [ ] prompts/*.yaml 对应五类任务，llm/prompts.py 按文件名排序、原始字节哈希，源码和 wheel 均能读取。测试改动任一文件会改变 p_ 前缀版本。
- [ ] release/builder.py 在候选事务中记录 prompt_version 和 model_version，创建候选不发网络请求。运行 `uv run pytest -m integration tests/integration/semantic/test_release.py -q`，验证两版快照与不可变版本复用。
- [ ] llm/context_builder.py 将指令与数据分离，问题单独封装。tests/unit/llm/test_context.py 注入伪造结束符和非法区名，断言随机边界、转义、无指令拼接。llm/sanitizer.py 限制敏感列与未复核注释，禁止传入原始数据库异常。
- [ ] 验证产品无法调用 fallback_sql 或 repair_sql，隔离评测才可显式启用。用 FakeLLM 的零请求断言证明在模型调用前拒绝。

## 4　后续依赖和验收入口

- [ ] A3 在 retrieval/keyword.py、schema_summary.py 复用语义对象、STALE、租户值索引、可见注释和 Join Graph。验证最长匹配、来源、表族折叠与 top 8。用 acc_022 检查跨表召回，不把金标准放进提示词。
- [ ] A4–A6 在 agent/nodes 和 clarify 下实现结构化理解、信号补采、实体确认与澄清。用 FakeLLM 固定首轮失败和后两轮同一哈希，验证补采上限、投票和澄清优先级。
- [ ] A7–A10 绑定产品弃答与隔离评测入口、有限修复、结果校验和血缘。tests/security/test_nl_injection.py 验证恶意意图与权限错误绝不进入修复。
- [ ] A11–A12 增加 migrations/versions/0008_agent.py、agent/store.py、graph.py、service.py 与 evaluation/predictors/agent.py。验证每次尝试追踪、结果不落库、续问重新鉴权和 50 题行为分母。产品路由交 Spec 09。

## 复核重点

预算、重试和追踪以同一用户问题为单位。上游未返回用量时不得虚构 token 数。模型不具备授权能力。每次交付运行 Ruff、格式、mypy、单元与数据库集成，检查构建产物中提示词可读。合成脚本通过不能代替实际模型评测。
