from hashlib import sha256

from research.evaluation import EvaluationSettings, ExpectedResult, score


def test_evaluation_rejects_invalid_recommendation_citation_and_snapshot():
    text = "The application persists progress events."
    item = {
        "id": "persist",
        "source": "web",
        "url": "https://example.com/events",
        "text": text,
        "quote": text,
        "snapshot_sha256": sha256(text.encode()).hexdigest(),
    }
    recommendation = {"sources": [item["id"]]}
    row = {
        "status": "completed",
        "result": {
            "dimensions": [{"title": "Persistence"}],
            "assessments": {"0": {"gap": None, "claims": [{"sources": [item["id"]]}]}},
            "evidence": {"0": [item]},
            "recommendation": [recommendation],
            "coverage": [1],
        },
    }
    events = [{"kind": "collecting", "data": {"dimensions": ["Persistence"]}}]
    expected = ExpectedResult(
        (1,), {"Persistence": item["url"]}, recommendation_sources=(item["url"],)
    )

    assert score(row, 10, [], events, expected)["passed"]

    recommendation["sources"] = ["missing"]
    item["snapshot_sha256"] = "stale"
    result = score(row, 10, [], events, expected)
    assert not result["passed"]
    assert result["failed_checks"] == [
        "recommendation_sources",
        "verbatim_citations",
        "snapshot_hashes",
    ]
    assert result["verbatim_citations"] == 1
    assert result["citations"] == 2


def test_evaluation_ignores_dotenv_and_process_overrides(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("RESEARCH_MODE=live\n", encoding="utf-8")
    monkeypatch.setenv("RESEARCH_MAX_STEPS", "invalid")
    monkeypatch.setenv("RESEARCH_REPAIR_ROUNDS", "2")

    settings = EvaluationSettings(data_dir=tmp_path, repair_rounds=0)

    assert settings.mode == "demo"
    assert settings.max_steps == 90
    assert settings.repair_rounds == 0
