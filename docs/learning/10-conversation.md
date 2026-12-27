# 从第一轮问题到一次可追踪的修改

实现对应 Spec 09 D1 与 D4。会话只保存归属、创建时间和最新查询编号。每轮独立记录问题、结构化查询、口径、发布版本和追踪信息。业务结果行只在当次响应中返回。

## 一次完整调用

先完成数据库迁移、激活可用的元数据版本，按[个人授权指南](../plans/personal-table-access.md)申请所需表，配置模型与租户只读连接。启动 API 后，在自己的终端设置 API_KEY 与 DATASOURCE_ID。下面的命令使用 jq 获取查询编号。只有状态为 completed 时才能直接调整口径。

```bash
base=http://localhost:8000/api/v1
auth="Authorization: Bearer $API_KEY"
post() {
  curl -fsS -H "$auth" -H 'Content-Type: application/json' -d "$2" "$base/$1"
}
first=$(post query "$(jq -nc --arg source "$DATASOURCE_ID" \
  '{datasource_id:$source,question:"各渠道工单数"}')")
echo "$first" | jq '{status,conversation_id,assumptions,adjustments}'
id=$(echo "$first" | jq -er '.query_id')
second=$(post "query/$id/continue" '{"message":"只看已完成的"}')
next=$(echo "$second" | jq -er '.query_id')
curl -fsS -H "$auth" "$base/query/$next"
curl -fsS -H "$auth" "$base/query/$next/trace"
post feedback "$(jq -nc --arg id "$next" '{query_id:$id,rating:"up"}')"
```

每次续问使用最新的 query_id。向 /query 传入已有 conversation_id 可以在相同会话提出独立问题。向 /query/{id}/continue 提交以下四种操作中的一种。

| 字段 | 使用时机 | 处理 |
| --- | --- | --- |
| message | 追问或文字回答 | 从上一轮 IR 生成修改操作，也可识别新问题或无法消解的结果指代 |
| option_id | 用户选定澄清项 | 使用服务端已保存的操作 |
| accept_default | 用户接受默认项 | 只接受 true，实体消歧没有默认项时要求明确选择 |
| edits | 用户调整口径 | 只允许改时间字段、范围、关联角色，按响应中 adjustments 的 edits 提交 |

## 为什么锁只持有一小段时间

同一个父问题同时收到两次追问时，两次请求都可能在开始时读到旧编号。服务在系统库锁定会话行后重新检查最新编号，再把新增查询和指针一起提交。落后的请求收到 409，用户可以读取最新问题再提交。模型调用与业务查询期间不占用会话锁。每个会话上限 20 轮，首轮编号为 0。

## 为什么不能直接套用上一轮 SQL

权限和发布版本都可能在两轮之间改变。服务先核对原表身份、当前个人权限和字段规则，再用当前可见目录验证旧口径。通过后才允许模型读取用于编辑的 IR。用户说“第一行的客户”时，模型没有结果行可供定位，用户需要给出具体条件。预检和执行都重新走网关。

## 历史与追踪

同租户管理员可以核查有权读取的历史。只有本人能续问和反馈。历史接口返回 data_available=false。追踪接口只展示节点和网关审计摘要，不包含原始提示词、检索证据、结果行和驱动错误。explain_sql=false 会随查询保存，旧记录缺少选项时默认隐藏 SQL。

错误排查时先检查 HTTP 状态。401 表示密钥无效，404 表示在当前身份范围内没有找到记录，409 表示会话冲突或达到轮数上限。HTTP 200 仍需检查 status，只有 completed 代表已完成，预检不会返回业务结果。

## 手动触发结构同步

普通用户可以查看当前数据源。以下同步和任务状态操作需要管理员身份，并要求 worker 正在运行。

```bash
curl -fsS -H "$auth" "$base/datasources"
job=$(post metadata/sync '{}' | jq -er '.job_id')
curl -fsS -H "$auth" "$base/jobs/$job"
```

202 表示入队成功，等待任务状态为 succeeded 后，再到 /metadata/changes 查看变更与失效原因。任务失败时使用 trace_id 查阅受限日志。同步不会自动发布新版本。
