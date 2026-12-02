import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager, closing

import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from research.config import Settings
from research.demo import DemoModel
from research.graph import build_graph
from research.harness import Harness
from research.providers import LiveModel, Web, web_session
from research.store import Store

log = logging.getLogger(__name__)


class Runtime:
    def __init__(self, settings, store, graph):
        self.settings = settings
        self.store = store
        self.graph = graph
        self.jobs = {}
        self.wake = asyncio.Event()

    def initial_state(self, run):
        request = run["input"]
        parent = self.store.run(run["parent_id"]) if run["parent_id"] else None
        sources = []
        if parent and parent["result"]:
            sources = list(
                dict.fromkeys(
                    item["url"]
                    for items in parent["result"]["evidence"].values()
                    for item in items
                    if item["url"]
                )
            )[:8]
        return {
            "run_id": run["id"],
            "request": request,
            "preference": self.store.preference(request["topic"]),
            "related_sources": sources,
        }

    async def execute(self, run_id):
        run = self.store.run(run_id)
        self.store.start(run_id)
        config = {"configurable": {"thread_id": run_id}, "recursion_limit": 32}
        try:
            state = await self.graph.aget_state(config)
            if state.interrupts:
                if not run["answer"]:
                    self.store.waiting(run_id, state.interrupts[0].value["question"])
                    return
                value = Command(resume=run["answer"])
            elif state.values:
                value = None
            else:
                value = self.initial_state(run)
            if state.next or not state.values:
                await self.graph.ainvoke(value, config)
                state = await self.graph.aget_state(config)
            if state.interrupts:
                self.store.waiting(run_id, state.interrupts[0].value["question"])
                return
            result = state.values["report"]
            status = (
                "partial"
                if any(item["gap"] for item in result["assessments"].values())
                else "completed"
            )
            self.store.finish(run_id, status, result)
        except Exception:
            log.exception("Research run failed (%s)", run_id)
            self.store.finish(run_id, "failed")

    async def dispatch(self):
        try:
            while True:
                self.wake.clear()
                for key in list(self.jobs):
                    if self.jobs[key].done():
                        self.jobs.pop(key).result()
                for run_id in self.store.pending():
                    if len(self.jobs) >= self.settings.run_slots:
                        break
                    if run_id not in self.jobs:
                        self.jobs[run_id] = asyncio.create_task(self.execute(run_id))
                        self.jobs[run_id].add_done_callback(lambda _: self.wake.set())
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=1)
                except TimeoutError:
                    pass
        finally:
            for job in self.jobs.values():
                job.cancel()
            await asyncio.gather(*self.jobs.values(), return_exceptions=True)


@asynccontextmanager
async def runtime(settings: Settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    # An independent SQLite writer lock protects the single-worker deployment contract.
    with closing(sqlite3.connect(settings.data_dir / "owner.sqlite", timeout=0)) as owner:
        try:
            owner.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("The research data directory is already in use") from exc
        store = Store(settings.data_dir)
        async with (
            AsyncSqliteSaver.from_conn_string(
                str(settings.data_dir / "checkpoints.sqlite")
            ) as checkpoint,
            httpx.AsyncClient(timeout=settings.call_timeout, trust_env=False) as client,
            web_session(settings) as session,
        ):
            await checkpoint.setup()
            model = DemoModel() if settings.mode == "demo" else LiveModel(client, settings)
            harness = Harness(settings, store, model, asyncio.Semaphore(settings.concurrency))
            service = Runtime(settings, store, build_graph(harness, Web(session), checkpoint))
            dispatcher = asyncio.create_task(service.dispatch())
            service.dispatcher = dispatcher
            try:
                yield service
            finally:
                dispatcher.cancel()
                await asyncio.gather(dispatcher, return_exceptions=True)
