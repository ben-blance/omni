# Andromeda

[All generations](../README.md)

| | |
|---|---|
| Status | **Legacy**: you can use it, but [Koh-i-Noor](kohinoor.md) is recommended |
| Archive name ends in | `.satish_andromeda` |
| Runs on | Linux x86-64 with Python 3.10 |

> [!WARNING]
> An Andromeda archive may not open on a computer with a different processor.

**On this page:** [Use it](#use-it) · [The processor limitation](#the-processor-limitation) ·
[Speed and memory](#speed-and-memory) · [If a restore fails](#if-a-restore-fails) · [Problem in omni 0.2.2](#problem-in-omni-022-lost-files) ·
[Rare coding fault](#rare-fault-in-the-final-coding-step) · [Move to Koh-i-Noor](#move-to-koh-i-noor) ·
[Very old archives](#very-old-archives)

## Use it

```
omni model update andromeda                          # install it (your default doesn't change)
omni compress my_project/ --model andromeda          # shows the warning, no questions asked
omni decompress my_project.satish_andromeda --out restored/
```

To make it your default: `omni model default andromeda`.

If you upgraded from omni 0.2.2, Andromeda stays your default until you run `omni model update`.

When you use it:

- restore and check each archive on the computer where you will need to open it;
- keep your original files;
- don't rely on an Andromeda archive to move code to another computer.

## The processor limitation

Andromeda relies on calculations whose results can differ very slightly between processors, and any difference breaks
decompression. Archives made on an Intel computer could not be restored on an AMD server. Forcing both to use the same
processor instructions did not fix it.

This applies to every Andromeda archive, whether made by omni 0.2.2 or a later release. Open it on the computer that
created it, with the same software installed. [Koh-i-Noor](kohinoor.md) does not rely on those calculations.

## Speed and memory

The ways of running that fit the free memory (side by side, one after the other, low-memory) belong to
[Koh-i-Noor](kohinoor.md#running-within-the-memory-you-have). Andromeda gives omni no memory estimate, so omni always
runs its steps one after the other (`omni compress -v` says so). Andromeda does not use Koh-i-Noor's unpacking either:
files that are already compressed (PNG, zip, gzip, PDF) are stored as they are, as in omni 0.2.2.

omni 0.2.3 does not change how Andromeda codes. An Andromeda archive made by 0.2.3 is the same, byte for byte, as the one
0.2.2 makes, and each version opens the other's (checked on one small project).

## If a restore fails

OMNI writes only the files that pass their check. It lists the others and exits with an error, so a failed restore
doesn't overwrite your files with damaged ones.

1. If the archive came from another computer, restore it there.
2. If it was made by omni 0.2.2, see the problem below.
3. Otherwise the archive may be damaged: use another copy.

## Problem in omni 0.2.2: lost files

omni 0.2.2 reported success when compressing, but could not restore a Python file that:

- was not UTF-8 (for example Latin-1 or UTF-16);
- contained a form feed, a vertical tab, or one of the characters U+001C, U+001D, U+001E, U+0085, U+2028 or U+2029;
- contained a null byte in its code (null bytes inside strings or comments restored correctly in our tests).

Restoring failed, usually with a `checksum mismatch` error, **and omni 0.2.2 wrote the damaged file anyway**, replacing
any file with the same name. Of 29,449 Python files we checked, 34 were affected, mostly because of form feeds.

**Fixed:** such files are now stored with a standard lossless compressor.

**Not recoverable:** an archive made by 0.2.2 does not contain the lost content. Updating OMNI does not bring it back.

### Find affected files

Save this as `find_affected_files.py` and run `python3 find_affected_files.py my_project`:

```python
import pathlib, sys

bad = "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
for f in pathlib.Path(sys.argv[1]).rglob("*"):
    if f.is_file() and f.suffix.lower() in (".py", ".pyi"):
        try:
            text = f.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            print("affected, not UTF-8:       ", f)
            continue
        if any(c in text for c in bad):
            print("affected, rare character:  ", f)
        elif "\x00" in text:
            print("may be affected, null byte:", f)
```

No output means the folder contains none of the file types listed above.

## Rare fault in the final coding step

omni 0.2.2 could, very rarely, run out of memory while compressing, or write data that doesn't restore, because of a
fault in the last step that turns predictions into bytes. With Andromeda it takes one particular rare word at an unlucky
moment; we haven't seen it happen with Andromeda.

**Fixed:** `omni model update andromeda` installs the corrected component. Archives that restored before restore the
same way.

## Move to Koh-i-Noor

Recommended, not required. Keep your original files and the old archive until the last step has succeeded.

1. **Work on the computer that created the archive.** If you can, do this before upgrading anything on it.
2. **Restore into a new, empty location:**

   ```
   omni decompress my_project.satish_andromeda --out restored
   ```

3. **Check the result.** An error names files that could not be restored. If you still have the originals, compare:
   `diff -r my_project restored`. Replace any failed file from your originals, version control or a backup.
4. **Compress again** with Koh-i-Noor, once every file is correct:

   ```
   omni model update                 # if you haven't yet
   omni compress restored --model kohinoor --out my_project.satish_kohinoor
   ```

5. **Check the new archive** by restoring it to another new location and comparing it with `restored`.

## Very old archives

Releases before 0.2.2 used earlier versions of the archive container. Neither 0.2.2 nor later releases read them: OMNI
reports an `unsupported SATISH format version`. Open such an archive with the release that created it.
