"""
Installs model generations from GitHub Releases of the omni repository — the
same public repo distributes the CLI and, as release assets, the models and
engine packages, so there's no separate registry server.

A release omni can install is tagged "<generation>-<year>" and carries an
asset called generation.json:

    {
      "schema": 1,
      "generation": "...", "year": 2027,
      "engine_format": 2,     the payload format it writes (see engines/)
      "engine_api": 1,        the engine contract its engine was built for
      "legacy": false,        legacy generations are installed only by name
      "model":  {"asset": ..., "name": ..., "sha256": ...},
      "coder":  [{"asset", "name", "sha256", "platform"}],
      "engine": [{"asset", "name", "sha256", "platform", "python"}]
    }

"asset" is the file's name on the release, "name" the name it is installed
under. Every download is checked against its checksum, and nothing is
activated until all of it has been checked and the engine has been shown to
work with the model.

(omni 0.2.2 and older read only GitHub's "latest" release and pick up assets
named *.pt, *.so and *.whl. Newer releases name their files differently, and
aren't marked latest, so those versions are left as they are.)

Only the standard library is used, so the CLI itself stays dependency-free —
this is the one place it talks to the network.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import engines, registry

DEFAULT_REPO = "ben-blance/omni"
METADATA_ASSET = "generation.json"
SCHEMA = 1
_TAG_RE = re.compile(r"^([a-z0-9]+)-(\d{4})$")
_TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
# Run in a fresh Python after installing: load the engine and the model, and
# compress and restore a small file.
_ENGINE_CHECK = """
import json, sys
from omni import engines
engine_format, model_path, coder_path = int(sys.argv[1]), sys.argv[2], sys.argv[3] or None
e = engines.get(engine_format, sys.argv[4])
model = e.load_model(model_path)
sample = [b"def add(a, b):\\n    return a + b\\n"]
assert e.decompress(e.compress(sample, model, coder_path, {}), model, coder_path) == sample
print("OMNI-CHECK " + json.dumps({"warning": getattr(e, "WARNING", None)}))
"""


class UpdateError(RuntimeError):
    pass


@dataclass
class Result:
    entry: registry.ModelEntry
    changed: bool                 # something was downloaded or installed
    previous_default: str | None
    default: str | None


def _repo() -> str:
    return os.environ.get("OMNI_MODEL_REPO", DEFAULT_REPO)


def _api_get(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        raise UpdateError(f"GitHub API returned {e.code} for {url}") from e
    except (OSError, ValueError) as e:
        raise UpdateError(f"failed to reach GitHub ({url}): {e}") from e


def _download(url: str, dest: Path) -> None:
    try:
        with urllib.request.urlopen(url, timeout=180) as resp, open(dest, "wb") as f:
            shutil.copyfileobj(resp, f)
    except OSError as e:
        raise UpdateError(f"download failed ({url}): {e}") from e


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def platform_tag() -> str:
    return sysconfig.get_platform().replace("-", "_").replace(".", "_")


def python_tag() -> str:
    return f"cp{sys.version_info.major}{sys.version_info.minor}"


# ---------------------------------------------------------------- releases

def _installable_releases() -> list[dict]:
    """Published releases that describe themselves, newest first."""
    releases = _api_get(f"https://api.github.com/repos/{_repo()}/releases?per_page=100")
    found = []
    for release in releases:
        match = _TAG_RE.match(release.get("tag_name", ""))
        assets = {a["name"]: a["browser_download_url"] for a in release.get("assets", [])}
        if match and not release.get("draft") and METADATA_ASSET in assets:
            found.append({"generation": match.group(1), "year": int(match.group(2)),
                          "published": release.get("published_at") or "", "assets": assets})
    return sorted(found, key=lambda r: (r["year"], r["published"]), reverse=True)


def _check_file_entry(entry) -> None:
    name = entry["name"]
    if (not all(isinstance(entry[k], str) for k in ("asset", "name", "sha256"))
            or name in ("", ".", "..") or "/" in name or "\\" in name):
        raise ValueError(f"invalid file entry {name!r}")


def _metadata(release: dict, folder: Path) -> dict:
    tag = f"{release['generation']}-{release['year']}"
    path = folder / f"{tag}.json"
    _download(release["assets"][METADATA_ASSET], path)
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta["schema"] != SCHEMA:
            raise UpdateError(f"release '{tag}' needs a newer omni. Upgrade it "
                              f"(`pip install -U omni-compress`), then run this again.")
        if (meta["generation"], meta["year"]) != (release["generation"], release["year"]):
            raise ValueError("it describes another release")
        if not (isinstance(meta["engine_format"], int) and 1 <= meta["engine_format"] <= 255
                and isinstance(meta["engine_api"], int) and isinstance(meta["legacy"], bool)):
            raise ValueError("invalid engine fields")
        for entry in (meta["model"], *meta["coder"], *meta["engine"]):
            _check_file_entry(entry)
    except UpdateError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise UpdateError(f"release '{tag}' has an invalid {METADATA_ASSET}: {e}") from e
    return meta


def _choose(name: str | None, folder: Path) -> tuple[dict, dict]:
    """The release to install: the newest of the named generation, or the newest
    generation that isn't legacy. Never an older one because the newest can't be
    used here."""
    releases = _installable_releases()
    if name:
        wanted = [r for r in releases if r["generation"] == name.lower()]
        if not wanted:
            available = ", ".join(sorted({r["generation"] for r in releases})) or "none"
            raise UpdateError(f"there is no installable generation '{name}'. "
                              f"Available: {available}")
        return wanted[0], _metadata(wanted[0], folder)
    for release in releases:
        meta = _metadata(release, folder)
        if not meta["legacy"]:
            return release, meta
    raise UpdateError(f"no installable generation found in {_repo()}")


def _pick(entries: list[dict], generation: str, what: str, python: bool = False) -> dict:
    for entry in entries:
        if (entry.get("platform") == platform_tag()
                and (not python or entry.get("python") == python_tag())):
            return entry
    supported = ", ".join(sorted({" ".join(filter(None, (e.get("platform"), e.get("python"))))
                                  for e in entries})) or "none"
    raise UpdateError(f"'{generation}' has no {what} for this system "
                      f"({platform_tag()}, {python_tag()}). Supported: {supported}")


def _fetch(release: dict, entry: dict, folder: Path) -> Path:
    url = release["assets"].get(entry["asset"])
    if url is None:
        raise UpdateError(f"the release is missing the file '{entry['asset']}'")
    dest = folder / entry["name"]
    print(f"[omni] downloading {entry['name']} …")
    _download(url, dest)
    if _sha256(dest) != entry["sha256"].lower():
        raise UpdateError(f"'{entry['name']}' is damaged or doesn't match the "
                          f"release (checksum mismatch)")
    return dest


# ---------------------------------------------------------------- installing

def _pip(*args: str) -> None:
    # Deliberately NOT capturing output — pip's own progress streams straight to
    # the terminal so a long install doesn't look stuck.
    if subprocess.run([sys.executable, "-m", "pip", *args]).returncode != 0:
        raise UpdateError("pip failed — see its output above for the reason")


def _torch_importable() -> bool:
    try:
        importlib.import_module("torch")
        return True
    except ImportError:
        return False


def _install_engine_package(wheel: Path, force: bool) -> None:
    # torch's default PyPI build pulls the full CUDA toolkit (several GB) even
    # on a machine with no GPU. This project only runs on the CPU, so install
    # torch from the CPU-only index FIRST; once satisfied, installing the
    # engine package won't touch it again.
    if not _torch_importable():
        print("[omni] installing torch (CPU build, ~200 MB) …")
        _pip("install", "--index-url", _TORCH_INDEX, "torch>=2.0")
    print(f"[omni] installing {wheel.name} …")
    _pip("install", *(["--force-reinstall", "--no-deps"] if force else []), str(wheel))


def _remove_engine_package(wheel: Path) -> None:
    """Take out a package this run installed, after a later step failed."""
    name = wheel.name.split("-")[0]
    try:
        _pip("uninstall", "-y", name)
    except UpdateError:
        print(f"[omni] couldn't remove {name}; `pip uninstall {name}` does it", file=sys.stderr)


def _check_engine(engine_format: int, generation: str, model_path: str,
                  coder_path: str | None) -> dict:
    """Prove that the installed engine works with these files."""
    with tempfile.TemporaryDirectory(prefix="omni-check-") as empty:
        # run from an empty folder: a stray model.py in the user's folder must
        # not be picked up in place of the engine
        run = subprocess.run(
            [sys.executable, "-c", _ENGINE_CHECK, str(engine_format),
             str(Path(model_path).resolve()),
             str(Path(coder_path).resolve()) if coder_path else "", generation],
            cwd=empty, capture_output=True, text=True)
    lines = [l for l in run.stdout.splitlines() if l.startswith("OMNI-CHECK ")]
    if run.returncode != 0 or not lines:
        reason = ((run.stderr or run.stdout).strip().splitlines() or ["no output"])[-1]
        raise UpdateError(f"the engine doesn't work with this model: {reason}")
    return json.loads(lines[-1].split(" ", 1)[1])


def _same_files(installed: registry.ModelEntry, meta: dict, coder: dict) -> bool:
    try:
        return (installed.year == meta["year"]
                and registry.engine_format_of(installed.name) == meta["engine_format"]
                and _sha256(Path(installed.model_path)) == meta["model"]["sha256"].lower()
                and installed.so_path is not None
                and _sha256(Path(installed.so_path)) == coder["sha256"].lower())
    except OSError:
        return False


def update(name: str | None = None, force: bool = False) -> Result:
    """Install a generation (by default the newest recommended one) with
    everything it needs, or find it already in place. All or nothing: if any
    step fails, the installed generations and the default stay as they were.

    The generation becomes the default unless it is a legacy one."""
    previous = registry.get_default()
    previous_name = previous.name if previous else None
    with tempfile.TemporaryDirectory(prefix="omni-update-") as tmp:
        tmp_path = Path(tmp)
        release, meta = _choose(name, tmp_path)
        generation, engine_format = meta["generation"], meta["engine_format"]
        print(f"[omni] generation '{generation}' ({meta['year']})")
        if meta["engine_api"] != engines.ENGINE_API:
            raise UpdateError(f"'{generation}' needs a newer omni. Upgrade it "
                              f"(`pip install -U omni-compress`), then run this again.")
        coder_entry = _pick(meta["coder"], generation, "coder library")
        installed = registry.get(generation)
        have_files = (installed is not None and not force
                      and _same_files(installed, meta, coder_entry))
        had_engine = engines.is_installed(engine_format)
        need_engine = force or not had_engine
        engine_entry = (_pick(meta["engine"], generation, "engine", python=True)
                        if need_engine else None)

        if have_files and not need_engine:
            legacy = meta["legacy"]
            changed = False
        else:
            # download and check everything before changing anything
            if have_files:
                model_path, coder_path = installed.model_path, installed.so_path
            else:
                downloads = tmp_path / "files"
                downloads.mkdir()
                model_path = str(_fetch(release, meta["model"], downloads))
                coder_path = str(_fetch(release, coder_entry, downloads))
            wheel = None
            if need_engine:
                (tmp_path / "engine").mkdir()
                wheel = _fetch(release, engine_entry, tmp_path / "engine")
                _install_engine_package(wheel, force)
            try:
                info = _check_engine(engine_format, generation, model_path, coder_path)
                legacy = meta["legacy"] or bool(info.get("warning"))
                if not have_files:
                    try:                        # one step: model, format and default
                        registry.register(generation, meta["year"], model_path, coder_path,
                                          set_default=not legacy, engine_format=engine_format)
                    except OSError as e:
                        raise UpdateError(f"couldn't save the model: {e}") from e
            except BaseException:
                if wheel is not None and not had_engine:
                    _remove_engine_package(wheel)
                raise
            changed = True

    default = registry.get_default()
    if not legacy and default.name != generation:
        try:
            registry.set_default(generation)
        except OSError as e:
            raise UpdateError(f"couldn't change the default: {e}") from e
        default = registry.get_default()
    return Result(entry=registry.get(generation), changed=changed,
                  previous_default=previous_name, default=default.name if default else None)
