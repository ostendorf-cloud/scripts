# SPDX-License-Identifier: Apache-2.0
"""Tests of the presence check, the fixing mode and the identifier check."""

import contextlib
import io
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from test_license_files import make_repository

from oc_checks import (
    check_license_headers,
    check_license_spdx,
)

APACHE = "                                 Apache License\n   Version 2.0, January 2004\n"
HEADED = "# SPDX-License-Identifier: Apache-2.0\nx = 1\n"


def run(main: Callable[[list[str], Path], int], *argv: str, root: Path) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv), root)
    return code, out.getvalue(), err.getvalue()


class Headers(unittest.TestCase):
    def test_every_file_has_the_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": APACHE, "a.py": HEADED})
            code, out, _ = run(check_license_headers.main, root=root)
            assert code == 0
            assert "1 file(s) carry" in out

    def test_a_file_without_the_line_fails_and_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": APACHE, "a.py": HEADED, "b/c.go": "package c\n"})
            code, _, err = run(check_license_headers.main, root=root)
            assert code == 1
            assert "b/c.go:1: no SPDX-License-Identifier" in err
            assert "oc-checks license-headers --fix" in err
            assert "a.py" not in err

    def test_the_check_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": APACHE, "c.go": "package c\n"})
            run(check_license_headers.main, root=root)
            assert (root / "c.go").read_text(encoding="utf-8") == "package c\n"

    def test_fix_adds_the_lines_and_the_check_then_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(
                root,
                {
                    "LICENSE": APACHE,
                    "c.go": "package c\n",
                    "run.py": "#!/usr/bin/env python3\nprint()\n",
                    "App.vue": '<script setup lang="ts"></script>\n',
                    "Containerfile": "# syntax=docker/dockerfile:1\nFROM scratch\n",
                    "done.py": HEADED,
                },
            )
            code, out, _ = run(check_license_headers.main, "--fix", root=root)
            assert code == 0
            assert "4 of 5 file(s) got" in out
            assert (root / "c.go").read_text(
                encoding="utf-8"
            ) == "// SPDX-License-Identifier: Apache-2.0\n\npackage c\n"
            assert (
                (root / "run.py")
                .read_text(encoding="utf-8")
                .startswith("#!/usr/bin/env python3\n# SPDX")
            )
            assert (
                (root / "Containerfile")
                .read_text(encoding="utf-8")
                .startswith("# syntax=docker/dockerfile:1\n# SPDX")
            )
            assert (root / "done.py").read_text(encoding="utf-8") == HEADED
            assert run(check_license_headers.main, root=root)[0] == 0
            code, out, _ = run(check_license_headers.main, "--fix", root=root)
            assert "0 of 5 file(s) got" in out

    def test_fix_uses_the_identifier_of_the_license(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": "Elastic License 2.0\n", "c.go": "package c\n"})
            run(check_license_headers.main, "--fix", root=root)
            assert "Elastic-2.0" in (root / "c.go").read_text(encoding="utf-8")

    def test_an_empty_set_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": APACHE, "data.json": "{}\n"})
            code, _, err = run(check_license_headers.main, root=root)
            assert code == 1
            assert "nothing was checked" in err

    def test_a_missing_or_unknown_license_is_a_usage_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"a.py": HEADED})
            assert run(check_license_headers.main, root=root)[0] == 2
            (root / "LICENSE").write_text("Something else\n", encoding="utf-8")
            assert run(check_license_headers.main, "--fix", root=root)[0] == 2

    def test_wrong_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            code, _, err = run(check_license_headers.main, "--all", root=Path(directory))
            assert code == 2
            assert "usage" in err


class Spdx(unittest.TestCase):
    def test_every_file_names_the_license(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": APACHE, "a.py": HEADED})
            code, out, _ = run(check_license_spdx.main, root=root)
            assert code == 0
            assert "Apache-2.0" in out

    def test_a_file_that_names_another_license_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(
                root,
                {"LICENSE": APACHE, "a.py": HEADED, "b.py": "# SPDX-License-Identifier: MIT\n"},
            )
            code, _, err = run(check_license_spdx.main, root=root)
            assert code == 1
            assert "b.py:1: names 'MIT', LICENSE is Apache-2.0" in err

    def test_a_file_without_the_line_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": APACHE, "a.py": "x = 1\n"})
            code, _, err = run(check_license_spdx.main, root=root)
            assert code == 1
            assert "a.py:1: no SPDX-License-Identifier" in err

    def test_an_empty_set_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": APACHE})
            assert run(check_license_spdx.main, root=root)[0] == 1

    def test_an_unknown_license_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_repository(root, {"LICENSE": "Something else\n", "a.py": HEADED})
            code, _, err = run(check_license_spdx.main, root=root)
            assert code == 2
            assert "not recognized" in err


if __name__ == "__main__":
    unittest.main()
