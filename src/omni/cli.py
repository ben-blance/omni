"""
OMNI command-line interface.

    omni compress <path>              -> <name>.satish_<generation>
    omni decompress <file.satish_*>   -> reconstructed file(s)
    omni info <file.satish_*>         -> header metadata, no model needed
    omni models                       -> installed model generations
    omni model register/default/update
    omni version

This module only ever talks to engines through the `engines` package, and only
ever talks to installed models through registry.py — see their docstrings for
why.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import stat
import sys
import textwrap
import threading
import time
from collections import Counter
from pathlib import Path

from . import __version__, codecs, engines, registry, remote, satish, unpack

_IGNORE_DIRS = {".git", "__pycache__", "venv", ".venv", "node_modules",
                 ".mypy_cache", ".pytest_cache", "build", "dist", ".tox"}


def _with_progress(label: str, fn, *args, **kwargs):
    """Runs a slow, non-interruptible engine call with a live elapsed-time
    indicator. Engines have no internal progress callback — compress and
    decompress are each one blocking call — so this can't show real
    percentage, only that it's still working, which is enough to stop it
    looking stuck on anything beyond a handful of files."""
    done = threading.Event()
    start = time.time()

    def spin():
        frames = "|/-\\"
        i = 0
        while not done.wait(0.5):
            elapsed = time.time() - start
            sys.stdout.write(f"\r[omni] {label}… {elapsed:.0f}s {frames[i % 4]}")
            sys.stdout.flush()
            i += 1

    t = threading.Thread(target=spin, daemon=True)
    t.start()
    try:
        return fn(*args, **kwargs)
    finally:
        done.set()
        t.join()
        sys.stdout.write("\r" + " " * 40 + "\r")
        sys.stdout.flush()


def _collect_all_files(root: Path) -> list[Path]:
    files = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in _IGNORE_DIRS for part in p.parts):
            continue
        files.append(p)
    return files


def _fail(message: str):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def _legacy_warning(neural, generation: str) -> None:
    """Shown for any generation whose engine declares a warning."""
    text = getattr(neural, "WARNING", None)
    if text:
        print(textwrap.fill(
            f"[omni] warning: '{generation}' is a legacy generation. {text}",
            width=79, subsequent_indent=" " * 7,
            break_long_words=False, break_on_hyphens=False), file=sys.stderr)


def _legacy_warning_for(entry: registry.ModelEntry) -> None:
    """The same, right after a generation is installed. If its engine isn't
    installed yet there is nothing to ask, and compress will show it later."""
    try:
        neural = engines.get(registry.engine_format_of(entry.name))
    except engines.EngineError:
        return
    _legacy_warning(neural, entry.name)


def _resolve_model(name: str | None) -> registry.ModelEntry:
    entry = registry.get(name) if name else registry.get_default()
    if entry is None:
        if name:
            _fail(f"no model generation named '{name}' is installed.\n"
                  f"       Run `omni model update {name}` to install it, or "
                  f"`omni models` to see what's installed.")
        _fail("no OMNI model installed.\n"
              "       Run `omni model update` to install the latest generation.")
    return entry


def cmd_compress(args: argparse.Namespace) -> None:
    src_path = Path(args.path)
    if not src_path.exists():
        print(f"error: {src_path} does not exist", file=sys.stderr)
        sys.exit(1)

    if src_path.is_dir():
        # "." and ".." have no usable name of their own: use the real folder's
        root_name = (src_path.name if src_path.name not in ("", "..")
                     else src_path.resolve().name or "archive")
        found = _collect_all_files(src_path)
        if not found:
            print(f"error: no files found under {src_path}", file=sys.stderr)
            sys.exit(1)
        file_paths = [(f, str(f.relative_to(src_path))) for f in found]
    else:
        root_name = src_path.stem
        file_paths = [(src_path, src_path.name)]

    entry = _resolve_model(args.model)
    engine_format = registry.engine_format_of(entry.name)
    # only what the user actually asked for; each engine has its own defaults
    options = {} if args.min_match is None else {"min_match": args.min_match}
    print(f"[omni] compressing {len(file_paths)} file(s) with model "
          f"'{entry.name}' ({entry.year}) …")

    # Classify every file up front into three lanes: Python source shares
    # one combined cross-file-context payload via the neural engine;
    # compressible non-Python files share ONE combined xz stream (so
    # redundancy ACROSS files is still visible, not just within one file);
    # already-compressed formats are stored independently, uncompressed.
    # This split is what guarantees `omni compress` never silently drops
    # a file while still competing with whole-archive tools like tar+xz.
    #
    # STORE is only a tentative, extension-based guess — every candidate
    # gets an empirical check (codecs.prefer_compression) before being
    # committed to STORE, since not every "already compressed" format
    # actually is (e.g. unoptimized PNG screenshots still have real headroom).
    #
    # A Python file only goes to the neural engine if the engine says it can
    # reproduce it byte for byte (can_represent). Anything else joins the
    # lossless xz stream.
    #
    # A STORE candidate that has an exact twin elsewhere in the archive (the
    # same bytes in another file, e.g. one test image copied into many
    # folders) joins the shared stream instead: both the xz stream and the
    # engine's stream turn a repeat into a few bytes, while storing every copy
    # would pay for each in full. Only the encoder decides this; the archive
    # format and every decoder are unchanged.
    python_items: list[tuple[str, bytes]] = []
    stream_items: list[tuple[str, str, bytes]] = []   # path, type, raw
    store_items: list[tuple[str, str, bytes]] = []    # path, type, raw
    neural = model = None   # loaded only if there is a Python file
    n_fallback = 0
    loaded = []
    for f, rel in file_paths:
        file_type, codec = codecs.classify(f)
        raw = f.read_bytes()
        twin_key = None if codec == codecs.CODEC_OMNI_PYTHON else (len(raw), hashlib.sha256(raw).digest())
        loaded.append((rel, file_type, codec, raw, twin_key))
    # Files that hold zlib data (PNG, zip, wheel, gzip, PDF, ...) are taken out first, if their data can be unpacked and
    # rebuilt exactly (unpack.py): what is left goes on as described above.
    unpacked_items: list[tuple[str, str, bytes]] = []
    unpacked_payload = b""
    if _unpacking_allowed(engine_format):
        loaded, unpacked_items, unpacked_payload = _unpack_files(loaded)
    copies = Counter(key for *_, key in loaded if key is not None)
    for rel, file_type, codec, raw, twin_key in loaded:
        if codec == codecs.CODEC_OMNI_PYTHON:
            if neural is None:
                neural = engines.get(engine_format, entry.name)
                engines.check_options(neural, options)
                model = neural.load_model(entry.model_path)
            if neural.can_represent(raw, model):
                python_items.append((rel, raw))
            else:
                n_fallback += 1
                stream_items.append((rel, file_type, raw))
        elif (codec == codecs.CODEC_STORE and copies[twin_key] < 2
              and not codecs.prefer_compression(raw)):
            store_items.append((rel, file_type, raw))
        else:
            stream_items.append((rel, file_type, raw))

    omni_python_payload = b""
    python_entries: list[satish.FileEntry] = []
    if python_items:
        _legacy_warning(neural, entry.name)
        omni_python_payload = _with_progress(
            "compressing", neural.compress, [raw for _, raw in python_items],
            model, entry.so_path, options,
        )
        for rel, raw in python_items:
            python_entries.append(satish.FileEntry(
                path=rel, file_type="python", codec=codecs.CODEC_OMNI_PYTHON,
                codec_version=engine_format,
                original_size=len(raw), checksum=satish.checksum_of(raw),
            ))

    stream_entries: list[satish.FileEntry] = []
    generic_stream_payload = b""
    generic_engine = None
    if stream_items:
        generic_engine = _generic_lane_engine(
            engine_format, entry.name, neural, sum(len(raw) for _, _, raw in stream_items))
        offset = 0
        chunks = []
        for rel, file_type, raw in stream_items:
            stream_entries.append(satish.FileEntry(
                path=rel, file_type=file_type,
                codec=codecs.CODEC_ENGINE_STREAM if generic_engine else codecs.CODEC_GENERIC_STREAM,
                codec_version=engine_format if generic_engine else codecs.CODEC_VERSION,
                original_size=len(raw), checksum=satish.checksum_of(raw), offset=offset,
            ))
            chunks.append(raw)
            offset += len(raw)
        if generic_engine:
            generic_stream_payload = _with_progress(
                "compressing the other files", generic_engine.compress_generic, chunks, entry.so_path)
        else:
            generic_stream_payload = codecs.compress_stream(chunks)

    store_entries: list[satish.FileEntry] = []
    store_payloads: list[bytes] = []
    for rel, file_type, raw in store_items:
        store_payloads.append(raw)
        store_entries.append(satish.FileEntry(
            path=rel, file_type=file_type, codec=codecs.CODEC_STORE,
            codec_version=codecs.CODEC_VERSION,
            original_size=len(raw), checksum=satish.checksum_of(raw),
        ))

    unpacked_entries = [satish.FileEntry(
        path=rel, file_type=file_type, codec=codecs.CODEC_UNPACKED, codec_version=unpack.CODEC_VERSION,
        original_size=len(raw), checksum=satish.checksum_of(raw),
    ) for rel, file_type, raw in unpacked_items]

    # Reassemble in the original walk order so `omni info` lists files the
    # way a user would expect to see them, not grouped by lane.
    by_path = {e.path: e for e in python_entries + stream_entries + store_entries + unpacked_entries}
    entries = [by_path[rel] for _, rel in file_paths]

    out_path = (Path(args.out) if args.out
                else Path(f"{root_name}{satish.extension_for(entry.name)}"))
    packed = satish.pack(entry.name, entry.year, engine_format,
                          root_name, entries, omni_python_payload,
                          generic_stream_payload, store_payloads, unpacked_payload)
    out_path.write_bytes(packed)

    orig_size = sum(e.original_size for e in entries)
    saving = (1 - len(packed) / orig_size) * 100 if orig_size else 0.0
    print(f"[omni] {orig_size:,} B -> {len(packed):,} B  ({saving:.1f}% saved)")
    if python_entries:
        print(f"[omni]   {len(python_entries)} Python file(s) via neural engine")
    if n_fallback:
        print(f"[omni]   {n_fallback} Python file(s) the neural engine can't "
              f"reproduce exactly (unusual encoding or characters) — kept "
              f"lossless in the generic stream")
    if stream_entries:
        print(f"[omni]   {len(stream_entries)} file(s) via the shared "
              f"{'engine' if generic_engine else 'xz'} stream")
    if unpacked_entries:
        print(f"[omni]   {len(unpacked_entries)} file(s) with their zlib data unpacked (rebuilt exactly on restore)")
    if store_entries:
        print(f"[omni]   {len(store_entries)} file(s) stored as-is (already compressed)")
    print(f"[omni] wrote {out_path}")


def _unpacking_allowed(engine_format: int) -> bool:
    """Unpacked files need SATISH v5, which omni 0.2.2 cannot read. Archives of the first engine format are written
    exactly as 0.2.2 wrote them, so that 0.2.2 can still open them; every later format may use it. OMNI_UNPACK=0
    turns it off (the archives are then larger, and nothing else changes)."""
    return (engine_format > registry.DEFAULT_ENGINE_FORMAT
            and os.environ.get("OMNI_UNPACK", "").strip().lower() not in ("0", "off", "no", "false"))


def _unpack_files(loaded):
    """-> (the files that are left, the files taken as (path, type, bytes), the block). See unpack.py."""
    candidates = [i for i, item in enumerate(loaded)
                  if item[2] != codecs.CODEC_OMNI_PYTHON and unpack.may_unpack(item[3])]
    if not candidates:
        return loaded, [], b""
    try:
        back = unpack.backend()
        block, taken = _with_progress("looking inside files that hold compressed data", unpack.pack_files,
                                      [(loaded[i][0], loaded[i][3]) for i in candidates], back)
    except unpack.UnpackError as e:
        print(f"[omni] note: the data inside PNG, zip and similar files is left as it is ({e})", file=sys.stderr)
        return loaded, [], b""
    taken = {candidates[k] for k in taken}
    items = [(loaded[i][0], loaded[i][1], loaded[i][3]) for i in sorted(taken)]
    return [item for i, item in enumerate(loaded) if i not in taken], items, block


def _decode_unpacked(parsed: satish.ParsedSatish):
    """The bytes of every "unpacked" entry, in order; None for a file that could not be rebuilt exactly (the reason is
    printed). The other files are still restored."""
    wanted = [e.path for e in parsed.entries if e.codec == codecs.CODEC_UNPACKED]
    try:
        block = unpack.Block(parsed.unpacked_payload)
        back = unpack.backend()
        if block.names() != wanted:
            raise unpack.UnpackError("its files are not the ones the archive lists")
    except unpack.UnpackError as e:
        print(f"[omni] the unpacked files cannot be restored ({e})", file=sys.stderr)
        return [None] * len(wanted)
    results = _with_progress("rebuilding unpacked files", lambda: list(block.files(back)))
    problems = [problem for _, _, problem in results if problem]
    for problem in problems[:3]:
        print(f"[omni] {problem}", file=sys.stderr)
    if len(problems) > 3:
        print(f"[omni] … and {len(problems) - 3} more files that could not be rebuilt", file=sys.stderr)
    return [raw for _, raw, _ in results]


def _generic_lane_engine(engine_format: int, generation: str, neural, total: int):
    """The engine to compress the non-Python files with, or None for the standard xz stream. An engine may offer its own
    lane for them (compress_generic / decompress_generic, see engines/__init__.py); it is used when the engine is
    installed and the data is no larger than the engine's GENERIC_MAX_BYTES."""
    try:
        if neural is None:
            if not engines.is_installed(engine_format):
                return None
            neural = engines.get(engine_format, generation)
    except engines.EngineError:
        return None
    if not (callable(getattr(neural, "compress_generic", None)) and callable(getattr(neural, "decompress_generic", None))):
        return None
    return neural if total <= getattr(neural, "GENERIC_MAX_BYTES", 0) else None


