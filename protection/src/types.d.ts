export interface Env {
  DB: D1Database;
  CHECKS: Queue<string>;
  APP_ID: string;
  INSTALLATION_ID: string;
  APP_KEY: string;
  WEBHOOK_SECRET: string;
  POLICY: string;
}

// These anchored patterns reject a missing header (RegExp coerces null to "null").
export type HeaderPattern = RegExp & {
  test(value: string | null): value is string;
};

interface Rule {
  enabled: boolean;
  actor: number;
  workflow: number;
  commit: string;
  target?: string;
  source?: string;
}

export interface Policy {
  repository: number;
  version: string;
  probe?: Rule;
  pilot?: Rule;
}

// Columns used from UPDATE ... RETURNING * in the queue consumer.
export interface Check {
  run: number;
  environment: string;
  sha: string;
  version: string;
  digest: string;
  invalid: number;
  expires: number;
  tries: number;
}

export interface GitHub {
  get(path: string): Promise<unknown>;
  report(
    job: Pick<Check, "run" | "environment">,
    comment: string,
    state?: "approved" | "rejected",
  ): Promise<unknown>;
  revoke(): Promise<unknown>;
}

// Expected fields read from GitHub, not runtime validation of incoming JSON.
type Identity = { id: number };
export type Repository = Identity & { owner?: Identity };

export interface Webhook {
  action: string;
  repository: Repository;
  installation?: Identity;
  environment: string;
  deployment_callback_url: string;
  deployment: Identity & {
    sha: string;
    ref: string;
    environment: string;
    created_at: string;
  };
  event?: string;
  ref?: string;
  sha?: string;
  pull_requests?: unknown[];
}

export interface Run {
  id: number;
  repository: Repository;
  head_repository: Repository | null;
  head_branch: string | null;
  head_sha: string;
  actor?: Identity | null;
  triggering_actor?: Identity | null;
  workflow_id: number;
  path: string;
  event: string;
  run_attempt: number;
  status: string;
  conclusion: string | null;
}

export interface Jobs {
  total_count: number;
  jobs: {
    name: string;
    run_id: number;
    run_attempt: number;
    head_sha: string;
    status: string;
    conclusion: string | null;
  }[];
}

export interface Branch {
  name: string;
  protected: boolean;
  commit: { sha: string };
}

export interface ScriptFile {
  type: string;
  encoding: string;
  content: string;
}
