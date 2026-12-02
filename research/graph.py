import asyncio
import re
from html import escape
from time import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from research.agents import document_agent, web_agent
from research.contracts import Assessment, Dimension, Plan, Verdict
from research.providers import public_url


class ResearchState(TypedDict, total=False):
    run_id: str
    request: dict
    preference: str
    related_sources: list[str]
    plan: list[dict]
    question_to_user: str
    clarification: str
    pending: list[int]
    round: int
    deadline: float
    evidence: dict[str, list[dict]]
    assessments: dict[str, dict]
    gaps: dict[str, list[str]]
    coverage: list[int]
    report: dict


def render_report(state, mode, recommendation):
    def plain(value):
        return re.sub(r"([\\`*_[\]#|])", r"\\\1", escape(" ".join(value.split())))

    lines = [
        "# " + plain(state["request"]["question"]),
        "",
        f"任务 ID：{state['run_id']}  ",
        f"运行模式：{'离线样例' if mode == 'demo' else '联网研究'}",
    ]
    used = {}
    available = {item["id"]: item for items in state["evidence"].values() for item in items}
    sections = [
        (item["title"], state["assessments"][str(i)]) for i, item in enumerate(state["plan"])
    ]
    if recommendation:
        sections.insert(0, ("选型建议", {"claims": recommendation, "gap": None}))
    for title, assessment in sections:
        lines += ["", "## " + plain(title), ""]
        for claim in assessment["claims"]:
            refs = []
            for source in claim["sources"]:
                if source not in used:
                    used[source] = (len(used) + 1, available[source])
                refs.append(f"[{used[source][0]}]")
            lines.append(
                f"- {plain(claim['text'])} {' '.join(refs)}（{plain(claim['condition'])}）"
            )
        if assessment["gap"]:
            lines.append("- 未决问题：" + plain(assessment["gap"]))
    if used:
        lines += ["", "## 证据", ""]
    for number, item in used.values():
        url = item["url"]
        locator = f"<{url}>" if public_url(url) else plain(item["locator"])
        lines += [
            f"{number}. {plain(item['title'])} · {locator} · {item['retrieved_at']}",
            f"   > {plain(item['quote'])}",
        ]
    return "\n".join(lines) + "\n"


