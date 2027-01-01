mock_provider "cloudflare" {
  mock_resource "cloudflare_worker" {
    override_during = plan
    defaults        = { id = "mock-worker" }
  }
  mock_resource "cloudflare_d1_database" {
    override_during = plan
    defaults        = { id = "mock-db" }
  }
  mock_resource "cloudflare_queue" {
    override_during = plan
    defaults        = { id = "mock-queue" }
  }
}

variables {
  account_id      = "00000000000000000000000000000000"
  app_id          = 13
  installation_id = 12
  app_key         = "synthetic-key"
  webhook_secret  = "synthetic-webhook"
  policy          = "synthetic-policy"
}

run "worker_bindings" {
  command = plan
  assert {
    condition = (
      cloudflare_worker.gate.subdomain.enabled &&
      !cloudflare_worker.gate.subdomain.previews_enabled &&
      cloudflare_worker_version.gate.worker_id == "mock-worker" &&
      cloudflare_worker_version.gate.deploy &&
      cloudflare_worker_version.gate.main_module == "worker.mjs" &&
      cloudflare_worker_version.gate.compatibility_date == "2026-05-01" &&
      toset([for m in cloudflare_worker_version.gate.modules : m.name]) == toset(["worker.mjs", "github.mjs"]) &&
      alltrue([for m in cloudflare_worker_version.gate.modules :
        m.content_type == "application/javascript+module" && m.content_base64 == filebase64("../src/${m.name}")
      ])
    )
    error_message = "Expected both ES modules on the public Worker without preview URLs."
  }
  assert {
    condition = (
      cloudflare_worker_version.gate.bindings[0].name == "DB" &&
      cloudflare_worker_version.gate.bindings[0].type == "d1" &&
      cloudflare_worker_version.gate.bindings[0].id == "mock-db" &&
      cloudflare_worker_version.gate.bindings[1].name == "CHECKS" &&
      cloudflare_worker_version.gate.bindings[1].type == "queue" &&
      cloudflare_worker_version.gate.bindings[1].queue_name == cloudflare_queue.checks.queue_name &&
      length(cloudflare_worker_version.gate.bindings) == 7 &&
      alltrue([for i, name in ["APP_ID", "INSTALLATION_ID"] :
        cloudflare_worker_version.gate.bindings[i + 5].type == "plain_text" &&
        cloudflare_worker_version.gate.bindings[i + 5].name == name &&
        cloudflare_worker_version.gate.bindings[i + 5].text == ["13", "12"][i]
      ]) &&
      alltrue([for i, name in ["APP_KEY", "WEBHOOK_SECRET", "POLICY"] :
        cloudflare_worker_version.gate.bindings[i + 2].type == "secret_text" &&
        cloudflare_worker_version.gate.bindings[i + 2].name == name &&
        cloudflare_worker_version.gate.bindings[i + 2].text == [var.app_key, var.webhook_secret, var.policy][i]
      ])
    )
    error_message = "Expected D1, Queue, three secrets and two plain text GitHub IDs."
  }
  assert {
    condition = (
      cloudflare_queue_consumer.checks.queue_id == "mock-queue" &&
      cloudflare_queue_consumer.checks.script_name == cloudflare_worker.gate.name &&
      cloudflare_queue_consumer.checks.type == "worker" &&
      cloudflare_queue_consumer.checks.settings.batch_size == 1 &&
      cloudflare_queue_consumer.checks.settings.max_wait_time_ms == 1000 &&
      cloudflare_queue_consumer.checks.settings.max_retries == 4
    )
    error_message = "Expected the same consumer delivery and retry settings."
  }
}

run "empty_secret" {
  command = plan
  variables {
    app_key        = " "
    webhook_secret = ""
    policy         = ""
  }
  expect_failures = [var.app_key, var.webhook_secret, var.policy]
}

run "invalid_github_ids" {
  command = plan
  variables {
    app_id          = 9007199254740992
    installation_id = 1.5
  }
  expect_failures = [var.app_id, var.installation_id]
}
