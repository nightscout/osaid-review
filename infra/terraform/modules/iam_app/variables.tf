variable "name" {
  description = "IAM application and policy name."
  type        = string
}

variable "organization_id" {
  description = "Organisation that owns the application and policy."
  type        = string
}

variable "description" {
  description = "Shown on the application, policy and API key."
  type        = string
  default     = ""
}

variable "default_project_id" {
  description = "Default project the API key operates against (required for S3/Object Storage requests)."
  type        = string
  default     = null
}

variable "rules" {
  description = "Permission rules. Each rule sets either project_ids or organization_id scope."
  type = list(object({
    project_ids          = optional(list(string))
    organization_id      = optional(string)
    permission_set_names = list(string)
  }))
}
