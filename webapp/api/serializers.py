"""What each object of the API looks like. Fields are named as the models name them; anything the
pages keep to themselves (a run's driver state and raw inputs, an autofill's process and work
folder, anyone's GitHub token) is not here."""

from rest_framework import serializers

from accounts import repo_access
from autofill.models import Autofill
from pulls.models import PullRequest
from runs.models import TestRun


class PullFacts(serializers.Serializer):
    """What the lists show beside a pull request: its checks, reviews and size, for its head."""

    checks_state = serializers.CharField()
    checks_failed = serializers.IntegerField()
    checks_running = serializers.IntegerField()
    checks_passed = serializers.IntegerField()
    review_decision = serializers.CharField()
    comment_count = serializers.IntegerField()
    additions = serializers.IntegerField()
    deletions = serializers.IntegerField()
    reviewers = serializers.SerializerMethodField()
    read_at = serializers.DateTimeField(source="facts_at")

    def get_reviewers(self, pr: PullRequest) -> list[dict]:
        return [
            {"login": str(entry[0]), "stance": str(entry[1])}
            for entry in pr.people or ()
            if isinstance(entry, list | tuple) and len(entry) == 2
        ]


class PullSerializer(serializers.ModelSerializer):
    repo = serializers.CharField(read_only=True)
    first_time_contributor = serializers.BooleanField(source="first_time", read_only=True)
    url = serializers.CharField(source="path", read_only=True)
    github_url = serializers.CharField(read_only=True)
    merged = serializers.SerializerMethodField()
    facts = serializers.SerializerMethodField()

    class Meta:
        model = PullRequest
        fields = (
            "id",
            "repo",
            "number",
            "title",
            "author_login",
            "author_association",
            "first_time_contributor",
            "draft",
            "state",
            "merged",
            "labels",
            "assignees",
            "head_ref",
            "head_sha",
            "head_repo",
            "is_fork",
            "base_ref",
            "updated_at",
            "seen_at",
            "url",
            "github_url",
            "facts",
        )
        read_only_fields = fields

    def get_merged(self, pr: PullRequest) -> bool | None:
        """None for a closed pull request whose merge has not been read from GitHub yet (it left
        the open list since housekeeping last ran): not known, rather than false."""
        return None if pr.merge_unread else pr.merged

    def get_facts(self, pr: PullRequest) -> dict | None:
        """None until they have been read for the commit the pull request is at now."""
        return PullFacts(pr).data if pr.facts_current else None


class PullDetailSerializer(PullSerializer):
    class Meta(PullSerializer.Meta):
        fields = (*PullSerializer.Meta.fields, "body")
        read_only_fields = fields


class PullBrief(serializers.ModelSerializer):
    repo = serializers.CharField(read_only=True)
    url = serializers.CharField(source="path", read_only=True)

    class Meta:
        model = PullRequest
        fields = ("id", "repo", "number", "title", "url")
        read_only_fields = fields


class RunSerializer(serializers.ModelSerializer):
    url = serializers.CharField(source="path", read_only=True)
    pull = PullBrief(read_only=True)
    project_name = serializers.CharField(read_only=True)
    strategy_label = serializers.CharField(source="label", read_only=True)
    runner_label = serializers.CharField(read_only=True)
    requested_by = serializers.CharField(source="requested_login", read_only=True)
    head_sha = serializers.CharField(source="head_sha_at_request", read_only=True)
    state_label = serializers.CharField(read_only=True)
    active = serializers.BooleanField(source="is_active", read_only=True)
    verdict_label = serializers.SerializerMethodField()
    checked_at = serializers.DateTimeField(source="synced_at", read_only=True)

    class Meta:
        model = TestRun
        fields = (
            "id",
            "url",
            "pull",
            "project_key",
            "project_name",
            "strategy_key",
            "strategy_label",
            "runner_key",
            "runner_label",
            "requested_by",
            "created_at",
            "started_at",
            "completed_at",
            "head_sha",
            "state",
            "state_label",
            "active",
            "conclusion",
            "verdict",
            "verdict_label",
            "gap",
            "checked_at",
        )
        read_only_fields = fields

    def get_verdict_label(self, run: TestRun) -> str:
        return run.verdict_display[0] if run.verdict else ""


