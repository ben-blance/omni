"""
unpack.py -- make the zlib data inside files compressible.

PNG images, .gz files, zip-based files (.zip .whl .jar .docx ...) and PDF streams hold data already compressed with
"deflate", which no compressor can shrink much further. Where deflate can be run again to give back THE SAME BYTES, we
keep the unpacked data instead (it compresses far better) and a short recipe that rebuilds the original file exactly.
Everything else in the file (the "skeleton": headers, chunk names, checksums) is kept as it is.

    unpacked = analyze(raw, back)             Unpacked(recipe, skeleton, data), or None when nothing can be rebuilt
    raw      = rebuild(unpacked, back)
    block, taken = pack_files([(name, raw)], back)            what `omni compress` uses: the files worth unpacking, as one block
    for name, raw, problem in Block(block).files(back): ...   what `omni decompress` uses; every file is checked against its CRC-32

The unpacked data of a PNG image is a list of rows of filtered pixels. Those are split into the filter byte of every row
and the plain pixels, and the pixels are coded with omni's image model (imgcoder.py, native/omni_img.c), which beats xz on
them by about a third; on restore the pixels are decoded and filtered again, which gives the same rows. A block that holds
such images is a "UNP2" block, any other a "UNP1" block (made exactly as before); a reader takes both. At most IMG_CAP bytes of
pixels per archive go to the image model, the rest of the data to xz.

The deflate used to rebuild MUST give the same bytes on the computer that restores as on the one that compressed, so omni
ships its own zlib (src/omni/lib, built by native/build_zlib.py) and `backend()` never falls back to the system's: that one
differs between computers (zlib-ng, Chromium's zlib, older releases). A block records the version it was made with; a
different deflate fails loudly (CRC), it never writes a wrong file.

recipe, all varints: number of streams; per stream: level, memory level, strategy, window bits (+ 16, so that it is
not negative), unpacked length, number of spans, and per span: skeleton bytes before it, length. A span is a run of
compressed bytes in the original file; one stream has several (PNG splits its stream over IDAT chunks).
"""
from __future__ import annotations

import ctypes
import io
import lzma
import os
import platform
import re
import struct
import sys
import threading
import zipfile
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import imgcoder

MAGIC = b"UNP1"                      # a block: one xz stream
MAGIC_IMG = b"UNP2"                  # a block that also holds PNG pixels coded by the image model, after the xz stream
CODEC_VERSION = 2                    # of the block layouts (the "codec_version" of an archive entry): 1 = UNP1, 2 = UNP1 or UNP2
IMG_CAP = 500_000_000                # pixel bytes of PNG images one archive codes with the image model (the rest: xz)
IMG_MAX_ONE = 128 << 20              # an image with more pixel bytes than this stays with xz (memory)
IMG_CODED_MAX = 256 << 20            # coded images (and their filter bytes) one block holds in memory while it is made
IMG_MODEL_BUDGET = 512 << 20         # image models (64 << table bits bytes each) that run at the same time
IMG_LOOKAHEAD = 64 << 20             # pixel bytes decoded ahead of the file being rebuilt
MAX_STREAM = 1 << 28                 # one stream may unpack to 256 MiB at most
MAX_FILE = 1 << 29                   # all the streams of one file together: 512 MiB
MAX_BLOCK = (1 << 31) - 1            # a whole block holds 2 GiB at most
MAX_ENCODE = 3 << 29                 # what an encoder puts in one block: 1.5 GiB (a limit on memory; decoders accept more)
SMALL = 8 << 20                      # a file that unpacks to more than this is looked at alone (see pack_files)
_PIECE = 8 << 20                     # the pinned zlib is fed this much at a time
LIB_DIR = Path(__file__).resolve().parent / "lib"
_XZ_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME}]
# the settings encoders really use, most common first
_SETTINGS = [(level, memory, strategy)
             for level in (6, 9, 8, 7, 5, 4, 3, 2, 1)
             for memory in (8, 9)
             for strategy in (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED, zlib.Z_RLE)]


class UnpackError(ValueError):
    """a damaged block, or a zlib that does not rebuild what the block was made with"""


class _TooBig(Exception):
    """a file unpacks to more than the limit asked for (analyze(..., small=...)); it has to be looked at alone"""


@dataclass
class Unpacked:
    recipe: bytes
    skeleton: bytes
    data: bytes


# ---------------------------------------------------------------- the deflate that rebuilds

class _System:
    version = "system " + zlib.ZLIB_RUNTIME_VERSION

    @staticmethod
    def compressor(level: int, wbits: int, memory: int, strategy: int):
        return zlib.compressobj(level, zlib.DEFLATED, wbits, memory, strategy)


