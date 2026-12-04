"""Minimal environment loading: real environment variables first, then an optional backend/.env file.

Kept dependency-free on purpose. The .env format is KEY=VALUE per line; '#' starts a comment line.
"""

from __future__ import annotations

import os
from pathlib import Path

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def load_dotenv(path: Path) -> None:
    """Set variables from `path` that are not already set in the environment."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        if f"{key}_FILE" in os.environ:  # the secret comes from a file; the .env value must not compete with it
            continue
        os.environ.setdefault(key, value)


def env_str(name: str, default: str | None = None) -> str:
    """The variable's value, or the contents of the file named by NAME_FILE (Docker/Compose secrets)."""
    file = os.environ.get(f"{name}_FILE")
    if file:
        if name in os.environ:
            raise RuntimeError(f"Set either {name} or {name}_FILE, not both")
        try:
            value = Path(file).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise RuntimeError(f"{name}_FILE: cannot read {file}: {e.strerror}") from None
        if not value:
            raise RuntimeError(f"{name}_FILE: {file} is empty")
        return value
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"Missing required setting: environment variable {name}")
    return value


def env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    v = value.strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise RuntimeError(f"Environment variable {name} must be true or false, got {value!r}")


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else int(value)


def env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else float(value)


def env_list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]
