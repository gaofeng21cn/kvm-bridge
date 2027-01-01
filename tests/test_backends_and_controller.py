"""Comprehensive offline tests for Mock, PiKVM/JetKVM, VNC RFB, VisionPolicy, and KVMController."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
import struct

from PIL import Image
import pytest

from kvm_bridge.backends.pikvm import PiKVMBackend
from kvm_bridge.backends.vnc_rfb import VNCRfbBackend
from kvm_bridge.controller import KVMController
from kvm_bridge.errors import KVMError, VisionPolicyError
from kvm_bridge.profile import init_profile


@pytest.mark.asyncio
async def test_mock_backend_ocr_click_and_vision_policy(tmp_path: Path) -> None:
    profile = init_profile(tmp_path / "device.json", backend="mock", vision_policy="ocr_only")
    ctrl = KVMController(profile)
    st = await ctrl.connect()
    assert st["connected"] is True
    assert st["backend"] == "mock"

    # Default OCR-only observation succeeds with zero image bytes
    meta, img = await ctrl.observe(ocr=True, include_image=False)
    assert img is None
    assert meta["image_bytes"] == 0
    texts = {w["text"] for w in meta["ocr"]["words"]}
    assert {"SYNTH-P01", "ENC-202601", "Results", "SaveDraft"} <= texts

    # Outbound image bytes blocked under vision_policy="ocr_only"
    with pytest.raises(VisionPolicyError):
        await ctrl.observe(ocr=True, include_image=True)

    # Deliberate local file shot still succeeds and returns 0 context bytes
    shot_meta = await ctrl.shot(label="audit-evidence")
    assert Path(shot_meta["shot_path"]).is_file()
    assert shot_meta["image_bytes"] == 0

    # Click "Results" by visible OCR anchor and verify tab switch
    after_meta, _ = await ctrl.click_text("Results")
    after_texts = {w["text"] for w in after_meta["ocr"]["words"]}
    assert "WBC-11.2" in after_texts
    assert "NextPage" in after_texts

    # Type ASCII into mock desktop and verify state
    typed_meta, _ = await ctrl.action(after_meta["frame_id"], "text", text="ProgressNote-OK")
    assert any("ProgressNote-OK" in w["text"] for w in typed_meta["ocr"]["words"])

    # Reject non-ASCII upfront without partial typing
    with pytest.raises(KVMError):
        await ctrl.action(typed_meta["frame_id"], "text", text="中文直打拒绝")

    await ctrl.disconnect()


@pytest.mark.asyncio
async def test_cropped_region_only_vision_policy(tmp_path: Path) -> None:
    profile = init_profile(tmp_path / "device.json", backend="mock", vision_policy="cropped_region_only")
    ctrl = KVMController(profile)
    await ctrl.connect()

    # Full-screen image rejected
    with pytest.raises(VisionPolicyError):
        await ctrl.observe(region=None, include_image=True)

    # Small bounded region (<35% area) allowed
    meta, img = await ctrl.observe(region=[0, 0, 320, 200], ocr=True, include_image=True)
    assert img is not None
    assert meta["image_bytes"] > 0
    await ctrl.disconnect()


@pytest.mark.asyncio
async def test_pikvm_jetkvm_backend_offline_contract() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (40, 60, 90)).save(buf, format="JPEG")
    jpeg_bytes = buf.getvalue()
    calls: list[tuple[str, str]] = []

    class FakeResp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self._body = body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def read(self) -> bytes:
            return self._body

    class FakeSession:
        def __init__(self, headers=None):
            self.headers = headers or {}

        def request(self, method: str, url: str, **kwargs):
            path = "/" + url.split("/", 3)[-1]
            calls.append((method, path))
            if path == "/api/info":
                return FakeResp(200, b'{"ok": true, "result": {"hw": "jetkvm"}}')
            if path == "/api/hid":
                return FakeResp(200, b'{"ok": true, "result": {"online": true, "enabled": true, "connected": true, "busy": false}}')
            if path == "/api/streamer/snapshot":
                return FakeResp(200, jpeg_bytes)
            return FakeResp(200, b'{"ok": true}')

        async def close(self):
            return None

    backend = PiKVMBackend(
        {"base_url": "https://jetkvm-demo.example", "device_name": "JetKVM-Lab"},
        variant="jetkvm",
        session_factory=FakeSession,
    )
    info = await backend.connect()
    assert info["backend"] == "jetkvm"
    frame = await backend.capture_frame()
    assert frame["size"] == (800, 600)
    await backend.send_mouse_move(100, 120, (800, 600))
    await backend.send_mouse_button("left", True)
    await backend.send_mouse_button("left", False)
    await backend.send_text_ascii("hello")
    assert await backend.disconnect() == []
    assert ("POST", "/api/hid/print") in calls


@pytest.mark.asyncio
async def test_vnc_rfb_backend_handshake_capture_and_input() -> None:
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
    # Feed RFB 3.8 server handshake: banner + 1 security type (None=1) + SecurityResult OK(0) + ServerInit 4x4 "VM"
    reader.feed_data(b"RFB 003.008\n")
    reader.feed_data(b"\x01\x01")
    reader.feed_data(struct.pack("!I", 0))
    pix_fmt = struct.pack("!BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
    reader.feed_data(struct.pack("!HH", 4, 4) + pix_fmt + struct.pack("!I", 2) + b"VM")
    # Feed one FramebufferUpdate with 1 Raw 4x4 rect
    reader.feed_data(struct.pack("!BBH", 0, 0, 1) + struct.pack("!HHHHi", 0, 0, 4, 4, 0) + (b"\x20\x40\x80\x00" * 16))

    async def fake_open(host: str, port: int):
        return reader, writer

    vnc = VNCRfbBackend({"host": "127.0.0.1", "port": 5901}, stream_opener=fake_open)
    await vnc.connect()
    assert vnc.is_connected()
    snap = await vnc.capture_frame()
    assert snap["size"] == (4, 4)
    await vnc.send_mouse_move(2, 2, (4, 4))
    await vnc.send_key("Enter", True)
    await vnc.send_key("Enter", False)
    assert await vnc.set_clipboard("clip-ok") is True
    assert await vnc.disconnect() == []
    assert written.startswith(b"RFB 003.008\n")


@pytest.mark.asyncio
async def test_human_control_epoch_fencing_and_immediate_wait_preemption(tmp_path: Path) -> None:
    import time

    profile = init_profile(tmp_path / "device.json", backend="mock", vision_policy="ocr_only")
    ctrl = KVMController(profile)
    await ctrl.connect()

    started = time.monotonic()
    wait_task = asyncio.create_task(ctrl.wait(region=[0, 0, 200, 100], condition="changed", timeout=15, interval=5))
    await asyncio.sleep(0.05)
    manual_res = await ctrl.human_control("manual")
    wait_meta, _ = await wait_task
    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert wait_meta["wait"]["status"] == "control_changed"
    assert manual_res["control_mode"] == "manual"

    preview = await ctrl.preview_frame()
    assert preview["size"] == (1280, 720)
    with pytest.raises(KVMError):
        await ctrl.observe()
    with pytest.raises(KVMError):
        await ctrl.locate("Results")
    with pytest.raises(KVMError):
        await ctrl.shot(label="blocked")

    async with ctrl.mutex:
        resume_task = asyncio.create_task(ctrl.human_control("resume"))
        await asyncio.sleep(0.02)
        pause_task = asyncio.create_task(ctrl.human_control("pause"))
        await asyncio.sleep(0.02)
    await asyncio.gather(resume_task, pause_task)
    assert ctrl.local_status()["control_mode"] == "paused"

    await ctrl.human_control("resume")
    assert ctrl.local_status()["control_mode"] == "agent"
    await ctrl.disconnect()


@pytest.mark.asyncio
async def test_external_control_json_toggle_invalidates_stale_lease(tmp_path: Path) -> None:
    import json
    from kvm_bridge.gateway import Gateway

    profile = init_profile(tmp_path / "device.json", backend="mock", vision_policy="ocr_only")
    ctrl = KVMController(profile)
    gw = Gateway(ctrl)
    await ctrl.connect()
    try:
        owner = "c" * 32
        await gw._rpc_method("agent_acquire", {"owner": owner})
        assert gw._active_agent() == owner
        base_epoch = ctrl.agent_epoch

        # Legacy external pause -> resume without epoch field, seen via local_status()
        wake_before = ctrl._control_wake
        ctrl.control_path.write_text(json.dumps({"mode": "paused"}) + "\n", encoding="utf-8")
        assert ctrl.local_status()["control_mode"] == "paused"
        assert ctrl.agent_epoch == base_epoch + 1
        assert wake_before.is_set()

        # External resume without calling gw._lease() during pause must NOT revive old lease
        ctrl.control_path.write_text(json.dumps({"mode": "agent"}) + "\n", encoding="utf-8")
        assert ctrl._sync_control_mode() == "agent"
        assert ctrl.agent_epoch == base_epoch + 2
        assert gw._active_agent() is None

        # Rapid pause->resume observed only at final agent state with monotonic disk epoch
        await gw._rpc_method("agent_acquire", {"owner": owner})
        assert gw._active_agent() == owner
        ctrl.control_path.write_text(json.dumps({"mode": "agent", "epoch": ctrl.agent_epoch + 5}) + "\n", encoding="utf-8")
        assert gw.control_status()["agent_lease_active"] is False
        assert gw._active_agent() is None
    finally:
        await ctrl.disconnect()


@pytest.mark.asyncio
async def test_action_rechecks_control_mode_and_epoch_after_check_and_in_loops(tmp_path: Path) -> None:
    profile = init_profile(tmp_path / "device.json", backend="mock", vision_policy="ocr_only")
    ctrl = KVMController(profile)
    await ctrl.connect()

    sent_events: list[tuple[str, object]] = []
    orig_hid = ctrl.backend.hid_status
    orig_move = ctrl.backend.send_mouse_move
    orig_btn = ctrl.backend.send_mouse_button
    orig_shortcut = ctrl.backend.send_shortcut
    pause_on_hid = False
    pause_on_first_release = False
    pause_on_drag_step = 0
    drag_moves = 0

    async def hooked_hid():
        res = await orig_hid()
        if pause_on_hid:
            ctrl._set_control_mode("paused")
            ctrl.agent_epoch += 1
        return res

    async def hooked_move(x, y, size):
        nonlocal drag_moves
        sent_events.append(("move", (x, y)))
        await orig_move(x, y, size)
        if pause_on_drag_step:
            drag_moves += 1
            if drag_moves == pause_on_drag_step:
                ctrl._set_control_mode("paused")
                ctrl.agent_epoch += 1

    async def hooked_btn(btn, down):
        sent_events.append(("btn", (btn, down)))
        await orig_btn(btn, down)
        if pause_on_first_release and not down:
            ctrl._set_control_mode("paused")
            ctrl.agent_epoch += 1

    async def hooked_shortcut(keys):
        sent_events.append(("shortcut", keys))
        await orig_shortcut(keys)

    ctrl.backend.hid_status = hooked_hid  # type: ignore[method-assign]
    ctrl.backend.send_mouse_move = hooked_move  # type: ignore[method-assign]
    ctrl.backend.send_mouse_button = hooked_btn  # type: ignore[method-assign]
    ctrl.backend.send_shortcut = hooked_shortcut  # type: ignore[method-assign]

    try:
        # 1. Pause triggered while awaiting _check_action()/hid_status -> zero HID inputs sent
        meta, _ = await ctrl.observe(ocr=True, include_image=False)
        pause_on_hid = True
        sent_events.clear()
        with pytest.raises(KVMError):
            await ctrl.action(meta["frame_id"], "keys", keys="Enter")
        assert sent_events == []

        # 2. Pause triggered between clicks of double-click -> second click never pressed
        pause_on_hid = False
        await ctrl.human_control("resume")
        meta, _ = await ctrl.observe(ocr=True, include_image=False)
        pause_on_first_release = True
        sent_events.clear()
        with pytest.raises(KVMError):
            await ctrl.action(meta["frame_id"], "click", x=100, y=100, count=2)
        btn_presses = [ev for ev in sent_events if ev == ("btn", ("left", True))]
        assert len(btn_presses) == 1
        assert ctrl.held_buttons == set()

        # 3. Pause triggered mid-drag -> loop aborts early and held button is released
        pause_on_first_release = False
        await ctrl.human_control("resume")
        meta, _ = await ctrl.observe(ocr=True, include_image=False)
        pause_on_drag_step = 3
        drag_moves = 0
        sent_events.clear()
        with pytest.raises(KVMError):
            await ctrl.action(meta["frame_id"], "drag", x=100, y=100, to_x=400, to_y=300)
        assert drag_moves < 13
        assert ("btn", ("left", False)) in sent_events
        assert ctrl.held_buttons == set()
    finally:
        await ctrl.disconnect()
