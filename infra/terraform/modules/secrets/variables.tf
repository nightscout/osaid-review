variable "project_id" {
  description = "Project that owns the secrets."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "path" {
  description = "Secret Manager folder, e.g. /osaid-review-prod."
  type        = string
}

variable "names" {
  description = "Secret names (env var names). Kept separate from values because for_each keys cannot be sensitive."
  type        = list(string)
}

variable "values" {
  description = "Secret values keyed by name; must contain every entry of names."
  type        = map(string)
  sensitive   = true
}
