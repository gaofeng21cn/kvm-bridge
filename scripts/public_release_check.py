#!/usr/bin/env python3
"""Check tracked text and reachable Git history for disclosure risks."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
_FORBIDDEN_DIRS = {".venv", "__pycache__", ".pytest_cache", "dist", "coverage", "node_modules"}
_FORBIDDEN_SUFFIXES = (".egg-info", ".pyc", ".pyo")
_EXCLUDED_ROOTS = {".git", ".worktrees", "worktrees"}
_RULES = {
    "GitHub credential": re.compile(r"gh[pousr]_[\w-]{20,}|github_pat_[\w-]{20,}"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "secret value in configuration": re.compile(
        r"""(?i)["']?(?:password|client_secret|access_token|api_key)["']?\s*[:=]\s*["'][^"'\s<>]{12,}["']"""
    ),
    "private IPv4 address": re.compile(
        r"\b(?:10\.(?:\d{1,3}\.){2}|192\.168\.\d{1,3}\.|"
        r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.)\d{1,3}\b"
    ),
    "personal workspace path": re.compile(r"/(?:Users|home)/(?!example|demo|user\b)[\w.-]+/|[A-Za-z]:\\Users\\(?!example|demo|user\b)[^\\]+\\"),
    "private package reference": re.compile(r"ghcr\.io/[^/\s]+/[^/\s]+-private-packages/", re.I),
    "hospital HIS vendor or product name": re.compile(
        r"\u4e1c\u8f6f|\u536b\u5b81\u5065\u5eb7|\u521b\u4e1a\u6167\u5eb7|\u5609\u548c\u7f8e\u5eb7|\u4e1c\u534e\u533b\u4e3a|\x52\x65\x61\x6c\x4f\x6e\x65|\x57\x69\x6e\x6e\x69\x6e\x67\x48\x49\x53"
    ),
    "enrolled device serial": re.compile(
        r"""(?i)["'](?:device_serial|hardware_serial)["']\s*:\s*["']"""
        r"(?!REPLACE_|DEMO|EXAMPLE|SYNTH|MOCK|TEST)[A-Z0-9][A-Z0-9_-]{7,}"
    ),
    "enrolled KVM hardware hostname": re.compile(
        r"\bGL-RM10-(?!demo\b|example\b|synth\b)[A-Za-z0-9_-]+\b"
    ),
}
_PRIVATE_PATH = re.compile(
    r"(?:^|/)(?:\.env(?:\.[^/]+)?|credentials|secrets|patients?|captures|logs|"
    r"site-local|site-profiles-local|private-site|site-evidence|ui-qualification|"
    r"site-profile[^/]*\.json|[^/]+-site-profile\.json)(?:/|$)|"
    r"\.(?:local\.json|sqlite3?|db|p12|pfx|key)$",
    re.I,
)


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, stdout=subprocess.PIPE).stdout


def _reviewed_binary_paths() -> set[str]:
    policy_path = ROOT / "contracts" / "disclosure_policy.json"
    if not policy_path.is_file():
        return set()
    data = json.loads(policy_path.read_text(encoding="utf-8"))
    return set(data.get("reviewed_binary_paths", ()))


def _check_file(path: str, data: bytes, reviewed_images: set[str]) -> list[str]:
    if _PRIVATE_PATH.search(path):
        return [f"{path}: private file path"]
    if path.endswith(_FORBIDDEN_SUFFIXES) or any(p in _FORBIDDEN_DIRS for p in Path(path).parts):
        return [f"{path}: cache or install byproduct tracked in Git"]
    if path in reviewed_images and (data.startswith(b"\x89PNG\r\n\x1a\n") or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")):
        return []
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        return [f"{path}: binary asset requires review"]
    if "\0" in source:
        return [f"{path}: binary asset requires review"]
    return [
        f"{path}:{line_number}: {rule}"
        for line_number, line in enumerate(source.splitlines(), 1)
        for rule, pattern in _RULES.items()
        if pattern.search(line)
    ]


def _clean_local_caches() -> None:
    for current_root, dirs, files in os.walk(ROOT, topdown=False):
        rel_root = Path(current_root).relative_to(ROOT)
        if rel_root.parts and rel_root.parts[0] in _EXCLUDED_ROOTS:
            continue
        for name in files:
            if name.endswith((".pyc", ".pyo")):
                (Path(current_root) / name).unlink(missing_ok=True)
        for name in dirs:
            if name in {"__pycache__", ".pytest_cache"}:
                shutil.rmtree(Path(current_root) / name, ignore_errors=True)


def run_check(*, strict_worktree_caches: bool = False, clean_caches: bool = False) -> int:
    if clean_caches:
        _clean_local_caches()
    if strict_worktree_caches:
        byproducts: list[str] = []
        for current_root, dirs, files in os.walk(ROOT):
            rel_root = Path(current_root).relative_to(ROOT)
            if rel_root.parts and rel_root.parts[0] in _EXCLUDED_ROOTS:
                dirs[:] = []
                continue
            kept_dirs: list[str] = []
            for name in dirs:
                if name in _EXCLUDED_ROOTS:
                    continue
                rel = (rel_root / name).as_posix() if rel_root != Path(".") else name
                if name in _FORBIDDEN_DIRS or name.endswith(_FORBIDDEN_SUFFIXES):
                    byproducts.append(rel)
                    continue
                kept_dirs.append(name)
            dirs[:] = kept_dirs
            for name in files:
                if name.endswith(_FORBIDDEN_SUFFIXES):
                    rel = (rel_root / name).as_posix() if rel_root != Path(".") else name
                    byproducts.append(rel)
        if byproducts:
            for item in sorted(byproducts):
                print(f"{item}: cache or install byproduct present", file=sys.stderr)
            return 3

    reviewed_images = _reviewed_binary_paths()
    findings: set[str] = set()
    for relative in filter(None, _git("ls-files", "--cached", "--others", "--exclude-standard", "-z").decode().split("\0")):
        path = ROOT / relative
        if path.is_symlink() or not path.is_file():
            findings.add(f"{relative}: expected a regular source file")
        else:
            findings.update(_check_file(relative, path.read_bytes(), reviewed_images))

    seen: set[tuple[str, str]] = set()
    for commit in _git("rev-list", "--all").decode().splitlines():
        for entry in filter(None, _git("ls-tree", "-rz", commit).decode().split("\0")):
            meta, path = entry.split("\t", 1)
            mode, _, object_id = meta.split()
            if (object_id, path) in seen:
                continue
            seen.add((object_id, path))
            if mode in {"100644", "100755"}:
                errors = _check_file(path, _git("cat-file", "blob", object_id), reviewed_images)
            else:
                errors = [f"{path}: expected a regular source file"]
            findings.update(f"{commit[:12]} {error}" for error in errors)

    if findings:
        for finding in sorted(findings):
            print(finding, file=sys.stderr)
        return 1
    print("Disclosure pattern check passed for tracked files and reachable Git history.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict-worktree-caches", action="store_true",
                        help="Also fail if untracked local .pytest_cache/__pycache__/.venv exist")
    parser.add_argument("--clean-caches", action="store_true",
                        help="Remove local __pycache__ and .pytest_cache before checking")
    args = parser.parse_args(argv)
    return run_check(strict_worktree_caches=args.strict_worktree_caches, clean_caches=args.clean_caches)


if __name__ == "__main__":
    raise SystemExit(main())