class _Pinned:
    """our own build of zlib (native/omni_zlib.zig and the zlib 1.3.1 sources), with the same interface as zlib.compressobj"""

    def __init__(self, path: str):
        lib = ctypes.CDLL(str(path))
        lib.omz_version.restype = ctypes.c_char_p
        lib.omz_new.restype = ctypes.c_void_p
        lib.omz_new.argtypes = [ctypes.c_int] * 4
        lib.omz_feed.restype = ctypes.c_longlong
        lib.omz_feed.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
                                 ctypes.c_int]
        lib.omz_free.argtypes = [ctypes.c_void_p]
        self.lib = lib
        self.version = "omni " + lib.omz_version().decode()

    def compressor(self, level: int, wbits: int, memory: int, strategy: int):
        return _PinnedStream(self.lib, level, wbits, memory, strategy)


class _PinnedStream:
    def __init__(self, lib, level, wbits, memory, strategy):
        self.lib = lib
        self.handle = lib.omz_new(level, wbits, memory, strategy)
        if not self.handle:
            raise UnpackError("zlib refused the settings")

    def _feed(self, data: bytes, finish: bool) -> bytes:
        room = len(data) + (len(data) >> 3) + (1 << 17)     # more than deflate can ever produce, plus what it held back
        out = ctypes.create_string_buffer(room)
        n = self.lib.omz_feed(self.handle, data, len(data), out, room, int(finish))
        if n < 0:
            raise UnpackError("zlib failed")
        return ctypes.string_at(out, n)

    def compress(self, data) -> bytes:
        """data: bytes or a memoryview. Fed in pieces, so the buffers stay small however much data there is (the bytes that
        come out do not depend on how the input is cut up)."""
        view = memoryview(data)
        if len(view) <= _PIECE:
            return self._feed(bytes(view), False)
        return b"".join([self._feed(view[at:at + _PIECE].tobytes(), False) for at in range(0, len(view), _PIECE)])

    def flush(self) -> bytes:
        return self._feed(b"", True)

    def __del__(self):
        if getattr(self, "handle", None):
            self.lib.omz_free(self.handle)
            self.handle = None


def platform_name() -> str | None:
    """e.g. "linux-x86_64", "macos-aarch64", "windows-x86_64"; None on a computer omni ships no zlib for"""
    system = {"linux": "linux", "darwin": "macos", "win32": "windows", "cygwin": "windows"}.get(sys.platform)
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}.get(platform.machine().lower())
    return f"{system}-{arch}" if system and arch else None


def shipped_library() -> Path | None:
    """the zlib that comes with omni for this computer"""
    name = platform_name()
    if name is None:
        return None
    extension = {"linux": ".so", "macos": ".dylib", "windows": ".dll"}[name.split("-")[0]]
    path = LIB_DIR / f"libomnizlib-{name}{extension}"
    return path if path.is_file() else None


def backend(path: str | os.PathLike | None = None):
    """the deflate that rebuilds files: the library `path`, else $OMNI_ZLIB_LIB, else the one omni ships for this computer.
    Raises UnpackError if there is none; the system's zlib is never used by accident."""
    path = path or os.environ.get("OMNI_ZLIB_LIB") or shipped_library()
    if not path:
        raise UnpackError(f"omni has no zlib library for this computer ({platform_name() or sys.platform})")
    try:
        return _Pinned(path)
    except (OSError, AttributeError) as e:
        raise UnpackError(f"the zlib library {path} cannot be used: {e}") from None


def system_backend():
    """Python's own zlib: for tests and measurements only"""
    return _System()


def _deflate(back, data: bytes, level: int, wbits: int, memory: int, strategy: int) -> bytes:
    c = back.compressor(level, wbits, memory, strategy)
    return c.compress(data) + c.flush()


def _inflate(stream: bytes, wbits: int, limit: int = MAX_STREAM):
    """(unpacked data, bytes of `stream` used) or None; _TooBig if there is more than `limit` bytes (when limit is the
    smaller one)"""
    d = zlib.decompressobj(wbits)
    try:
        data = d.decompress(stream, limit)
    except zlib.error:
        return None
    if not d.eof:
        if limit < MAX_STREAM and len(data) >= limit:
            raise _TooBig
        return None
    return data, len(stream) - len(d.unused_data)


def _settings_for(back, stream: bytes, data: bytes, wbits: int):
    """(level, memory, strategy) that gives exactly `stream` back, or None"""
    for level, memory, strategy in _SETTINGS:
        probe = back.compressor(level, wbits, memory, strategy)
        head = probe.compress(data[:200_000])
        if not stream.startswith(head[:max(len(head) - 16, 0)]):     # most wrong settings are out after the start
            continue
        if _gives(probe, head, memoryview(data)[200_000:], stream):
            return level, memory, strategy
    return None


