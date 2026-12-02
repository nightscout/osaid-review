variable "name" {
  description = "Container, container namespace and registry namespace name (registry names are unique per region)."
  type        = string
}

variable "project_id" {
  description = "Project that owns the registry and container."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "bootstrap_image" {
  description = "Placeholder image for the first apply, before deploy.yml has pushed a real one. Ignored afterwards. Must listen on 8080, or the container ends in status error."
  type        = string
  default     = "docker.io/nginxinc/nginx-unprivileged:alpine"
}

variable "memory_limit" {
  description = "Memory in MB."
  type        = number
}

variable "cpu_limit" {
  description = "CPU in mvCPU (1000 = 1 vCPU)."
  type        = number
}

variable "local_storage_limit" {
  description = "Ephemeral disk in MB: autofill work folders (a pull request's code) and the claude command's files."
  type        = number
}

variable "min_scale" {
  description = "Minimum instances. 0 scales to zero when idle (cold start on the next request)."
  type        = number
}

variable "max_scale" {
  description = "Maximum instances."
  type        = number
}

variable "timeout" {
  description = "Request timeout in seconds. Keep at or below GUNICORN_TIMEOUT."
  type        = number
}

variable "max_concurrency" {
  description = "Concurrent requests per instance before scaling out. Match WEB_CONCURRENCY x GUNICORN_THREADS."
  type        = number
}

variable "environment_variables" {
  description = "Plain environment variables."
  type        = map(string)
  default     = {}
}

variable "secret_environment_variables" {
  description = "Secret environment variables (encrypted at rest by Scaleway; still stored in Terraform state)."
  type        = map(string)
  default     = {}
  sensitive   = true
}

variable "custom_domain" {
  description = "FQDN to bind. Its CNAME must already point at the container domain. Empty skips the binding."
  type        = string
  default     = ""
}
