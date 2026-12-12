# Koh-i-Noor

[All generations](../README.md)

| | |
|---|---|
| Status | **Default and recommended** |
| Archive name ends in | `.satish_kohinoor` |
| Runs on | Linux x86-64 with Python 3.10 |

## Use it

```
omni model update                        # install it and make it the default
omni compress my_project/                # -> my_project.satish_kohinoor
omni decompress my_project.satish_kohinoor --out restored/
```

If another generation is still your default, add `--model kohinoor` to `omni compress`.

## Compared with Andromeda

- **Smaller archives.** On the Python files of nine whole projects (0.6 to 6.2 MB each), 29% smaller in total, and 23%
  to 35% smaller on every project. See the [benchmark](../../README.md#benchmark).
- **Archives move between computers.** Koh-i-Noor does its calculations with its own engine, designed to give identical
  results on every processor. In our tests of that engine, archives restored correctly on Linux (x86-64 and ARM64),
  macOS (Apple Silicon) and Windows (x86-64).
- **Damage is detected before decompressing.**
- **Slower to compress, and more memory on small inputs.** See below.

## Compared with Kanzi

[Kanzi](https://github.com/flanglet/kanzi-go) at its highest level (`-l 9`) is the strongest ordinary compressor we
compared with. On Python files, Koh-i-Noor's archives were smaller on every project we measured:

- the nine projects of the [benchmark](../../README.md#benchmark): 2.6% to 10.8% smaller, 5.0% in total;
- eight more projects that were never used to develop it (1.3 to 8.0 MB of Python each): 0.7% to 7.1% smaller, 2.0% in
  total.

The lead shrinks as projects get bigger. Projects with more than 8 MB of Python have not been tested. Kanzi takes a
second or two for what takes Koh-i-Noor minutes.

**On whole projects (every file) Koh-i-Noor is larger than Kanzi:** by 0.7% to 4.3% on seven projects (2.2% in total). It
is smaller than `tar+xz` on all seven (4.0% in total) and smaller than Andromeda on all seven (4.2% in total); see the
[table](../../README.md#benchmark). Kanzi compresses code and documentation in one stream, so text that quotes the code
costs it little; Koh-i-Noor codes them separately.

## Size, speed and memory

Measured on a laptop (the engine used 4 threads). Times are for the whole command, the median of three runs.

| Sample | Archive size | Compress | Decompress |
|---|---|---|---|
| Ordinary code, 36 KB | 12.9% smaller than Andromeda | 10 s (1.4× Andromeda) | 6.7 s (0.9×) |
| Data tables, 46 KB | 47.1% smaller than Andromeda | 14 s (1.4×) | 8.9 s (0.8×) |

Neural compression is slow: expect a few kilobytes per second. On large inputs, whole projects took Koh-i-Noor 1.5
times as long as Andromeda to compress and about the same time to restore (all nine benchmark projects: 72 minutes to
compress and 44 to restore).

It used about 380 MB of memory on the small samples (Andromeda about 270 MB). Memory grows with the size of the input:
a 6 MB project needed about 0.8 GB (Andromeda about 1.3 GB), and an 8 MB project about 1.1 GB. A whole project of
23.6 MB (sphinx, 2,059 files, 5 MB of them Python) took 19 minutes to compress and 11 to restore, with about 0.76 GB.

## What gets compressed how

- Python files (`.py`, `.pyi`) go to the Koh-i-Noor engine, which learns from all of them together.
- All other files that can be compressed (documentation, configuration, data files, and any Python file the engine can't
  reproduce exactly, for example one that isn't UTF-8 or contains a form feed) are coded together as one stream by
  Koh-i-Noor's own general-purpose model, which also learns across files. This is smaller than the standard `xz` used by
  Andromeda on most projects, and about the same on projects that are mostly images. If those files add up to more than
  8 MB, `xz` is used for them instead (the model codes about 60 to 100 KB per second).
- Files that are already compressed (images, archives) are stored as they are, unless the same file appears more than once in the
  project (for example one test image copied into many folders): those copies go into the shared stream, where a repeat costs a few
  bytes. Nothing is lost.

Archives that use the general-purpose stream are written in format v4, which only omni 0.2.3 and newer open; older
versions say that they need updating instead of misreading the archive.

## Safety checks

Before decompressing, OMNI checks that the compressed data is intact and that your installed model and engine match the
ones that made the archive.

- **Damaged data:** the affected files are not written; intact files are restored.
- **Different model or engine:** nothing is written, and OMNI says why.

Every restored file is checked against the original before it is written.

## Settings

You normally don't need these. Neither changes what ends up in an archive.

| Environment variable | Effect |
|---|---|
| `OMNI_THREADS` | Number of engine threads. By default up to 4, never more than your CPUs |
| `OMNI_ENGINE_BUILD` | `baseline`, `haswell` or `avx512`. By default the best one your processor supports |
