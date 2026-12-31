# SPDX-License-Identifier: Apache-2.0
import hashlib
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_archive


class Archive(unittest.TestCase):
    def test_only_the_command_is_exposed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wheel = root / "sample.whl"
            with zipfile.ZipFile(wheel, "w") as package:
                package.writestr("sample.dist-info/METADATA", "Version: 1.0")
            asset = build_archive.archive(wheel, root)
            with tarfile.open(asset) as bundle:
                self.assertEqual(bundle.getnames(), ["oc-checks"])
                self.assertTrue(bundle.getmember("oc-checks").mode & 0o111)
                bundle.extractall(root, filter="data")
            with zipfile.ZipFile(root / "oc-checks") as command:
                self.assertIn("sample.dist-info/METADATA", command.namelist())
            self.assertEqual(
                (root / "SHA256SUMS").read_text(encoding="utf-8"),
                f"{hashlib.sha256(asset.read_bytes()).hexdigest()}  {asset.name}\n",
            )

    def test_image_help(self) -> None:
        with patch("build_archive.subprocess.run") as run:
            build_archive.check_help(["uvx", "--from", "sample.whl", "oc-checks"])
            build_archive.check_help(["dist/oc-checks"])
        self.assertEqual(
            run.call_args_list,
            [
                call(
                    ["uvx", "--from", "sample.whl", "oc-checks", "image-run", "--help"],
                    check=True,
                    timeout=60,
                ),
                call(["dist/oc-checks", "image-run", "--help"], check=True, timeout=60),
            ],
        )
