"""Repositories in templates: the name alone, with the full name as the element's title.

    {% load repo_tags %}
    {% repo_label pr.repo %}                 <span title="owner/name">name</span>
    {{ pr.repo|repo_name }}                  name  (for a <title> or an <option>)
    {% fork_label fork.repo fork.parent %}   <span title="owner/name">example-dev's fork</span>
    {% head_label pr.head_repo pr.repo %}    the name, or whose fork when it is not the pull
                                             request's own repository

A page that shows several repositories puts `repo_clash` (see registry.repo_names.clashing) in its
context: a name that two of them share is then shown in full. The tags read it from the context.
"""

from django import template
from django.utils.html import format_html

from registry import repo_names

register = template.Library()


@register.filter
def repo_name(value, clash=()) -> str:
    """ "owner/name" as "name" (as "owner/name" again when `clash` says another repository on the
    page goes by the same name)."""
    return repo_names.display(str(value or ""), clash or ())


@register.simple_tag(takes_context=True)
def repo_label(context, repo: str, clash=None) -> str:
    """The repository by its name, hovering showing the full name."""
    if not repo:
        return ""
    clash = context.get("repo_clash", ()) if clash is None else clash
    return format_html('<span title="{}">{}</span>', repo, repo_names.display(repo, clash))


@register.simple_tag
def fork_label(fork: str, parent: str = "") -> str:
    """Whose fork a repository is: "example-dev's fork"."""
    if not fork:
        return ""
    return format_html('<span title="{}">{}</span>', fork, repo_names.fork_phrase(fork, parent))


@register.simple_tag(takes_context=True)
def head_label(context, head: str, base: str) -> str:
    """Where a pull request's code comes from: the name alone when that is the pull request's own
    repository, whose fork it is when it is another."""
    if not head:
        return ""
    clash = context.get("repo_clash", ())
    return format_html(
        '<span title="{}">{}</span>', head, repo_names.head_phrase(head, base, clash)
    )
