import asyncio
import hashlib
from io import BytesIO

import httpx
import pytest
from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from research.agents import select_evidence
from research.config import Settings
from research.contracts import Passage, Plan, Quote, ResearchRequest, Selection
from research.documents import index, search
from research.harness import Harness
from research.providers import LiveModel, public_url
from research.store import Store, utc_now


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/hosts",
        "http://localhost",
        "http://127.0.0.1",
        "http://169.254.169.254",
        "http://metadata.internal",
        "http://user:pass@example.org",
        "https://example.org:22",
        "https://example.org/a\\b",
        "https://0x7f.0x0.0x0.0x1",
    ],
)
def test_web_url_restrictions(url):
    assert public_url(url) is None


def test_web_url_normalization():
    assert public_url("https://EXAMPLE.ORG/article?q=v#local") == (
        "https://example.org/article?q=v"
    )


def test_production_configuration_fails_closed():
    with pytest.raises(ValidationError):
        Settings(mode="live", access_token=None, model_key=None, tavily_key=None, model_name="")


def test_pdf_ingestion_retains_page_location(tmp_path):
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 140 Td (SSE replays persisted progress events.) Tj ET")
    page[NameObject("/Contents")] = stream
    buffer = BytesIO()
    writer.write(buffer)
    store = Store(tmp_path)
    doc = index(store, "progress.pdf", buffer.getvalue())
    passage = search(store, [doc["id"]], "persisted progress")[0]
    assert "第 1 页" in passage.locator
    assert passage.text == "SSE replays persisted progress events."


async def test_live_model_validates_schema_and_records_provider_usage():
    settings = Settings(
        mode="live",
        model_key="test-model",
        tavily_key="test-tavily",
        access_token="x" * 32,
        model_name="test",
    )

    def respond(request):
        assert request.headers["Authorization"] == "Bearer test-model"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"dimensions":[{"title":"A","query":"a"}]}'}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 10},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        plan, usage = await LiveModel(client, settings).ask(Plan, "plan", {"question": "q"}, 100)
    assert plan.dimensions[0].title == "A"
    assert usage == (40, 10)


async def test_journal_reuses_result_and_caps_calls(tmp_path):
    store = Store(tmp_path)
    run = store.create(ResearchRequest(question="q", topic="t"))["id"]
    state = {"calls": 0}

    class Model:
        async def ask(self, schema, instruction, payload, limit):
            state["calls"] += 1
            return Plan(dimensions=[{"title": "A", "query": "a"}]), (4, 10)

    settings = Settings(data_dir=tmp_path, max_steps=1)
    harness = Harness(settings, store, Model(), asyncio.Semaphore(2))

    async def call(key):
        return await harness.model_call(run, key, "parent", Plan, "plan", {}, None)

    first = await call("plan")
    assert first == await call("plan")
    assert await call("next") == (None, "budget_exhausted")
    assert state["calls"] == 1
    assert store.calls(run)[0]["output_tokens"] == 10


async def test_invalid_verbatim_quote_is_discarded(tmp_path):
    store = Store(tmp_path)
    run = store.create(ResearchRequest(question="q", topic="t"))["id"]

    class Model:
        async def ask(self, schema, instruction, payload, limit):
            return Selection(quotes=[Quote(index=0, text="fabricated text")]), (4, 10)

    source = "actual source content"
    passage = Passage(
        source="document",
        title="source",
        locator="page 1",
        text=source,
        retrieved_at=utc_now(),
        snapshot_sha256=hashlib.sha256(source.encode()).hexdigest(),
    )
    harness = Harness(Settings(data_dir=tmp_path), store, Model(), asyncio.Semaphore(2))
    result = await select_evidence(harness, run, "quote", "document", "d", [passage], None, [])
    assert not result.evidence
    assert result.gaps
