"""Owner-only setup of the templates deployment protection Worker."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "protection"
INFRA = WORKER / "infra"
NAME = "templates-deployment-protection"
DB = NAME + "-audit"
QUEUE = NAME + "-checks"
RESOURCES = {
    "cloudflare_worker.gate": ("name", NAME),
    "cloudflare_d1_database.audit": ("name", DB),
    "cloudflare_queue.checks": ("queue_name", QUEUE),
}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def run(label, *args, data=b"", cwd=INFRA, **env):
    # Never forward TF_CLI_ARGS, other provider credentials or debug settings.
    result = subprocess.run(
        args, cwd=cwd, input=data, capture_output=True,
        env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
             "CHECKPOINT_DISABLE": "1", **env},
    )
    require(result.returncode == 0, f"{label} failed. Check access and tool versions.")
    return result.stdout


def setting(config, key):
    value = config.get("protection_" + key)
    require(isinstance(value, str) and value.strip() and value == value.strip()
            and not re.search(r"[<>\r\n]|^[-]|placeholder", value, re.I),
            f"Set protection_{key} in .mise/config.local.toml")
    return value


def read_secret(config, key):
    ref = setting(config, key)
    require(re.fullmatch(r"op://[^/]+/[^/]+/[^/]+(?:/[^/]+)?", ref),
            f"Invalid 1Password reference for {key}")
    return run(f"op read {key}", "op", "read", "--no-newline", ref)


def confirm(action, account):
    require(sys.stdin.isatty() and sys.stdout.isatty(), "Interactive terminal required")
    answer = input(f"{NAME} / account ending {account[-6:]} — type {action} to continue: ")
    require(answer == action, "Cancelled")


def verify_resources(rows, account, *, planned=False):
    require(len(rows) == 3 and {r["address"] for r in rows} == RESOURCES.keys(),
            "Expected exactly the Worker, D1 and Queue")
    for row in rows:
        attr, expected = RESOURCES[row["address"]]
        values = row["change"]["after"] if planned else row["values"]
        require(row["mode"] == "managed"
                and row["provider_name"] == "registry.terraform.io/cloudflare/cloudflare"
                and values["account_id"] == account and values[attr] == expected,
                "Wrong Cloudflare resource or account")


# Refresh observes Wrangler deployments and D1 migrations even with no planned writes.
REFRESH_FIELDS = {
    "cloudflare_worker.gate": {"deployed_on", "updated_on", "references", "subdomain",
                               "observability", "tags", "logpush", "tail_consumers"},
    "cloudflare_d1_database.audit": {"file_size", "num_tables"},
    "cloudflare_queue.checks": {"modified_on", "consumers", "consumers_total_count",
                                "producers", "producers_total_count"},
}


def check_refresh(drift, rows):
    refreshed = {row["address"]: row["change"]["before"] for row in rows}
    for row in drift:
        address = row["address"]
        change = row["change"]
        before, after = change["before"], change["after"]
        require(change["actions"] == ["update"] and "previous_address" not in row
                and "deposed" not in row and "importing" not in change
                and after == refreshed[address] and before["id"] == after["id"],
                "Unexpected resource identity change")
        changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        require(changed <= REFRESH_FIELDS[address], "Unexpected drift outside Wrangler fields")


def check_plan(plan, account, expected):
    require(plan["complete"] is True and plan["errored"] is False
            and not plan.get("deferred_changes")
            and not plan.get("action_invocations"), "Incomplete plan or unexpected drift")
    rows = plan["resource_changes"]
    for row in rows:
        change = row["change"]
        require(change["actions"] == [expected] and "previous_address" not in row
                and "deposed" not in row and "importing" not in change
                and (change["before"] is None if expected == "create"
                     else change["before"] == change["after"]),
                "Unexpected Terraform change")
    verify_resources(rows, account, planned=True)
    drift = plan.get("resource_drift", [])
    require(not drift or expected == "no-op", "Unexpected drift during creation")
    check_refresh(drift, rows)
    require(set(plan["output_changes"]) == {"wrangler"}
            and plan["output_changes"]["wrangler"]["actions"] == [expected],
            "Unexpected output change")


def preview(account, token, applying=False, existing=False):
    action = "no-op" if existing else "create"
    with TemporaryDirectory() as tmp:
        saved = Path(tmp) / "checked.tfplan"
        run("terraform plan", "terraform", "plan", "-input=false", f"-out={saved}",
            TF_VAR_account_id=account, CLOUDFLARE_API_TOKEN=token)
        digest = hashlib.sha256(saved.read_bytes()).digest()
        plan = json.loads(run("terraform show", "terraform", "show", "-json", saved))
        check_plan(plan, account, action)
        print(f"{action}: {NAME}, {DB}, {QUEUE} (account ending {account[-6:]})")
        if applying and not existing:
            confirm("apply", account)
            require(hashlib.sha256(saved.read_bytes()).digest() == digest,
                    "Plan changed since review")
            run("terraform apply", "terraform", "apply", "-input=false", saved,
                CLOUDFLARE_API_TOKEN=token)


def wrangler_config(account):
    state = json.loads(run("terraform show", "terraform", "show", "-json"))
    root = state["values"]["root_module"]
    require(not root.get("child_modules"), "Unexpected modules")
    verify_resources(root["resources"], account)
    db = next(r["values"]["id"] for r in root["resources"]
              if r["address"] == "cloudflare_d1_database.audit")
    require(re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", db)
            and db.replace("-", "").strip("0"), "Invalid D1 ID")
    output = json.loads(run("terraform output", "terraform", "output", "-json", "wrangler"))
    require(output == {
        "name": NAME, "main": "worker.mjs", "compatibility_date": "2026-05-01",
        "workers_dev": True, "preview_urls": False,
        "d1_databases": [{"binding": "DB", "database_name": DB, "database_id": db}],
        "queues": {
            "producers": [{"binding": "CHECKS", "queue": QUEUE}],
            "consumers": [{"queue": QUEUE, "max_batch_size": 1,
                           "max_batch_timeout": 1, "max_retries": 4}],
        },
    }, "Unexpected Wrangler bindings")
    return json.dumps({**output, "account_id": account}, indent=2) + "\n"


def initial_secrets(config):
    pem = run("op document get", "op", "document", "get", setting(config, "document"),
              "--vault", setting(config, "vault"))
    require(pem.strip(), "Empty App key")
    run("RSA key check", "openssl", "rsa", "-check", "-noout", "-passin", "pass:", data=pem)
    key = run("PKCS#8 conversion", "openssl", "pkcs8", "-topk8", "-nocrypt",
              "-passin", "pass:", data=pem)
    require(key.startswith(b"-----BEGIN PRIVATE KEY-----"), "Invalid PKCS#8")
    run("PKCS#8 key check", "openssl", "rsa", "-check", "-noout", "-passin", "pass:", data=key)
    webhook = read_secret(config, "webhook")
    require(re.fullmatch(rb"[A-Za-z0-9]{64}", webhook) and len(set(webhook)) > 1,
            "Expected a random 64-character webhook secret")
    policy = json.loads(read_secret(config, "policy"))
    probe = policy["probe"]
    ids = [policy["app"], policy["installation"], probe["actor"], probe["workflow"]]
    require(all(type(i) is int and 0 < i < 2**53 for i in ids)
            and str(policy["app"]) == setting(config, "app")
            and str(policy["installation"]) == setting(config, "installation")
            and policy["repository"] == 1201016915
            and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", policy["version"])
            and re.fullmatch("[0-9a-f]{40}", probe["commit"]) and probe["commit"].strip("0")
            and probe["enabled"] is False and policy["pilot"]["enabled"] is False,
            "Expected the disabled initial policy for templates and the configured App")
    return {"APP_KEY": key, "WEBHOOK_SECRET": webhook, "POLICY": json.dumps(policy).encode()}


def publish(action, config, account, token, bindings):
    require((WORKER / "wrangler.json").read_text() == bindings,
            "Stale Wrangler configuration. Run protection:output")
    secrets = initial_secrets(config) if action == "secrets" else {}
    confirm(action, account)
    # Use only the checked bindings and sources, isolated from local .env and Wrangler overrides.
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "wrangler.json").write_text(bindings)

        def wrangler(*args, data=b""):
            return run("wrangler " + args[0], "wrangler", *args, "--config", "wrangler.json",
                cwd=folder, data=data, CLOUDFLARE_ACCOUNT_ID=account,
                CLOUDFLARE_API_TOKEN=token, WRANGLER_WRITE_LOGS="false",
                WRANGLER_SEND_METRICS="false")

        if action == "migrate":
            shutil.copytree(WORKER / "migrations", folder / "migrations")
            wrangler("d1", "migrations", "apply", "DB", "--remote", "--force")
        elif action == "deploy":
            for source in ("worker.mjs", "github.mjs"):
                shutil.copy(WORKER / source, folder)
            wrangler("deploy")
        else:
            require(json.loads(wrangler("secret", "list", "--format", "json")) == [],
                    "Worker already has secrets. Review before proceeding")
            for name, data in secrets.items():
                wrangler("secret", "put", name, data=data)


def main(action):
    os.umask(0o077)
    files = [p.name for p in INFRA.iterdir() if p.name.endswith((".tf", ".tf.json"))]
    require(not (INFRA / ".terraform/environment").exists()
            and not (INFRA / "terraform.tfstate.d").exists()
            and not (INFRA / ".terraform/terraform.tfstate").exists()
            and not list(INFRA.glob("*.tfvars*"))
            and files == ["main.tf"],
            "Unexpected workspace, backend, variables or Terraform files")
    state = INFRA / "terraform.tfstate"
    existing = state.exists()
    if action == "init":
        require(not list(INFRA.glob("*tfstate*")), "Existing state or backup. Stop and review")
        run("terraform init", "terraform", "init", "-backend=false", "-input=false", "-lockfile=readonly")
        return
    if action == "check":
        for args in (("fmt", "-check"), ("validate",), ("test", "-filter=bindings.tftest.hcl")):
            run("terraform " + args[0], "terraform", *args)
        return

    require(action in {"plan", "apply", "output", "migrate", "deploy", "secrets"},
            "Unknown task")
    local = ROOT / ".mise/config.local.toml"
    require(local.is_file(), "Create .mise/config.local.toml from the example")
    config = tomllib.loads(local.read_text())["vars"]
    account = setting(config, "account")
    require(re.fullmatch("[a-f0-9]{32}", account) and len(set(account)) > 1,
            "Invalid Cloudflare account ID")
    require(existing or not list(INFRA.glob("*tfstate*")), "Missing state with backup present")
    bindings = wrangler_config(account) if existing else None
    if action == "output":
        require(existing, "Local state required")
        with TemporaryDirectory(dir=WORKER) as tmp:
            file = Path(tmp) / "wrangler.json"
            file.write_text(bindings)
            file.replace(WORKER / "wrangler.json")
        return
    require(existing or action in {"plan", "apply"}, "Local state required")
    require(read_secret(config, "account_ref") == account.encode(),
            "Cloudflare account does not match 1Password")
    token = read_secret(config, "token")
    require(re.fullmatch(rb"[a-zA-Z0-9_-]{32,}", token) and len(set(token)) > 1,
            "Invalid Cloudflare token")
    preview(account, token, applying=action == "apply", existing=existing)
    if action in {"migrate", "deploy", "secrets"}:
        publish(action, config, account, token, bindings)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
        print("Done")
    except (OSError, ValueError, TypeError, KeyError, IndexError, EOFError, KeyboardInterrupt):
        sys.exit("Stopped. Check tools, local configuration, state and input formats.")
