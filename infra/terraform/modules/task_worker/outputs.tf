output "queue_url" {
  value = scaleway_mnq_sqs_queue.this.url
}

output "sqs_endpoint" {
  value = scaleway_mnq_sqs.this.endpoint
}

output "publish_access_key" {
  value     = scaleway_mnq_sqs_credentials.publish.access_key
  sensitive = true
}

output "publish_secret_key" {
  value     = scaleway_mnq_sqs_credentials.publish.secret_key
  sensitive = true
}
