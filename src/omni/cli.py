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
import json
import os
import secrets
import stat
import subprocess
import sys
import textwrap
import threading
import time
from collections import Counter
from pathlib import Path

from . import __version__, _memory, codecs, engines, registry, remote, satish, unpack

_IGNORE_DIRS = {".git", "__pycache__", "venv", ".venv", "node_modules",
                 ".mypy_cache", ".pytest_cache", "build", "dist", ".tox"}


class _Live:
    """The one live line for everything that is running now. Lanes of a command that do not depend on each other run side by side
    (see _Lane); each slow call registers here. With one call the line is: its label, the seconds, a spinner and, if its engine reports
    progress, the percentage and the time left. With several, the seconds and the spinner come first and every call follows, in the
    order they began (the neural engine's percentage and time left first, as it is the one that takes longest)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._ops: list = []          # (label, status) of every call running; status: () -> str or None
        self._start = 0.0
        self._stop = None
        self._thread = None

    def begin(self, label: str, status):
        op = (label, status)
        with self._lock:
            if not self._ops:
                self._start = time.time()
                self._stop = threading.Event()
                self._thread = threading.Thread(target=self._spin, args=(self._stop,), daemon=True)
                self._thread.start()
            self._ops.append(op)
        return op

    def end(self, op) -> None:
        with self._lock:
            self._ops.remove(op)
            stop, thread = (None, None) if self._ops else (self._stop, self._thread)
        if thread is not None:
            stop.set()
            thread.join()
            sys.stdout.write("\r" + " " * 79 + "\r")
            sys.stdout.flush()

    def _spin(self, stop) -> None:
        frames = "|/-\\"
        i = 0
        while not stop.wait(0.5):
            with self._lock:
                ops, start = list(self._ops), self._start
            if not ops:
                continue
            elapsed = time.time() - start
            if len(ops) == 1:
                label, status = ops[0]
                text = f"[omni] {label}… {elapsed:.0f}s {frames[i % 4]}{status() if status else ''}"
            else:
                ops.sort(key=lambda op: op[1] is None)      # the call that reports its progress first (stable: else in order of start)
                text = (f"[omni] {elapsed:.0f}s {frames[i % 4]}  "
                        + "; ".join(label + (status() if status else "") for label, status in ops))
            line = "\r" + text
            with self._lock:                      # not in the middle of a line of say()
                sys.stdout.write((line if len(ops) == 1 else line[:79]).ljust(79))
                sys.stdout.flush()
            i += 1

    def say(self, text: str) -> None:
        """A line of its own (on stderr) above the live line, which is drawn again by the next tick."""
        with self._lock:
            if self._ops:
                sys.stdout.write("\r" + " " * 79 + "\r")
                sys.stdout.flush()
            print(text, file=sys.stderr, flush=True)


_live = _Live()

# -v / --verbose: how the command is run (lanes, side by side or not, what each lane did and how long it took). Nothing changes without it.
_verbose = False
_t0 = 0.0


def _set_verbose(args: argparse.Namespace) -> None:
    global _verbose, _t0
    _verbose = bool(getattr(args, "verbose", False))
    _t0 = time.time()


def _vsay(message: str) -> None:
    if _verbose:
        _live.say(f"[omni] {time.time() - _t0:7.1f} s  {message}")


class _phase:
    """`with _phase("name"):` says (with -v) when the work inside starts and how long it took."""

    def __init__(self, name: str):
        self._name = name

    def __enter__(self):
        if _verbose:
            self._start = time.time()
            _vsay(f"{self._name}: started")

    def __exit__(self, *_exc) -> None:
        if _verbose:
            _vsay(f"{self._name}: finished after {time.time() - self._start:.1f} s")


def _run_live(label: str, status, fn, args, kwargs):
    op = _live.begin(label, status)
    try:
        return fn(*args, **kwargs)
    finally:
        _live.end(op)


def _with_progress(label: str, fn, *args, **kwargs):
    """Runs a slow, non-interruptible engine call with a live elapsed-time
    indicator. The call itself is one blocking call, so this shows that it is
    still working, which is enough to stop it looking stuck on anything beyond
    a handful of files; an engine that reports its progress (see
    _engine_call) also gets the percentage and the time left on the line."""
    return _run_live(label, None, fn, args, kwargs)


class _Lane:
    """fn() running in a thread of its own, so that lanes that do not depend on each other (the neural engine's, the other files',
    the unpacked files') are worked on side by side. join() gives what fn returned or raises what it raised, SystemExit
    included (a lane that ends the command does so once the others have been collected). The thread is a daemon: Ctrl-C ends the
    command at once and does not wait for a lane."""

    def __init__(self, fn, name: str | None = None):
        self._result = self._error = None
        if name and _verbose:
            plain = fn

            def fn():                                  # noqa: F811 - the same call, announced with -v
                with _phase(name):
                    return plain()
        self._thread = threading.Thread(target=self._run, args=(fn,), daemon=True)
        self._thread.start()

    def _run(self, fn) -> None:
        try:
            self._result = fn()
        except BaseException as e:  # noqa: BLE001 - handed on by join()
            self._error = e

    def join(self):
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._result

    def wait(self) -> None:
        """Until the lane has ended, without taking its result or its error (join() does that)."""
        self._thread.join()


class _Done:
    """A lane that has been worked on here and now (the lanes one after the other): join() gives its result. What it raised was
    raised at once, as when the lanes were always one after the other."""

    def __init__(self, fn, name: str | None = None):
        if name:
            with _phase(name):
                self._result = fn()
        else:
            self._result = fn()

    def join(self):
        return self._result

    def wait(self) -> None:
        pass


# ---- running within the memory there is (see _memory.py): the ways a command can be run, the fastest first. Every way writes the same
# archive and restores the same files; they differ in time and in the memory they hold.
_WAY_SIDE = "side by side"
_WAY_ONE = "one after the other"
_WAY_LEAN = "one after the other, with the engine's low-memory way for the neural lane"
# What the unpack lane is allowed for. A fixed figure, not a bound: measured alone (2026-12-30, 12 projects) the lane added 65 MB (trio) to
# 1,032 MB (matplotlib, 1,419 PNG files) to the files already read, and it follows the number of PNG images, not the bytes. Arcade (949 MB)
# and matplotlib are above 760 MB, so for projects with many PNG images the estimates of the two slower ways can be up to ~20 % low
# (the generation pages in docs/generations, section "Running within the memory you have"). The figure was left as it is: a rule from the PNG count was fitted to
# four projects only and not validated.
_UNPACK_BYTES = 760 * _memory.MB
_CHILD_BYTES = 250 * _memory.MB         # the process of the other files' engine lane
_FORCED_WAYS = {"side-by-side": 0, "parallel": 0, "one-after-the-other": 1, "sequential": 1, "low-memory": 2, "lean": 2}


def _mb(n: float) -> str:
    return f"{n / _memory.MB:,.0f} MB"


def _forced_way(options: list[tuple[str, int]]) -> int | None:
    """The index asked for by hand with OMNI_LANES (side-by-side, one-after-the-other, low-memory), or None if it is not set."""
    forced = os.environ.get("OMNI_LANES", "").strip().lower()
    if not forced:
        return None
    if forced not in _FORCED_WAYS:
        _fail(f"OMNI_LANES={forced!r}: use side-by-side, one-after-the-other or low-memory")
    index = min(_FORCED_WAYS[forced], len(options) - 1)
    _vsay(f"memory: OMNI_LANES={forced}: {options[index][0]}")
    return index


def _choose_way(options: list[tuple[str, int]], default: int, yes: bool) -> int:
    """The index into `options` ((name, estimated peak in bytes), the fastest first) to run the command with: the fastest way that
    fits in half of the free memory. If none does, the one needing least while it is at most 85 % of it, with a warning (a best
    effort, not a guarantee; nobody is asked). Above that, a terminal is asked before going on (`yes`: not asked), and elsewhere
    the command stops (`yes`: goes on). Where the free memory cannot be read, `default` is taken (callers give the one needing
    least). OMNI_LANES chooses by hand (side-by-side, one-after-the-other, low-memory). With -v, says what it found."""
    free, source = _memory.available()
    _vsay("memory: " + (f"{_mb(free)} free ({source})" if free is not None else f"the free memory is not known ({source})"))
    for name, estimate in options:
        _vsay(f"memory: {name}: needs about {_mb(estimate)}")
    forced = _forced_way(options)
    if forced is not None:
        return forced
    decision = _memory.choose(options, free, default)
    name, need = decision.name, decision.estimate
    if decision.status == "unknown":
        _vsay(f"memory: not known, so the work is done {name}")
        if decision.index > 0:
            print(f"[omni] note: the free memory could not be read ({source}), so the work is done {name}, the way that needs "
                  f"the least (slower, and the same result). OMNI_MEMORY_MB says how much omni may use; OMNI_LANES chooses a way.",
                  file=sys.stderr)
    elif decision.status == "fits":
        _vsay(f"memory: {name} needs about {_mb(need)}, within half of the free memory ({_mb(free * _memory.FRACTION)}): chosen")
        if decision.index > 0:
            print(f"[omni] note: free memory is {_mb(free)}, so the work is done {name} (slower, "
                  f"and the same result). OMNI_LANES / -v say more.", file=sys.stderr)
    elif decision.status == "tight":
        print(f"[omni] WARNING: memory is tight ({_mb(free)} free, about {_mb(need)} needed): the work is done {name}, which "
              f"needs the least. It may be slow, and the system may stop it if other programs take memory meanwhile. "
              f"Closing other programs makes it safer.", file=sys.stderr)
    else:
        message = (f"omni expects to need about {_mb(need)} even {name}, but only {_mb(free)} is free; the computer may "
                   f"slow down badly or the run may be stopped by the system")
        if yes:
            print(f"[omni] warning: {message}. Going on (--yes).", file=sys.stderr)
        elif sys.stdin.isatty():
            print(f"[omni] warning: {message}.", file=sys.stderr)
            try:
                answer = input("[omni] Go on anyway? [y/N] ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in ("y", "yes"):
                _fail("stopped: not enough free memory (close other programs, or use --yes / OMNI_MEMORY_MB to go on)")
        else:
            _fail(f"stopped: {message}. Nobody can be asked (not a terminal): close other programs, or use --yes "
                  f"(or OMNI_MEMORY_MB, OMNI_LANES) to go on anyway")
    return decision.index


class _Budget:
    """What the lanes started in this process may still take, so that another lane is started only when its own estimate fits
    beside that (not merely when some memory is free this second). add(estimate) when a lane is started; short_for(extra) gives
    why `extra` more bytes should not be taken now (the new lane waits for the others), or None when there is room. Not asked
    when the way was chosen by hand (OMNI_LANES). Where the free memory cannot be read now, nothing is started beside the others."""

    def __init__(self) -> None:
        self._start: int | None = None
        self._expected = 0

    def add(self, estimate: int) -> None:
        if self._start is None:
            self._start = _memory.process_rss()
        self._expected += estimate

    def short_for(self, extra: int) -> str | None:
        if os.environ.get("OMNI_LANES", "").strip():
            return None
        rss = _memory.process_rss()
        taken = max(0, rss - self._start) if rss is not None and self._start is not None else 0
        still = max(0, self._expected - taken)
        free, _source = _memory.available()
        fit = _memory.fits(extra, still, free)
        if fit:
            return None
        if fit is None:
            return "the free memory cannot be read now"
        return (f"{_mb(free)} is free now; the lanes running may still take about {_mb(still)} and this one about {_mb(extra)}, "
                f"more than half of it")


def _compress_way(neural, python_raws: list[bytes], unpack_wanted: bool, yes: bool) -> int:
    """How to run `compress` with a neural lane: 0 side by side, 1 one after the other, 2 one after the other with the engine's
    low-memory way (an engine that offers it). The estimate comes from the engine (memory_estimate); the unpack lane and the other
    files' process are counted with fixed amounts. An engine without an estimate never runs side by side (one after the other,
    unless OMNI_LANES says otherwise); where the free memory cannot be read, the way needing least is taken."""
    fast = _neural_need(neural, python_raws, "compress")
    if fast is None:
        _vsay("memory: this engine gives no estimate: the lanes run one after the other")
        forced = _forced_way([(_WAY_SIDE, 0), (_WAY_ONE, 0)])
        return 1 if forced is None else forced
    base = _memory.process_rss() or 0
    unpack_need = _UNPACK_BYTES if unpack_wanted else 0
    child = _CHILD_BYTES if callable(getattr(neural, "compress_generic", None)) else 0
    options = [(_WAY_SIDE, base + fast + unpack_need + child), (_WAY_ONE, base + max(fast, unpack_need))]
    if "low_memory" in getattr(neural, "OPTIONS", ()):
        lean = _neural_need(neural, python_raws, "compress_low_memory")
        if lean is not None:
            options.append((_WAY_LEAN, base + max(lean, unpack_need)))
    return _choose_way(options, len(options) - 1, yes)


def _neural_need(neural, raws, operation: str) -> int | None:
    """The engine's estimate of what `operation` ("compress", "compress_low_memory", "decompress") takes on top of this process
    for files of these sizes, or None (the engine gives none)."""
    estimate = getattr(neural, "memory_estimate", None)
    return estimate([len(raw) if isinstance(raw, (bytes, bytearray)) else raw for raw in raws], operation) if callable(estimate) else None


def _decompress_way(parsed: satish.ParsedSatish, has_python: bool, has_unpacked: bool, has_engine_stream: bool, yes: bool) -> int:
    """How to run `decompress`: 0 the lanes of the archive side by side, 1 one after the other."""
    if sum((has_python, has_unpacked, has_engine_stream)) < 2:
        return 0                                   # one lane: there is nothing to share
    need = _decode_need(parsed) if has_python else 0
    if need is None:
        _vsay("memory: this engine gives no estimate: the lanes are decoded one after the other")
        forced = _forced_way([(_WAY_SIDE, 0), (_WAY_ONE, 0)])
        return 1 if forced is None else forced
    base = _memory.process_rss() or 0
    unpack_need = _UNPACK_BYTES if has_unpacked else 0
    child = _CHILD_BYTES if has_engine_stream else 0
    options = [(_WAY_SIDE, base + need + unpack_need + child), (_WAY_ONE, base + max(need, unpack_need))]
    return _choose_way(options, len(options) - 1, yes)


def _decode_need(parsed: satish.ParsedSatish) -> int | None:
    """The engine's estimate of what decoding the Python files of this archive takes on top of this process, or None."""
    neural = engines.get(parsed.engine_format_version, parsed.generation)
    return _neural_need(neural, [e.original_size for e in parsed.entries if e.codec == codecs.CODEC_OMNI_PYTHON], "decompress")


