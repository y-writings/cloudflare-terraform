import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import {
  createHash,
  createHmac,
  generateKeyPairSync,
  verify,
} from "node:crypto";
import worker from "../src/worker.mjs";

const keys = generateKeyPairSync("rsa", { modulusLength: 2048 });
const commit = "a".repeat(40);
const other = "b".repeat(40);
const name = "deployment-protection-probe";
const pilot = "templates-sync-pilot";
const repo = {
  id: 1201016915,
  owner: { id: 96107941 },
  full_name: "yororaji/templates",
};
const base = "/repos/" + repo.full_name;
const path = base + "/actions/runs/42";
const callback = path + "/deployment_protection_rule";
const secret = crypto.randomUUID();
const rule = { actor: 5, workflow: 6, commit, enabled: true };
const schema = readFileSync(
  new URL("../migrations/0001_checks.sql", import.meta.url),
  "utf8",
);
function fixture(t, production = false) {
  const environment = production ? pilot : name;
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  db.exec(schema);
  const queue = [],
    calls = [],
    reports = [];
  const p = {
    version: "v1",
    repository: repo.id,
    probe: { ...rule },
    pilot: {
      ...rule,
      enabled: false,
      target: "yororaji/pr-title-action",
      source: other,
    },
  };
  const e = {
    action: "requested",
    environment,
    event: "workflow_dispatch",
    repository: { ...repo },
    deployment: {
      id: 14,
      sha: commit,
      ref: "main",
      environment,
      created_at: new Date().toISOString(),
    },
    installation: { id: 12 },
    deployment_callback_url: "https://api.github.com" + callback,
  };
  const run = {
    id: 42,
    repository: { ...repo },
    head_repository: { ...repo },
    head_branch: "main",
    head_sha: commit,
    workflow_id: 6,
    path: ".github/workflows/" + environment + (production ? ".yaml" : ".yml"),
    event: "workflow_dispatch",
    actor: { id: 5 },
    triggering_actor: { id: 5 },
    status: "waiting",
    conclusion: null,
    run_attempt: 1,
  };
  const jobs = {
    total_count: 1,
    jobs: [
      {
        run_id: 42,
        run_attempt: 1,
        head_sha: commit,
        name: "preflight",
        status: "completed",
        conclusion: "success",
      },
    ],
  };
  const branch = { name: "main", protected: true, commit: { sha: commit } };
  const env = {
    APP_ID: "13",
    INSTALLATION_ID: "12",
    APP_KEY: keys.privateKey.export({ format: "pem", type: "pkcs8" }),
    WEBHOOK_SECRET: secret,
    get POLICY() {
      return JSON.stringify(p);
    },
    DB: {
      prepare: (q) => ({
        bind: (...a) => ({
          first: () => db.prepare(q).get(...a),
          run: () => db.prepare(q).run(...a),
        }),
      }),
    },
    CHECKS: { send: (k) => queue.push(k) },
  };
  const delivery = crypto.randomUUID();
  const f = {
    db,
    e,
    p,
    run,
    branch,
    jobs,
    env,
    calls,
    reports,
    queue,
    app: 13,
    row: () => db.prepare("SELECT * FROM checks").get(),
    async send(headers = {}, body = JSON.stringify(e)) {
      const req = new Request("https://worker.invalid/github", {
        method: "POST",
        body,
        headers: {
          "content-length": String(Buffer.byteLength(body)),
          "x-github-event": "deployment_protection_rule",
          "x-github-delivery": delivery,
          "x-hub-signature-256":
            "sha256=" + createHmac("sha256", secret).update(body).digest("hex"),
          ...headers,
        },
      });
      return (await worker.fetch(req, env)).status;
    },
    async drain() {
      let result;
      await worker.queue(
        {
          messages: [
            {
              body: queue[0],
              ack() {
                result = "ack";
              },
              retry() {
                result = "retry";
              },
            },
          ],
        },
        env,
      );
      return result;
    },
  };
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    const route = url.slice("https://api.github.com".length);
    calls.push(route);
    assert.equal(url, "https://api.github.com" + route);
    assert.equal(opts.redirect, "error");
    const auth = opts.headers.Authorization.slice(7);
    if (route.startsWith("/app")) {
      const [a, b, c] = auth.split(".");
      assert(
        verify(
          "sha256",
          Buffer.from(a + "." + b),
          keys.publicKey,
          Buffer.from(c, "base64url"),
        ),
      );
      const { iss, exp, iat } = JSON.parse(Buffer.from(b, "base64url"));
      assert.equal(iss, env.APP_ID);
      assert.equal(exp - iat, 360);
    } else assert.equal(auth, "synthetic");
    if (route === f.fail) throw Error("offline");
    switch (route) {
      case "/app":
        return Response.json({ id: f.app });
      case "/app/installations/" + env.INSTALLATION_ID + "/access_tokens":
        assert.deepEqual(JSON.parse(opts.body), {
          repository_ids: [repo.id],
          permissions: {
            metadata: "read",
            actions: "read",
            contents: "read",
            deployments: "write",
          },
        });
        return Response.json({ token: "synthetic" }, { status: 201 });
      case path:
        return Response.json(run);
      case path + "/attempts/1/jobs?per_page=100":
        return Response.json(jobs);
      case base + "/branches/main":
        return Response.json(branch);
      case base + "/contents/scripts/sync_pilot.py?ref=" + commit:
        return Response.json({
          type: "file",
          encoding: "base64",
          content: btoa(
            'SOURCE = "' + other + '"\nTARGET = "yororaji/pr-title-action"',
          ),
        });
      case callback: {
        assert.equal(opts.method, "POST");
        const report = JSON.parse(opts.body);
        assert.equal(report.environment_name, environment);
        reports.push(report);
        if (report.state && f.uncertain) throw Error("lost");
        if (!report.state && f.rerun) run.run_attempt = 2;
        break;
      }
      case "/installation/token":
        assert.equal(opts.method, "DELETE");
        break;
      default:
        throw Error("unexpected request");
    }
    return new Response(null, { status: 204 });
  });
  return f;
}

