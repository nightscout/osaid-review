"""The rest of the offline demo data, on the pull requests of fixtures/github_demo.toml: closed ones
saved so that search finds them, runs in the states seed_runs.toml has none of, agentic reviews and
autofills in every state, and one person's tabs and project choices.

`seed_demo` calls `seed_extras` in the offline mode only. Everything is written once. A review or
autofill that is still pending is held (nothing runs it, and it does not expire), and seeding again
moves its clock up to now. A person's tabs and choices are written only if they have never had
any from here or of their own, so a later change, or a reset, stays.
"""

import tomllib
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from autofill.models import Autofill
from github import get_gateway
from hometabs import layout
from hometabs.models import ProjectChoiceForYours, TabRepos, TabSettings
from pulls import sync
from pulls.repositories import saved_pull
from registry import get_registry
from reviews.models import AgenticReview
from runs.execution import stand_in_executes
from runs.models import AuditEvent

from .demo import seed_runs

SEEDED = "demo_seed"  # the audit action that marks someone's arrangement as written
MODEL = "demo data"  # marks the reviews and autofills made here
HELD = timedelta(days=3650)


def seed_extras() -> str:
    """What was written, as words; "" where there is nothing to write."""
    if not stand_in_executes() or not settings.GITHUB_DEMO_FIXTURES_FILE:
        return ""
    with (settings.BASE_DIR / "fixtures" / "demo_extras.toml").open("rb") as handle:
        data = tomllib.load(handle)
    if _pull(data["marker"]) is None:  # the invented pull requests are not loaded
        return ""
    for name in data["closed"]:
        if _pull(name) is None:
            repo, _, number = name.rpartition("#")
            sync.store_pull(get_gateway().get_pull(repo, int(number)), asked=repo)
    runs, _ = seed_runs(settings.BASE_DIR / "fixtures" / "seed_runs_demo.toml", first=1000)
    reviews = _reviews(data)
    autofills = _autofills(data)
    login = data["arranged"]["login"]
    tabs = _tabs(data["arranged"])
    return (
        f"{runs} runs, {reviews} agentic reviews and {autofills} autofills created"
        f"{f', tabs arranged for {login}' if tabs else ''}"
    )


def _pull(name: str):
    repo, _, number = name.rpartition("#")
    return saved_pull(repo, int(number))


def _person(login: str):
    user, made = get_user_model().objects.get_or_create(username=login)
    if made:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user


def _clock(status: str, now, minutes: float) -> tuple:
    """(created_at, the state fields) of a task `status` that was asked for `minutes` ago. One
    still pending has a lease and a start far ahead, so the sweep neither runs nor fails it."""
    created = now - timedelta(minutes=minutes)
    if status == "queued":
        return created, {"started_at": None, "finished_at": None, "lease_until": now + HELD}
    if status == "running":
        return created, {"started_at": now + HELD, "finished_at": None, "lease_until": now + HELD}
    done = {"started_at": created, "finished_at": created + timedelta(minutes=3)}
    return created, done | {"lease_until": None}


# ---------------------------------------------------------------- agentic reviews


def _record(pr, sha: str, tier: str, findings: list) -> dict:
    return {
        "id": f"demo-{sha[:7]}",
        "branch": pr.head_ref,
        "scope": f"pull request {pr.repo}#{pr.number} at {sha[:10]}",
        "tier": tier,
        "preset": "invented demo rules",
        "author": f"{pr.author_login} (the pull request's author)",
        "reviewer": "invented demo data, not a real review",
        "summary": "Invented: nothing was read or checked to write this.",
        "files": [{"path": "README.md", "tier": tier, "tier_reason": "an invented reason"}],
        "checks": [
            {"name": "secrets (trufflehog)", "result": "pass", "detail": "invented"},
            {"name": "lint (semgrep)", "result": "fail" if findings else "pass", "detail": ""},
            {"name": "dependencies (trivy)", "result": "not run", "detail": "invented"},
        ],
        "findings": [{"line": 0, "failure_scenario": "", **f} for f in findings],
        "human_review": {"status": "pending"},
    }


