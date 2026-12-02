# 部署与运维

## 环境

部署使用 Linux 容器、持久卷和一个 Uvicorn worker。同一数据目录由一个进程持有，第二个进程启动时会因 SQLite 写入锁退出。建议演示和联网各用独立卷。默认卷包含研究问题、用户澄清、附件解析片段、偏好、来源快照、调用账本和检查点。运维人员按研究资料的敏感级别管理卷和备份。

| 参数 | 用途 |
| --- | --- |
| `RESEARCH_MODE` | `demo` 跑固定样例，`live` 请求真实模型和搜索供应商 |
| `RESEARCH_ACCESS_TOKEN` | 单租户访问令牌，至少 32 字符，联网模式必填 |
| `RESEARCH_MODEL_URL`、`RESEARCH_MODEL_NAME`、`RESEARCH_MODEL_KEY` | Chat Completions 服务。服务需支持 JSON 输出和 `max_completion_tokens` |
| `RESEARCH_TAVILY_KEY` | Tavily Search 与 Extract |
| `RESEARCH_MAX_STEPS`、`RESEARCH_MAX_OUTPUT_TOKENS` | 单任务模型与工具调用次数上限、模型输出 Token 额度 |
| `RESEARCH_MAX_SECONDS`、`RESEARCH_CALL_TIMEOUT` | 澄清结束后的取证时间窗，以及单次调用超时上限 |
| `RESEARCH_REPAIR_ROUNDS` | 最多追加调查轮数，默认 1 |
| `RESEARCH_CONCURRENCY`、`RESEARCH_RUN_SLOTS` | 全局并发调用上限、并行执行任务数 |

生成令牌时可使用 `uv run python -c "import secrets; print(secrets.token_urlsafe(32))"`。令牌的持有者可访问同部署下的所有任务和资料。对外使用前将服务置于 HTTPS 反向代理及组织访问控制后。

联网时将公开背景放在研究问题中。Tavily 接收由公开问题和网页结果生成的查询及候选 URL。约束、澄清、偏好和选中资料的必要片段可发送至配置的模型端点。按部署的数据分类决定允许提交的主题和资料。

## 启动与检查

```sh
docker compose config --quiet
docker compose up -d --build --wait
curl --fail http://127.0.0.1:8000/health/ready
docker compose logs --tail 50 research
```

构建参数 `PYTHON_IMAGE` 可指向环境中可访问的官方 Python 基础镜像，例如 `docker compose build --build-arg PYTHON_IMAGE=mirror.gcr.io/library/python:3.12-slim`。依赖版本由 `uv.lock` 固定。镜像构建上下文只含应用代码和依赖锁，简历、运行数据和 `.env` 留在宿主机。

默认无密钥实例可用 `uv run --locked python -m scripts.smoke_http` 验收。验收会上传一份固定资料并创建一条任务，检查人工澄清、SSE 游标补发、网页与附件证据以及 Markdown 下载。

HTTPS 入口应保留 `Authorization` 与 `Last-Event-ID`、关闭 SSE 缓冲并设定上传大小。以下为 NGINX 的 `location` 片段，放在环境已配置 TLS 的 `server` 中。

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;
    proxy_read_timeout 75s;
    client_max_body_size 3m;
}
```

联网验收使用受控的公开技术问题。从工作台确认至少一次真实网页搜索、正文提取、模型输出和可定位引文。检查 `/api/v1/runs/{id}/calls` 的状态、耗时和模型用量，并在客户端重连后检查 SSE 游标。

## 备份与恢复

1. 用 `docker compose stop research` 停止写入。
2. 整体备份命名卷 `<项目名>_research-data`，保留权限及 SQLite 的 WAL 文件。完整保存业务库和检查点库，且使用同一时间点。
3. 测试恢复时将卷副本挂到隔离实例。使用备份对应的应用版本，验证健康检查、历史报告、待澄清任务以及数据库完整性。
4. 升级前让执行中的任务完成，并处理待澄清任务。保存上一个镜像与卷快照。回滚时同时恢复兼容的镜像和数据快照。

任务状态包括 queued、running、waiting、completed、partial 和 failed。服务启动后调度 queued、running 任务，等待澄清的任务保持暂停。用户提交澄清后状态进入队列。核验发现缺口时生成 partial 报告，调用失败原因可从调用日志与取证记录查看。

运行数据保留在 SQLite 中。运维期间按组织数据保留规则管理卷，归档后用空卷开启新生命周期。部署当前支持每份资料 3 MiB、每次研究 5 份资料、每实例 100 份已索引资料和 40 个未终结任务。
