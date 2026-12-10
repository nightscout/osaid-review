from django.contrib.admin.apps import AdminConfig as DjangoAdminConfig
from django.contrib.auth.apps import AuthConfig as DjangoAuthConfig


class AdminConfig(DjangoAdminConfig):
    """Django's admin, with osaid-review's site in place of the default one."""

    default_site = "osaid_review.adminsite.AdminSite"


class AuthConfig(DjangoAuthConfig):
    """Django's users and groups, under the name the admin's pages and breadcrumbs show."""

    verbose_name = "People and access"
