# The worker containers: a queue whose messages start a private container through a trigger
# (webapp/tasks/worker.py). A message carries nothing; what is to be done is in the database.

# Queues is switched on per project and region, and this environment has the project to itself.
resource "scaleway_mnq_sqs" "this" {
  project_id = var.project_id
  region     = var.region
}

# --- Credentials: one per role ------------------------------------------------

# Creating the queue needs manage rights; only Terraform uses these.
resource "scaleway_mnq_sqs_credentials" "manage" {
  name       = "${var.name}-terraform"
  project_id = var.project_id
  region     = var.region

  permissions {
    can_manage  = true
    can_publish = false
    can_receive = false
  }

  depends_on = [scaleway_mnq_sqs.this]
}

# The app sends the messages (TASKS_WAKE_*).
resource "scaleway_mnq_sqs_credentials" "publish" {
  name       = "${var.name}-publish"
  project_id = var.project_id
  region     = var.region

  permissions {
    can_manage  = false
    can_publish = true
    can_receive = false
  }

  depends_on = [scaleway_mnq_sqs.this]
}

# The trigger reads them.
resource "scaleway_mnq_sqs_credentials" "receive" {
  name       = "${var.name}-receive"
  project_id = var.project_id
  region     = var.region

  permissions {
    can_manage  = false
    can_publish = false
    can_receive = true
  }

  depends_on = [scaleway_mnq_sqs.this]
}

# --- Queue --------------------------------------------------------------------

resource "scaleway_mnq_sqs_queue" "this" {
  name         = "${var.name}-tasks"
  project_id   = var.project_id
  region       = var.region
  sqs_endpoint = scaleway_mnq_sqs.this.endpoint
  access_key   = scaleway_mnq_sqs_credentials.manage.access_key
  secret_key   = scaleway_mnq_sqs_credentials.manage.secret_key

  # A session that waited an hour has failed (tasks.runner.WAITS_AT_MOST), so an older message has
  # nothing left to start.
  message_max_age = 3600
  # Longer than a worker's request, so a message does not come back while it is being worked on.
  visibility_timeout_seconds = var.timeout + 60
}

# --- Worker container ----------------------------------------------------------

resource "scaleway_container" "this" {
  name         = var.name
  description  = "Runs autofills and agentic reviews, started by the ${scaleway_mnq_sqs_queue.this.name} queue."
  namespace_id = var.namespace_id

  image     = var.image
  args      = ["worker"] # deploy/entrypoint.sh
  port      = 8080
  cpu_limit = var.cpu_limit
  # The API counts in SI units, as modules/container says
  memory_limit_bytes        = var.memory_limit * 1000000
  local_storage_limit_bytes = var.local_storage_limit * 1000000
  min_scale                 = 0
  max_scale                 = var.max_scale
  timeout                   = var.timeout
  privacy                   = "private"
  protocol                  = "http1"
  https_connections_only    = true

  # One session to a container: the next message starts another
  scaling_option {
    concurrent_requests_threshold = 1
  }

  environment_variables        = var.environment_variables
  secret_environment_variables = var.secret_environment_variables

  lifecycle {
    # deploy.yml updates the image on each deploy.
    ignore_changes = [image]
  }
}

resource "scaleway_container_trigger" "this" {
  name         = "${var.name}-tasks"
  description  = "Starts a worker for each message."
  container_id = scaleway_container.this.id
  region       = var.region

  sqs {
    endpoint   = scaleway_mnq_sqs.this.endpoint
    queue_url  = scaleway_mnq_sqs_queue.this.url
    access_key = scaleway_mnq_sqs_credentials.receive.access_key
    secret_key = scaleway_mnq_sqs_credentials.receive.secret_key
    project_id = var.project_id
    region     = var.region
  }

  destination_config {
    http_method = "post"
    http_path   = "/_worker/run"
  }

  lifecycle {
    # Scaleway does not return these, so every plan would replace the trigger.
    ignore_changes = [sqs[0].project_id, sqs[0].region]
  }
}
