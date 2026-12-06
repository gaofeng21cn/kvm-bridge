"""Zero-hardware interactive synthetic workstation backend for instant onboarding and CI."""

from __future__ import annotations

import io
from typing import Any

from PIL import Image, ImageDraw

from kvm_bridge.backends.base import BackendCapabilities, KVMBackend


class MockDesktopBackend(KVMBackend):
    """Deterministic synthetic desktop with live state updates and embedded OCR boxes."""

    capabilities = BackendCapabilities(
        backend_kind="mock",
        supports_absolute_mouse=True,
        supports_ascii_hid=True,
        supports_unicode_clipboard=True,
        supports_cloud_relay=False,
        has_embedded_ocr=True,
    )

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        res = cfg.get("resolution") or [1280, 720]
        self.size: tuple[int, int] = (int(res[0]), int(res[1]))
        self._connected = False
        self.pointer: tuple[int, int] = (self.size[0] // 2, self.size[1] // 2)
        self.active_tab: str = "overview"
        self.page_index: int = 0
        self.editor_text: str = ""
        self.clipboard_text: str = ""
        self.saved_draft: bool = False
        self.caps_lock: bool = False

    def local_info(self) -> dict[str, Any]:
        return {
            "backend": "mock",
            "device": self.cfg.get("device_name", "Mock-Workstation"),
            "transport": "loopback_mock",
        }

    def is_connected(self) -> bool:
        return self._connected

    async def connect(self) -> dict[str, Any]:
        self._connected = True
        return self.local_info()

    async def disconnect(self) -> list[str]:
        self._connected = False
        return []

    async def hid_status(self) -> dict[str, Any]:
        return {
            "online": self._connected,
            "enabled": self._connected,
            "connected": self._connected,
            "busy": False,
            "keyboard": {"online": self._connected, "leds": {"caps": self.caps_lock}},
            "mouse": {"online": self._connected, "absolute": True},
        }

    def _layout_words(self) -> list[dict[str, Any]]:
        words: list[dict[str, Any]] = [
            {"text": "SYNTH-P01", "confidence": 99.0, "box": [24, 18, 110, 24]},
            {"text": "ENC-202601", "confidence": 99.0, "box": [150, 18, 120, 24]},
            {"text": "Overview", "confidence": 98.0, "box": [32, 68, 96, 28]},
            {"text": "Results", "confidence": 98.0, "box": [148, 68, 88, 28]},
            {"text": "DraftEditor", "confidence": 98.0, "box": [256, 68, 116, 28]},
            {"text": "SaveDraft", "confidence": 99.0, "box": [400, 68, 104, 28]},
        ]
        if self.active_tab == "results":
            if self.page_index == 0:
                words.append({"text": "WBC-11.2", "confidence": 97.0, "box": [48, 140, 110, 24]})
                words.append({"text": "NextPage", "confidence": 98.0, "box": [48, 220, 96, 28]})
            else:
                words.append({"text": "PCT-0.45", "confidence": 97.0, "box": [48, 140, 110, 24]})
        if self.editor_text:
            words.append({"text": self.editor_text[:64], "confidence": 96.0, "box": [48, 300, 420, 32]})
        if self.saved_draft:
            words.append({"text": "DraftSaved", "confidence": 99.0, "box": [530, 68, 110, 28]})
        return words

    async def capture_frame(self) -> dict[str, Any]:
        img = Image.new("RGB", self.size, (244, 246, 250))
        draw = ImageDraw.Draw(img)
        # Header bar
        draw.rectangle([0, 0, self.size[0], 54], fill=(28, 43, 68))
        words = self._layout_words()
        for w in words:
            lx, ty, bw, bh = w["box"]
            is_btn = w["text"] in {"Overview", "Results", "DraftEditor", "SaveDraft", "NextPage"}
            fill = (220, 235, 255) if is_btn else (255, 255, 255)
            outline = (70, 120, 210) if is_btn else (190, 200, 215)
            if ty > 54:
                draw.rectangle([lx, ty, lx + bw, ty + bh], fill=fill, outline=outline)
            draw.text((lx + 6, ty + 5), w["text"], fill=(255, 255, 255) if ty < 54 else (25, 35, 50))
        # Pointer crosshair
        px, py = self.pointer
        draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(230, 90, 40))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return {"raw": buf.getvalue(), "size": self.size, "ocr_words": words}

    async def send_mouse_move(self, x: int, y: int, size: tuple[int, int]) -> None:
        self.pointer = (x, y)

    async def send_mouse_button(self, button: str, pressed: bool) -> None:
        if not pressed or button != "left":
            return
        px, py = self.pointer
        for w in self._layout_words():
            lx, ty, bw, bh = w["box"]
            if lx <= px <= lx + bw and ty <= py <= ty + bh:
                label = w["text"]
                if label == "Overview":
                    self.active_tab = "overview"
                elif label == "Results":
                    self.active_tab = "results"
                    self.page_index = 0
                elif label == "NextPage":
                    self.page_index = 1
                elif label == "DraftEditor":
                    self.active_tab = "editor"
                elif label == "SaveDraft":
                    self.saved_draft = True
                break

    async def send_mouse_wheel(self, dy: int) -> None:
        if self.active_tab == "results" and dy < 0:
            self.page_index = 1
        elif self.active_tab == "results" and dy > 0:
            self.page_index = 0

    async def send_key(self, key_code: str, pressed: bool) -> None:
        if not pressed:
            return
        if key_code == "CapsLock":
            self.caps_lock = not self.caps_lock
        elif key_code == "Backspace":
            self.editor_text = self.editor_text[:-1]

    async def send_shortcut(self, key_codes: list[str]) -> None:
        if set(key_codes) == {"ControlLeft", "KeyV"} and self.clipboard_text:
            self.editor_text += self.clipboard_text

    async def send_text_ascii(self, text: str) -> None:
        self.editor_text += text

    async def set_clipboard(self, text: str) -> bool:
        self.clipboard_text = text
        return True
