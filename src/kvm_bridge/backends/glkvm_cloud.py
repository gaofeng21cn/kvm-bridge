"""GLKVM App cloud relay session discovery for an already enrolled device."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import shutil
import struct
import tempfile
import time
from urllib.parse import parse_qs, urljoin, urlsplit

import aiohttp
from chromium_reader.leveldb import KeyState, RawLevelDb, Record

from kvm_bridge.errors import CloudAccessError

_TOKEN_KEY = b"_file://\x00\x01TOKEN"
_CLOUD_API = "https://api.glkvm.cn/sdwan/m-kvm"
_REMOTE_HOST = re.compile(r"[a-z0-9-]+\.r[0-9]+\.glkvm\.cn\Z")


def _read_leveldb_value(source: Path, key: bytes) -> bytes:
    if not source.is_dir():
        raise CloudAccessError("GLKVM App account storage was not found.")
    with tempfile.TemporaryDirectory(prefix="kvm-bridge-account-") as directory:
        copy = Path(directory) / "leveldb"
        try:
            shutil.copytree(source, copy, ignore=shutil.ignore_patterns("LOCK"))
            current = copy / "CURRENT"
            if not current.is_file():
                raise CloudAccessError("GLKVM App account storage could not be read.")
            manifest_name = current.read_text(encoding="ascii").strip()
            if (
                not manifest_name
                or "/" in manifest_name
                or "\\" in manifest_name
                or not (copy / manifest_name).is_file()
            ):
                raise CloudAccessError("GLKVM App account storage could not be read.")
            latest: Record | None = None
            with RawLevelDb(copy) as db:
                for record in db.iterate_records_raw():
                    if record.user_key != key:
                        continue
                    if latest is None or record.seq > latest.seq:
                        latest = record
        except CloudAccessError:
            raise
        except (OSError, ValueError, struct.error, IndexError, UnicodeDecodeError) as error:
            raise CloudAccessError("GLKVM App account storage could not be read.") from error
    if latest is None or latest.state != KeyState.LIVE:
        raise CloudAccessError("GLKVM App account session is missing; sign in through the App.")
    return latest.value


def parse_account_record(raw: bytes, now_ms: int | None = None) -> str:
    if not raw.startswith(b"\x01"):
        raise CloudAccessError("GLKVM App account session has an invalid format.")
    try:
        record = json.loads(raw[1:])
        token = record["value"]
        saved = record["time"]
        expires = record["expire"]
    except (ValueError, KeyError, TypeError) as error:
        raise CloudAccessError("GLKVM App account session has an invalid format.") from error
    if (
        not isinstance(token, str)
        or not token
        or any(c in token for c in "\r\n")
        or type(saved) is not int
        or type(expires) is not int
    ):
        raise CloudAccessError("GLKVM App account session has an invalid format.")
    if expires != -1 and (now_ms if now_ms is not None else int(time.time() * 1000)) - saved > expires:
        raise CloudAccessError("GLKVM App account session expired; sign in through the App.")
    return token


def app_account_token(credential_source: str | Path) -> str:
    storage = Path(credential_source).expanduser().parent / "Local Storage" / "leveldb"
    return parse_account_record(_read_leveldb_value(storage, _TOKEN_KEY))


def validate_remote_url(value: str) -> str:
    try:
        url = urlsplit(value)
        query = parse_qs(url.query, strict_parsing=True)
        port = url.port
    except (TypeError, ValueError) as error:
        raise CloudAccessError("Cloud returned an invalid remote address.") from error
    if (
        url.scheme != "https"
        or not url.hostname
        or not _REMOTE_HOST.fullmatch(url.hostname)
        or url.username
        or url.password
        or port
        or url.path != "/connect"
        or url.fragment
        or set(query) != {"p"}
        or len(query["p"]) != 1
    ):
        raise CloudAccessError("Cloud returned an untrusted remote address.")
    return value


async def _cloud_info(session: aiohttp.ClientSession, path: str, *, params=None):
    try:
        async with session.get(_CLOUD_API + path, params=params) as response:
            if response.status in (401, 403):
                raise CloudAccessError("GLKVM App cloud session expired; sign in through the App.")
            if response.status != 200:
                raise CloudAccessError("GLKVM cloud device lookup failed.")
            body = await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
        raise CloudAccessError("GLKVM cloud device lookup is unavailable.") from error
    if not isinstance(body, dict) or body.get("code") != 0:
        raise CloudAccessError("GLKVM cloud rejected the device lookup.")
    return body.get("info")


async def discover_remote_url(device_id: str, account_token: str) -> str:
    timeout = aiohttp.ClientTimeout(total=15, connect=8)
    async with aiohttp.ClientSession(headers={"token": account_token}, timeout=timeout, trust_env=False) as session:
        devices = await _cloud_info(session, "/v4/device")
        if not isinstance(devices, list):
            raise CloudAccessError("GLKVM cloud returned no device list.")
        matches = [
            device for device in devices
            if isinstance(device, dict) and device.get("id") == device_id
        ]
        if len(matches) != 1 or not matches[0].get("mac"):
            raise CloudAccessError("Enrolled device is not uniquely bound to the App account.")
        access = await _cloud_info(session, "/device/access", params={"mac": matches[0]["mac"]})
        if not isinstance(access, dict):
            raise CloudAccessError("GLKVM cloud returned no remote address.")
        return validate_remote_url(access.get("url"))


async def open_remote_session(url: str, device_token: str) -> tuple[aiohttp.ClientSession, str]:
    validate_remote_url(url)
    origin = f"https://{urlsplit(url).hostname}"
    session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=True),
        cookies={"auth_token": device_token},
        timeout=aiohttp.ClientTimeout(total=45, connect=8),
        trust_env=False,
    )
    try:
        async with session.get(url, allow_redirects=False) as response:
            target = urlsplit(urljoin(url, response.headers.get("Location", "")))
            if (
                response.status != 302
                or target.scheme != "https"
                or target.netloc != urlsplit(origin).netloc
                or target.path != "/"
                or target.query
                or target.fragment
                or not any(name.startswith("cloud-session") for name in response.cookies)
            ):
                raise CloudAccessError("GLKVM cloud did not establish a remote session.")
            await response.read()
        return session, origin
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        raise CloudAccessError("GLKVM remote session could not be established.") from error
    except BaseException:
        await session.close()
        raise
