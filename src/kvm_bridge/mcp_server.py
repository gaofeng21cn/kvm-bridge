"""Stdio FastMCP server for KVM Bridge: discovery never connects to hardware."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
from typing import Literal

from mcp.server.fastmcp import FastMCP, Image

from kvm_bridge.gateway import RemoteClient
from kvm_bridge.profile import resolve_profile

client = RemoteClient(resolve_profile())


@asynccontextmanager
async def lifespan(server):
    yield {}


mcp = FastMCP(
    "kvm-bridge",
    lifespan=lifespan,
    instructions=(
        "Control one enrolled IP-KVM or VM desktop (GLKVM, PiKVM, JetKVM, NanoKVM, VNC, or Mock). "
        "Coordinates refer to original_size pixels, not resized previews. Every input requires a fresh "
        "frame_id and rejects visibly changed guard_regions. Observe, wait, locate, and actions return "
        "local OCR text plus bounding boxes by default to keep screenshots out of context and respect "
        "vision_policy. Use kvm_locate + kvm_click_text to click visible labels, kvm_shot to store "
        "deliberate file evidence locally, and kvm_recorder_events to read sanitized human-demonstrated steps."
    ),
)


def _render(result):
    meta, data = result
    parts = [json.dumps(meta, ensure_ascii=False)]
    if data:
        parts.append(Image(data=data, format="jpeg"))
    return parts


@mcp.tool(annotations={"readOnlyHint": True})
async def kvm_status() -> dict:
    """Read current adapter/device/lease state without auto-connecting."""
    return await client.status()


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
async def kvm_connect() -> dict:
    """Connect the configured KVM or VM backend after external client handoff."""
    return {**await client.connect(), "preview": await client.preview_info()}


@mcp.tool(annotations={"readOnlyHint": True})
async def kvm_preview() -> dict:
    """Get local 127.0.0.1 live preview URL for human watch, pause/takeover, and step recording."""
    return {**await client.preview_info(), **await client.status()}


@mcp.tool(annotations={"readOnlyHint": True})
async def kvm_observe(
    region: list[int] | None = None,
    max_width: int = 1280,
    ocr: bool = True,
    include_image: bool = False,
) -> list:
    """Capture live frame ID and local OCR boxes. Subject to profile vision_policy when include_image=true."""
    return _render(await client.observe(region, max_width, ocr, include_image))


@mcp.tool(annotations={"readOnlyHint": True})
async def kvm_locate(
    text: str,
    region: list[int] | None = None,
    max_width: int = 1920,
    min_confidence: float = 80,
) -> dict:
    """OCR-locate a visible label and return candidate boxes and centres without image context."""
    return await client.locate(text, region, max_width, min_confidence)


@mcp.tool(annotations={"readOnlyHint": True})
async def kvm_shot(
    region: list[int] | None = None,
    max_width: int = 1920,
    ocr: bool = True,
    label: str | None = None,
) -> dict:
    """Save one deliberate capture to a 0600 local file and return its path, digest, and OCR."""
    return await client.shot(region, max_width, ocr, label)


@mcp.tool(annotations={"readOnlyHint": True})
async def kvm_wait(
    region: list[int],
    condition: Literal["changed", "stable", "text"] = "changed",
    text: str | None = None,
    timeout: float = 30,
    interval: float = 1,
    stable_for: float = 2,
    result_mode: Literal["auto", "image", "ocr", "both"] = "auto",
    max_width: int = 1280,
) -> list:
    """Poll locally for region change, stability, or OCR substring; returns one compact observation."""
    return _render(
        await client.wait(region, condition, text, timeout, interval, stable_for, result_mode, max_width)
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False})
async def kvm_click(
    frame_id: str,
    x: int,
    y: int,
    button: Literal["left", "right", "middle"] = "left",
    count: int = 1,
    result_region: list[int] | None = None,
    result_mode: Literal["image", "ocr", "both"] = "ocr",
    result_max_width: int = 1280,
    guard_region: list[int] | None = None,
) -> list:
    """Guarded single/double click in original frame pixels."""
    return _render(
        await client.action(
            frame_id,
            "click",
            x=x,
            y=y,
            button=button,
            count=count,
            result_region=result_region,
            result_mode=result_mode,
            result_max_width=result_max_width,
            guard_region=guard_region,
        )
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False})
async def kvm_click_text(
    text: str,
    region: list[int] | None = None,
    max_width: int = 1920,
    min_confidence: float = 80,
    button: Literal["left", "right", "middle"] = "left",
    count: int = 1,
    guard_region: list[int] | None = None,
    result_mode: Literal["image", "ocr", "both"] = "ocr",
    result_region: list[int] | None = None,
    result_max_width: int = 1280,
) -> list:
    """Click the centre of one uniquely OCR-matched label; refuses ambiguous or missing labels."""
    return _render(
        await client.click_text(
            text, region, max_width, min_confidence, button, count,
            guard_region, result_mode, result_region, result_max_width,
        )
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False})
async def kvm_keys(
    frame_id: str,
    keys: list[str],
    result_region: list[int] | None = None,
    result_mode: Literal["image", "ocr", "both"] = "ocr",
    result_max_width: int = 1280,
    guard_region: list[int] | None = None,
) -> list:
    """Send one key chord (e.g. ['win','r'], ['ctrl','v'], ['enter']) with guaranteed release."""
    return _render(
        await client.action(
            frame_id,
            "keys",
            keys=keys,
            result_region=result_region,
            result_mode=result_mode,
            result_max_width=result_max_width,
            guard_region=guard_region,
        )
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False})
async def kvm_type_text(
    frame_id: str,
    text: str,
    result_region: list[int] | None = None,
    result_mode: Literal["image", "ocr", "both"] = "ocr",
    result_max_width: int = 1280,
    guard_region: list[int] | None = None,
) -> list:
    """Type ASCII via en-us HID; rejects unsupported characters before any input is sent."""
    return _render(
        await client.action(
            frame_id,
            "text",
            text=text,
            result_region=result_region,
            result_mode=result_mode,
            result_max_width=result_max_width,
            guard_region=guard_region,
        )
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False})
async def kvm_scroll(
    frame_id: str,
    x: int,
    y: int,
    dy: int,
    result_region: list[int] | None = None,
    result_mode: Literal["image", "ocr", "both"] = "ocr",
    result_max_width: int = 1280,
    guard_region: list[int] | None = None,
) -> list:
    """Position pointer then scroll -20..20 wheel units (positive up)."""
    return _render(
        await client.action(
            frame_id,
            "scroll",
            x=x,
            y=y,
            dy=dy,
            result_region=result_region,
            result_mode=result_mode,
            result_max_width=result_max_width,
            guard_region=guard_region,
        )
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False})
async def kvm_drag(
    frame_id: str,
    x: int,
    y: int,
    to_x: int,
    to_y: int,
    button: Literal["left", "right", "middle"] = "left",
    result_region: list[int] | None = None,
    result_mode: Literal["image", "ocr", "both"] = "ocr",
    result_max_width: int = 1280,
    guard_region: list[int] | None = None,
) -> list:
    """Bounded drag in original frame pixels with guaranteed button release."""
    return _render(
        await client.action(
            frame_id,
            "drag",
            x=x,
            y=y,
            to_x=to_x,
            to_y=to_y,
            button=button,
            result_region=result_region,
            result_mode=result_mode,
            result_max_width=result_max_width,
            guard_region=guard_region,
        )
    )


@mcp.tool(annotations={"readOnlyHint": True})
async def kvm_recorder_events(since_seq: int = 0) -> dict:
    """Read sanitized OCR-anchored human teaching-tap events recorded from the live console."""
    return await client.recorder_events(since_seq=since_seq)


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
async def kvm_disconnect() -> dict:
    """Release owned buttons/keys and close session for human takeover."""
    return await client.disconnect()


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