def _decode_generic_engine(parsed: satish.ParsedSatish):
    """Decode an "engine_stream" payload -> the concatenated bytes, or None if the data is damaged. A missing engine
    ends the command with nothing written."""
    stream = sorted((e for e in parsed.entries if e.codec == codecs.CODEC_ENGINE_STREAM), key=lambda e: e.offset)
    entry = registry.get(parsed.generation)
    if entry is None:
        _fail(f"model generation '{parsed.generation}' is not installed.\n"
              f"       Run `omni model update {parsed.generation}`, or register it "
              f"manually with `omni model register`.")
    neural = engines.get(parsed.engine_format_version, parsed.generation)
    if not callable(getattr(neural, "decompress_generic", None)):
        _fail(f"the installed engine for format v{parsed.engine_format_version} cannot read this archive's "
              f"generic stream. Run `omni model update {parsed.generation}`, or upgrade omni.")
    try:
        return _with_progress("decompressing the other files", neural.decompress_generic,
                              parsed.generic_stream_payload, [e.original_size for e in stream], entry.so_path)
    except engines.EngineError:
        raise
    except Exception as e:  # noqa: BLE001 - the other files can still be restored
        print(f"[omni] the engine's generic stream is damaged ({e})", file=sys.stderr)
        return None


def _read_archive(path: Path) -> satish.ParsedSatish:
    try:
        return satish.parse(path.read_bytes())
    except ValueError as e:
        _fail(f"{path}: {e}")


