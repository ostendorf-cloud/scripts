# SPDX-License-Identifier: Apache-2.0
import fnmatch
import tomllib
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath


@dataclass(frozen=True)
class Settings:
    exclude: dict[str, tuple[str, ...]] = field(default_factory=dict)
    words: tuple[str, ...] = ()
    formal_keys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    copyright_line: str = ""


DEFAULT = Settings()
current = ContextVar("current", default=DEFAULT)


def valid_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def strings(value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(valid_text(item) for item in value):
        raise ValueError(f"{key} needs a list of nonempty strings")
    return tuple(value)


def validate(path: str) -> None:
    if (
        not valid_text(path)
        or PureWindowsPath(path).drive
        or "\\" in path
        or any(part in {"", ".", ".."} for part in path.removesuffix("/").split("/"))
        or not path.strip("*/?")
    ):
        raise ValueError("use a root-relative path without . or .. in checks.toml")


def read(root: Path) -> Settings:
    path = root / "checks.toml"
    if path.is_symlink():
        raise ValueError("checks.toml must be a regular file")
    if not path.exists():
        return Settings()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    sections = {"license": "copyright", "spelling": "words", "wording": "formal_keys"}
    exclude = {}
    for name, section in data.items():
        if (
            name not in sections
            or not isinstance(section, dict)
            or section.keys() - {"exclude", sections[name]}
        ):
            raise ValueError(f"unknown section or key in checks.toml [{name}]")
        exclude[name] = strings(section.get("exclude", []), f"{name}.exclude")
        for entry in exclude[name]:
            validate(entry)
    holder = data.get("license", {}).get("copyright", "")
    if "copyright" in data.get("license", {}) and not valid_text(holder):
        raise ValueError("license.copyright needs one nonempty line")
    words = strings(data.get("spelling", {}).get("words", []), "spelling.words")
    formal = data.get("wording", {}).get("formal_keys", {})
    if not isinstance(formal, dict):
        raise ValueError("wording.formal_keys needs a table")
    keys = {}
    for file, values in formal.items():
        validate(file)
        if (
            not file.endswith(".json")
            or any(c in file for c in "*?[")
            or not {"lang", "i18n", "locales"}.intersection(file.split("/")[:-1])
        ):
            raise ValueError("use an exact JSON path for wording.formal_keys")
        keys[file] = strings(values, "wording.formal_keys")
    return Settings(exclude, words, keys, holder)


def excluded(section: str, path: str) -> bool:
    for pattern in current.get().exclude.get(section, ()):
        if any(char in pattern for char in "*?["):
            if fnmatch.fnmatchcase(path, pattern):
                return True
        elif path == pattern or path.startswith(pattern.rstrip("/") + "/"):
            return True
    return False
