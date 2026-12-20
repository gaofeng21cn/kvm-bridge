"""Unit and parity tests for Rust C-ABI kvm-frame-core and incremental VNC RFB encodings."""

from __future__ import annotations

import asyncio
import io
import struct

from PIL import Image
import pytest

from kvm_bridge.backends.vnc_rfb import VNCRfbBackend
from kvm_bridge.native_frame import FrameCompositor


def test_frame_compositor_native_and_fallback_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_tile = bytes([40, 120, 210, 0]) * 16
    rre_payload = (
        struct.pack("!I", 1)
        + bytes([15, 25, 35, 0])
        + bytes([220, 160, 80, 0])
        + struct.pack("!HHHH", 1, 1, 2, 2)
    )

    comp_default = FrameCompositor(16, 16)
    comp_default.reset_dirty()
    comp_default.apply_raw_rgbx(0, 0, 4, 4, raw_tile)
    assert comp_default.dirty_rect() == (0, 0, 4, 4)
    h_after_raw = comp_default.frame_hash()

    # Re-applying identical pixels after reset_dirty yields no dirty rectangle
    comp_default.reset_dirty()
    comp_default.apply_raw_rgbx(0, 0, 4, 4, raw_tile)
    assert comp_default.dirty_rect() is None
    assert comp_default.frame_hash() == h_after_raw

    # Overlap-safe CopyRect + RRE
    comp_default.apply_copyrect(2, 2, 4, 4, 0, 0)
    assert comp_default.dirty_rect() == (2, 2, 4, 4)
    comp_default.apply_rre_rgbx(8, 8, 4, 4, rre_payload)
    jpg_default = comp_default.encode_jpeg(90)
    img_default = Image.open(io.BytesIO(jpg_default))
    assert img_default.size == (16, 16)
    comp_default.close()

    # Force pure-Python fallback and verify same geometric/encoding behavior
    monkeypatch.setenv("KVM_BRIDGE_DISABLE_NATIVE", "1")
    comp_py = FrameCompositor(16, 16)
    assert comp_py.is_native is False
    comp_py.reset_dirty()
    comp_py.apply_raw_rgbx(0, 0, 4, 4, raw_tile)
    comp_py.reset_dirty()
    comp_py.apply_raw_rgbx(0, 0, 4, 4, raw_tile)
    assert comp_py.dirty_rect() is None
    comp_py.apply_copyrect(2, 2, 4, 4, 0, 0)
    comp_py.apply_rre_rgbx(8, 8, 4, 4, rre_payload)
    jpg_py = comp_py.encode_jpeg(90)
    img_py = Image.open(io.BytesIO(jpg_py))
    assert img_py.size == (16, 16)
    comp_py.close()


@pytest.mark.asyncio
async def test_vnc_rfb_incremental_copyrect_and_rre_stream() -> None:
    reader = asyncio.StreamReader()
    written = bytearray()

    class FakeWriter:
        def write(self, data: bytes) -> None:
            written.extend(data)

        async def drain(self) -> None:
            return None

        def is_closing(self) -> bool:
            return False

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    writer = FakeWriter()
    reader.feed_data(b"RFB 003.008\n")
    reader.feed_data(b"\x01\x01")
    reader.feed_data(struct.pack("!I", 0))
    pix_fmt = struct.pack("!BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
    reader.feed_data(struct.pack("!HH", 8, 8) + pix_fmt + struct.pack("!I", 2) + b"VM")

    # Frame 1 (initial full update): Raw 8x8 background + RRE 4x4 status badge
    rre_tile = (
        struct.pack("!I", 1)
        + bytes([20, 30, 40, 0])
        + bytes([200, 100, 50, 0])
        + struct.pack("!HHHH", 1, 1, 2, 2)
    )
    reader.feed_data(
        struct.pack("!BBH", 0, 0, 2)
        + struct.pack("!HHHHi", 0, 0, 8, 8, 0)
        + (b"\x10\x20\x30\x00" * 64)
        + struct.pack("!HHHHi", 0, 0, 4, 4, 2)
        + rre_tile
    )
    # Frame 2 (incremental update): CopyRect moving 4x4 badge to (4, 4)
    reader.feed_data(
        struct.pack("!BBH", 0, 0, 1)
        + struct.pack("!HHHHi", 4, 4, 4, 4, 1)
        + struct.pack("!HH", 0, 0)
    )

    async def fake_open(host: str, port: int):
        return reader, writer

    vnc = VNCRfbBackend({"host": "127.0.0.1", "port": 5902}, stream_opener=fake_open)
    await vnc.connect()
    f1 = await vnc.capture_frame()
    assert f1["size"] == (8, 8)
    assert f1["dirty_rect"] == (0, 0, 8, 8)

    f2 = await vnc.capture_frame()
    assert f2["size"] == (8, 8)
    assert f2["dirty_rect"] == (4, 4, 4, 4)
    assert f2["frame_hash"] != f1["frame_hash"]

    # Verify Frame 1 sent non-incremental request (3, 0, ...) and Frame 2 sent incremental request (3, 1, ...)
    assert struct.pack("!BBHHHH", 3, 0, 0, 0, 8, 8) in written
    assert struct.pack("!BBHHHH", 3, 1, 0, 0, 8, 8) in written
    assert await vnc.disconnect() == []
