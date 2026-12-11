"""Shared loopback gateway coordinating native console, browser preview, and Agent MCP."""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

import aiohttp
from aiohttp import web

from kvm_bridge.controller import KVMController
from kvm_bridge.errors import KVMError
from kvm_bridge.preview import PreviewServer
from kvm_bridge.profile import require_profile, resolve_profile


class Gateway(PreviewServer):
    def __init__(self, controller: KVMController) -> None:
        super().__init__(controller)
        self.agent_owner: str | None = None
        self.agent_epoch: int | None = None
        self.agent_deadline: float = 0.0
        self.agent_lock = asyncio.Lock()
        self.stopped = asyncio.Event()

    def control_status(self) -> dict[str, Any]:
        state = self.client.local_status()
        mode = state["control_mode"]
        lease_active = (
            mode == "agent"
            and self.agent_owner is not None
            and self.agent_epoch == self.client.agent_epoch
            and time.monotonic() < self.agent_deadline
        )
        owner = (
            "manual" if mode == "manual"
            else "paused" if mode == "paused"
            else "external_handoff" if mode == "handoff"
            else "agent" if lease_active
            else "none"
        )
        frames = [f for f in (self.frame, self.client.frame) if f]
        frame_age_ms = (
            max(0, round((time.monotonic() - max(f["time"] for f in frames)) * 1000))
            if state["connected"] and frames
            else None
        )
        return {
            **state,
            "status_schema": "kvm-bridge.gateway-status.v1",
            "authority": "kvm-bridge.gateway",
            "device_id": self.client.cfg.get("device_id"),
            "control_owner": owner,
            "agent_lease_active": lease_active,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "freshness": {"scope": "gateway_local_state", "max_age_ms": 5000},
            "frame_age_ms": frame_age_ms,
        }

    async def status(self, request: web.Request) -> web.Response:
        return web.json_response(self.control_status())

    def _lease(self) -> tuple[str | None, str]:
        if self.agent_owner is None:
            return None, "none"
        if self.client.local_status()["control_mode"] != "agent":
            self.agent_owner = None
            return None, "human"
        if self.agent_epoch != self.client.agent_epoch:
            self.agent_owner = None
            return None, "epoch"
        if time.monotonic() >= self.agent_deadline:
            return self.agent_owner, "expired"
        return self.agent_owner, "active"

    def _active_agent(self) -> str | None:
        owner, reason = self._lease()
        return owner if reason == "active" else None

    def _renewable_agent(self) -> str | None:
        owner, reason = self._lease()
        return owner if reason in ("active", "expired") else None

    def _renew_agent(self, owner: Any) -> None:
        if self.client.local_status()["control_mode"] != "agent":
            raise KVMError("Human paused or took over control. Do not resume Agent input.")
        if not isinstance(owner, str) or len(owner) != 32:
            raise web.HTTPBadRequest()
        renewable = self._renewable_agent()
        if renewable is not None and renewable != owner:
            raise KVMError("Another Agent task owns KVM input.")
        if renewable is None:
            raise KVMError("Agent input lease is missing or expired; acquire or connect first.")
        self.agent_owner = owner
        self.agent_epoch = self.client.agent_epoch
        self.agent_deadline = time.monotonic() + 60

    def add_routes(self, app: web.Application) -> None:
        app.router.add_post("/api/rpc", self.rpc)
        app.router.add_post("/api/native/{command:connect|manual|heartbeat|release|input}", self.native)
        app.router.add_post("/api/shutdown", self.shutdown)

    async def rpc(self, request: web.Request) -> web.Response:
        body = await request.json()
        method = body.get("method")
        allowed = {
            "status", "connect", "observe", "wait", "action", "disconnect",
            "locate", "shot", "click_text", "agent_acquire", "agent_release",
            "recorder_events", "recorder_toggle", "recorder_clear",
        }
        if method == "preview_info":
            return web.json_response(self.info())
        if method not in allowed:
            raise web.HTTPBadRequest()
        try:
            if method in {"agent_acquire", "agent_release", "connect", "action", "click_text", "disconnect"}:
                async with self.agent_lock:
                    result = await self._rpc_method(method, body)
            else:
                result = await self._rpc_method(method, body)
            if isinstance(result, tuple):
                meta, image = result
                return web.json_response({
                    "observation": meta,
                    "image": base64.b64encode(image).decode("ascii") if image else None,
                })
            return web.json_response(result)
        except KVMError as error:
            return web.json_response({"error": str(error)}, status=409)
        except (TypeError, ValueError, KeyError):
            return web.json_response({"error": "Invalid request arguments."}, status=400)

    async def _rpc_method(self, method: str, body: dict[str, Any]) -> Any:
        owner = body.get("owner")
        kwargs = dict(body.get("kwargs") or {})
        args = list(body.get("args") or [])
        if method == "recorder_events":
            since = int(kwargs.get("since_seq", 0))
            return {
                **self.client.recorder.status(),
                "events": self.client.recorder.list_events(since_seq=since),
            }
        if method == "recorder_toggle":
            return self.client.recorder.set_enabled(bool(kwargs.get("enabled", True)))
        if method == "recorder_clear":
            return self.client.recorder.clear()
        if method == "agent_acquire":
            if self.client.local_status()["control_mode"] != "agent":
                raise KVMError("Human paused or took over control. Do not resume Agent input.")
            active = self._active_agent()
            if active is not None and active != owner:
                raise KVMError("Another Agent task owns KVM input.")
            if not isinstance(owner, str) or len(owner) != 32:
                raise web.HTTPBadRequest()
            self.agent_owner = owner
            self.agent_epoch = self.client.agent_epoch
            self.agent_deadline = time.monotonic() + 60
            return {"acquired": True, "lease_seconds": 60}
        if method == "agent_release":
            renewable = self._renewable_agent()
            if renewable is None:
                return {"released": False}
            if owner != renewable:
                raise KVMError("Agent task does not own KVM input.")
            self.agent_owner = None
            return {"released": True}
        if method in {"connect", "action", "click_text"}:
            self._renew_agent(owner)
        if method in {"observe", "wait", "locate", "shot"}:
            self.client._require_agent()
            active = self._active_agent()
            if active is not None and active != owner:
                raise KVMError("Another Agent task owns KVM input.")
        if method == "disconnect" and self._active_agent() not in (None, owner):
            raise KVMError("Another Agent task owns KVM input.")
        if method == "disconnect" and self.client.local_status()["control_mode"] == "manual":
            raise KVMError("Manual user owns control; disconnect from the native console.")

        result = await getattr(self.client, method)(*args, **kwargs)
        if method == "status":
            result = {**result, **self.control_status()}
        elif method == "disconnect":
            self.agent_owner = None
        elif method in {"action", "click_text"}:
            self.agent_deadline = time.monotonic() + 60
        return result

    async def native(self, request: web.Request) -> web.Response:
        command = request.match_info["command"]
        body = await request.json()
        try:
            if command == "connect":
                result = await self.client.human_connect()
            elif command == "manual":
                result = await self.client.human_control("manual")
            elif command == "heartbeat":
                result = await self.client.manual_heartbeat(body.get("session"))
            elif command == "release":
                result = await self.client.manual_release(body.get("session"))
            else:
                result = await self.client.manual_input(
                    body.get("session"), body.get("sequence"), body.get("event", {})
                )
            return web.json_response(result)
        except KVMError as error:
            return web.json_response({"error": str(error)}, status=409)
        except (TypeError, ValueError, KeyError):
            return web.json_response({"error": "Invalid native input."}, status=400)

    async def shutdown(self, request: web.Request) -> web.Response:
        if self.client.local_status()["connected"]:
            return web.json_response({"error": "Disconnect before replacing the service."}, status=409)
        self.stopped.set()
        return web.json_response({"stopping": True})


