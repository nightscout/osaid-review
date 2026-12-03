# A Serverless Job definition that runs the app image with the container's environment. It has
# no schedule: deploy.yml starts it once per deploy to migrate (deploy/entrypoint.sh migrate),
# and an operator can start it for any management command (docs/deployment.md). deploy.yml
# points image_uri at each new image, so Terraform ignores it after creation.

resource "scaleway_job_definition" "this" {
  name                   = var.name
  description            = var.description
  cpu_limit              = var.cpu_limit
  memory_limit           = var.memory_limit
  local_storage_capacity = var.local_storage_capacity
  timeout                = var.timeout
  image_uri              = var.bootstrap_image
  startup_command        = var.command
  env                    = var.environment_variables

  # What Scaleway reports when none is given; said here so plans do not show it as a change.
  retry_policy {
    max_retries = 0
  }

  dynamic "secret_reference" {
    for_each = var.secret_ids
    content {
      secret_id      = secret_reference.value
      secret_version = "latest"
      environment    = secret_reference.key
    }
  }

  region     = var.region
  project_id = var.project_id

  lifecycle {
    ignore_changes = [image_uri]
  }
}