def _gives(probe, head: bytes, rest, stream: bytes) -> bool:
    """is head + everything the probe makes from `rest` + its flush exactly `stream`? Compared piece by piece (no copy of
    the whole deflate output, and a wrong setting is out at its first different piece)."""
    if not stream.startswith(head):
        return False
    pos = len(head)
    for at in range(0, len(rest), _PIECE):
        out = probe.compress(rest[at:at + _PIECE])
        if stream[pos:pos + len(out)] != out:
            return False
        pos += len(out)
    return stream[pos:] == probe.flush()


# ---------------------------------------------------------------- where the streams are: [(spans, wbits)]

def _png(raw: bytes) -> list:
    spans, pos = [], 8
    while pos + 12 <= len(raw):
        size, kind = struct.unpack(">I4s", raw[pos:pos + 8])
        if pos + 12 + size > len(raw):
            break
        if kind == b"IDAT" and size:
            spans.append((pos + 8, size))
        pos += 12 + size
    if not spans:
        return []
    first = raw[spans[0][0]]
    return [(spans, (first >> 4) + 8)] if first & 0x0F == 8 and first >> 4 <= 7 else []


def _gzip(raw: bytes) -> list:
    if len(raw) < 18 or raw[2] != 8:
        return []
    flags, pos = raw[3], 10
    try:
        if flags & 4:
            pos += 2 + struct.unpack("<H", raw[pos:pos + 2])[0]
        for bit in (8, 16):
            if flags & bit:
                pos = raw.index(b"\0", pos) + 1
    except (ValueError, struct.error):
        return []
    pos += 2 if flags & 2 else 0
    length = _stream_length(raw, pos, -15)
    return [([(pos, length)], -15)] if length else []


def _zip(raw: bytes) -> list:
    out = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for info in z.infolist():
                head = info.header_offset
                if info.compress_type != zipfile.ZIP_DEFLATED or raw[head:head + 4] != b"PK\x03\x04":
                    continue
                name_len, extra_len = struct.unpack("<HH", raw[head + 26:head + 30])
                start = head + 30 + name_len + extra_len
                if info.compress_size and start + info.compress_size <= len(raw):
                    out.append(([(start, info.compress_size)], -15))
    except (zipfile.BadZipFile, struct.error, ValueError, NotImplementedError):
        return []
    return out


def _stream_length(raw: bytes, start: int, wbits: int):
    """length of the complete zlib stream that begins at raw[start], or None. The file is read in pieces, so a file with
    thousands of streams is not copied once for each of them."""
    d = zlib.decompressobj(wbits)
    view, pos, out = memoryview(raw), start, 0
    try:
        while pos < len(raw) and not d.eof:
            piece = view[pos:pos + (1 << 16)]
            pos += len(piece)
            while piece:
                out += len(d.decompress(piece, 1 << 20))
                if out > MAX_STREAM:
                    return None
                piece = d.unconsumed_tail
    except zlib.error:
        return None
    return pos - start - len(d.unused_data) if d.eof else None


def _pdf(raw: bytes) -> list:
    out, seen = [], 0
    for m in re.finditer(rb"stream\r?\n(x[\x01\x5e\x9c\xda])", raw):
        start = m.start(1)
        if start < seen:
            continue
        length = _stream_length(raw, start, 15)
        if length:
            out.append(([(start, length)], (raw[start] >> 4) + 8))
            seen = start + length
    return out


def _streams(raw: bytes) -> list:
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return _png(raw)
    if raw[:2] == b"\x1f\x8b":
        return _gzip(raw)
    if raw[:4] == b"PK\x03\x04":
        return _zip(raw)
    if raw[:5] == b"%PDF-":
        return _pdf(raw)
    return []


# ---------------------------------------------------------------- analyze / rebuild

def _put(out: bytearray, n: int) -> None:
    while n >= 0x80:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    out.append(n)


def _get(buf: bytes, pos: int):
    n = shift = 0
    while True:
        if pos >= len(buf) or shift > 63:
            raise UnpackError("damaged block")
        byte = buf[pos]
        pos += 1
        n |= (byte & 0x7F) << shift
        if byte < 0x80:
            return n, pos
        shift += 7


