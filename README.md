<div align="center">

# OMNI

<img width="500" height="500" alt="1shot__6_-removebg-preview" src="https://github.com/user-attachments/assets/7e11c236-aa11-4371-9e34-e327a8c39b71" />

</div>

OMNI is a neural compressor for Python source code: a trained sequence model predicts the code. On Python code it makes
smaller archives than `zip`, `tar+xz` and [Kanzi](https://github.com/flanglet/kanzi-go) (a strong general-purpose
compressor), and is far slower. On whole projects, with every file packed, it is smaller than `zip` and `tar+xz` and
within about 0.7% to 4.3% of Kanzi ([benchmark](#benchmark)).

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

Neural compression is slow, a few kilobytes of Python per second. Time for all nine projects on a laptop, one after
another:

| | Koh-i-Noor | Andromeda | Kanzi | tar+xz | zip |
|---|---|---|---|---|---|
| Compress | 72 min | 47 min | 13 s | 8 s | 1 s |
| Restore | 44 min | 46 min | 13 s | under 1 s | under 1 s |

The largest project took Koh-i-Noor 25 minutes to compress and 15 to restore, using about 0.8 GB of memory (Andromeda
needed 1.3 GB). Memory grows with the size of the input: the largest of the other eight projects, 8 MB of Python,
needed about 1.1 GB.

**Whole projects.** `omni compress` packs every file of a project, not only the Python files. Here are seven whole
projects (docs, configuration, images and everything else included), smallest first; again the saving over the original,
so **higher is better**. Koh-i-Noor codes the Python files with its neural engine and the other files with its own
general-purpose model.

| project | all files | Koh-i-Noor | Andromeda | Kanzi | tar+xz | zip |
|---|---|---|---|---|---|---|
| flask | 1.81 MB | 67.1% | 64.5% | 67.8% | 64.4% | 55.1% |
| attrs | 2.03 MB | 58.4% | 56.7% | 58.9% | 56.6% | 51.0% |
| urllib3 | 2.21 MB | 83.3% | 80.7% | 83.8% | 80.5% | 72.8% |
| trio | 2.43 MB | 84.8% | 80.8% | 85.3% | 80.8% | 70.1% |
| httpx | 3.32 MB | 33.6% | 33.1% | 34.5% | 33.0% | 29.9% |
| poetry | 8.85 MB | 50.3% | 48.9% | 50.7% | 49.1% | 38.2% |
| sphinx | 23.57 MB | 81.7% | 80.9% | 82.5% | 81.0% | 59.8% |
| **all seven** | 44.22 MB | 70.4% | 69.1% | 71.0% | 69.2% | 53.8% |

- Smaller than `tar+xz` on every project, by 0.9% to 20.9% (4.0% in total), and smaller than Andromeda on
  every project, by 0.8% to 21.0% (4.2% in total). Smaller than `zip` by 5.3% to 54.6% (35.9% in total).
- **Larger than Kanzi on every one of these projects, by 0.7% to 4.3% (2.2% in total).** On whole projects Kanzi's
  single stream shares more between code and documentation than Koh-i-Noor's separate ones can.
- Where a project is mostly images (httpx) nobody can do much: images are already compressed.
- Every file of every archive was restored and compared byte for byte; no file was lost or changed. Andromeda here is the
  Andromeda engine with the same command.
- Time for the seven projects, one after another: Koh-i-Noor 51 min to compress and 31 to restore, Andromeda
  38 and 40, Kanzi about 38 s each way. The largest, sphinx (23.6 MB, 2,059 files), took Koh-i-Noor
  19 min to compress and 11 to restore, with about 0.76 GB of memory.

How this was measured:

- Kanzi 2.6.0 at its highest level (`-l 9`) and `xz` at its strongest setting (`-9e`) each compressed one tar of the
  files. `zip` (level 9) compresses each file separately.
- Every result from every tool was restored and checked byte for byte. Times are single runs.
- The models were not trained on any of these projects.
- The first table counts only the Python files. The whole-project table packs every file except the folders `omni compress`
  skips by design (`.git`, caches, build folders); every tool got the same files. Projects with more than 8 MB of other
  files use `xz` for them, as described on the [Koh-i-Noor page](docs/generations/kohinoor.md#what-gets-compressed-how).

## Commands

```
omni compress <path> [--model NAME] [--out FILE]
```
Compresses a file or a whole directory into one archive. Every file is kept, not just `.py` (skipping `.git`,
`__pycache__`, `venv`, `node_modules`, etc.). Python source goes to the neural engine; everything else uses a standard
compressor, or is stored as it is. Uses your default generation unless `--model` is given. Writes
`<name>.satish_<generation>` unless `--out` is given.

```
omni decompress <file.satish_*> [--out PATH]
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
