variable "name" {
  description = "The worker container's name, which deploy.yml finds it by. Also prefixes the queue and its credentials."
  type        = string
}

variable "project_id" {
  description = "Project that owns the queue and the container."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "namespace_id" {
  description = "Container namespace of the web container."
  type        = string
}

variable "image" {
  description = "Image the worker is created with. Ignored afterwards: deploy.yml updates it."
  type        = string
}

variable "timeout" {
  description = "Request timeout in seconds, which every session started in a request has to end within. Also TASK_TIMEOUT_SECONDS and GUNICORN_TIMEOUT."
  type        = number
}

variable "cpu_limit" {
  description = "CPU of one worker in mvCPU."
  type        = number
}

variable "memory_limit" {
  description = "Memory of one worker in MB."
  type        = number
}

variable "local_storage_limit" {
  description = "Ephemeral disk of one worker in MB: the pull request's code, unpacked."
  type        = number
}

variable "max_scale" {
  description = "Most workers at once. A Scaleway Queues trigger hands out at most 10 messages at a time, so more than 10 are never used."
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
