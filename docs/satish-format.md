# SATISH format specification

SATISH is the container format OMNI writes and reads. It's documented here
even though the compression **engine** behind it is closed source — a
`.satish_*` file should always be inspectable, and its shape shouldn't be a
mystery just because the algorithm that fills in parts of it isn't public.

A file compressed by generation `andromeda` is named `<name>.satish_andromeda`.
The generation is also recorded inside the header, so `omni decompress`
never has to guess — it's not relying on the file extension, it's reading
the actual field.

## Why a container at all

SATISH is a **multi-codec container**: every file gets its own manifest
entry recording which codec compressed it. This is what lets `omni
compress` pack a whole project — source code, docs, configs, images,
whatever — into one archive without silently discarding anything, even
though only Python source has a trained neural codec today.

Files land in one of four payload **lanes** (the generic lane has two forms, below; the fourth, *unpacked*, is only
written by generations after Andromeda):

- **Python** (`.py`, `.pyi`) — all such files share ONE combined payload,
  encoded by the trained engine with full cross-file context. This is the
  proprietary part, and the only lane that needs a model installed. A
  Python file the engine can't reproduce byte for byte (for example not
  UTF-8, or containing form feeds or NUL bytes) goes to the generic lane
  instead, with `"type": "python"` and `"codec": "xz_stream"`.
