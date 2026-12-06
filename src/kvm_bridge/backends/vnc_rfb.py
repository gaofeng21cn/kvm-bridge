"""Standard RFB 3.8 (VNC) backend for QEMU, Proxmox, VMware, and virtual desktops."""

from __future__ import annotations

import asyncio
import contextlib
import io
import struct
from typing import Any

from PIL import Image

from kvm_bridge.backends.base import BackendCapabilities, KVMBackend
from kvm_bridge.errors import KVMError

_KEYSYM_MAP: dict[str, int] = {
    "Enter": 0xFF0D,
    "Tab": 0xFF09,
    "Escape": 0xFF1B,
    "Backspace": 0xFF08,
    "Delete": 0xFFFF,
    "Insert": 0xFF63,
    "Home": 0xFF50,
    "End": 0xFF57,
    "PageUp": 0xFF55,
    "PageDown": 0xFF56,
    "ArrowLeft": 0xFF51,
    "ArrowUp": 0xFF52,
    "ArrowRight": 0xFF53,
    "ArrowDown": 0xFF54,
    "ShiftLeft": 0xFFE1,
    "ShiftRight": 0xFFE2,
    "ControlLeft": 0xFFE3,
    "ControlRight": 0xFFE4,
    "AltLeft": 0xFFE9,
    "AltRight": 0xFFEA,
    "MetaLeft": 0xFFEB,
    "MetaRight": 0xFFEC,
    "CapsLock": 0xFFE5,
    "Space": 0x0020,
    **{f"F{i}": 0xFFBE + (i - 1) for i in range(1, 13)},
    **{f"Key{c}": ord(c.lower()) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
    **{f"Digit{i}": ord(str(i)) for i in range(10)},
}


class VNCRfbBackend(KVMBackend):
    """Pure-Python RFB 3.8 client supporting virtual machines and injected test transports."""

    capabilities = BackendCapabilities(
        backend_kind="vnc",
        supports_absolute_mouse=True,
        supports_ascii_hid=True,
        supports_unicode_clipboard=True,
        supports_cloud_relay=False,
        has_embedded_ocr=False,
    )

    def __init__(self, cfg: dict[str, Any], *, stream_opener: Any = None) -> None:
        self.cfg = cfg
        self.host = str(cfg.get("host") or "127.0.0.1")
        self.port = int(cfg.get("port") or 5900)
        self._stream_opener = stream_opener
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self.size: tuple[int, int] = (1280, 720)
        self._button_mask: int = 0
        self._pointer: tuple[int, int] = (0, 0)
        self.held_keys: set[str] = set()

    def local_info(self) -> dict[str, Any]:
        return {
            "backend": "vnc",
            "device": self.cfg.get("device_name", f"VNC-{self.host}:{self.port}"),
            "transport": "rfb_3_8",
            "host": self.host,
            "port": self.port,
        }

    def is_connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> dict[str, Any]:
        if self.is_connected():
            return self.local_info()
        try:
            if self._stream_opener is not None:
                self._reader, self._writer = await self._stream_opener(self.host, self.port)
            else:
                self._reader, self._writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port), timeout=10
                )
            version = await self._reader.readexactly(12)
            if not version.startswith(b"RFB "):
                raise KVMError("Target did not present a valid VNC RFB banner.")
            self._writer.write(b"RFB 003.008\n")
            await self._writer.drain()

            num_sec = (await self._reader.readexactly(1))[0]
            if num_sec == 0:
                raise KVMError("VNC server rejected connection.")
            sec_types = await self._reader.readexactly(num_sec)
            if 1 not in sec_types:
                raise KVMError("VNC server requires authentication type not enabled in non-secret profile.")
            self._writer.write(b"\x01")  # SecurityType None (for local/SSH-tunneled VM consoles)
            await self._writer.drain()
            sec_res = struct.unpack("!I", await self._reader.readexactly(4))[0]
            if sec_res != 0:
                raise KVMError("VNC security handshake failed.")

            # ClientInit shared=1
            self._writer.write(b"\x01")
            await self._writer.drain()
            server_init = await self._reader.readexactly(24)
            w, h = struct.unpack("!HH", server_init[:4])
            name_len = struct.unpack("!I", server_init[20:24])[0]
            if name_len:
                await self._reader.readexactly(name_len)
            self.size = (int(w), int(h))

            # SetPixelFormat: 32bpp, depth 24, little-endian=0, true-color=1, RGB max 255 shifts 16,8,0
            pix_fmt = struct.pack("!BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            self._writer.write(b"\x00\x00\x00\x00" + pix_fmt)
            # SetEncodings: Raw (0)
            self._writer.write(struct.pack("!BxHi", 2, 1, 0))
            await self._writer.drain()
            return self.local_info()
        except BaseException as err:
            await self.disconnect()
            if isinstance(err, KVMError):
                raise
            raise KVMError(f"VNC connection failed: {err}") from None

    async def hid_status(self) -> dict[str, Any]:
        ok = self.is_connected()
        return {
            "online": ok,
            "enabled": ok,
            "connected": ok,
            "busy": False,
            "keyboard": {"online": ok, "leds": {"caps": False}},
            "mouse": {"online": ok, "absolute": True},
        }

    async def capture_frame(self) -> dict[str, Any]:
        if not self.is_connected() or self._reader is None or self._writer is None:
            raise KVMError("VNC session is closed.")
        w, h = self.size
        # FramebufferUpdateRequest (non-incremental=0)
        self._writer.write(struct.pack("!BBHHHH", 3, 0, 0, 0, w, h))
        await self._writer.drain()
        while True:
            msg_type = (await self._reader.readexactly(1))[0]
            if msg_type == 0:  # FramebufferUpdate
                _, num_rects = struct.unpack("!BH", await self._reader.readexactly(3))
                canvas = Image.new("RGB", (w, h), (0, 0, 0))
                for _ in range(num_rects):
                    rx, ry, rw, rh, enc = struct.unpack("!HHHHi", await self._reader.readexactly(12))
                    if enc != 0:
                        raise KVMError(f"Unexpected VNC encoding {enc}")
                    raw_pixels = await self._reader.readexactly(rw * rh * 4)
                    tile = Image.frombytes("RGBX", (rw, rh), raw_pixels).convert("RGB")
                    canvas.paste(tile, (rx, ry))
                out = io.BytesIO()
                canvas.save(out, format="JPEG", quality=85)
                return {"raw": out.getvalue(), "size": self.size}
            elif msg_type == 2:  # Bell
                continue
            elif msg_type == 3:  # ServerCutText
                _, length = struct.unpack("!3sI", await self._reader.readexactly(7))
                if length:
                    await self._reader.readexactly(length)
            else:
                raise KVMError(f"Unsupported VNC server message {msg_type}")

    async def _send_pointer(self) -> None:
        if not self.is_connected() or self._writer is None:
            raise KVMError("VNC session is closed.")
        px, py = self._pointer
        self._writer.write(struct.pack("!BBHH", 5, self._button_mask, px, py))
        await self._writer.drain()

    async def send_mouse_move(self, x: int, y: int, size: tuple[int, int]) -> None:
        self._pointer = (x, y)
        await self._send_pointer()

    async def send_mouse_button(self, button: str, pressed: bool) -> None:
        bit = {"left": 1, "middle": 2, "right": 4}.get(button, 1)
        if pressed:
            self._button_mask |= bit
        else:
            self._button_mask &= ~bit
        await self._send_pointer()

    async def send_mouse_wheel(self, dy: int) -> None:
        bit = 8 if dy > 0 else 16
        for _ in range(min(abs(dy), 10)):
            self._button_mask |= bit
            await self._send_pointer()
            self._button_mask &= ~bit
            await self._send_pointer()

    async def send_key(self, key_code: str, pressed: bool) -> None:
        if not self.is_connected() or self._writer is None:
            raise KVMError("VNC session is closed.")
        sym = _KEYSYM_MAP.get(key_code)
        if sym is None:
            raise KVMError(f"Unmapped VNC keysym: {key_code}")
        if pressed:
            self.held_keys.add(key_code)
        else:
            self.held_keys.discard(key_code)
        self._writer.write(struct.pack("!BBxxI", 4, 1 if pressed else 0, sym))
        await self._writer.drain()

    async def send_shortcut(self, key_codes: list[str]) -> None:
        try:
            for k in key_codes:
                await self.send_key(k, True)
        finally:
            for k in reversed(key_codes):
                with contextlib.suppress(Exception):
                    await self.send_key(k, False)

    async def send_text_ascii(self, text: str) -> None:
        if not self.is_connected() or self._writer is None:
            raise KVMError("VNC session is closed.")
        for ch in text:
            sym = 0xFF0D if ch == "\n" else 0xFF09 if ch == "\t" else ord(ch)
            self._writer.write(struct.pack("!BBxxI", 4, 1, sym))
            self._writer.write(struct.pack("!BBxxI", 4, 0, sym))
        await self._writer.drain()

    async def set_clipboard(self, text: str) -> bool:
        if not self.is_connected() or self._writer is None:
            return False
        raw = text.encode("latin-1", errors="ignore")
        self._writer.write(struct.pack("!BxxxI", 6, len(raw)) + raw)
        await self._writer.drain()
        return True

    async def disconnect(self) -> list[str]:
        failures: list[str] = []
        if self._writer is not None and not self._writer.is_closing():
            for k in list(self.held_keys):
                try:
                    await self.send_key(k, False)
                except Exception:
                    failures.append(k)
            if self._button_mask:
                self._button_mask = 0
                with contextlib.suppress(Exception):
                    await self._send_pointer()
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
        self._reader = self._writer = None
        self.held_keys.clear()
        return failures
