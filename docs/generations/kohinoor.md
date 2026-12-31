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
- **Faster, and more memory on small inputs.** On the two small samples it compressed in 0.33 to 0.42 of Andromeda's time and
  restored in 0.68; on the nine benchmark projects it compressed in about a quarter of Andromeda's time. It needs about
  400 MB on small inputs (Andromeda about 270 MB). See below.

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

Measured on 29 and 30 December 2026 (omni 0.2.3) on a laptop with 16 threads and 7.7 GB of memory (about 5.5 GB of it free),
with nothing else running. Times are for the whole command: the median of three runs for the small samples, one run for each project. Peak memory is the largest
of the processes the command started.

| Sample | Archive size | Compress | Decompress | Peak memory |
|---|---|---|---|---|
| Ordinary code, 36 KB | 12.9% smaller than Andromeda | 3.3 s (0.42× Andromeda) | 5.4 s (0.68×) | 407 MB (Andromeda 274 MB) |
| Data tables, 46 KB | 47.1% smaller than Andromeda | 3.7 s (0.33×) | 7.4 s (0.68×) | 414 MB (Andromeda 269 MB) |

Neural compression is slow next to ordinary compressors: roughly 23 KB of Python per second to compress and 10 to restore.
On the Python files of the nine benchmark projects (17 MB), one after another, Koh-i-Noor took 12.2 minutes to compress and
28.0 to restore, with at most 1.07 GB of memory (the largest, pydantic: 4.2 and 10.0 minutes). Andromeda took 47 and 46
minutes on the same laptop.

