"""Zero-copy ctypes wrapper for libkvm_frame_core with automatic Pillow fallback."""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
from pathlib import Path
import struct
import sys

from PIL import Image

from kvm_bridge.errors import KVMError


def _load_native_cdll() -> ctypes.CDLL | None:
    if os.environ.get("KVM_BRIDGE_DISABLE_NATIVE", "").strip().lower() in {"1", "true", "yes"}:
        return None

    ext = ".dylib" if sys.platform == "darwin" else ".dll" if os.name == "nt" else ".so"
    prefix = "" if os.name == "nt" else "lib"
    lib_name = f"{prefix}kvm_frame_core{ext}"

    repo_root = Path(__file__).resolve().parents[2]
    candidates: list[Path] = []
    env_lib = os.environ.get("KVM_FRAME_CORE_LIB", "").strip()
    if env_lib:
        candidates.append(Path(env_lib).expanduser())
    candidates.append(repo_root / "native" / "kvm-frame-core" / "target" / "release" / lib_name)
    candidates.append(Path.home() / ".local" / "lib" / lib_name)
    candidates.append(Path.home() / ".local" / "bin" / lib_name)

    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            lib = ctypes.CDLL(str(cand))
            lib.kvm_fb_new.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
            lib.kvm_fb_new.restype = ctypes.c_void_p
            lib.kvm_fb_free.argtypes = [ctypes.c_void_p]
            lib.kvm_fb_free.restype = None
            lib.kvm_fb_resize.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
            lib.kvm_fb_resize.restype = ctypes.c_int32
            lib.kvm_fb_reset_dirty.argtypes = [ctypes.c_void_p]
            lib.kvm_fb_reset_dirty.restype = None
            lib.kvm_fb_apply_raw_rgbx.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_char_p,
                ctypes.c_size_t,
            ]
            lib.kvm_fb_apply_raw_rgbx.restype = ctypes.c_int32
            lib.kvm_fb_apply_copyrect.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
            ]
            lib.kvm_fb_apply_copyrect.restype = ctypes.c_int32
            lib.kvm_fb_apply_rre_rgbx.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_char_p,
                ctypes.c_size_t,
            ]
            lib.kvm_fb_apply_rre_rgbx.restype = ctypes.c_int32
            lib.kvm_fb_dirty_rect.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            lib.kvm_fb_dirty_rect.restype = ctypes.c_int32
            lib.kvm_fb_frame_hash.argtypes = [ctypes.c_void_p]
            lib.kvm_fb_frame_hash.restype = ctypes.c_uint64
            lib.kvm_fb_encode_jpeg.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint8,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_size_t),
            ]
            lib.kvm_fb_encode_jpeg.restype = ctypes.c_int32
            return lib
        except OSError:
            continue
    return None


