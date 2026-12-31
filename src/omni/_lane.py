"""
_lane.py -- one lane of a command, run in a process of its own: `python -m omni._lane` (started by cli.py, never by hand).

Why: a lane whose engine runs a loop in Python (the other files' lane of an engine does) and the neural engine's loop cannot share
one interpreter: they take turns holding the interpreter lock after almost every step and both slow down several-fold (measured:
75 s instead of 9 s, and the neural lane 96 s instead of 59 s). In a process of its own the lane really runs side by side.

Protocol (no pickle; everything is bytes and one line of JSON). stdin: a JSON line
    {"op": "compress_generic" | "decompress_generic", "format": int, "generation": str, "so_path": str | null,
     "lengths": [int, ...], "sizes": [int, ...]}
followed by the blobs whose lengths are listed (compress_generic: the chunks; decompress_generic: the one payload; "sizes" are the
original sizes of the files). stdout: a JSON line {"status": "ok", "length": n} and n bytes, or
{"status": "error", "type": str, "message": str, "engine_error": bool}. Anything the engine prints goes to stderr.
"""

from __future__ import annotations

import json
import sys


def _read_exact(stream, n: int) -> bytes:
    data = stream.read(n)
    if len(data) != n:
        raise EOFError("the request ended early")
    return data


def main() -> int:
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr            # a stray print() of an engine must not end up in the reply
    try:
        header = json.loads(stdin.readline())
        blobs = [_read_exact(stdin, n) for n in header["lengths"]]
        from . import engines
        engine = engines.get(header["format"], header["generation"])
        if header["op"] == "compress_generic":
            result = engine.compress_generic(blobs, header["so_path"])
        elif header["op"] == "decompress_generic":
            result = engine.decompress_generic(blobs[0], header["sizes"], header["so_path"])
        else:
            raise ValueError(f"unknown lane {header['op']!r}")
        stdout.write(json.dumps({"status": "ok", "length": len(result)}).encode() + b"\n" + result)
    except BaseException as e:  # noqa: BLE001 - reported to the parent, which raises it there
        from . import engines
        stdout.write(json.dumps({"status": "error", "type": type(e).__name__, "message": str(e),
                                 "engine_error": isinstance(e, engines.EngineError)}).encode() + b"\n")
    stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
