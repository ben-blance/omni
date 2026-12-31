"""How much memory there is, and how to run within it.

Compressing and restoring work on several lanes that do not depend on each other (the neural engine's, the unpacked files', the
other files'). Side by side is the fastest way, but it holds the memory of all lanes at once; one after the other holds about the
largest only; an engine may also have a slower way to run its own lane that needs less (the engine option `low_memory`).
Every way writes the same archive and restores the same files. omni reads the free memory when the command starts, estimates
what each way needs for these files, and takes the fastest one that fits (choose()).

The free memory is what the system says can be used without swapping, and, inside a container or a systemd slice, what is left
under its limit. OMNI_MEMORY_MB tells omni how much it may count on instead (for a machine that is shared, or a limit omni
cannot see). Where the memory cannot be read, the answer is None and the caller takes the way that needs the least (nothing is
started on a guess).

Before another lane is started while others run, the memory the running ones may still take (their estimate minus what they hold
now) plus the new lane's estimate has to fit in half of what is free at that moment (fits()); if it does not, the new lane waits.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from dataclasses import dataclass

MB = 1_000_000
FRACTION = 0.5      # a way is used when its estimate is at most this part of the free memory
TIGHT = 0.85        # if none is, the smallest one is used when its estimate is at most this part (and the user is warned: a best
                    # effort, not a guarantee; above it the user is asked, or the command stops)

# where the system keeps what is read here (a test points them at a made-up tree)
_PROC_MEMINFO = "/proc/meminfo"
_PROC_CGROUP = "/proc/self/cgroup"
_SYS_CGROUP = "/sys/fs/cgroup"


def available() -> tuple[int | None, str]:
    """(bytes that can still be used without swapping, where that was read); (None, why not) when it cannot be told."""
    forced = os.environ.get("OMNI_MEMORY_MB", "").strip()
    if forced:
        try:
            value = float(forced)
            if value > 0:
                return int(value * MB), "OMNI_MEMORY_MB"
        except ValueError:
            pass
        bad = f" (OMNI_MEMORY_MB={forced!r} is not a positive number: ignored)"
    else:
        bad = ""
    try:
        if sys.platform.startswith("linux"):
            found, source = _linux()
        elif sys.platform == "darwin":
            found, source = _macos()
        elif sys.platform in ("win32", "cygwin"):
            found, source = _windows()
        else:
            found, source = None, f"no way to read it on {sys.platform}"
    except Exception as e:  # noqa: BLE001 - never stops the command
        found, source = None, f"could not be read ({type(e).__name__})"
    return found, source + bad


def _linux() -> tuple[int | None, str]:
    with open(_PROC_MEMINFO) as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                free, source = int(line.split()[1]) * 1024, "MemAvailable in /proc/meminfo"
                break
        else:
            return None, "no MemAvailable in /proc/meminfo"
    left = _cgroup_left()
    if left is not None and left < free:
        free, source = left, "the limit of the container or slice this runs in"
    return free, source


def _cgroup_left() -> int | None:
    """Memory left under the tightest limit of the control group this process is in (cgroup v2, then v1); None if unlimited."""
    left = None

    def note(limit: str, used: str) -> None:
        nonlocal left
        try:
            cap, now = limit.strip(), int(used.strip())
            if cap == "max" or int(cap) >= 1 << 60:
                return
            value = int(cap) - now
        except ValueError:
            return
        left = value if left is None else min(left, value)

    def read(path: str) -> str | None:
        try:
            with open(path) as f:
                return f.read()
        except OSError:
            return None

    groups = read(_PROC_CGROUP) or ""
    for line in groups.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        if parts[0] == "0" and parts[1] == "":                      # cgroup v2: this group and every group above it
            path = parts[2].strip("/")
            while True:
                base = _SYS_CGROUP + ("/" + path if path else "")
                limit, used = read(base + "/memory.max"), read(base + "/memory.current")
                if limit is not None and used is not None:
                    note(limit, used)
                if not path:
                    break
                path = path.rpartition("/")[0]
        elif "memory" in parts[1].split(","):                      # cgroup v1
            base = _SYS_CGROUP + "/memory" + parts[2].rstrip("/")
            for b in (base, _SYS_CGROUP + "/memory"):
                limit, used = read(b + "/memory.limit_in_bytes"), read(b + "/memory.usage_in_bytes")
                if limit is not None and used is not None:
                    note(limit, used)
    return left


def _macos() -> tuple[int | None, str]:
    out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5, check=True).stdout
    page, pages = 4096, {}
    for line in out.splitlines():
        if "page size of" in line:
            page = int(line.split("page size of")[1].split()[0])
        elif ":" in line:
            name, _, value = line.partition(":")
            try:
                pages[name.strip()] = int(value.strip().rstrip("."))
            except ValueError:
                pass
    free = sum(pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative")) * page
    return (free, "vm_stat") if free else (None, "vm_stat gave nothing")


def _windows() -> tuple[int | None, str]:
    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    status = Status()
    status.dwLength = ctypes.sizeof(Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):      # type: ignore[attr-defined]
        return None, "GlobalMemoryStatusEx failed"
    return int(status.ullAvailPhys), "GlobalMemoryStatusEx"


def process_rss() -> int | None:
    """The memory this process holds now (its resident set); where the system does not say, the most it has held; None if unknown."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/statm") as f:
                return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        if sys.platform in ("win32", "cygwin"):
            class Counters(ctypes.Structure):
                _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]
            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            handle = ctypes.windll.kernel32.GetCurrentProcess()                    # type: ignore[attr-defined]
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(                         # type: ignore[attr-defined]
                ctypes.c_void_p(handle), ctypes.byref(counters), counters.cb)
            return int(counters.WorkingSetSize) if ok else None
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak if sys.platform == "darwin" else peak * 1024)             # macOS: bytes, elsewhere: KiB
    except Exception:  # noqa: BLE001
        return None