def analyze(raw: bytes, back=None, small: int | None = None) -> Unpacked | None:
    """With `small`, raises _TooBig as soon as the file turns out to unpack to more than that many bytes (nothing else
    changes: the result for a file does not depend on it)."""
    back = back or backend()
    good, end, total = [], 0, 0
    for spans, wbits in sorted(_streams(raw), key=lambda s: s[0][0][0]):
        if spans[0][0] < end:                      # overlapping members in a crafted file: leave them alone
            continue
        stream = b"".join(raw[a:a + n] for a, n in spans)
        if small is not None and total >= small:
            raise _TooBig
        found = _inflate(stream, wbits) if small is None else _inflate(stream, wbits, min(small - total, MAX_STREAM))
        if not found or found[1] != len(stream) or total + len(found[0]) > MAX_FILE:
            continue                               # (a stream left out stays as it is in the skeleton)
        settings = _settings_for(back, stream, found[0], wbits)
        if settings:
            good.append((spans, wbits, settings, found[0]))
            total += len(found[0])
            end = spans[-1][0] + spans[-1][1]
    if not good:
        return None
    recipe, skeleton, pos = bytearray(), bytearray(), 0
    _put(recipe, len(good))
    for spans, wbits, (level, memory, strategy), data in good:
        for n in (level, memory, strategy, wbits + 16, len(data), len(spans)):
            _put(recipe, n)
        for start, size in spans:
            _put(recipe, start - pos)
            _put(recipe, size)
            skeleton += raw[pos:start]
            pos = start + size
    skeleton += raw[pos:]
    return Unpacked(bytes(recipe), bytes(skeleton), b"".join(g[3] for g in good))


def rebuild(u: Unpacked, back=None) -> bytes:
    back = back or backend()
    count, pos = _get(u.recipe, 0)
    out, used, taken = bytearray(), 0, 0
    for _ in range(count):
        values = []
        for _ in range(6):
            v, pos = _get(u.recipe, pos)
            values.append(v)
        level, memory, strategy, wbits, length, n_spans = values
        data = memoryview(u.data)[taken:taken + length]
        if len(data) != length or length > MAX_STREAM:
            raise UnpackError("damaged block")
        taken += length
        try:
            stream = _deflate(back, data, level, wbits - 16, memory, strategy)
        except (zlib.error, ValueError) as e:
            raise UnpackError(f"damaged block: {e}") from None
        done = 0
        for _ in range(n_spans):
            gap, pos = _get(u.recipe, pos)
            size, pos = _get(u.recipe, pos)
            if used + gap > len(u.skeleton) or done + size > len(stream):
                raise UnpackError("the rebuilt data does not fit (different zlib, or damaged block)")
            out += u.skeleton[used:used + gap]
            out += stream[done:done + size]
            used += gap
            done += size
        if done != len(stream):
            raise UnpackError("the rebuilt data does not fit (different zlib, or damaged block)")
    out += u.skeleton[used:]
    return bytes(out)


def _xz(data: bytes) -> bytes:
    return lzma.compress(data, format=lzma.FORMAT_XZ, filters=_XZ_FILTERS)


def worth(raw: bytes, u: Unpacked) -> bool:
    """is the unpacked form really smaller than the file as it is (alone, either way)?"""
    unpacked = _xz_size(u.recipe, u.skeleton, u.data) + 32
    return unpacked < len(raw) and unpacked < len(_xz(raw))        # (xz of the file itself only when it can matter)


def _xz_size(*parts) -> int:
    """size of the xz stream of the parts one after the other (as _xz() makes it, but the parts are not joined first). The
    compressor is gone when this returns: one xz run holds about 0.7 GB, never two of them together."""
    packer = lzma.LZMACompressor(format=lzma.FORMAT_XZ, filters=_XZ_FILTERS)
    return sum(len(packer.compress(part)) for part in parts) + len(packer.flush())


# ---------------------------------------------------------------- the block

def _write_block(back, entries: list, data_of, img_version: str | None = None) -> bytes:
    """entries: [(name, original bytes, recipe, skeleton, length of the data that goes into the xz stream, image)]; image is
    None, or (kind, rowbytes, bpp, coded pixels) for a PNG whose pixels are coded by the image model (its data in the xz
    stream is then only the filter byte of every row, one per row). data_of(k) -> that data of entry k, asked for once, in
    order, and not kept: the data of only one file is in memory at any time.
    A block without images is a UNP1 block, byte for byte as it always was; with images, a UNP2 block (the layout is in
    docs/satish-format.md)."""
    with_images = any(e[5] for e in entries)
    if with_images and not img_version:
        raise ValueError("unpack: images without the version of the image coder")
    index = bytearray()
    _put(index, len(entries))
    size = 0
    for name, raw, recipe, skeleton, length, image in entries:
        encoded = name.encode("utf-8", "surrogateescape")
        _put(index, len(encoded))
        index += encoded
        for n in (len(raw), zlib.crc32(raw), len(recipe), len(skeleton), length):
            _put(index, n)
        if with_images:
            if image:
                for n in (image[0], image[1], image[2], len(image[3])):
                    _put(index, n)
                size += len(image[3])
            else:
                _put(index, 0)
        size += len(recipe) + len(skeleton) + length
    if len(index) + size > MAX_BLOCK:
        raise ValueError("unpack: too much data for one block")
    packer = lzma.LZMACompressor(format=lzma.FORMAT_XZ, filters=_XZ_FILTERS)
    packed = [packer.compress(bytes(index)), packer.compress(b"".join(e[2] for e in entries)),
              packer.compress(b"".join(e[3] for e in entries))]
    for k, entry in enumerate(entries):
        data = data_of(k)
        if len(data) != entry[4]:
            raise UnpackError("the data of a file changed while the block was made")
        packed.append(packer.compress(data))
    packed.append(packer.flush())
    if not with_images:
        version = back.version.encode()
        return b"".join([MAGIC, bytes([len(version)]), version, *packed])
    version = f"{back.version}; {img_version}".encode()
    stream = b"".join(packed)
    return b"".join([MAGIC_IMG, bytes([len(version)]), version, struct.pack(">Q", len(stream)), stream,
                     *[e[5][3] for e in entries if e[5]]])


