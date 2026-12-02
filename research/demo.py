from research.contracts import Action, Assessment, Claim, Dimension, Plan, Quote, Selection, Verdict

QUESTION = "FastAPI 长任务进度推送应该选 SSE 还是 WebSocket？"
DIMENSIONS = [
    Dimension(title="通信方向", query="websocket two way"),
    Dimension(title="断线补发", query="delivery gap"),
    Dimension(title="代理缓冲", query="nginx buffering"),
    Dimension(title="FastAPI 接入", query="fastapi websocket example"),
]
# Small, locally pinned excerpts. See docs/audit.md for provenance.
SNAPSHOTS = {
    "https://www.rfc-editor.org/rfc/rfc6455": (
        "RFC 6455 §1.3",
        "This is a two-way communication channel where each side can, independently "
        "from the other, send data at will.",
        "WebSocket 握手成功后，任一端可以主动发送数据。",
        "RFC 6455 的 WebSocket 连接已完成握手。",
    ),
    "https://html.spec.whatwg.org/multipage/server-sent-events.html#the-last-event-id-header": (
        "HTML Living Standard §9.2.4",
        "The Last-Event-ID HTTP request header reports an EventSource object's last event ID string",
        "EventSource 重连时可向服务器带上最后事件 ID，服务端可据此查询待重放记录。",
        "使用原生 EventSource，且应用自行保存事件 ID 和对应记录。",
    ),
    "https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering": (
        "NGINX proxy_buffering",
        "Buffering can also be enabled or disabled by passing “yes” or “no” in the "
        "“X-Accel-Buffering” response header field.",
        "经过 NGINX 的流式响应可通过 X-Accel-Buffering 控制代理缓冲。",
        "NGINX 启用了对应响应头处理。",
    ),
    "https://fastapi.tiangolo.com/advanced/websockets/": (
        "FastAPI WebSockets",
        'data = await websocket.receive_text()\n            await websocket.send_text(f"Message text was: {data}")',
        "FastAPI 的 WebSocket 示例在同一连接中接收文本并回发消息。",
        "使用示例所示的 WebSocket 路由与已接受连接。",
    ),
}
QUERIES = dict(
    zip(
        (
            "websocket two way",
            "eventsource last event id",
            "nginx buffering",
            "fastapi websocket example",
        ),
        SNAPSHOTS,
    )
)


class DemoModel:
    async def ask(self, schema, instruction, data, limit):
        value = self.respond(schema, data)
        return value, (None, 0)

    def respond(self, schema, data):
        if schema is Plan:
            supported = all(word in data["question"].lower() for word in ("sse", "websocket"))
            dimensions = (
                DIMENSIONS
                if supported
                else [
                    Dimension(title="核对问题的原始资料", query=data["question"][:300]),
                ]
            )
            return Plan(dimensions=dimensions)
        if schema is Action:
            urls = data["urls"]
            return (
                Action(action="read", value="0")
                if urls and not data["read"]
                else Action(action="stop")
            )
        if schema is Selection:
            keywords = {
                "通信方向": ("websocket", "双向", "单向"),
                "断线补发": ("last-event-id", "断线", "重连", "补发"),
                "代理缓冲": ("buffering", "nginx", "缓冲"),
                "FastAPI 接入": ("fastapi", "uvicorn"),
            }.get(data["dimension"], ())
            return Selection(
                quotes=[
                    Quote(index=i, text=passage["text"][:260])
                    for i, passage in enumerate(data["passages"][:2])
                    if len(passage["text"].strip()) >= 8
                    and (
                        passage["source"] == "web"
                        or any(word in passage["text"].lower() for word in keywords)
                    )
                ]
            )
        if schema is Assessment:
            if data["dimension"] == "选型建议":
                refs = {evidence["url"]: evidence["id"] for evidence in data["evidence"]}
                protocol, replay = list(SNAPSHOTS)[:2]
                if {protocol, replay} <= refs.keys():
                    return Assessment(
                        claims=[
                            Claim(
                                text="进度单向推送可优先选 SSE，需要在同一连接双向发送消息时选 WebSocket。",
                                condition="SSE 客户端可传回最后事件 ID，应用持久化进度事件并实现补发。",
                                sources=[refs[replay], refs[protocol]],
                            )
                        ]
                    )
                return Assessment()
            claims = []
            for evidence in data["evidence"]:
                if snapshot := SNAPSHOTS.get(evidence.get("url")):
                    claims.append(
                        Claim(text=snapshot[2], condition=snapshot[3], sources=[evidence["id"]])
                    )
                elif evidence["source"] == "document":
                    claims.append(
                        Claim(
                            text=evidence["quote"][:300],
                            condition="仅适用于所上传资料描述的场景。",
                            sources=[evidence["id"]],
                        )
                    )
            return Assessment(
                claims=claims[:3],
                gap=None if claims else "离线资料无法支持该维度。",
                followup_query="eventsource last event id"
                if data["dimension"] == "断线补发"
                else None,
            )
        if schema is Verdict:
            return Verdict(supported=list(range(len(data["claims"]))))
        raise TypeError(schema)