@dataclass
class Decision:
    index: int               # which of the options was taken
    name: str
    estimate: int            # its estimated peak, bytes
    free: int | None         # the free memory it was chosen against
    status: str              # "fits", "tight" (the smallest way, using most of the free memory: a best effort), "short" (even that
                             # does not fit in TIGHT of it: the user is asked, or the command stops), "unknown" (the free memory
                             # could not be read: the default way, which callers set to the one needing least)


def choose(options: list[tuple[str, int]], free: int | None, default: int) -> Decision:
    """options: (name, estimated peak in bytes), the fastest first and the one needing least last. The first whose estimate is at
    most FRACTION of the free memory is taken; if none is, the last one when it is at most TIGHT of it; otherwise the last one,
    with status "short". With the free memory unknown, options[default]."""
    if free is None:
        name, estimate = options[default]
        return Decision(default, name, estimate, None, "unknown")
    for i, (name, estimate) in enumerate(options):
        if estimate <= free * FRACTION:
            return Decision(i, name, estimate, free, "fits")
    last = len(options) - 1
    name, estimate = options[last]
    return Decision(last, name, estimate, free, "tight" if estimate <= free * TIGHT else "short")


def fits(extra: int, committed: int, free: int | None) -> bool | None:
    """Does a lane that needs about `extra` bytes fit in `free`, with `committed` more bytes still to be taken by the lanes that
    run already? The same share of the free memory as when the way was chosen (FRACTION). None if `free` is not known.
    If no other program has taken memory since the way was chosen, this holds whenever the way was chosen to fit (what the
    running lanes have taken since is in `free` and no longer in `committed`)."""
    return None if free is None else committed + extra <= free * FRACTION


def fits_now(extra: int, committed: int = 0) -> bool | None:
    """fits() against the free memory as it is now. None if it cannot be read."""
    return fits(extra, committed, available()[0])
