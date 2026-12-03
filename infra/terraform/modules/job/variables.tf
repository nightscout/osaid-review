variable "name" {
  description = "Job definition name."
  type        = string
}

variable "description" {
  description = "Job definition description."
  type        = string
  default     = ""
}

variable "project_id" {
  description = "Project that owns the job."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "bootstrap_image" {
  description = "Placeholder image for the first apply, before deploy.yml has pushed a real one. Ignored afterwards."
  type        = string
  default     = "docker.io/library/busybox:latest"
}

variable "command" {
  description = "Command the job runs, replacing the image entrypoint."
  type        = list(string)
}

variable "environment_variables" {
  description = "Plain environment variables (the container's)."
  type        = map(string)
  default     = {}
}

variable "secret_ids" {
  description = "Secret Manager secret IDs keyed by the env var they populate."
  type        = map(string)
  default     = {}
}

variable "cpu_limit" {
  description = "mvCPU."
  type        = number
  default     = 560
}

variable "memory_limit" {
  description = "MB."
  type        = number
  default     = 1024
}

variable "local_storage_capacity" {
  description = "Local storage in MiB."
  type        = number
  default     = 1000
}

variable "timeout" {
  description = "Go duration string (e.g. '15m')."
  type        = string
  default     = "15m"
}

variable "cron_schedule" {
  description = "Run on this schedule (crontab, in cron_timezone). Empty: only when started."
  type        = string
  default     = ""
}

variable "cron_timezone" {
  description = "The time zone of cron_schedule."
  type        = string
  default     = "Etc/UTC"
}
