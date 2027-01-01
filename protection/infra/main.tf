terraform {
  required_version = "= 1.15.7"
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "= 5.30.0"
    }
  }
}

variable "account_id" {
  type = string
}

locals {
  name = "templates-deployment-protection"
}

resource "cloudflare_worker" "gate" {
  account_id = var.account_id
  name       = local.name
  subdomain = {
    enabled          = true
    previews_enabled = false
  }
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [observability, tags, logpush, tail_consumers]
  }
}

resource "cloudflare_d1_database" "audit" {
  account_id = var.account_id
  name       = "${local.name}-audit"
  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_queue" "checks" {
  account_id = var.account_id
  queue_name = "${local.name}-checks"
  lifecycle {
    prevent_destroy = true
  }
}

variable "app_id" {
  type     = number
  nullable = false

  validation {
    condition     = var.app_id > 0 && var.app_id <= 9007199254740991 && floor(var.app_id) == var.app_id
    error_message = "Expected a positive safe integer for app_id."
  }
}

variable "installation_id" {
  type     = number
  nullable = false

  validation {
    condition     = var.installation_id > 0 && var.installation_id <= 9007199254740991 && floor(var.installation_id) == var.installation_id
    error_message = "Expected a positive safe integer for installation_id."
  }
}

variable "app_key" {
  type      = string
  sensitive = true
  nullable  = false

  validation {
    condition     = trimspace(var.app_key) != ""
    error_message = "A non-empty app_key is required."
  }
}

variable "webhook_secret" {
  type      = string
  sensitive = true
  nullable  = false

  validation {
    condition     = trimspace(var.webhook_secret) != ""
    error_message = "A non-empty webhook_secret is required."
  }
}

variable "policy" {
  type      = string
  sensitive = true
  nullable  = false

  validation {
    condition     = trimspace(var.policy) != ""
    error_message = "A non-empty policy is required."
  }
}

resource "cloudflare_worker_version" "gate" {
  account_id         = var.account_id
  worker_id          = cloudflare_worker.gate.id
  deploy             = true
  compatibility_date = "2026-05-01"
  main_module        = "worker.mjs"
  modules = [for filename in ["worker.mjs", "github.mjs"] : {
    name           = filename
    content_type   = "application/javascript+module"
    content_base64 = filebase64("${path.module}/../src/${filename}")
  }]
  bindings = [
    { name = "DB", type = "d1", id = cloudflare_d1_database.audit.id },
    { name = "CHECKS", type = "queue", queue_name = cloudflare_queue.checks.queue_name },
    { name = "APP_KEY", type = "secret_text", text = var.app_key },
    { name = "WEBHOOK_SECRET", type = "secret_text", text = var.webhook_secret },
    { name = "POLICY", type = "secret_text", text = var.policy },
    { name = "APP_ID", type = "plain_text", text = tostring(var.app_id) },
    { name = "INSTALLATION_ID", type = "plain_text", text = tostring(var.installation_id) },
  ]
  lifecycle {
    create_before_destroy = true
  }
}

resource "cloudflare_queue_consumer" "checks" {
  depends_on  = [cloudflare_worker_version.gate]
  account_id  = var.account_id
  queue_id    = cloudflare_queue.checks.id
  type        = "worker"
  script_name = cloudflare_worker.gate.name
  settings = {
    batch_size       = 1
    max_wait_time_ms = 1000
    max_retries      = 4
  }
  lifecycle {
    prevent_destroy = true
  }
}
