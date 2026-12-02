import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from research.config import Settings
from research.contracts import Clarification, Preference, ResearchRequest
from research.documents import MAX_UPLOAD, index
from research.runtime import Runtime, runtime
from research.store import TERMINAL

STATIC = Path(__file__).with_name("static")
bearer = HTTPBearer(auto_error=False)


async def authorize(
    request: Request, auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
):
    expected = request.app.state.settings.access_token
    if expected and (
        not auth
        or not compare_digest(auth.credentials.encode(), expected.get_secret_value().encode())
    ):
        raise HTTPException(
            401, "Valid access token required", headers={"WWW-Authenticate": "Bearer"}
        )


def service(request: Request) -> Runtime:
    return request.app.state.runtime


Service = Annotated[Runtime, Depends(service)]
router = APIRouter(prefix="/api/v1", dependencies=[Depends(authorize)])


def require_run(instance, run_id):
    row = instance.store.run(str(run_id))
    if not row:
        raise HTTPException(404, "Research run not found")
    return row


def submit(instance, payload, parent_id=None):
    try:
        result = instance.store.create(payload, parent_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OverflowError as exc:
        raise HTTPException(429, "Research queue is full") from exc
    instance.wake.set()
    return result


@router.get("/settings")
async def environment(instance: Service):
    return {"mode": instance.settings.mode}


@router.get("/runs")
async def list_runs(instance: Service):
    return instance.store.runs()


@router.post("/runs", status_code=202)
async def create_run(payload: ResearchRequest, instance: Service):
    return submit(instance, payload)


@router.get("/runs/{run_id}")
async def get_run(run_id: UUID, instance: Service):
    return require_run(instance, run_id)


@router.post("/runs/{run_id}/follow-ups", status_code=202)
async def follow_up(run_id: UUID, payload: ResearchRequest, instance: Service):
    parent = require_run(instance, run_id)
    if parent["status"] not in {"completed", "partial"}:
        raise HTTPException(409, "Parent research report is not available")
    if payload.topic != parent["input"]["topic"]:
        raise HTTPException(422, "Follow-up topic must match the parent topic")
    fields = {
        key: parent["input"][key]
        for key in ("constraints", "document_ids")
        if key not in payload.model_fields_set
    }
    return submit(instance, payload.model_copy(update=fields), str(run_id))


@router.post("/runs/{run_id}/clarification", status_code=202)
async def resume(run_id: UUID, payload: Clarification, instance: Service):
    require_run(instance, run_id)
    if not instance.store.answer(str(run_id), payload.answer):
        raise HTTPException(409, "Research run is not waiting for clarification")
    instance.wake.set()
    return instance.store.run(str(run_id))


@router.get("/runs/{run_id}/calls")
async def calls(run_id: UUID, instance: Service):
    require_run(instance, run_id)
    return instance.store.calls(str(run_id))


@router.get("/runs/{run_id}/report")
async def report(run_id: UUID, instance: Service):
    row = require_run(instance, run_id)
    if not row["result"]:
        raise HTTPException(409, "Report is not available")
    return Response(
        row["result"]["markdown"],
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="research-{run_id}.md"'},
    )


@router.get("/runs/{run_id}/events")
async def events(
    run_id: UUID,
    instance: Service,
    request: Request,
    last_id: Annotated[int | None, Header(alias="Last-Event-ID", ge=0, lt=2**63)] = None,
    after: Annotated[int, Query(ge=0, lt=2**63)] = 0,
):
    row = require_run(instance, run_id)

    async def stream():
        cursor = last_id if last_id is not None else after
        idle = 0
        while not await request.is_disconnected():
            status, batch = instance.store.event_batch(row["id"], cursor)
            for event in batch:
                cursor = event["id"]
                body = json.dumps(event, ensure_ascii=False)
                yield f"id: {cursor}\nevent: {event['kind']}\ndata: {body}\n\n"
            if batch:
                idle = 0
                continue
            if status in TERMINAL or status == "waiting":
                return
            if idle % 40 == 0:
                yield ": heartbeat\n\n"
            idle += 1
            await asyncio.sleep(0.25)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/documents")
async def list_documents(instance: Service):
    return instance.store.documents()


@router.post("/documents", status_code=201)
async def create_document(
    request: Request,
    instance: Service,
    filename: Annotated[str, Query(min_length=1, max_length=160)],
):
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > MAX_UPLOAD:
            raise HTTPException(413, "Document exceeds 3 MiB")
        raw.extend(part)
    try:
        async with request.app.state.uploads:
            return await asyncio.to_thread(index, instance.store, filename, bytes(raw))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OverflowError as exc:
        raise HTTPException(429, "Document capacity reached") from exc


@router.put("/preferences")
async def save_preference(payload: Preference, instance: Service):
    instance.store.save_preference(payload.topic, payload.note)
    return payload


def create_app(settings: Settings | None = None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.settings = settings or Settings()
        app.state.uploads = asyncio.Semaphore(2)
        async with runtime(app.state.settings) as instance:
            app.state.runtime = instance
            yield

    app = FastAPI(title="Deep Research", version="0.1.0", lifespan=lifespan)
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def security_headers(request, call_next):
        declared = request.headers.get("content-length", "")
        if declared.isdecimal() and (len(declared) > 10 or int(declared) > MAX_UPLOAD):
            return Response("Request too large", status_code=413)
        receive = request.receive
        if (
            request.method in {"POST", "PUT"}
            and request.url.path.rstrip("/") != "/api/v1/documents"
        ):
            size = 0

            async def limited_receive():
                nonlocal size
                message = await receive()
                size += len(message.get("body", b""))
                if size > 24_000:
                    raise HTTPException(413, "JSON request too large")
                return message

            request._receive = limited_receive
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
        if not request.url.path.startswith("/docs") and request.url.path != "/redoc":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
            )
        return response

    @app.get("/health/live", include_in_schema=False)
    async def live():
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    async def ready(request: Request):
        if request.app.state.runtime.dispatcher.done():
            raise HTTPException(503, "Research worker is unavailable")
        return {"status": "ready"}

    @app.get("/", include_in_schema=False)
    async def home():
        return FileResponse(STATIC / "index.html")

    return app


app = create_app()
