import asyncio
import hashlib
import json
from time import monotonic, sleep

from fastapi.testclient import TestClient

from research.api import create_app
from research.config import Settings
from research.demo import QUESTION
from research.providers import Web


def wait_for(client, run_id, *states):
    end = monotonic() + 15
    while monotonic() < end:
        run = client.get(f"/api/v1/runs/{run_id}").json()
        if run["status"] in {*states, "failed", "completed", "partial"}:
            assert run["status"] in states, run
            return run
        sleep(0.05)
    raise AssertionError(f"Timed out: {run}")


def start(client, **fields):
    response = client.post("/api/v1/runs", json={"question": QUESTION, "topic": "fastapi"} | fields)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def test_clarification_restart_targeted_repair_and_sse(tmp_path):
    settings = Settings(data_dir=tmp_path)
    with TestClient(create_app(settings)) as client:
        run_id = start(client, clarify=True)
        path = f"/api/v1/runs/{run_id}"
        wait_for(client, run_id, "waiting")
        before = client.get(f"{path}/events").text
        cursor = max(int(line[4:]) for line in before.splitlines() if line.startswith("id: "))
        assert "event: waiting" in before
        assert client.get("/health/ready").status_code == 200

    with TestClient(create_app(settings)) as client:
        response = client.post(f"{path}/clarification", json={"answer": "仅向浏览器推送进度"})
        assert response.status_code == 202
        assert client.post(f"{path}/clarification", json={"answer": "重复"}).status_code == 409
        run = wait_for(client, run_id, "completed")
        assert run["result"]["coverage"] == [3, 4]
        after = client.get(f"{path}/events", headers={"Last-Event-ID": str(cursor)}).text
        events = [json.loads(line[6:]) for line in after.splitlines() if line.startswith("data: ")]
        assert all(event["id"] > cursor for event in events)
        assert events[-1]["kind"] == "completed"
        assert [
            event["data"]["dimensions"] for event in events if event["kind"] == "collecting"
        ] == [
            ["通信方向", "断线补发", "代理缓冲", "FastAPI 接入"],
            ["断线补发"],
        ]
        items = [item for values in run["result"]["evidence"].values() for item in values]
        for item in items:
            assert item["quote"] in item["text"]
            assert item["snapshot_sha256"] == hashlib.sha256(item["text"].encode()).hexdigest()
        trace = client.get(f"{path}/calls").json()
        assert len([call for call in trace if call["key"] == "parent.plan"]) == 1
        assert {"search_web", "read_web", "Assessment", "Verdict"} <= {
            call["name"] for call in trace
        }
        assert "Last-Event-ID" in client.get(f"{path}/report").text
        assert run["result"]["recommendation"]


def test_mid_research_restart_reuses_completed_calls(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    original = Web.search

    async def stall(self, query):
        if query == "delivery gap":
            await asyncio.sleep(60)
        return await original(self, query)

    with monkeypatch.context() as patch, TestClient(create_app(settings)) as client:
        patch.setattr(Web, "search", stall)
        run_id = start(client)
        path = f"/api/v1/runs/{run_id}"
        end = monotonic() + 10
        while monotonic() < end:
            rows = client.get(f"{path}/calls").json()
            reads = [row for row in rows if row["name"] == "read_web" and row["status"] == "ok"]
            if len(reads) == 3:
                break
            sleep(0.05)
        assert len(reads) == 3
        assert any(r["status"] == "started" and r["key"] == "r0.d1.web.search.0" for r in rows)

    with TestClient(create_app(settings)) as client:
        result = wait_for(client, run_id, "completed")["result"]
        assert result["coverage"] == [3, 4]
        calls = {call["key"]: call for call in client.get(f"{path}/calls").json()}
        assert all(calls[call["key"]] == call for call in reads)
        assert calls["r0.d1.web.search.0"]["error"] == "interrupted_call"


def test_documents_and_follow_up(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path))) as client:
        response = client.post(
            "/api/v1/documents",
            params={"filename": "team.md"},
            content="# 代理规范\n本团队通过 NGINX buffering 设置控制流式响应。".encode(),
        )
        assert response.status_code == 201, response.text
        doc_id = response.json()["id"]
        assert (
            client.post(
                "/api/v1/documents", params={"filename": "bad.exe"}, content=b"unsupported"
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/preferences", json={"topic": " FASTAPI ", "note": "优先参考原始标准"}
            ).status_code
            == 200
        )
        parent = start(client, document_ids=[doc_id])
        results = wait_for(client, parent, "completed")["result"]
        document_evidence = [
            item
            for items in results["evidence"].values()
            for item in items
            if item["source"] == "document"
        ]
        assert any("代理规范" in item["locator"] for item in document_evidence)
        assert all(item["source"] == "web" for item in results["evidence"]["0"])
        assert any(
            "fts5_search" == call["name"]
            for call in client.get(f"/api/v1/runs/{parent}/calls").json()
        )
        response = client.post(
            f"/api/v1/runs/{parent}/follow-ups",
            json={"question": QUESTION, "topic": "fastapi"},
        )
        assert response.status_code == 202
        assert response.json()["input"]["document_ids"] == [doc_id]
        assert response.json()["parent_id"] == parent


def test_partial_and_access_control(tmp_path):
    settings = Settings(data_dir=tmp_path, repair_rounds=0, access_token="a" * 32)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/runs").status_code == 401
        assert client.get("/").status_code == 200
        client.headers["Authorization"] = "Bearer " + "a" * 32
        run_id = start(client)
        run = wait_for(client, run_id, "partial")
        assert run["result"]["coverage"] == [3]
        assert "未决问题" in run["result"]["markdown"]
        assert client.get(f"/api/v1/runs/{run_id}/events?after=99999").text == ""
