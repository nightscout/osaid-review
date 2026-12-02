variable "name" {
  description = "Bucket name (globally unique in the region)."
  type        = string
}

variable "project_id" {
  description = "Project that owns the bucket."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "runtime_application_id" {
  description = "IAM application the app runs as; granted object access by the bucket policy."
  type        = string
}

variable "admin_principals" {
  description = "Bucket policy admins, e.g. [\"application_id:<terraform app>\", \"user_id:<operator>\"]. Must include whoever runs Terraform. Empty disables the bucket policy."
  type        = list(string)
  default     = []
}
