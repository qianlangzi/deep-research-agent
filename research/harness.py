import asyncio
import json
from time import perf_counter, time
from typing import TypeVar

import httpx
from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
from mcp.shared.exceptions import McpError
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class Harness:
    def __init__(self, settings, store, model, limiter):
        self.settings = settings
        self.store = store
        self.model = model
        self.limiter = limiter

    async def model_call(self, run, key, role, schema: type[T], instruction, payload, deadline):
        limit = 800

        async def ask():
            value, usage = await self.model.ask(schema, instruction, payload, limit)
            return value, usage, None if value is not None else "invalid_model_output"

        return await self._call(
            run,
            key,
            role,
            schema.__name__,
            schema,
            [instruction, payload],
            deadline,
            limit,
            ask,
        )

    async def tool(self, run, key, role, name, schema, payload, deadline, invoke):
        async def call():
            value = await invoke()
            return value, (None, None), getattr(value, "error", None)

        return await self._call(run, key, role, name, schema, payload, deadline, 0, call)

    async def _call(self, run, key, role, name, schema, payload, deadline, tokens, invoke):
        previous = self.store.reserve(
            run,
            key,
            role,
            name,
            json.dumps(payload, sort_keys=True, ensure_ascii=False),
            tokens,
            self.settings.max_steps,
            self.settings.max_output_tokens,
        )
        if previous:
            if previous["status"] == "started":
                self.store.complete_call(run, key, None, "interrupted_call", None, (None, None))
                return None, "interrupted_call"
            value = previous.get("result")
            return schema.model_validate_json(value) if value else None, previous["error"]

        began = perf_counter()
        value, usage, error = None, (None, None), None
        remaining = deadline - time() if deadline is not None else float("inf")
        try:
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(min(remaining, self.settings.call_timeout)), self.limiter:
                if deadline is not None and deadline <= time():
                    raise TimeoutError
                value, usage, error = await invoke()
        except TimeoutError:
            error = (
                "deadline_exceeded" if remaining <= self.settings.call_timeout else "call_timeout"
            )
        except (
            httpx.HTTPError,
            McpError,
            BrokenResourceError,
            ClosedResourceError,
            EndOfStream,
            ValueError,
            TypeError,
            KeyError,
        ):
            error = "provider_error"
        self.store.complete_call(
            run,
            key,
            value.model_dump_json() if value is not None else None,
            error,
            round((perf_counter() - began) * 1000),
            usage,
        )
        return value, error
