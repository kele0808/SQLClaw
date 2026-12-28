# 从本地环境到第一条可追溯查询

## 先分清三个状态

数据库进程健康只表示连接可用。API 的 /readyz 检查系统库和采集库，不检查业务题集、授权或模型。查询能返回结果也不代表具备发布资格。正式发布要求候选评测通过，个人读取还要逐表授权。

下面命令从仓库根目录运行，使用本机隔离的 Compose 工单库。已有业务数据的环境不要执行 seed。它会重建示例表和租户视图。首次使用按 README 准备 .env，示例管理员连接仅供宿主初始化使用，不传入应用容器。

```bash
docker compose -f deployment/compose.yaml up -d --wait
uv run python -m text2sql.evaluation seed --target mysql80
docker compose -f deployment/compose.yaml --profile app up -d --build --wait
curl -fsS http://127.0.0.1:8000/readyz
```

默认 profile 使用 MySQL 8.0、数据源 local_mysql80。主机使用映射端口，容器使用服务名。镜像不读宿主 .env。若开发环境通过自定义 CA 访问依赖仓库，可以用以下方式把公开信任链仅挂载到依赖安装步骤。

```bash
docker build --secret id=ca,src=/etc/ssl/certs/ca-certificates.crt \
  -f deployment/docker/Dockerfile -t sqlclaw:local .
docker compose -f deployment/compose.yaml --profile app up -d --no-build --wait
```

## 准备模型与开发版本

默认 fake 在没有脚本时会报告缺少模拟响应。要连接已批准的模型，在本机单独的 Compose override 中为 api 和 worker 同时设置 T2S_LLM_PROVIDER=openai_compatible、T2S_LLM_BASE_URL、T2S_LLM_MODEL 和 T2S_LLM_API_KEY。只传递必要的运行时变量，勿将密钥写进受版本控制的文件。容器内的 localhost 指容器本身。确认模型符合数据处理要求后再提问。切换模型需要重新构建候选并评测。

```bash
docker compose -f deployment/compose.yaml --profile app exec api python -m text2sql.metadata sync
docker compose -f deployment/compose.yaml --profile app exec api python -m text2sql.release build --by demo
```

将下例的 42 替换为上一步输出的 release_id。activate 只供开发演示，生产环境会拒绝。

```bash
docker compose -f deployment/compose.yaml --profile app exec api python -m text2sql.release activate 42 --by demo --reason demo
docker compose -f deployment/compose.yaml --profile app exec api python -m text2sql.security principals create --user reviewer --tenant 1001 --role admin
docker compose -f deployment/compose.yaml --profile app exec api python -m text2sql.security principals create --user analyst --tenant 1001 --role analyst
```

每个身份只显示一次密钥。不要截图、记录到说明文档或传给其他用户。个人权限按表 UUID 绑定。管理员审批步骤见[个人表权限](../plans/personal-table-access.md)。

## 页面走查

1. 在 /ui/ 输入分析师密钥。点“我的表权限”，选择 t_work_order 并填写“统计工单总量”。审批前核对状态为待审批。管理员按申请编号批准后点击“刷新表权限”。关联查询还需要覆盖其他依赖表。
2. 输入“全部工单有多少张？”。比对执行的 SQL、展示行数、口径说明和 trace_id。结果值含尖括号时应当显示原文。测试时使用隔离夹具，禁止在业务库插入测试内容。
3. 提出存在口径歧义的问题。有默认项时可选“都行”。调整按钮提交结构化 edits，追问输入框提交 message。新问题会开始另一段对话。给回答发送一次反馈，确认收到回执。
4. 断开连接，确认结果、权限列表、问题和会话密钥清空。新身份仍需独立审批。API 进程可用 T2S_UI_ENABLED=false 关闭页面。
5. 管理员通过 GET /api/v1/metrics?days=7 核对监控数据。指标与历史记录的边界见[统计口径](../plans/09-delivery.md)。离线评测身份不计入在线流量。

停止应用可运行 `docker compose -f deployment/compose.yaml --profile app stop api worker`。不要用清空卷的方式处理迁移错误。正式发布和回滚按[门禁计划](../plans/09-publication.md)执行。
