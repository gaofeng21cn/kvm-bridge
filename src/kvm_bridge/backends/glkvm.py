"""GL.iNet GLKVM (GL-RM10 / Comet) direct & cloud backend plugin."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from pathlib import Path
import time
from typing import Any

import aiohttp
from PIL import Image

from kvm_bridge.backends.base import BackendCapabilities, KVMBackend
from kvm_bridge.backends.glkvm_cloud import app_account_token, discover_remote_url, open_remote_session
from kvm_bridge.errors import CloudAccessError, KVMError
from kvm_bridge.vision import hid_point


class GLKVMBackend(KVMBackend):
    """Pinned-certificate direct LAN or ephemeral cloud relay GLKVM backend."""

    capabilities = BackendCapabilities(
        backend_kind="glkvm",
        supports_absolute_mouse=True,
        supports_ascii_hid=True,
        supports_unicode_clipboard=False,
        supports_cloud_relay=True,
        has_embedded_ocr=False,
    )

    def __init__(self, cfg: dict[str, Any], *, profile_path: Path) -> None:
        self.cfg = cfg
        self.profile_path = profile_path
        self.transport = cfg.get("transport", "direct")
        if self.transport not in ("direct", "cloud"):
            raise KVMError("GLKVM transport must be 'direct' or 'cloud'.")
        self.base: str | None = "https://" + cfg["host"] if self.transport == "direct" else None
        self.pin = (
            aiohttp.Fingerprint(bytes.fromhex(cfg["certificate_sha256"]))
            if self.transport == "direct"
            else None
        )
        self.http: aiohttp.ClientSession | None = None
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.reader: asyncio.Task[None] | None = None
        self.pinger: asyncio.Task[None] | None = None
        self.events: dict[str, dict[str, Any]] = {}
        self.streamer_checked_at = 0.0
        self.held_buttons: set[str] = set()
        self.held_keys: set[str] = set()

    def local_info(self) -> dict[str, Any]:
        return {
            "backend": "glkvm",
            "device": self.cfg.get("device_name", "GLKVM-Device"),
            "transport": self.transport,
            "host": self.cfg.get("host") if self.transport == "direct" else None,
            "tls": (
                "SHA-256 device certificate pin"
                if self.transport == "direct"
                else "public CA plus enrolled device serial check"
            ),
        }

    def is_connected(self) -> bool:
        return self.ws is not None and not self.ws.closed

    async def _request(self, method: str, path: str, *, params: dict | None = None, data: Any = None) -> bytes:
        if self.http is None or self.base is None:
            raise KVMError("Not connected. Use kvm_connect after vendor App/browser handoff.")
        try:
            async with self.http.request(
                method, self.base + path, params=params, data=data, allow_redirects=False
            ) as resp:
                body = await resp.read()
                if resp.status in (401, 403):
                    raise KVMError("Device session expired. Refresh device login in vendor App, then hand off again.")
                if resp.status != 200:
                    raise KVMError(f"Device returned HTTP {resp.status} for {path}; no automatic action retry.")
                return body
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            errno = getattr(getattr(err, "os_error", None), "errno", None)
            raise KVMError(f"Device transport failed ({type(err).__name__}, errno={errno}); observe before retrying.") from None

    async def _json(self, path: str) -> dict[str, Any]:
        obj = json.loads(await self._request("GET", path))
        if not obj.get("ok"):
            raise KVMError("Device rejected status request.")
        return obj["result"]

    async def connect(self) -> dict[str, Any]:
        if self.is_connected():
            return self.local_info()
        if self.http is not None:
            raise KVMError("Session ended unexpectedly. Disconnect, observe the UI handoff, then connect explicitly.")
        try:
            cred_path = Path(self.cfg["credential_source"]).expanduser()
            store = json.loads(cred_path.read_text(encoding="utf-8"))
            matches = [x for x in store.get("deviceTokens", []) if x.get("deviceId") == self.cfg.get("device_id")]
            if len(matches) != 1 or not matches[0].get("token"):
                raise KVMError("No unique cached App session for the configured device.")
            token = matches[0]["token"]
            if any(c in token for c in "\r\n;"):
                raise KVMError("Invalid cached session format.")
            if self.transport == "cloud":
                try:
                    account_token = await asyncio.to_thread(app_account_token, cred_path)
                    url = await discover_remote_url(self.cfg["device_id"], account_token)
                    self.http, self.base = await open_remote_session(url, token)
                except CloudAccessError as err:
                    raise KVMError(str(err)) from None
            else:
                self.http = aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(ssl=self.pin),
                    headers={"Cookie": "auth_token=" + token, "User-Agent": "KVM-Bridge-MCP/0.1"},
                    timeout=aiohttp.ClientTimeout(total=45, connect=8),
                    trust_env=False,
                )
            await self._request("GET", "/api/auth/check")
            info = await self._json("/api/info")
            serial = info.get("system", {}).get("platform", {}).get("serial")
            if serial != self.cfg.get("device_serial"):
                raise KVMError("Hardware identity does not match the enrolled device.")
            assert self.base is not None
            self.ws = await self.http.ws_connect(
                self.base + "/api/ws?stream=true",
                heartbeat=15,
                max_msg_size=2 * 1024 * 1024,
                origin=self.base if self.transport == "cloud" else None,
            )
            self.reader = asyncio.create_task(self._read_events())
            self.pinger = asyncio.create_task(self._ping())
            for attempt in range(12):
                try:
                    await self.capture_frame()
                    return self.local_info()
                except KVMError as err:
                    if "HTTP 503" not in str(err) or attempt == 11:
                        raise
                    await asyncio.sleep(0.5)
            return self.local_info()
        except BaseException:
            await self.disconnect()
            raise

    async def _read_events(self) -> None:
        assert self.ws is not None
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                with contextlib.suppress(ValueError):
                    obj = json.loads(msg.data)
                    if obj.get("event_type") in ("hid", "streamer", "loop"):
                        self.events.setdefault(obj["event_type"], {}).update(obj.get("event", {}))

    async def _ping(self) -> None:
        while self.ws is not None and not self.ws.closed:
            await asyncio.sleep(10)
            if self.ws is None or self.ws.closed:
                return
            await self.ws.send_bytes(b"\x00")

    async def hid_status(self) -> dict[str, Any]:
        return await self._json("/api/hid")

    async def capture_frame(self) -> dict[str, Any]:
        if not self.is_connected():
            raise KVMError("Control session is closed; no offline frames are accepted.")
        if time.monotonic() - self.streamer_checked_at >= 10:
            state = await self._json("/api/streamer")
            active = state.get("streamer")
            if active and active.get("source", {}).get("online") is False:
                raise KVMError("HDMI source is offline.")
            self.streamer_checked_at = time.monotonic()
        raw = await self._request("GET", "/api/streamer/snapshot", params={"allow_offline": "false"})
        try:
            image = Image.open(io.BytesIO(raw))
            image.load()
        except Exception:
            raise KVMError("Device did not return a decodable live frame.") from None
        return {"raw": raw, "size": image.size}

    async def send_mouse_move(self, x: int, y: int, size: tuple[int, int]) -> None:
        hx, hy = hid_point(x, y, size)
        await self._request("POST", "/api/hid/events/send_mouse_move", params={"to_x": hx, "to_y": hy})
        await asyncio.sleep(0.06)

    async def send_mouse_button(self, button: str, pressed: bool) -> None:
        if pressed:
            self.held_buttons.add(button)
        await self._request("POST", "/api/hid/events/send_mouse_button", params={"button": button, "state": str(pressed).lower()})
        if not pressed:
            self.held_buttons.discard(button)

    async def send_mouse_wheel(self, dy: int) -> None:
        await self._request("POST", "/api/hid/events/send_mouse_wheel", params={"delta_x": 0, "delta_y": dy})

    async def send_key(self, key_code: str, pressed: bool) -> None:
        if pressed:
            self.held_keys.add(key_code)
        await self._request("POST", "/api/hid/events/send_key", params={"key": key_code, "state": str(pressed).lower()})
        if not pressed:
            self.held_keys.discard(key_code)

    async def send_shortcut(self, key_codes: list[str]) -> None:
        self.held_keys.update(key_codes)
        try:
            await self._request("POST", "/api/hid/events/send_shortcut", params={"keys": ",".join(key_codes)})
        finally:
            for k in list(self.held_keys):
                with contextlib.suppress(Exception):
                    await self.send_key(k, False)

    async def send_text_ascii(self, text: str) -> None:
        await self._request("POST", "/api/hid/print", params={"keymap": "en-us", "limit": 0, "slow": "true"}, data=text)

    async def disconnect(self) -> list[str]:
        failures: list[str] = []
        if self.http is not None and self.base is not None:
            for k in list(self.held_keys):
                try:
                    await self.send_key(k, False)
                except Exception:
                    failures.append(k)
            for b in list(self.held_buttons):
                try:
                    await self.send_mouse_button(b, False)
                except Exception:
                    failures.append(b)
        for task in (self.pinger, self.reader):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if self.ws:
            with contextlib.suppress(Exception):
                await self.ws.close()
        if self.http:
            with contextlib.suppress(Exception):
                await self.http.close()
        self.ws = self.http = self.reader = self.pinger = None
        self.streamer_checked_at = 0.0
        self.events.clear()
        self.held_buttons.clear()
        self.held_keys.clear()
        return failures
