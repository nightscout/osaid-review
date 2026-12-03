"""The live reads behind the pull request page: the conversation, commits, files, checks, logs,
the list rows' facts and the images in descriptions.

It is a mixin of `LiveGateway` (so `live.py` stays about repositories and identity) and keeps to
the client's hygiene: nothing is requested before every name, number, SHA and id has been checked
against a strict pattern, a reply in an unexpected shape is `GitHubUnavailable`, and addresses on
github.com are built here rather than taken from a reply.

Three things are particular to this module.

- Conditional requests. A REST read is remembered with its ETag in Django's cache and asked again
  with `If-None-Match`; a 304 costs no rate limit and returns what was kept. The key leaves the
  token out (the same answer for everyone who may read a repository), yet nothing is ever served
  without asking GitHub first, so a token that cannot read a repository still gets its 404. The
  pull request itself is kept for four minutes only: the description's HTML carries signed image
  addresses that expire after about five.
- GraphQL, where one query does the work of many REST calls (the conversation, the review threads
  and the list rows). Owner, name and number go in as variables, never into the query text.
- The media proxy's fetch. It uses no session, no cookie and no credential, and follows a redirect
  only to an address `media_redirect_allowed` accepts.
"""

import logging
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

import requests

from osaid_review import caching, timing

from .client import (
    CHUNK,
    MAX_PULL_PAGES,
    MAX_REDIRECTS,
    PULLS_PER_PAGE,
    TIMEOUT,
    GitHubClient,
    _split,
    github_id,
)
from .gateway import (
    CHECK_CONCLUSIONS,
    CHECK_STATUSES,
    CLOSED,
    COMMENT,
    COMMITTED,
    FILE_STATUSES,
    FORCE_PUSH,
    MEDIA_TYPES,
    MERGED,
    READY,
    REOPENED,
    REVIEW,
    REVIEW_STATES,
    STATUS_STATES,
    TO_DRAFT,
    Annotation,
    CheckRun,
    Commit,
    CommitChecks,
    CommitDiff,
    FileChange,
    FileList,
    GitHubUnavailable,
    JobLog,
    Media,
    NotFound,
    Participant,
    PullDetail,
    ReviewThread,
    RowFacts,
    RowFactsPage,
    StatusContext,
    Step,
    ThreadComment,
    Timeline,
    TimelineEvent,
    media_redirect_allowed,
    media_url_allowed,
)

logger = logging.getLogger(__name__)

GITHUB = "https://github.com"
FULL_JSON = "application/vnd.github.full+json"  # adds body_html to a pull request

# How long a REST reply is remembered (the ETag makes it cheap to check, so this is long), and
# the pull request's own, which holds signed image addresses.
CACHE_SECONDS = 3600
DETAIL_CACHE_SECONDS = 240
MAX_CACHED_BYTES = 2_000_000

# Page caps (of 100 each unless noted)
COMMIT_PAGES = 3
FILE_PAGES = 30  # GitHub's own limit is 3000 files
COMMIT_DIFF_PAGES = 10
CHECK_PAGES = 3
TIMELINE_PAGES = 5
THREAD_PAGES = 5
# A response of this many files is what GitHub cuts a commit or a comparison to
FILE_CUT = 300

# A job log: only the end is wanted. Its last LOG_KEEP_BYTES are kept, and reading stops after
# LOG_READ_LIMIT bytes, when what was read by then stands for the end (pulls.joblog says what
# that costs the links to its lines).
LOG_KEEP_BYTES = 256 * 1024
LOG_READ_LIMIT = 32 * 1024 * 1024

MEDIA_CAP_IMAGE = 15 * 1024 * 1024
MEDIA_CAP_VIDEO = 100 * 1024 * 1024

_SHA = re.compile(r"[0-9a-f]{40}")
_RANGE = re.compile(r"bytes=\d*-\d*")
_CONTENT_RANGE = re.compile(r"bytes \d+-\d+/(\d+|\*)")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_ROLLUP = {
    "SUCCESS": "success",
    "FAILURE": "failure",
    "ERROR": "failure",
    "PENDING": "pending",
    "EXPECTED": "pending",
}
# How a check's or status's state counts in a list row
_FAILED = {"failure", "timed_out", "cancelled", "startup_failure", "action_required", "error"}
_RUNNING = {"queued", "in_progress", "waiting", "pending", "requested", "expected"}
_PASSED = {"success", "neutral", "skipped"}  # "stale" counts for nothing

# ---------------------------------------------------------------- GraphQL

_ACTOR = "actor { __typename login }"

