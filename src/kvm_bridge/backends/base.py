"""Abstract hardware/VM backend contract and registry for KVM Bridge."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class BackendCapabilities:
    backend_kind: str
    supports_absolute_mouse: bool = True
    supports_ascii_hid: bool = True
    supports_unicode_clipboard: bool = False
    supports_cloud_relay: bool = False
    has_embedded_ocr: bool = False


class KVMBackend(ABC):
    """Unified hardware-agnostic interface implemented by GLKVM, PiKVM/JetKVM, VNC, and Mock."""

    capabilities: BackendCapabilities

    @abstractmethod
    def local_info(self) -> dict[str, Any]:
        """Return static non-secret device metadata without polling the remote host."""

    @abstractmethod
    def is_connected(self) -> bool:
        """Return True when an active session to the remote target is open."""

    @abstractmethod
    async def connect(self) -> dict[str, Any]:
        """Establish device/VM session and verify identity."""

    @abstractmethod
    async def disconnect(self) -> list[str]:
        """Close session cleanly; return any input keys/buttons whose release failed."""

    @abstractmethod
    async def hid_status(self) -> dict[str, Any]:
        """Return {'online': bool, 'enabled': bool, 'connected': bool, 'busy': bool, 'keyboard': {...}, 'mouse': {...}}."""

    @abstractmethod
    async def capture_frame(self) -> dict[str, Any]:
        """Return {'raw': jpeg_bytes, 'size': (w, h), 'ocr_words': optional list[dict]}."""

    @abstractmethod
    async def send_mouse_move(self, x: int, y: int, size: tuple[int, int]) -> None: ...

    @abstractmethod
    async def send_mouse_button(self, button: str, pressed: bool) -> None: ...

    @abstractmethod
    async def send_mouse_wheel(self, dy: int) -> None: ...

    @abstractmethod
    async def send_key(self, key_code: str, pressed: bool) -> None: ...

    @abstractmethod
    async def send_shortcut(self, key_codes: list[str]) -> None: ...

    @abstractmethod
    async def send_text_ascii(self, text: str) -> None: ...

    async def set_clipboard(self, text: str) -> bool:
        return False


def create_backend(cfg: dict[str, Any], profile_path: Path) -> KVMBackend:
    """Instantiate the configured KVM or VM backend plugin."""
    backend_name = str(cfg.get("backend") or ("glkvm" if "device_serial" in cfg else "mock")).lower()
    if backend_name == "mock":
        from kvm_bridge.backends.mock import MockDesktopBackend
        return MockDesktopBackend(cfg)
    if backend_name == "glkvm":
        from kvm_bridge.backends.glkvm import GLKVMBackend
        return GLKVMBackend(cfg, profile_path=profile_path)
    if backend_name in {"pikvm", "jetkvm", "nanokvm", "tinypilot"}:
        from kvm_bridge.backends.pikvm import PiKVMBackend
        return PiKVMBackend(cfg, variant=backend_name)
    if backend_name == "vnc":
        from kvm_bridge.backends.vnc_rfb import VNCRfbBackend
        return VNCRfbBackend(cfg)
    raise ValueError(f"Unsupported KVM backend: {backend_name!r}")
