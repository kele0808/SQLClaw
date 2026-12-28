# Spec 09 D6 本地应用容器

依据 [§4.7 与验收 11](../specs/09-delivery.md)。默认数据库服务保持不变。仅启用 app profile 时，API 和 worker 才共享应用镜像。容器内部使用 Compose 服务名。开发数据库凭证仅用于随仓库提供的隔离环境，构建上下文不包含 .env、历史报告、版本库和测试密钥。

1. 先用 docker compose config --services 对比默认和 app 配置。初始两组都只有 pg、mysql57、mysql80。加入 profile 后检查完整依赖图与端口，确认 worker 不暴露 HTTP。
2. 构建镜像时锁定 Python 3.12、uv 版本和 uv.lock。不复制宿主虚拟环境。只读程序和定义文件，允许非 root 进程写入评测报告目录。
3. PostgreSQL 就绪后由 API 单独执行 Alembic，迁移成功才启动 HTTP 服务。worker 等 API 的就绪检查通过再消费任务。避免两个进程同时抢首次迁移。数据库账号、模型设置和租户视图配置仅在运行时传递。
4. 检查 /readyz、/ui/、进程 UID 和已注册任务。在隔离实例完成工单种子、同步、候选、开发激活、个人表审批，再从页面提问。真实模型、正式数据与正式发布均独立验收。默认不从宿主继承模型密钥。
5. 停止演示用的 api 和 worker 不删除数据卷。更新镜像前查看待执行的迁移，迁移失败检查 API 日志，不要手工跳过版本号。

参考 [Compose profiles](https://docs.docker.com/compose/how-tos/profiles/)、[启动依赖](https://docs.docker.com/compose/how-tos/startup-order/) 与 [uv Docker 指南](https://docs.astral.sh/uv/guides/integration/docker/)。

## 隔离验证记录

- 默认配置解析仅有 pg、mysql57、mysql80，app profile 增加 api 与 worker。镜像使用当前环境信任链构建，验证了从仅所有者可读的工作区复制后，非 root 用户仍可读取 Alembic 配置并启动。
- 本次使用单独的 Compose 项目、临时 PostgreSQL 系统库和独立宿主端口，复用已健康的演示数据库。受 vfs 磁盘开销限制，未额外复制一整套数据库。API 和 worker 均以 sqlclaw 身份运行。/readyz 两项正常，/ui/ 返回 200、CSP 和 nosniff。
- 通过 API 触发同步并等待 worker 返回 succeeded，构建候选后仅在隔离库做开发激活。在浏览器中用普通账号申请 t_work_order，另一位管理员审批，再从页面提问“全部工单有多少张？”。模型接口由本地脚本提供确定的工单计数 IR。通过真实网关执行 MySQL 取数，页面展示一个结果单元格及 SELECT 语句，反馈回执与指标查询成功。
- 最初脚本遗漏模型响应中的 model 字段，服务按预期拒绝不完整响应。修正测试夹具后复测成功。未连接外部模型，未把模拟响应记入正式验收。