def _in_process(op: str, engine_format: int, generation: str, blobs: list[bytes], sizes: list[int], so_path):
    """engine.compress_generic(blobs, so_path) or engine.decompress_generic(blobs[0], sizes, so_path) in a process of its own (see
    _lane.py): the same result, but the interpreter lock is not shared with the neural engine, whose loop it would slow down
    several-fold (and that would slow down). If the process can't be started or doesn't answer, the call is made here."""
    request = json.dumps({"op": op, "format": engine_format, "generation": generation, "so_path": so_path,
                          "lengths": [len(b) for b in blobs], "sizes": sizes}).encode() + b"\n" + b"".join(blobs)
    reply = body = None
    why = "no answer"
    try:
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        proc = subprocess.run([sys.executable, "-m", "omni._lane"], input=request, stdout=subprocess.PIPE, env=env, check=False)
        line, _, body = proc.stdout.partition(b"\n")
        reply = json.loads(line) if proc.returncode == 0 else None
        if proc.returncode:
            why = f"the process ended with exit code {proc.returncode}"
    except (OSError, ValueError) as e:
        reply = None
        why = f"the process could not be started or did not answer properly ({type(e).__name__}: {e})"
    if isinstance(reply, dict):
        if reply.get("status") == "ok" and reply.get("length") == len(body):
            _vsay("other files lane: done in a process of its own")
            return body
        if reply.get("status") == "error" and not reply.get("engine_error"):
            raise ValueError(reply.get("message", "the lane failed"))
        why = "the engine was not found there" if reply.get("status") == "error" else "the answer had the wrong length"
    _vsay(f"other files lane: not done in a process of its own ({why}); done in this process instead")
    engine = engines.get(engine_format, generation)      # no usable answer (or the engine was not found there): here
    if op == "compress_generic":
        return engine.compress_generic(blobs, so_path)
    return engine.decompress_generic(blobs[0], sizes, so_path)


