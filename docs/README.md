# OMNI documentation

## Generations

A *generation* is a version of OMNI's compression for Python code. Each has its own page.

| Generation | Status | Archive name ends in | Read |
|---|---|---|---|
| **Koh-i-Noor** | Default, recommended | `.satish_kohinoor` | [Koh-i-Noor](generations/kohinoor.md) |
| **Andromeda** | Legacy: usable, with limitations | `.satish_andromeda` | [Andromeda](generations/andromeda.md) |

## How generations work

- `omni compress` uses your **default** generation. Add `--model <name>` to pick another.
- Every archive records which generation made it, and `omni decompress` picks that one by itself. The generation has to
  be installed.
- `omni model update` installs the newest recommended generation. `omni model update <name>` installs a particular one.
- `omni models` lists what you have installed.
- A legacy generation prints a warning when you use it.

## Reference

- [Archive format (SATISH)](satish-format.md)
