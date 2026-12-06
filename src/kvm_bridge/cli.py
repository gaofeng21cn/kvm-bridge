"""User-friendly CLI for KVM Bridge profile setup, health check, and gateway launch."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import shutil
import sys

from kvm_bridge.gateway import ensure_service, healthy, serve
from kvm_bridge.profile import SUPPORTED_BACKENDS, init_profile, resolve_profile


def _cmd_init(args: argparse.Namespace) -> int:
    dest = init_profile(
        Path(args.profile) if args.profile else None,
        backend=args.backend,
        device_name=args.name,
        host=args.host,
        port=args.port,
        vision_policy=args.vision_policy,
        overwrite=args.overwrite,
    )
    print(json.dumps({
        "initialized": True,
        "profile": str(dest),
        "backend": args.backend,
        "vision_policy": args.vision_policy,
        "next_step": f"Run `kvm-bridge doctor --profile {dest}` or connect via MCP.",
    }, ensure_ascii=False, indent=2))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    profile = resolve_profile(args.profile)
    exists = profile.is_file()
    cfg = json.loads(profile.read_text(encoding="utf-8")) if exists else {}
    live = asyncio.run(healthy(profile)) if exists else None
    tesseract_bin = shutil.which("tesseract") or (
        "/opt/homebrew/bin/tesseract" if Path("/opt/homebrew/bin/tesseract").is_file() else None
    )
    report = {
        "profile": str(profile),
        "profile_exists": exists,
        "backend": cfg.get("backend"),
        "vision_policy": cfg.get("vision_policy"),
        "tesseract_available": bool(tesseract_bin),
        "gateway_running": live is not None,
        "gateway_status": live[1] if live else None,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if exists else 1


def _cmd_serve(args: argparse.Namespace) -> int:
    target = resolve_profile(args.profile)
    if args.ensure:
        desc = asyncio.run(ensure_service(target))
        print(json.dumps({"origin": desc["origin"], "pid": desc["pid"]}, indent=2))
        return 0
    asyncio.run(serve(target))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kvm-bridge", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a device or VM profile (supports mock for zero-hardware start)")
    p_init.add_argument("--profile", help="Explicit absolute path for device.json")
    p_init.add_argument("--backend", choices=SUPPORTED_BACKENDS, default="mock")
    p_init.add_argument("--name", help="Display name for the remote workstation")
    p_init.add_argument("--host", help="Device host or HTTPS URL (for glkvm/pikvm/jetkvm/nanokvm/vnc)")
    p_init.add_argument("--port", type=int, help="TCP port (default 5900 for vnc)")
    p_init.add_argument(
        "--vision-policy",
        choices=("ocr_only", "cropped_region_only", "unrestricted"),
        default="ocr_only",
    )
    p_init.add_argument("--overwrite", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_doc = sub.add_parser("doctor", help="Inspect profile, local OCR availability, and live gateway state")
    p_doc.add_argument("--profile")
    p_doc.set_defaults(func=_cmd_doctor)

    p_srv = sub.add_parser("serve", help="Run or ensure the shared 127.0.0.1 control gateway")
    p_srv.add_argument("--profile")
    p_srv.add_argument("--ensure", action="store_true")
    p_srv.set_defaults(func=_cmd_serve)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as err:
        print(f"kvm-bridge error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
