"""What a test run and an agentic review both keep for their public page and their status line."""

import secrets

from django.db import models
from django.db.models import Func


def new_run_uuid() -> str:
    """64 random hex digits: the whole of what lets someone open the page, so never guessable."""
    return secrets.token_hex(32)


class RandomRunUuid(Func):
    """`new_run_uuid`, made by the database: a value of its own for each row there was before the
    column, and for each the release before this one adds while a deploy is under way."""

    allowed_default = True
    template = "replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '')"
    output_field = models.CharField()

    def as_sqlite(self, compiler, connection, **extra_context):
        return self.as_sql(
            compiler, connection, template="lower(hex(randomblob(32)))", **extra_context
        )


class PublicRun(models.Model):
    # The page's address: /public/runs/<run_uuid>
    run_uuid = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        default=new_run_uuid,
        db_default=RandomRunUuid(),
    )
    # The bot's line on the pull request (publicruns.line): how far it has got ("" for none), the
    # page it links, its comment's address, and why it could not be posted
    status_line = models.CharField(max_length=16, blank=True, default="", db_default="")
    public_url = models.CharField(max_length=500, blank=True, default="", db_default="")
    status_comment_url = models.CharField(max_length=500, blank=True, default="", db_default="")
    status_error = models.CharField(max_length=300, blank=True, default="", db_default="")

    class Meta:
        abstract = True

    @property
    def public_path(self) -> str:
        return f"/public/runs/{self.run_uuid}"