- **Generic / compressible** (docs, configs, structured text, source in
  languages without a dedicated codec yet, ...) — ALL such files are
  concatenated and compressed together as ONE xz stream, not compressed
  file-by-file. Independent per-file compression can't see redundancy
  *across* files (repeated license headers, near-identical CI configs,
  shared doc boilerplate) — exactly what a whole-archive tool like
  `tar+xz` exploits, and now SATISH does too. A generation whose engine
  offers its own generic lane (Koh-i-Noor's does) codes these files with
  the engine instead of xz: same single stream, codec `engine_stream`.
- **Store** (images, archives, media — already compressed) — each such
  file gets its own independent, uncompressed payload. Deliberately kept
  OUT of the shared stream too: there's no redundancy for it to find in
  already-compressed bytes, only wasted CPU. One exception, decided by the
  encoder only: a file with an exact twin elsewhere in the archive (the same
  bytes in another file) goes to the shared stream, because a repeat costs a
  few bytes there but a full copy when stored. Decoders need nothing for this.
- **Unpacked** (PNG images, gzip, zip-based files such as `.zip`, `.whl`, `.jar`, and PDF) — these files hold data
  compressed with zlib's "deflate", which no compressor can shrink much further. Where deflate can be run again to give
  back **the same bytes**, the archive keeps the data unpacked instead, which compresses far better, plus a short recipe
  (the deflate settings and where each stream sits) that rebuilds the original file exactly. All such files of an
  archive share ONE block, itself an xz stream. Restoring runs deflate again with the zlib 1.3.1 that omni ships
  (identical output on every platform omni supports; the system's zlib is never used, it differs between computers)
  and checks the CRC-32 of every rebuilt file. The encoder decides per file and takes it only if the unpacked form is
  really smaller than the file as it is; everything else stays in the lanes above. Archives of the first engine format
  (Andromeda) never use this lane, so omni 0.2.2 can still open them. The pixels of PNG images (up to 500 MB of pixel
  bytes per archive) are not left to xz but coded by omni's own image model, which is done in integers only and gives the
  same bytes on every computer (about a third smaller than xz on the images of the projects measured); the block then has
  the second layout below.

A checksum per file catches corruption before it's silently mis-decoded,
independent of which lane produced that file.

## Byte layout

All multi-byte integers are big-endian. Byte offsets below are relative to
the start of the file.

| field | type | size | notes |
|---|---|---|---|
| magic | bytes | 4 | always `b"SATI"` |
| format_version | uint8 | 1 | `3`; `4` if the archive has an `engine_stream` entry; `5` if it has an `unpacked` entry (see Versioning). Older omni versions refuse `4` and `5` instead of misreading them |
| generation_len | uint8 | 1 | length of the generation name in bytes |
| generation | utf-8 bytes | `generation_len` | lowercased model generation name, e.g. `"andromeda"` |
| generation_year | uint16 | 2 | e.g. `2026` |
| engine_format_version | uint8 | 1 | versions the Python payload's internal shape, independent of `generation` |
| manifest_len | uint32 | 4 | length of the compressed manifest that follows |
| manifest | zlib bytes | `manifest_len` | zlib-compressed JSON, see below (the manifest itself is always zlib — this is unrelated to which codec compressed each file) |
| omni_python_payload_len | uint32 | 4 | length of the combined Python payload (0 if no Python files) |
| omni_python_payload | bytes | `omni_python_payload_len` | opaque — produced and consumed only by the engine |
| generic_stream_payload_len | uint32 | 4 | length of the combined xz payload (0 if no generic files) |
| generic_stream_payload | bytes | `generic_stream_payload_len` | one xz frame covering every `xz_stream` file's bytes, concatenated; or, for `engine_stream` files, one opaque payload that only the engine reads (it holds the same concatenated bytes) |
| n_store | uint32 | 4 | number of stored (uncompressed) file payloads that follow |
| (repeated `n_store` times) payload_len | uint32 | 4 | length of this payload |
| (repeated `n_store` times) payload | bytes | `payload_len` | this file's own raw bytes |
| unpacked_payload_len | uint32 | 4 | **format v5 only**: length of the unpack block |
| unpacked_payload | bytes | `unpacked_payload_len` | **format v5 only**: the unpack block, below |

The `n_store` payloads appear in the **same order** their manifest entries
do, skipping any entry whose codec isn't `store`.

### The unpack block (format v5)

Two layouts exist; a reader takes both. A block without PNG pixels coded by the image model is a **UNP1** block, written
exactly as before the image model existed; a block with at least one such image is a **UNP2** block.

**UNP1:** `b"UNP1"`, a uint8 `n` and `n` ASCII bytes naming the zlib the block was made with (for example `omni 1.3.1`),
then one xz stream. Its content, with varints (7 bits per byte, low bits first) where numbers are written: the number of files; per
file its name, original size, CRC-32, and the lengths of its recipe, skeleton and unpacked data; then all recipes, all
skeletons and all unpacked data, each in file order. The files are those of the manifest entries with codec `unpacked`,
in manifest order. A *skeleton* is the file with its deflate streams cut out (headers, chunk names, checksums, stored
members); a *recipe* says, per stream, the deflate settings (level, memory level, strategy, window bits), the length of
the unpacked data, and where in the skeleton the rebuilt stream goes. The reference implementation is `src/omni/unpack.py`.

**UNP2:** `b"UNP2"`, a uint8 `n` and `n` ASCII bytes naming the zlib and the image coder, `"<zlib version>; img <version>"`
(for example `omni 1.3.1; img 1`), a uint64 (big endian) `L`, the xz stream (`L` bytes), then the coded pixels of the
images, one stream after the other, in file order. The content of the xz stream is as in UNP1 with one change: after the five
numbers of a file (original size, CRC-32, and the lengths of recipe, skeleton and unpacked data) comes one more varint,
`kind`. `0` is an ordinary file, as in UNP1. For a PNG image whose pixels are coded by the image model `kind` is `1`, `2` or
`3`, and three more varints follow: the bytes per row of pixels, the bytes per pixel (at least 1, at most 8; a pixel is
rounded up to whole bytes) and the length of its coded pixels. The "unpacked data" of such a file in the xz stream is then
only the filter byte of every PNG row (one byte per row); the pixels are in the coded stream:

| kind | what the coded stream is |
|---|---|
| 1 | the pixel bytes of the image, as they are, coded by the model |
| 2 | each pixel byte minus the LOCO-I (median edge) prediction from its neighbours, coded by the model |
| 3 | stored: the pixel bytes themselves (the model made them no smaller) |

The model, its integer arithmetic and its tables are fixed by the image coder version (`img 1`): a reader whose image
coder has another version, or none, restores every file except the modelled images and says so; it never writes a wrong
file (the CRC-32 of every rebuilt file is checked). On restore the pixels are decoded, filtered again with the recorded
filter bytes and the deflate streams of the recipe are run again with the pinned zlib.
### Manifest JSON shape

```json
{
  "root": "my_project",
  "files": [
    {
      "path": "app.py",
      "type": "python",
      "codec": "omni_python",
      "codec_version": 1,
      "original_size": 2048,
      "checksum": "a1b2c3d4"
    },
    {
      "path": "README.md",
      "type": "markdown",
      "codec": "xz_stream",
      "codec_version": 1,
      "original_size": 512,
      "checksum": "9f8e7d6c",
      "offset": 0
    },
    {
      "path": "logo.png",
      "type": "png",
      "codec": "store",
      "codec_version": 1,
      "original_size": 20480,
      "checksum": "1122aabb"
    }
  ]
}
```

`checksum` is the lowercase-hex CRC32 of the file's **original**
(decompressed) bytes — checked after decoding, regardless of codec.
`offset` only appears on `xz_stream` and `engine_stream` entries: it's this file's start
position within the *decompressed* generic stream (read `original_size`
bytes from there to recover it). An `unpacked` entry has no offset: it is matched to the
unpack block by its place in the manifest (and its name, which must agree).

## Codecs

| codec | meaning | needs a model? |
|---|---|---|
| `omni_python` | trained neural engine, cross-file context | yes |
| `xz_stream` | shared xz/LZMA compression across all such files in the archive | no |
| `engine_stream` | the same files compressed as one stream by the generation's engine (`codec_version` is the engine format). An archive never mixes it with `xz_stream`; the entries follow each other with no gaps in `offset` order | the engine and the generation's coder, not the neural model |
| `unpacked` | the file's zlib data is stored unpacked in the archive's unpack block (`codec_version` is the block layout: `1` = UNP1 only, `2` = UNP1 or UNP2) and rebuilt exactly on restore; written only by generations after Andromeda | no |
| `store` | no compression — already-compressed formats (images, archives, media) | no |

`codec` + `type` together say why a codec was chosen: `yaml` + `store`
would mean YAML is being treated as an already-compressed format (it
isn't, today), whereas `png` + `store` means PNG is *correctly* being left
alone. Today only Python maps to `omni_python`; everything else maps to
`xz_stream` unless it's a known already-compressed format. This mapping
is expected to grow — a future generation could add a dedicated codec for
YAML, JSON, Markdown, other languages, etc., without changing this
container format at all.

**Old archives never get silently reinterpreted.** An archive written
today with `config.yaml` compressed via `xz_stream` stays exactly that
archive. There is no plan for a newer OMNI generation to change what an
existing archive means — recompressing with a newer generation (once that
exists) would produce a new archive, not mutate the old one.

## Versioning and forward compatibility

The container version is `3`, except that an archive containing an `engine_stream` entry is written as `4`, and one
containing an `unpacked` entry as `5` (it may hold `engine_stream` entries too), so a program that only knows `3` says
"unsupported SATISH format version 5 — update omni" instead of misreading it. Archives without such entries
(everything the Andromeda generation writes) stay `3`.

Two independent version numbers exist on purpose:

- **`generation`** — which trained model is needed for `omni_python`
  entries. New generations (Andromeda 2026, Kohinoor 2027, ...) are
  expected regularly; an old generation's model must stay installable
  indefinitely so old archives keep decoding.
- **`engine_format_version`** — how the omni_python payload bytes are
  structured internally (independent of which model produced them). This
  changes far less often, and only when that wrapping/encoding scheme
  itself changes. Several generations can share one value. Defined values:

  | value | introduced with |
  |---|---|
  | `1` | Andromeda |
  | `2` | Koh-i-Noor |

  Each value is implemented by an *engine*. Value `1` is built into the CLI;
  later ones come with the engine package, which announces them through the
  `omni.engines` Python entry-point group, so a new value doesn't require a
  new CLI. If no engine for an archive's value is installed, `omni
  decompress` says so before writing any file. (omni 0.2.2 and older only
  know value `1` and ask you to update.)

`omni decompress` reads `generation` first and resolves the matching model
from the local registry (`omni models`) — but only if the archive actually
has any `omni_python` entries; an archive with no Python files needs no
model at all. `omni compress` uses your default generation unless
`--model <name>` is passed explicitly.

## Reading safely

A reader refuses an archive that is truncated, has trailing data or an
inconsistent manifest, and never writes outside the current folder (or the
`--out` folder). A file is written only if it matches its checksum.

## What lives outside this spec

The `omni_python` payload's internal byte layout (LZ copy encoding,
arithmetic coding, vocabulary/tokenization details) is intentionally
undocumented here — that's the proprietary part. This document only covers
the public container around it, and the generic codecs, which are public
in full (see `codecs.py`).
