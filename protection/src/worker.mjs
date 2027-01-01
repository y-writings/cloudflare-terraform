// @ts-check

/** @import { Branch, Check, Env, GitHub, HeaderPattern, Jobs, Policy, Repository, Run, ScriptFile, Webhook } from "./types.js" */

import { verified, client } from "./github.mjs";

const probe = "deployment-protection-probe";
const pilot = "templates-sync-pilot";
/** @param {unknown} value */
const sha = (value) =>
  typeof value === "string" && /^[a-f0-9]{40}$/.test(value);
/** @param {number} value */
const id = (value) => Number.isSafeInteger(value) && value > 0;
/** @param {unknown} ref */
const main = (ref) => ref === "main" || ref === "refs/heads/main";
/**
 * @param {Repository | null} object
 * @param {Policy} p
 */
const repo = (object, p) =>
  object?.id === p.repository && object.owner?.id === 96107941;
/**
 * @param {Env} env
 * @param {string} query
 * @param {...(number | string)} args
 */
const sql = (env, query, ...args) => env.DB.prepare(query).bind(...args);
/** @param {number} status */
const response = (status) => new Response(null, { status });
const ttl = 10 * 60 * 1000;

/** @param {string} value */
function bindingId(value) {
  const number = Number(value);
  if (!id(number) || String(number) !== value) throw Error("GitHub ID");
  return number;
}

/** @param {Env} env */
async function config(env) {
  const appId = bindingId(env.APP_ID);
  const installationId = bindingId(env.INSTALLATION_ID);
  /** @type {Policy} */
  const p = JSON.parse(env.POLICY);
  if (
    p.repository !== 1201016915 || // templates
    typeof p.version !== "string" ||
    !/^[a-zA-Z0-9_-]{1,64}$/.test(p.version)
  )
    throw Error("configuration");
  // A queued delivery belongs to both the policy and the receiving installation.
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(
      JSON.stringify([appId, installationId, env.POLICY]),
    ),
  );
  return {
    ...p,
    appId,
    installationId,
    digest: btoa(String.fromCharCode(...new Uint8Array(digest))),
  };
}

/**
 * @param {Request} req
 * @param {Env} env
 */
async function receive(req, env) {
  if (req.method !== "POST" || new URL(req.url).pathname !== "/github")
    return response(404);
  const delivery = req.headers.get("x-github-delivery");
  if (
    req.headers.get("x-github-event") !== "deployment_protection_rule" ||
    !(
      /** @type {HeaderPattern} */ (
        /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i
      ).test(delivery)
    )
  )
    return response(400);
  const length = Number(req.headers.get("content-length"));
  if (!Number.isInteger(length) || length < 1 || length > 131072)
    return response(413);
  const bytes = await req.arrayBuffer();
  if (
    bytes.byteLength !== length ||
    !(await verified(
      bytes,
      req.headers.get("x-hub-signature-256"),
      env.WEBHOOK_SECRET,
    ))
  )
    return response(401);
  const p = await config(env);
  /** @type {Webhook} */
  const e = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  const d = e.deployment;
  const name = e.environment;
  const run = Number(
    /^https:\/\/api\.github\.com\/repos\/yororaji\/templates\/actions\/runs\/([1-9]\d*)\/deployment_protection_rule$/.exec(
      e.deployment_callback_url,
    )?.[1],
  );
  if (
    e.action !== "requested" ||
    !repo(e.repository, p) ||
    e.installation?.id !== p.installationId ||
    ![probe, pilot].includes(name) ||
    !id(run) ||
    typeof e.deployment_callback_url !== "string" ||
    !id(d?.id) ||
    !sha(d.sha) ||
    d.environment !== name
  )
    return response(403);
  const issued = Date.parse(d.created_at);
  const now = Date.now();
  if (!Number.isFinite(issued) || issued > now + 30000 || issued + ttl <= now)
    return response(410);
  const invalid =
    e.event !== "workflow_dispatch" ||
    !main(d.ref) ||
    ("ref" in e && !main(e.ref)) ||
    ("sha" in e && e.sha !== d.sha) ||
    !!e.pull_requests?.length;
  const key = run + "/" + name;
  const row = await sql(
    env,
    `INSERT INTO checks
    (key,delivery,deployment,run,environment,sha,version,digest,received,expires,invalid,updated)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING key`,
    key,
    delivery,
    d.id,
    run,
    name,
    d.sha,
    p.version,
    p.digest,
    now,
    issued + ttl,
    +invalid,
    now,
  ).first();
  // A lost enqueue can be repaired by redelivering the same signed request.
  if (
    !row &&
    !(await sql(
      env,
      "UPDATE checks SET updated=? WHERE key=? AND deployment=? AND state='queued' AND updated<=? RETURNING key",
      now,
      key,
      d.id,
      now - 15000,
    ).first())
  )
    return response(200);
  try {
    await env.CHECKS.send(key);
  } catch (error) {
    await sql(
      env,
      "UPDATE checks SET updated=0 WHERE key=? AND state='queued'",
      key,
    ).run();
    throw error;
  }
  return response(202);
}

/**
 * @param {GitHub} api
 * @param {Policy & {digest: string}} p
 * @param {Check} j
 */
