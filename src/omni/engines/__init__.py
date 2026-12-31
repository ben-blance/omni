"""
Bridge between the public OMNI CLI and compression engines.

This package is deliberately the ONLY place the CLI touches engine code, and
this module knows nothing about any particular model generation.

An *engine* turns a set of files into one payload and back. Engines are
identified by their **payload format** number (`engine_format_version` in every
SATISH header), never by a generation name:

  * compressing:   the chosen generation says which format it writes
                   (registry.engine_format_of);
  * decompressing: the archive's header says which format it needs.

So adding a generation needs no change to this module or to the CLI. A
generation with only a better model reuses an existing format, and adds no
engine. One that also codes data differently brings a new engine.

NAMING. Every engine is called "v<format>_<generation that introduced the
format>":

  * built into the CLI: a module in this folder, v<N>_<name>.py. It is found
    by its file name; nothing else needs editing.
  * installed separately: a package omni_engine_v<N>_<name>, which announces
    its format through a Python entry point named after the format number:

        [project.entry-points."omni.engines"]
        3 = "omni_engine_v3_example"

The engine contract -- module-level names every engine provides:

    API = 1        version of this contract (ENGINE_API)
    FORMAT = 3     the payload format it reads and writes
    OPTIONS = ()   names of the advanced compress options it understands
    load_model(model_path) -> model
    can_represent(data: bytes, model) -> bool
        True if the engine reproduces this file byte for byte. Files it
        rejects are stored by a generic lossless codec instead.
    compress(files: list[bytes], model, coder_path, options: dict) -> bytes
    decompress(payload: bytes, model, coder_path) -> list[bytes]
        The same files, in the same order.

An engine may also provide:

    verify_payload(payload: bytes, model, sizes: list[int]) -> str | None
        A cheap check before decoding, given the original size of each file.
        Raise if the data is damaged: it isn't decoded, and only files that
        don't depend on the engine are restored. Return a message if the
        archive doesn't belong to this model: nothing at all is restored.
    compress_generic(chunks: list[bytes], coder_path) -> bytes
    decompress_generic(payload: bytes, sizes: list[int], coder_path) -> bytes
    GENERIC_MAX_BYTES = 8388608
        An engine's own lane for the files that have no dedicated codec (docs,
        configuration, data). One chunk per file, in stream order; `sizes` are
        the chunk lengths and decompress_generic returns the chunks joined. An
        engine that provides all three is used instead of the standard xz
        stream whenever those files total at most GENERIC_MAX_BYTES. Raise
        ValueError if the data is damaged; the other files are still restored.
        The archive's engine format number says which engine reads it.
    set_progress(callback) -> None
        callback(done: int, total: int) is called every few hundred units of work (tokens) while compress or decompress run,
        so that the CLI can show how far it is and how long is left; set_progress(None) removes it. The callback cannot
        change the result and an error in it is ignored. Engines that don't provide it show elapsed time only.
    The CLI works on lanes that don't depend on each other side by side, in threads: compress and compress_generic (restore:
    decompress and decompress_generic) can be called at the same time, for different data. An engine's functions must not
    share state that makes that unsafe. (The callback of set_progress is only ever set for compress and decompress.)
    memory_estimate(sizes: list[int], operation: str) -> int | None
        Bytes of memory that `operation` needs on top of what the process holds once the model is loaded, for Python files of
        these sizes (an estimate that errs high): operation is "compress", "compress_low_memory" (see below) or "decompress";
        None for one it has no estimate for. The CLI reads the free memory when it starts and runs the lanes side by side, one
        after the other, or one after the other with the low-memory way, whichever is the fastest that fits (omni/_memory.py).
        An engine without it (or one that gives None for "compress" / "decompress") is never run side by side with an unknown
        need: its lanes run one after the other, unless the user chooses with OMNI_LANES.
    The option "low_memory" (name it in OPTIONS; the CLI sets it itself, no flag): compress(..., {"low_memory": True}) must write
        exactly the same bytes as without it, using less memory and more time.
    WARNING = "..."
        Marks the engine's generations as legacy. The CLI shows the text when
        one is installed, on every compression and when a restore fails.

A built-in engine also provides `available() -> bool`, whether the code it
relies on is installed. A separately installed engine is installed exactly when
its entry point is there.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from importlib import metadata

ENGINE_API = 1
ENTRY_POINT_GROUP = "omni.engines"

_BUILTIN_NAME = re.compile(r"v([1-9]\d*)_[a-z0-9]+")
_loaded: dict[int, object] = {}


class EngineError(RuntimeError):
    """A problem in the engine layer that should be reported to the user."""


class EngineUnavailable(EngineError):
    """Raised when the needed engine can't be found or fails to load."""


def _builtins() -> dict[int, str]:
    """The engines in this folder, by the format number in their file names."""
    found: dict[int, str] = {}
    for module in pkgutil.iter_modules(__path__):
        match = _BUILTIN_NAME.fullmatch(module.name)
        if match:
            number = int(match.group(1))
            if number in found:
                raise EngineError(f"two built-in engines claim format v{number}")
            found[number] = f"{__name__}.{module.name}"
    return found


def _plugins() -> dict:
    return {int(ep.name): ep
            for ep in metadata.entry_points(group=ENTRY_POINT_GROUP)
            if ep.name.isdigit()}


def available_formats() -> list[int]:
    """Payload formats this installation has an engine for."""
    return sorted(set(_builtins()) | set(_plugins()))


def is_installed(engine_format: int) -> bool:
    """Is the code for this format present? (Doesn't prove that it works.)"""
    importlib.invalidate_caches()
    builtin = _builtins().get(engine_format)
    if builtin:
        return importlib.import_module(builtin).available()
    return engine_format in _plugins()


def get(engine_format: int, generation: str = "<generation>"):
    """The engine for `engine_format`. Never substitutes another one.
    `generation` is only used to say how to install it."""
    if engine_format not in _loaded:
        fix = (f"Run `omni model update {generation}`; if that doesn't help, "
               f"upgrade omni (`pip install -U omni-compress`).")
        try:
            builtin = _builtins().get(engine_format)
            if builtin:
                module = importlib.import_module(builtin)
            else:
                plugin = _plugins().get(engine_format)
                if plugin is None:
                    raise EngineUnavailable(
                        f"this needs engine format v{engine_format}, which "
                        f"isn't installed. {fix}")
                module = plugin.load()
        except (ImportError, OSError) as e:
            raise EngineUnavailable(
                f"engine format v{engine_format} failed to load ({e}). {fix}"
            ) from e
        if (getattr(module, "API", None) != ENGINE_API
                or getattr(module, "FORMAT", None) != engine_format):
            raise EngineUnavailable(
                f"the installed engine for format v{engine_format} doesn't "
                f"match this omni build. {fix}")
        _loaded[engine_format] = module
    return _loaded[engine_format]


def check_options(eng, options: dict) -> None:
    """Refuse advanced options the chosen engine doesn't understand."""
    unsupported = sorted(set(options) - set(eng.OPTIONS))
    if unsupported:
        names = ", ".join("--" + name.replace("_", "-") for name in unsupported)
        raise EngineError(f"{names} isn't supported by this model generation")
