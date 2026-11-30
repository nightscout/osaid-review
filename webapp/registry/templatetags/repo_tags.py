"""Repositories and commits in templates: the short name, with the full one as the element's title.

    {% load repo_tags %}
    {% repo_label pr.repo %}                 <span title="owner/name">name</span>
    {{ pr.repo|repo_name }}                  name  (for a <title> or an <option>)
    {% fork_label fork.repo fork.parent %}   <span title="owner/name">example-dev's fork</span>
    {% head_label pr.head_repo pr.repo %}    the name, or whose fork when it is not the pull
                                             request's own repository
    {% commit_link sha pr %}                 <a class="sha mono" href="…/commits/<sha>/"
                                             title="<sha>">4d2e8f6</a>, a commit of the pull
                                             request (see `commit_target` for where it goes)
    {% commit_link sha repo="owner/name" %}  a commit of another repository, on GitHub

A page that shows several repositories puts `repo_clash` (see registry.repo_names.clashing) in its
context: a name that two of them share is then shown in full. The tags read it from the context.
A pull request's tabs put `pr_commits` there (pulls.pr_views.base_context): the full shas of the
pull request's commits, which `commit_link` reads to tell which commits its page can show.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from django import template
from django.utils.html import format_html

from registry import repo_names

register = template.Library()

GITHUB = "https://github.com"
SHORT = 7  # the digits a commit is shown by
SHA = re.compile(r"[0-9a-f]{7,40}")  # what this app's commit address takes, and GitHub finds
FULL = 40
REPO = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*/[A-Za-z0-9_.-]+")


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


# ---------------------------------------------------------------- commits


@dataclass(frozen=True)
class CommitTarget:
    url: str
    sha: str  # the full sha when it is known, else the sha as it was given
    external: bool  # GitHub's page, not this app's


def _full_sha(sha: str, candidates: Collection[str]) -> str:
    """The one candidate `sha` is (all 40 digits) or begins (fewer); "" for none or several."""
    if len(sha) == FULL:
        return sha if sha in candidates else ""
    found = {candidate for candidate in candidates if candidate.startswith(sha)}
    return found.pop() if len(found) == 1 else ""


def commit_target(
    sha: str,
    *,
    pr: Any = None,
    repo: str = "",
    commits: Collection[str] | None = None,
    project: str = "",
    on_github: bool = False,
) -> CommitTarget | None:
    """Where a commit shown by its short sha links to.

    A commit of the pull request `pr` goes to this app's page of it, with the full sha in the
    address: one of `commits` (the full shas of the pull request's commits, when the page has read
    them), or else the pull request's head, the one commit known to be the pull request's without
    reading them. A short sha is made full from those. `project` is kept in the address, as every
    tab keeps it.

    Anything else goes to GitHub's page of the commit: a commit of the pull request's repository
    that is not one of its commits (from before a force-push, or of the base branch), which this
    app's page does not show, and a commit of another repository (`repo`). GitHub finds a commit
    by a short sha too, so one recorded short is still linked. `on_github` sends a commit of the
    pull request there as well.

    None when there is nothing to link: not a sha of 7 to 40 hex digits, or no repository."""
    sha = str(sha or "").strip().lower()
    if not SHA.fullmatch(sha):
        return None
    if pr is not None and (not repo or repo_names.same(repo, pr.repo)):
        repo = pr.repo
        known = commits if commits is not None else (pr.head_sha,)
        full = _full_sha(sha, known)
        if full and not on_github:
            query = f"?{urlencode({'project': project})}" if project else ""
            return CommitTarget(f"{pr.path}commits/{full}/{query}", full, False)
        sha = full or sha
    if not REPO.fullmatch(repo or ""):
        return None
    return CommitTarget(f"{GITHUB}/{repo}/commit/{sha}", sha, True)


def _same_pull(one: Any, other: Any) -> bool:
    return getattr(one, "pk", None) is not None and one.pk == getattr(other, "pk", None)


@register.simple_tag(takes_context=True)
def commit_link(
    context,
    sha: str,
    pr: Any = None,
    repo: str = "",
    project: str | None = None,
    cls: str = "sha",
    on_github: bool = False,
    arrow: bool = False,
    link: bool = True,
    commits: Any = None,
) -> str:
    """A commit by its first seven digits, linked (see `commit_target`), its full sha as the
    title. On a pull request's tabs, `pr_commits` in the context says which commits are that pull
    request's; another page may hand them over as `commits`. `project` defaults to the tab's
    (`context_project`). `cls` is the class besides `mono` ("sha" draws it in the colour around
    it); `arrow` puts "↗" after the digits; `link` False shows it without a link, for a place
    that is a link already. GitHub's page opens in a new tab, as every link to GitHub does."""
    pr = pr or None
    shown = str(sha or "").strip()
    if not shown:
        return ""
    if commits in (None, ""):  # "": a variable the page does not have
        commits = context.get("pr_commits") if _same_pull(context.get("pr"), pr) else None
    target = commit_target(
        shown,
        pr=pr,
        repo=str(repo or ""),
        commits=commits,
        project=context.get("context_project", "") if project is None else str(project or ""),
        on_github=on_github,
    )
    text = (target.sha if target else shown)[:SHORT] + (" ↗" if arrow else "")
    title = target.sha if target else shown
    if target is None or not link:
        return format_html('<span class="{} mono" title="{}">{}</span>', cls, title, text)
    if target.external:
        return format_html(
            '<a class="{} mono" href="{}" title="{}" target="_blank" rel="noopener noreferrer">'
            "{}</a>",
            cls,
            target.url,
            title,
            text,
        )
    return format_html(
        '<a class="{} mono" href="{}" title="{}">{}</a>', cls, target.url, title, text
    )