test("signed raw payload, concurrent consumers and replay", async (t) => {
  const f = fixture(t);
  assert.equal(await f.send({}, JSON.stringify(f.e, null, 2)), 202);
  assert.equal(await f.send(), 200);
  assert.equal(f.queue.length, 1);
  assert.equal(await f.send({ "x-github-delivery": crypto.randomUUID() }), 200);
  await Promise.all([f.drain(), f.drain()]);
  assert.equal(await f.send(), 200);
  await f.drain();
  assert.deepEqual(
    f.reports.map((x) => x.state),
    [undefined, "approved"],
  );
  assert.ok(f.calls.includes("/repos/yororaji/templates/actions/runs/42"));
  assert.ok(
    f.calls.includes(
      "/repos/yororaji/templates/actions/runs/42/deployment_protection_rule",
    ),
  );
  assert.equal(f.row().state, "done");
  assert.equal(f.calls.at(-1), "/installation/token");
});
for (const [label, change] of Object.entries({
  signature: (f) => (f.env.WEBHOOK_SECRET = crypto.randomUUID()),
  repo: (f) => f.e.repository.id++,
  owner: (f) => (f.e.repository.owner = { id: 1 }),
  missingOwner: (f) => delete f.e.repository.owner,
  wrongPolicy: (f) => (f.p.repository = ++f.e.repository.id),
  installation: (f) => f.e.installation.id++,
  missingApp: (f) => delete f.env.APP_ID,
  unsafeApp: (f) => (f.env.APP_ID = "9007199254740992"),
  invalidInstallation: (f) => (f.env.INSTALLATION_ID = "1.2e1"),
  environment: (f) => (f.e.environment = "other"),
  mismatch: (f) => (f.e.deployment.environment = pilot),
  missing: (f) => (f.e.deployment = null),
  expired: (f) => (f.e.deployment.created_at = new Date(0).toISOString()),
  action: (f) => (f.e.action = "created"),
  host: (f) =>
    (f.e.deployment_callback_url = f.e.deployment_callback_url.replace(
      ".com",
      ".com.invalid",
    )),
  otherOwnerCallback: (f) =>
    (f.e.deployment_callback_url = f.e.deployment_callback_url.replace(
      "/yororaji/",
      "/other-owner/",
    )),
  query: (f) => (f.e.deployment_callback_url += "?x"),
  traversal: (f) =>
    (f.e.deployment_callback_url = f.e.deployment_callback_url.replace(
      "/runs",
      "/x/../runs",
    )),
  unsafe: (f) =>
    (f.e.deployment_callback_url = f.e.deployment_callback_url.replace(
      "42",
      "9007199254740992",
    )),
  event: () => {},
})) {
  test("ignore " + label, async (t) => {
    const f = fixture(t);
    change(f);
    assert.ok(
      (await f.send(label === "event" ? { "x-github-event": "push" } : {})) >=
        400,
    );
    assert.equal(f.row(), undefined);
    assert.equal(f.calls.length, 0);
  });
}
for (const [label, change] of Object.entries({
  actor: (f) => (f.run.actor.id = "5"),
  triggering: (f) => f.run.triggering_actor.id++,
  headOwner: (f) => (f.run.head_repository.owner = { id: 1 }),
  fork: (f) => f.run.head_repository.id++,
  ref: (f) => (f.e.deployment.ref = "refs/tags/main"),
  sha: (f) => (f.e.deployment.sha = other),
  branch: (f) => (f.branch.protected = false),
  moved: (f) => (f.branch.commit.sha = other),
  disabled: (f) => (f.p.probe.enabled = false),
  workflow: (f) => f.run.workflow_id++,
  path: (f) => (f.run.path += "x"),
  event: (f) => (f.run.event = "push"),
  rerun: (f) => f.run.run_attempt++,
  changed: (f) => (f.rerun = true),
  failed: (f) => (f.jobs.jobs[0].conclusion = "failure"),
  attempt: (f) => f.jobs.jobs[0].run_attempt++,
  truncated: (f) => f.jobs.total_count++,
  untrusted: (f) => (f.p.probe.commit = other),
  expired: (f) => f.db.exec("UPDATE checks SET expires=1"),
  version: (f) => (f.p.version = "v2"),
})) {
  test("reject " + label, async (t) => {
    const f = fixture(t);
    if (!["expired", "version"].includes(label)) change(f);
    assert.equal(await f.send(), 202);
    if (["expired", "version"].includes(label)) change(f);
    await f.drain();
    assert.deepEqual(
      f.reports.filter((x) => x.state).map((x) => x.state),
      ["rejected"],
    );
  });
}
for (const mode of ["disabled", "source", "target", "enabled"]) {
  test("pilot " + mode, async (t) => {
    const f = fixture(t, true);
    f.p.pilot.enabled = mode !== "disabled";
    if (mode === "source") f.p.pilot.source = commit;
    if (mode === "target") f.p.pilot.target = "other";
    assert.equal(await f.send(), 202);
    await f.drain();
    assert.equal(
      f.row().decision,
      mode === "enabled" ? "approved" : "rejected",
    );
  });
}
test("run identity survives an owner login change", async (t) => {
  const f = fixture(t);
  assert.equal(await f.send(), 202);
  f.run.repository.full_name = f.run.head_repository.full_name =
    "renamed/templates";
  await f.drain();
  assert.equal(f.row().decision, "approved");
});