def _duration(seconds: float) -> str:
    s = int(seconds + 0.5)
    if s < 90:
        return f"{s} s"
    minutes = s / 60
    return f"{minutes:.0f} min" if minutes < 90 else f"{minutes / 60:.1f} h"


class _Progress:
    """What an engine reports (work done of work in all) and the time left, from its speed over the last half minute."""

    WINDOW = 30.0

    def __init__(self):
        self._lock = threading.Lock()
        self._samples: list[tuple[float, int]] = []
        self.done = self.total = 0

    def update(self, done: int, total: int) -> None:
        now = time.monotonic()
        with self._lock:
            self.done, self.total = done, total
            self._samples.append((now, done))
            while len(self._samples) > 2 and now - self._samples[1][0] > self.WINDOW:
                self._samples.pop(0)

    def text(self) -> str:
        with self._lock:
            done, total, samples = self.done, self.total, list(self._samples)
        if total <= 0 or done <= 0:
            return ""
        line = f"  {100 * done // total}%"
        (t0, d0), (t1, d1) = samples[0], samples[-1]
        if done < total and t1 > t0 and d1 > d0:
            line += f", about {_duration((total - done) / ((d1 - d0) / (t1 - t0)))} left"
        return line


def _engine_call(engine, label: str, fn, *args, **kwargs):
    """_with_progress for a call into an engine, showing how far it is and how long is left if the engine reports its progress
    (the optional set_progress of the engine contract); otherwise exactly _with_progress."""
    hook = getattr(engine, "set_progress", None)
    if hook is None:
        return _with_progress(label, fn, *args, **kwargs)
    progress = _Progress()
    hook(progress.update)
    try:
        return _run_live(label, progress.text, fn, args, kwargs)
    finally:
        hook(None)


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
    _set_verbose(args)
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
    _vsay(f"verbose: omni {__version__}, model '{entry.name}' (engine format v{engine_format}), {os.cpu_count()} CPUs, "
          f"{len(file_paths)} file(s)")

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

    # The lanes do not depend on each other, so they are worked on side by side: the neural engine's input (the Python files
    # it can reproduce) is known before anything is looked at inside other files, so it starts now, in a thread of its own;
    # this thread looks inside the compressed files and then codes the other files while it runs. Each lane's input and output
    # are exactly what they are one after the other, so the archive is the same file.
    represents: dict[str, bool] = {}
    for rel, _file_type, codec, raw, _twin_key in loaded:
        if codec == codecs.CODEC_OMNI_PYTHON:
            if neural is None:
                neural = engines.get(engine_format, entry.name)
                engines.check_options(neural, options)
                model = neural.load_model(entry.model_path)
            represents[rel] = bool(neural.can_represent(raw, model))
    python_items = [(rel, raw) for rel, _t, codec, raw, _k in loaded if codec == codecs.CODEC_OMNI_PYTHON and represents[rel]]
    python_lane = None
    way = 0                       # 0: side by side, 1: one after the other, 2: one after the other, the neural lane in its low-memory way
    unpack_wanted = _unpacking_allowed(engine_format) and any(
        codec != codecs.CODEC_OMNI_PYTHON and unpack.may_unpack(raw) for _rel, _t, codec, raw, _k in loaded)
    neural_call = None
    budget = _Budget()            # what the lanes running side by side may still take (see _Budget)
    if python_items:
        _legacy_warning(neural, entry.name)
        way = _compress_way(neural, [raw for _, raw in python_items], unpack_wanted, bool(getattr(args, "yes", False)))
        run_options = dict(options, low_memory=True) if way == 2 else options
        engines.check_options(neural, run_options)
        neural_call = lambda: _engine_call(                                                  # noqa: E731
            neural, "compressing", neural.compress, [raw for _, raw in python_items],
            model, entry.so_path, run_options,
        )
        if way == 0:
            _vsay(f"mode: the lanes run side by side (neural lane: {len(python_items)} Python file(s), "
                  f"{sum(len(raw) for _, raw in python_items):,} B, in a thread; unpacking and the other files in this thread, "
                  f"the other files' engine in a process of its own)")
            budget.add(_neural_need(neural, [raw for _, raw in python_items], "compress") or 0)
            python_lane = _Lane(neural_call, name="neural lane")
        else:
            _vsay(f"mode: the lanes run one after the other: unpack lane, then neural lane ({len(python_items)} Python file(s), "
                  f"{sum(len(raw) for _, raw in python_items):,} B"
                  f"{', with the engine' + chr(39) + 's low-memory way: same bytes, slower, less memory' if way == 2 else ''}), "
                  f"then the other files")
    else:
        _vsay("mode: no neural lane (no Python file the engine can reproduce exactly)")

    # Files that hold zlib data (PNG, zip, wheel, gzip, PDF, ...) are taken out first, if their data can be unpacked and
    # rebuilt exactly (unpack.py): what is left goes on as described above.
    unpacked_items: list[tuple[str, str, bytes]] = []
    unpacked_payload = b""
    if _unpacking_allowed(engine_format):
        if python_lane is not None and unpack_wanted:
            # the memory free when the command started may not be free any more, and the neural lane has not reached its
            # peak yet: if the unpack lane does not fit beside what that lane may still take, it waits for it
            why = budget.short_for(_UNPACK_BYTES)
            if why:
                _vsay(f"memory: {why}, so the unpack lane waits for the neural lane")
                python_lane.wait()
        with _phase("unpack lane (looking inside PNG, zip, gzip, ... files)"):
            loaded, unpacked_items, unpacked_payload = _unpack_files(loaded)
    else:
        _vsay("unpack lane: off (OMNI_UNPACK, or an engine format that cannot use it)")
    if python_items and way != 0:
        python_lane = _Done(neural_call, name="neural lane")
    copies = Counter(key for *_, key in loaded if key is not None)
    for rel, file_type, codec, raw, twin_key in loaded:
        if codec == codecs.CODEC_OMNI_PYTHON:
            if not represents[rel]:
                n_fallback += 1
                stream_items.append((rel, file_type, raw))
        elif (codec == codecs.CODEC_STORE and copies[twin_key] < 2
              and not codecs.prefer_compression(raw)):
            store_items.append((rel, file_type, raw))
        else:
            stream_items.append((rel, file_type, raw))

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
        beside = bool(generic_engine and python_lane is not None and way == 0)
        if beside:
            why = budget.short_for(_CHILD_BYTES)
            if why:                         # no room for another process now: the neural lane first, then this one in this process
                _vsay(f"memory: {why}, so the other files' lane waits for the neural lane")
                python_lane.wait()
                beside = False
        if beside:
            # beside the neural engine's lane: in a process of its own, it runs a Python loop (see _lane.py)
            with _phase(f"other files lane ({len(chunks)} file(s), {sum(len(c) for c in chunks):,} B)"):
                generic_stream_payload = _with_progress(
                    "compressing the other files", _in_process, "compress_generic", engine_format, entry.name,
                    chunks, [], entry.so_path)
        elif generic_engine:
            with _phase(f"other files lane ({len(chunks)} file(s), {sum(len(c) for c in chunks):,} B; in this process)"):
                generic_stream_payload = _with_progress(
                    "compressing the other files", generic_engine.compress_generic, chunks, entry.so_path)
        else:
            with _phase(f"other files lane (xz stream, {len(chunks)} file(s))"):
                generic_stream_payload = codecs.compress_stream(chunks)

    omni_python_payload = b""
    python_entries: list[satish.FileEntry] = []
    if python_lane is not None:
        if way == 0:
            _vsay("the other lanes are done; waiting for the neural lane")
        omni_python_payload = python_lane.join()
        for rel, raw in python_items:
            python_entries.append(satish.FileEntry(
                path=rel, file_type="python", codec=codecs.CODEC_OMNI_PYTHON,
                codec_version=engine_format,
                original_size=len(raw), checksum=satish.checksum_of(raw),
            ))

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


