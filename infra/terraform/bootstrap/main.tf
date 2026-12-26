# Run by hand, never in CI (infra/scripts/bootstrap_state.sh): the state bucket every root
# uses, and the identity .github/workflows/terraform.yml applies prod with.

data "scaleway_account_project" "this" {
  project_id = var.project_id
}

# --- State bucket --------------------------------------------------------------
# State holds every secret the stack has (GitHub App keys, database password, API keys).
# Private by default; versioning makes a corrupted or deleted state recoverable.

resource "scaleway_object_bucket" "state" {
  name       = var.state_bucket_name
  project_id = var.project_id
  region     = var.region

  versioning {
    enabled = true
  }

  lifecycle {
    prevent_destroy = true
  }
}

# --- Terraform CI identity -----------------------------------------------------

# IAM resources belong to the organisation; set it explicitly rather than relying on
# SCW_DEFAULT_ORGANIZATION_ID.
resource "scaleway_iam_application" "terraform" {
  organization_id = data.scaleway_account_project.this.organization_id
  name            = "osaid-review-terraform"
  description     = "Applies osaid-review prod from GitHub Actions (terraform.yml)."
}

resource "scaleway_iam_policy" "terraform" {
  organization_id = data.scaleway_account_project.this.organization_id
  name            = "osaid-review-terraform"
  description     = "Everything the prod root manages, plus the state bucket."
  application_id  = scaleway_iam_application.terraform.id

  rule {
    project_ids = [var.project_id]
    permission_set_names = [
      "ObjectStorageFullAccess",
      "ContainersFullAccess",
      "ContainerRegistryFullAccess",
      "ServerlessJobsFullAccess",
      "ServerlessSQLDatabaseFullAccess",
      "SecretManagerFullAccess",
      # Buys osaidprojects.org and keeps its DNS records (environments/prod/domain.tf).
      "DomainsDNSFullAccess",
      # The queue that starts the workers (modules/task_worker).
      "MessagingAndQueuingFullAccess",
      # The app's metrics source in Cockpit and the token that pushes to it (modules/service).
      "ObservabilityFullAccess",
    ]
  }

  # The runtime and ci IAM applications, their policies and keys are organisation resources.
  # IAMManager includes ProjectManager, which also covers reading the project.
  rule {
    organization_id      = data.scaleway_account_project.this.organization_id
    permission_set_names = ["IAMManager"]
  }
}

resource "scaleway_iam_api_key" "terraform" {
  application_id = scaleway_iam_application.terraform.id
  description    = "GitHub Actions terraform.yml (repo secrets TF_SCW_ACCESS_KEY / TF_SCW_SECRET_KEY)."
  # S3 requests, including the state backend, resolve buckets in this project.
  default_project_id = var.project_id
  expires_at         = var.terraform_key_expires_at

  lifecycle {
    create_before_destroy = true
  }
}
