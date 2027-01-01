// @ts-check

/** @import { GitHub, HeaderPattern } from "./types.js" */

const encoder = new TextEncoder();
const rsa = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
/** @param {ArrayBuffer | Uint8Array} bytes */
const base64 = (bytes) =>
  btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
/** @param {unknown} value */
const encode = (value) => base64(encoder.encode(JSON.stringify(value)));

/**
 * @param {ArrayBuffer} raw
 * @param {string | null} signature
 * @param {string} secret
 */
export async function verified(raw, signature, secret) {
  if (
    !secret ||
    secret.length < 32 ||
    !(/** @type {HeaderPattern} */ (/^sha256=[a-f0-9]{64}$/).test(signature))
  )
    return false;
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  const mac = Uint8Array.from(
    /** @type {RegExpMatchArray} */ (signature.slice(7).match(/../g)),
    (hex) => parseInt(hex, 16),
  );
  return crypto.subtle.verify("HMAC", key, mac, raw);
}

/**
 * @param {string} token
 * @param {string} path
 * @param {object} [body]
 * @param {number} [expected]
 * @param {string} [method]
 * @returns {Promise<unknown>}
 */
async function request(token, path, body, expected = 200, method) {
  const response = await fetch("https://api.github.com" + path, {
    redirect: "error",
    signal: AbortSignal.timeout(4000),
    headers: {
      Authorization: "Bearer " + token,
      "User-Agent": "templates-deployment-protection",
      "X-GitHub-Api-Version": "2022-11-28",
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
    },
    method: method ?? (body ? "POST" : "GET"),
    body: JSON.stringify(body),
  });
  if (response.status !== expected) throw Error("GitHub API");
  if (expected !== 204) return response.json();
}

/**
 * @param {{appId: number, installationId: number, repository: number}} config
 * @param {string} pem
 * @returns {Promise<GitHub>}
 */
export async function client(config, pem) {
  const der = Uint8Array.from(
    atob(pem.replace(/-----(BEGIN|END) PRIVATE KEY-----|\s/g, "")),
    (c) => c.charCodeAt(0),
  );
  const key = await crypto.subtle.importKey("pkcs8", der, rsa, false, ["sign"]);
  const now = Math.floor(Date.now() / 1000);
  const data =
    encode({ alg: "RS256", typ: "JWT" }) +
    "." +
    encode({ iat: now - 60, exp: now + 300, iss: String(config.appId) });
  const jwt =
    data +
    "." +
    base64(await crypto.subtle.sign(rsa, key, encoder.encode(data)));
  if (
    /** @type {{id: number}} */ (await request(jwt, "/app")).id !== config.appId
  )
    throw Error("App");
  const permissions = {
    actions: "read",
    contents: "read",
    deployments: "write",
    metadata: "read",
  };
  const { token } = /** @type {{token?: unknown}} */ (
    await request(
      jwt,
      "/app/installations/" + config.installationId + "/access_tokens",
      {
        repository_ids: [config.repository],
        permissions,
      },
      201,
    )
  );
  if (!token || typeof token !== "string") throw Error("token");
  return {
    get: (path) => request(token, "/repos/yororaji/templates" + path),
    report: (job, comment, state) =>
      request(
        token,
        "/repos/yororaji/templates/actions/runs/" +
          job.run +
          "/deployment_protection_rule",
        { environment_name: job.environment, comment, state },
        204,
      ),
    revoke: () =>
      request(token, "/installation/token", undefined, 204, "DELETE"),
  };
}
