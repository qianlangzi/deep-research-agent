import hashlib
from dataclasses import dataclass

from research.config import Settings
from research.demo import QUESTION

RFC = "https://www.rfc-editor.org/rfc/rfc6455"
EVENTSOURCE = (
    "https://html.spec.whatwg.org/multipage/server-sent-events.html#the-last-event-id-header"
)
NGINX = "https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering"
FASTAPI = "https://fastapi.tiangolo.com/advanced/websockets/"
ATTACHMENT_NAME = "progress-api-policy.md"
ATTACHMENT_QUOTE = "进度 API 根据 Last-Event-ID 补发最近 100 条已持久化的进度事件。"
ATTACHMENT = f"# 进度事件回放\n{ATTACHMENT_QUOTE}\n"
DOCUMENT_SOURCE = f"document:{ATTACHMENT_NAME}"
REPLAY = "断线补发"


class EvaluationSettings(Settings):
    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        return (init_settings,)


@dataclass(frozen=True)
class ExpectedResult:
    coverage: tuple[int, ...]
    sources: dict[str, str | None]
    repair_dimensions: tuple[str, ...] = ()
    recommendation_sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    single_pass: ExpectedResult
    targeted_repair: ExpectedResult
    attachment: bool = False


PROTOCOL_SOURCES = {
    "通信方向": RFC,
    REPLAY: None,
    "代理缓冲": NGINX,
    "FastAPI 接入": FASTAPI,
}
UNKNOWN_SOURCES = {"核对问题的原始资料": None}
ATTACHMENT_RESULT = ExpectedResult((4,), PROTOCOL_SOURCES | {REPLAY: DOCUMENT_SOURCE})
CASES = (
    Case(
        "protocol_choice",
        QUESTION,
        ExpectedResult((3,), PROTOCOL_SOURCES),
        ExpectedResult(
            (3, 4), PROTOCOL_SOURCES | {REPLAY: EVENTSOURCE}, (REPLAY,), (RFC, EVENTSOURCE)
        ),
    ),
    Case(
        "insufficient_sources",
        "Example SDK 42.0 的弃用策略是什么？",
        ExpectedResult((0,), UNKNOWN_SOURCES),
        ExpectedResult((0, 0), UNKNOWN_SOURCES, tuple(UNKNOWN_SOURCES)),
    ),
    Case(
        "attachment_replay_policy",
        "结合附件中的回放策略，为 FastAPI 进度推送选择 SSE 或 WebSocket。",
        ATTACHMENT_RESULT,
        ATTACHMENT_RESULT,
        attachment=True,
    ),
)


def score(row, elapsed_ms, calls, events, expected: ExpectedResult):
    metrics = {"status": row["status"], "calls": len(calls), "elapsed_ms": elapsed_ms}
    result = row["result"]
    if result is None:
        return metrics | {"passed": False, "failed_checks": ["result_present"]}

    snapshots = [item for items in result["evidence"].values() for item in items]
    evidence = {item["id"]: item for item in snapshots}

    def source_label(source_id):
        item = evidence.get(source_id)
        if item is None:
            return "unresolved:" + source_id
        return item["url"] if item["source"] == "web" else "document:" + item["title"]

    dimensions = [item["title"] for item in result["dimensions"]]
    assessments = result["assessments"]
    gap_dimensions = [
        title for i, title in enumerate(dimensions) if assessments.get(str(i), {}).get("gap")
    ]
    expected_gaps = [title for title, source in expected.sources.items() if source is None]
    recommendation = result.get("recommendation", [])
    recommendation_citations = [source for claim in recommendation for source in claim["sources"]]
    assessment_citations = [
        (title, source)
        for i, title in enumerate(dimensions)
        for claim in assessments.get(str(i), {}).get("claims", [])
        for source in claim["sources"]
    ]
    citations = [source for _, source in assessment_citations] + recommendation_citations
    expected_pairs = {(title, source) for title, source in expected.sources.items() if source}
    source_pairs = {(title, source_label(source)) for title, source in assessment_citations}
    verbatim = sum(
        source in evidence
        and bool(evidence[source]["quote"])
        and evidence[source]["quote"] in evidence[source]["text"]
        for source in citations
    )
    valid_snapshots = sum(
        hashlib.sha256(item["text"].encode("utf-8")).hexdigest() == item["snapshot_sha256"]
        for item in snapshots
    )
    collected = [event["data"]["dimensions"] for event in events if event["kind"] == "collecting"]
    expected_collected = [list(expected.sources)]
    if expected.repair_dimensions:
        expected_collected.append(list(expected.repair_dimensions))
    checks = {
        "status": row["status"] == ("partial" if expected_gaps else "completed"),
        "dimensions": dimensions == list(expected.sources)
        and set(assessments) == {str(i) for i in range(len(dimensions))},
        "coverage": result["coverage"] == list(expected.coverage),
        "unresolved": gap_dimensions == expected_gaps,
        "retrieval_scope": collected == expected_collected,
        "assessment_sources": source_pairs == expected_pairs,
        "recommendation_sources": bool(recommendation) == bool(expected.recommendation_sources)
        and {source_label(source) for source in recommendation_citations}
        == set(expected.recommendation_sources),
        "verbatim_citations": verbatim == len(citations),
        "snapshot_hashes": valid_snapshots == len(snapshots),
        "attachment_quote": DOCUMENT_SOURCE not in expected.sources.values()
        or any(
            source_label(source) == DOCUMENT_SOURCE
            and evidence[source]["quote"] == ATTACHMENT_QUOTE
            for _, source in assessment_citations
        ),
    }
    failed_checks = [name for name, passed in checks.items() if not passed]
    return metrics | {
        "passed": not failed_checks,
        "failed_checks": failed_checks,
        "dimensions": len(dimensions),
        "coverage_per_round": result["coverage"],
        "unresolved_dimensions": len(gap_dimensions),
        "retrieval_dimensions_per_round": collected,
        "expected_source_pairs": len(expected_pairs),
        "matched_source_pairs": len(source_pairs & expected_pairs),
        "unexpected_source_pairs": len(source_pairs - expected_pairs),
        "verbatim_citations": verbatim,
        "citations": len(citations),
        "recommendation_citations": len(recommendation_citations),
        "valid_snapshot_hashes": valid_snapshots,
        "evidence_snapshots": len(snapshots),
    }
