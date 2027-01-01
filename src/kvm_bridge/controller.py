"""Unified KVMController enforcing leases, visual guards, VisionPolicy, and teaching-tap recording."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Callable
import uuid

from kvm_bridge.backends.base import KVMBackend, create_backend
from kvm_bridge.errors import KVMError
from kvm_bridge.recorder import TeachingTapRecorder
from kvm_bridge.vision import (
    SUPPORTED_KEY_CODES,
    ascii_text,
    changed_fraction,
    crop_box,
    enforce_vision_policy,
    frame_image,
    hid_point,
    key_chord,
    result_options,
    run_tesseract_ocr,
    shot_label,
)

FRAME_TTL_SECONDS = float(
    os.environ.get("KVM_BRIDGE_FRAME_TTL_SECONDS")
    or os.environ.get("GLKVM_FRAME_TTL_SECONDS")
    or 300
)


def default_shot_dir(profile: Path) -> Path:
    env_dir = os.environ.get("KVM_BRIDGE_SHOT_DIR") or os.environ.get("GLKVM_SHOT_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return profile.parent / "shots"


class KVMController:
    """Hardware-agnostic session, safety-guard, and human-takeover state machine."""

    def __init__(
        self,
        profile: str | Path,
        *,
        backend: KVMBackend | None = None,
        ocr_fn: Callable[[Any, int, int], Any] | None = None,
    ) -> None:
        self.profile = Path(profile).expanduser().resolve()
        self.cfg: dict[str, Any] = json.loads(self.profile.read_text(encoding="utf-8"))
        self.backend: KVMBackend = backend or create_backend(self.cfg, self.profile)
        self._ocr_fn = ocr_fn or run_tesseract_ocr
        self.vision_policy: str = str(
            os.environ.get("KVM_BRIDGE_VISION_POLICY")
            or self.cfg.get("vision_policy")
            or "ocr_only"
        )
        self.shot_dir = default_shot_dir(self.profile)
        self.recorder = TeachingTapRecorder()

        self.lockfile = None
        self.mutex = asyncio.Lock()
        self.capture_mutex = asyncio.Lock()
        self.frame: dict[str, Any] | None = None
        self.last_preview_words: list[dict[str, Any]] = []
        self.held_buttons: set[str] = set()
        self.held_keys: set[str] = set()

        self.control_path = self.profile.with_suffix(".control.json")
        self.control_mode = "agent"
        self.agent_epoch = 0
        self._control_wake = asyncio.Event()
        if self.control_path.exists():
            control_data = json.loads(self.control_path.read_text(encoding="utf-8"))
            self.control_mode = control_data["mode"]
            if self.control_mode not in ("agent", "paused", "handoff", "manual"):
                raise KVMError("Invalid local control mode.")
            disk_epoch = control_data.get("epoch")
            if type(disk_epoch) is int and disk_epoch > self.agent_epoch:
                self.agent_epoch = disk_epoch

        self.manual_owner: str | None = None
        self.manual_size: tuple[int, int] | None = None
        self.manual_seen = 0.0
        self.manual_sequence = 0
        if self.control_mode == "manual":
            self.agent_epoch += 1
            self._set_control_mode("paused")

    def _notify_control_change(self) -> None:
        old_event = self._control_wake
        self._control_wake = asyncio.Event()
        old_event.set()

    def _set_control_mode(self, mode: str) -> None:
        if mode not in ("agent", "paused", "handoff", "manual"):
            raise KVMError("Invalid local control mode.")
        self.control_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.control_path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
        payload = json.dumps({"mode": mode, "epoch": self.agent_epoch}) + "\n"
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            temporary.chmod(0o600)
        temporary.replace(self.control_path)
        self.control_mode = mode
        self._notify_control_change()

    def _sync_control_mode(self) -> str:
        if self.control_path.exists():
            control_data = json.loads(self.control_path.read_text(encoding="utf-8"))
            disk_mode = control_data["mode"]
            if disk_mode not in ("agent", "paused", "handoff", "manual"):
                raise KVMError("Invalid local control mode.")
            disk_epoch = control_data.get("epoch")
            valid_disk_epoch = disk_epoch if type(disk_epoch) is int and disk_epoch >= 0 else None
            changed = False
            if disk_mode != self.control_mode:
                self.control_mode = disk_mode
                changed = True
            if valid_disk_epoch is not None and valid_disk_epoch > self.agent_epoch:
                self.agent_epoch = valid_disk_epoch
                changed = True
            elif changed:
                self.agent_epoch += 1
            if changed:
                self._notify_control_change()
        return self.control_mode

    def _require_agent(self) -> None:
        if self._sync_control_mode() != "agent":
            raise KVMError("Human paused or took over control. Resume only from the local preview or console.")

    def _require_agent_epoch(self, expected_epoch: int) -> None:
        if self._sync_control_mode() != "agent" or self.agent_epoch != expected_epoch:
            raise KVMError("Human paused or took over control. Resume only from the local preview or console.")

    def local_status(self) -> dict[str, Any]:
        self._sync_control_mode()
        info = self.backend.local_info()
        return {
            "connected": self.backend.is_connected(),
            "backend": info.get("backend", self.backend.capabilities.backend_kind),
            "device": info.get("device", self.cfg.get("device_name", "KVM-Device")),
            "transport": info.get("transport", "direct"),
            "vision_policy": self.vision_policy,
            "control_mode": self.control_mode,
            "action_in_progress": self.mutex.locked(),
            "runtime_revision": os.environ.get("KVM_BRIDGE_RUNTIME_REV")
            or os.environ.get("GLKVM_RUNTIME_REV", "source"),
            "recorder": self.recorder.status(),
            "capabilities": [
                "multi_kvm_backend",
                "local_wait",
                "compact_wait_ocr",
                "action_ocr",
                "visual_guard",
                "renewable_agent_lease",
                "vision_policy_guard",
                "teaching_tap_recorder",
            ],
        }

    async def status(self) -> dict[str, Any]:
        base = self.local_status()
        if not self.backend.is_connected():
            return base
        hid = await self.backend.hid_status()
        return {
            **base,
            **self.backend.local_info(),
            "keyboard_online": hid.get("keyboard", {}).get("online"),
            "mouse_online": hid.get("mouse", {}).get("online"),
            "absolute_mouse": hid.get("mouse", {}).get("absolute"),
            "caps_lock": hid.get("keyboard", {}).get("leds", {}).get("caps"),
            "frame_size": list(self.frame["size"]) if self.frame else None,
        }

    async def human_control(self, command: str) -> dict[str, Any]:
        if command not in ("pause", "resume", "handoff", "manual"):
            raise KVMError("Unknown human control command.")
        if self.control_path.exists():
            self._sync_control_mode()
        self.agent_epoch += 1
        my_epoch = self.agent_epoch
        if command == "resume":
            async with self.mutex:
                if self.agent_epoch != my_epoch:
                    return self.local_status()
                await self._release_inputs()
                if self.agent_epoch != my_epoch:
                    return self.local_status()
                self.manual_owner = None
                self._set_control_mode("agent")
                self.frame = None
                return self.local_status()
        target_mode = "handoff" if command == "handoff" else "manual" if command == "manual" else "paused"
        self._set_control_mode(target_mode)
        async with self.mutex:
            self.frame = None
            await self._release_inputs()
            if self.agent_epoch != my_epoch:
                return self.local_status()
            if self.control_mode != target_mode:
                self._set_control_mode(target_mode)
            self.manual_owner = None
            if command == "manual":
                self.manual_owner = uuid.uuid4().hex
                self.manual_seen = time.monotonic()
                self.manual_sequence = 0
                return {**self.local_status(), "manual_session": self.manual_owner}
            if command == "handoff":
                closed = await self._close()
                return {**self.local_status(), **closed}
            return self.local_status()

    async def connect(self) -> dict[str, Any]:
        self._require_agent()
        async with self.mutex:
            self._require_agent()
            return await self._connect()

    async def human_connect(self) -> dict[str, Any]:
        if self.control_path.exists():
            self._sync_control_mode()
        self.agent_epoch += 1
        my_epoch = self.agent_epoch
        self._set_control_mode("paused")
        async with self.mutex:
            await self._release_inputs()
            if self.agent_epoch == my_epoch and self.control_mode != "paused":
                self._set_control_mode("paused")
            self.manual_owner = None
            self.frame = None
            return await self._connect()

    async def _connect(self) -> dict[str, Any]:
        if self.backend.is_connected():
            return await self.status()
        self.profile.parent.mkdir(parents=True, exist_ok=True)
        self.lockfile = self.profile.with_suffix(".lock").open("a")
        try:
            fcntl.flock(self.lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lockfile.close()
            self.lockfile = None
            raise KVMError("Another local KVM Bridge controller owns this profile.") from None
        try:
            await self.backend.connect()
            await self._capture()
            return await self.status()
        except BaseException:
            await self._close()
            raise

    async def _capture(self, publish: bool = True) -> dict[str, Any]:
        async with self.capture_mutex:
            raw_frame = await self.backend.capture_frame()
            enriched = {
                "id": uuid.uuid4().hex[:16],
                "time": time.monotonic(),
                "wall_time": time.time(),
                "size": tuple(raw_frame["size"]),
                "raw": raw_frame["raw"],
                "ocr_words": raw_frame.get("ocr_words"),
            }
            if enriched["ocr_words"] is not None:
                self.last_preview_words = list(enriched["ocr_words"])
            if publish:
                self.frame = enriched
            return enriched

    async def preview_frame(self) -> dict[str, Any]:
        frame = await self._capture(publish=False)
        self.manual_size = frame["size"]
        return frame

    async def _extract_ocr(
        self, frame: dict[str, Any], box: list[int]
    ) -> dict[str, Any]:
        embedded = frame.get("ocr_words")
        if embedded is not None:
            lx, ty, rx, by = box
            filtered = [
                dict(w) for w in embedded
                if lx <= w["box"][0] < rx and ty <= w["box"][1] < by
            ]
            return {"words": filtered, "selection": "Candidates only; no automatic clicking or identity inference."}
        crop = frame_image(frame, box)
        res = await self._ocr_fn(crop, box[0], box[1])
        self.last_preview_words = list(res.get("words") or [])
        return res

    async def _render_frame(
        self,
        frame: dict[str, Any],
        region: list[int] | None = None,
        max_width: int = 1280,
        ocr: bool = False,
        include_image: bool = False,
        ocr_result: dict[str, Any] | None = None,
        bypass_vision_policy: bool = False,
    ) -> tuple[dict[str, Any], bytes | None]:
        box = crop_box(region, frame["size"])
        if not bypass_vision_policy:
            enforce_vision_policy(
                self.vision_policy,
                include_image=include_image,
                region=region,
                full_size=frame["size"],
            )
        frame["observed_region"] = box
        crop = frame_image(frame, box)
        meta: dict[str, Any] = {
            "frame_id": frame["id"],
            "original_size": list(frame["size"]),
            "region": box,
            "captured_at": time.strftime(
                "%Y-%m-%dT%H:%M:%S%z",
                time.localtime(frame.get("wall_time", time.time())),
            ),
            "frame_age_seconds": round(time.monotonic() - frame["time"], 2),
            "coordinate_space": "original_size pixels; use region offsets and preview scale",
            "vision_policy": self.vision_policy,
        }
        if ocr:
            meta["ocr"] = ocr_result if ocr_result is not None else await self._extract_ocr(frame, box)
        if not include_image:
            meta["image_bytes"] = 0
            return meta, None
        crop.thumbnail((max_width, 2560))
        meta["preview_size"] = list(crop.size)
        out = io.BytesIO()
        crop.save(out, format="JPEG", quality=85)
        meta["image_bytes"] = out.tell()
        return meta, out.getvalue()

    async def observe(
        self,
        region: list[int] | None = None,
        max_width: int = 1280,
        ocr: bool = True,
        include_image: bool = False,
    ) -> tuple[dict[str, Any], bytes | None]:
        self._require_agent()
        result_options("image" if include_image and not ocr else "both" if include_image else "ocr", max_width)
        async with self.mutex:
            self._require_agent()
            frame = await self._capture()
            return await self._render_frame(frame, region, max_width, ocr, include_image)

    async def shot(
        self,
        region: list[int] | None = None,
        max_width: int = 1920,
        ocr: bool = True,
        label: str | None = None,
    ) -> dict[str, Any]:
        """Save one deliberate picture to local 0600 file; bytes never enter LLM context."""
        self._require_agent()
        result_options("image", max_width)
        async with self.mutex:
            self._require_agent()
            frame = await self._capture()
            meta, data = await self._render_frame(
                frame, region, max_width, ocr, True, bypass_vision_policy=True
            )
            if data is None:
                raise KVMError("Screenshot capture produced no image.")
            self.shot_dir.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                self.shot_dir.chmod(0o700)
            digest = hashlib.sha256(data).hexdigest()
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(frame.get("wall_time", time.time())))
            target = self.shot_dir / f"{stamp}-{shot_label(label)}-{digest[:8]}.jpg"
            with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as handle:
                handle.write(data)
            return {
                **meta,
                "image_bytes": 0,
                "shot_path": str(target),
                "shot_sha256": digest,
                "shot_policy": "local 0600 file only; keep sensitive captures out of Git",
            }

    async def locate(
        self,
        text: str,
        region: list[int] | None = None,
        max_width: int = 1920,
        min_confidence: float = 80,
    ) -> dict[str, Any]:
        self._require_agent()
        if not isinstance(text, str) or not text.strip() or len(text) > 120:
            raise KVMError("Locate text needs 1..120 nonblank characters.")
        if type(min_confidence) not in (int, float) or not 0 <= min_confidence <= 100:
            raise KVMError("min_confidence must be 0..100.")
        result_options("ocr", max_width)
        async with self.mutex:
            self._require_agent()
            frame = await self._capture()
            meta, _ = await self._render_frame(frame, region, max_width, True, False)
            matches = []
            for word in meta.get("ocr", {}).get("words", []):
                if word["text"].strip() != text.strip() or word["confidence"] < min_confidence:
                    continue
                left, top, width, height = word["box"]
                matches.append({
                    "box": word["box"],
                    "confidence": word["confidence"],
                    "center": [left + width // 2, top + height // 2],
                })
            return {
                **{k: v for k, v in meta.items() if k != "ocr"},
                "text": text.strip(),
                "matches": matches,
                "unique": len(matches) == 1,
                "min_confidence": min_confidence,
                "ocr": meta.get("ocr"),
                "selection": "Candidates only; click only after context/identity is confirmed.",
            }

    async def click_text(
        self,
        text: str,
        region: list[int] | None = None,
        max_width: int = 1920,
        min_confidence: float = 80,
        button: str = "left",
        count: int = 1,
        guard_region: list[int] | None = None,
        result_mode: str = "ocr",
        result_region: list[int] | None = None,
        result_max_width: int = 1280,
    ) -> tuple[dict[str, Any], bytes | None]:
        found = await self.locate(text, region, max_width, min_confidence)
        if not found["unique"]:
            raise KVMError(
                f"Text anchor matched {len(found['matches'])} candidates; no input sent. "
                "Narrow the region or confirm the label yourself."
            )
        x, y = found["matches"][0]["center"]
        return await self.action(
            found["frame_id"],
            "click",
            x=x,
            y=y,
            button=button,
            count=count,
            guard_region=guard_region if guard_region is not None else region,
            result_region=result_region if result_region is not None else region,
            result_mode=result_mode,
            result_max_width=result_max_width,
        )

    async def wait(
        self,
        region: list[int] | None,
        condition: str = "changed",
        text: str | None = None,
        timeout: float = 30,
        interval: float = 1,
        stable_for: float = 2,
        result_mode: str = "auto",
        max_width: int = 1280,
    ) -> tuple[dict[str, Any], bytes | None]:
        if condition not in ("changed", "stable", "text"):
            raise KVMError("Condition must be changed, stable or text.")
        if result_mode == "auto":
            result_mode = "ocr"
        ocr, include_image = result_options(result_mode, max_width)
        for value, low, high in ((timeout, 1, 45), (interval, 0.25, 5), (stable_for, 0.5, 10)):
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise KVMError("Wait bounds: timeout 1..45s, interval .25..5s, stable_for .5..10s.")
        if condition == "text" and (not isinstance(text, str) or not text.strip() or len(text) > 200):
            raise KVMError("Text wait needs 1..200 nonblank characters.")
        if condition != "text" and text is not None:
            raise KVMError("text is only used with condition=text.")
        if region is None:
            raise KVMError("Select an explicit wait region; avoid clocks and unrelated animation.")
        self._require_agent()
        async with self.mutex:
            self._require_agent()
            started = time.monotonic()
            baseline = self.frame
            my_epoch = self.agent_epoch
            latest = None
            polls = 0
            status = "timeout"
            score = 0.0
            anchor = None
            last_ocr = None
            stable_since = started
            try:
                async with asyncio.timeout(timeout):
                    while True:
                        if self._sync_control_mode() != "agent" or self.agent_epoch != my_epoch:
                            status = "control_changed"
                            break
                        wake_event = self._control_wake
                        latest = await self._capture(publish=False)
                        last_ocr = None
                        polls += 1
                        if self._sync_control_mode() != "agent" or self.agent_epoch != my_epoch:
                            status = "control_changed"
                            break
                        if baseline is None:
                            baseline = latest
                        if latest["size"] != baseline["size"]:
                            status = "resolution_changed"
                            break
                        box = crop_box(region, latest["size"])
                        if condition == "text":
                            found = await self._extract_ocr(latest, box)
                            last_ocr = found
                            value_str = "".join(w["text"] for w in found["words"]).casefold()
                            matched = "".join(text.split()).casefold() in "".join(value_str.split())  # type: ignore[union-attr]
                        elif condition == "changed":
                            score = changed_fraction(baseline, latest, box)
                            matched = score > 0.005
                        else:
                            if anchor is None:
                                anchor, stable_since = latest, time.monotonic()
                            score = changed_fraction(anchor, latest, box)
                            if score > 0.005:
                                anchor, stable_since = latest, time.monotonic()
                            matched = time.monotonic() - stable_since >= stable_for
                        if matched:
                            status = "matched"
                            break
                        try:
                            await asyncio.wait_for(wake_event.wait(), timeout=interval)
                            status = "control_changed"
                            break
                        except TimeoutError:
                            pass
            except TimeoutError:
                pass
            except BaseException:
                self.frame = None
                raise
            if self._sync_control_mode() != "agent" or self.agent_epoch != my_epoch:
                status = "control_changed"
            details = {
                "status": status,
                "condition": condition,
                "polls": polls,
                "elapsed_seconds": round(time.monotonic() - started, 2),
                "changed_fraction": round(score, 5),
                "meaning": "Visual signal only; verify the target result before further input.",
            }
            if latest is None or status == "control_changed":
                self.frame = None
                return {"wait": details}, None
            self.frame = latest
            render_region = None if status == "resolution_changed" else region
            if ocr and last_ocr is None:
                try:
                    async with asyncio.timeout(max(0.001, timeout - (time.monotonic() - started))):
                        box = crop_box(render_region, latest["size"])
                        last_ocr = await self._extract_ocr(latest, box)
                except TimeoutError:
                    last_ocr = {"words": [], "status": "deadline_exceeded; observe again for OCR"}
            meta, data = await self._render_frame(
                latest, render_region, max_width, ocr, include_image, ocr_result=last_ocr
            )
            meta["wait"] = details
            return meta, data

    async def _check_action(
        self, frame_id: str, guard_region: list[int] | None = None
    ) -> tuple[tuple[int, int], dict[str, Any]]:
        if self.frame is None or self.frame["id"] != frame_id:
            raise KVMError("Unknown or consumed frame. Observe again before acting.")
        if time.monotonic() - self.frame["time"] > FRAME_TTL_SECONDS:
            raise KVMError(f"Frame is older than {int(FRAME_TTL_SECONDS)} seconds. Observe again.")
        baseline = self.frame
        original_size = baseline["size"]
        box = crop_box(
            guard_region if guard_region is not None else baseline.get("observed_region"),
            original_size,
        )
        fresh = await self._capture()
        if fresh["size"] != original_size:
            self.frame = None
            raise KVMError("Resolution changed. Observe again and locate the target.")
        if changed_fraction(baseline, fresh, box) > 0.005:
            self.frame = None
            raise KVMError("Target region changed since observation; no input sent. Observe again and verify focus.")
        hid = await self.backend.hid_status()
        if hid.get("busy") or not hid.get("connected") or not hid.get("online") or not hid.get("enabled"):
            raise KVMError("HID is not ready.")
        return original_size, hid

    async def action(self, frame_id: str, kind: str, **args: Any) -> tuple[dict[str, Any], bytes | None]:
        result_region = args.pop("result_region", None)
        result_mode = args.pop("result_mode", "ocr")
        result_max_width = args.pop("result_max_width", 1280)
        guard_region = args.pop("guard_region", None)
        result_ocr, include_image = result_options(result_mode, result_max_width)
        if kind == "text":
            args["text"] = ascii_text(args["text"])
        elif kind == "keys":
            args["keys"] = key_chord(args["keys"])
        elif kind not in ("click", "scroll", "drag"):
            raise KVMError("Unsupported action.")
        if kind in ("click", "drag") and args.get("button", "left") not in ("left", "right", "middle"):
            raise KVMError("Unsupported mouse button.")
        if kind == "click" and args.get("count", 1) not in (1, 2):
            raise KVMError("Click count must be 1 or 2.")
        if kind == "scroll" and (type(args["dy"]) is not int or not -20 <= args["dy"] <= 20 or args["dy"] == 0):
            raise KVMError("Scroll dy must be a nonzero integer from -20 to 20.")

        async with self.mutex:
            self._require_agent()
            action_epoch = self.agent_epoch
            size, hid = await self._check_action(frame_id, guard_region)
            self._require_agent_epoch(action_epoch)
            enforce_vision_policy(
                self.vision_policy,
                include_image=include_image,
                region=result_region,
                full_size=size,
            )
            if result_region is not None:
                crop_box(result_region, size)
            if kind in ("click", "scroll", "drag"):
                if not hid.get("mouse", {}).get("online") or not hid.get("mouse", {}).get("absolute"):
                    raise KVMError("This backend requires an online absolute mouse.")
                hid_point(args["x"], args["y"], size)
                if kind == "drag":
                    hid_point(args["to_x"], args["to_y"], size)
            elif not hid.get("keyboard", {}).get("online"):
                raise KVMError("Keyboard is offline.")
            if kind == "text" and hid.get("keyboard", {}).get("leds", {}).get("caps"):
                raise KVMError("Caps Lock is on. Nothing typed; correct the input state first.")

            self._require_agent_epoch(action_epoch)
            self.frame = None
            try:
                if kind == "keys":
                    await self.backend.send_shortcut(args["keys"])
                elif kind == "text":
                    await self.backend.send_text_ascii(args["text"])
                else:
                    await self.backend.send_mouse_move(args["x"], args["y"], size)
                    if kind == "scroll":
                        self._require_agent_epoch(action_epoch)
                        await self.backend.send_mouse_wheel(args["dy"])
                    elif kind == "click":
                        btn = args.get("button", "left")
                        for _ in range(args.get("count", 1)):
                            self._require_agent_epoch(action_epoch)
                            self.held_buttons.add(btn)
                            await self.backend.send_mouse_button(btn, True)
                            await asyncio.sleep(0.03)
                            await self.backend.send_mouse_button(btn, False)
                            self.held_buttons.discard(btn)
                            await asyncio.sleep(0.04)
                    elif kind == "drag":
                        btn = args.get("button", "left")
                        self._require_agent_epoch(action_epoch)
                        self.held_buttons.add(btn)
                        await self.backend.send_mouse_button(btn, True)
                        for i in range(1, 13):
                            self._require_agent_epoch(action_epoch)
                            nx = round(args["x"] + (args["to_x"] - args["x"]) * i / 12)
                            ny = round(args["y"] + (args["to_y"] - args["y"]) * i / 12)
                            await self.backend.send_mouse_move(nx, ny, size)
                        await self.backend.send_mouse_button(btn, False)
                        self.held_buttons.discard(btn)
            finally:
                await self._release_inputs_best_effort()
            await asyncio.sleep(0.15)
            fresh = await self._capture()
            return await self._render_frame(
                fresh,
                region=result_region,
                max_width=result_max_width,
                ocr=result_ocr,
                include_image=include_image,
            )

    async def _release_inputs_best_effort(self) -> None:
        for k in list(self.held_keys):
            with contextlib.suppress(Exception):
                await asyncio.shield(self.backend.send_key(k, False))
                self.held_keys.discard(k)
        for b in list(self.held_buttons):
            with contextlib.suppress(Exception):
                await asyncio.shield(self.backend.send_mouse_button(b, False))
                self.held_buttons.discard(b)

    async def _release_inputs(self) -> None:
        failures: list[str] = []
        for k in list(self.held_keys):
            try:
                await self.backend.send_key(k, False)
                self.held_keys.discard(k)
            except Exception:
                failures.append(k)
        for b in list(self.held_buttons):
            try:
                await self.backend.send_mouse_button(b, False)
                self.held_buttons.discard(b)
            except Exception:
                failures.append(b)
        if failures:
            raise KVMError("Could not confirm input release; disconnect before changing controller.")

    async def manual_input(self, owner: str | None, sequence: int, event: dict[str, Any]) -> dict[str, Any]:
        async with self.mutex:
            if self.local_status()["control_mode"] != "manual" or not owner or owner != self.manual_owner:
                raise KVMError("Manual control is not owned by this window.")
            if type(sequence) is not int or sequence <= self.manual_sequence:
                raise KVMError("Stale manual input; never replay input after a transport failure.")
            kind = event.get("kind")
            if kind == "key":
                key = event.get("key")
                if key not in SUPPORTED_KEY_CODES or type(event.get("down")) is not bool:
                    raise KVMError("Unsupported manual key event.")
            elif kind in ("move", "button", "wheel"):
                size = event.get("size")
                if (
                    not isinstance(size, list)
                    or len(size) != 2
                    or any(type(v) is not int for v in size)
                    or not self.manual_size
                    or tuple(size) != tuple(self.manual_size)
                ):
                    raise KVMError("Remote resolution changed; obtain a fresh preview before input.")
                hid_point(event.get("x"), event.get("y"), tuple(size))
                if kind == "button" and (
                    event.get("button") not in ("left", "right", "middle")
                    or type(event.get("down")) is not bool
                ):
                    raise KVMError("Unsupported manual mouse button.")
                if kind == "wheel" and (type(event.get("dy")) is not int or not -20 <= event["dy"] <= 20):
                    raise KVMError("Invalid wheel delta.")
            else:
                raise KVMError("Unsupported manual input.")

            if not self.backend.is_connected():
                raise KVMError("Device is disconnected.")
            hid = await self.backend.hid_status()
            if not hid.get("online") or not hid.get("enabled") or not hid.get("connected") or hid.get("busy"):
                raise KVMError("HID is not ready.")
            if kind != "key" and not hid.get("mouse", {}).get("absolute"):
                raise KVMError("Manual pointer requires absolute mouse mode.")

            self.manual_sequence = sequence
            self.manual_seen = time.monotonic()
            try:
                if kind == "key":
                    if event["down"]:
                        self.held_keys.add(key)
                        self.recorder.record_key_press(key_code=key)
                    await self.backend.send_key(key, event["down"])
                    if not event["down"]:
                        self.held_keys.discard(key)
                else:
                    x, y = int(event["x"]), int(event["y"])
                    sz = (int(size[0]), int(size[1]))  # type: ignore[index]
                    await self.backend.send_mouse_move(x, y, sz)
                    if kind == "button":
                        btn = str(event["button"])
                        if event["down"]:
                            self.held_buttons.add(btn)
                            # Capture sanitized teaching-tap step when recording is enabled
                            if self.recorder.enabled and btn == "left":
                                words = list(self.last_preview_words)
                                if not words:
                                    with contextlib.suppress(Exception):
                                        snap = await self._capture(publish=False)
                                        ocr_res = await self._extract_ocr(
                                            snap, [0, 0, sz[0], sz[1]]
                                        )
                                        words = list(ocr_res.get("words") or [])
                                self.recorder.record_click(
                                    x=x,
                                    y=y,
                                    button=btn,
                                    count=int(event.get("count", 1)),
                                    frame_size=sz,
                                    words=words,
                                )
                        await self.backend.send_mouse_button(btn, event["down"])
                        if not event["down"]:
                            self.held_buttons.discard(btn)
                    elif kind == "wheel":
                        dy = int(event["dy"])
                        self.recorder.record_scroll(dy=dy, x=x, y=y, frame_size=sz)
                        await self.backend.send_mouse_wheel(dy)
            except BaseException:
                self._set_control_mode("paused")
                self.manual_owner = None
                await self._release_inputs_best_effort()
                raise
            return {"accepted": True, "sequence": sequence}

    async def manual_heartbeat(self, owner: str | None) -> dict[str, Any]:
        if self.control_mode != "manual" or owner != self.manual_owner or not owner:
            raise KVMError("Manual session ended.")
        self.manual_seen = time.monotonic()
        return {"alive": True}

    async def manual_release(self, owner: str | None) -> dict[str, Any]:
        async with self.mutex:
            if not owner or owner != self.manual_owner:
                raise KVMError("Manual session ended.")
            await self._release_inputs()
            return {"released": True}

    async def expire_manual(self) -> None:
        if self.manual_owner and time.monotonic() - self.manual_seen > 3:
            await self.human_control("pause")

    async def _close(self) -> dict[str, Any]:
        failures = await self.backend.disconnect()
        self.frame = None
        self.manual_owner = None
        self.manual_size = None
        self.held_buttons.clear()
        self.held_keys.clear()
        if self.lockfile:
            self.lockfile.close()
            self.lockfile = None
        return {"connected": False, "release_unconfirmed": failures}

    async def disconnect(self) -> dict[str, Any]:
        async with self.mutex:
            return await self._close()
