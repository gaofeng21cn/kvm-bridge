"""Loopback-only preview server sharing the single KVMController session."""

from __future__ import annotations

import asyncio
from pathlib import Path
import secrets
import time
from typing import Any

from aiohttp import web

from kvm_bridge.controller import KVMController
from kvm_bridge.errors import KVMError

ASSETS_DIR = Path(__file__).resolve().parent / "assets"


class PreviewServer:
    def __init__(self, controller: KVMController) -> None:
        self.client = controller
        self.token = secrets.token_urlsafe(32)
        self.runner: web.AppRunner | None = None
        self.origin: str | None = None
        self.frame: dict[str, Any] | None = None
        self.frame_lock = asyncio.Lock()
        self.control_lock = asyncio.Lock()

    async def start(self) -> None:
        @web.middleware
        async def guard(request: web.Request, handler: Any) -> web.StreamResponse:
            assert self.origin is not None
            if request.host != self.origin.removeprefix("http://"):
                raise web.HTTPForbidden()
            if request.path.startswith("/api/"):
                auth = request.headers.get("Authorization", "")
                if not secrets.compare_digest(auth, "Bearer " + self.token):
                    raise web.HTTPUnauthorized()
                if request.method == "POST" and request.headers.get("Origin") != self.origin:
                    raise web.HTTPForbidden()
            try:
                response = await handler(request)
            except (KVMError, asyncio.TimeoutError) as err:
                response = web.json_response({"error": str(err) or "连接不可用或动作尚未完成。"}, status=409)
            response.headers.update({
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": (
                    "default-src 'self'; img-src 'self' blob:; script-src 'self'; "
                    "style-src 'self'; frame-ancestors 'none'; connect-src 'self'"
                ),
            })
            return response

        app = web.Application(middlewares=[guard], client_max_size=65536)
        app.router.add_get("/", self.page)
        app.router.add_get("/preview.js", self.asset)
        app.router.add_get("/preview.css", self.asset)
        app.router.add_get("/api/status", self.status)
        app.router.add_get("/api/frame", self.snapshot)
        app.router.add_post("/api/control/{command:pause|resume|handoff}", self.control)
        app.router.add_get("/api/recorder/events", self.recorder_events)
        app.router.add_post("/api/recorder/toggle", self.recorder_toggle)
        app.router.add_post("/api/recorder/clear", self.recorder_clear)
        self.add_routes(app)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = self.runner.addresses[0][1]
        self.origin = f"http://127.0.0.1:{port}"

    def add_routes(self, app: web.Application) -> None:
        pass

    def info(self) -> dict[str, Any]:
        return {
            "url": f"{self.origin}/#token={self.token}",
            "read_only_video": True,
            "refresh_interval_ms": 500,
            "controls": ["pause", "resume", "handoff", "record"],
        }

    async def page(self, request: web.Request) -> web.Response:
        return web.Response(text=(ASSETS_DIR / "preview.html").read_text(encoding="utf-8"), content_type="text/html")

    async def asset(self, request: web.Request) -> web.Response:
        name = request.path.lstrip("/")
        if name not in {"preview.js", "preview.css"}:
            raise web.HTTPNotFound()
        return web.Response(
            text=(ASSETS_DIR / name).read_text(encoding="utf-8"),
            content_type="text/javascript" if name.endswith(".js") else "text/css",
        )

    async def status(self, request: web.Request) -> web.Response:
        return web.json_response(self.client.local_status())

    async def snapshot(self, request: web.Request) -> web.Response:
        async with self.frame_lock:
            if not self.client.local_status()["connected"]:
                self.frame = None
                raise KVMError("Disconnected")
            if self.frame is None or time.monotonic() - self.frame["time"] >= 0.5:
                self.frame = await asyncio.wait_for(self.client.preview_frame(), timeout=8)
            if not self.client.local_status()["connected"]:
                self.frame = None
                raise KVMError("Disconnected")
            return web.Response(
                body=self.frame["raw"],
                content_type="image/jpeg",
                headers={"X-Frame-Age-Ms": str(round((time.monotonic() - self.frame["time"]) * 1000))},
            )

    async def control(self, request: web.Request) -> web.Response:
        async with self.control_lock:
            result = await self.client.human_control(request.match_info["command"])
            if not result["connected"]:
                self.frame = None
            return web.json_response(result)

    async def recorder_events(self, request: web.Request) -> web.Response:
        try:
            since = int(request.query.get("since_seq", "0"))
        except ValueError:
            raise web.HTTPBadRequest()
        return web.json_response({
            **self.client.recorder.status(),
            "events": self.client.recorder.list_events(since_seq=since),
        })

    async def recorder_toggle(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        enabled = bool(body.get("enabled", not self.client.recorder.enabled))
        return web.json_response(self.client.recorder.set_enabled(enabled))

    async def recorder_clear(self, request: web.Request) -> web.Response:
        return web.json_response(self.client.recorder.clear())

    async def close(self) -> None:
        if self.runner:
            await self.runner.cleanup()
        self.frame = None
