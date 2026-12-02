# Registry namespace, Serverless Container, and the optional custom domain.
# deploy.yml owns the live image: Terraform sets one only when it creates the container.

resource "scaleway_registry_namespace" "main" {
  name        = var.name
  description = "Container images for ${var.name}."
  region      = var.region
  project_id  = var.project_id
  is_public   = false
}

resource "scaleway_container_namespace" "main" {
  name        = var.name
  description = "Container namespace for ${var.name}."
  region      = var.region
  project_id  = var.project_id
}

resource "scaleway_container" "this" {
  name         = var.name
  description  = "osaid-review Django app (deploy/Dockerfile)."
  namespace_id = scaleway_container_namespace.main.id

  image     = var.bootstrap_image
  port      = 8080
  cpu_limit = var.cpu_limit
  # The API counts in SI units: 2048 MB is 2 048 000 000 bytes (as memory_limit did)
  memory_limit_bytes        = var.memory_limit * 1000000
  local_storage_limit_bytes = var.local_storage_limit * 1000000
  min_scale                 = var.min_scale
  max_scale                 = var.max_scale
  timeout                   = var.timeout
  privacy                   = "public"
  protocol                  = "http1"
  https_connections_only    = true

  scaling_option {
    concurrent_requests_threshold = var.max_concurrency
  }

  environment_variables        = var.environment_variables
  secret_environment_variables = var.secret_environment_variables

  lifecycle {
    # deploy.yml updates the image on each deploy.
    ignore_changes = [image]
  }
}

# The CNAME for var.custom_domain must already resolve to the container's domain_name at
# apply time: Scaleway validates it to issue the certificate.
resource "scaleway_container_domain" "this" {
  count        = var.custom_domain != "" ? 1 : 0
  container_id = scaleway_container.this.id
  hostname     = var.custom_domain
}
