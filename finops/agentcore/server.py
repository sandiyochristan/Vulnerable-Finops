"""AgentCore HTTP protocol endpoints and loopback-only demo protection."""
from __future__ import annotations

import asyncio
import json
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

MAX_BODY = 16_384


def make_app(route: Callable, *, local_demo: bool = False, authenticated: bool = False) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard_demo(request: Request, call_next):
        if local_demo:
            peer = request.client.host if request.client else ""
            host = request.headers.get("host", "").split(":", 1)[0].lower()
            if peer != "127.0.0.1" or host not in {"127.0.0.1", "localhost"} or "origin" in request.headers:
                return JSONResponse({"ok": False, "error": "local_demo_only"}, status_code=403)
        return await call_next(request)

    @app.get("/ping")
    def ping():
        return {"status": "Healthy"}

    @app.post("/invocations")
    async def invoke(request: Request):
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return JSONResponse({"ok": False, "error": "expected_application_json"}, status_code=415)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_BODY:
                return JSONResponse({"ok": False, "error": "payload_too_large"}, status_code=413)
        try:
            payload = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
        if authenticated:
            authorization = request.headers.getlist("authorization")
            if len(authorization) != 1:
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            status, result = await asyncio.to_thread(route, payload, authorization[0])
        else:
            status, result = await asyncio.to_thread(route, payload)
        return JSONResponse(result, status_code=status)

    return app