def build_graph(harness, web, checkpoint):
    store = harness.store
    settings = harness.settings

    def evidence_refs(evidence):
        return {
            item["id"]: {key: item[key] for key in ("id", "quote", "source", "title", "url")}
            for item in evidence[-18:]
        }

    async def audit_claims(state, prefix, dimension, claims, refs, instruction):
        candidates = [claim for claim in claims if set(claim.sources) <= refs.keys()]
        if not candidates:
            return [], None
        verdict, _ = await harness.model_call(
            state["run_id"],
            f"{prefix}.verdict",
            "verifier",
            Verdict,
            instruction,
            {
                "dimension": dimension,
                "claims": [claim.model_dump() for claim in candidates],
                "evidence": list(refs.values()),
            },
            state["deadline"],
        )
        if not verdict:
            return [], None
        return [claim for i, claim in enumerate(candidates) if i in verdict.supported], verdict.gap

    async def plan(state):
        request = state["request"]
        result, error = await harness.model_call(
            state["run_id"],
            "parent.plan",
            "parent",
            Plan,
            "Plan up to four distinct essential dimensions for a technical decision research "
            "report. Produce short targeted search queries based on the public question. "
            "Ask a single clarification if a missing input would materially affect the conclusions.",
            {
                "question": request["question"],
                "previous_sources": state["related_sources"],
            },
            None,
        )
        if result is None:
            result = Plan(
                dimensions=[Dimension(title="关键原始资料", query=request["question"][:300])]
            )
        question = result.clarification or (
            "这份研究需要满足哪些技术环境、版本或部署约束？" if request["clarify"] else ""
        )
        store.event(state["run_id"], "planned", dimensions=len(result.dimensions), error=error)
        return {
            "plan": [item.model_dump() for item in result.dimensions],
            "question_to_user": question,
        }

    async def clarify(state):
        return {"clarification": interrupt({"question": state["question_to_user"]})}

    async def initialize(state):
        deadline = store.deadline(state["run_id"], settings.max_seconds)
        return {
            "plan": state["plan"],
            "pending": list(range(len(state["plan"]))),
            "round": 0,
            "evidence": {},
            "assessments": {},
            "gaps": {},
            "coverage": [],
            "deadline": deadline,
        }

    async def collect(state):
        run = state["run_id"]
        current = state["round"]
        store.event(
            run,
            "collecting",
            round=current,
            dimensions=[state["plan"][i]["title"] for i in state["pending"]],
        )

        async def research(index):
            key = str(index)
            dim = state["plan"][index]
            assessment = state["assessments"].get(key, {})
            followup = assessment.get("followup_query")
            web_query = dim["query"]
            if current:
                # The assessment can include private inputs. The web agent refines public queries.
                web_query = (
                    followup
                    if settings.mode == "demo" and followup
                    else f"{web_query[:250]} official documentation"
                )
            document_query = f"{followup or dim['query']} {dim['title']}"
            prefix = f"r{current}.d{index}"
            return await asyncio.gather(
                web_agent(
                    harness, web, run, f"{prefix}.web", dim["title"], web_query, state["deadline"]
                ),
                document_agent(
                    harness,
                    run,
                    f"{prefix}.doc",
                    dim["title"],
                    document_query,
                    state["request"]["document_ids"],
                    state["deadline"],
                ),
            )

        results = await asyncio.gather(*(research(i) for i in state["pending"]))
        evidence = state["evidence"].copy()
        gaps = state["gaps"].copy()
        for index, batches in zip(state["pending"], results, strict=True):
            key = str(index)
            items = {item["id"]: item for item in evidence.get(key, [])}
            for batch in batches:
                items.update({item.id: item.model_dump() for item in batch.evidence})
            evidence[key] = list(items.values())
            gaps[key] = list(
                dict.fromkeys(gaps.get(key, []) + [gap for batch in batches for gap in batch.gaps])
            )
        return {"evidence": evidence, "gaps": gaps}

    async def verify(state):
        run = state["run_id"]

        async def check(index):
            key = str(index)
            dim = state["plan"][index]["title"]
            evidence = state["evidence"].get(key, [])
            refs = evidence_refs(evidence)
            prefix = f"r{state['round']}.d{index}"
            value, error = await harness.model_call(
                run,
                f"{prefix}.assessment",
                "parent",
                Assessment,
                "Synthesize source-supported claims for this dimension. Each claim must cite "
                "only listed evidence IDs and state the applicable conditions/version. "
                "Report a gap for missing/conflicting evidence, even with some supported claims. "
                "Propose a targeted public followup_query for the gap. Avoid private details "
                "in that query. With zero evidence, return zero claims.",
                {
                    "dimension": dim,
                    "question": state["request"]["question"],
                    "constraints": state["request"]["constraints"],
                    "clarification": state.get("clarification"),
                    "preference": state["preference"],
                    "evidence": list(refs.values()),
                    "agent_gaps": state["gaps"].get(key, []),
                },
                state["deadline"],
            )
            if value is None:
                prior = state["assessments"].get(key)
                return (
                    prior if prior else Assessment(gap=f"证据核验未完成（{error}）。").model_dump()
                )
            claims, verification_gap = await audit_claims(
                state,
                prefix,
                dim,
                value.claims,
                refs,
                "Audit each numbered claim. Mark an index supported only when every cited "
                "quote directly supports the statement within its condition and no material "
                "conflict is ignored. Flag unresolved version or deployment assumptions.",
            )
            prior = state["assessments"].get(key)
            if prior and prior["claims"] and not claims:
                return prior
            gap = value.gap or verification_gap
            if len(claims) != len(value.claims) or not claims:
                gap = gap or "该维度仍缺少与结论及适用条件匹配的引文。"
            return Assessment(
                claims=claims, gap=gap, followup_query=value.followup_query
            ).model_dump()

        checks = await asyncio.gather(*(check(i) for i in state["pending"]))
        assessments = state["assessments"] | {
            str(i): value for i, value in zip(state["pending"], checks, strict=True)
        }
        pending = [i for i in range(len(state["plan"])) if assessments[str(i)]["gap"]]
        covered = sum(bool(value["claims"]) for value in assessments.values())
        store.event(run, "verified", round=state["round"], covered=covered, gaps=len(pending))
        return {
            "assessments": assessments,
            "pending": pending,
            "round": state["round"] + 1,
            "coverage": [*state["coverage"], covered],
        }

    def next_node(state):
        if state["pending"] and state["round"] <= settings.repair_rounds:
            if state["deadline"] > time():
                return "collect"
        return "report"

    async def report(state):
        accepted = {
            ref
            for value in state["assessments"].values()
            for claim in value["claims"]
            for ref in claim["sources"]
        }
        refs = evidence_refs(
            [
                item
                for items in state["evidence"].values()
                for item in items
                if item["id"] in accepted
            ]
        )
        recommendation = []
        if refs and not state["pending"]:
            result, _ = await harness.model_call(
                state["run_id"],
                "report.recommendation",
                "parent",
                Assessment,
                "Recommend a choice when the verified findings support a decision. Explicitly "
                "state the conditions that make the choice appropriate. Cite the available evidence "
                "IDs. If a decision is unsupported, return no claims.",
                {
                    "dimension": "选型建议",
                    "question": state["request"]["question"],
                    "constraints": state["request"]["constraints"],
                    "clarification": state.get("clarification"),
                    "assessments": state["assessments"],
                    "evidence": list(refs.values()),
                },
                state["deadline"],
            )
            if result and not result.gap:
                claims, gap = await audit_claims(
                    state,
                    "report",
                    "选型建议",
                    result.claims,
                    refs,
                    "Accept a recommendation only if it follows from the cited evidence "
                    "under its stated assumptions. Reject claims about unverified capabilities.",
                )
                if not gap:
                    recommendation = [claim.model_dump() for claim in claims]
        return {
            "report": {
                "markdown": render_report(state, settings.mode, recommendation),
                "recommendation": recommendation,
                "dimensions": state["plan"],
                "evidence": state["evidence"],
                "assessments": state["assessments"],
                "coverage": state["coverage"],
                "retrieval_gaps": state["gaps"],
                "mode": settings.mode,
            }
        }

    graph = StateGraph(ResearchState)
    for node in (plan, clarify, initialize, collect, verify, report):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges(
        "plan",
        lambda state: "clarify" if state["question_to_user"] else "initialize",
        ["clarify", "initialize"],
    )
    graph.add_edge("clarify", "initialize")
    graph.add_edge("initialize", "collect")
    graph.add_edge("collect", "verify")
    graph.add_conditional_edges("verify", next_node, ["collect", "report"])
    graph.add_edge("report", END)
    return graph.compile(checkpointer=checkpoint)
