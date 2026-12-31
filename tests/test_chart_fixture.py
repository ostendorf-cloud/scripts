# SPDX-License-Identifier: Apache-2.0
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import check, setup, verify


class ChartFixture(unittest.TestCase):
    def test_missing_hook_after_upgrade(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            marker = Path(work) / "missing"
            env = {
                "FIXTURE_NEGATIVE": "yes",
                "FIXTURE_MARKER": str(marker),
                "CHART_RELEASE": "fixture",
                "CHART_NAMESPACE": "demo",
            }
            answers = ["sample", "sample", "", "", "Succeeded", "", "sample", "sample", "", "", ""]
            with (
                patch.dict(os.environ, env),
                patch.object(verify, "output", side_effect=answers) as cli,
                self.assertRaisesRegex(SystemExit, "missing successful test pod"),
            ):
                verify.main()
            self.assertTrue(marker.exists())
            self.assertEqual(
                [call.args[3] for call in cli.call_args_list],
                [
                    "get",
                    "exec",
                    "delete",
                    "test",
                    "get",
                    "upgrade",
                    "get",
                    "exec",
                    "delete",
                    "test",
                    "get",
                ],
            )

    def test_cleanup_detects_volume(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            config = folder / "config"
            record = folder / "record"
            config.write_text("server: https://127.0.0.1:4321\n", encoding="utf-8")
            env = {
                "ENGINE": "docker",
                "CHART_NAMESPACE": "demo",
                "KUBECONFIG": str(config),
                "FIXTURE_RECORD": str(record),
            }
            answers = [
                "other owned",
                "127.0.0.1:1234",
                "127.0.0.1:4321",
                b'[{ "Id":"owned","Mounts":[{"Type":"volume","Name":"remaining"}]}]',
                "other",
                "remaining",
            ]
            with (
                patch.dict(os.environ, env),
                patch("subprocess.check_output", side_effect=answers),
                patch("subprocess.run"),
            ):
                setup.main()
                config.unlink()
                with self.assertRaisesRegex(SystemExit, "volume"):
                    check.check_cleanup("docker", record)
