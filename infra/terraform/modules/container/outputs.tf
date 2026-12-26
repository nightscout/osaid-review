output "container_id" {
  value = scaleway_container.this.id
}

output "namespace_id" {
  value = scaleway_container_namespace.main.id
}

output "domain_name" {
  value = trimprefix(scaleway_container.this.public_endpoint, "https://")
}

output "url" {
  value = scaleway_container.this.public_endpoint
}

output "registry_endpoint" {
  value = scaleway_registry_namespace.main.endpoint
}

output "custom_domain_url" {
  value = length(scaleway_container_domain.this) > 0 ? "https://${scaleway_container_domain.this[0].hostname}" : ""
}
