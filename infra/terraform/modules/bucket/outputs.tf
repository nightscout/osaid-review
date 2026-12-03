output "name" {
  value = scaleway_object_bucket.this.name
}

output "endpoint" {
  value = "https://s3.${var.region}.scw.cloud"
}

output "region" {
  value = var.region
}
