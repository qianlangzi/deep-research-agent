# Deep Research Agent

面向技术选型与版本调研的多智能体系统。提交开放问题和可选附件后，系统拆解调查维度，并行检索网页和内部资料，逐条核验主张与原文。发现证据缺口时定向补搜，最终交付带引用、适用条件和未决问题的 Markdown 报告。

## 本地运行

需要 Python 3.12 或 3.13 和 uv。默认模式使用固定来源快照和模型响应，可无密钥运行完整工作流。任意技术问题的实时检索使用联网模式。

```powershell
uv sync --locked
uv run --locked uvicorn research.api:app --host 127.0.0.1 --port 8000
```

打开工作台，使用预填的 SSE 与 WebSocket 技术选型问题。勾选「开始搜证前澄清需求」，提交任务并等它暂停，然后在「研究进度」区补充「只向浏览器推送进度」。展开「执行轨迹」可看到系统定向补查「断线补发」维度。完成后展开「证据快照」核对原文位置，并下载报告和调用审计 JSON。 [工作台](http://127.0.0.1:8000) · [API 文档](http://127.0.0.1:8000/docs)

从当前报告发起追问时，任务继承报告主题。留空的约束和未勾选资料沿用原任务，已引用的网页作为候选线索重新获取。

另开一个终端，对默认无密钥实例运行 HTTP 验收。

```powershell
uv run --locked python -m scripts.smoke_http
```

## 测试与评测

```powershell
uv run --locked pytest -q
uv run --locked python -m research evaluate
```

评测用同一工作流对比单轮检索和一轮定向补搜，检查维度覆盖、引用完整性和证据不足时的未决状态。结果为 JSON，任一用例失败时返回非零退出码。GitHub Actions 在 Linux 和 Windows 执行测试与离线评测，并在 Linux 容器上跑 HTTP 验收。 [评测与审计说明](docs/audit.md)

命令行可用 `uv run --locked python -m research run` 直接生成 Markdown。CLI 与 Web 共用工作流。执行 CLI 前停止占用相同数据目录的服务，或设置独立的 `RESEARCH_DATA_DIR`。评测自动使用临时目录。

## 联网与部署

将环境配置样例复制为 `.env`，设置 `RESEARCH_MODE=live`、访问令牌、模型和 Tavily 凭据。模型端点需支持 Chat Completions JSON 输出和 `max_completion_tokens`。可通过 `RESEARCH_MODEL_URL` 配置兼容端点。在工作台输入访问令牌，API 客户端使用 `Authorization: Bearer <token>`。 [.env 配置样例](.env.example)

```sh
docker compose up -d --build --wait
```

容器使用非 root 用户，服务绑定宿主机环回地址，SQLite 文件保存在 Docker 命名卷。部署范围为单实例、单租户；HTTPS 入口、凭据配置和备份步骤见 [运行手册](docs/operations.md)。

## 技术栈与代码入口

| 技术栈 | 实现 |
| --- | --- |
| Python | 异步运行时、CLI、任务调度与并发控制 |
| FastAPI | 任务、澄清、追问、上传、偏好、审计、健康检查 |
| LangGraph | 持久化 Plan-and-Execute 图、人工中断、按缺口重入取证 |
| Pydantic | 请求、Agent 决策、工具输出、证据与配置契约 |
| MCP Python SDK | stdio 客户端发现并调用只读搜索与正文提取工具 |
| SQLite / FTS5 | 工作流检查点、任务队列、调用账本、事件、主题偏好与文档索引 |
| SSE | 流式进度、心跳、序号及 `Last-Event-ID` 补发 |
| pytest | 运行中重启、人工澄清、SSE 补发、引用核验、上传与鉴权回归 |

```mermaid
flowchart LR
    Client[工作台 / API / CLI] --> Queue[持久化任务队列]
    Queue --> Plan[主 Agent 规划]
    Plan --> Collect[并行取证]
    Plan --> Clarify[等待用户澄清]
    Clarify --> Collect
    Collect --> Web[网页 Agent / MCP]
    Collect --> Docs[资料 Agent / FTS5]
    Web --> Audit[主张生成和核验]
    Docs --> Audit
    Audit -->|需要补证且有预算| Collect
    Audit --> Report[Markdown 与证据快照]
    Queue --> Events[SSE 进度]
    Audit --> Events
```

- 工作流拆分规划、人工澄清、网页循环、资料检索、主张核验和报告节点。 [graph.py](research/graph.py) · [agents.py](research/agents.py)
- SQLite 检查点保留节点进度，调用账本记录模型与工具结果。重启后调度未完成任务，已成功落盘的调用可以复用。 [harness.py](research/harness.py) · [runtime.py](research/runtime.py)
- 网页通过 MCP 搜索和提取正文，附件支持 Markdown、TXT 和可提取文本的 PDF。 [web_mcp.py](research/web_mcp.py) · [documents.py](research/documents.py)
- 项目的设计参考和独立实现范围见对照笔记。 [参考仓库核对](reference-audit.md)
