from django.conf import settings
from django.db import models
from django.utils import timezone

PERSONAL = "personal"  # a person's, for the API (osr_)
MCP_ACCESS = "mcp_access"  # an MCP client's, for /mcp only, an hour (osm_)
MCP_REFRESH = "mcp_refresh"  # an MCP client's, for the token endpoint only (osmr_)
KINDS = (PERSONAL, MCP_ACCESS, MCP_REFRESH)

READ = "read"
WRITE = "write"
SCOPES = ((WRITE, "Read and write"), (READ, "Read only"))


class OAuthClient(models.Model):
    """An MCP client, as the authorization server knows it: one that registered itself
    (Dynamic Client Registration, a `client_id` of our own) or one whose `client_id` is the https
    address of its own metadata document (fetched, and kept for a day). Public clients only: none
    has a secret; PKCE stands in for one."""

    client_id = models.CharField(max_length=500, unique=True)
    name = models.CharField(max_length=100)
    redirect_uris = models.JSONField(default=list)
    metadata_document = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    fetched_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "MCP client"

    def __str__(self) -> str:
        return f"{self.name} ({self.client_id})"


class AuthorizationCode(models.Model):
    """One authorization code, between the consent page and the token endpoint: used once, within
    minutes. Only its SHA-256 is kept. `grant` names every token it leads to, so a code used
    twice revokes them all."""

    digest = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="codes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    redirect_uri = models.CharField(max_length=500)
    code_challenge = models.CharField(max_length=128)
    resource = models.CharField(max_length=500)
    scope = models.CharField(max_length=8)
    grant = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "MCP authorization code"

    def __str__(self) -> str:
        return f"code for {self.client_id} ({'used' if self.used_at else 'unused'})"


class ApiToken(models.Model):
    """One token. `digest` is the SHA-256 of the whole secret (hex); the secret itself is never
    saved. `prefix` is its first characters, which say nothing useful about the rest, to tell
    tokens apart on the page and in the audit log.

    `access` is the person's access decisions as last read from GitHub for this token, in the
    shape the session keeps them (accounts.access.remember), so a token is checked again as
    often as a session is.

    An MCP client's tokens (`kind` mcp_access or mcp_refresh) also name the client, the
    resource they are for (the MCP endpoint's address: a token is good there and nowhere else)
    and their `grant`: every token from one consent, through every refresh, so that revoking
    one connection revokes them all."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_tokens"
    )
    kind = models.CharField(max_length=16, default=PERSONAL)
    client = models.ForeignKey(
        OAuthClient, null=True, blank=True, on_delete=models.CASCADE, related_name="tokens"
    )
    resource = models.CharField(max_length=500, blank=True, default="")
    grant = models.CharField(max_length=32, blank=True, default="", db_index=True)
    name = models.CharField(max_length=100)
    scope = models.CharField(max_length=8, default=WRITE)
    prefix = models.CharField(max_length=16)
    digest = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    access = models.JSONField(default=dict, blank=True)
    # Which private repositories the person may read, as last checked (accounts.repo_access)
    repo_access = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "kind", "-created_at"], name="token_user_idx")]
        verbose_name = "API token"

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