_TIMELINE_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $before: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      timelineItems(
        last: 100, before: $before,
        itemTypes: [ISSUE_COMMENT, PULL_REQUEST_REVIEW, PULL_REQUEST_COMMIT,
                    HEAD_REF_FORCE_PUSHED_EVENT, MERGED_EVENT, CLOSED_EVENT, REOPENED_EVENT,
                    READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT]
      ) {
        pageInfo { hasPreviousPage startCursor }
        nodes {
          __typename
          ... on IssueComment { author { __typename login } bodyHTML createdAt url }
          ... on PullRequestReview {
            author { __typename login } bodyHTML createdAt submittedAt url state
            comments { totalCount }
          }
          ... on PullRequestCommit {
            commit {
              oid message committedDate authoredDate
              author { name user { login } }
              statusCheckRollup { state }
            }
          }
          ... on HeadRefForcePushedEvent {
            ACTOR createdAt beforeCommit { oid } afterCommit { oid }
          }
          ... on MergedEvent { ACTOR createdAt }
          ... on ClosedEvent { ACTOR createdAt }
          ... on ReopenedEvent { ACTOR createdAt }
          ... on ReadyForReviewEvent { ACTOR createdAt }
          ... on ConvertToDraftEvent { ACTOR createdAt }
        }
      }
    }
  }
}
""".replace("ACTOR", _ACTOR)

_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          isResolved isOutdated path line originalLine diffSide
          comments(first: 50) {
            nodes {
              author { login } bodyHTML createdAt url
              pullRequestReview { databaseId }
              originalCommit { oid }
            }
          }
        }
      }
    }
  }
}
"""

# The list rows' facts. GitHub charges a query by the most nodes it could return: `first` pull
# requests, each with four connections and a commit's check counts, cost about 1 + 5 x first
# requests, a point per hundred (at least one). So `first` is the open count the list just gave
# (row_facts' `count`): up to 29 open pull requests cost 1 point instead of the 5 of a page of 100.
# The repository's own name and id come along for nothing, so a renamed one is recognised.
_ROWS_QUERY = """
query($owner: String!, $name: String!, $first: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner databaseId
    pullRequests(states: OPEN, first: $first, after: $after,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number additions deletions reviewDecision totalCommentsCount
        author { login }
        latestOpinionatedReviews(first: 50) { nodes { state author { __typename login } } }
        reviews(last: 50) { nodes { state createdAt author { __typename login } } }
        comments(last: 50) { nodes { createdAt author { __typename login } } }
        commits(last: 1) {
          nodes {
            commit {
              oid
              statusCheckRollup {
                state
                contexts(first: 1) {
                  checkRunCountsByState { state count }
                  statusContextCountsByState { state count }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


# ---------------------------------------------------------------- checks and small mappers


def _number(value: Any) -> int:
    """A pull request number or an id: a positive integer (not a bool)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise NotFound("not a valid number")
    return value


def _sha(value: Any) -> str:
    """A full commit SHA, lower-case hex."""
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise NotFound("not a valid commit SHA")
    return value


@contextmanager
def _shape(what: str) -> Iterator[None]:
    """Any missing or odd field inside is GitHub sending `what` in a shape we do not know."""
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        raise GitHubUnavailable(f"GitHub sent {what} in an unexpected shape") from None


def _dt(value: Any) -> datetime:
    """A timezone-aware time (GitHub writes them with a Z)."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("a time without a zone")
    return parsed


def _dt_or_none(value: Any) -> datetime | None:
    return _dt(value) if value else None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _github_url(value: Any) -> str:
    """An address on github.com as GitHub's reply gave it, else ""."""
    return value if isinstance(value, str) and value.startswith(f"{GITHUB}/") else ""


def _dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError("not an object")
    return value


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError("not a list")
    return value


def _commit(data: dict[str, Any]) -> Commit:
    git = data["commit"]
    author = git.get("author") or {}
    committer = git.get("committer") or {}
    authored = _dt(author["date"])
    sha = data["sha"]
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise ValueError("not a SHA")
    return Commit(
        sha=sha,
        message=_text(git["message"]),
        author_login=_text((data.get("author") or {}).get("login")),
        author_name=_text(author.get("name")),
        authored_at=authored,
        committed_at=_dt(committer["date"]) if committer.get("date") else authored,
        parents=tuple(parent["sha"] for parent in data.get("parents") or []),
    )


def _file(row: dict[str, Any]) -> FileChange:
    status = row.get("status")
    patch = row.get("patch")
    return FileChange(
        path=row["filename"],
        previous_path=_text(row.get("previous_filename")),
        status=status if status in FILE_STATUSES else "changed",
        additions=_count(row.get("additions")),
        deletions=_count(row.get("deletions")),
        patch=patch if isinstance(patch, str) else None,
    )


def _files(rows: list[Any]) -> tuple[FileChange, ...]:
    return tuple(_file(_dict(row)) for row in rows)


