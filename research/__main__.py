import argparse
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from research.config import Settings
from research.contracts import ResearchRequest
from research.demo import QUESTION
from research.documents import index
from research.evaluation import ATTACHMENT, ATTACHMENT_NAME, CASES, EvaluationSettings, score
from research.runtime import runtime


async def run_once(service, request):
    row = service.store.create(request)
    run_id = row["id"]
    started = perf_counter()
    service.wake.set()
    while True:
        if service.dispatcher.done():
            service.dispatcher.result()
            raise RuntimeError("Research dispatcher is unavailable")
        row = service.store.run(run_id)
        if row["status"] in {"completed", "partial", "failed", "waiting"}:
            return row, round((perf_counter() - started) * 1000)
        await asyncio.sleep(0.05)


async def evaluate():
    results = []
    with TemporaryDirectory(prefix="research-eval-") as folder:
        for repairs, profile in [(0, "single_pass"), (1, "targeted_repair")]:
            settings = EvaluationSettings(
                data_dir=Path(folder) / profile,
                repair_rounds=repairs,
            )
            async with runtime(settings) as service:
                for case in CASES:
                    document_ids = []
                    if case.attachment:
                        document = index(service.store, ATTACHMENT_NAME, ATTACHMENT.encode("utf-8"))
                        document_ids.append(document["id"])
                    request = ResearchRequest(
                        question=case.question, topic="evaluation", document_ids=document_ids
                    )
                    row, ms = await run_once(service, request)
                    _, events = service.store.event_batch(row["id"], 0)
                    metrics = score(
                        row,
                        ms,
                        service.store.calls(row["id"]),
                        events,
                        case.targeted_repair if repairs else case.single_pass,
                    )
                    results.append({"case": case.name, "profile": profile, **metrics})
    print(json.dumps({"mode": "demo", "runs": results}, ensure_ascii=False, indent=2))
    return 0 if all(result["passed"] for result in results) else 1


async def cli(arguments):
    if arguments.command == "evaluate":
        return await evaluate()
    settings = Settings()
    async with runtime(settings) as service:
        row, _ = await run_once(
            service, ResearchRequest(question=arguments.question, topic=arguments.topic)
        )
        if row["result"]:
            print(row["result"]["markdown"])
            return 0
        print(f"Run {row['id']} ended as {row['status']}.", file=sys.stderr)
        if row["clarification"]:
            print(row["clarification"], file=sys.stderr)
            print("Open this run in the workbench to provide an answer.", file=sys.stderr)
        return 1


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Deep Research")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Run research and print Markdown")
    run.add_argument("question", nargs="?", default=QUESTION)
    run.add_argument("--topic", default="fastapi")
    commands.add_parser("evaluate", help="Compare one pass and gap repair on pinned fixtures")
    raise SystemExit(asyncio.run(cli(parser.parse_args())))


if __name__ == "__main__":
    main()
