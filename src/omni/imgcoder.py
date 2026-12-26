"""
imgcoder.py -- the pixels of PNG images, coded with omni's image model (native/omni_img.c).

omni.unpack keeps the zlib data of a PNG unpacked (rows of filtered pixels). Here those rows are split into the filter byte
of every row (kept as it is, xz packs it well) and the plain pixels, and the pixels are coded with a context-mixing model
that knows they are in rows and an arithmetic coder: a good deal smaller than xz of the same rows. On restore the pixels are
decoded and filtered again with the same filter bytes, which gives the rows back exactly; omni.unpack then deflates them.

    back = backend()                                   the library omni ships for this computer (or $OMNI_IMG_LIB)
    layout = png_layout(raw, len(data))                (rows, rowbytes, bpp) of a PNG whose unpacked data is `data`, or None
    pixels, types = back.unfilter(data, *layout)       types: one filter byte per row
    kind, coded = encode_image(back, pixels, rowbytes, bpp)
    pixels = back.decode(coded, ...)  /  data = back.filter(pixels, types, ...)

The library is integers only, so every computer gives the same bytes (see native/omni_img.c); `OMI_VERSION` of the library is
recorded in every block and a different one is refused. The table size of a model follows the size of the image alone
(table_bits), so the decoder needs nothing but the lengths.
"""
from __future__ import annotations

import ctypes
import os
import platform
import struct
import sys
from pathlib import Path

LIB_DIR = Path(__file__).resolve().parent / "lib"
VERSION = 1                      # of the library this code works with (omi_version() of the library must say the same)
KIND_VALUES, KIND_RESIDUAL, KIND_STORED = 1, 2, 3     # how the pixels of one image are coded in a block
_TRIAL = 128 << 10               # an image of at least _BIG bytes: both modes are tried on this much of its start (whole rows)
_BIG = 256 << 10                 # smaller images are simply coded both ways in full


class ImgError(ValueError):
    """the image coder is missing, is another version, or refused its input"""


def platform_name() -> str | None:
    """e.g. "linux-x86_64", "macos-aarch64", "windows-x86_64"; None on a computer omni ships no library for"""
    system = {"linux": "linux", "darwin": "macos", "win32": "windows", "cygwin": "windows"}.get(sys.platform)
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}.get(platform.machine().lower())
    return f"{system}-{arch}" if system and arch else None


def shipped_library() -> Path | None:
    name = platform_name()
    if name is None:
        return None
    extension = {"linux": ".so", "macos": ".dylib", "windows": ".dll"}[name.split("-")[0]]
    path = LIB_DIR / f"libomnimg-{name}{extension}"
    return path if path.is_file() else None


def table_bits(length: int) -> int:
    """log2 of the slots per context table for an image of `length` pixel bytes (a model takes 64 << bits bytes)"""
    return max(14, min(22, (max(length, 1) - 1).bit_length() + 3))


def model_bytes(length: int) -> int:
    return 64 << table_bits(length)


def _arg(data):
    """a bytes-like object as something ctypes passes as a char pointer, without copying a bytearray"""
    if isinstance(data, bytes):
        return data
    if isinstance(data, bytearray):
        return (ctypes.c_char * len(data)).from_buffer(data)
    return bytes(data)


