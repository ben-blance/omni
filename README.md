<div align="center">

# OMNI

<img width="500" height="500" alt="1shot__6_-removebg-preview" src="https://github.com/user-attachments/assets/7e11c236-aa11-4371-9e34-e327a8c39b71" />

</div>

OMNI is a neural compressor for Python source code: a trained sequence model predicts the code. On Python code it makes
smaller archives than `zip`, `tar+xz` and [Kanzi](https://github.com/flanglet/kanzi-go) (a strong general-purpose
compressor), and is far slower. On whole projects, with every file packed, it was smaller than `tar+xz` and
Andromeda on all twelve we measured, and smaller than Kanzi on nine of them (by up to 28%, the most on projects that hold many PNG, zip or similar files);
on the other three it was 0.4% to 3.2% larger. On eleven further, mostly small projects that were not used to develop it,
it was 0.4% smaller than Kanzi in total (smaller on seven, larger on four) and smaller than `tar+xz` and Andromeda on all
eleven ([benchmark](#benchmark)).

**Documentation:** [Overview](docs/README.md) · [Koh-i-Noor](docs/generations/kohinoor.md) ·
[Andromeda](docs/generations/andromeda.md) · [Archive format](docs/satish-format.md)

```
omni compress my_project/
# -> my_project.satish_kohinoor

omni decompress my_project.satish_kohinoor --out restored/
# -> restored/  (byte-identical to the original)
```

## Install

Needs Linux x86-64 and Python 3.10.

```
pip install omni-compress
omni model update
```

Or with `pipx`: `pipx install omni-compress`, then `omni model update`. The engine only exists for Python 3.10, so if
that isn't your default Python, use `pipx install --python python3.10 omni-compress`.

`omni model update` installs the latest generation with everything it needs: the model and the compression engine. Run
it again whenever you want the newest one.

**Upgrading from 0.2.2?** Your archives still open. Compression keeps using Andromeda, with a warning, until you run
`omni model update`. See [Andromeda](docs/generations/andromeda.md).

## Benchmark

All the `.py` files of nine Python projects, smallest first. Each figure is how much smaller the archive is than the
original code, so **higher is better**.

| project | Python code | Koh-i-Noor | Andromeda | Kanzi | tar+xz | zip |
|---|---|---|---|---|---|---|
| httpx | 0.57 MB | 89.7% | 86.5% | 88.5% | 85.4% | 78.3% |
| attrs | 0.57 MB | 88.0% | 84.2% | 86.8% | 83.0% | 75.9% |
| flask | 0.59 MB | 87.3% | 83.3% | 85.8% | 81.7% | 71.9% |
| starlette | 0.77 MB | 90.3% | 86.7% | 89.5% | 86.3% | 77.6% |
| click | 0.96 MB | 86.8% | 82.9% | 85.7% | 81.3% | 73.6% |
| rich | 1.75 MB | 90.2% | 84.9% | 89.7% | 86.6% | 76.1% |
| alembic | 2.00 MB | 91.1% | 87.4% | 90.5% | 87.3% | 80.6% |
| pytest | 3.59 MB | 88.8% | 84.7% | 88.4% | 84.6% | 76.9% |
| pydantic | 6.24 MB | 91.7% | 87.8% | 91.4% | 88.4% | 80.0% |
| **all nine** | 17.03 MB | 90.2% | 86.2% | 89.7% | 86.3% | 78.1% |

*Measured: Kanzi 2.6.0 (`-l 9`), `tar+xz` (`-9e`) and `zip` (level 9) on 29 November 2026; Koh-i-Noor and Andromeda on 5 December 2026. Koh-i-Noor's archives were made again on 28 and 30 December 2026 (omni 0.2.3) and are byte for byte the same.*

How Koh-i-Noor's archives compare:

- **With [Kanzi](https://github.com/flanglet/kanzi-go),** a much stronger compressor than `zip` or `tar+xz`: smaller on
  all nine projects, by 2.6% to 10.8%, and 5.0% smaller in total. The lead shrinks as projects get bigger: 10.8% on a
  0.57 MB project, 3.3% on 3.59 MB, 2.6% on 6.24 MB.
- **With Andromeda,** the previous generation: 29% smaller in total (23% to 35% on each project).
- **With `tar+xz`:** 28% smaller in total (27% to 31% on each project).
- **With `zip`:** 55% smaller in total, less than half the size.

These nine projects were used while Koh-i-Noor was being developed, to choose some of its changes, so the figures
above are probably a little better than you will see on new code. We also tried eight other projects that were never used
that way (urllib3, trio, aiohttp, poetry, sphinx, hypothesis, xarray and twisted; 1.3 to 8.0 MB of Python each).
Koh-i-Noor was smaller than Kanzi on all eight, by 0.7% to 7.1%, and 2.0% smaller in total. Projects with more than
8 MB of Python have not been tested; the lead over Kanzi may be smaller there, or gone.

Neural compression is slow, roughly 23 KB of Python per second to compress and 10 to restore. Time for all nine projects
on a laptop, one after another:

| | Koh-i-Noor | Andromeda | Kanzi | tar+xz | zip |
|---|---|---|---|---|---|
| Compress | 12.2 min | 47 min | 13 s | 8 s | 1 s |
| Restore | 28.0 min | 46 min | 13 s | under 1 s | under 1 s |

*Koh-i-Noor measured on 30 December 2026 (omni 0.2.3), Andromeda on 5 December, Kanzi, `tar+xz` and `zip` on 29 November, all on the same laptop.*

The largest project (pydantic, 6.2 MB of Python) took Koh-i-Noor 4.2 minutes to compress and 10.0 to restore, using about
1.1 GB of memory (Andromeda needed 1.3 GB). Memory grows with the size of the input; see the
[Koh-i-Noor page](docs/generations/kohinoor.md#size-speed-and-memory).

**Whole projects.** `omni compress` packs every file of a project, not only the Python files. Here are seven whole
projects (docs, configuration, images and everything else included), smallest first; again the saving over the original,
so **higher is better**. Koh-i-Noor codes the Python files with its neural engine and the other files with its own
general-purpose model. Files that hold zlib data (PNG images, zip-based files and similar) are unpacked first, so that
the data inside can be compressed properly, and the pixels of PNG images are coded by a model made for images; see the
[Koh-i-Noor page](docs/generations/kohinoor.md#what-gets-compressed-how).

| project | all files | Koh-i-Noor | Andromeda | Kanzi | tar+xz | zip |
|---|---|---|---|---|---|---|
| flask | 1.81 MB | 76.1% | 64.5% | 67.8% | 64.4% | 55.1% |
| attrs | 2.03 MB | 58.8% | 56.7% | 58.9% | 56.6% | 51.0% |
| urllib3 | 2.21 MB | 83.7% | 80.7% | 83.8% | 80.5% | 72.8% |
| trio | 2.43 MB | 84.8% | 80.8% | 85.3% | 80.8% | 70.1% |
| httpx | 3.32 MB | 48.6% | 33.1% | 34.5% | 33.0% | 29.9% |
| poetry | 8.85 MB | 64.5% | 48.9% | 50.7% | 49.1% | 38.2% |
| sphinx | 23.57 MB | 84.4% | 80.9% | 82.5% | 81.0% | 59.8% |
| **all seven** | 44.22 MB | 76.2% | 69.1% | 71.0% | 69.2% | 53.8% |

Five more whole projects, picked because they hold many PNG, zip or similar files (so they show the best case for
unpacking, not a typical project):

| project | all files | Koh-i-Noor | Andromeda | Kanzi | tar+xz |
|---|---|---|---|---|---|
| virtualenv | 5.98 MB | 55.3% | 36.2% | 38.0% | 36.2% |
| pip | 16.16 MB | 61.8% | 47.6% | 49.7% | 48.2% |
| pillow | 73.52 MB | 50.9% | 48.6% | 49.7% | 48.8% |
| matplotlib | 61.06 MB | 66.4% | 54.5% | 56.3% | 55.0% |
| arcade | 164.08 MB | 52.3% | 42.1% | 43.5% | 42.2% |
| **all five** | 320.80 MB | 55.2% | 46.1% | 47.5% | 46.4% |

*These two tables and the table of archive sizes below were measured on 25 December 2026 (every tool on the same files). Koh-i-Noor's archives were made again on 29 December 2026 (omni 0.2.3) and have the same size on all twelve.*

The same twelve projects as archive sizes in bytes, with how much larger (+) or smaller (−) Koh-i-Noor's archive is:

| project | Koh-i-Noor | Kanzi | vs Kanzi | tar+xz | vs tar+xz | Andromeda | vs Andromeda |
|---|---|---|---|---|---|---|---|
| flask | 432,875 | 584,949 | −26.0% | 645,864 | −33.0% | 643,608 | −32.7% |
| attrs | 837,114 | 833,621 | +0.4% | 881,360 | −5.0% | 878,694 | −4.7% |
| urllib3 | 361,086 | 357,789 | +0.9% | 432,268 | −16.5% | 426,435 | −15.3% |
| trio | 368,469 | 357,013 | +3.2% | 465,800 | −20.9% | 466,543 | −21.0% |
| httpx | 1,706,623 | 2,176,770 | −21.6% | 2,225,596 | −23.3% | 2,221,997 | −23.2% |
| poetry | 3,139,594 | 4,363,098 | −28.0% | 4,505,992 | −30.3% | 4,521,633 | −30.6% |
| sphinx | 3,665,907 | 4,129,663 | −11.2% | 4,479,432 | −18.2% | 4,505,799 | −18.6% |
| virtualenv | 2,671,459 | 3,707,330 | −27.9% | 3,810,356 | −29.9% | 3,810,069 | −29.9% |
| pip | 6,180,142 | 8,135,674 | −24.0% | 8,365,876 | −26.1% | 8,472,165 | −27.1% |
| pillow | 36,064,925 | 37,011,622 | −2.6% | 37,626,840 | −4.2% | 37,760,628 | −4.5% |
| matplotlib | 20,490,616 | 26,705,725 | −23.3% | 27,497,228 | −25.5% | 27,779,169 | −26.2% |
| arcade | 78,239,540 | 92,725,819 | −15.6% | 94,792,144 | −17.5% | 95,034,311 | −17.7% |
| **all twelve** | 154,158,350 | 181,089,073 | −14.9% | 185,728,756 | −17.0% | 186,521,051 | −17.4% |

- **Smaller than `tar+xz` and than Andromeda on every one of the twelve,** by 4.2% to 33.0% and 4.5% to 32.7% (17.0% and
  17.4% in total). On the first seven it is also smaller than `zip`, by 15.9% to 61.3% (48.5% in total).
- **Smaller than Kanzi on nine of the twelve,** by 2.6% to 28.0% (14.9% in total over all twelve). **Larger on three:**
  attrs by 0.4%, urllib3 by 0.9% and trio by 3.2%. Those are small projects with almost no compressed data, where
  Kanzi's single stream shares more between code and documentation than Koh-i-Noor's separate ones can.
- The wins over Kanzi come from unpacking and from the image model. Without unpacking, the same Koh-i-Noor was larger
  than Kanzi on eleven of these twelve projects (by 0.4% to 4.3%, 1.9% in total) and 0.1% smaller on pip. Deflate data
  looks like noise to Kanzi and `tar+xz`, so they cannot do much with the PNG and zip files inside a project. Unpacking
  alone put Koh-i-Noor 11.3% below Kanzi in total; coding the pixels of the PNG images with the image model adds a further
  4.0% off the archives (14.9% below Kanzi in total). It matters most where images are a large part of a project: matplotlib
  9.9% smaller, httpx 8.4%, sphinx 8.1%, arcade 4.0%, flask 13.8%; it does nothing for projects without PNG images.
- Every file of every archive was restored and compared byte for byte; no file was lost or changed. Andromeda here is the
  Andromeda engine with the same command.
- Time, one project after another: the first seven took Koh-i-Noor 10 min to compress and 23 to restore (Andromeda 38
  and 40, Kanzi about 38 s each way); the five others 60 and 60 min. The largest, arcade (164 MB, 2,490 files), took
  22 min to compress and 10 to restore, with 1.9 and 1.6 GB of memory; sphinx (23.6 MB, 2,059 files) 3.6 and 10.6 min with
  1.6 and 1.0 GB. The part that looks inside PNG, zip and similar files and codes the pixels of PNG images runs beside the
  neural engine; on its own it took under a minute on eight of the twelve projects, 2.5 min on sphinx and pillow, 12 on
  matplotlib and 20 on arcade (compress). Memory and times for every project, and what omni does when memory is short, are
  on the [Koh-i-Noor page](docs/generations/kohinoor.md#size-speed-and-memory).
- The image model codes at most 500 MB of pixels per archive (about 0.8 MB per second). Arcade holds about 1.1 GB of
  PNG pixels, so the model took images in file order until the 500 MB were used (416 images) and the rest stayed with `xz`;
  matplotlib (448 MB) fit entirely.
- The image model works in whole numbers only. Before this release it was checked on Linux, macOS and Windows, on x86-64
  and ARM64: each of the six coded the same test images to the same bytes as the development machine and rebuilt every
  file exactly.

**Koh-i-Noor's time and memory on the twelve whole projects.** One project after another, on a laptop with 16 threads and 7.7 GB of memory (about 5.5 GB of it free) and nothing else running. omni chose how to run: side by side, except for matplotlib's compress, which it ran one after the other. Every file of every archive was restored and compared byte for byte. Peak memory is the largest of the processes the command started.

| project | all files | Koh-i-Noor compress | Koh-i-Noor peak memory | Koh-i-Noor restore | Koh-i-Noor peak memory |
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
| **all twelve** | 365.02 MB | 69.8 min | | 83.2 min | |

*Measured on 29 December 2026 with omni 0.2.3. What omni does when memory is short, and the same projects in each of its ways: [Koh-i-Noor page](docs/generations/kohinoor.md#running-within-the-memory-you-have).*

**Where Koh-i-Noor wins by a lot, and where it does not.** The win over Kanzi on whole projects follows one thing: how
much of the project is files that hold already-compressed data, which Kanzi and `tar+xz` cannot shrink but Koh-i-Noor
unpacks and codes properly (PNG images, and PDF, zip, gzip and wheel files). The table shows, for each of the twelve projects,
the share of its bytes that sit in such files, and how Koh-i-Noor's archive compares with Kanzi's:

| project | share of its bytes in PNG, PDF, zip, gzip and wheel files | Koh-i-Noor vs Kanzi |
|---|---|---|
| httpx | 65% (mostly PNG) | −21.6% |
| virtualenv | 60% (mostly wheels) | −27.9% |
| pip | 45% (mostly `.tar.gz` and wheel files) | −24.0% |
| matplotlib | 43% (mostly PNG) | −23.3% |
| poetry | 34% (wheel and `.tar.gz` files) | −28.0% |
| arcade | 28% (PNG) | −15.6% |
| sphinx | 19% (PNG and PDF) | −11.2% |
| flask | 19% (PNG) | −26.0% |
| pillow | 8% (PNG) | −2.6% |
| attrs | 3% | +0.4% |
| urllib3 | 1% | +0.9% |
| trio | 0.1% | +3.2% |

- **Where it excels:** projects that ship compressed data. With about a fifth or more of the bytes in such files, the archive was
  11% to 28% smaller than Kanzi's (the PNG-heavy ones gain further from the image model, see above). It is also smaller
  than `tar+xz` and than Andromeda on every project, and smaller than Kanzi on Python source (first table).
- **Where it does not:** projects that hold almost none, such as trio, urllib3 and attrs. There it is about level with
  Kanzi and up to 3.2% larger, because the text, code and configuration files are all that is left to compress. It also
  does not help with JPEG, video or fonts, which are stored as they are.
- **Speed and memory:** Kanzi takes seconds where Koh-i-Noor takes minutes to hours, and Koh-i-Noor used up to 1.9 GB of
  memory on the largest projects in its fastest way. When memory is short, omni uses a slower way that needs less (see the
  [Koh-i-Noor page](docs/generations/kohinoor.md#running-within-the-memory-you-have)).
- These twelve projects are the ones unpacking and the image model were developed on, so the figures are probably a little
  better than you will see on new projects. The next table is the check on projects that were not used that way.

**Eleven projects that were not used to develop it.** After the work was finished, the same real commands were run once on
eleven whole projects that unpacking and the image model had never been tuned on (the test was written down before it
started, with what would count as a pass). They are small (0.6 to 4.0 MB)
and, except starlette, hold almost no PNG, zip or similar files, so this is the case where unpacking has little to
work with:

| project | all files | Koh-i-Noor | Kanzi | vs Kanzi | tar+xz | vs tar+xz | Andromeda | vs Andromeda | share in PNG, zip etc. |
|---|---|---|---|---|---|---|---|---|---|
| jinja | 1.15 MB | 190,894 | 188,521 | +1.3% | 236,708 | −19.4% | 231,863 | −17.7% | 0% |
| tqdm | 1.15 MB | 677,570 | 679,697 | −0.3% | 695,836 | −2.6% | 694,737 | −2.5% | 1% |
| babel | 1.28 MB | 225,889 | 246,861 | −8.5% | 294,448 | −23.3% | 295,179 | −23.5% | 5% |
| paramiko | 1.27 MB | 216,417 | 218,125 | −0.8% | 271,076 | −20.2% | 264,962 | −18.3% | 0% |
| arrow | 0.78 MB | 80,801 | 85,349 | −5.3% | 108,224 | −25.3% | 126,243 | −36.0% | 0% |
| cherrypy | 1.68 MB | 485,485 | 493,097 | −1.5% | 554,616 | −12.5% | 539,389 | −10.0% | 5% |
| marshmallow | 1.14 MB | 199,095 | 216,961 | −8.2% | 252,536 | −21.2% | 254,749 | −21.8% | 5% |
| sqlparse | 0.64 MB | 129,260 | 126,077 | +2.5% | 148,052 | −12.7% | 148,277 | −12.8% | 0% |
| unidecode | 0.93 MB | 73,449 | 86,609 | −15.2% | 119,392 | −38.5% | 252,334 | −70.9% | 0% |
| click | 1.64 MB | 350,631 | 344,969 | +1.6% | 412,628 | −15.0% | 404,483 | −13.3% | 0% |
| starlette | 4.03 MB | 2,594,986 | 2,559,042 | +1.4% | 2,617,552 | −0.9% | 2,618,684 | −0.9% | 66% |
| **all eleven** | 15.69 MB | 5,224,477 | 5,245,308 | −0.4% | 5,711,068 | −8.5% | 5,830,900 | −10.4% | |

*Run on 26 December 2026 (every tool on the same files).*

- **Against Kanzi the result is close to level:** 0.4% smaller in total, smaller on seven of the eleven (by 0.3% to 15.2%)
  and larger on four: jinja by 1.3%, sqlparse by 2.5%, click by 1.6% and starlette by 1.4%. On projects like these the
  difference from Kanzi is small either way, so this table does not show a lead over Kanzi.
- **Against `tar+xz` and Andromeda it is smaller on all eleven,** by 0.9% to 38.5% and 0.9% to 70.9% (8.5% and 10.4%
  in total).
- Unpacking and the image model helped, but only a little here: the same projects measured before unpacking existed (13 December) came to
  5,283,619 bytes, 0.7% larger than Kanzi; now 5,224,477, 1.1% less. The image model took part in four of them (one
  image in tqdm and in starlette, two in babel, four in marshmallow). Starlette, where 66% of the bytes are PNG, needs
  a note: it has four PNG files, and for three of them (2.65 MB of its 2.67 MB of PNG) the compressed data cannot be
  reproduced exactly by zlib, which unpacking needs, so they are kept as they are and only the small logo was unpacked.
  For this project the high share therefore does not help, and it is 1.4% larger than Kanzi.
- All eleven were restored byte for byte. The runs took 39 min to compress and 23 min to restore for all eleven, with at
  most 553 MB of memory (starlette). They were made before the speed-up described above, and were not repeated.

Taken together, the two sets say the same thing: the large wins over Kanzi (11% to 28%) belong to projects that ship a
lot of compressed data; on ordinary small Python projects Koh-i-Noor is close to level with Kanzi, a little smaller or a
little larger. It was smaller than `tar+xz` and than Andromeda on all 23 projects measured.

How this was measured:

- Kanzi 2.6.0 at its highest level (`-l 9`) and `xz` at its strongest setting (`-9e`) each compressed one tar of the
  files. `zip` (level 9) compresses each file separately.
- Every result from every tool was restored and checked byte for byte. Times are single runs.
- The models were not trained on any of these projects.
- The first table counts only the Python files. The whole-project tables pack every file except the folders `omni compress`
  skips by design (`.git`, caches, build folders); every tool got the same files. The Koh-i-Noor figures are the real
  `omni compress` and `omni decompress` commands, one run per project on a laptop with nothing else running. Projects with more than 8 MB of other
  files use `xz` for them, as described on the [Koh-i-Noor page](docs/generations/kohinoor.md#what-gets-compressed-how).

## Commands

```
omni compress <path> [--model NAME] [--out FILE] [-v] [-y]
```
Compresses a file or a whole directory into one archive. Every file is kept, not just `.py` (skipping `.git`,
`__pycache__`, `venv`, `node_modules`, etc.). Python source goes to the neural engine; everything else uses a standard
compressor, or is stored as it is. Uses your default generation unless `--model` is given. Writes
`<name>.satish_<generation>` unless `--out` is given.

omni reads the free memory and runs the different kinds of work side by side only when there is enough; otherwise it
takes a slower way that needs less. The archive is the same either way. `-v` (`--verbose`) says what it found, which way it
chose and how long each part took. `-y` (`--yes`) goes on without asking when omni expects not to have enough free memory
(otherwise a terminal is asked, and elsewhere the command stops). Details:
[Koh-i-Noor page](docs/generations/kohinoor.md#running-within-the-memory-you-have).

```
omni decompress <file.satish_*> [--out PATH] [-v] [-y]
```
Restores the file or directory, using the generation the archive says it needs. Every file is checked before it is
written; a file that fails its check is not written, and the command exits with an error. Without `--out`, a directory
archive restores into a folder named after the original, and a single file under its own name, both in the current
directory. Files that already exist there are replaced.

```
omni info <file.satish_*>
```
Shows an archive's generation, sizes and how each kind of file was compressed. Needs no model.

```
omni model update [NAME] [--force]
```
Installs the latest recommended generation and makes it your default, or installs the generation you name. A legacy
generation doesn't change your default. If anything fails, what you had stays as it was. `--force` downloads and
reinstalls.

```
omni models
omni model default <name>
```
Lists installed generations; sets the one `omni compress` uses.

```
omni model register <name> <year> <model.pt> --so <arithmetic_coder.so> [--default] [--engine-format <n>]
```
Registers local model files as a generation, for offline use.

```
omni engine install [--force]
```
The same as `omni model update` for your default generation. Kept for older instructions.

```
omni version
```
Shows the program version and the archive formats it handles.

## Generations

Each generation is a version of OMNI's compression, and an archive's name says which one made it
(`.satish_kohinoor`). `omni decompress` reads that from the archive itself, so old archives keep working as long as
their generation is installed (`omni model update <name>`). The [overview](docs/README.md) lists them.

## Try it

[`examples/`](examples/) has a walkthrough against a small sample project.

## License

MIT — see [LICENSE](LICENSE).
