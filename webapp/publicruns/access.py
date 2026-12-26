"""Whether anyone at all may see a run: the rule every page goes by (accounts.repo_access), asked
for someone who can read no private repository. A run in a private repository, in a project whose
own repository is private, or by a test whose words name a private repository the app covers, has no
public page, and the bot does not comment on it by itself. Nor does one of a project the config no
longer names have either, since nothing says any more what it may show."""

from accounts.repo_access import RepoAccess
from registry import get_registry


def anyone_may_see(pull, project_key: str, strategy_key: str = "") -> bool:
    if project_key not in get_registry().project_keys:
        return False
    anyone = RepoAccess(None)
    return not (
        pull.repository_id in anyone.hidden_repo_ids()
        or anyone.name_hidden(pull.repo)
        or anyone.project_hidden(project_key)
        or (strategy_key and anyone.strategy_hidden(project_key, strategy_key))
    )


def is_public(run) -> bool:
    return anyone_may_see(run.pull, run.project_key, getattr(run, "strategy_key", ""))
