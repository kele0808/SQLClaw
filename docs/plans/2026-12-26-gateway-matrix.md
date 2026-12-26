# Spec 07 G8 双层验收与成本超时实施计划

> 按 Superpowers executing-plans 在当前功能分支逐项执行。依据 [Spec 07 §4.7、§4.12、§5](../specs/07-gateway.md) 和架构第 23 章。

**目标**　让维护者能区分解析器拒绝、完整策略拒绝、数据库权限拒绝与租户视图过滤，并能观察成本账号的真实取消。既有 42 条 AST 用例继续保留，不能把它们直接算成整条管线的覆盖。

**边界**　只使用本地 Compose 合成库。配置 T2S_TEST_SEED_DEMO=1 会重建两版演示数据。任何未经验证的 SQL 都不能进入产品代码。NL 注入等 Agent 工作仍归 Spec 08。

## 任务一　将规则变成可检查的用例

- [x] 在 tests/security/test_bypass_validator.py 写覆盖约束。独立列举 17 类，检查 ID 唯一、各类至少两条、总数至少 40。先用空集确认失败。
- [x] 在 tests/security/bypass_cases.yaml 记录 id、category、kind、role、tenant_id、sql、expect 和 note。tests/security/cases.py 使用严格枚举和必填字段，使拼错数据库预期无法悄悄退出测试。
- [x] 使用离线 DDL、已验证图与语义模型构建 ReleaseBundle。分别运行 IR 和 FALLBACK_SQL，断言 GatewayError。PII 拒绝须命中权限原因，未确认关联须命中语义原因，避免错误表名导致假阳性。
- [x] 加入同一张表的允许样例，确认合法查询可以绑定字段、获取脱敏位置。运行 `uv run pytest tests/security -q`，排查任何非预期放行。

## 任务二　隔离验证租户视图与授权

- [x] tests/security/test_bypass_db.py 复用 demo_fingerprints。只向 tenant_url 指向的合成租户发送审核过的只读语句。先核对 CURRENT_USER()、当前库和本租户可读，再断言外库访问被权限错误拒绝。5.7 不支持 CTE，单独标记语法限制。
- [x] NO_FOREIGN_ROWS 必须实际取到非空结果并逐行确认 tenant_id。NOT_APPLICABLE 不执行，尤其不能向数据库发送写入、文件、锁和耗时语句。
- [x] 执行 `set -a && source .env && set +a && uv run pytest tests/security -m integration -q`。两版均应有数据库断言，不能用全跳过作为成功。
- [x] 在 .github/workflows/security.yml 让 PR 和 push 使用一次性 Compose 服务，显式打开合成数据开关，始终清理 CI 资源。

## 任务三　观察真正等待的 EXPLAIN

- [x] 在 tests/integration/security/test_query_cancellation.py 使用测试库独占表锁让正常 EXPLAIN 等待。独立连接观察 PROCESSLIST，按成本用户、库、语句与线程号定位。
- [x] 保持锁直至收到超时，确认线程不再执行，再释放锁，复用同一检查器验证正常计划。任何失败都必须释放锁并关闭引擎。
- [x] 运行 `uv run pytest tests/integration/security/test_query_cancellation.py -m integration -q`，沿用任务二环境。禁止以模拟异常代替真实观察。

## 复核与交付

- [x] 复核测试专用入口仅在 tests 下，数据库失败不会被任意异常吞掉，CI 不使用仓库密钥。更新学习笔记和计划索引。
- [x] 运行 `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q`，再加载测试环境运行 `uv run pytest -m integration -q`。两次重建演示库的进程不得并行。

## 补充验收　真实错误与实际执行身份（§5 第 7、8 条）

- [x] tests/integration/security/test_db_errors.py 在管理员专属测试连接的临时表上启用严格模式，制造 1292 和 1366，确保原始消息包含合成标记，净化后只剩错误码和类别。对不存在于该临时表但登记在快照中的 id，1054 应只保留 id。
- [x] 在 tests/integration/evaluation/test_runner.py 的真实 Gateway.execute 首次调用期间，使用 SQLAlchemy 事件从流式查询所在的同一 DBAPI 连接读取 CURRENT_USER()。只计入流式业务查询，不能把成本检查或独立连接自检当成产品调用证据。
- [x] 用两版数据库验证以上用例，再跑完整静态检查。纯验收新增的用例若直接通过，如实记录。

## 执行记录（测试提交 54480f7）

- 初次用空清单运行 test_sql_coverage，因缺失类别失败。补齐 43 条后，17 类、唯一 ID、数据库适用范围与两租户正例约束均通过。现有生产校验器直接通过新增用例，本轮没有修改生产行为。
- 独立复核未发现严重问题，指出 CI 忙时可能错失短暂的观察窗口。将测试专属 EXPLAIN 预算从两秒增加到四秒并重跑，两版通过。真实环境调度仍可能影响依赖时间的测试。
- Ruff 检查、249 个文件格式检查、243 个源文件类型检查和 511 个单元测试通过。第一轮全量集成 149 个通过。随后新增两个驱动诊断测试并增强业务身份断言，加载 .env.example 并打开合成数据开关后重跑以下 36 个集成用例，全部通过。两轮有重复用例，不累加报告。
- 本地命令退出码均为 0。日志位于本地 .superpowers/sdd/gateway-matrix，远端 Actions 运行结果另行确认。

```bash
set -a
source .env.example
set +a
export T2S_TEST_SEED_DEMO=1
uv run pytest tests/security tests/integration/security/test_query_cancellation.py \
  tests/integration/security/test_db_errors.py tests/integration/evaluation/test_runner.py \
  -m integration -q
```
