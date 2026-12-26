"""Builds omni's image coder (omni_img.c) for the six platforms omni supports, with `zig cc`, into src/omni/lib/.
omni.unpack uses it to code the pixels of PNG images and to decode them again on restore, so every computer must get exactly
the same bytes from it: the code is integers only (see the header of omni_img.c), and the CPU target is the baseline of each
architecture (no CPU-specific instructions), so a library built here runs on any computer of its platform.

usage: python3 native/build_img.py [output folder, default src/omni/lib]
Needs `zig` on the PATH. omni_imgtab.h is written by gen_imgtab.py (checked here: the table must be the one it makes)."""
import hashlib, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB_DIR = HERE.parent / "src" / "omni" / "lib"
TARGETS = {
    "linux-x86_64": ("x86_64-linux-gnu.2.17", ".so"),
    "linux-aarch64": ("aarch64-linux-gnu.2.17", ".so"),
    "macos-x86_64": ("x86_64-macos", ".dylib"),
    "macos-aarch64": ("aarch64-macos", ".dylib"),
    "windows-x86_64": ("x86_64-windows-gnu", ".dll"),
    "windows-aarch64": ("aarch64-windows-gnu", ".dll"),
}


def main():
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else LIB_DIR
    sys.path.insert(0, str(HERE))
    import gen_imgtab
    table = gen_imgtab.table()
    header = (HERE / "omni_imgtab.h").read_text()
    numbers = [int(v) for v in header.split("{", 1)[1].split("}", 1)[0].replace("\n", " ").replace(",", " ").split()]
    if numbers != table:
        sys.exit("omni_imgtab.h is not the table gen_imgtab.py writes")
    out.mkdir(parents=True, exist_ok=True)
    for platform, (target, ext) in TARGETS.items():
        lib = out / f"libomnimg-{platform}{ext}"
        cmd = ["zig", "cc", "-O2", "-shared", "-fPIC", "-fvisibility=hidden", "-fno-ident", "-s", "-Wall", "-Wextra", "-target", target,
               "-o", str(lib), str(HERE / "omni_img.c")]
        if "macos" in target:              # otherwise the install name records the full path of the output file
            cmd += ["-install_name", f"@rpath/{lib.name}"]
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=HERE)
        if r.returncode or r.stderr.strip():
            sys.exit(f"{lib.name}: {r.stderr}")
        data = lib.read_bytes()
        assert b"/home/" not in data and b"/Users/" not in data, f"{lib.name} contains a local path"
        lib.chmod(0o755)
        print(f"{lib.name:<36}{len(data):>9,} B  sha256 {hashlib.sha256(data).hexdigest()[:16]}")
    for junk in [*out.glob("*.lib"), *out.glob("*.pdb")]:        # Windows import library and debug info: not needed
        junk.unlink()


if __name__ == "__main__":
    main()
