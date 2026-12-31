mock_provider "cloudflare" {}

variables {
  account_id = "00000000000000000000000000000000"
}

run "worker_bindings" {
  command = plan
  assert {
    condition = (
      output.wrangler.d1_databases[0].binding == "DB" &&
      output.wrangler.d1_databases[0].database_name == cloudflare_d1_database.audit.name &&
      output.wrangler.queues.producers[0].binding == "CHECKS" &&
      output.wrangler.queues.producers[0].queue == cloudflare_queue.checks.queue_name &&
      output.wrangler.queues.consumers[0].queue == cloudflare_queue.checks.queue_name &&
      output.wrangler.queues.consumers[0].max_batch_size == 1 &&
      fileexists("../${output.wrangler.main}")
    )
    error_message = "Worker のエントリーポイントと D1、Queue の接続を確認してください。"
  }
}
