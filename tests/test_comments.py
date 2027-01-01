"""Run tests/.venv/bin/python3 tests/test_comments.py after mise run protection:deps (requires jq)."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
OWNER = 96107941


class CommentTests(unittest.TestCase):
    def check_command(self, filename, job_name, command):
        workflow = yaml.load((WORKFLOWS / filename).read_text(), Loader=yaml.BaseLoader)
        triggers = {"issue_comment": {"types": ["created"]}}
        jobs = workflow["jobs"]
        relay = job_name == "relay"
        if not relay:
            triggers["pull_request"] = {
                "types": ["opened", "synchronize", "reopened", "ready_for_review"]
            }
            docs = jobs["approve-docs-and-config"]
            self.assertEqual(docs["permissions"], {"contents": "read", "pull-requests": "read"})
            self.assertEqual(docs["steps"][-1]["with"]["auto-merge"], "false")
        self.assertEqual(workflow["on"], triggers)
        self.assertEqual(workflow["permissions"], {} if relay else {"contents": "read"})
        self.assertEqual(set(jobs), {"relay"} if relay else {"approve", "approve-docs-and-config"})
        job = jobs[job_name]
        self.assertNotIn("permissions", job)
        identity = (
            "github.event.comment.user.type == 'User' && "
            "github.event.repository.owner.id == 96107941 && "
            "github.event.comment.user.id == github.event.repository.owner.id"
        )
        if relay:
            identity = (
                "( (github.event.comment.user.type == 'Bot' && "
                "github.event.comment.user.login == 'cursor[bot]') || "
                f"({identity}) )"
            )
        self.assertEqual(
            " ".join(job["if"].split()),
            "github.event_name == 'issue_comment' && github.event.action == 'created' && "
            "github.event.issue.pull_request && github.event.issue.state == 'open' && "
            f"github.event.comment.body == '{command}' && {identity}",
        )
        self.assertNotIn("yororaji", job["if"])
        guard, *actions = job["steps"]
        self.assertEqual(set(guard) - {"id"}, {"name", "run"})
        if relay:
            self.assertEqual(guard["id"], "check")
            self.assertEqual(actions[0]["if"], "steps.check.outputs.matched == 'true'")
        else:
            self.assertEqual(len(actions), 2)
            for step in actions:
                self.assertNotIn("if", step)

        def allowed(*, action="created", pr=None, state="open", body=command,
                    user_id=OWNER, login="renamed", kind="User", owner=OWNER):
            user = {"type": kind, "login": login}
            if user_id != "missing":
                user["id"] = user_id
            event = {
                "action": action,
                "issue": {"state": state, "pull_request": {} if pr is None else pr},
                "repository": {"owner": {"id": owner}},
                "comment": {"body": body, "user": user},
            }
            with tempfile.TemporaryDirectory() as tmp:
                source, output = Path(tmp, "event"), Path(tmp, "output")
                source.write_text(json.dumps(event))
                output.touch()
                result = subprocess.run(
                    ["bash", "-e", "-c", guard["run"]], cwd=tmp,
                    env={"PATH": os.environ["PATH"], "GITHUB_EVENT_PATH": str(source),
                         "GITHUB_OUTPUT": str(output)},
                )
                if relay:
                    self.assertEqual(result.returncode, 0)
                    return output.read_text() == "matched=true\n"
                return result.returncode == 0

        self.assertTrue(allowed())
        self.assertTrue(allowed(login="yororaji"))
        self.assertEqual(allowed(kind="Bot", login="cursor[bot]", user_id=123), relay)
        for case in [
            {"login": "yororaji", "user_id": 123}, {"owner": 123, "user_id": 123},
            {"kind": "Bot"}, {"kind": "User", "login": "cursor[bot]", "user_id": 123},
            {"action": "edited"}, {"pr": False}, {"state": "closed"},
            {"body": command.upper()}, {"body": command + " "}, {"body": "/approve"},
            *({"user_id": value} for value in ["missing", None, 0, str(OWNER)]),
        ]:
            with self.subTest(case=case):
                self.assertFalse(allowed(**case))

    def test_approve(self):
        self.check_command("00-comment-approve.yaml", "approve", "approve")

    def test_review(self):
        self.check_command("request-codex-review.yml", "relay", "/codex-review")


if __name__ == "__main__":
    unittest.main()
