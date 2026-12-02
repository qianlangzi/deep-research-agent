"""Verify the offline workbench workflow against a running HTTP server."""

import argparse
import json
from time import monotonic, sleep

import httpx

from research.demo import QUESTION


def wait_until_ready(client: httpx.Client) -> None:
    deadline = monotonic() + 30
    while monotonic() < deadline:
        try:
            client.get("/health/ready").raise_for_status()
            return
        except (httpx.TransportError, httpx.HTTPStatusError):
            sleep(0.5)
    raise RuntimeError("Research service did not become ready within 30 seconds")


def events(client: httpx.Client, path: str, after: int = 0) -> list[dict]:
    response = client.get(f"{path}/events", headers={"Last-Event-ID": str(after)})
    response.raise_for_status()
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]


def smoke(client: httpx.Client) -> None:
    wait_until_ready(client)
    assert client.get("/").raise_for_status().text
    mode = client.get("/api/v1/settings").raise_for_status().json()["mode"]
    assert mode == "demo", "Run the HTTP smoke check against a demo-mode instance"
    document = (
        client.post(
            "/api/v1/documents",
            params={"filename": "proxy-policy.md"},
            content="# 代理规范\n本团队通过 NGINX buffering 设置控制流式响应。".encode(),
        )
        .raise_for_status()
        .json()
    )
    payload = {
        "question": QUESTION,
        "topic": "http-smoke",
        "clarify": True,
        "document_ids": [document["id"]],
    }
    start = client.post("/api/v1/runs", json=payload).raise_for_status()
    assert start.status_code == 202
    run_id = start.json()["id"]
    path = f"/api/v1/runs/{run_id}"
    first = events(client, path)
    assert first and first[-1]["kind"] == "waiting", first
    before = first[-1]["id"]
    answer = client.post(f"{path}/clarification", json={"answer": "仅向浏览器推送任务进度"})
    assert answer.raise_for_status().status_code == 202

    replay = events(client, path, after=before)
    assert replay and replay[0]["kind"] == "resumed", replay
    assert replay[-1]["kind"] == "completed", replay
    ids = [event["id"] for event in replay]
    assert ids[0] > before and ids == sorted(set(ids)), ids
    result = client.get(path).raise_for_status().json()["result"]
    sources = {item["source"] for items in result["evidence"].values() for item in items}
    assert sources == {"web", "document"}, sources
    markdown = client.get(f"{path}/report").raise_for_status()
    assert "Last-Event-ID" in markdown.text
    assert markdown.headers["content-type"].startswith("text/markdown")
    print(f"HTTP smoke check passed for {run_id} (clarification, SSE replay, evidence, Markdown)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    with httpx.Client(base_url=args.base_url, timeout=30, trust_env=False) as client:
        smoke(client)


if __name__ == "__main__":
    main()
