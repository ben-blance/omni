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

**On whole projects (every file) the picture depends on what else is in the project.** We compressed twelve whole
projects (1.8 to 164 MB) with the real command and compared with Kanzi at `-l 9`:

- Koh-i-Noor's archive was **smaller than Kanzi's on nine of the twelve**, by 2.6% to 28.0%, and 14.9% smaller over all
  twelve together. The wins are the projects that hold PNG images, zip-based files or similar: Koh-i-Noor unpacks the
  deflate data inside them and codes the pixels of PNG images with a model made for images (see below), which neither
  Kanzi nor `tar+xz` does.
- It was **larger than Kanzi on three**: attrs (+0.4%), urllib3 (+0.9%) and trio (+3.2%), projects of 2 to 2.4 MB with
  almost no compressed data. Kanzi compresses code and documentation in one stream, so text that quotes the code costs it
  little; Koh-i-Noor codes them separately.
- It was smaller than `tar+xz` and than Andromeda on all twelve (17.0% and 17.4% in total).

Every file of every archive was restored and compared byte for byte. The full tables are in the
[README](../../README.md#benchmark).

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
23.6 MB (sphinx, 2,059 files, 5 MB of them Python) took 23 minutes to compress and 13 to restore, with about 0.9 GB.

Whole projects, twelve of them from 1.8 MB to 164 MB, one after another on the same laptop: 2.7 minutes to compress and
1.6 to restore for the smallest, 41 and 17 minutes for the largest (arcade, 164 MB in 2,490 files, 556 of them unpacked),
and 59 and 32 minutes for matplotlib (61 MB in 4,584 files, 485 unpacked). Peak memory was 0.42 to 0.8 GB on the
projects up to 9 MB (flask restoring: 0.78 GB; sphinx, 23.6 MB, 0.94 GB) and between 1.1 and 1.5 GB on the four that are
16 MB or more and hold much compressed data (pip, pillow, matplotlib, arcade; the highest, arcade compressing, 1.51 GB).
Times on this laptop vary by about 20% from one run to the next.

The image model adds time and memory in proportion to the pixels it codes, because it works at about 0.8 MB per second and
holds a table of up to 256 MB per image it is working on (up to 512 MB at a time, and when restoring a few images ahead).
Compared with unpacking alone it added 11 minutes to compress and 6 to restore on arcade (500 MB of pixels coded),
about 1 and 5 on matplotlib (448 MB), 2.5 and 2 on pillow (63 MB), and under 2 minutes each way on every other project;
restoring needs up to about 0.5 GB more memory than unpacking alone (matplotlib 1.35 GB, pillow 1.14 GB, arcade 1.2 GB).
Projects without PNG images (poetry, virtualenv, trio) are not affected: the archives are the same to within one byte.

## What gets compressed how

- Python files (`.py`, `.pyi`) go to the Koh-i-Noor engine, which learns from all of them together.
- All other files that can be compressed (documentation, configuration, data files, and any Python file the engine can't
  reproduce exactly, for example one that isn't UTF-8 or contains a form feed) are coded together as one stream by
  Koh-i-Noor's own general-purpose model, which also learns across files. This is smaller than the standard `xz` used by
  Andromeda on most projects, and about the same on projects that are mostly images. If those files add up to more than
  8 MB, `xz` is used for them instead (the model codes about 60 to 100 KB per second).
- Files that hold zlib data (PNG images, `.gz`, zip-based files such as `.zip`, `.whl` and `.jar`, and PDF) are
  **unpacked** when that pays off. Such data is already compressed with "deflate", which no compressor can shrink much
  further. OMNI decompresses it, keeps the unpacked data in one shared block (compressed with `xz`), and writes down the
  settings that give the original bytes back. On restore it compresses the data again with its own copy of zlib 1.3.1
  (the same result on every platform, unlike the zlib installed on your computer) and checks every file before writing
  it. A file whose data cannot be rebuilt exactly (made by another compressor, damaged, or something odd) is left as it
  is, and so is any file where unpacking would not make it smaller. Looking inside these files costs little next to the
  neural engine: projects with a few such files took the same time as before, within the 20% by which runs differ. Memory
  is kept bounded: files are examined one at a time (several at once only while they unpack to under 8 MB each), and
  restoring rebuilds one file at a time. A file that unpacks to 100 MB needs roughly 0.8 GB more while it is examined,
  because the `xz` run over it holds about 0.7 GB. Data that would take one file past 512 MB of unpacked data is left as
  it is, and so is whatever would take one archive past 1.5 GB.
- **The pixels of PNG images** (when the image is a plain, not interlaced one) are not left to `xz`: they are coded with
  an image model of OMNI's own, which looks at the pixels around each pixel in the rows above and to the left, and an
  arithmetic coder. It uses whole numbers only. Before this release it was checked on Linux, macOS and Windows, on x86-64 and
  ARM64: each of the six coded the same test images to the same bytes as the development machine and rebuilt every file
  exactly. On the images of the
  projects measured it makes the unpacked image data about a third smaller than `xz` does; on restore the pixels are decoded and the PNG's
  deflate data is rebuilt as before, with every file checked before it is written. The filter byte of every row of the image
  stays with `xz`. The model codes at most 500 MB of pixels per archive (in file order; the rest of the images stays
  with `xz`), none for an image of more than 128 MB, and an image it cannot make smaller is stored. If the image library
  is missing or is another version when an archive is restored, every file but those images is still restored, and
  omni says which files and why.
- Other files that are already compressed (JPEG, video, audio, fonts, ...) are stored as they are, unless the same file
  appears more than once in the project (for example one test image copied into many folders): those copies go into the
  shared stream, where a repeat costs a few bytes. Nothing is lost.

Archives that use the general-purpose stream are written in format v4, and archives with unpacked files in format v5.
Only omni 0.2.3 and newer open them; older versions say that they need updating instead of misreading the archive.
Archives made with Andromeda never use unpacking and stay readable by omni 0.2.2.

## Safety checks

Before decompressing, OMNI checks that the compressed data is intact and that your installed model and engine match the
ones that made the archive.

- **Damaged data:** the affected files are not written; intact files are restored.
- **Different model or engine:** nothing is written, and OMNI says why.

Every restored file is checked against the original before it is written.

## Settings

You normally don't need these. The first two don't change what ends up in an archive.

| Environment variable | Effect |
|---|---|
| `OMNI_THREADS` | Number of engine threads. By default up to 4, never more than your CPUs |
| `OMNI_ENGINE_BUILD` | `baseline`, `haswell` or `avx512`. By default the best one your processor supports |
| `OMNI_UNPACK` | Set to `0` to leave the data inside PNG, zip and similar files as it is: faster, and archives are larger when a project holds many such files. The archives open with every omni 0.2.3 |
| `OMNI_UNPACK_IMAGES` | Set to `0` to keep unpacking but leave the pixels of PNG images to `xz` instead of the image model: faster (the model codes about 0.8 MB of pixels per second), and the archives are larger when a project holds many or large images. The archives open with every omni 0.2.3 |