def _who(node: dict[str, Any], key: str, default: str) -> tuple[str, bool]:
    """(login, is a bot) of the account under `key` of a GraphQL node; `default` when the
    account was deleted."""
    account = node.get(key)
    if not isinstance(account, dict):
        return default, False
    login = account.get("login")
    if not isinstance(login, str) or not login:
        return default, False
    return login, account.get("__typename") == "Bot" or login.endswith("[bot]")


def _status_or(value: Any, allowed: tuple[str, ...], fallback: str) -> str:
    word = value.lower() if isinstance(value, str) else ""
    return word if word in allowed else fallback


def _event(node: dict[str, Any]) -> TimelineEvent | None:
    """One timeline node as our event; None for a kind we do not show (or a review still
    pending, which only its author can see)."""
    kind = node.get("__typename")
    if kind == "IssueComment":
        actor, bot = _who(node, "author", "ghost")
        return TimelineEvent(
            COMMENT,
            _dt(node["createdAt"]),
            actor=actor,
            actor_is_bot=bot,
            body_html=_text(node.get("bodyHTML")),
            html_url=_github_url(node.get("url")),
        )
    if kind == "PullRequestReview":
        state = _status_or(node.get("state"), REVIEW_STATES, "")
        if not state:
            return None
        actor, bot = _who(node, "author", "ghost")
        return TimelineEvent(
            REVIEW,
            _dt(node.get("submittedAt") or node["createdAt"]),
            actor=actor,
            actor_is_bot=bot,
            body_html=_text(node.get("bodyHTML")),
            html_url=_github_url(node.get("url")),
            review_state=state,
            review_comments=_count((node.get("comments") or {}).get("totalCount")),
        )
    if kind == "PullRequestCommit":
        commit = node["commit"]
        sha = commit["oid"]
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise ValueError("not a SHA")
        author = commit.get("author") or {}
        rollup = commit.get("statusCheckRollup") or {}
        login, bot = _who(author, "user", "")
        return TimelineEvent(
            COMMITTED,
            _dt(commit.get("committedDate") or commit["authoredDate"]),
            actor=login,
            actor_is_bot=bot,
            sha=sha,
            message=_text(commit.get("message")),
            author_name=_text(author.get("name")),
            checks=_ROLLUP.get(rollup.get("state"), ""),
        )
    simple = {
        "MergedEvent": MERGED,
        "ClosedEvent": CLOSED,
        "ReopenedEvent": REOPENED,
        "ReadyForReviewEvent": READY,
        "ConvertToDraftEvent": TO_DRAFT,
    }
    if kind in simple:
        actor, bot = _who(node, "actor", "ghost")
        return TimelineEvent(simple[kind], _dt(node["createdAt"]), actor=actor, actor_is_bot=bot)
    if kind == "HeadRefForcePushedEvent":
        actor, bot = _who(node, "actor", "ghost")
        return TimelineEvent(
            FORCE_PUSH,
            _dt(node["createdAt"]),
            actor=actor,
            actor_is_bot=bot,
            sha=_text((node.get("afterCommit") or {}).get("oid")),
            before_sha=_text((node.get("beforeCommit") or {}).get("oid")),
        )
    return None


def _thread(node: dict[str, Any]) -> ReviewThread | None:
    comments = tuple(
        ThreadComment(
            author=_who(c, "author", "ghost")[0],
            body_html=_text(c.get("bodyHTML")),
            created_at=_dt(c["createdAt"]),
            html_url=_github_url(c.get("url")),
            review_id=_review_id(c.get("pullRequestReview")),
        )
        for c in (node.get("comments") or {}).get("nodes") or []
        if isinstance(c, dict)
    )
    if not comments:
        return None
    first = (node["comments"]["nodes"][0] or {}).get("originalCommit") or {}
    line, original = node.get("line"), node.get("originalLine")
    return ReviewThread(
        path=node["path"],
        line=line if isinstance(line, int) else None,
        original_line=original if isinstance(original, int) else None,
        side="LEFT" if node.get("diffSide") == "LEFT" else "RIGHT",
        resolved=bool(node.get("isResolved")),
        outdated=bool(node.get("isOutdated")),
        commit_sha=_text(first.get("oid")),
        comments=comments,
    )


def _review_id(review: Any) -> int | None:
    value = (review or {}).get("databaseId")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _decision_from_reviews(reviews: Any) -> str:
    """The review decision from each reviewer's latest approval or request for changes.

    GitHub gives `reviewDecision` only where the base branch requires reviews; elsewhere (most
    forks, many repositories) it is null even when someone has approved."""
    nodes = (reviews if isinstance(reviews, dict) else {}).get("nodes")
    states = {
        _text(n.get("state")).upper()
        for n in (nodes if isinstance(nodes, list) else [])
        if isinstance(n, dict)
    }
    if "CHANGES_REQUESTED" in states:
        return "changes_requested"
    return "approved" if "APPROVED" in states else ""