def pack_block(files: list, back=None) -> bytes:
    """files: [(relative name, original bytes, Unpacked)]. Names, recipes and skeletons first, then all unpacked data,
    so that like things sit together for xz. The data is fed to the compressor one file at a time: no second copy."""
    entries = [(name, raw, u.recipe, u.skeleton, len(u.data), None) for name, raw, u in files]
    return _write_block(back or backend(), entries, lambda k: files[k][2].data)


class _Gate:
    """lets jobs that each reserve some memory run at the same time only while the reservations fit the budget (one job that
    is bigger than the budget runs alone)"""

    def __init__(self, budget: int):
        self.budget, self.used, self.cond = budget, 0, threading.Condition()

    def __call__(self, need: int):
        return _Reservation(self, need)


class _Reservation:
    def __init__(self, gate: _Gate, need: int):
        self.gate, self.need = gate, need

    def __enter__(self):
        with self.gate.cond:
            while self.gate.used and self.gate.used + self.need > self.gate.budget:
                self.gate.cond.wait()
            self.gate.used += self.need

    def __exit__(self, *_):
        with self.gate.cond:
            self.gate.used -= self.need
            self.gate.cond.notify_all()


class _Body:
    """The decompressed body of a block, read forward in pieces: only what is asked for is in memory, not the whole of it
    (a project can unpack to more than 1 GB)."""

    def __init__(self, packed):
        self.d = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        self.packed, self.pos = memoryview(packed), 0
        self.buf, self.at, self.total = b"", 0, 0              # bytes decoded but not yet read; how far in buf; all read

    def _more(self, want: int) -> None:
        """decodes at least a little more (up to `want` bytes); damaged block if there is nothing more to decode"""
        if self.d.eof:
            raise UnpackError("damaged block")
        try:
            if self.d.needs_input:
                chunk = self.packed[self.pos:self.pos + (1 << 20)]
                self.pos += len(chunk)
                if not chunk:
                    raise UnpackError("damaged block")
                out = self.d.decompress(chunk, max(1 << 16, min(want, 1 << 26)))
            else:
                out = self.d.decompress(b"", max(1 << 16, min(want, 1 << 26)))
        except lzma.LZMAError as e:
            raise UnpackError(f"damaged block: {e}") from None
        self.buf, self.at = out, 0                              # (only called when everything decoded before was read)

    def read(self, n: int) -> bytes:
        if not n:
            return b""
        if self.total + n > MAX_BLOCK:                          # (a damaged length must not make us decode without end)
            raise UnpackError("damaged block")
        parts, need = [], n
        while need:
            if self.at >= len(self.buf):
                self._more(need)
                continue
            piece = self.buf[self.at:self.at + need]
            self.at += len(piece)
            need -= len(piece)
            parts.append(piece)
        self.total += n
        return parts[0] if len(parts) == 1 else b"".join(parts)

    def varint(self) -> int:
        n, shift = 0, 0
        while True:
            byte = self.read(1)[0]
            n |= (byte & 0x7F) << shift
            if byte < 0x80:
                return n
            shift += 7
            if shift > 63:
                raise UnpackError("damaged block")

    def skip(self, n: int) -> None:
        while n:
            step = min(n, 1 << 24)
            self.read(step)
            n -= step

    def finish(self) -> None:
        """the stream must end exactly here: nothing more in it, nothing after it"""
        while not self.d.eof:
            if self.at < len(self.buf):
                raise UnpackError("damaged block")
            self._more(1)
            if self.at < len(self.buf):
                raise UnpackError("damaged block")
        if self.at < len(self.buf) or self.d.unused_data or self.pos < len(self.packed):
            raise UnpackError("damaged block")