class FrameCompositor:
    """Stateful RFB framebuffer compositor backed by Rust C-ABI or pure-Python Pillow fallback."""

    def __init__(self, width: int, height: int) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self._lib = _load_native_cdll()
        self._handle: int | None = None
        self._canvas: Image.Image | None = None
        self._py_dirty: tuple[int, int, int, int] | None = (0, 0, self.width, self.height)
        self._py_jpeg_cache: bytes | None = None
        self._py_jpeg_quality: int = 0

        if self._lib is not None:
            ptr = self._lib.kvm_fb_new(self.width, self.height)
            if ptr:
                self._handle = int(ptr)
            else:
                self._lib = None
        if self._handle is None:
            self._canvas = Image.new("RGB", (self.width, self.height), (0, 0, 0))

    @property
    def is_native(self) -> bool:
        return self._handle is not None and self._lib is not None

    def close(self) -> None:
        if self._handle is not None and self._lib is not None:
            self._lib.kvm_fb_free(self._handle)
            self._handle = None
        self._canvas = None

    def __del__(self) -> None:
        self.close()

    def resize(self, width: int, height: int) -> None:
        w = max(1, int(width))
        h = max(1, int(height))
        if w == self.width and h == self.height:
            return
        self.width = w
        self.height = h
        if self.is_native:
            assert self._lib is not None
            if self._lib.kvm_fb_resize(self._handle, w, h) != 0:
                raise KVMError("Failed to resize native KVM framebuffer.")
        else:
            self._canvas = Image.new("RGB", (w, h), (0, 0, 0))
            self._py_dirty = (0, 0, w, h)
            self._py_jpeg_cache = None

    def reset_dirty(self) -> None:
        if self.is_native:
            assert self._lib is not None
            self._lib.kvm_fb_reset_dirty(self._handle)
        else:
            self._py_dirty = None

    def _py_mark_dirty(self, rx: int, ry: int, rw: int, rh: int) -> None:
        if rw <= 0 or rh <= 0:
            return
        x2 = min(self.width, rx + rw)
        y2 = min(self.height, ry + rh)
        if rx >= x2 or ry >= y2:
            return
        if self._py_dirty is None:
            self._py_dirty = (rx, ry, x2 - rx, y2 - ry)
        else:
            ox, oy, ow, oh = self._py_dirty
            nx1 = min(ox, rx)
            ny1 = min(oy, ry)
            nx2 = max(ox + ow, x2)
            ny2 = max(oy + oh, y2)
            self._py_dirty = (nx1, ny1, nx2 - nx1, ny2 - ny1)
        self._py_jpeg_cache = None

    def apply_raw_rgbx(self, rx: int, ry: int, rw: int, rh: int, raw_pixels: bytes) -> None:
        if rw == 0 or rh == 0:
            return
        if rx + rw > self.width or ry + rh > self.height:
            raise KVMError("Raw VNC rectangle exceeds framebuffer bounds.")
        if len(raw_pixels) < rw * rh * 4:
            raise KVMError("Truncated Raw VNC rectangle payload.")
        if self.is_native:
            assert self._lib is not None
            rc = self._lib.kvm_fb_apply_raw_rgbx(self._handle, rx, ry, rw, rh, raw_pixels, len(raw_pixels))
            if rc != 0:
                raise KVMError(f"Native Raw VNC rectangle apply failed ({rc}).")
        else:
            assert self._canvas is not None
            tile = Image.frombytes("RGBX", (rw, rh), raw_pixels).convert("RGB")
            existing = self._canvas.crop((rx, ry, rx + rw, ry + rh))
            if existing.tobytes() != tile.tobytes():
                self._canvas.paste(tile, (rx, ry))
                self._py_mark_dirty(rx, ry, rw, rh)

    def apply_copyrect(self, dst_x: int, dst_y: int, rw: int, rh: int, src_x: int, src_y: int) -> None:
        if rw == 0 or rh == 0:
            return
        if (
            dst_x + rw > self.width
            or dst_y + rh > self.height
            or src_x + rw > self.width
            or src_y + rh > self.height
        ):
            raise KVMError("CopyRect VNC rectangle exceeds framebuffer bounds.")
        if self.is_native:
            assert self._lib is not None
            rc = self._lib.kvm_fb_apply_copyrect(self._handle, dst_x, dst_y, rw, rh, src_x, src_y)
            if rc != 0:
                raise KVMError(f"Native CopyRect VNC apply failed ({rc}).")
        else:
            assert self._canvas is not None
            if dst_x == src_x and dst_y == src_y:
                return
            patch = self._canvas.crop((src_x, src_y, src_x + rw, src_y + rh)).copy()
            self._canvas.paste(patch, (dst_x, dst_y))
            self._py_mark_dirty(dst_x, dst_y, rw, rh)

    def apply_rre_rgbx(self, rx: int, ry: int, rw: int, rh: int, payload: bytes) -> None:
        if len(payload) < 8:
            raise KVMError("Truncated RRE VNC header.")
        if rx + rw > self.width or ry + rh > self.height:
            raise KVMError("RRE VNC rectangle exceeds framebuffer bounds.")
        if self.is_native:
            assert self._lib is not None
            rc = self._lib.kvm_fb_apply_rre_rgbx(self._handle, rx, ry, rw, rh, payload, len(payload))
            if rc != 0:
                raise KVMError(f"Native RRE VNC apply failed ({rc}).")
        else:
            assert self._canvas is not None
            n_sub = struct.unpack("!I", payload[:4])[0]
            if len(payload) < 8 + n_sub * 12:
                raise KVMError("Truncated RRE VNC subrectangles.")
            bg = (payload[4], payload[5], payload[6])
            tile = Image.new("RGB", (rw, rh), bg)
            cursor = 8
            for _ in range(n_sub):
                fg = (payload[cursor], payload[cursor + 1], payload[cursor + 2])
                sx, sy, sw, sh = struct.unpack("!HHHH", payload[cursor + 4 : cursor + 12])
                cursor += 12
                if sx + sw > rw or sy + sh > rh:
                    raise KVMError("RRE VNC subrectangle exceeds tile bounds.")
                if sw > 0 and sh > 0:
                    tile.paste(fg, (sx, sy, sx + sw, sy + sh))
            existing = self._canvas.crop((rx, ry, rx + rw, ry + rh))
            if existing.tobytes() != tile.tobytes():
                self._canvas.paste(tile, (rx, ry))
                self._py_mark_dirty(rx, ry, rw, rh)

    def dirty_rect(self) -> tuple[int, int, int, int] | None:
        if self.is_native:
            assert self._lib is not None
            rect = (ctypes.c_uint32 * 4)()
            rc = self._lib.kvm_fb_dirty_rect(self._handle, rect)
            if rc == 1:
                return (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
            return None
        return self._py_dirty

    def frame_hash(self) -> int:
        if self.is_native:
            assert self._lib is not None
            return int(self._lib.kvm_fb_frame_hash(self._handle))
        assert self._canvas is not None
        digest = hashlib.blake2b(self._canvas.tobytes(), digest_size=8).digest()
        return int.from_bytes(digest, "little")

    def encode_jpeg(self, quality: int = 85) -> bytes:
        q = max(1, min(100, int(quality)))
        if self.is_native:
            assert self._lib is not None
            out_ptr = ctypes.c_void_p()
            out_len = ctypes.c_size_t()
            rc = self._lib.kvm_fb_encode_jpeg(self._handle, q, ctypes.byref(out_ptr), ctypes.byref(out_len))
            if rc != 0 or not out_ptr.value:
                raise KVMError("Native JPEG encoding failed.")
            return ctypes.string_at(out_ptr.value, out_len.value)
        assert self._canvas is not None
        if self._py_jpeg_cache is not None and self._py_jpeg_quality == q:
            return self._py_jpeg_cache
        out = io.BytesIO()
        self._canvas.save(out, format="JPEG", quality=q)
        self._py_jpeg_cache = out.getvalue()
        self._py_jpeg_quality = q
        return self._py_jpeg_cache