class Backend:
    def __init__(self, path):
        lib = ctypes.CDLL(str(path))
        lib.omi_version.restype = ctypes.c_int
        if lib.omi_version() != VERSION:
            raise ImgError(f"the image library {path} is version {lib.omi_version()}, this omni needs {VERSION}")
        lib.omi_encode.restype = ctypes.c_int64
        lib.omi_encode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.POINTER(ctypes.c_void_p)]
        lib.omi_decode.restype = ctypes.c_int
        lib.omi_decode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.omi_free.argtypes = [ctypes.c_void_p]
        lib.omi_unfilter.restype = ctypes.c_int
        lib.omi_unfilter.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int, ctypes.c_void_p,
                                     ctypes.c_void_p]
        lib.omi_filter.restype = ctypes.c_int
        lib.omi_filter.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int,
                                   ctypes.c_void_p]
        self.lib = lib
        self.version = f"img {VERSION}"

    def unfilter(self, data, rows: int, rowbytes: int, bpp: int):
        """(pixels, one filter byte per row) of PNG rows, or None if a row has a filter type above 4"""
        pixels, types = bytearray(rows * rowbytes), bytearray(rows)
        if self.lib.omi_unfilter(_arg(data), rows, rowbytes, bpp, _arg(pixels) if pixels else None,
                                 _arg(types) if types else None):
            return None
        return pixels, types

    def filter(self, pixels, types, rows: int, rowbytes: int, bpp: int):
        data = bytearray(rows * (rowbytes + 1))
        if rows and self.lib.omi_filter(_arg(pixels), _arg(types), rows, rowbytes, bpp, _arg(data)):
            raise ImgError("damaged image: a filter type above 4")
        return data

    def encode(self, pixels, rowbytes: int, bpp: int, residual: int, tbits: int) -> bytes:
        out = ctypes.c_void_p()
        n = self.lib.omi_encode(_arg(pixels), len(pixels), rowbytes, bpp, residual, tbits, ctypes.byref(out))
        if n < 0:
            raise ImgError("the image coder failed (out of memory?)")
        try:
            return ctypes.string_at(out, n) if n else b""
        finally:
            self.lib.omi_free(out)

    def decode(self, coded, length: int, rowbytes: int, bpp: int, residual: int, tbits: int) -> bytearray:
        pixels = bytearray(length)
        if self.lib.omi_decode(_arg(bytes(coded)), len(coded), _arg(pixels) if length else None, length, rowbytes, bpp,
                               residual, tbits):
            raise ImgError("damaged image data")
        return pixels


def backend(path: str | os.PathLike | None = None) -> Backend:
    """the image coder: the library `path`, else $OMNI_IMG_LIB, else the one omni ships for this computer"""
    path = path or os.environ.get("OMNI_IMG_LIB") or shipped_library()
    if not path:
        raise ImgError(f"omni has no image library for this computer ({platform_name() or sys.platform})")
    try:
        return Backend(path)
    except (OSError, AttributeError) as e:
        raise ImgError(f"the image library {path} cannot be used: {e}") from None


def png_layout(raw: bytes, data_length: int):
    """(rows, rowbytes, bytes per pixel) of the PNG `raw` if its unpacked data (`data_length` bytes) is exactly the rows of its
    image, else None (interlaced, or a header that does not fit the data)"""
    if raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR" or len(raw) < 29:
        return None
    width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", raw[16:29])
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if not channels or interlace or not width or not height or depth not in (1, 2, 4, 8, 16):
        return None
    rowbytes = (width * channels * depth + 7) // 8
    if data_length != height * (rowbytes + 1):
        return None
    return height, rowbytes, max(1, channels * depth // 8)


def encode_image(back: Backend, pixels, rowbytes: int, bpp: int):
    """(kind, coded bytes). Both modes (values / residual to the LOCO-I prediction) are tried and the smaller kept; for an image
    of _BIG bytes or more they are tried on its first _TRIAL bytes only. If the model makes it no smaller the pixels are stored."""
    tbits = table_bits(len(pixels))
    if len(pixels) < _BIG:
        values, residual = back.encode(pixels, rowbytes, bpp, 0, tbits), back.encode(pixels, rowbytes, bpp, 1, tbits)
        kind, coded = (KIND_VALUES, values) if len(values) <= len(residual) else (KIND_RESIDUAL, residual)
    else:
        head = bytes(pixels[:max(1, _TRIAL // rowbytes) * rowbytes])
        trial = min(tbits, 20)
        kind = KIND_RESIDUAL if len(back.encode(head, rowbytes, bpp, 1, trial)) < len(back.encode(head, rowbytes, bpp, 0, trial)) \
            else KIND_VALUES
        coded = back.encode(pixels, rowbytes, bpp, kind == KIND_RESIDUAL, tbits)
    if len(coded) >= len(pixels):
        return KIND_STORED, bytes(pixels)
    return kind, coded


def decode_image(back: Backend, kind: int, coded, length: int, rowbytes: int, bpp: int):
    """the pixels of an image coded by encode_image"""
    if kind == KIND_STORED:
        if len(coded) != length:
            raise ImgError("damaged image data")
        return bytearray(coded)
    if kind not in (KIND_VALUES, KIND_RESIDUAL):
        raise ImgError("damaged image data")
    return back.decode(coded, length, rowbytes, bpp, int(kind == KIND_RESIDUAL), table_bits(length))