def _destinations(parsed: satish.ParsedSatish, out: str | None):
    """Where the files will be restored: (folder or None, one path per entry).
    Checked for every entry before anything is written. Without --out an
    archive can only write inside the current folder; with it, only there."""
    entries = parsed.entries
    if len(entries) == 1 and "/" not in entries[0].path:   # one file, under its own name
        name = entries[0].path
        if not out and name in (".", ".."):
            _fail(f"the archive's file name {name!r} isn't usable — nothing restored")
        return None, [Path(out) if out else Path(name)]
    if out:
        out_dir = Path(out)
    else:
        if parsed.root == ".." or "/" in parsed.root:
            _fail(f"this archive asks to be restored into {parsed.root!r}, outside "
                  f"the current folder — nothing restored. Use --out to choose "
                  f"where it goes.")
        out_dir = Path(parsed.root)   # "" or "." means the current folder
    resolved = out_dir.resolve()
    destinations = []
    for e in entries:
        dest = (out_dir / e.path).resolve()
        if resolved not in dest.parents:
            _fail(f"archive entry {e.path!r} escapes the output directory — "
                  f"nothing restored")
        destinations.append(dest)
    return out_dir, destinations


def _decode_python(parsed: satish.ParsedSatish):
    """Decode the neural payload -> (files or None, engine). None means the
    data couldn't be decoded. A missing engine or model, or one that doesn't
    belong to this archive, ends the command with nothing written."""
    sizes = [e.original_size for e in parsed.entries
             if e.codec == codecs.CODEC_OMNI_PYTHON]
    entry = registry.get(parsed.generation)
    if entry is None:
        _fail(f"model generation '{parsed.generation}' is not installed.\n"
              f"       Run `omni model update {parsed.generation}`, or register it "
              f"manually with `omni model register`.")
    # the engine is chosen by the archive's own format number
    neural = engines.get(parsed.engine_format_version, parsed.generation)
    print(f"[omni] decompressing with model '{entry.name}' ({entry.year}) …")
    try:
        model = neural.load_model(entry.model_path)
    except engines.EngineError:
        raise
    except Exception as e:  # noqa: BLE001
        _fail(f"cannot use model '{entry.name}': {e}")
    files = mismatch = None
    try:
        check = getattr(neural, "verify_payload", None)
        mismatch = check(parsed.omni_python_payload, model, sizes) if check else None
        if not mismatch:
            files = _with_progress(
                "decompressing", neural.decompress,
                parsed.omni_python_payload, model, entry.so_path,
            )
            if len(files) != len(sizes):
                raise ValueError(f"expected {len(sizes)} files, got {len(files)}")
    except engines.EngineError:
        raise
    except Exception as e:  # noqa: BLE001 - the other files can still be restored
        print(f"[omni] the neural engine could not decode this archive "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        files = None
    if mismatch:
        _legacy_warning(neural, entry.name)
        _fail(f"{mismatch} — nothing restored")
    return files, neural


def _write_file(dest: Path, content: bytes) -> None:
    """All or nothing: written beside the destination, then moved into place, so
    an interrupted write never leaves half a file or ruins an existing one."""
    target = dest.resolve()
    tmp = target.parent / f".omni-{secrets.token_hex(8)}.tmp"
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(content)
        if target.is_file():
            os.chmod(tmp, stat.S_IMODE(target.stat().st_mode))
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()


def cmd_decompress(args: argparse.Namespace) -> None:
    in_path = Path(args.file)
    if not in_path.exists():
        print(f"error: {in_path} does not exist", file=sys.stderr)
        sys.exit(1)

    parsed = _read_archive(in_path)
    out_dir, destinations = _destinations(parsed, args.out)

    python_files = neural = None
    if any(e.codec == codecs.CODEC_OMNI_PYTHON for e in parsed.entries):
        python_files, neural = _decode_python(parsed)
    if any(e.codec == codecs.CODEC_ENGINE_STREAM for e in parsed.entries):
        generic_stream = _decode_generic_engine(parsed)
    else:
        try:
            generic_stream = codecs.decompress_stream(parsed.generic_stream_payload)
        except Exception as e:  # noqa: BLE001
            print(f"[omni] the generic stream is damaged ({e})", file=sys.stderr)
            generic_stream = None

    unpacked_files = (_decode_unpacked(parsed)
                      if any(e.codec == codecs.CODEC_UNPACKED for e in parsed.entries) else [])
    py_i = store_i = unpacked_i = written = 0
    failed: list[str] = []
    neural_failed = unpack_failed = False
    for e, dest in zip(parsed.entries, destinations):
        content = None
        if e.codec == codecs.CODEC_OMNI_PYTHON:
            if python_files is not None:
                content = python_files[py_i]
            py_i += 1
        elif e.codec in (codecs.CODEC_GENERIC_STREAM, codecs.CODEC_ENGINE_STREAM):
            if generic_stream is not None:
                content = generic_stream[e.offset:e.offset + e.original_size]
        elif e.codec == codecs.CODEC_UNPACKED:
            content = unpacked_files[unpacked_i]
            unpacked_i += 1
        else:
            content = parsed.store_payloads[store_i]
            store_i += 1

        # only bytes that match what was compressed ever reach the disk
        if (content is None or len(content) != e.original_size
                or satish.checksum_of(content) != e.checksum):
            failed.append(e.path)
            neural_failed = neural_failed or e.codec == codecs.CODEC_OMNI_PYTHON
            unpack_failed = unpack_failed or e.codec == codecs.CODEC_UNPACKED
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            _write_file(dest, content)
            written += 1
        except OSError as err:
            print(f"[omni] cannot write {dest}: {err}", file=sys.stderr)
            failed.append(e.path)

    if failed:
        shown = ", ".join(failed[:10])
        if len(failed) > 10:
            shown += f" … and {len(failed) - 10} more"
        print(f"error: {len(failed)} of {len(parsed.entries)} file(s) could not be "
              f"restored (checksum mismatch or not decodable) and were NOT "
              f"written: {shown}", file=sys.stderr)
        reasons = "the archive is damaged"
        if unpack_failed:
            reasons += ", or omni's zlib or image library gives different results on this computer (see above)"
        if neural_failed:
            reasons += (", it was made on a computer that calculates differently, "
                        "or an older omni made it from a file it couldn't represent")
        print(f"       Possible reasons: {reasons}.", file=sys.stderr)
        if neural_failed:
            _legacy_warning(neural, parsed.generation)
        if written:
            print(f"[omni] {written} file(s) that passed their check were restored",
                  file=sys.stderr)
        sys.exit(1)

    if out_dir is None:
        print(f"[omni] wrote {destinations[0]}")
    else:
        print(f"[omni] reconstructed {len(parsed.entries)} file(s) into {out_dir}/")


def cmd_info(args: argparse.Namespace) -> None:
    in_path = Path(args.file)
    parsed = _read_archive(in_path)
    orig_total = sum(e.original_size for e in parsed.entries)

    print(f"SATISH format version : {parsed.format_version}")
    print(f"Model generation      : {parsed.generation} ({parsed.generation_year})")
    print(f"Engine format version : {parsed.engine_format_version}")
    print(f"Root                  : {parsed.root}")
    print(f"Files                 : {len(parsed.entries)}")
    print(f"Original size         : {orig_total:,} B")
    print(f"Archive size          : {in_path.stat().st_size:,} B")

    print("\nCodecs:")
    for codec, count in Counter(e.codec for e in parsed.entries).most_common():
        print(f"  {codec:<15} {count:>5} file(s)")

    print("\nBy type:")
    for t, count in Counter(e.file_type for e in parsed.entries).most_common():
        print(f"  {t:<15} {count:>5}")

    needs_model = any(e.codec in (codecs.CODEC_OMNI_PYTHON, codecs.CODEC_ENGINE_STREAM) for e in parsed.entries)
    entry = registry.get(parsed.generation) if needs_model else None
    print(f"\nModel installed       : "
          f"{'not needed' if not needs_model else ('yes' if entry else 'no')}")


def cmd_version(_args: argparse.Namespace) -> None:
    formats = ", ".join(f"v{v}" for v in engines.available_formats())
    print(f"omni {__version__}  (SATISH formats v{satish.SUPPORTED_VERSIONS[0]} and v{satish.SUPPORTED_VERSIONS[-1]}, "
          f"engine formats {formats})")


def cmd_models(_args: argparse.Namespace) -> None:
    models = registry.list_models()
    if not models:
        print("No models installed. Run `omni model update` to install the latest generation.")
        return
    print("Installed models:\n")
    default = registry.get_default()
    for m in sorted(models, key=lambda m: -m.year):
        tag = "   default" if default and m.name == default.name else ""
        print(f"  * {m.name.capitalize():<12} {m.year}{tag}")
    if default:
        print(f"\nDefault: {default.name.capitalize()}")


def cmd_model_register(args: argparse.Namespace) -> None:
    try:
        entry = registry.register(args.name, args.year, args.model_path, args.so,
                                   set_default=args.default,
                                   engine_format=args.engine_format)
    except FileNotFoundError as e:
        print(f"error: file not found: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"[omni] registered '{entry.name}' ({entry.year})"
          f"{' as default' if entry.is_default else ''}")
    _legacy_warning_for(entry)


def cmd_model_default(args: argparse.Namespace) -> None:
    try:
        registry.set_default(args.name)
    except KeyError:
        print(f"error: no such model '{args.name}'", file=sys.stderr)
        sys.exit(1)
    print(f"[omni] default model set to '{args.name}'")


def cmd_model_update(args: argparse.Namespace) -> None:
    wanted = f"generation '{args.name}'" if args.name else "the latest generation"
    print(f"[omni] checking {remote._repo()} for {wanted} …")
    try:
        result = remote.update(args.name, force=args.force)
    except remote.UpdateError as e:
        _fail(f"{e}\n       Your installed generations and default are unchanged.")
    entry, before, after = result.entry, result.previous_default, result.default
    state = "is installed" if result.changed else "is already installed and up to date"
    print(f"[omni] '{entry.name}' ({entry.year}) {state}")
    # a change of default is always announced
    if before and after != before:
        print(f"[omni] default generation changed: {before} -> {after}. Archives "
              f"made with '{before}' still open; `omni model default {before}` "
              f"switches back.")
    elif after != entry.name:
        print(f"[omni] your default stays '{after}' (`omni model default "
              f"{entry.name}` would change it)")
    else:
        print(f"[omni] default generation: {after}")
    _legacy_warning_for(entry)


def cmd_engine_install(args: argparse.Namespace) -> None:
    """Kept for older instructions: `model update` installs engines itself."""
    default = registry.get_default()
    print("[omni] `omni model update` installs engines itself; running it now.")
    cmd_model_update(argparse.Namespace(name=default.name if default else None,
                                        force=args.force))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="omni", description="OMNI — neural source-code compression")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("compress", help="Compress a file or directory")
    c.add_argument("path")
    c.add_argument("--model", default=None, help="Model generation to use (default: your default generation)")
    c.add_argument("--out", default=None, help="Output archive path")
    # advanced tuning knob that only some engines understand, so not advertised
    c.add_argument("--min-match", type=int, default=None, help=argparse.SUPPRESS)
    c.set_defaults(func=cmd_compress)

    d = sub.add_parser("decompress", help="Decompress a .satish_* archive")
    d.add_argument("file")
    d.add_argument("--out", default=None, help="Output path/directory")
    d.set_defaults(func=cmd_decompress)

    i = sub.add_parser("info", help="Show metadata about a .satish_* archive (no model needed)")
    i.add_argument("file")
    i.set_defaults(func=cmd_info)

    v = sub.add_parser("version", help="Show CLI/format version")
    v.set_defaults(func=cmd_version)

    m = sub.add_parser("models", help="List installed model generations")
    m.set_defaults(func=cmd_models)

    mg = sub.add_parser("model", help="Manage model generations")
    msub = mg.add_subparsers(dest="model_command", required=True)

    mr = msub.add_parser("register", help="Register a local model as a generation (offline/dev use)")
    mr.add_argument("name", help="Generation name (letters and digits)")
    mr.add_argument("year", type=int)
    mr.add_argument("model_path")
    mr.add_argument("--so", default=None, help="Path to the matching arithmetic_coder shared library")
    mr.add_argument("--default", action="store_true")
    mr.add_argument("--engine-format", type=int,
                    default=registry.DEFAULT_ENGINE_FORMAT,
                    help="Payload format this generation writes (default: %(default)s)")
    mr.set_defaults(func=cmd_model_register)

    md = msub.add_parser("default", help="Set the default model generation")
    md.add_argument("name")
    md.set_defaults(func=cmd_model_default)

    mu = msub.add_parser("update", help="Install the latest generation, with everything it needs")
    mu.add_argument("name", nargs="?", default=None,
                    help="a particular generation (default: the latest recommended one)")
    mu.add_argument("--force", action="store_true", help="Re-download and reinstall even if already installed")
    mu.set_defaults(func=cmd_model_update)

    eg = sub.add_parser("engine", help="Manage the compression engine")
    esub = eg.add_subparsers(dest="engine_command", required=True)

    ei = esub.add_parser("install", help="Same as `model update` for your default generation")
    ei.add_argument("--force", action="store_true", help="Reinstall even if already installed")
    ei.set_defaults(func=cmd_engine_install)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except engines.EngineError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