class RunDetailSerializer(RunSerializer):
    external_url = serializers.CharField(source="safe_external_url", read_only=True)
    report_url = serializers.SerializerMethodField()
    cancelled_by = serializers.CharField(source="cancelled_by_login", read_only=True)
    took_seconds = serializers.IntegerField(read_only=True)

    class Meta(RunSerializer.Meta):
        fields = (
            *RunSerializer.Meta.fields,
            "options",
            "field_values",
            "instructions",
            "steps",
            "failure_reason",
            "summary",
            "comment",
            "tested",
            "results_state",
            "report_url",
            "external_url",
            "took_seconds",
            "cancelled_by",
            "cancelled_at",
        )
        read_only_fields = fields

    def get_report_url(self, run: TestRun) -> str | None:
        """The stored report's own address (an untrusted page the app serves sandboxed)."""
        return f"{run.path}report" if run.report_key else None


class AutofillSerializer(serializers.ModelSerializer):
    url = serializers.CharField(source="path", read_only=True)
    pull = PullBrief(read_only=True)
    model = serializers.CharField(source="model_label", read_only=True)
    pending = serializers.BooleanField(source="is_pending", read_only=True)
    spent = serializers.CharField(read_only=True)
    recent_steps = serializers.SerializerMethodField()

    class Meta:
        model = Autofill
        fields = (
            "id",
            "url",
            "pull",
            "project_key",
            "strategy_key",
            "head_sha",
            "status",
            "pending",
            "model",
            "created_at",
            "started_at",
            "finished_at",
            "values",
            "reasons",
            "error",
            "spent",
            "recent_steps",
        )
        read_only_fields = fields

    def get_recent_steps(self, autofill: Autofill) -> list[str]:
        return autofill.recent_steps()


# ---------------------------------------------------------------- the registry (not models)


def decision_data(decision) -> dict:
    """A project's access decision (accounts.access.Decision) for the person asking."""
    if decision is None:
        return {"may_start": False, "reason": "", "cannot_check": False}
    return {
        "may_start": bool(decision.allowed),
        "reason": decision.reason,
        "cannot_check": bool(decision.cannot_check),
    }


def field_data(field) -> dict:
    data = {
        "input": field.input,
        "label": field.label,
        "type": field.type,
        "help": field.help,
        "required": field.required,
        "default": field.default,
    }
    if field.type == "choice":
        data["choices"] = [{"value": c.value, "label": c.label} for c in field.choices]
    if field.type == "number":
        data["min"], data["max"] = field.min, field.max
    if field.type == "text" and field.max_length is not None:
        data["max_length"] = field.max_length
    return data


def runner_data(runner) -> dict:
    from runs import execution

    return {
        "key": runner.key,
        "label": runner.label,
        "runs_on": runner.runs_on,
        "typical_minutes": list(runner.typical_minutes) if runner.typical_minutes else None,
        "starts_a_run": execution.executes(runner),
        "max_per_person": runner.max_per_user or None,
        "limit_hours": runner.limit_hours,
    }


def strategy_data(strategy) -> dict:
    return {
        "key": strategy.key,
        "label": strategy.label,
        "summary": strategy.summary,
        "runners": [runner_data(r) for r in strategy.runners],
        "fields": [field_data(f) for f in strategy.fields],
        "autofill": strategy.autofill is not None,
    }


def project_data(project, repos, decision) -> dict:
    """One project as the registry has it, its repositories as discovery last saved them, and
    whether the person asking may start its tests."""
    return {
        "key": project.key,
        "name": project.name,
        "root": project.root,
        "base_branch": project.base_branch,
        "repos": [{"repo": entry.repo, "role": entry.role} for entry in repos],
        "access": [
            {"team": rule.team}
            if rule.team
            else {"repo": rule.repo or project.root, "permission": rule.permission or "write"}
            for rule in project.access
        ],
        **decision_data(decision),
        "strategies": [strategy_data(s) for s in repo_access.current().strategies(project)],
    }
