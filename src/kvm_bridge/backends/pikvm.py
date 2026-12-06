"""Universal kvmd HTTP/WSS backend for PiKVM, JetKVM, NanoKVM, and TinyPilot."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from PIL import Image

from kvm_bridge.backends.base import BackendCapabilities, KVMBackend
from kvm_bridge.errors import KVMError
from kvm_bridge.vision import hid_point


class PiKVMBackend(KVMBackend):
    """Standard kvmd-compatible backend supporting PiKVM, JetKVM, NanoKVM, and TinyPilot."""

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        variant: str = "pikvm",
        session_factory: Any = None,
    ) -> None:
        self.cfg = cfg
        self.variant = variant
        self.capabilities = BackendCapabilities(
            backend_kind=variant,
            supports_absolute_mouse=True,
            supports_ascii_hid=True,
            supports_unicode_clipboard=False,
            supports_cloud_relay=False,
            has_embedded_ocr=False,
        )
        raw_url = str(cfg.get("base_url") or (f"https://{cfg['host']}" if cfg.get("host") else "")).rstrip("/")
        parsed = urlsplit(raw_url)
        is_loopback = parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if not parsed.hostname or not (parsed.scheme == "https" or is_loopback):
            raise KVMError(f"{variant} base_url must use HTTPS (or loopback HTTP for local tunnels).")
        self.base_url = raw_url
        self._session_factory = session_factory
        self.http: aiohttp.ClientSession | None = None
        self._connected = False
        self.held_buttons: set[str] = set()
        self.held_keys: set[str] = set()

    def _auth_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        tok_env = self.cfg.get("auth_token_env")
        if tok_env and os.environ.get(tok_env):
            headers["Authorization"] = f"Bearer {os.environ[tok_env].strip()}"
        user_env = self.cfg.get("username_env")
        pass_env = self.cfg.get("password_env")
        if user_env and os.environ.get(user_env):
            headers["X-KVMD-User"] = os.environ[user_env].strip()
        if pass_env and os.environ.get(pass_env):
            headers["X-KVMD-Passwd"] = os.environ[pass_env]
        return headers

    def local_info(self) -> dict[str, Any]:
        return {
            "backend": self.variant,
            "device": self.cfg.get("device_name", f"{self.variant.upper()}-Device"),
            "transport": "direct",
            "base_url": self.base_url,
        }

    def is_connected(self) -> bool:
        return self._connected and self.http is not None

    async def _request(self, method: str, path: str, *, params: dict | None = None, data: Any = None) -> bytes:
        if self.http is None:
            raise KVMError("Not connected. Call kvm_connect first.")
        try:
            async with self.http.request(
                method, self.base_url + path, params=params, data=data, allow_redirects=False
            ) as resp:
                body = await resp.read()
                if resp.status in (401, 403):
                    raise KVMError(f"{self.variant} authentication rejected; verify env credentials.")
                if resp.status != 200:
                    raise KVMError(f"{self.variant} returned HTTP {resp.status} for {path}.")
                return body
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise KVMError(f"{self.variant} transport failed ({type(err).__name__}).") from None

    async def connect(self) -> dict[str, Any]:
        if self.is_connected():
            return self.local_info()
        ssl_opt: Any = bool(self.cfg.get("verify_tls", True))
        if self.cfg.get("certificate_sha256"):
            ssl_opt = aiohttp.Fingerprint(bytes.fromhex(self.cfg["certificate_sha256"]))
        if self._session_factory is not None:
            self.http = self._session_factory(headers=self._auth_headers())
        else:
            self.http = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=ssl_opt),
                headers=self._auth_headers(),
                timeout=aiohttp.ClientTimeout(total=30, connect=8),
                trust_env=False,
            )
        try:
            info_raw = await self._request("GET", "/api/info")
            info = json.loads(info_raw)
            if isinstance(info, dict) and info.get("ok") is False:
                raise KVMError(f"{self.variant} rejected /api/info handshake.")
            self._connected = True
            return self.local_info()
        except BaseException:
            await self.disconnect()
            raise

    async def hid_status(self) -> dict[str, Any]:
        raw = json.loads(await self._request("GET", "/api/hid"))
        res = raw.get("result", raw) if isinstance(raw, dict) else {}
        return {
            "online": bool(res.get("online", True)),
            "enabled": bool(res.get("enabled", True)),
            "connected": bool(res.get("connected", True)),
            "busy": bool(res.get("busy", False)),
            "keyboard": res.get("keyboard", {"online": True, "leds": {"caps": False}}),
            "mouse": res.get("mouse", {"online": True, "absolute": True}),
        }

    async def capture_frame(self) -> dict[str, Any]:
        raw = await self._request("GET", "/api/streamer/snapshot")
        try:
            img = Image.open(io.BytesIO(raw))
            img.load()
        except Exception:
            raise KVMError(f"{self.variant} snapshot is not a valid image.") from None
        return {"raw": raw, "size": img.size}

    async def send_mouse_move(self, x: int, y: int, size: tuple[int, int]) -> None:
        hx, hy = hid_point(x, y, size)
        await self._request("POST", "/api/hid/events/send_mouse_move", params={"to_x": hx, "to_y": hy})
        await asyncio.sleep(0.04)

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
        await self._request("POST", "/api/hid/print", params={"keymap": "en-us"}, data=text.encode("utf-8"))

    async def disconnect(self) -> list[str]:
        failures: list[str] = []
        if self.http is not None and self._connected:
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
        if self.http is not None:
            with contextlib.suppress(Exception):
                await self.http.close()
        self.http = None
        self._connected = False
        self.held_keys.clear()
        self.held_buttons.clear()
        return failures
