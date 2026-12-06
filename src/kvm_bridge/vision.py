"""Image cropping, visual guard comparison, HID key/text validation, OCR, and VisionPolicy."""

from __future__ import annotations

import asyncio
import csv
import io
import os
import shutil
from typing import Any

from PIL import Image, ImageChops

from kvm_bridge.errors import KVMError, VisionPolicyError

VALID_VISION_POLICIES = ("ocr_only", "cropped_region_only", "unrestricted")
MAX_CROPPED_AREA_FRACTION = 0.35

_ALIASES = {
    "ctrl": "ControlLeft", "shift": "ShiftLeft", "alt": "AltLeft", "win": "MetaLeft",
    "enter": "Enter", "escape": "Escape", "esc": "Escape", "tab": "Tab",
    "space": "Space", "backspace": "Backspace", "delete": "Delete",
    "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
    "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown",
}
_MODIFIERS = {
    "ControlLeft", "ControlRight", "ShiftLeft", "ShiftRight",
    "AltLeft", "AltRight", "MetaLeft", "MetaRight",
}
SUPPORTED_KEY_CODES = (
    set(_ALIASES.values())
    | _MODIFIERS
    | {
        "Insert", "CapsLock", "NumLock", "ScrollLock", "PrintScreen", "Pause",
        "ContextMenu", "Backquote", "Minus", "Equal", "BracketLeft", "BracketRight",
        "Backslash", "Semicolon", "Quote", "Comma", "Period", "Slash",
    }
    | {f"Key{c}" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
    | {f"Digit{i}" for i in range(10)}
    | {f"F{i}" for i in range(1, 13)}
)


def crop_box(region: list[int] | tuple[int, int, int, int] | None, size: tuple[int, int]) -> list[int]:
    w, h = size
    box = [0, 0, w, h] if region is None else list(region)
    if (
        len(box) != 4
        or any(type(n) is not int for n in box)
        or not 0 <= box[0] < box[2] <= w
        or not 0 <= box[1] < box[3] <= h
    ):
        raise KVMError("Invalid crop: use [left, top, right, bottom] in original pixels.")
    return box


def frame_image(frame: dict[str, Any], region: list[int] | None = None) -> Image.Image:
    return Image.open(io.BytesIO(frame["raw"])).convert("RGB").crop(crop_box(region, frame["size"]))


def changed_fraction(before: dict[str, Any], after: dict[str, Any], region: list[int] | None) -> float:
    """Ignore small JPEG noise; compare only the requested original-pixel region."""
    if before["size"] != after["size"]:
        return 1.0
    a = frame_image(before, region)
    b = frame_image(after, region)
    a.thumbnail((960, 960))
    b = b.resize(a.size)
    diff = ImageChops.difference(a, b)
    bands = diff.split()
    peak = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
    histogram = peak.histogram()
    return sum(histogram[25:]) / (a.width * a.height)


def result_options(mode: str, max_width: int) -> tuple[bool, bool]:
    if mode not in ("image", "ocr", "both"):
        raise KVMError("Result mode must be image, ocr or both.")
    if type(max_width) is not int or not 320 <= max_width <= 2560:
        raise KVMError("max_width must be an integer from 320..2560.")
    return mode in ("ocr", "both"), mode != "ocr"


def enforce_vision_policy(
    policy: str,
    *,
    include_image: bool,
    region: list[int] | None,
    full_size: tuple[int, int],
) -> None:
    """Block raw image bytes from entering LLM context when policy forbids it."""
    if policy not in VALID_VISION_POLICIES:
        raise VisionPolicyError(f"Unknown vision_policy: {policy!r}")
    if not include_image or policy == "unrestricted":
        return
    if policy == "ocr_only":
        raise VisionPolicyError(
            "Outbound image bytes blocked by vision_policy='ocr_only'. "
            "Use OCR-only mode (include_image=false / result_mode='ocr') or kvm_shot for local file evidence."
        )
    if policy == "cropped_region_only":
        if region is None:
            raise VisionPolicyError(
                "Full-screen image blocked by vision_policy='cropped_region_only'. Specify a bounded region."
            )
        box = crop_box(region, full_size)
        crop_area = (box[2] - box[0]) * (box[3] - box[1])
        total_area = max(1, full_size[0] * full_size[1])
        if crop_area / total_area > MAX_CROPPED_AREA_FRACTION:
            raise VisionPolicyError(
                f"Requested crop covers {crop_area / total_area:.0%} of screen, exceeding "
                f"cropped_region_only limit ({MAX_CROPPED_AREA_FRACTION:.0%})."
            )


def shot_label(value: Any) -> str:
    cleaned = "".join(c if c.isalnum() or c in "-_" else "-" for c in str(value or "")).strip("-")
    return (cleaned or "shot")[:60]


def ascii_text(text: str) -> str:
    if not text or len(text) > 4096:
        raise KVMError("Text must contain 1..4096 characters.")
    bad = sorted({ord(c) for c in text if c not in "\n\t" and not 32 <= ord(c) <= 126})
    if bad:
        raise KVMError(
            "Nothing sent: en-us HID cannot encode "
            + ", ".join(f"U+{n:04X}" for n in bad)
            + ". Use a verified IME or clipboard workflow; never skip characters."
        )
    return text


def key_chord(keys: list[str]) -> list[str]:
    result = []
    for k in keys:
        code = _ALIASES.get(k.lower(), k)
        if len(k) == 1 and k.isascii() and k.isalpha():
            code = "Key" + k.upper()
        elif len(k) == 1 and k in "0123456789":
            code = "Digit" + k
        if code not in SUPPORTED_KEY_CODES:
            raise KVMError(f"Unsupported key code: {k}")
        result.append(code)
    if not 1 <= len(result) <= 5 or len(set(result)) != len(result):
        raise KVMError("Use 1..5 distinct keys.")
    if len(result) > 1 and (any(k not in _MODIFIERS for k in result[:-1]) or result[-1] in _MODIFIERS):
        raise KVMError("Use a single key (including a modifier tap) or modifiers followed by one main key.")
    return result


def hid_point(x: int, y: int, size: tuple[int, int]) -> tuple[int, int]:
    w, h = size
    if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, int) or not isinstance(y, int):
        raise KVMError("Pixel coordinates must be integers.")
    if w < 2 or h < 2 or not (0 <= x < w and 0 <= y < h):
        raise KVMError("Point is outside the original captured frame.")
    return round(x / (w - 1) * 65535 - 32768), round(y / (h - 1) * 65535 - 32768)


async def run_tesseract_ocr(image: Image.Image, left: int, top: int) -> dict[str, Any]:
    exe = os.environ.get("TESSERACT_BIN") or shutil.which("tesseract") or "/opt/homebrew/bin/tesseract"
    if not os.path.isfile(exe):
        raise KVMError("Local OCR engine (tesseract) not found; install tesseract with chi_sim+eng.")
    png = io.BytesIO()
    image.save(png, "PNG")
    proc = await asyncio.create_subprocess_exec(
        exe, "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "11", "tsv",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(png.getvalue()), timeout=25)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise KVMError("Local OCR timed out.") from None
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        raise KVMError("Local OCR failed; check chi_sim and eng language data.")
    words = []
    for row in csv.DictReader(io.StringIO(stdout.decode("utf-8", errors="replace")), delimiter="\t"):
        if row.get("text", "").strip():
            words.append({
                "text": row["text"],
                "confidence": float(row["conf"]),
                "box": [
                    int(row["left"]) + left,
                    int(row["top"]) + top,
                    int(row["width"]),
                    int(row["height"]),
                ],
            })
    return {"words": words, "selection": "Candidates only; no automatic clicking or identity inference."}
