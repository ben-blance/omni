"""Builds omni's pinned zlib (omni_zlib.zig + the unchanged zlib 1.3.1 C sources) for the six platforms omni supports, with
`zig`, into src/omni/lib/. omni.unpack uses it to rebuild deflate data byte for byte, so every computer must get the
same output from it; a system zlib can differ between computers.

The deflate code is zlib's own C code, compiled as it is; omni_zlib.zig is only the thin layer omni calls. Zig reads
zlib's header through `zig translate-c`, so the struct layouts are the ones of each target's own zlib.h.

usage: python3 native/build_zlib.py <zlib-1.3.1.tar.gz> [output folder, default src/omni/lib]
The tarball is the official release (https://zlib.net or github.com/madler/zlib, tag v1.3.1); it is checked against the
SHA-256 below before anything is built."""
import hashlib, subprocess, sys, tarfile, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB_DIR = HERE.parent / "src" / "omni" / "lib"
SHA256 = "9a93b2b7dfdac77ceba5a558a580e74667dd6fede4585b91eefb60f03b72df23"
SOURCES = ["adler32.c", "crc32.c", "deflate.c", "trees.c", "zutil.c"]
TARGETS = {
    "linux-x86_64": ("x86_64-linux-gnu.2.17", ".so"),
    "linux-aarch64": ("aarch64-linux-gnu.2.17", ".so"),
    "macos-x86_64": ("x86_64-macos", ".dylib"),
    "macos-aarch64": ("aarch64-macos", ".dylib"),
    "windows-x86_64": ("x86_64-windows-gnu", ".dll"),
    "windows-aarch64": ("aarch64-windows-gnu", ".dll"),
}


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    tarball = Path(sys.argv[1])
    OUT = Path(sys.argv[2]).resolve() if len(sys.argv) == 3 else LIB_DIR
    if hashlib.sha256(tarball.read_bytes()).hexdigest() != SHA256:
        sys.exit(f"{tarball} is not the official zlib-1.3.1.tar.gz (checksum differs)")
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(tarball) as t:
            t.extractall(tmp, filter="data")
        src = Path(tmp) / "zlib-1.3.1"
        header = Path(tmp) / "omni_zlib_c.h"
        header.write_text('#include <stdlib.h>\n#include "zlib.h"\n')
        for platform, (target, ext) in TARGETS.items():
            work = Path(tmp) / platform
            work.mkdir()
            lib = OUT / f"libomnizlib-{platform}{ext}"
            # zlib.h and stdlib.h of this target, as Zig declarations (the module "c" of omni_zlib.zig)
            translated = subprocess.run(["zig", "translate-c", "-lc", "-I", str(src), "-target", target, str(header)],
                                        check=True, capture_output=True, text=True, cwd=work).stdout
            (work / "c.zig").write_text(translated, encoding="utf-8")
            built = work / lib.name
            cmd = ["zig", "build-lib", "-dynamic", "-O", "ReleaseFast", "-fstrip", f"-femit-bin={built}", "-fno-emit-h", "-lc",
                   "--name", "omnizlib", "-target", target]
            if "macos" in target:          # otherwise the install name records the full path of the output file
                cmd += ["-install_name", f"@rpath/{lib.name}"]
            # -fvisibility=hidden: zlib's own functions stay inside the library, so a zlib of the host program can never
            # take their place; only the four omz_* functions are exported
            cmd += ["--dep", "c", f"-Mroot={HERE / 'omni_zlib.zig'}", "-I", str(src), "-cflags", "-fvisibility=hidden", "--",
                    *[str(src / n) for n in SOURCES], f"-Mc={work / 'c.zig'}"]
            subprocess.run(cmd, check=True, cwd=work)
            data = built.read_bytes()
            assert b"/home/" not in data and b"/Users/" not in data and tmp.encode() not in data, \
                f"{lib.name} contains a local path"
            lib.write_bytes(data)
            lib.chmod(0o755)
            print(f"{lib.name:<34}{len(data):>10,} B  sha256 {hashlib.sha256(data).hexdigest()[:16]}")
        for junk in [*OUT.glob("*.lib"), *OUT.glob("*.pdb")]:     # Windows import library and debug info: not needed
            junk.unlink()


if __name__ == "__main__":
    main()
