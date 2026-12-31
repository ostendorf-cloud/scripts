# SPDX-License-Identifier: Apache-2.0
import fnmatch
import re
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
    lighthouse: Lighthouse | None = None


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
    lighthouse = parse_lighthouse(data.pop("lighthouse")) if "lighthouse" in data else None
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
    return Settings(exclude, words, keys, holder, lighthouse)


def excluded(section: str, path: str) -> bool:
    for pattern in current.get().exclude.get(section, ()):
        if any(char in pattern for char in "*?["):
            if fnmatch.fnmatchcase(path, pattern):
                return True
        elif path == pattern or path.startswith(pattern.rstrip("/") + "/"):
            return True
    return False


@dataclass(frozen=True)
class Page:
    origin: str
    path: str
    final: str
    seo: bool
    signed_in: bool
    visible: str | None
    open: str | None


@dataclass(frozen=True)
class Lighthouse:
    profiles: dict[str, dict[str, int]]
    pages: dict[str, Page]


def safe_name(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
        raise ValueError("Invalid Lighthouse name")
    return value


def local_path(value: object) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"/[A-Za-z0-9_~./-]*", value)
        or "//" in value
        or {".", ".."}.intersection(value.split("/"))
    ):
        raise ValueError("Expected a local Lighthouse path")
    return value


def parse_page(data: object) -> Page:
    if not isinstance(data, dict) or data.keys() - Page.__annotations__.keys():
        raise ValueError("Unknown Lighthouse page setting")
    path = local_path(data.get("path"))
    for flag in ("seo", "signed_in"):
        if not isinstance(data.get(flag, False), bool):
            raise ValueError(f"{flag} must be a boolean")
    for key in ("visible", "open"):
        if key in data and not valid_text(data[key]):
            raise ValueError(f"{key} needs a CSS selector")
    if "open" in data and "visible" not in data:
        raise ValueError("open requires visible")
    return Page(
        safe_name(data.get("origin")),
        path,
        local_path(data.get("final", path)),
        data.get("seo", False),
        data.get("signed_in", False),
        data.get("visible"),
        data.get("open"),
    )


def parse_lighthouse(data: object) -> Lighthouse:
    if not isinstance(data, dict) or data.keys() != {"phone", "desktop", "pages"}:
        raise ValueError("Lighthouse requires phone, desktop and pages")
    entries = data["pages"]
    if not isinstance(entries, dict) or not entries:
        raise ValueError("Lighthouse needs at least one page")
    pages = {safe_name(name): parse_page(entry) for name, entry in entries.items()}
    if len({name.lower() for name in pages}) != len(pages):
        raise ValueError("Duplicate Lighthouse page")
    required = {"performance", "accessibility", "best-practices"}
    if any(page.seo for page in pages.values()):
        required.add("seo")
    profiles = {}
    for name in ("phone", "desktop"):
        floors = data[name]
        if (
            not isinstance(floors, dict)
            or not required <= floors.keys() <= required | {"seo"}
            or any(type(n) is not int or not 0 <= n <= 100 for n in floors.values())
        ):
            raise ValueError(f"Invalid or missing {name} Lighthouse floors")
        profiles[name] = floors
    return Lighthouse(profiles, pages)
