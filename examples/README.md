# Walkthrough

`sample_project/` is a tiny Python project used to try the CLI end to end. Install a generation first
(`omni model update`, see the main [README](../README.md#install)).

```
omni compress examples/sample_project
# [omni] compressing 3 file(s) with model 'kohinoor' (2027) …
# [omni] wrote sample_project.satish_kohinoor

omni info sample_project.satish_kohinoor
# Model generation      : kohinoor (2027)
# Root                  : sample_project
# Files                 : 3

omni decompress sample_project.satish_kohinoor --out restored
diff -r examples/sample_project restored   # identical
```

Without `--out`, it restores into a folder named after the original (`sample_project/`) in the current folder.

A single file works the same way, without a folder around it:

```
omni compress examples/sample_project/main.py
# -> main.satish_kohinoor

omni decompress main.satish_kohinoor --out main_restored.py
```
