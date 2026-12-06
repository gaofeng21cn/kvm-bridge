"""Locate and initialize device owner profiles without hardcoding machine paths."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SUPPORTED_BACKENDS = ("mock", "glkvm", "pikvm", "jetkvm", "nanokvm", "tinypilot", "vnc")


def default_profile_path(
    *,
    env: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Resolve the default profile location for the current user or isolated carrier."""
    environ = os.environ if env is None else env
    user_home = (home or Path.home()).expanduser()
    if not user_home.is_absolute():
        raise ValueError("Home directory must be an absolute path.")

    if "CODEX_HOME" in environ:
        codex_root = environ["CODEX_HOME"].strip()
        if not codex_root or not Path(codex_root).expanduser().is_absolute():
            raise ValueError("CODEX_HOME must be an absolute directory.")
        return Path(os.path.normpath(Path(codex_root).expanduser() / "kvm-bridge/device.json"))

    xdg_config = environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg_config:
        cfg_root = Path(xdg_config).expanduser()
        if not cfg_root.is_absolute():
            raise ValueError("XDG_CONFIG_HOME must be an absolute directory.")
        return Path(os.path.normpath(cfg_root / "kvm-bridge/device.json"))

    return Path(os.path.normpath(user_home / ".config/kvm-bridge/device.json"))


def resolve_profile(
    explicit: str | Path | None = None,
    *,
    env: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Select one explicit or configured profile; invalid overrides never fall back."""
    environ = os.environ if env is None else env
    if explicit is not None:
        raw = str(explicit)
    elif "KVM_BRIDGE_PROFILE" in environ:
        raw = environ["KVM_BRIDGE_PROFILE"]
    elif "GLKVM_PROFILE" in environ:
        # Backward-compatible environment variable alias
        raw = environ["GLKVM_PROFILE"]
    else:
        return default_profile_path(env=environ, home=home)

    if not raw.strip():
        raise ValueError("KVM profile must be a non-empty absolute file path.")
    user_home = (home or Path.home()).expanduser()
    if raw == "~":
        expanded = user_home
    elif raw.startswith("~/"):
        expanded = user_home / raw[2:]
    else:
        expanded = Path(raw)
    if not expanded.is_absolute():
        raise ValueError("KVM profile must be an absolute file path.")
    return Path(os.path.normpath(expanded))


def require_profile(profile: Path) -> Path:
    if not profile.is_file():
        raise FileNotFoundError(
            f"Selected KVM profile is missing ({profile}). "
            "Run `kvm-bridge init --backend mock` (or `--backend pikvm|glkvm|vnc`) first."
        )
    return profile


def build_profile_template(
    backend: str = "mock",
    *,
    device_name: str | None = None,
    host: str | None = None,
    port: int | None = None,
    vision_policy: str = "ocr_only",
) -> dict[str, Any]:
    if backend not in SUPPORTED_BACKENDS:
        raise ValueError(f"Unsupported backend {backend!r}; choose from {', '.join(SUPPORTED_BACKENDS)}")
    if vision_policy not in {"ocr_only", "cropped_region_only", "unrestricted"}:
        raise ValueError("vision_policy must be ocr_only, cropped_region_only, or unrestricted")

    base: dict[str, Any] = {
        "schema_version": "kvm-bridge.profile.v1",
        "backend": backend,
        "device_name": device_name or f"{backend.upper()}-Workstation",
        "device_id": f"{backend}-local-01",
        "vision_policy": vision_policy,
    }
    if backend == "mock":
        base["resolution"] = [1280, 720]
    elif backend == "glkvm":
        base.update({
            "transport": "direct" if host else "cloud",
            "host": host or "kvm-example.local",
            "device_serial": "REPLACE_WITH_ENROLLED_SERIAL",
            "certificate_sha256": "0" * 64,
            "credential_source": "~/.config/glkvm-app/session.json",
        })
    elif backend in {"pikvm", "jetkvm", "nanokvm", "tinypilot"}:
        base.update({
            "transport": "direct",
            "base_url": host or "https://pikvm-example.local",
            "verify_tls": True,
            "username_env": "KVM_BRIDGE_USER",
            "password_env": "KVM_BRIDGE_PASSWORD",
            "auth_token_env": "KVM_BRIDGE_TOKEN",
        })
    elif backend == "vnc":
        base.update({
            "transport": "direct",
            "host": host or "127.0.0.1",
            "port": int(port or 5900),
            "password_env": "KVM_BRIDGE_VNC_PASSWORD",
        })
    return base


def init_profile(
    target: Path | None = None,
    *,
    backend: str = "mock",
    device_name: str | None = None,
    host: str | None = None,
    port: int | None = None,
    vision_policy: str = "ocr_only",
    overwrite: bool = False,
) -> Path:
    dest = resolve_profile(target) if target is not None else default_profile_path()
    if dest.exists() and not overwrite:
        raise FileExistsError(f"Profile already exists at {dest}; pass --overwrite to replace it.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        dest.parent.chmod(0o700)
    payload = build_profile_template(
        backend,
        device_name=device_name,
        host=host,
        port=port,
        vision_policy=vision_policy,
    )
    tmp = dest.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    tmp.replace(dest)
    return dest
