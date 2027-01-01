"""Run the checked-in mise tasks in a disposable project with synthetic CLIs."""

import os
from pathlib import Path
import pty
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {"HOME": tmp.name, "PATH": os.environ["PATH"],
                    "MISE_OFFLINE": "true", "MISE_DISABLE_TOOLS": "terraform,node,npm:wrangler",
                    "MISE_AUTO_INSTALL": "false", "MISE_TASK_RUN_AUTO_INSTALL": "false",
                    "MISE_TRUSTED_CONFIG_PATHS": tmp.name, "TF_CLI_ARGS": "-invalid"}
        for rel in (".mise/config.toml", "scripts/protection.py", "protection/infra/main.tf",
                    "protection/worker.mjs", "protection/github.mjs",
                    "protection/migrations/0001_checks.sql"):
            (self.root / rel).parent.mkdir(exist_ok=True, parents=True)
            shutil.copy(ROOT / rel, self.root / rel)
        (self.root / "openssl").write_text(shutil.which("openssl"))
        subprocess.run(["openssl", "genrsa", "-out", self.root / "key", "2048"],
                       check=True, capture_output=True)
        self.state = self.root / "protection/infra/terraform.tfstate"
        self.config = self.root / ".mise/config.local.toml"
        self.config.write_text(f"""
[env]
_.path = ["./bin"]
[vars]
protection_account = "{'ab' * 16}"
protection_token = "op://test/item/token"
protection_vault = "test"
protection_document = "key"
protection_webhook = "op://test/item/webhook"
protection_policy = "op://test/item/policy"
protection_app = "1"
protection_installation = "2"
""")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        # The subprocess PATH contains only doubles, even on a configured Mac.
        for tool in ("python3", "op", "terraform", "openssl", "wrangler"):
            stub = bin_dir / tool
            command = [sys.executable]
            if tool != "python3":
                command += [str(ROOT / "tests/protection_cli.py"), tool]
            stub.write_text(f'#!/bin/sh\nexport PATH={shlex.quote(str(bin_dir))}\n'
                            f'exec {shlex.join(command)} "$@"\n')
            stub.chmod(0o700)

    def task(self, name, scenario="", *, answer=None, ok=True):
        (self.root / "scenario").write_text(scenario)
        calls = self.root / "calls"
        calls.write_text("")
        command = ["mise", "run", name if name.startswith("tf") else "protection:" + name]
        if answer is None:
            result = subprocess.run(command, cwd=self.root, env=self.env, input=b"",
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
            output = result.stdout.decode()
        else:
            master, slave = pty.openpty()
            try:
                with subprocess.Popen(command, cwd=self.root, env=self.env,
                                      stdin=slave, stdout=slave, stderr=slave) as result:
                    os.write(master, (answer + "\n").encode())
                    result.wait(timeout=30)
                    os.set_blocking(master, False)
                    output = os.read(master, 65536).decode()
            finally:
                os.close(master)
                os.close(slave)
        self.assertEqual(result.returncode == 0, ok, output)
        for hidden in ("private-token", "hidden diagnostic", "sensitive plan", "aB2Z", "PRIVATE KEY"):
            self.assertNotIn(hidden, output)
        return calls.read_text()

    def test_flow(self):
        self.assertIn("-lockfile=readonly", self.task("tfinit"))
        self.assertIn("terraform validate", self.task("tfcheck"))
        calls = self.task("plan")
        self.assertNotIn("terraform apply", calls)
        self.assertEqual([line for line in calls.splitlines() if line.startswith("op ")],
                         ["op read --no-newline op://test/item/token"])
        self.assertNotIn("terraform apply", self.task("apply", ok=False))
        self.assertNotIn("terraform apply", self.task("apply", answer="no", ok=False))
        self.assertIn("terraform apply", self.task("apply", answer="apply"))
        self.assertNotIn("terraform apply", self.task("apply"))
        self.assertNotIn("terraform init", self.task("tfinit", ok=False))
        self.task("output")
        self.assertIn("d1 migrations apply DB --remote", self.task("migrate", answer="migrate"))
        self.assertIn("wrangler deploy", self.task("deploy", answer="deploy"))
        calls = self.task("secrets", "published", answer="secrets")
        self.assertEqual([line.split()[3] for line in calls.splitlines()
                          if line.startswith("wrangler secret put")],
                         ["APP_KEY", "WEBHOOK_SECRET", "POLICY"])

    def test_stop_before_apply(self):
        for scenario in ("update", "delete", "replace", "move", "drift", "import",
                         "partial", "account", "tamper", "empty"):
            with self.subTest(scenario=scenario):
                calls = self.task("apply", scenario, answer="apply", ok=False)
                self.assertNotIn("terraform apply", calls)
        self.config.write_text(self.config.read_text().replace("ab" * 16, "<account>"))
        self.assertEqual(self.task("plan", ok=False), "")

    def test_no_partial_upload_on_invalid_inputs(self):
        self.state.touch()
        self.task("output")
        for scenario in ("failed read", "conversion", "wrong repo", "pilot", "account",
                         "changed id", "settings"):
            with self.subTest(scenario=scenario):
                calls = self.task("secrets", scenario, answer="secrets", ok=False)
                self.assertNotIn("wrangler", [line.split()[0] for line in calls.splitlines()])
        (self.root / "protection/wrangler.json").write_text("{}")
        self.assertNotIn("wrangler deploy", self.task("deploy", answer="deploy", ok=False))
