"""
SATISH — the public, documented container format OMNI writes and reads.

This module is the reference implementation of the spec in
docs/satish-format.md. Keep the two in sync: if you change the byte layout
here, update the doc in the same change.

Format v3 is a three-lane multi-codec container. Every file gets its own
manifest entry recording which codec compressed it, and lands in one of
three payload lanes:
  - omni_python payload  — ONE combined payload for all Python files,
    encoded by the trained engine with full cross-file context. SATISH
    never looks inside it, that's the engine's job.
  - generic stream payload — ONE combined zstd payload for all other
    compressible files (docs, configs, structured text, ...), so the
    generic codec can also see redundancy *across* files instead of
    compressing each one in isolation (see codecs.py's module docstring
    for why this matters).
  - store payloads — one independent, uncompressed payload per file for
    formats that are already compressed (images, archives, media).

An archive made by an engine that has its own lane for those files stores them as codec "engine_stream" instead
(one payload, written by the engine) and is format v4. Files whose zlib data was unpacked (codec "unpacked", see
unpack.py) share one more payload, after the store payloads, and the archive is format v5. Every other archive stays v3.

A checksum per file catches corruption before it's silently mis-decoded,
independent of which lane produced that file.
"""

from __future__ import annotations

import json
import struct
import zlib
from dataclasses import dataclass

from .codecs import CODEC_ENGINE_STREAM, CODEC_GENERIC_STREAM, CODEC_OMNI_PYTHON, CODEC_STORE, CODEC_UNPACKED

MAGIC = b"SATI"
FORMAT_VERSION = 3                 # what an archive without an engine stream is written as
FORMAT_VERSION_ENGINE_STREAM = 4   # an archive with an "engine_stream" codec (older omni refuses it)
FORMAT_VERSION_UNPACKED = 5        # an archive with an "unpacked" codec, and the extra payload that goes with it
SUPPORTED_VERSIONS = (FORMAT_VERSION, FORMAT_VERSION_ENGINE_STREAM, FORMAT_VERSION_UNPACKED)


@dataclass
class FileEntry:
    path: str
    file_type: str
    codec: str
    codec_version: int
    original_size: int
    checksum: str  # hex CRC32 of the original (decompressed) file bytes
    offset: int | None = None  # zstd_stream entries only: start within the
                                # decompressed generic stream


@dataclass
class ParsedSatish:
    generation: str
    generation_year: int
    engine_format_version: int
    root: str
    entries: list[FileEntry]
    omni_python_payload: bytes
    generic_stream_payload: bytes
    store_payloads: list[bytes]  # aligned, in order, with codec=="store" entries
    format_version: int = FORMAT_VERSION
    unpacked_payload: bytes = b""  # one block for all codec=="unpacked" entries (format v5 only)


def extension_for(generation: str) -> str:
    return f".satish_{generation.lower()}"


def checksum_of(data: bytes) -> str:
    return f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"


def pack(generation: str, generation_year: int, engine_format_version: int,
         root: str, entries: list[FileEntry], omni_python_payload: bytes,
         generic_stream_payload: bytes, store_payloads: list[bytes], unpacked_payload: bytes = b"") -> bytes:
    manifest = zlib.compress(
        json.dumps({
            "root": root,
            "files": [
                {
                    "path": e.path, "type": e.file_type, "codec": e.codec,
                    "codec_version": e.codec_version,
                    "original_size": e.original_size, "checksum": e.checksum,
                    **({"offset": e.offset} if e.offset is not None else {}),
                }
                for e in entries
            ],
        }).encode("utf-8"), 9,
    )
    gen_bytes = generation.lower().encode("utf-8")

    out = bytearray()
    out += MAGIC
    if any(e.codec == CODEC_UNPACKED for e in entries):
        version = FORMAT_VERSION_UNPACKED
    elif any(e.codec == CODEC_ENGINE_STREAM for e in entries):
        version = FORMAT_VERSION_ENGINE_STREAM
    else:
        version = FORMAT_VERSION
    if unpacked_payload and version != FORMAT_VERSION_UNPACKED:
        raise ValueError("an unpacked payload without unpacked files")
    out += struct.pack(">B", version)
    out += struct.pack(">B", len(gen_bytes)) + gen_bytes
    out += struct.pack(">H", generation_year)
    out += struct.pack(">B", engine_format_version)
    out += struct.pack(">I", len(manifest)) + manifest
    out += struct.pack(">I", len(omni_python_payload)) + omni_python_payload
    out += struct.pack(">I", len(generic_stream_payload)) + generic_stream_payload
    out += struct.pack(">I", len(store_payloads))
    for payload in store_payloads:
        out += struct.pack(">I", len(payload)) + payload
    if version == FORMAT_VERSION_UNPACKED:
        out += struct.pack(">I", len(unpacked_payload)) + unpacked_payload
    return bytes(out)


