# SPDX-License-Identifier: Apache-2.0
import json
import re
import unittest
from pathlib import Path

GITHUB = Path(__file__).resolve().parents[1] / ".github"
WORKFLOW = (GITHUB / "workflows/check.yaml").read_text(encoding="utf-8")
PARTS = re.split(
    r"^  ([A-Za-z0-9_-]+):[ \t]*$", WORKFLOW.partition("\njobs:\n")[2], flags=re.MULTILINE
)
JOBS = dict(zip(PARTS[1::2], PARTS[2::2], strict=True))


class CheckJobs(unittest.TestCase):
    def test_map_and_job_conditions(self) -> None:
        mapped = set()
        for path in GITHUB.glob("affected-checks*.json"):
            mapped.update(json.loads(path.read_text(encoding="utf-8")))
        mapped.discard("always")
        independent = {"commit-signatures", "dependency-review"}
        self.assertEqual(set(JOBS), mapped | independent | {"affected"})
        for name in independent:
            self.assertNotIn("needs:", JOBS[name])
            self.assertNotIn("needs.affected", JOBS[name])
        self.assertNotIn("    if:", JOBS["commit-signatures"])
        self.assertIn("    if: github.event_name == 'pull_request'\n", JOBS["dependency-review"])
        for name in mapped:
            with self.subTest(job=name):
                event = ""
                if name in {"commit-signoff", "commit-subjects"}:
                    event = "github.event_name == 'pull_request' && "
                condition = (
                    "${{ !cancelled() && " + event + "(needs.affected.result != 'success' || "
                    f"contains(fromJSON(needs.affected.outputs.checks), '{name}'))" + " }}"
                )
                self.assertIn("    needs: affected\n", JOBS[name])
                self.assertIn(f"    if: {condition}\n", JOBS[name])

    def test_selector_inputs_and_outputs(self) -> None:
        lines = [line.strip() for line in JOBS["affected"].splitlines()]
        self.assertIn("fetch-depth: 0", lines)
        self.assertIn("install_args: python uv", lines)
        self.assertIn("- id: affected", lines)
        self.assertIn("checks: ${{ steps.affected.outputs.checks }}", lines)
        self.assertIn("uv run --locked oc-checks affected-checks", " ".join(lines))
        for argument, variable, value in (
            ("--base ", "BASE", "github.event.pull_request.base.sha"),
            ("--head ", "HEAD", "github.event.pull_request.head.sha"),
            ("--event ", "EVENT", "github.event_name"),
            ("--repository ", "REPOSITORY", "github.repository"),
            ("--head-ref=", "HEAD_REF", "github.event.pull_request.head.ref"),
            (
                "--head-repository=",
                "HEAD_REPOSITORY",
                "github.event.pull_request.head.repo.full_name",
            ),
        ):
            with self.subTest(variable=variable):
                self.assertIn(f'{argument}"${variable}"', " ".join(lines))
                self.assertIn(f"{variable}: ${{{{ {value} }}}}", lines)


if __name__ == "__main__":
    unittest.main()