Whole projects, twelve of them from 1.8 MB to 164 MB, one after another on the same laptop, with omni choosing how to run
(see [Running within the memory you have](#running-within-the-memory-you-have)):

| project | all files | compress | peak memory | restore | peak memory |
|---|---|---|---|---|---|
| flask | 1.81 MB | 0.7 min | 1,005 MB | 1.1 min | 859 MB |
| attrs | 2.03 MB | 0.5 min | 555 MB | 1.0 min | 490 MB |
| urllib3 | 2.21 MB | 0.9 min | 773 MB | 2.1 min | 551 MB |
| trio | 2.43 MB | 1.4 min | 701 MB | 3.0 min | 531 MB |
| httpx | 3.32 MB | 1.2 min | 820 MB | 1.0 min | 664 MB |
| poetry | 8.85 MB | 1.8 min | 763 MB | 4.6 min | 569 MB |
| sphinx | 23.57 MB | 3.6 min | 1,647 MB | 10.6 min | 1,047 MB |
| virtualenv | 5.98 MB | 1.1 min | 718 MB | 2.8 min | 530 MB |
| pip | 16.16 MB | 8.9 min | 1,630 MB | 19.9 min | 982 MB |
| pillow | 73.52 MB | 4.8 min | 1,475 MB | 5.6 min | 1,170 MB |
| matplotlib | 61.06 MB | 22.7 min | 1,806 MB | 21.5 min | 1,582 MB |
| arcade | 164.08 MB | 22.3 min | 1,926 MB | 10.0 min | 1,610 MB |

The first seven took 10.1 minutes to compress and 23.4 to restore, the five others 59.7 and 59.8. omni ran everything side
by side except matplotlib's compress, which it ran one after the other because side by side would have needed more than
half of the free memory. Every file of every archive was restored and compared byte for byte, and the archives are the
same size as in the [README](../../README.md#benchmark) tables. Times on this laptop vary by about 20% from one run to the next.

The image model works at about 0.8 MB of pixels per second and holds a table of up to 256 MB per image it is working on (up
to 512 MB at a time, and when restoring a few images ahead). Looking inside PNG, zip and similar files and coding the pixels
of PNG images is a part of the work of its own (the unpack lane), which runs beside the neural engine when memory allows. Run
on its own it took under a minute on eight of the twelve projects, 2.5 minutes on sphinx and pillow, 12 on matplotlib and 20 on
arcade to compress. Restoring, it took 1.7 minutes on sphinx, 1.5 on pillow, 9.3 on matplotlib and 10.3 on arcade. Its memory grows with the number of PNG images: on its own it added 65 MB (trio, one PNG file) to
1,032 MB (matplotlib, 1,419 PNG files) on top of the files omni had already read. Projects without PNG images (poetry,
virtualenv, trio) are not affected: the archives are the same to within one byte.

## Running within the memory you have

`omni compress` and `omni decompress` do up to three kinds of work that do not depend on each other: the neural engine codes
the Python files, one part looks inside PNG, zip and similar files (and codes the pixels of PNG images), and one part codes
all the other files. omni can run them in three ways. **Every way writes the same archive and restores the same files** (on
every project we ran, each way we tried gave the same archive, byte for byte); they differ in time and in memory:

| Way | What runs | Time and memory |
|---|---|---|
| **Side by side** | the kinds of work at once | the fastest, and the most memory: it holds all of them at once |
| **One after the other** | the same work, in turn | slower when a project holds more than Python files; the memory of the biggest part |
| **Low memory** (compress only) | one after the other, and the neural engine codes the Python files in a slower way that needs less memory | the slowest, and the least memory |

Restoring has the first two ways. Compressing each of six projects in each way (the side-by-side figures are from the runs
where omni chose that way itself, the others were forced with `OMNI_LANES`; times are medians, memory is the highest peak
among the runs):

| project | side by side | one after the other | low memory |
|---|---|---|---|
| flask | 0.7 min, 1,005 MB | 1.2 min, 837 MB | 3.5 min, 837 MB |
| sphinx | 3.6 min, 1,647 MB | 6.4 min, 1,075 MB | 21.2 min, 938 MB |
| pip | 8.9 min, 1,630 MB | 9.3 min, 1,572 MB | 24.0 min, 1,089 MB |
| pillow | 4.8 min, 1,475 MB | 5.2 min, 1,308 MB | 16.2 min, 1,231 MB |
| matplotlib | 17.0 min, 2,745 MB (measured on 28 December) | 22.8 min, 1,862 MB | 52.3 min, 1,274 MB |
| arcade | 22.3 min, 1,926 MB | 25.2 min, 1,498 MB | 38.9 min, 1,461 MB |

Restoring one after the other instead of side by side: sphinx 9.6 min and 941 MB (side by side 10.6 min and 1,047 MB), pillow
5.8 min and 989 MB (5.6 min and 1,170 MB), arcade 13.8 min and 1,103 MB (10.0 min and 1,610 MB).

**How omni chooses.** When the command starts, omni reads the free memory (the smaller of what the system says can be used
without swapping and what is left under a container's limit) and estimates what each way needs for these files. It takes the
fastest way whose estimate is at most half of the free memory, and says so on screen when that is not side by side.

- If no way fits in half, it takes the one that needs least, as long as that is at most 85% of the free memory, and prints a
  warning. This is a best effort, not a guarantee: the system may still stop the command if other programs take memory.
- If even that is over 85%, omni asks in a terminal (the default answer is no). Where nobody can be asked, it stops and
  says so; `--yes` (`-y`) goes on anyway.
- Where the free memory cannot be read, compress takes the way that needs least and restore runs one after the other, and
  omni says so once.
- A part of the work is started beside the running ones only if its own estimate also fits beside what the running ones may
  still take; otherwise it waits for them.
- `-v` (`--verbose`) shows what omni found, what each way would need, which it chose and how long each part took.
  `OMNI_MEMORY_MB` tells omni how much memory it may count on instead of reading it, and `OMNI_LANES` chooses the way by hand
  (`side-by-side`, `one-after-the-other` or `low-memory`); see Settings.

**What the measurements show, and what they do not.**

- The estimates are predictions made before the work starts, from the size of the Python files and from whether there are files
  to look inside. In all 24 runs where omni chose the way (twelve projects, compress and restore), the estimate of the way it
  chose was above the measured peak: the peak was 34% to 97% of it.
- For the two slower ways it was not always so. Of 19 runs (16 compress, 3 restore), 7 compress runs peaked above the estimate,
  by 3% to 20%: four on pillow and three on arcade, both projects that hold many PNG images. No restore was above its
  estimate. For a project with many PNG images, treat the estimate of these two ways as up to about 20% low. The cause is only
  partly known: on arcade (949 MB) and matplotlib (1,032 MB) the part that looks inside the images needed, on its own, more than
  omni allows for it (760 MB); on pillow (739 MB) it did not, and we could not show what else adds up.
- The largest peak in the 24 runs where omni chose was 35% of the memory that was free when the command started (arcade, compress,
  1,926 MB of 5,458 MB). The cases where memory is tight (an estimate above half of the free memory) were tested with made-up
  memory sizes, not in real runs, so the 85% limit has not been checked against a real machine that is short of memory.
- All these figures were measured on one Linux x86-64 laptop. On macOS and Windows omni reads the free memory with the
  system's own calls: on every platform our tests run on (Linux x86-64 and ARM64, macOS Apple Silicon and Intel, Windows x86-64
  and ARM64) we checked that it reads a plausible figure and that the choice follows it, but memory peaks were not measured
  there.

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

You normally don't need these. The first four don't change what ends up in an archive.

| Environment variable | Effect |
|---|---|
| `OMNI_THREADS` | Number of engine threads. By default up to 8, never more than your CPUs, and fewer while other programs keep the processor busy (omni measures what is fastest). A number set here is used as it is |
| `OMNI_ENGINE_BUILD` | `baseline`, `haswell` or `avx512`. By default the best one your processor supports |
| `OMNI_MEMORY_MB` | How many MB of memory omni may count on, instead of the free memory it reads. For a shared machine, or a limit omni cannot see |
| `OMNI_LANES` | `side-by-side`, `one-after-the-other` or `low-memory`: choose the way by hand instead of from the free memory (`low-memory` applies to compress only; restore then runs one after the other) |
| `OMNI_UNPACK` | Set to `0` to leave the data inside PNG, zip and similar files as it is: faster, and archives are larger when a project holds many such files. The archives open with every omni 0.2.3 |
| `OMNI_UNPACK_IMAGES` | Set to `0` to keep unpacking but leave the pixels of PNG images to `xz` instead of the image model: faster (the model codes about 0.8 MB of pixels per second), and the archives are larger when a project holds many or large images. The archives open with every omni 0.2.3 |