def _nodes(connection: Any) -> list[dict[str, Any]]:
    nodes = (connection if isinstance(connection, dict) else {}).get("nodes")
    return [n for n in (nodes if isinstance(nodes, list) else []) if isinstance(n, dict)]


def _person(author: Any) -> str:
    """The login of a person; "" for a bot, an account since deleted (null) or anything else."""
    if not isinstance(author, dict) or author.get("__typename") != "User":
        return ""
    return _text(author.get("login"))


def _people(node: dict[str, Any]) -> tuple[Participant, ...]:
    """Who other than the author reviewed or commented (the last 50 of each): those whose latest
    review approved or asked for changes first, then the others, each in the order they first
    took part. A review still being written (PENDING) is no one's but its writer's to see."""
    author = _text((node.get("author") or {}).get("login")).lower()
    stance: dict[str, str] = {}
    for review in _nodes(node.get("latestOpinionatedReviews")):
        login, state = _person(review.get("author")), _text(review.get("state")).lower()
        if login and state in ("approved", "changes_requested"):
            stance[login] = state
    first: dict[str, str] = {}
    entries = [
        *(r for r in _nodes(node.get("reviews")) if _text(r.get("state")) != "PENDING"),
        *_nodes(node.get("comments")),
    ]
    for entry in entries:
        login, when = _person(entry.get("author")), _text(entry.get("createdAt"))
        if login and (login not in first or when < first[login]):
            first[login] = when  # ISO times in one zone sort as text
    for login in stance:
        first.setdefault(login, "")  # took part longer ago than the last 50
    ordered = sorted(
        (login for login in first if login.lower() != author),
        key=lambda login: (login not in stance, first[login]),
    )
    return tuple(Participant(login, stance.get(login, "commented")) for login in ordered)


def _row_facts(node: dict[str, Any]) -> RowFacts:
    commits = (node.get("commits") or {}).get("nodes") or []
    commit = (commits[0] or {}).get("commit") if commits else None
    commit = commit or {}
    rollup = commit.get("statusCheckRollup") or {}
    contexts = rollup.get("contexts") or {}
    counts = [
        *(contexts.get("checkRunCountsByState") or []),
        *(contexts.get("statusContextCountsByState") or []),
    ]
    failed = running = passed = 0
    for row in counts:
        state = _text(row.get("state")).lower()
        number = _count(row.get("count"))
        if state in _FAILED:
            failed += number
        elif state in _RUNNING:
            running += number
        elif state in _PASSED:
            passed += number
    decision = _text(node.get("reviewDecision")).lower()
    if not decision:
        decision = _decision_from_reviews(node.get("latestOpinionatedReviews"))
    return RowFacts(
        number=int(node["number"]),
        head_sha=_text(commit.get("oid")),
        checks=_ROLLUP.get(rollup.get("state"), ""),
        failed=failed,
        running=running,
        passed=passed,
        review=decision if decision in ("approved", "changes_requested", "review_required") else "",
        comments=_count(node.get("totalCommentsCount")),
        additions=_count(node.get("additions")),
        deletions=_count(node.get("deletions")),
        people=_people(node),
    )


def _job_log(raw: bytes, cut: bool) -> JobLog:
    """`raw` as lines, without colour codes. `cut` says the start of `raw` is mid-line and not
    the log's: that half line is dropped."""
    lines = raw.decode("utf-8", errors="replace").replace("\r", "").split("\n")
    if cut and len(lines) > 1:
        lines = lines[1:]
    if lines and lines[-1] == "":
        lines.pop()  # what the newline ending the last line leaves
    return JobLog(tuple(_ANSI.sub("", line) for line in lines), cut)


def _no_auth(request: requests.PreparedRequest) -> requests.PreparedRequest:
    """Stops requests adding credentials from a ~/.netrc file."""
    return request


