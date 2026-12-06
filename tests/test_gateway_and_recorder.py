"""Tests for shared Gateway single-writer lease, human takeover, and Teaching-Tap Recorder."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import aiohttp
import pytest

from kvm_bridge.controller import KVMController
from kvm_bridge.errors import KVMError
from kvm_bridge.gateway import Gateway
from kvm_bridge.profile import init_profile, resolve_profile


@pytest.mark.asyncio
async def test_gateway_lease_renewal_human_takeover_and_teaching_recorder(tmp_path: Path) -> None:
    profile = init_profile(tmp_path / "device.json", backend="mock")
    ctrl = KVMController(profile)
    gw = Gateway(ctrl)
    await gw.start()
    try:
        assert gw.origin is not None
        headers = {"Authorization": f"Bearer {gw.token}", "Origin": gw.origin}
        owner_a = "a" * 32
        owner_b = "b" * 32

        async with aiohttp.ClientSession() as http:
            # Acquire lease for owner A and connect
            async with http.post(f"{gw.origin}/api/rpc", headers=headers, json={"method": "agent_acquire", "owner": owner_a}) as r:
                assert r.status == 200
            async with http.post(f"{gw.origin}/api/rpc", headers=headers, json={"method": "connect", "owner": owner_a}) as r:
                assert r.status == 200

            # Owner B is blocked while Owner A holds active lease
            async with http.post(f"{gw.origin}/api/rpc", headers=headers, json={"method": "agent_acquire", "owner": owner_b}) as r:
                assert r.status == 409

            # Enable Teaching-Tap recording via HTTP API
            async with http.post(f"{gw.origin}/api/recorder/toggle", headers=headers, json={"enabled": True}) as r:
                assert r.status == 200
                assert (await r.json())["recording_enabled"] is True

            # Human switches to manual mode, invalidating Agent lease, and clicks "Results" (at ~180, 80) + types text
            async with http.post(f"{gw.origin}/api/native/manual", headers=headers, json={}) as r:
                assert r.status == 200
                manual_session = (await r.json())["manual_session"]

            # Fetch one preview frame to lock manual_size (1280x720)
            async with http.get(f"{gw.origin}/api/frame", headers={"Authorization": f"Bearer {gw.token}"}) as r:
                assert r.status == 200

            async with http.post(
                f"{gw.origin}/api/native/input",
                headers=headers,
                json={
                    "session": manual_session,
                    "sequence": 1,
                    "event": {"kind": "button", "x": 180, "y": 80, "size": [1280, 720], "button": "left", "down": True},
                },
            ) as r:
                assert r.status == 200
            async with http.post(
                f"{gw.origin}/api/native/input",
                headers=headers,
                json={
                    "session": manual_session,
                    "sequence": 2,
                    "event": {"kind": "button", "x": 180, "y": 80, "size": [1280, 720], "button": "left", "down": False},
                },
            ) as r:
                assert r.status == 200

            # Simulate human typing sensitive text: characters must NOT appear in recorded events!
            for idx, key in enumerate(("KeyS", "KeyE", "KeyC", "KeyR", "KeyE", "KeyT"), start=3):
                async with http.post(
                    f"{gw.origin}/api/native/input",
                    headers=headers,
                    json={"session": manual_session, "sequence": idx, "event": {"kind": "key", "key": key, "down": True}},
                ) as r:
                    assert r.status == 200

            # Read recorded events: click matched OCR label "Results", keystrokes collapsed into parameterized draft_text
            async with http.get(f"{gw.origin}/api/recorder/events", headers={"Authorization": f"Bearer {gw.token}"}) as r:
                assert r.status == 200
                rec = await r.json()
                events = rec["events"]
                assert len(events) == 2
                assert events[0]["action"] == "click"
                assert events[0]["target"] == "Results"
                assert events[1]["action"] == "input_text"
                assert events[1]["text_param"] == "draft_text"
                assert "SECRET" not in json.dumps(events)

            # Owner A cannot act until human explicitly resumes Agent control
            async with http.post(f"{gw.origin}/api/rpc", headers=headers, json={"method": "connect", "owner": owner_a}) as r:
                assert r.status == 409
    finally:
        await ctrl.disconnect()
        await gw.close()


def test_profile_resolution_and_app_contribution_contract(tmp_path: Path) -> None:
    p = resolve_profile(env={"CODEX_HOME": str(tmp_path)})
    assert p == tmp_path / "kvm-bridge/device.json"
    init_profile(p, backend="mock")

    req = {
        "schema_version": "opl-package-app-contribution-request.v1",
        "package_id": "kvm-bridge",
        "operation": "read",
        "ref": "kvm-bridge.v1#status",
    }
    repo_root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        ["python3", str(repo_root / "app_contribution.py")],
        input=json.dumps(req),
        text=True,
        capture_output=True,
        env={"KVM_BRIDGE_PROFILE": str(p), "PATH": "/usr/bin:/bin:/opt/homebrew/bin"},
        check=True,
    )
    resp = json.loads(proc.stdout)
    assert resp["ok"] is True
    assert resp["result"]["state"] == "ready"