def descriptor_path(profile: Path) -> Path:
    return Path(profile).with_suffix(".service.json")


def read_descriptor(profile: Path) -> dict[str, Any]:
    d = json.loads(descriptor_path(profile).read_text(encoding="utf-8"))
    u = urlsplit(d["origin"])
    if u.scheme != "http" or u.hostname != "127.0.0.1" or not u.port or u.path or u.username or u.password:
        raise KVMError("Invalid local service address.")
    return d


def runtime_revision(profile: Path) -> str:
    receipt = Path(profile).parent / "installation.json"
    if receipt.exists():
        return str(json.loads(receipt.read_text(encoding="utf-8")).get("runtime_revision", "source"))
    return os.environ.get("KVM_BRIDGE_RUNTIME_REV") or os.environ.get("GLKVM_RUNTIME_REV", "source")


async def healthy(profile: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    try:
        d = read_descriptor(profile)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.2), trust_env=False) as http:
            async with http.get(d["origin"] + "/api/status", headers={"Authorization": "Bearer " + d["token"]}) as r:
                if r.status == 200:
                    return d, await r.json()
    except (OSError, ValueError, KeyError, aiohttp.ClientError, TimeoutError):
        pass
    return None


async def ensure_service(profile: str | Path | None = None) -> dict[str, Any]:
    resolved = require_profile(resolve_profile(profile))
    current = await healthy(resolved)
    if current:
        if current[0].get("revision") != runtime_revision(resolved):
            raise KVMError("Local service version changed; disconnect and restart service.")
        return current[0]
    src_root = str(Path(__file__).resolve().parents[1])
    env = {
        **os.environ,
        "KVM_BRIDGE_RUNTIME_REV": runtime_revision(resolved),
        "PYTHONPATH": os.pathsep.join(filter(None, [src_root, os.environ.get("PYTHONPATH", "")])),
    }
    subprocess.Popen(
        [sys.executable, "-m", "kvm_bridge.gateway", "--profile", str(resolved)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        env=env,
    )
    for _ in range(60):
        await asyncio.sleep(0.1)
        current = await healthy(resolved)
        if current:
            return current[0]
    raise KVMError("Local KVM Bridge service could not start.")


class RemoteClient:
    """Shared local client for MCP and companion agents; never opens a second device session."""

    def __init__(self, profile: str | Path | None = None) -> None:
        self.profile = resolve_profile(profile)
        self.owner = uuid.uuid4().hex
        self.leased = False

    async def invoke(self, method: str, *args: Any, **kwargs: Any) -> Any:
        d = await ensure_service(self.profile)
        headers = {"Authorization": "Bearer " + d["token"], "Origin": d["origin"]}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=65), trust_env=False) as http:
                async with http.post(
                    d["origin"] + "/api/rpc",
                    headers=headers,
                    json={"method": method, "args": args, "kwargs": kwargs, "owner": self.owner},
                ) as r:
                    result = await r.json()
                    if r.status != 200:
                        if method in ("connect", "action", "click_text"):
                            self.leased = False
                        raise KVMError(result.get("error", "Local service request failed; observe before retrying."))
                    if "observation" in result:
                        img = base64.b64decode(result["image"]) if result.get("image") else None
                        return result["observation"], img
                    return result
        except (aiohttp.ClientError, TimeoutError):
            raise KVMError("Local service connection failed; no input retry was attempted.") from None

    async def acquire(self) -> dict[str, Any]:
        res = await self.invoke("agent_acquire")
        self.leased = True
        return res

    async def release(self) -> dict[str, Any]:
        if not self.leased:
            return {"released": False}
        try:
            return await self.invoke("agent_release")
        finally:
            self.leased = False

    async def status(self) -> dict[str, Any]:
        return await self.invoke("status")

    async def connect(self) -> dict[str, Any]:
        if not self.leased:
            await self.acquire()
        return await self.invoke("connect")

    async def disconnect(self) -> dict[str, Any]:
        res = await self.invoke("disconnect")
        self.leased = False
        return res

    async def observe(self, *args: Any, **kw: Any) -> Any:
        return await self.invoke("observe", *args, **kw)

    async def wait(self, *args: Any, **kw: Any) -> Any:
        return await self.invoke("wait", *args, **kw)

    async def shot(self, *args: Any, **kw: Any) -> Any:
        return await self.invoke("shot", *args, **kw)

    async def locate(self, *args: Any, **kw: Any) -> Any:
        return await self.invoke("locate", *args, **kw)

    async def click_text(self, *args: Any, **kw: Any) -> Any:
        if not self.leased:
            await self.acquire()
        return await self.invoke("click_text", *args, **kw)

    async def action(self, *args: Any, **kw: Any) -> Any:
        if not self.leased:
            await self.acquire()
        return await self.invoke("action", *args, **kw)

    async def preview_info(self) -> dict[str, Any]:
        return await self.invoke("preview_info")

    async def recorder_events(self, since_seq: int = 0) -> dict[str, Any]:
        return await self.invoke("recorder_events", since_seq=since_seq)


async def serve(profile: str | Path | None = None) -> None:
    resolved = require_profile(resolve_profile(profile))
    lease = resolved.with_suffix(".service.lock").open("a")
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    controller = KVMController(resolved)
    service = Gateway(controller)
    await service.start()
    d = {
        "origin": service.origin,
        "token": service.token,
        "pid": os.getpid(),
        "revision": runtime_revision(resolved),
    }
    dest = descriptor_path(resolved)
    tmp = dest.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(d, stream)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    tmp.replace(dest)

    async def watchdog() -> None:
        while True:
            await asyncio.sleep(0.5)
            try:
                await controller.expire_manual()
            except KVMError:
                await controller.disconnect()

    watch = asyncio.create_task(watchdog())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, service.stopped.set)
    try:
        await service.stopped.wait()
    finally:
        watch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch
        await controller.disconnect()
        await service.close()
        with contextlib.suppress(FileNotFoundError):
            dest.unlink()
        lease.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile")
    parser.add_argument("--ensure", action="store_true")
    args = parser.parse_args(argv)
    target = resolve_profile(args.profile)
    asyncio.run(ensure_service(target) if args.ensure else serve(target))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