async function assess(api, p, j) {
  const rule = j.environment === probe ? p.probe : p.pilot;
  const path =
    ".github/workflows/" +
    j.environment +
    (j.environment === probe ? ".yml" : ".yaml");
  const base = "/actions/runs/" + j.run;
  const run = /** @type {Run} */ (await api.get(base));
  if (run.id !== j.run || !repo(run.repository, p)) throw Error("run identity");
  if (
    j.invalid ||
    j.version !== p.version ||
    j.digest !== p.digest ||
    rule?.enabled !== true
  )
    return "policy";
  if (
    !id(rule.actor) ||
    run.actor?.id !== rule.actor ||
    run.triggering_actor?.id !== rule.actor
  )
    return "actor";
  if (
    !id(rule.workflow) ||
    run.workflow_id !== rule.workflow ||
    run.path !== path
  )
    return "workflow";
  if (
    !repo(run.head_repository, p) ||
    run.head_branch !== "main" ||
    !sha(rule.commit) ||
    j.sha !== rule.commit ||
    run.head_sha !== j.sha
  )
    return "commit";
  if (
    run.event !== "workflow_dispatch" ||
    run.run_attempt !== 1 ||
    run.status !== "waiting" ||
    run.conclusion !== null
  )
    return "run";
  if (j.environment === pilot) {
    if (rule.target !== "yororaji/pr-title-action" || !sha(rule.source))
      return "pilot";
    const file = /** @type {ScriptFile} */ (
      await api.get("/contents/scripts/sync_pilot.py?ref=" + j.sha)
    );
    if (file.type !== "file" || file.encoding !== "base64") return "script";
    const lines = atob(file.content).split("\n");
    if (
      !lines.includes('SOURCE = "' + rule.source + '"') ||
      !lines.includes('TARGET = "' + rule.target + '"')
    )
      return "script";
  }
  const jobs = /** @type {Jobs} */ (
    await api.get(base + "/attempts/1/jobs?per_page=100")
  );
  const matches = jobs.jobs.filter((x) => x.name === "preflight");
  const job = matches[0];
  if (
    jobs.total_count !== jobs.jobs.length ||
    matches.length !== 1 ||
    job.run_id !== j.run ||
    job.run_attempt !== 1 ||
    job.head_sha !== j.sha ||
    job.status !== "completed" ||
    job.conclusion !== "success"
  )
    return "preflight";
  await api.report(
    j,
    "事前検査が成功しました。main と実行状態を再確認しています。",
  );
  const branch = /** @type {Branch} */ (await api.get("/branches/main"));
  if (
    branch.name !== "main" ||
    branch.protected !== true ||
    branch.commit?.sha !== j.sha
  )
    return "branch";
  const latest = /** @type {Run} */ (await api.get(base));
  if (
    latest.id !== j.run ||
    !repo(latest.repository, p) ||
    !repo(latest.head_repository, p) ||
    latest.status !== "waiting" ||
    latest.run_attempt !== 1 ||
    latest.head_sha !== j.sha
  )
    return "changed";
  return null;
}

/**
 * @param {Env} env
 * @param {string} key
 */
async function processCheck(env, key) {
  const p = await config(env);
  const now = Date.now();
  /** @type {Check | null} */
  const j = await sql(
    env,
    `UPDATE checks SET state='checking',lease=?,tries=tries+1,updated=?
    WHERE key=? AND (state='queued' OR (state='checking' AND lease<=?)) RETURNING *`,
    now + 60000,
    now,
    key,
    now,
  ).first();
  if (!j) {
    /** @type {{state: string} | null} */
    const row = await sql(
      env,
      "SELECT state FROM checks WHERE key=?",
      key,
    ).first();
    if (row?.state === "checking") throw Error("busy");
    return;
  }
  let api;
  try {
    api = await client(p, env.APP_KEY);
    let reason = Date.now() >= j.expires ? "expired" : await assess(api, p, j);
    // Reserve the final POST exactly once. A timeout leaves an uncertain result for manual reconciliation.
    const time = Date.now();
    if (time + 5000 >= j.expires) reason = "expired";
    const state = reason ? "rejected" : "approved";
    const reserved = await sql(
      env,
      `UPDATE checks SET state='sending',decision=?,reason=?,updated=?
      WHERE key=? AND state='checking' AND tries=? AND lease>? RETURNING key`,
      state,
      reason ?? "ok",
      time,
      key,
      j.tries,
      time,
    ).first();
    if (!reserved) throw Error("lease");
    if (!reason && Date.now() + 4000 >= j.expires) throw Error("expired");
    await api.report(
      j,
      reason
        ? "承認条件を満たしません (" + reason + ")"
        : "承認条件を確認しました。",
      state,
    );
    await sql(
      env,
      "UPDATE checks SET state='done',updated=? WHERE key=?",
      Date.now(),
      key,
    ).run();
  } catch (error) {
    await sql(
      env,
      `UPDATE checks SET state='queued',reason='error',updated=?
      WHERE key=? AND state='checking' AND tries=?`,
      Date.now(),
      key,
      j.tries,
    ).run();
    throw error;
  } finally {
    if (api)
      await api.revoke().catch(() => console.error("Token revocation failed"));
  }
}

export default /** @satisfies {ExportedHandler<Env, string>} */ ({
  async fetch(req, env) {
    try {
      return await receive(req, env);
    } catch {
      return response(503);
    }
  },
  async queue(batch, env) {
    for (const message of batch.messages) {
      try {
        await processCheck(env, message.body);
        message.ack();
      } catch {
        console.error("Check incomplete");
        message.retry({ delaySeconds: 65 });
      }
    }
  },
});
