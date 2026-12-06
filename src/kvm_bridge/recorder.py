"""Teaching-Tap Recorder: convert human UI demonstrations into OCR-anchored, PHI-free events."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import re
from typing import Any

_RE_ID_CARD = re.compile(
    r"(?<![0-9A-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z])"
)
_RE_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_RE_LABELED_NAME = re.compile(r"(?:患者|姓名|病人)\s*[:：]\s*([^\s,，。；;()\n]{2,8})")


def sanitize_anchor_text(text: str) -> str:
    clean = _RE_ID_CARD.sub("<REDACTED_ID>", text)
    clean = _RE_PHONE.sub("<REDACTED_PHONE>", clean)
    clean = _RE_LABELED_NAME.sub("患者:<REDACTED_NAME>", clean)
    return clean.strip()


def match_word_at_point(
    words: list[dict[str, Any]],
    x: int,
    y: int,
    *,
    frame_size: tuple[int, int],
    padding: int = 80,
) -> tuple[str | None, list[int]]:
    """Find the OCR word containing or closest to (x, y) and compute a bounded region_hint."""
    w, h = frame_size
    region = [
        max(0, x - padding),
        max(0, y - padding // 2),
        min(w, x + padding),
        min(h, y + padding // 2),
    ]
    best_label: str | None = None
    best_dist = 1e9
    for word in words:
        raw_text = str(word.get("text") or "").strip()
        box = word.get("box")
        conf = float(word.get("confidence", 0))
        if not raw_text or not isinstance(box, list) or len(box) != 4 or conf < 65:
            continue
        lx, ty, bw, bh = box
        rx, by = lx + bw, ty + bh
        if lx - 6 <= x <= rx + 6 and ty - 6 <= y <= by + 6:
            best_label = sanitize_anchor_text(raw_text)
            region = [
                max(0, lx - 32),
                max(0, ty - 24),
                min(w, rx + 32),
                min(h, by + 24),
            ]
            break
        cx, cy = lx + bw / 2.0, ty + bh / 2.0
        dist = ((cx - x) ** 2 + (cy - y) ** 2) ** 0.5
        if dist < 48 and dist < best_dist:
            best_dist = dist
            best_label = sanitize_anchor_text(raw_text)
    if best_label and "<REDACTED" in best_label:
        # Never turn a redacted identifier into a static click target
        best_label = None
    return best_label, region


class TeachingTapRecorder:
    """In-memory ring buffer of sanitized human UI demonstration steps.

    Security invariants:
    - Never records screenshot bytes.
    - Never records typed characters or passwords; consecutive keystrokes collapse
      into a single `input_text` event with `text_param="draft_text"`.
    """

    def __init__(self, maxlen: int = 200) -> None:
        self.enabled: bool = False
        self._seq: int = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._input_index: int = 0

    def status(self) -> dict[str, Any]:
        return {
            "recording_enabled": self.enabled,
            "buffered_events": len(self._events),
            "latest_seq": self._seq,
        }

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        self.enabled = bool(enabled)
        return self.status()

    def clear(self) -> dict[str, Any]:
        self._events.clear()
        self._input_index = 0
        return self.status()

    def record_click(
        self,
        *,
        x: int,
        y: int,
        button: str = "left",
        count: int = 1,
        frame_size: tuple[int, int],
        words: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled or button != "left":
            return None
        target, region_hint = match_word_at_point(words or [], x, y, frame_size=frame_size)
        action = "double_click" if count >= 2 else "click"
        self._seq += 1
        entry: dict[str, Any] = {
            "seq": self._seq,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "action": action,
            "intent": f"点击「{target}」" if target else f"点击区域 {region_hint}",
            "target": target,
            "region_hint": region_hint,
            "effect": "read_only",
        }
        self._events.append(entry)
        return entry

    def record_scroll(self, *, dy: int, x: int, y: int, frame_size: tuple[int, int]) -> dict[str, Any] | None:
        if not self.enabled or dy == 0:
            return None
        w, h = frame_size
        region_hint = [max(0, x - 120), max(0, y - 120), min(w, x + 120), min(h, y + 120)]
        if self._events and self._events[-1].get("action") == "scroll_collect":
            return self._events[-1]
        self._seq += 1
        entry: dict[str, Any] = {
            "seq": self._seq,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "action": "scroll_collect",
            "intent": "滚动浏览并采集列表内容",
            "region_hint": region_hint,
            "effect": "read_only",
        }
        self._events.append(entry)
        return entry

    def record_key_press(self, *, key_code: str) -> dict[str, Any] | None:
        """Collapse printable typing into a single redacted `input_text` placeholder step."""
        if not self.enabled:
            return None
        if key_code in {"ControlLeft", "ControlRight", "ShiftLeft", "ShiftRight", "AltLeft", "AltRight", "MetaLeft", "MetaRight"}:
            return None
        if key_code in {"Enter", "Escape", "Tab"}:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "action": "keys",
                "intent": f"按键确认 ({key_code})",
                "target": key_code,
                "effect": "read_only",
            }
            self._events.append(entry)
            return entry

        # Printable character or Backspace: coalesce into one parameterized input_text step
        if self._events and self._events[-1].get("action") == "input_text":
            return self._events[-1]
        self._input_index += 1
        self._seq += 1
        param_name = "draft_text" if self._input_index == 1 else f"input_param_{self._input_index}"
        entry = {
            "seq": self._seq,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "action": "input_text",
            "intent": f"填入参数化文本 ({param_name})",
            "text_param": param_name,
            "effect": "draft_write",
        }
        self._events.append(entry)
        return entry

    def list_events(self, *, since_seq: int = 0) -> list[dict[str, Any]]:
        return [dict(ev) for ev in self._events if int(ev["seq"]) > since_seq]
