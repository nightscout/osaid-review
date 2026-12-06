from django.conf import settings
from django.db import models
from django.utils import timezone

PERSONAL = "personal"
KINDS = (PERSONAL,)

READ = "read"
WRITE = "write"
SCOPES = ((WRITE, "Read and write"), (READ, "Read only"))


class ApiToken(models.Model):
    """One token. `digest` is the SHA-256 of the whole secret (hex); the secret itself is never
    saved. `prefix` is its first characters, which say nothing useful about the rest, to tell
    tokens apart on the page and in the audit log.

    `access` is the person's access decisions as last read from GitHub for this token, in the
    shape the session keeps them (accounts.access.remember), so a token is checked again as
    often as a session is."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_tokens"
    )
    kind = models.CharField(max_length=16, default=PERSONAL)
    name = models.CharField(max_length=100)
    scope = models.CharField(max_length=8, default=WRITE)
    prefix = models.CharField(max_length=16)
    digest = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    access = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "kind", "-created_at"], name="token_user_idx")]

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix}…)"

    @property
    def expired(self) -> bool:
        return self.expires_at <= timezone.now()

    @property
    def active(self) -> bool:
        return self.revoked_at is None and not self.expired

    @property
    def writes(self) -> bool:
        return self.scope == WRITE

    @property
    def scope_label(self) -> str:
        return dict(SCOPES).get(self.scope, self.scope)

    @property
    def status(self) -> str:
        if self.revoked_at is not None:
            return "Revoked"
        return "Expired" if self.expired else "Active"
