"""What the group forms (hometabs/_group_fields.html) need to know of a group's choice of
repositories."""

from django import template

from hometabs.layout import EXCLUDE, group_id

register = template.Library()


@register.filter
def for_group(rules, number):
    """The group's RepoRule among `rules` (hometabs.store.repo_rules), or None."""
    return rules.get(group_id(number))


@register.filter
def left_out(repos, rule) -> int:
    """How many of `repos` the rule leaves out."""
    if not rule or rule.mode != EXCLUDE:
        return 0
    return sum(name.lower() in rule.named for name in repos)
