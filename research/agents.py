import asyncio
import hashlib

from research.contracts import (
    Action,
    Evidence,
    EvidenceBatch,
    Passage,
    ReadResult,
    Schema,
    SearchResult,
    Selection,
)
from research.documents import search


class Matches(Schema):
    passages: list[Passage]


async def select_evidence(harness, run, key, role, dimension, passages, deadline, gaps):
    if not passages:
        return EvidenceBatch(gaps=gaps or ["未找到可用原文。"])
    candidates = [
        {"title": passage.title[:160], "source": passage.source, "text": passage.text}
        for passage in passages
    ]
    selected, error = await harness.model_call(
        run,
        key,
        role,
        Selection,
        "Select verbatim snippets relevant to the dimension. Report gaps only if no snippet "
        "answers a specific aspect. Use the zero-based passage index. Never paraphrase a quote.",
        {"dimension": dimension, "passages": candidates},
        deadline,
    )
    if selected is None:
        return EvidenceBatch(gaps=gaps + [error])
    evidence = {}
    for quote in selected.quotes:
        if quote.index >= len(passages):
            continue
        passage = passages[quote.index]
        if quote.text not in passage.text:
            continue
        digest = hashlib.sha256(
            f"{passage.locator}\0{passage.snapshot_sha256}\0{quote.text}".encode()
        ).hexdigest()
        evidence[digest] = Evidence(id=digest, quote=quote.text, **passage.model_dump())
    return EvidenceBatch(
        evidence=list(evidence.values()),
        gaps=gaps + selected.gaps + ([] if evidence else ["未抽取到可逐字核对的片段。"]),
    )


async def web_agent(harness, web, run, prefix, dimension, query, deadline):
    role = "web"
    candidates = {}
    fetched = set()
    searched = set()
    passages, gaps, history = [], [], []

    async def search_web(value, step):
        searched.add(value)
        result, error = await harness.tool(
            run,
            f"{prefix}.search.{step}",
            role,
            "search_web",
            SearchResult,
            {"query": value},
            deadline,
            lambda: web.search(value),
        )
        if error:
            gaps.append(error)
        elif result:
            candidates.update({item.url: item for item in result.results})
        history.append({"search": value, "results": len(result.results) if result else 0})

    await search_web(query, 0)
    for step in range(1, 4):
        urls = [url for url in candidates if url not in fetched][:5]
        decision, error = await harness.model_call(
            run,
            f"{prefix}.action.{step}",
            role,
            Action,
            "Act as a web research agent. Choose read and return an index into urls, "
            "search and return a revised public search query, or stop. Prefer original "
            "sources. Use tool outcomes to adapt. Search snippets are leads, not evidence. "
            "Do not include private constraints, attachments or identifiers in queries.",
            {
                "dimension": dimension,
                "query": query,
                "urls": [candidates[url].model_dump() for url in urls],
                "read": len(passages),
                "history": history,
            },
            deadline,
        )
        if error:
            gaps.append(error)
        if decision is None or decision.action == "stop":
            break
        if decision.action == "search":
            if decision.value and decision.value not in searched:
                await search_web(decision.value, step)
            continue
        if decision.value in [str(i) for i in range(len(urls))]:
            url = urls[int(decision.value)]
            fetched.add(url)
            result, error = await harness.tool(
                run,
                f"{prefix}.read.{step}",
                role,
                "read_web",
                ReadResult,
                {"url": url, "query": query},
                deadline,
                lambda: web.read(url, query),
            )
            history.append(
                {
                    "read": url,
                    "error": error,
                    "excerpt": (result.passage.text[:450] if result and result.passage else ""),
                }
            )
            if result and result.passage:
                passages.append(result.passage.model_copy(update={"title": candidates[url].title}))
            elif error:
                gaps.append(error)
        if len(passages) == 2:
            break
    return await select_evidence(
        harness, run, f"{prefix}.quotes", role, dimension, passages, deadline, gaps
    )


async def document_agent(harness, run, prefix, dimension, query, doc_ids, deadline):
    if not doc_ids:
        return EvidenceBatch()
    role = "document"

    async def retrieve():
        return Matches(passages=await asyncio.to_thread(search, harness.store, doc_ids, query))

    found, error = await harness.tool(
        run,
        f"{prefix}.fts",
        role,
        "fts5_search",
        Matches,
        {"query": query, "documents": doc_ids},
        deadline,
        retrieve,
    )
    return await select_evidence(
        harness,
        run,
        f"{prefix}.quotes",
        role,
        dimension,
        found.passages if found else [],
        deadline,
        [error] if error else [],
    )
