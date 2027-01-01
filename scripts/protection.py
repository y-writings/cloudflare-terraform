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
VERSION = "cloudflare_worker_version.gate"
CONSUMER = "cloudflare_queue_consumer.checks"
WORKER_ADDRESS = "cloudflare_worker.gate"
QUEUE_ADDRESS = "cloudflare_queue.checks"
DATABASE = "cloudflare_d1_database.audit"
CORE = {
    WORKER_ADDRESS: ("name", NAME),
    DATABASE: ("name", DB),
    QUEUE_ADDRESS: ("queue_name", QUEUE),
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


def check_target(row, values, account):
    address = row["address"]
    require(row["mode"] == "managed"
            and row["provider_name"] == "registry.terraform.io/cloudflare/cloudflare"
            and values["account_id"] == account, "Unexpected provider or account")
    if address in CORE:
        attr, name = CORE[address]
        require(values[attr] == name, "Unexpected resource name")
    elif address == CONSUMER:
        require(values["script_name"] == NAME and values["type"] == "worker",
                "Unexpected Queue consumer")


def read_state(account):
    state = json.loads(run("terraform show", "terraform", "show", "-json"))
    root = state["values"]["root_module"]
    rows = root["resources"]
    current = {row["address"]: row["values"] for row in rows}
    require(not root.get("child_modules") and len(current) == len(rows)
            and CORE.keys() <= current.keys() <= CORE.keys() | {VERSION, CONSUMER},
            "Incomplete or unexpected local state. Review before proceeding")
    for row in rows:
        check_target(row, row["values"], account)
    if VERSION in current:
        require(current[VERSION]["worker_id"] == current[WORKER_ADDRESS]["id"],
                "Unexpected Worker version target")
    if CONSUMER in current:
        require(current[CONSUMER]["queue_id"] == current[QUEUE_ADDRESS]["id"],
                "Unexpected consumer queue")
    return current


def check_plan(plan, account, current):
    require(plan["complete"] is True and plan["errored"] is False
            and not plan.get("deferred_changes") and not plan.get("action_invocations"),
            "Incomplete plan or unexpected actions")
    rows = plan["resource_changes"]
    expected = CORE.keys() | {VERSION, CONSUMER}
    require(len(rows) == len(expected) and {row["address"] for row in rows} == expected,
            "Unexpected Terraform resources")
    summary = []
    for row in rows:
        address = row["address"]
        change = row["change"]
        actions = change["actions"]
        require("previous_address" not in row and "deposed" not in row and "importing" not in change,
                "Unexpected move, deposed resource or import")
        if address not in current:
            require(actions == ["create"] and change["before"] is None,
                    "Expected creation of a new resource")
        else:
            before = change["before"]
            require(before and before["id"] == current[address]["id"],
                    "Missing resource or changed identity")
            check_target(row, before, account)
            # In 5.30.0 WorkerVersion.Delete is empty. Only the immutable version
            # may be replaced, and the new one must be created first.
            require(actions == ["no-op"]
                    or (address == VERSION and actions == ["create", "delete"])
                    or (address in (WORKER_ADDRESS, CONSUMER) and actions == ["update"]),
                    "Unexpected update, replacement or destruction")
        after = change["after"]
        check_target(row, after, account)
        if address == VERSION:
            require(after["deploy"] is True and (not current or
                    after["worker_id"] == current[WORKER_ADDRESS]["id"]), "Unexpected deployment")
        elif address == CONSUMER and current:
            require(after["queue_id"] == current[QUEUE_ADDRESS]["id"], "Unexpected Queue")
        elif address == QUEUE_ADDRESS and current and CONSUMER not in current:
            queue = change["before"]
            require(not queue.get("consumers") and not queue.get("consumers_total_count"),
                    "Existing consumer outside state. Review and import it first")
        if actions != ["no-op"]:
            summary.append(f"{address}: {' then '.join(actions)}")
    # Upgrading from the former Wrangler configuration removes its state output.
    for name, change in plan.get("output_changes", {}).items():
        require(name == "wrangler" and change["actions"] == ["delete"], "Unexpected output")
        summary.append("Remove obsolete Wrangler output from state")
    return summary


def preview(account, token, current, secrets, applying):
    with TemporaryDirectory() as tmp:
        saved = Path(tmp) / "checked.tfplan"
        run("terraform plan", "terraform", "plan", "-input=false", f"-out={saved}",
            TF_VAR_account_id=account, CLOUDFLARE_API_TOKEN=token,
            TF_VAR_app_key=secrets["APP_KEY"], TF_VAR_webhook_secret=secrets["WEBHOOK_SECRET"],
            TF_VAR_policy=secrets["POLICY"])
        digest = hashlib.sha256(saved.read_bytes()).digest()
        plan = json.loads(run("terraform show", "terraform", "show", "-json", saved))
        summary = check_plan(plan, account, current)
        print(f"{NAME} (account ending {account[-6:]})")
        print("Probe enabled:", json.loads(secrets["POLICY"])["probe"]["enabled"])
        print(*summary or ["No changes"], sep="\n")
        if applying and summary:
            confirm("apply", account)
            require(hashlib.sha256(saved.read_bytes()).digest() == digest,
                    "Plan changed since review")
            run("terraform apply", "terraform", "apply", "-input=false", saved,
                CLOUDFLARE_API_TOKEN=token)


def worker_secrets(config, first_version):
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
            and type(probe["enabled"]) is bool and not (first_version and probe["enabled"])
            and policy["pilot"]["enabled"] is False,
            "Check App and templates policy. Disable pilot and start with probe disabled")
    return {"APP_KEY": key, "WEBHOOK_SECRET": webhook, "POLICY": json.dumps(policy).encode()}


def migrate(account, token, current):
    require(current, "Local state required")
    db = current[DATABASE]["id"]
    require(re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", db)
            and db.replace("-", "").strip("0"), "Invalid D1 ID")
    confirm("migrate", account)
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "wrangler.json").write_text(json.dumps({
            "account_id": account,
            "d1_databases": [{"binding": "DB", "database_name": DB, "database_id": db}],
        }))
        shutil.copytree(WORKER / "migrations", folder / "migrations")
        run("wrangler d1", "wrangler", "d1", "migrations", "apply", "DB", "--remote",
            "--force", "--config", "wrangler.json", cwd=folder, CLOUDFLARE_ACCOUNT_ID=account,
            CLOUDFLARE_API_TOKEN=token, WRANGLER_WRITE_LOGS="false", WRANGLER_SEND_METRICS="false")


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

    require(action in {"plan", "apply", "migrate"},
            "Unknown task")
    local = ROOT / ".mise/config.local.toml"
    require(local.is_file(), "Create .mise/config.local.toml from the example")
    config = tomllib.loads(local.read_text())["vars"]
    account = setting(config, "account")
    require(re.fullmatch("[a-f0-9]{32}", account) and len(set(account)) > 1,
            "Invalid Cloudflare account ID")
    require(existing or not list(INFRA.glob("*tfstate*")), "Missing state with backup present")
    current = read_state(account) if existing else {}
    token = read_secret(config, "token")
    require(re.fullmatch(rb"[a-zA-Z0-9_-]{32,}", token) and len(set(token)) > 1,
            "Invalid Cloudflare token")
    if action == "migrate":
        migrate(account, token, current)
    else:
        secrets = worker_secrets(config, first_version=VERSION not in current)
        preview(account, token, current, secrets, applying=action == "apply")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
        print("Done")
    except (OSError, ValueError, TypeError, KeyError, IndexError, EOFError, KeyboardInterrupt):
        sys.exit("Stopped. Check tools, local configuration, state and input formats.")
