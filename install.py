#!/usr/bin/env python3
"""Install KVM Bridge runtime and skill into the active local carrier."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kvm_bridge.profile import init_profile, require_profile, resolve_profile  # noqa: E402


def _compute_revision(source_root: Path) -> str:
    digest = hashlib.sha256()
    for rel in sorted(p.relative_to(source_root).as_posix() for p in (source_root / "src").rglob("*.py")):
        digest.update(rel.encode("utf-8"))
        digest.update((source_root / rel).read_bytes())
    return digest.hexdigest()[:16]


def main(argv: list[str] | None = None) -> int:
    source = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="Explicit absolute path to device.json")
    parser.add_argument("--init-mock", action="store_true", help="Create a mock profile automatically if missing")
    parser.add_argument("--skip-codex-mcp", action="store_true", help="Install runtime only without running codex mcp add")
    args = parser.parse_args(argv)

    profile = resolve_profile(args.profile)
    if args.init_mock and not profile.exists():
        init_profile(profile, backend="mock")
    require_profile(profile)

    owner = profile.parent
    runtime = owner / "runtime"
    lease = profile.with_suffix(".lock").open("a")
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Disconnect the active KVM session before installing.")

    service_file = profile.with_suffix(".service.json")
    if service_file.exists():
        d = json.loads(service_file.read_text(encoding="utf-8"))
        origin = urlsplit(d["origin"])
        if origin.scheme == "http" and origin.hostname == "127.0.0.1" and origin.port:
            req = urllib.request.Request(
                d["origin"] + "/api/shutdown",
                data=b"{}",
                headers={
                    "Authorization": "Bearer " + d["token"],
                    "Origin": d["origin"],
                    "Content-Type": "application/json",
                },
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(req, timeout=5) as resp:
                    if resp.status != 200:
                        raise SystemExit("Shared service did not stop.")
            except urllib.error.HTTPError:
                raise SystemExit("Disconnect the native console before installing.")
            except urllib.error.URLError:
                pass

    service_lease = profile.with_suffix(".service.lock").open("a")
    for attempt in range(50):
        try:
            fcntl.flock(service_lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if attempt == 49:
                raise SystemExit("Shared service is still running; no files replaced.")
            time.sleep(0.1)

    runtime.mkdir(parents=True, exist_ok=True)
    for top in ("pyproject.toml", "server.py", "app_contribution.py", "opl-package.json"):
        if (source / top).is_file():
            shutil.copy2(source / top, runtime / top)
    if (source / "uv.lock").is_file():
        shutil.copy2(source / "uv.lock", runtime / "uv.lock")
    shutil.copytree(source / "src", runtime / "src", dirs_exist_ok=True)

    revision = _compute_revision(source)
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is required to install runtime dependencies.")
    sync_cmd = [uv, "sync", "--project", str(runtime), "--no-dev"]
    if (runtime / "uv.lock").is_file():
        sync_cmd.append("--locked")
    subprocess.run(sync_cmd, check=True)

    python_bin = runtime / ".venv/bin/python"
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
    skill_target = codex_home / "skills/kvm-control"
    if not args.skip_codex_mcp:
        codex = shutil.which("codex")
        if codex:
            skill_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source / "skills/kvm-control", skill_target, dirs_exist_ok=True)
            subprocess.run(
                [
                    codex, "mcp", "add", "kvm-bridge",
                    "--env", f"KVM_BRIDGE_PROFILE={profile}",
                    "--env", f"KVM_BRIDGE_RUNTIME_REV={revision}",
                    "--", str(python_bin), str(runtime / "server.py"),
                ],
                check=False,
            )

    receipt = {
        "package_id": "kvm-bridge",
        "runtime": str(runtime),
        "profile": str(profile),
        "mcp": "kvm-bridge",
        "runtime_revision": revision,
        "credential_values_copied": False,
    }
    (owner / "installation.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
