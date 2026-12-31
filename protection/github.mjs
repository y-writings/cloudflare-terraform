const encoder = new TextEncoder();
const rsa = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
const base64 = (bytes) =>
  btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
const encode = (value) => base64(encoder.encode(JSON.stringify(value)));

export async function verified(raw, signature, secret) {
  if (!secret || secret.length < 32 || !/^sha256=[a-f0-9]{64}$/.test(signature))
    return false;
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  const mac = Uint8Array.from(signature.slice(7).match(/../g), (hex) =>
    parseInt(hex, 16),
  );
  return crypto.subtle.verify("HMAC", key, mac, raw);
}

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

export async function client(policy, pem) {
  const der = Uint8Array.from(
    atob(pem.replace(/-----(BEGIN|END) PRIVATE KEY-----|\s/g, "")),
    (c) => c.charCodeAt(0),
  );
  const key = await crypto.subtle.importKey("pkcs8", der, rsa, false, ["sign"]);
  const now = Math.floor(Date.now() / 1000);
  const data =
    encode({ alg: "RS256", typ: "JWT" }) +
    "." +
    encode({ iat: now - 60, exp: now + 300, iss: String(policy.app) });
  const jwt =
    data +
    "." +
    base64(await crypto.subtle.sign(rsa, key, encoder.encode(data)));
  if ((await request(jwt, "/app")).id !== policy.app) throw Error("App");
  const permissions = {
    actions: "read",
    contents: "read",
    deployments: "write",
    metadata: "read",
  };
  const { token } = await request(
    jwt,
    "/app/installations/" + policy.installation + "/access_tokens",
    {
      repository_ids: [policy.repository],
      permissions,
    },
    201,
  );
  if (!token || typeof token !== "string") throw Error("token");
  return {
    get: (path) => request(token, "/repos/y-writings/templates" + path),
    report: (job, comment, state) =>
      request(
        token,
        "/repos/y-writings/templates/actions/runs/" +
          job.run +
          "/deployment_protection_rule",
        { environment_name: job.environment, comment, state },
        204,
      ),
    revoke: () =>
      request(token, "/installation/token", undefined, 204, "DELETE"),
  };
}
