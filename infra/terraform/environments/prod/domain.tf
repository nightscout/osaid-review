# osaidprojects.org, bought and hosted by Scaleway (Domains and DNS), and the app's name in it,
# review.osaidprojects.org. docs/deployment.md, "The domain".
#
# Nothing is bought until the repository secret TF_DOMAIN_OWNER_CONTACT holds the registrant
# (JSON, see var.domain_owner_contact). The registrant is personal data: it is never in this
# repository, only in that secret and in the (private) state. Once bought, the registration
# cannot be destroyed by Terraform (prevent_destroy), and its contact is changed in the
# Scaleway console, not here (ignore_changes). The state marks its contacts sensitive.

locals {
  domain_zone   = "osaidprojects.org"
  domain_record = "review"
  app_host      = "${local.domain_record}.${local.domain_zone}"

  register_domain = nonsensitive(trimspace(var.domain_owner_contact) != "")
  domain_owner    = local.register_domain ? jsondecode(var.domain_owner_contact) : null
}

resource "scaleway_domain_registration" "this" {
  count = local.register_domain ? 1 : 0

  domain_names      = [local.domain_zone]
  duration_in_years = 1
  auto_renew        = true
  project_id        = var.project_id

  dynamic "owner_contact" {
    for_each = local.domain_owner == null ? [] : [local.domain_owner]
    content {
      legal_form     = owner_contact.value.legal_form
      firstname      = owner_contact.value.firstname
      lastname       = owner_contact.value.lastname
      company_name   = try(owner_contact.value.company_name, null)
      email          = owner_contact.value.email
      phone_number   = owner_contact.value.phone_number
      address_line_1 = owner_contact.value.address_line_1
      address_line_2 = try(owner_contact.value.address_line_2, null)
      city           = owner_contact.value.city
      state          = try(owner_contact.value.state, null)
      zip            = owner_contact.value.zip
      country        = owner_contact.value.country
      lang           = try(owner_contact.value.lang, "en_US")
      # Not published in WHOIS unless the secret says so.
      whois_opt_in = try(owner_contact.value.whois_opt_in, false)
    }
  }

  # After the purchase, the contact is changed in the Scaleway console, and renewal is
  # auto_renew's: the API reports no duration, and a change to it must never buy another year.
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [owner_contact, duration_in_years]
  }
}

# Registering the domain creates its DNS zone in this project. The app's name points at the
# container; binding it (bind_custom_domain) waits until this resolves.
resource "scaleway_domain_record" "app" {
  count = local.register_domain ? 1 : 0

  dns_zone = local.domain_zone
  name     = local.domain_record
  type     = "CNAME"
  data     = "${module.service.container_domain_name}."
  ttl      = 300

  depends_on = [scaleway_domain_registration.this]
}