test("D1 unavailable", async (t) => {
  const f = fixture(t);
  f.env.DB = null;
  assert.equal(await f.send(), 503);
  assert.equal(f.queue.length, 0);
});
test("repair lost enqueue", async (t) => {
  const f = fixture(t);
  const checks = f.env.CHECKS;
  f.env.CHECKS = null;
  assert.equal(await f.send(), 503);
  f.env.CHECKS = checks;
  assert.equal(await f.send(), 202);
});
test("wrong App, wrong run, API failure and retry", async (t) => {
  const f = fixture(t);
  await f.send();
  f.app++;
  assert.equal(await f.drain(), "retry");
  f.app--;
  f.run.repository.owner = { id: 1 };
  assert.equal(await f.drain(), "retry");
  f.run.repository.owner = repo.owner;
  f.run.id++;
  assert.equal(await f.drain(), "retry");
  f.run.id--;
  f.fail = base + "/branches/main";
  assert.equal(await f.drain(), "retry");
  assert.equal(f.row().decision, null);
  f.fail = null;
  assert.equal(await f.drain(), "ack");
  assert.equal(f.row().decision, "approved");
});
test("uncertain final POST is never replayed", async (t) => {
  const f = fixture(t);
  f.uncertain = true;
  await f.send();
  assert.equal(await f.drain(), "retry");
  assert.equal(await f.send(), 200);
  await f.drain();
  assert.equal(f.row().state, "sending");
  assert.equal(f.reports.filter((x) => x.state).length, 1);
});
test("same delivery after failed lookup checks the live attempt again", async (t) => {
  const f = fixture(t);
  assert.equal(await f.send(), 202);
  f.fail = path;
  assert.equal(await f.drain(), "retry");
  assert.equal(f.reports.length, 0);
  const original = f.row().delivery;
  f.db.exec("UPDATE checks SET updated=updated-16000");
  f.run.run_attempt = 2;
  f.fail = null;
  assert.equal(await f.send(), 202);
  assert.equal(f.queue.length, 2);
  assert.equal(await f.drain(), "ack");
  assert.equal(f.row().delivery, original);
  assert.equal(f.row().tries, 2);
  assert.deepEqual(
    f.reports.map((r) => r.state),
    ["rejected"],
  );
});
test("enabling a policy cannot authorize an already queued delivery", async (t) => {
  const f = fixture(t, true);
  assert.equal(await f.send(), 202);
  f.p.pilot.enabled = true;
  await f.drain();
  assert.equal(f.row().decision, "rejected");
});

for (const binding of ["APP_ID", "INSTALLATION_ID"]) {
  test(
    "queued delivery cannot be approved after changing " + binding,
    async (t) => {
      const f = fixture(t);
      assert.equal(await f.send(), 202);
      f.env[binding] = "42";
      if (binding === "APP_ID") f.app = 42;
      assert.equal(await f.drain(), "ack");
      assert.equal(f.row().decision, "rejected");
      assert.equal(f.row().reason, "policy");
    },
  );
}

test("a pending delivery with a legacy policy digest cannot be approved", async (t) => {
  const f = fixture(t);
  assert.equal(await f.send(), 202);
  const legacy = JSON.stringify({ ...f.p, app: 13, installation: 12 });
  const digest = createHash("sha256").update(legacy).digest("base64");
  f.db.prepare("UPDATE checks SET digest=?").run(digest);
  assert.equal(await f.drain(), "ack");
  assert.equal(f.row().decision, "rejected");
  assert.equal(f.row().reason, "policy");
});
