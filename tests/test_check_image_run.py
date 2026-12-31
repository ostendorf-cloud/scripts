# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_image_run as fixture


class ImageFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_isolated_checkout(self) -> None:
        with patch.dict(os.environ, GIT_DIR="outside"), patch("subprocess.run") as run:
            fixture.prepare(self.root, "fixture:test", True, True)
        self.assertFalse(any(key.startswith("GIT_") for key in run.call_args.kwargs["env"]))
        self.assertIn("image: fixture:test", (self.root / "stack.yaml").read_text(encoding="utf-8"))
        self.assertTrue((self.root / "fail").exists())
        for probe in ("ready", "verify"):
            path = self.root / probe
            self.assertTrue(os.access(path, os.X_OK))
            compile(path.read_text(encoding="utf-8"), probe, "exec")

    def test_four_cases_and_tag_cleanup(self) -> None:
        with patch.object(fixture, "docker") as docker, patch.object(fixture, "case") as case:
            self.assertEqual(fixture.main([]), 0)
        tag = docker.call_args_list[1].args[-1]
        self.assertEqual(
            docker.call_args_list,
            [call("pull", fixture.BASE), call("tag", fixture.BASE, tag), call("image", "rm", tag)],
        )
        self.assertEqual(
            [item.args[1:] for item in case.call_args_list],
            [(tag, c, f) for c in (False, True) for f in (False, True)],
        )

    def test_failure_removes_tag(self) -> None:
        with (
            patch.object(fixture, "docker") as docker,
            patch.object(fixture, "case", side_effect=RuntimeError("failed")),
            patch("sys.stderr"),
        ):
            self.assertEqual(fixture.main([]), 1)
        self.assertEqual(docker.call_args.args[:2], ("image", "rm"))

    def test_expected_failure_requires_verification(self) -> None:
        result = subprocess.CompletedProcess(
            ["oc-checks"], 1, stderr="image-run: verification failed"
        )
        with (
            patch.object(fixture, "docker", return_value=[]),
            patch("subprocess.run", return_value=result),
        ):
            with self.assertRaisesRegex(RuntimeError, "Unexpected"):
                fixture.case(self.root, "test", False, True)
            (self.root / "verified").touch()
            fixture.case(self.root, "test", False, True)
            result.stderr = "image-run: startup failed"
            with self.assertRaisesRegex(RuntimeError, "Unexpected"):
                fixture.case(self.root, "test", False, True)

    def test_detects_leaks_before_fallback(self) -> None:
        docker = Mock(
            side_effect=[
                ["ours", "other"],
                ["fixture:test"],
                ["another:tag"],
                ["net"],
                ["data"],
                [],
                [],
                [],
            ]
        )
        with (
            patch.object(fixture, "docker", docker),
            patch("subprocess.run"),
            self.assertRaisesRegex(RuntimeError, "container, network, volume"),
        ):
            fixture.case(self.root, "fixture:test", True, False)
        self.assertEqual(
            docker.call_args_list[3:],
            [
                call("network", "ls", "-q", "--filter", "label=oc.fixture=fixture:test"),
                call("volume", "ls", "-q", "--filter", "label=oc.fixture=fixture:test"),
                call("container", "rm", "--force", "--volumes", "ours"),
                call("network", "rm", "net"),
                call("volume", "rm", "data"),
            ],
        )

    def test_detects_anonymous_volume(self) -> None:
        (self.root / "volume").write_text("anonymous", encoding="utf-8")
        with patch.object(fixture, "docker", side_effect=[[], ["anonymous", "other"]]):
            self.assertEqual(fixture.inspect_resources(self.root, "tag"), {"volume": ["anonymous"]})