class PullReadsMixin(GitHubClient):
    """The `PullReads` half of `LiveGateway`."""

    if TYPE_CHECKING:  # LiveGateway chooses the token

        def _read_token(self, full_name: str) -> str | None: ...

    # ---- the cache of conditional requests

    @staticmethod
    def _cache_key(path: str, params: dict[str, Any] | None, accept: str | None) -> str:
        asked = "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        return caching.key("github-etag", path, asked, accept)

    def _fetch(
        self,
        path: str,
        token: str | None,
        what: str,
        *,
        params: dict[str, Any] | None = None,
        accept: str | None = None,
        ttl: int = CACHE_SECONDS,
    ) -> tuple[Any, tuple[str, dict[str, str]] | None]:
        """GET a JSON document, asking again with the ETag of what was kept. Returns it and the
        path and query of the next page, if any. Any status but 200 and 304 means `what` is not
        there for us."""
        key = self._cache_key(path, params, accept)
        kept = caching.get(key)  # a cache that is down is a miss, never an error
        headers = {}
        if accept:
            headers["Accept"] = accept
        if kept:
            headers["If-None-Match"] = kept[0]
        response = self._send("GET", path, token, params=params, headers=headers or None)
        if response.status_code == 304:
            if not kept:
                raise GitHubUnavailable("GitHub said not modified for a reply nobody asked for")
            return kept[1], kept[2]
        if response.status_code != 200:
            raise NotFound(what)
        data = self._json(response)
        following = self._next_link(response, path)
        etag = response.headers.get("ETag")
        if etag and len(response.content) <= MAX_CACHED_BYTES:
            caching.set(key, (etag, data, following), ttl)
        return data, following

    def _pages(
        self,
        path: str,
        token: str | None,
        what: str,
        *,
        params: dict[str, Any],
        max_pages: int,
        accept: str | None = None,
    ) -> tuple[list[Any], bool]:
        """A list across pages, up to `max_pages`. The first page not being there is NotFound;
        a later one is only an incomplete list. Returns the pages and whether the list ended."""
        data, following = self._fetch(path, token, what, params=params, accept=accept)
        pages = [data]
        while following:
            if len(pages) >= max_pages:
                return pages, False
            try:
                data, following = self._fetch(following[0], token, what, params=following[1])
            except NotFound:
                return pages, False
            pages.append(data)
        return pages, True

    def _graphql(
        self, token: str | None, query: str, variables: dict[str, Any], what: str
    ) -> dict[str, Any]:
        """The `data` of a GraphQL answer. Not found, and not allowed, are NotFound; any other
        error is GitHubUnavailable (its message is not repeated)."""
        response = self._send(
            "POST", "/graphql", token, json={"query": query, "variables": variables}
        )
        if response.status_code in (403, 404):
            raise NotFound(what)
        if response.status_code != 200:
            raise GitHubUnavailable(f"GitHub answered {response.status_code}")
        body = self._json(response)
        if not isinstance(body, dict):
            raise GitHubUnavailable(f"GitHub sent {what} in an unexpected shape")
        errors = body.get("errors")
        if errors:
            kinds = {e.get("type") for e in errors if isinstance(e, dict)}
            if kinds & {"NOT_FOUND", "FORBIDDEN"}:
                raise NotFound(what)
            raise GitHubUnavailable("GitHub's GraphQL reported an error")
        data = body.get("data")
        if not isinstance(data, dict):
            raise GitHubUnavailable(f"GitHub sent {what} in an unexpected shape")
        return data

    def _graphql_pages(
        self,
        token: str | None,
        query: str,
        variables: dict[str, Any],
        what: str,
        *,
        walk: tuple[str, ...],
        max_pages: int,
        backward: bool = False,
        repository: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """The nodes of a GraphQL connection (found by following `walk` from `data.repository`)
        across pages, in the connection's order, and whether it ended. A repository, pull
        request or connection that is null is NotFound.

        `backward` reads from the end (`last:`/`before:`), so a cap drops the oldest nodes
        rather than the newest: what a conversation needs. `repository`, when given, gets the
        repository's own plain fields from the first page (what the query asked of it besides
        the connection)."""
        nodes: list[dict[str, Any]] = []
        cursor = None
        more, step = (
            ("hasPreviousPage", "startCursor") if backward else ("hasNextPage", "endCursor")
        )
        for page in range(max_pages):
            asked = {**variables, ("before" if backward else "after"): cursor}
            data = self._graphql(token, query, asked, what)
            with _shape(what):
                node: Any = data.get("repository")
                if repository is not None and page == 0 and isinstance(node, dict):
                    repository.update(
                        (k, v) for k, v in node.items() if not isinstance(v, dict | list)
                    )
                for key in walk:
                    if not isinstance(node, dict) or node.get(key) is None:
                        raise NotFound(what)
                    node = node[key]
                found = [n for n in _list(node["nodes"]) if isinstance(n, dict)]
                nodes = found + nodes if backward else nodes + found
                info = _dict(node["pageInfo"])
                if not info.get(more):
                    return nodes, True
                cursor = info[step]
                if page == max_pages - 1:
                    return nodes, False
        return nodes, False  # pragma: no cover  (max_pages is never 0)

    # ---- the pull request itself

    def get_pull_detail(self, full_name: str, number: int) -> PullDetail:
        owner, repo = _split(full_name)
        number = _number(number)
        what = f"{full_name}#{number}"
        data, _ = self._fetch(
            f"/repos/{owner}/{repo}/pulls/{number}",
            self._read_token(full_name),
            what,
            accept=FULL_JSON,
            ttl=DETAIL_CACHE_SECONDS,
        )
        with _shape("a pull request"):
            data = _dict(data)
            return PullDetail(
                info=self._pull_info(data, full_name),
                body_html=_text(data.get("body_html")),
                created_at=_dt(data["created_at"]),
                additions=_count(data.get("additions")),
                deletions=_count(data.get("deletions")),
                changed_files=_count(data.get("changed_files")),
                commits=_count(data.get("commits")),
                comments=_count(data.get("comments")) + _count(data.get("review_comments")),
                merged_at=_dt_or_none(data.get("merged_at")),
                closed_at=_dt_or_none(data.get("closed_at")),
            )

    def pull_timeline(self, full_name: str, number: int) -> Timeline:
        owner, repo = _split(full_name)
        number = _number(number)
        nodes, complete = self._graphql_pages(
            self._read_token(full_name),
            _TIMELINE_QUERY,
            {"owner": owner, "name": repo, "number": number},
            f"{full_name}#{number}",
            walk=("pullRequest", "timelineItems"),
            max_pages=TIMELINE_PAGES,
            backward=True,
        )
        with _shape("a conversation"):
            events = tuple(e for e in (_event(node) for node in nodes) if e is not None)
        return Timeline(events, complete)

    def review_threads(self, full_name: str, number: int) -> list[ReviewThread]:
        owner, repo = _split(full_name)
        number = _number(number)
        nodes, _ = self._graphql_pages(
            self._read_token(full_name),
            _THREADS_QUERY,
            {"owner": owner, "name": repo, "number": number},
            f"{full_name}#{number}",
            walk=("pullRequest", "reviewThreads"),
            max_pages=THREAD_PAGES,
        )
        with _shape("review threads"):
            return [t for t in (_thread(node) for node in nodes) if t is not None]

    def row_facts(self, full_name: str, count: int | None = None) -> RowFactsPage:
        owner, repo = _split(full_name)
        if count is None:
            count = PULLS_PER_PAGE * MAX_PULL_PAGES
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            return RowFactsPage({})  # nothing open: nothing to ask
        named: dict[str, Any] = {}
        nodes, complete = self._graphql_pages(
            self._read_token(full_name),
            _ROWS_QUERY,
            {"owner": owner, "name": repo, "first": min(count, PULLS_PER_PAGE)},
            full_name,
            walk=("pullRequests",),
            max_pages=min(-(-count // PULLS_PER_PAGE), MAX_PULL_PAGES),
            repository=named,
        )
        with _shape("pull requests"):
            facts = {f.number: f for f in map(_row_facts, nodes)}
        name = named.get("nameWithOwner")
        try:
            _split(name)
        except NotFound:
            name = None
        return RowFactsPage(
            facts,
            complete,
            full_name=name or "",
            repo_id=github_id(named.get("databaseId")) if name else None,
        )

    # ---- commits and files

    def pull_commits(self, full_name: str, number: int) -> list[Commit]:
        owner, repo = _split(full_name)
        number = _number(number)
        pages, _ = self._pages(
            f"/repos/{owner}/{repo}/pulls/{number}/commits",
            self._read_token(full_name),
            f"{full_name}#{number}",
            params={"per_page": 100},
            max_pages=COMMIT_PAGES,
        )
        with _shape("commits"):
            return [_commit(_dict(row)) for page in pages for row in _list(page)]

    def pull_files(self, full_name: str, number: int) -> FileList:
        owner, repo = _split(full_name)
        number = _number(number)
        pages, complete = self._pages(
            f"/repos/{owner}/{repo}/pulls/{number}/files",
            self._read_token(full_name),
            f"{full_name}#{number}",
            params={"per_page": 100},
            max_pages=FILE_PAGES,
        )
        with _shape("files"):
            return FileList(tuple(f for page in pages for f in _files(_list(page))), complete)

    @staticmethod
    def _file_list(pages: list[Any], complete: bool) -> FileList:
        """The `files` of every page of a commit or a comparison. GitHub cuts the list at 300
        files, and a list of exactly that many is taken as cut."""
        files = tuple(f for page in pages for f in _files(_list(_dict(page).get("files") or [])))
        return FileList(files, complete and len(files) != FILE_CUT)

    def commit_diff(self, full_name: str, sha: str) -> CommitDiff:
        owner, repo = _split(full_name)
        sha = _sha(sha)
        pages, complete = self._pages(
            f"/repos/{owner}/{repo}/commits/{sha}",
            self._read_token(full_name),
            f"{full_name}@{sha[:7]}",
            params={"per_page": 100},
            max_pages=COMMIT_DIFF_PAGES,
        )
        with _shape("a commit"):
            return CommitDiff(_commit(_dict(pages[0])), self._file_list(pages, complete))

    def compare_files(self, full_name: str, base_sha: str, head_sha: str) -> FileList:
        owner, repo = _split(full_name)
        base, head = _sha(base_sha), _sha(head_sha)
        # A comparison's pages split its commits; its files all come on the first page (up to
        # GitHub's cut of 300). So one page, holding as few commits as GitHub allows.
        page, _ = self._fetch(
            f"/repos/{owner}/{repo}/compare/{base}...{head}",
            self._read_token(full_name),
            f"{full_name}@{base[:7]}...{head[:7]}",
            params={"per_page": 1},
        )
        with _shape("a comparison"):
            return self._file_list([page], True)

    # ---- checks, annotations, steps and logs

    def commit_checks(self, full_name: str, sha: str) -> CommitChecks:
        owner, repo = _split(full_name)
        sha = _sha(sha)
        token = self._read_token(full_name)
        base = f"/repos/{owner}/{repo}"
        what = f"{full_name}@{sha[:7]}"
        run_pages, _ = self._pages(
            f"{base}/commits/{sha}/check-runs",
            token,
            what,
            params={"filter": "latest", "per_page": 100},
            max_pages=CHECK_PAGES,
        )
        # Workflow names, approvals and statuses are extras: a repository whose permissions
        # leave them out still shows its checks.
        try:
            workflows, _ = self._fetch(
                f"{base}/actions/runs", token, what, params={"head_sha": sha, "per_page": 100}
            )
        except NotFound:
            workflows = {}
        try:
            combined, _ = self._fetch(
                f"{base}/commits/{sha}/status", token, what, params={"per_page": 100}
            )
        except NotFound:
            combined = {}
        with _shape("checks"):
            suites: dict[int, str] = {}
            waiting: list[int] = []
            for run in _list(_dict(workflows).get("workflow_runs") or []):
                run = _dict(run)
                if isinstance(run.get("check_suite_id"), int):
                    suites[run["check_suite_id"]] = _text(run.get("name"))
                if "action_required" in (run.get("status"), run.get("conclusion")):
                    waiting.append(_number(run["id"]))
            runs = tuple(
                self._check_run(_dict(row), full_name, suites)
                for page in run_pages
                for row in _list(_dict(page).get("check_runs") or [])
            )
            statuses = tuple(
                self._status(_dict(row)) for row in _list(_dict(combined).get("statuses") or [])
            )
            return CommitChecks(
                sha=sha,
                runs=runs,
                statuses=statuses,
                awaiting_approval=len(waiting),
                approval_url=f"{GITHUB}/{full_name}/actions/runs/{waiting[0]}" if waiting else "",
            )

    @staticmethod
    def _check_run(row: dict[str, Any], full_name: str, suites: dict[int, str]) -> CheckRun:
        run_id = _number(row["id"])
        app = row.get("app") or {}
        output = row.get("output") or {}
        is_actions = app.get("slug") == "github-actions"
        suite = (row.get("check_suite") or {}).get("id")
        status = _status_or(row.get("status"), CHECK_STATUSES, "pending")
        conclusion = _status_or(row.get("conclusion"), CHECK_CONCLUSIONS, "neutral")
        return CheckRun(
            id=run_id,
            name=_text(row.get("name")),
            workflow=(is_actions and suites.get(suite)) or _text(app.get("name")),
            status=status,
            conclusion=conclusion if status == "completed" else "",
            started_at=_dt_or_none(row.get("started_at")),
            completed_at=_dt_or_none(row.get("completed_at")),
            html_url=_github_url(row.get("html_url")) or f"{GITHUB}/{full_name}/runs/{run_id}",
            is_actions=is_actions,
            annotation_count=_count(output.get("annotations_count")),
            title=_text(output.get("title")),
        )

    @staticmethod
    def _status(row: dict[str, Any]) -> StatusContext:
        return StatusContext(
            context=_text(row.get("context")),
            state=_status_or(row.get("state"), STATUS_STATES, "pending"),
            description=_text(row.get("description")),
            target_url=_text(row.get("target_url")),
            updated_at=_dt_or_none(row.get("updated_at")),
        )

    def check_annotations(self, full_name: str, check_id: int) -> list[Annotation]:
        owner, repo = _split(full_name)
        check_id = _number(check_id)
        rows, _ = self._fetch(
            f"/repos/{owner}/{repo}/check-runs/{check_id}/annotations",
            self._read_token(full_name),
            f"{full_name} check {check_id}",
            params={"per_page": 50},
        )
        with _shape("annotations"):
            return [self._annotation(_dict(row)) for row in _list(rows)][:50]

    @staticmethod
    def _annotation(row: dict[str, Any]) -> Annotation:
        level = _text(row.get("annotation_level")).lower()
        start = _count(row.get("start_line"))
        return Annotation(
            path=_text(row.get("path")),
            start_line=start,
            end_line=_count(row.get("end_line")) or start,
            level=level if level in ("failure", "warning", "notice") else "notice",
            message=_text(row.get("message")),
            title=_text(row.get("title")),
        )

    def job_steps(self, full_name: str, job_id: int) -> list[Step]:
        owner, repo = _split(full_name)
        job_id = _number(job_id)
        job, _ = self._fetch(
            f"/repos/{owner}/{repo}/actions/jobs/{job_id}",
            self._read_token(full_name),
            f"{full_name} job {job_id}",
        )
        with _shape("a job"):
            return [
                Step(
                    number=_count(step.get("number")),
                    name=_text(step.get("name")),
                    status=_status_or(step.get("status"), CHECK_STATUSES, "pending"),
                    conclusion=_status_or(step.get("conclusion"), CHECK_CONCLUSIONS, ""),
                    started_at=_dt_or_none(step.get("started_at")),
                    completed_at=_dt_or_none(step.get("completed_at")),
                )
                for step in map(_dict, _list(_dict(job).get("steps") or []))
            ]

    def job_log(self, full_name: str, job_id: int) -> JobLog | None:
        owner, repo = _split(full_name)
        job_id = _number(job_id)
        token = self._read_token(full_name)
        if not token:
            return None  # GitHub gives logs to no one without a credential
        tail = self._download_tail(
            f"/repos/{owner}/{repo}/actions/jobs/{job_id}/logs",
            token,
            LOG_KEEP_BYTES,
            LOG_READ_LIMIT,
        )
        if tail is None:
            return None
        return _job_log(*tail)

    # ---- images and videos

    def fetch_media(self, url: str, byte_range: str | None = None) -> Media:
        if not media_url_allowed(url):
            raise NotFound("not an address media may be fetched from")
        headers = {
            "User-Agent": "osaid-review",
            "Accept": "image/*,video/*",
            "Accept-Encoding": "identity",  # so a length is the number of bytes we pass on
        }
        if isinstance(byte_range, str) and _RANGE.fullmatch(byte_range):
            headers["Range"] = byte_range
        response = self._open_media(url, headers)
        try:
            return self._media_from(response)
        except BaseException:
            response.close()
            raise

    @staticmethod
    def _open_media(url: str, headers: dict[str, str]) -> requests.Response:
        """The response (streaming, to be closed) for a media address, following at most
        MAX_REDIRECTS redirects to allowed addresses. Each call is a new request with no
        session, cookie or credential. Only a host is logged: the rest of the address is signed."""
        for _ in range(MAX_REDIRECTS + 1):
            host = urlsplit(url).hostname
            started = time.perf_counter()
            try:
                response = requests.request(
                    "GET",
                    url,
                    headers=headers,
                    auth=_no_auth,
                    timeout=TIMEOUT,
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException as exc:
                took = time.perf_counter() - started
                timing.record_github("GET", "[media]", None, took)
                logger.warning(
                    "github media GET [%s] failed: %s in %.0f ms",
                    host,
                    type(exc).__name__,
                    took * 1000,
                )
                raise GitHubUnavailable(
                    f"the media host could not be reached ({type(exc).__name__})"
                ) from None
            took = time.perf_counter() - started
            status = response.status_code
            timing.record_github("GET", "[media]", status, took)
            logger.info("github media GET [%s] -> %s in %.0f ms", host, status, took * 1000)
            if status in (301, 302, 303, 307, 308):
                target = urljoin(url, response.headers.get("Location", ""))
                response.close()
                if not media_redirect_allowed(target):
                    raise NotFound("redirected somewhere media may not come from")
                url = target
                continue
            if status in (200, 206):
                return response
            response.close()
            if status >= 500 or status == 429:
                raise GitHubUnavailable(f"the media host answered {status}")
            raise NotFound("no such media")
        raise NotFound("too many redirects")

    @staticmethod
    def _media_from(response: requests.Response) -> Media:
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type not in MEDIA_TYPES:
            raise NotFound("not an image or video")
        cap = MEDIA_CAP_VIDEO if content_type.startswith("video/") else MEDIA_CAP_IMAGE
        declared = response.headers.get("Content-Length", "")
        length = int(declared) if declared.isdigit() else None
        if length is not None and length > cap:
            raise NotFound("larger than the proxy passes on")
        content_range = response.headers.get("Content-Range", "")

        def chunks() -> Iterator[bytes]:
            sent = 0
            try:
                for chunk in response.iter_content(CHUNK):
                    sent += len(chunk)
                    if sent > cap:
                        return  # a host that sends more than it said is cut off
                    yield chunk
            except requests.RequestException:
                return  # the stream ends short; the browser sees a short body
            finally:
                response.close()

        return Media(
            status=response.status_code,
            content_type=content_type,
            chunks=chunks(),
            length=length,
            content_range=content_range
            if response.status_code == 206 and _CONTENT_RANGE.fullmatch(content_range)
            else "",
            close=response.close,
        )
