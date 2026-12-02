import asyncio
import hashlib
import json
from time import time

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from research import web_mcp
from research.agents import select_evidence
from research.config import Settings
from research.contracts import (
    Action,
    Assessment,
    Passage,
    Plan,
    Quote,
    ResearchRequest,
    SearchResult,
    Selection,
)
from research.graph import build_graph
from research.harness import Harness
from research.store import Store, utc_now


async def test_live_web_search_uses_public_inputs(tmp_path):
    settings = Settings(
        mode="live",
        data_dir=tmp_path,
        model_name="test",
        model_key="test-model",
        tavily_key="test-search",
        access_token="x" * 32,
    )
    store = Store(tmp_path)
    request = ResearchRequest(
        question="Public API question", topic="api", constraints="private-deployment", clarify=True
    )
    run = store.create(request)["id"]
    model_inputs = []
    searches = []

    class Model:
        async def ask(self, schema, instruction, payload, limit):
            model_inputs.append((schema, payload))
            if schema is Plan:
                value = Plan(dimensions=[{"title": "API", "query": "public API specification"}])
            elif schema is Action:
                value = Action(action="stop")
            else:
                assert schema is Assessment
                value = Assessment(gap="Needs support", followup_query="private-deployment")
            return value, (None, None)

    class Web:
        async def search(self, query):
            searches.append(query)
            return SearchResult()

    harness = Harness(settings, store, Model(), asyncio.Semaphore(2))
    graph = build_graph(harness, Web(), InMemorySaver())
    config = {"configurable": {"thread_id": run}}
    await graph.ainvoke(
        {
            "run_id": run,
            "request": request.model_dump(),
            "preference": "private-preference",
            "related_sources": [],
        },
        config,
    )
    result = await graph.ainvoke(Command(resume="private-clarification"), config)

    assert searches == [
        "public API specification",
        "public API specification official documentation",
    ]
    for schema, payload in model_inputs:
        if schema in {Plan, Action}:
            assert "private-" not in json.dumps(payload)
        else:
            assert payload["constraints"] == "private-deployment"
            assert payload["clarification"] == "private-clarification"
    assert result["report"]["assessments"]["0"]["gap"] == "Needs support"


async def test_expired_deadline_does_not_invoke_provider(tmp_path):
    store = Store(tmp_path)
    run = store.create(ResearchRequest(question="q", topic="t"))["id"]
    invoked = []

    class Model:
        async def ask(self, schema, instruction, payload, limit):
            invoked.append(payload)
            return Plan(dimensions=[{"title": "A", "query": "a"}]), (None, None)

    harness = Harness(Settings(data_dir=tmp_path), store, Model(), asyncio.Semaphore(1))
    assert await harness.model_call(run, "plan", "parent", Plan, "plan", {}, time() - 1) == (
        None,
        "deadline_exceeded",
    )
    assert not invoked
    assert store.calls(run)[0]["error"] == "deadline_exceeded"


async def test_quote_ids_distinguish_source_snapshots_and_selection_fits_model_budget(tmp_path):
    store = Store(tmp_path)
    run = store.create(ResearchRequest(question="q", topic="t"))["id"]
    quote = "Source passage"
    url = "https://example.com/" + "a" * 1900
    passages = [
        Passage(
            source="web",
            title=url,
            locator=url,
            url=url,
            text=source,
            retrieved_at=utc_now(),
            snapshot_sha256=hashlib.sha256(source.encode()).hexdigest(),
        )
        for source in (quote + "网" * 4750, quote + "页" * 4750)
    ]
    sizes = []

    class Model:
        async def ask(self, schema, instruction, payload, limit):
            sizes.append(len(json.dumps(payload, ensure_ascii=False).encode()))
            return Selection(quotes=[Quote(index=i, text=quote) for i in range(2)]), (None, None)

    harness = Harness(Settings(data_dir=tmp_path), store, Model(), asyncio.Semaphore(1))
    batch = await select_evidence(harness, run, "quote", "web", "d", passages, None, [])
    assert {item.snapshot_sha256 for item in batch.evidence} == {
        item.snapshot_sha256 for item in passages
    }
    assert len({item.id for item in batch.evidence}) == 2
    assert sizes[0] <= 30_000


async def test_extraction_requires_the_requested_source(monkeypatch):
    expected = "https://example.com/primary"

    async def tavily(endpoint, payload):
        assert endpoint == "extract"
        assert payload["urls"] == [expected]
        return {"results": [{"url": "https://example.org/unrelated", "raw_content": "A fact"}]}

    monkeypatch.setattr(web_mcp, "DEMO", False)
    monkeypatch.setattr(web_mcp, "tavily", tavily)
    result = await web_mcp.read_web(expected, "evidence")
    assert result.passage is None
    assert result.error == "source_url_mismatch"