def _prepare_generic_engine(parsed: satish.ParsedSatish, beside_others=False):
    """What can end the command about an "engine_stream" payload (a missing model or engine), checked before any lane starts.
    -> a function that decodes it -> the concatenated bytes, or None if the data is damaged. `beside_others`: other lanes are
    being decoded at the same time, so this one runs in a process of its own (see _lane.py); a function, it is asked when the
    lane is about to run (and may wait for the other lanes first), so that it can look at the memory then."""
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

    def run():
        sizes = [e.original_size for e in stream]
        try:
            if beside_others() if callable(beside_others) else beside_others:
                return _with_progress("decompressing the other files", _in_process, "decompress_generic",
                                      parsed.engine_format_version, parsed.generation, [parsed.generic_stream_payload],
                                      sizes, entry.so_path)
            return _with_progress("decompressing the other files", neural.decompress_generic,
                                  parsed.generic_stream_payload, sizes, entry.so_path)
        except engines.EngineError:
            raise
        except Exception as e:  # noqa: BLE001 - the other files can still be restored
            print(f"[omni] the engine's generic stream is damaged ({e})", file=sys.stderr)
            return None
    return run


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


def _prepare_python(parsed: satish.ParsedSatish):
    """What can end the command about the neural payload, checked before any lane starts: a missing engine or model, or one
    that doesn't belong to this archive (nothing is restored then). -> a function that decodes it -> (files or None, engine);
    None means the data couldn't be decoded."""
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
    mismatch = check_error = None
    try:
        check = getattr(neural, "verify_payload", None)
        mismatch = check(parsed.omni_python_payload, model, sizes) if check else None
    except engines.EngineError:
        raise
    except Exception as e:  # noqa: BLE001 - reported by run(): the other files can still be restored
        check_error = e
    if mismatch:
        _legacy_warning(neural, entry.name)
        _fail(f"{mismatch} — nothing restored")

    def run():
        files = None
        try:
            if check_error is not None:
                raise check_error
            files = _engine_call(
                neural, "decompressing", neural.decompress,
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
        return files, neural
    return run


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
    _set_verbose(args)
    in_path = Path(args.file)
    if not in_path.exists():
        print(f"error: {in_path} does not exist", file=sys.stderr)
        sys.exit(1)

    parsed = _read_archive(in_path)
    out_dir, destinations = _destinations(parsed, args.out)

    # Whatever can end the command (a missing model or engine, a payload another computer's arithmetic made) is settled first,
    # before any of the slow work. The lanes do not depend on each other, so they are then decoded side by side: the neural
    # engine's and the unpacked files' in threads of their own; the other files' (a Python loop in the engine) in a process
    # of its own when it has company, as the two loops would slow each other down sharing one interpreter (see _lane.py).
    has_python = any(e.codec == codecs.CODEC_OMNI_PYTHON for e in parsed.entries)
    has_unpacked = any(e.codec == codecs.CODEC_UNPACKED for e in parsed.entries)
    has_engine_stream = any(e.codec == codecs.CODEC_ENGINE_STREAM for e in parsed.entries)
    python_run = _prepare_python(parsed) if has_python else None
    way = _decompress_way(parsed, has_python, has_unpacked, has_engine_stream, bool(getattr(args, "yes", False)))
    python_lane = unpacked_lane = None
    budget = _Budget()            # what the lanes running side by side may still take (see _Budget)

    def beside_others() -> bool:
        """Asked when the other files' lane is about to run: in a process of its own if other lanes are running and there is
        room for it beside what they may still take; else after them, here."""
        if way != 0 or not (python_lane or unpacked_lane):
            return False
        why = budget.short_for(_CHILD_BYTES)
        if why is None:
            return True
        _vsay(f"memory: {why}, so the other files' lane waits for the others")
        for lane in (python_lane, unpacked_lane):
            if lane:
                lane.wait()
        return False

    engine_stream_run = _prepare_generic_engine(parsed, beside_others) if has_engine_stream else None
    lanes = [name for name, present in (("neural", has_python), ("unpack", has_unpacked),
                                        ("other files", any(e.codec in (codecs.CODEC_ENGINE_STREAM, codecs.CODEC_GENERIC_STREAM)
                                                            for e in parsed.entries))) if present]
    _vsay(f"verbose: omni {__version__}, {len(parsed.entries)} file(s), {os.cpu_count()} CPUs")
    if way == 0:
        _vsay(f"mode: the lanes of this archive ({', '.join(lanes) or 'none'}) are decoded side by side (neural and unpack lanes in "
              f"threads; the other files in this thread, in a process of its own when another lane runs)")
        if python_run:
            budget.add(_decode_need(parsed) or 0)
            python_lane = _Lane(python_run, name="neural lane")
        if has_unpacked:
            why = budget.short_for(_UNPACK_BYTES) if python_lane else None
            if why:                         # the neural lane has not reached its peak: the unpack lane starts when it is done
                _vsay(f"memory: {why}, so the unpack lane waits for the neural lane")
                python_lane.wait()
            else:
                budget.add(_UNPACK_BYTES)
            unpacked_lane = _Lane(lambda: _decode_unpacked(parsed), name="unpack lane")
    else:
        _vsay(f"mode: the lanes of this archive ({', '.join(lanes)}) are decoded one after the other, in this order")
        python_lane = _Done(python_run, name="neural lane") if python_run else None
        unpacked_lane = _Done(lambda: _decode_unpacked(parsed), name="unpack lane") if has_unpacked else None
    if engine_stream_run:
        with _phase("other files lane"):
            generic_stream = engine_stream_run()
    else:
        try:
            generic_stream = codecs.decompress_stream(parsed.generic_stream_payload)
        except Exception as e:  # noqa: BLE001
            print(f"[omni] the generic stream is damaged ({e})", file=sys.stderr)
            generic_stream = None
    unpacked_files = unpacked_lane.join() if unpacked_lane else []
    python_files, neural = python_lane.join() if python_lane else (None, None)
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
    c.add_argument("-v", "--verbose", action="store_true",
                   help="Say how the work is split into lanes, whether they run side by side (that depends on the free memory), "
                        "and how long each takes")
    c.add_argument("-y", "--yes", action="store_true",
                   help="Go on without asking when omni expects not to have enough free memory (otherwise a terminal is "
                        "asked, and elsewhere the command stops)")
    # advanced tuning knob that only some engines understand, so not advertised
    c.add_argument("--min-match", type=int, default=None, help=argparse.SUPPRESS)
    c.set_defaults(func=cmd_compress)

    d = sub.add_parser("decompress", help="Decompress a .satish_* archive")
    d.add_argument("file")
    d.add_argument("--out", default=None, help="Output path/directory")
    d.add_argument("-v", "--verbose", action="store_true",
                   help="Say how the work is split into lanes, whether they run side by side (that depends on the free memory), "
                        "and how long each takes")
    d.add_argument("-y", "--yes", action="store_true",
                   help="Go on without asking when omni expects not to have enough free memory (otherwise a terminal is "
                        "asked, and elsewhere the command stops)")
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
