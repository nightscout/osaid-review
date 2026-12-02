variable "name" {
  description = "Database name."
  type        = string
}

variable "project_id" {
  description = "Project that owns the database."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "min_cpu" {
  description = "Minimum vCPU. 0 lets the database scale to zero (cold start of a few seconds)."
  type        = number
  default     = 0
}

variable "max_cpu" {
  description = "Maximum vCPU; caps cost."
  type        = number
  default     = 2
}

variable "application_id" {
  description = "IAM application used as the database user."
  type        = string
}

variable "secret_key" {
  description = "API secret key of application_id, used as the database password."
  type        = string
  sensitive   = true
}