class Block:
    """A block that has been read and checked as a whole (the check decodes it once without keeping it); its files are
    rebuilt one at a time by files(), with only one file's unpacked data in memory at a time."""

    def __init__(self, block: bytes):
        if len(block) < 5 or block[:4] not in (MAGIC, MAGIC_IMG) or 5 + block[4] > len(block):
            raise UnpackError("not an unpack block")
        self.made_with = block[5:5 + block[4]].decode("ascii", "replace")
        self.has_images = block[:4] == MAGIC_IMG
        at = 5 + block[4]
        self.coded = memoryview(b"")              # the coded pixels of the images, one after the other
        if self.has_images:
            if at + 8 > len(block):
                raise UnpackError("damaged block")
            stream = struct.unpack(">Q", block[at:at + 8])[0]
            at += 8
            if stream > len(block) - at:
                raise UnpackError("damaged block")
            self.packed = memoryview(block)[at:at + stream]
            self.coded = memoryview(block)[at + stream:]
        else:
            self.packed = memoryview(block)[at:]
        body = _Body(self.packed)
        count = body.varint()
        if count > 1 << 24:                       # (no archive has that many files; a damaged count must not loop for ever)
            raise UnpackError("damaged block")
        self.index = []                           # (name, size, crc, recipe length, skeleton length, data length)
        self.image_info = []                      # per file: None, or (kind, row bytes, bytes per pixel, coded length)
        for _ in range(count):
            name = body.read(body.varint()).decode("utf-8", "surrogateescape")
            self.index.append((name, *(body.varint() for _ in range(5))))
            info = None
            if self.has_images:
                kind = body.varint()
                if kind:
                    info = (kind, body.varint(), body.varint(), body.varint())
            self.image_info.append(info)
        self.start = body.total                   # where the recipes begin in the body
        self.n_recipes = sum(e[3] for e in self.index)
        self.n_skeletons = sum(e[4] for e in self.index)
        rest = self.n_recipes + self.n_skeletons + sum(e[5] for e in self.index)
        if self.start + rest > MAX_BLOCK:
            raise UnpackError("damaged block")
        self._check_images()
        body.skip(rest)                           # decodes (and so checks) everything: CRC of the xz stream, its length
        body.finish()

    def _check_images(self) -> None:
        """what the index says about the images must be possible, before anything is allocated or decoded"""
        coded = pixels = 0
        for entry, info in zip(self.index, self.image_info):
            if not info:
                continue
            kind, rowbytes, bpp, length = info
            rows = entry[5]                       # the data of an image in the xz stream is one filter byte per row
            if (kind not in (imgcoder.KIND_VALUES, imgcoder.KIND_RESIDUAL, imgcoder.KIND_STORED) or not rows or not rowbytes
                    or not 1 <= bpp <= 8 or rows * rowbytes > MAX_FILE or (kind == imgcoder.KIND_STORED and length != rows * rowbytes)):
                raise UnpackError("damaged block")
            coded += length
            pixels += rows * rowbytes
        if coded != len(self.coded) or pixels > MAX_BLOCK:
            raise UnpackError("damaged block")

    def names(self) -> list[str]:
        return [e[0] for e in self.index]

    def files(self, back=None, img=None):
        """yields (name, original bytes, None), or (name, None, what went wrong) for a file that cannot be rebuilt exactly;
        a wrong file is never yielded. `img` is the image coder (imgcoder.backend(), made when the first image needs it).
        Images are decoded a few at a time ahead of the file being rebuilt (the models run in threads, which the C library
        does not hold the interpreter for); the files still come out in the order of the block."""
        back = back or backend()
        body = _Body(self.packed)
        body.skip(self.start)
        recipes, skeletons = body.read(self.n_recipes), body.read(self.n_skeletons)
        has_images = any(self.image_info)
        pool = ThreadPoolExecutor(min(4, os.cpu_count() or 1)) if has_images else None
        gate, problem_img = _Gate(IMG_MODEL_BUDGET), None
        window, ahead = deque(), 0                # prepared files, in order; pixel bytes being decoded ahead
        at_recipe = at_skeleton = at_coded = nxt = 0
        try:
            while nxt < len(self.index) or window:
                while nxt < len(self.index):
                    name, size, crc, n_recipe, n_skeleton, n_data = self.index[nxt]
                    info = self.image_info[nxt]
                    pixels = n_data * info[1] if info else 0
                    if window and not (info and pixels <= SMALL and ahead + pixels <= IMG_LOOKAHEAD and len(window) < 8):
                        break                     # (only small images are prepared ahead; everything else is taken alone)
                    recipe, skeleton = recipes[at_recipe:at_recipe + n_recipe], skeletons[at_skeleton:at_skeleton + n_skeleton]
                    at_recipe, at_skeleton = at_recipe + n_recipe, at_skeleton + n_skeleton
                    data = body.read(n_data)
                    held = 0                      # pixel bytes this file will hold in memory while it is decoded
                    if info:
                        coded = self.coded[at_coded:at_coded + info[3]]
                        at_coded += info[3]
                        if img is None and problem_img is None:
                            try:
                                img = imgcoder.backend()
                            except imgcoder.ImgError as e:
                                problem_img = str(e)
                        if problem_img is None and self.made_with.split("; ")[-1] != img.version:
                            problem_img = (f"the images were coded by '{self.made_with.split('; ')[-1]}', "
                                           f"the image coder here is '{img.version}'")
                        if problem_img:
                            work = problem_img
                        else:
                            work = pool.submit(self._decode_image, img, gate, info, data, coded)
                            held = pixels
                            ahead += held
                    else:
                        work = data
                    window.append((name, size, crc, recipe, skeleton, work, held))
                    nxt += 1
                name, size, crc, recipe, skeleton, work, held = window.popleft()
                ahead -= held
                try:
                    if isinstance(work, str):
                        raise UnpackError(work)
                    data = work.result() if hasattr(work, "result") else work
                    raw = rebuild(Unpacked(recipe, skeleton, data), back)
                except (UnpackError, imgcoder.ImgError) as e:
                    yield name, None, str(e)
                    continue
                if len(raw) != size or zlib.crc32(raw) != crc:
                    yield name, None, (f"'{name}' could not be rebuilt exactly (made with {self.made_with}, "
                                       f"this is {back.version}" + (f"; {img.version}" if has_images and img else "") + ")")
                    continue
                yield name, raw, None
        finally:
            if pool:
                pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _decode_image(img, gate, info, types, coded):
        """the filtered rows of a PNG: its pixels (decoded) filtered again with the filter byte of every row"""
        kind, rowbytes, bpp, _ = info
        rows = len(types)
        with gate(0 if kind == imgcoder.KIND_STORED else imgcoder.model_bytes(rows * rowbytes)):
            pixels = imgcoder.decode_image(img, kind, coded, rows * rowbytes, rowbytes, bpp)
        return img.filter(pixels, types, rows, rowbytes, bpp)


