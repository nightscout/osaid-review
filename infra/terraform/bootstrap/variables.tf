variable "project_id" {
  description = "Scaleway project that holds the state bucket and the prod environment."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "state_bucket_name" {
  description = "Terraform state bucket (globally unique in the region). backend.tf in every root names it too."
  type        = string
  default     = "osaid-review-tfstate"
}

variable "terraform_key_expires_at" {
  description = "RFC 3339 expiry of the CI Terraform key, or null for none. Changing it replaces the key: rerun bootstrap_state.sh apply."
  type        = string
  default     = null
}
