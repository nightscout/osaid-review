"""What a test run and an agentic review both keep for their public page and the bot's comment."""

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
    # The end of the page's address (public_path)
    run_uuid = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        default=new_run_uuid,
        db_default=RandomRunUuid(),
    )
    # The bot is to comment on the pull request when it ends, linking this page
    # (publicruns.autocomment). What came of that is in the model's comment_url and comment_error
    comment_due = models.BooleanField(default=False, db_default=False)
    public_url = models.CharField(max_length=500, blank=True, default="", db_default="")

    public_prefix: str  # where this kind of run's public pages are (publicruns.urls)

    class Meta:
        abstract = True

    @property
    def public_path(self) -> str:
        return f"{self.public_prefix}{self.run_uuid}"