def read_block(block: bytes, back=None):
    """yields (name, original bytes); raises UnpackError rather than give a wrong file"""
    for name, raw, problem in Block(block).files(back):
        if problem:
            raise UnpackError(problem)
        yield name, raw


# ---------------------------------------------------------------- what `omni compress` calls

def may_unpack(raw: bytes) -> bool:
    """does this file start like one that holds deflate data (PNG, gzip, zip, PDF)?"""
    return raw[:8] == b"\x89PNG\r\n\x1a\n" or raw[:2] == b"\x1f\x8b" or raw[:4] == b"PK\x03\x04" or raw[:5] == b"%PDF-"


_BIG = object()


def _judge(raw: bytes, back, small: int | None = None):
    """(recipe, skeleton, length of the unpacked data) if unpacking this file is worth it, None if not, _BIG if the file
    unpacks to more than `small` bytes (it is then judged on its own, without that limit). The data is not kept."""
    try:
        u = analyze(raw, back, small)
        return (u.recipe, u.skeleton, len(u.data)) if u and worth(raw, u) else None
    except _TooBig:
        return _BIG
    except Exception:  # noqa: BLE001 - a file this cannot make sense of simply stays as it is
        return None


def pack_files(files: list, back=None, workers: int | None = None, stats: dict | None = None):
    """files: [(name, bytes)]. Looks inside each one, takes those where the unpacked form is really smaller, and returns
    (block, [indexes into `files` of the files taken]); (b"", []) if there are none. Every file taken has been rebuilt
    from the block and compared before this returns. The result does not depend on `workers`. `stats`, if given, is filled
    with what went to the image model: "images" (how many) and "coded" (bytes).

    `omni compress` calls this once per archive. Memory stays bounded however much data a project holds:
      - files that unpack to no more than SMALL are looked at several at a time; a bigger one is looked at alone, so that
        the unpacked data of two big files (and two xz runs over them) are never in memory together;
      - the unpacked data is not kept after a file has been judged: it is made again when the block is written, one file
        at a time, and the self-check reads the block back one file at a time;
      - at most MAX_ENCODE bytes go into the block (files beyond that stay as they are)."""
    back = back or backend()
    todo = [i for i, (_, raw) in enumerate(files) if may_unpack(raw)]
    workers = workers or min(4, os.cpu_count() or 1)      # each xz run in worth() reserves a lot of address space
    judged = {}
    with ThreadPoolExecutor(workers) as pool:
        for at in range(0, len(todo), 2 * workers):
            window = todo[at:at + 2 * workers]
            judged.update(zip(window, pool.map(lambda i: _judge(files[i][1], back, SMALL), window)))
    kept, total = [], 0
    for i in todo:                                        # in the order of the files, whatever `workers` was
        found = judged[i]
        if found is _BIG:
            if total >= MAX_ENCODE:
                continue
            found = _judge(files[i][1], back)
        if found is None:
            continue
        size = len(found[0]) + len(found[1]) + found[2]
        if total + size <= MAX_ENCODE:
            kept.append((i, found))
            total += size
    del judged
    images, img = _code_images(files, kept, back, workers) if kept and _images_allowed() else ({}, None)
    if stats is not None:
        stats.update(images=len(images), pixels=sum(len(r[0]) * r[2] for r in images.values()),
                     coded=sum(len(r[4]) for r in images.values()))
    for _ in range(2):                                    # a second try only if a check fails
        if not kept:
            return b"", []
        entries = []
        for i, (recipe, skeleton, length) in kept:
            r = images.get(i)
            entries.append((files[i][0], files[i][1], recipe, skeleton, len(r[0]) if r else length,
                            (r[1], r[2], r[3], r[4]) if r else None))

        def data_of(k):
            r = images.get(kept[k][0])
            if r:
                return r[0]                               # the filter byte of every row (the pixels are coded separately)
            try:
                u = analyze(entries[k][1], back)
            except Exception as e:  # noqa: BLE001
                raise UnpackError(f"'{entries[k][0]}' could not be unpacked again: {e}") from None
            if u is None or (u.recipe, u.skeleton) != (entries[k][2], entries[k][3]):
                raise UnpackError(f"'{entries[k][0]}' gave a different result the second time")
            return u.data

        block = _write_block(back, entries, data_of, img.version if any(e[5] for e in entries) else None)
        bad = {k for k, (name, raw, problem) in enumerate(Block(block).files(back, img))
               if problem or raw != files[kept[k][0]][1]}
        if not bad:
            return block, [i for i, _ in kept]
        kept = [x for k, x in enumerate(kept) if k not in bad]
    return b"", []


