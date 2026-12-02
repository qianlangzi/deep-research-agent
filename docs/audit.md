# 研究结果审计

## 核对一份报告

1. 打开任务，记下任务 ID、运行模式、有据维度和未决项。
2. 从报告主张定位证据 ID，对照 JSON 中的 `quote` 和 `text`。逐字匹配由代码检查。以 UTF-8 编码对 `text` 计算 SHA-256，可复核 `snapshot_sha256`。
3. 网页引用打开来源 URL，核对上下文与版本。附件引用以文件名、资料 ID、章节或页码及片段编号定位。上传回执保留原始文件的 SHA-256，原文件由上传者保存。
4. 核验引文是否支持对应主张的适用范围。联网模式由单独的核验模型调用审核主张与引文，语义正确性以人工抽检为准。
5. 对照任务事件和调用记录。检查定向补搜是否只涉及未决维度，以及失败调用是否得到替换或被标记为未决。

| 审计入口 | 字段 |
| --- | --- |
| `GET /api/v1/runs/{id}` | 原始请求、父任务、补充说明、维度、证据、主张、覆盖变化和检索缺口 |
| `GET /api/v1/runs/{id}/calls` | 步骤键、角色、模型输出类型或工具名、输入摘要哈希、状态、错误、毫秒和可获得的 Token 用量 |
| `GET /api/v1/runs/{id}/events` | 递增 ID、状态及计划、取证和核验进展。以 `Last-Event-ID` 指定补发起点 |
| `GET /api/v1/runs/{id}/report` | Markdown 下载 |

主 Agent 仅消费带标识的证据片段与缺口。网页和资料 Agent 分别持有取证上下文。网页 Agent 只能选择 MCP 搜索返回的候选 URL。Tavily 的正文提取使用固定服务端点。附件 Agent 访问本任务选定的资料 ID，FTS5 排名返回候选片段。主题偏好由用户显式保存。追问沿用主题和默认资料，旧任务的网页来源作为候选线索进入新计划，重新获取正文后再引用。

检查点记住计划、调查轮次、证据和待核验状态。调用账本以任务 ID 和稳定步骤键记录模型和工具结果。重启时复用持久化成功的结果，已发出但未记录结果的调用标记为 `interrupted_call` 并走缺口处理。日志为应用级操作记录，由数据卷访问权限和备份保障完整性。

## 复现评测

```powershell
uv run --locked python -m research evaluate
uv run --locked pytest -q
```

评测在同一工作流和调用上限下比较单轮检索与一轮定向补搜。每个用例检查终态、逐轮覆盖、未决维度、实际取证范围和预期来源。引用检查覆盖正文主张与选型建议，逐一核对证据 ID、逐字引文和来源快照 SHA-256。

| 用例 | 单轮检索 | 定向补搜 |
| --- | --- | --- |
| 技术选型 | 覆盖 3/4，断线补发未决 | 仅补查断线补发，覆盖从 3/4 到 4/4 |
| 来源不足 | 覆盖 0/1，保留未决项 | 覆盖仍为 0/1，保留未决项 |
| 网页与附件 | FTS5 找到本地补发规范，首轮覆盖 4/4 | 首轮覆盖 4/4，结束取证 |

输出 JSON 包含逐项判定、调用数和此次运行耗时，失败时返回非零退出码。离线数据用于验证工作流行为，真实模型的语义准确率、成本和延迟需要单独测量。

样例使用四处固定短引文，定位到 [RFC 6455 §1.3](https://www.rfc-editor.org/rfc/rfc6455#section-1.3)、[WHATWG HTML §9.2.4](https://html.spec.whatwg.org/multipage/server-sent-events.html#the-last-event-id-header)、[NGINX proxy_buffering](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering) 和 [FastAPI WebSockets](https://fastapi.tiangolo.com/advanced/websockets/)。
