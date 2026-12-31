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

# Wrangler owns versions, deployments, triggers and bindings.
resource "cloudflare_worker" "gate" {
  account_id = var.account_id
  name       = local.name
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [subdomain, observability, tags, logpush, tail_consumers]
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

output "wrangler" {
  value = {
    name               = cloudflare_worker.gate.name
    main               = "worker.mjs"
    compatibility_date = "2026-05-01"
    workers_dev        = true
    preview_urls       = false
    d1_databases = [{
      binding       = "DB"
      database_name = cloudflare_d1_database.audit.name
      database_id   = cloudflare_d1_database.audit.id
    }]
    queues = {
      producers = [{ binding = "CHECKS", queue = cloudflare_queue.checks.queue_name }]
      consumers = [{
        queue             = cloudflare_queue.checks.queue_name
        max_batch_size    = 1
        max_batch_timeout = 1
        max_retries       = 4
      }]
    }
  }
}