def _images_allowed() -> bool:
    """OMNI_UNPACK_IMAGES=0 keeps the pixels of PNG images with xz (blocks are then UNP1 blocks, as before the image model)"""
    return os.environ.get("OMNI_UNPACK_IMAGES", "").strip().lower() not in ("0", "off", "no", "false")


def _code_images(files: list, kept: list, back, workers: int):
    """({file index: (filter byte of every row, kind, row bytes, bytes per pixel, coded pixels)}, the image coder) for the PNG
    files of `kept` whose pixels go to the image model: the first ones in order, up to IMG_CAP pixel bytes (a file that cannot
    be taken stays with xz). One image is coded without looking at the others, so the result does not depend on `workers`.
    Images of up to SMALL bytes are coded several at a time (the models that run together fit IMG_MODEL_BUDGET); a bigger one
    alone. Nothing here is a reason to fail: whatever cannot be coded is left to xz."""
    try:
        img = imgcoder.backend()
    except imgcoder.ImgError:
        return {}, None
    found = dict(kept)
    wanted, used = [], 0
    for i, (recipe, skeleton, length) in kept:
        raw = files[i][1]
        try:
            one_stream = raw[:8] == b"\x89PNG\r\n\x1a\n" and _get(recipe, 0)[0] == 1
        except UnpackError:
            one_stream = False
        layout = imgcoder.png_layout(raw, length) if one_stream else None
        if not layout:
            continue
        pixels = layout[0] * layout[1]
        if pixels <= IMG_MAX_ONE and used + pixels <= IMG_CAP:
            used += pixels
            wanted.append((i, layout, pixels))
    gate = _Gate(IMG_MODEL_BUDGET)

    def job(item):
        i, layout, _ = item
        try:
            u = analyze(files[i][1], back)
            if u is None or (u.recipe, u.skeleton) != found[i][:2]:
                return None
            split = img.unfilter(u.data, *layout)
            del u
            if split is None:
                return None
            pixels, types = split
            with gate(imgcoder.model_bytes(len(pixels))):
                kind, coded = imgcoder.encode_image(img, pixels, layout[1], layout[2])
            return bytes(types), kind, layout[1], layout[2], coded
        except Exception:  # noqa: BLE001
            return None

    out, coded_total, at = {}, 0, 0
    with ThreadPoolExecutor(workers) as pool:
        while at < len(wanted):
            if wanted[at][2] > SMALL:
                batch = wanted[at:at + 1]
                results = [job(batch[0])]
            else:
                end = at
                while end < len(wanted) and end - at < 2 * workers and wanted[end][2] <= SMALL:
                    end += 1
                batch = wanted[at:end]
                results = list(pool.map(job, batch))
            at += len(batch)
            for item, r in zip(batch, results):
                if r is None:
                    continue
                if coded_total + len(r[0]) + len(r[4]) > IMG_CODED_MAX:
                    return out, img                       # no more room: this image and the ones after it stay with xz
                coded_total += len(r[0]) + len(r[4])
                out[item[0]] = r
    return out, img
