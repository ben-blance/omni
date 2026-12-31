"""
Engine for payload format 1 (introduced by Andromeda): connects the CLI to the
original OMNI engine, which the published omni-engine package installs as
top-level `model` / `compress` modules. It is built into the CLI because that
package predates engine entry points. The contract it implements, and how
engines are named, is described in this package's __init__.py.

Two ways the engine can be found, tried in order:
  1. Already pip-installed as the (Cython-compiled, source-free) omni-engine
     package -- model/compress import directly, same as any other installed
     package. This is the real production path.
  2. OMNI_ENGINE_SRC (or, in this monorepo during development, a sibling
     src/python directory) -- plain .py source on disk, injected onto
     sys.path. Dev-only.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import struct
import sys
from pathlib import Path

from . import EngineUnavailable

API = 1
FORMAT = 1
OPTIONS = ("min_match",)
# This engine's arithmetic depends on the processor, so its archives don't
# reliably open elsewhere (see docs/generations/andromeda.md).
WARNING = (
    "Its archives may not open on a computer with a different processor. "
    "Recommended instead: the latest generation (`omni model update`). "
    "Details: https://github.com/ben-blance/omni/blob/main/docs/generations/andromeda.md"
)
_DAMAGED = "the archive's neural data is damaged"

_modules: dict[str, object] = {}


def available() -> bool:
    """Is the omni-engine package installed? (Development sources don't count.)"""
    return all(importlib.util.find_spec(name) is not None for name in ("model", "compress"))


def _locate_engine_src() -> Path | None:
    env = os.environ.get("OMNI_ENGINE_SRC")
    if env:
        p = Path(env)
        return p if p.is_dir() else None

    # Dev fallback: this repo currently keeps the private engine at
    # <repo_root>/src/python, as a sibling of this omni/ folder. Once the
    # public omni repo and the private engine repo are split apart, this
    # fallback simply won't find anything and OMNI_ENGINE_SRC becomes
    # required — that's the intended seam, not a bug to fix later.
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "src" / "python"
        if (candidate / "compress.py").exists():
            return candidate
    return None


def _ensure_loaded() -> None:
    if _modules:
        return

    # 1. Real production path: omni-engine pip-installed, model/compress
    # importable directly like any other installed package.
    try:
        _modules["model"] = importlib.import_module("model")
        _modules["compress"] = importlib.import_module("compress")
        return
    except ImportError:
        _modules.clear()

    # 2. Dev fallback: raw .py source on disk.
    src = _locate_engine_src()
    if src is None:
        raise EngineUnavailable(
            "OMNI engine not found. Run `omni model update <generation>` "
            "(add --force to reinstall), or set OMNI_ENGINE_SRC to the "
            "engine's source location for local development."
        )
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        _modules["model"] = importlib.import_module("model")
        _modules["compress"] = importlib.import_module("compress")
    except ImportError as e:
        _modules.clear()
        raise EngineUnavailable(f"failed to load OMNI engine from {src}: {e}") from e


def load_model(model_path: str):
    _ensure_loaded()
    return _modules["model"].load_model(model_path)


def can_represent(data: bytes, model) -> bool:
    """This engine rebuilds a file by decoding its token list and joining it
    back into text, so text can only be lost on the way in: when the bytes
    aren't UTF-8, or when tokenising and detokenising isn't an exact round
    trip (today: form feeds and the other characters str.splitlines() treats
    as line breaks). The tokenizer also uses the NUL character as an internal
    marker, so files containing it are never accepted."""
    if b"\x00" in data:
        return False
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False

    _ensure_loaded()
    engine_model = _modules["model"]
    bpe = getattr(model, "bpe", None)
    bpe_string = getattr(model, "bpe_string", None)
    apply_bpe = None
    if bpe is not None or bpe_string is not None:
        apply_bpe = importlib.import_module("bpe").apply_bpe_to_tokens
    try:
        tokens = engine_model.tokenize_python(text)
        if getattr(model, "import_markers", False):
            tokens = engine_model.insert_import_markers(tokens)
        if apply_bpe is not None:
            tokens = apply_bpe(tokens, bpe, bpe_string)
        return engine_model.detokenize(tokens) == text
    except Exception:  # noqa: BLE001 - a file the tokenizer chokes on is simply not representable
        return False


def verify_payload(payload: bytes, model, sizes: list[int]) -> str | None:
    """Structure checks before decoding. This format carries no checksum of its
    own, but a damaged header must not send the decoder into an endless or
    enormous run, or be mistaken for a smaller archive. Raises if damaged."""
    _ensure_loaded()
    unpack_field = getattr(_modules["compress"], "_unpack_field", None)

    def require(condition: bool) -> None:
        if not condition:
            raise ValueError(_DAMAGED)

    (n_files,) = struct.unpack_from(">I", payload, 0)
    require(n_files == len(sizes))
    counts = struct.unpack_from(f">{n_files}I", payload, 4)
    pos = 4 + 4 * n_files
    vocab, n_tokens, n_copies = struct.unpack_from(">III", payload, pos)
    pos += 12
    if vocab != model.vocab_size:
        return "this archive doesn't match the installed model"
    # a file can't hold more tokens than a small multiple of its bytes
    require(sum(counts) == n_tokens and n_copies <= n_tokens)
    require(all(count <= 8 * size + 1024 for count, size in zip(counts, sizes)))
    if unpack_field is None:    # an engine without the packed fields: nothing more to check
        return None

    def check_fields(start: int) -> None:
        runs, pos = unpack_field(payload, start, n_copies + 1)
        distances, pos = unpack_field(payload, pos, n_copies)
        lengths, pos = unpack_field(payload, pos, n_copies)
        at = 0
        for i in range(n_copies):
            at += runs[i]
            require(1 <= distances[i] <= at and lengths[i] >= 1)
            at += lengths[i]
        require(at + runs[n_copies] == n_tokens)
        (side_len,) = struct.unpack_from(">I", payload, pos)
        require(pos + 4 + side_len <= len(payload))

    # The released engine writes the three packed fields right after the twelve bytes above. The development sources of the
    # engine (OMNI_ENGINE_SRC) have since added two bytes before them (the smallest match length, and a 0/1 flag), so the
    # payload is taken in whichever of the two layouts the rest of it fits. A damaged payload fits neither.
    first_problem = None
    for skip in (0, 2):
        try:
            if skip:
                require(payload[pos] >= 1 and payload[pos + 1] <= 1)
            check_fields(pos + skip)
            return None
        except Exception as e:  # noqa: BLE001 - any failure to read the fields in this layout means "not this layout"
            first_problem = first_problem or e
    raise ValueError(_DAMAGED) from first_problem
    return None


def compress(files: list[bytes], model, coder_path: str | None, options: dict) -> bytes:
    _ensure_loaded()
    if not getattr(model, "stateful", False):
        raise EngineUnavailable(
            "this model generation isn't a stateful engine model — the "
            "installed .pt file may be corrupt or from an incompatible build"
        )
    payload, _stats = _modules["compress"].compress_files_lz_cost(
        [data.decode("utf-8") for data in files], model, coder_path,
        min_match=options.get("min_match", 4), return_stats=True,
    )
    return payload


def decompress(payload: bytes, model, coder_path: str | None) -> list[bytes]:
    _ensure_loaded()
    texts = _modules["compress"].decompress_files_lz(payload, model, coder_path)
    return [text.encode("utf-8") for text in texts]
