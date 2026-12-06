#!/usr/bin/env python3
"""Read-only OPL contribution projection of KVM Bridge gateway and installation state."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kvm_bridge.profile import resolve_profile  # noqa: E402

REQUEST_SCHEMA = "opl-package-app-contribution-request.v1"
RESPONSE_SCHEMA = "opl-package-app-contribution-response.v1"
REF = "kvm-bridge.v1#status"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_live_state(profile: Path) -> dict:
    unavailable = {"status": "unavailable", "freshness": "unavailable"}
    if not profile.is_file():
        return {**unavailable, "reason": "profile_not_found"}
    descriptor_path = profile.with_suffix(".service.json")
    try:
        info = descriptor_path.stat()
        if hasattr(os, "getuid") and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
            return {**unavailable, "reason": "unsafe_service_descriptor"}
        descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
        address = urlsplit(descriptor["origin"])
        if (
            address.scheme != "http"
            or address.hostname != "127.0.0.1"
            or not address.port
            or address.path
            or address.query
            or address.fragment
            or address.username
            or address.password
        ):
            return {**unavailable, "reason": "invalid_service_descriptor"}
        token = descriptor["token"]
        if not isinstance(token, str) or not token or "\r" in token or "\n" in token:
            return {**unavailable, "reason": "invalid_service_descriptor"}
        request = Request(descriptor["origin"] + "/api/status", headers={"Authorization": "Bearer " + token})
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=2) as response:
            body = response.read(65537)
            if len(body) > 65536:
                return {**unavailable, "reason": "invalid_gateway_response"}
            current = json.loads(body)
        if current.get("status_schema") not in {"kvm-bridge.gateway-status.v1", "glkvm.gateway-status.v1"}:
            return {**unavailable, "reason": "runtime_upgrade_required"}
        observed = datetime.fromisoformat(current["observed_at"])
        age_ms = (datetime.now(timezone.utc) - observed).total_seconds() * 1000
        if age_ms < -1000 or age_ms > 5000:
            return {"status": "stale", "freshness": "stale", "reason": "stale_gateway_response"}
        mode = current["control_mode"]
        owner = current["control_owner"]
        if (
            not isinstance(current["connected"], bool)
            or mode not in {"agent", "paused", "manual", "handoff"}
            or owner not in {"agent", "manual", "paused", "external_handoff", "none"}
        ):
            return {**unavailable, "reason": "invalid_gateway_response"}
        return {
            "status": "ready",
            "freshness": "fresh",
            "authority": "kvm-bridge.gateway",
            **{
                key: current.get(key)
                for key in (
                    "connected", "backend", "transport", "vision_policy",
                    "runtime_revision", "control_mode", "control_owner", "agent_lease_active",
                    "action_in_progress", "observed_at", "frame_age_ms", "recorder",
                )
            },
            "freshness_scope": "gateway_local_state",
            "max_age_ms": 5000,
        }
    except FileNotFoundError:
        return {**unavailable, "reason": "service_not_running"}
    except HTTPError:
        return {**unavailable, "reason": "service_access_rejected"}
    except (URLError, OSError, TimeoutError):
        return {**unavailable, "reason": "service_unreachable"}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {**unavailable, "reason": "invalid_gateway_response"}


def read_status(profile: Path) -> dict:
    receipt_path = profile.parent / "installation.json"
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if profile.is_file() else {}
        if not isinstance(receipt, dict):
            receipt = {}
    except (OSError, ValueError):
        receipt = {}
    live = read_live_state(profile)
    summary = ("已连接" if live.get("connected") else "未连接") if live["status"] == "ready" else "实时状态不可用"
    return {
        "state": "ready",
        "data": {
            "items": [
                {
                    "id": "kvm-bridge",
                    "title": "KVM Bridge 安装与档案状态",
                    "summary": "已检测到本机设备档案" if profile.is_file() else "尚未初始化本机设备档案",
                    "status": "ready" if profile.is_file() else "unavailable",
                    "runtime_revision": receipt.get("runtime_revision"),
                    "mcp": receipt.get("mcp", "kvm-bridge"),
                },
                {
                    "id": "kvm-bridge.live",
                    "title": "KVM Bridge 当前连接与租约",
                    "summary": summary,
                    **live,
                    "control_boundary": "Read-only local gateway state; use KVM Bridge console or MCP tools for control.",
                },
            ]
        },
    }


def main() -> int:
    request = json.load(sys.stdin)
    if (
        not isinstance(request, dict)
        or request.get("schema_version") != REQUEST_SCHEMA
        or request.get("operation") != "read"
        or request.get("ref") != REF
    ):
        raise ValueError("unsupported app contribution request")
    if request.get("package_id", "kvm-bridge") != "kvm-bridge":
        raise ValueError("app contribution request package_id does not match kvm-bridge")
    try:
        result = read_status(resolve_profile())
    except ValueError:
        result = {"state": "unavailable", "reason": "invalid_profile"}
    json.dump(
        {"schema_version": RESPONSE_SCHEMA, "ok": True, "ref": REF, "operation": "read", "result": result},
        sys.stdout,
        ensure_ascii=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