def parse(data: bytes) -> ParsedSatish:
    """Unwrap a SATISH header. Does not touch the engine or the generic
    codecs — payloads are returned opaque/still-encoded.

    Raises ValueError for anything that isn't a complete, well-formed
    archive: wrong magic or version, truncation, trailing data, or a
    manifest that doesn't make sense. Where an archive wants its files
    written is NOT judged here; the CLI checks that before writing."""
    if data[:4] != MAGIC:
        raise ValueError("not a SATISH file (bad magic bytes)")
    if len(data) < 5:
        raise ValueError("damaged or truncated archive (no format version)")
    if data[4] not in SUPPORTED_VERSIONS:
        raise ValueError(
            f"unsupported SATISH format version {data[4]} "
            f"(this omni build supports v{SUPPORTED_VERSIONS[0]} to v{SUPPORTED_VERSIONS[-1]}) — update omni"
        )
    try:
        return _parse_body(data)
    except Exception as e:  # noqa: BLE001 - every failure here means the same thing
        raise ValueError(f"damaged or truncated archive ({e})") from e


def _parse_body(data: bytes) -> ParsedSatish:
    pos = 5

    def take(n: int) -> bytes:
        nonlocal pos
        if n > len(data) - pos:
            raise ValueError("it ends too early")
        chunk = data[pos:pos + n]
        pos += n
        return chunk

    def number(fmt: str) -> int:
        return struct.unpack(fmt, take(struct.calcsize(fmt)))[0]

    generation = take(number(">B")).decode("utf-8")
    gen_year = number(">H")
    engine_fmt = number(">B")
    manifest = json.loads(zlib.decompress(take(number(">I"))))

    entries = [
        FileEntry(
            path=f["path"], file_type=f["type"], codec=f["codec"],
            codec_version=f["codec_version"], original_size=f["original_size"],
            checksum=f["checksum"], offset=f.get("offset"),
        )
        for f in manifest["files"]
    ]

    omni_python_payload = take(number(">I"))
    generic_stream_payload = take(number(">I"))
    store_payloads = [take(number(">I")) for _ in range(number(">I"))]
    unpacked_payload = take(number(">I")) if data[4] == FORMAT_VERSION_UNPACKED else b""
    if pos != len(data):
        raise ValueError("unexpected data after the end")

    if not isinstance(manifest["root"], str) or "\0" in manifest["root"]:
        raise ValueError("invalid root name")
    for e in entries:
        if not (isinstance(e.path, str) and e.path and "\0" not in e.path
                and isinstance(e.file_type, str) and isinstance(e.checksum, str)
                and isinstance(e.original_size, int) and e.original_size >= 0):
            raise ValueError("invalid file entry")
        if e.codec not in (CODEC_OMNI_PYTHON, CODEC_GENERIC_STREAM, CODEC_ENGINE_STREAM, CODEC_STORE, CODEC_UNPACKED):
            raise ValueError(f"unknown codec {e.codec!r}")
        if (e.codec in (CODEC_GENERIC_STREAM, CODEC_ENGINE_STREAM)
                and not (isinstance(e.offset, int) and e.offset >= 0)):
            raise ValueError("invalid stream offset")
    if sum(e.codec == CODEC_STORE for e in entries) != len(store_payloads):
        raise ValueError("stored files and their data don't match")
    has_unpacked = any(e.codec == CODEC_UNPACKED for e in entries)
    if has_unpacked != (data[4] == FORMAT_VERSION_UNPACKED):
        raise ValueError("unpacked files and the archive's format version don't match")
    engine_stream = sorted((e for e in entries if e.codec == CODEC_ENGINE_STREAM), key=lambda e: e.offset)
    if engine_stream:
        if data[4] < FORMAT_VERSION_ENGINE_STREAM:
            raise ValueError("an engine stream in a format v3 archive")
        if any(e.codec == CODEC_GENERIC_STREAM for e in entries):
            raise ValueError("two kinds of generic stream in one archive")
        position = 0
        for e in engine_stream:
            if e.offset != position:
                raise ValueError("the files of the generic stream don't follow each other")
            position += e.original_size

    return ParsedSatish(
        generation=generation,
        generation_year=gen_year,
        engine_format_version=engine_fmt,
        root=manifest["root"],
        entries=entries,
        omni_python_payload=omni_python_payload,
        generic_stream_payload=generic_stream_payload,
        store_payloads=store_payloads,
        format_version=data[4],
        unpacked_payload=unpacked_payload,
    )
