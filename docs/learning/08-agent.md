# 从问题理解到可追溯的查询结果

本页解释 [Spec 08](../specs/08-agent.md) 的独立模块。当前 API 仍挂载 echo。下面的测试可直接验证检索、模型调用、规划投票、实体查找、澄清、修复与结果解释，不依赖公开模型服务。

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
