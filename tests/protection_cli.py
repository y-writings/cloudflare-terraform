"""Synthetic subprocesses for the Protection setup tests."""

import json
import os
from pathlib import Path
import sys

home = Path.home()
tool, *args = sys.argv[1:]
scenario = (home / "scenario").read_text()
account = "ab" * 16
name = "templates-deployment-protection"
queue = name + "-checks"
db = name + "-audit"
uuid = "12345678-1234-1234-1234-123456789abc"
token = "private-token-" * 3
webhook = "aB2Z" * 16
state = Path("terraform.tfstate")
with (home / "calls").open("a") as log:
    print(tool, *args, file=log)
print("hidden diagnostic", file=sys.stderr)
assert "TF_CLI_ARGS" not in os.environ

if tool == "op":
    if args[0] == "document":
        sys.stdout.buffer.write((home / "key").read_bytes())
    elif args[-1].endswith("/id"):
        print("bad" if scenario == "wrong ref" else account, end="")
    elif args[-1].endswith("/token"):
        print("" if scenario == "empty" else token, end="")
    elif args[-1].endswith("/webhook"):
        print(webhook, end="")
        if scenario == "failed read":
            sys.exit(1)
    else:
        print(json.dumps({
            "app": 1, "installation": 2, "version": "v1",
            "repository": 1 if scenario == "wrong repo" else 1201016915,
            "probe": {"actor": 3, "workflow": 4, "commit": "a" * 40, "enabled": False},
            "pilot": {"enabled": scenario == "pilot"},
        }))
elif tool == "openssl":
    if args[0] == "pkcs8" and scenario == "conversion":
        sys.exit(1)
    executable = (home / "openssl").read_text()
    os.execv(executable, [executable, *args])
elif tool == "terraform":
    if args[0] == "plan":
        assert os.environ["CLOUDFLARE_API_TOKEN"] == token
        assert os.environ["TF_VAR_account_id"] == account
        Path(args[-1].removeprefix("-out=")).write_text("sensitive plan")
    elif args[0] == "show":
        items = []
        drift = []
        for address, key, value in [
            ("cloudflare_worker.gate", "name", name),
            ("cloudflare_d1_database.audit", "name", db),
            ("cloudflare_queue.checks", "queue_name", queue),
        ]:
            values = {"account_id": account, key: value, "id": uuid}
            row = {"address": address, "mode": "managed",
                   "provider_name": "registry.terraform.io/cloudflare/cloudflare"}
            if len(args) == 2:
                row["values"] = values
            else:
                row["change"] = {"before": values if state.exists() else None, "after": values,
                                 "actions": ["no-op" if state.exists() else "create"]}
            if len(args) == 3 and scenario in ("published", "changed id", "settings"):
                old = values.copy()
                if key == "queue_name":
                    values.update(consumers_total_count=1, producers_total_count=1)
                    if scenario == "changed id":
                        values["id"] = "other"
                    if scenario == "settings":
                        values["settings"] = {"delivery_delay": 2}
                elif value == db:
                    values.update(num_tables=2, file_size=1024)
                else:
                    values.update(deployed_on="today", updated_on="today", subdomain={"enabled": True})
                drift.append({**row, "change": {"before": old, "after": values, "actions": ["update"]}})
            items.append(row)
        if scenario == "account":
            values["account_id"] = "cd" * 16
        if len(args) == 2:
            print(json.dumps({"values": {"root_module": {"resources": items}}}))
        else:
            assert Path(args[-1]).read_text() == "sensitive plan"
            if scenario == "tamper":
                Path(args[-1]).write_text("changed")
            if scenario == "move":
                row["previous_address"] = "cloudflare_queue.old"
            if scenario == "import":
                row["change"]["importing"] = {"id": "other"}
            if scenario in ("update", "delete", "replace"):
                row["change"]["actions"] = ["delete", "create"] if scenario == "replace" else [scenario]
            if scenario == "partial":
                items.pop()
            print(json.dumps({"complete": True, "errored": False, "resource_changes": items,
                              "resource_drift": [row] if scenario == "drift" else drift,
                              "output_changes": {"wrangler": {
                                  "actions": ["no-op" if state.exists() else "create"]}}}))
    elif args[0] == "apply":
        assert args[1] == "-input=false" and Path(args[2]).read_text() == "sensitive plan"
        state.touch()
    elif args[0] == "output":
        assert args == ["output", "-json", "wrangler"]
        print(json.dumps({
            "name": name, "main": "worker.mjs", "compatibility_date": "2026-05-01",
            "workers_dev": True, "preview_urls": False,
            "d1_databases": [{"binding": "DB", "database_name": db, "database_id": uuid}],
            "queues": {"producers": [{"binding": "CHECKS", "queue": queue}],
                       "consumers": [{"queue": queue, "max_batch_size": 1,
                                      "max_batch_timeout": 1, "max_retries": 4}]},
        }))
elif tool == "wrangler":
    assert os.environ["CLOUDFLARE_API_TOKEN"] == token
    assert os.environ["WRANGLER_WRITE_LOGS"] == "false"
    assert json.loads(Path("wrangler.json").read_text())["account_id"] == account
    if args[0] == "d1":
        assert Path("migrations/0001_checks.sql").exists()
    if args[0] == "deploy":
        assert Path("worker.mjs").exists() and Path("github.mjs").exists()
    if args[:2] == ["secret", "list"]:
        print("[]")
    if args[:2] == ["secret", "put"]:
        data = sys.stdin.read()
        if args[2] == "APP_KEY":
            assert data.startswith("-----BEGIN PRIVATE KEY-----")
        elif args[2] == "WEBHOOK_SECRET":
            assert data == webhook
        else:
            assert json.loads(data)["app"] == 1
