"""
Local model registry — tracks which model generations are installed on this
machine, and which one is the default. Filled by `omni model update` (see
remote.py) or, for local files, `omni model register`.

Changes are all or nothing: new files are prepared beside the old ones and
moved into place, so a failed or interrupted install leaves what was there.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

OMNI_HOME = Path(os.environ.get("OMNI_HOME", str(Path.home() / ".omni")))
REGISTRY_FILE = OMNI_HOME / "models.json"
MODELS_DIR = OMNI_HOME / "models"
# Which payload format each generation writes (see engines/). A separate file
# because older omni builds can't read new fields in models.json.
FORMATS_FILE = OMNI_HOME / "engine_formats.json"
DEFAULT_ENGINE_FORMAT = 1


@dataclass
class ModelEntry:
    name: str
    year: int
    model_path: str
    so_path: str | None = None
    is_default: bool = False


def _load() -> list[dict]:
    if not REGISTRY_FILE.exists():
        return []
    return json.loads(REGISTRY_FILE.read_text())["models"]


def _write_json(path: Path, data) -> None:
    OMNI_HOME.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def _save(models: list[dict]) -> None:
    _write_json(REGISTRY_FILE, {"models": models})


def list_models() -> list[ModelEntry]:
    return [ModelEntry(**m) for m in _load()]


def get(name: str) -> ModelEntry | None:
    name = name.lower()
    for m in list_models():
        if m.name == name:
            return m
    return None


def get_default() -> ModelEntry | None:
    models = list_models()
    for m in models:
        if m.is_default:
            return m
    return models[0] if models else None


def _load_formats() -> dict[str, int]:
    if not FORMATS_FILE.exists():
        return {}
    return json.loads(FORMATS_FILE.read_text())


def engine_format_of(name: str) -> int:
    """The payload format this generation writes when compressing."""
    return _load_formats().get(name.lower(), DEFAULT_ENGINE_FORMAT)


def _record_engine_format(name: str, engine_format: int) -> None:
    formats = _load_formats()
    if formats.get(name, DEFAULT_ENGINE_FORMAT) == engine_format:
        return
    if engine_format == DEFAULT_ENGINE_FORMAT:
        del formats[name]
    else:
        formats[name] = engine_format
    _write_json(FORMATS_FILE, formats)


def register(name: str, year: int, model_path: str, so_path: str | None = None,
             set_default: bool = False, copy: bool = True,
             engine_format: int = DEFAULT_ENGINE_FORMAT) -> ModelEntry:
    name = name.lower()
    if not Path(model_path).exists():
        raise FileNotFoundError(model_path)
    if so_path and not Path(so_path).exists():
        raise FileNotFoundError(so_path)

    staging = None
    if copy:
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{name}-new-", dir=MODELS_DIR))
    previous_files = None
    try:
        if staging:
            for source in filter(None, (model_path, so_path)):
                shutil.copy2(source, staging / Path(source).name)
            final = MODELS_DIR / name
            if final.exists():
                previous_files = MODELS_DIR / f".{name}-old-{staging.name[-8:]}"
                os.replace(final, previous_files)
            os.replace(staging, final)
            model_path = str(final / Path(model_path).name)
            so_path = str(final / Path(so_path).name) if so_path else None

        everyone = _load()
        was_default = any(m["name"] == name and m["is_default"] for m in everyone)
        models = [m for m in everyone if m["name"] != name]
        entry = ModelEntry(name=name, year=year, model_path=model_path,
                           so_path=so_path,
                           is_default=set_default or was_default or not models)
        models.append(asdict(entry))
        if entry.is_default:
            for m in models:
                m["is_default"] = (m["name"] == name)

        # before the model is listed, so it is never visible with the wrong format
        _record_engine_format(name, engine_format)
        _save(models)
    except BaseException:
        if previous_files:                       # put the old files back
            shutil.rmtree(MODELS_DIR / name, ignore_errors=True)
            os.replace(previous_files, MODELS_DIR / name)
        raise
    finally:
        if staging and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    if previous_files:
        shutil.rmtree(previous_files, ignore_errors=True)
    return entry


def set_default(name: str) -> None:
    name = name.lower()
    models = _load()
    if not any(m["name"] == name for m in models):
        raise KeyError(name)
    for m in models:
        m["is_default"] = (m["name"] == name)
    _save(models)
