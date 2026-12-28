# Spec 09 D5 查询与个人表权限页面

依据 [§4.6 与验收 10](../specs/09-delivery.md)。静态文件由 FastAPI 提供，前端不保存查询历史。新问题调用 POST /query，只有明确的追问才使用父查询 ID。切换身份后清空结果、选项和授权清单。所有操作使用同源 Bearer 请求。

## 验收顺序

1. 先让 tests/unit/api/test_ui.py 对缺失的路由和配置失败。通过后检查源码运行和 wheel 解包两种路径，关掉开关时三个资源都应不可用。
2. 使用带有安全响应头的静态页面。所有服务端文本（包括列名、SQL、错误和表名）只能进入文本节点。API Key 只放在页面会话中，断开后清空。禁止从地址栏和历史记录恢复密钥。
3. 首次连接读取配置数据源。个人权限页让用户选择未授权表并填写理由，提交成功后刷新状态。没有权限时仍能申请。只有审批通过才能执行，页面不能自行改变授权决定。
4. 用隔离的 HTTP 响应验证澄清、默认项、口径调整、追问、反馈与不可信文本。请求未完成时阻止重复提交。后端返回错误时保留上一次成功结果和可重试的输入。
5. 检查宽屏和手机视口。长单元格在表格内部滚动，键盘用户能到达所有操作。API 成功和错误都保留追踪编号，便于核对历史记录。

参考 [MDN textContent](https://developer.mozilla.org/en-US/docs/Web/API/Node/textContent)、[OWASP DOM XSS 防护](https://cheatsheetseries.owasp.org/cheatsheets/DOM_based_XSS_Prevention_Cheat_Sheet.html) 和 [Starlette StaticFiles](https://www.starlette.io/staticfiles/)。

## 交互检查记录

使用 Chromium 在 390 和 1280 像素宽度注入隔离响应，检查连接、个人申请、默认澄清项、结构化口径调整、自然语言追问、反馈与断开。两种宽度都无页面横向溢出。把同一段含 script 标签的文本放入列名、单元格和 SQL，检查单元格文本与输入逐字相等，结果区域没有新增脚本节点。另见[容器验证](09-container.md)，其中浏览器实际连接本地 API 和 MySQL。
