import hashlib
import os

import httpx
from mcp.server.fastmcp import FastMCP

from research.contracts import Passage, ReadResult, SearchResult, SourceCandidate
from research.demo import QUERIES, SNAPSHOTS
from research.providers import post_json, public_url
from research.store import utc_now

server = FastMCP("technical-research-web")
DEMO = os.environ.get("RESEARCH_MODE", "demo") == "demo"


async def tavily(endpoint, body):
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        return await post_json(
            client,
            f"https://api.tavily.com/{endpoint}",
            os.environ["RESEARCH_TAVILY_KEY"],
            body,
        )


@server.tool()
async def search_web(query: str) -> SearchResult:
    """Find candidate public sources by technical research query."""
    if not query.strip() or len(query) > 400:
        return SearchResult(error="invalid_query")
    if DEMO:
        url = QUERIES.get(query)
        if not url:
            return SearchResult()
        return SearchResult(results=[SourceCandidate(title=SNAPSHOTS[url][0], url=url)])
    try:
        result = await tavily("search", {"query": query, "max_results": 5, "safe_search": True})
        candidates = []
        for item in result["results"][:5]:
            if url := public_url(item.get("url")):
                candidates.append(
                    SourceCandidate(
                        title=str(item.get("title", ""))[:200] or url,
                        url=url,
                        snippet=str(item.get("content", ""))[:360],
                    )
                )
        return SearchResult(results=candidates)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return SearchResult(error="search_provider_error")


@server.tool()
async def read_web(url: str, query: str) -> ReadResult:
    """Read a public source previously returned by search."""
    if DEMO:
        snapshot = SNAPSHOTS.get(url)
        if not snapshot:
            return ReadResult(error="source_unavailable")
        title, text = snapshot[:2]
        when = "2026-12-01T00:00:00+00:00"
    else:
        url = public_url(url)
        if not url or len(query) > 400:
            return ReadResult(error="invalid_url_or_query")
        try:
            result = await tavily(
                "extract",
                {
                    "urls": [url],
                    "query": query,
                    "chunks_per_source": 3,
                    "format": "text",
                },
            )
            article = result["results"][0]
            if public_url(article.get("url")) != url:
                return ReadResult(error="source_url_mismatch")
            text = article["raw_content"][:4800].strip()
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            return ReadResult(error="extraction_provider_error")
        title, when = url, utc_now()
    if not text:
        return ReadResult(error="empty_source")
    return ReadResult(
        passage=Passage(
            source="web",
            title=title,
            locator=url,
            url=url,
            text=text,
            retrieved_at=when,
            snapshot_sha256=hashlib.sha256(text.encode()).hexdigest(),
        )
    )


if __name__ == "__main__":
    server.run(transport="stdio")