def _reviews(data: dict) -> int:
    now, made = timezone.now(), 0
    asker = _person("example-dev")
    for spec in data["reviews"]:
        pr = _pull(spec["pull"])
        if pr is None:
            continue
        sha = spec.get("sha", pr.head_sha)
        status, tier = spec["status"], spec.get("tier", "")
        created, clock = _clock(status, now, spec["minutes_ago"])
        row = AgenticReview.objects.filter(pull=pr, head_sha=sha).first()
        if row is not None:
            if row.model == MODEL and row.is_pending and row.lease_until:
                AgenticReview.objects.filter(pk=row.pk).update(created_at=created, **clock)
            continue
        auto = status == "skipped"  # only an automatic one is
        findings = data["findings"].get(spec.get("findings", ""), [])
        row = AgenticReview.objects.create(
            pull=pr,
            repo=pr.repo,
            number=pr.number,
            head_sha=sha,
            project_key=spec["project"],
            trigger="auto" if auto else "button",
            status=status,
            requested_by=None if auto else asker,
            requested_login="" if auto else asker.get_username(),
            backend="fake",
            model=MODEL,
            error=spec.get("error", ""),
            tier=tier,
            record=_record(pr, sha, tier, findings) if status == "succeeded" else {},
            trace=[{"at": 1, "kind": "prep", "text": "Downloaded the code (invented)"}]
            if status == "running"
            else [],
        )
        AgenticReview.objects.filter(pk=row.pk).update(created_at=created, **clock)
        made += 1
    return made


# ---------------------------------------------------------------- autofills


def _autofills(data: dict) -> int:
    now, made = timezone.now(), 0
    user = _person("example-dev")
    for spec in data["autofills"]:
        pr = _pull(spec["pull"])
        if pr is None:
            continue
        status = spec["status"]
        created, clock = _clock(status, now, spec["minutes_ago"])
        row = Autofill.objects.filter(pull=pr, requested_by=user, model=MODEL).first()
        if row is not None:
            if row.is_pending and row.lease_until:
                Autofill.objects.filter(pk=row.pk).update(created_at=created, **clock)
            continue
        done = status == "succeeded"
        row = Autofill.objects.create(
            pull=pr,
            project_key=spec["project"],
            strategy_key=spec["strategy"],
            repo=pr.repo,
            number=pr.number,
            head_sha=pr.head_sha,
            role="root",
            form_repo=pr.repo,
            requested_by=user,
            requested_login=user.get_username(),
            status=status,
            backend="fake",
            model=MODEL,
            values=data["autofill_values"] if done else {},
            reasons={"agent_instructions": "Invented from the title."} if done else {},
            error="It stopped before it finished." if status == "failed" else "",
            usage={"input_tokens": 1200, "output_tokens": 300, "total_cost_usd": 0.02, "turns": 3}
            if done
            else {},
            trace=[{"at": 1, "kind": "tool", "text": "Read context/pr.diff (invented)"}]
            if status != "queued"
            else [],
        )
        Autofill.objects.filter(pk=row.pk).update(created_at=created, **clock)
        made += 1
    return made


# ---------------------------------------------------------------- one person's tabs


def _tabs(arranged: dict) -> bool:
    """Their groups, shown tabs, tabs with other repositories and say on Your projects."""
    login = arranged["login"]
    user = _person(login)
    if AuditEvent.objects.filter(action=SEEDED, login=login).exists() or any(
        model.objects.filter(user=user).exists()
        for model in (TabSettings, TabRepos, ProjectChoiceForYours)
    ):
        return False
    keys = set(get_registry().project_keys)
    named = {*arranged["involved"], *arranged["choices"]}
    if not named <= keys:  # another configuration
        return False
    groups = [
        layout.Group(n, g["name"], tuple(g.get("projects", ())), tuple(g.get("repos", ())))
        for n, g in enumerate(arranged["groups"], 1)
    ]
    saved = layout.Saved(
        shown=arranged["shown"],
        known=keys,
        involved=set(arranged["involved"]),
        groups=groups,
        next_group=len(groups) + 1,
    )
    TabSettings.objects.create(user=user, layout=saved.dump())
    rules = [
        (layout.group_id(n), layout.EXCLUDE, g["leave_out"])
        for n, g in enumerate(arranged["groups"], 1)
        if g.get("leave_out")
    ]
    rules += [(r["tab"], r["mode"], r.get("repos", [])) for r in arranged["tab_repos"]]
    for tab, mode, repos in rules:
        TabRepos.objects.create(user=user, tab=tab, mode=mode, repos=repos)
    for project, included in arranged["choices"].items():
        ProjectChoiceForYours.objects.create(user=user, project=project, included=included)
    AuditEvent.objects.create(action=SEEDED, login=login, detail="Demo data: tabs arranged.")
    return True
