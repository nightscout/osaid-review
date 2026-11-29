"""The command driver: the command a person pastes, every value quoted for the shell."""

import importlib

import pytest

from drivers.command import script

migration = importlib.import_module("runs.migrations.0002_testrun_runner_key")


def test_setup_lines_then_the_command_each_joined_so_a_failure_stops_the_rest():
    text = script({"setup": ["git clone x", "cd x"], "command": ["./go", "now"]}, {"a": "1"})
    assert text == "git clone x && \\\n  cd x && \\\n  ./go now a=1"


def test_every_value_is_quoted_and_the_flag_goes_before_each():
    options = {"command": ["./go"], "input_flag": "-f"}
    text = script(options, {"title": "$(rm -rf ~); `x` 'q'", "ref": "owner/repo#5"})
    assert text == ("./go -f 'title=$(rm -rf ~); `x` '\"'\"'q'\"'\"'' -f 'ref=owner/repo#5'")


@pytest.mark.django_db
def test_runs_from_before_runners_get_the_key_their_strategy_now_gives_them():
    from django.apps import apps as live_apps
    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from pulls.models import PullRequest, Repository
    from runs.models import TestRun

    user = get_user_model().objects.create(username="example-dev")
    pull = PullRequest.objects.create(
        repository=Repository.objects.create(full_name="o/r"),
        number=1,
        title="t",
        head_sha="a" * 40,
        updated_at=timezone.now(),
        seen_at=timezone.now(),
    )
    common = dict(
        requested_by=user,
        requested_login="example-dev",
        project_key="p",
        strategy_key="s",
        pull=pull,
        repo="o/r",
        number=1,
        title="t",
        head_sha_at_request="a" * 40,
        author_login="x",
        role="root",
    )
    dispatched = TestRun.objects.create(
        **common, strategy_snapshot={"driver_config": {"workflow": "e2e.yml"}}
    )
    other = TestRun.objects.create(**common, strategy_snapshot={"driver_config": {}})
    kept = TestRun.objects.create(**common, runner_key="local", strategy_snapshot={})
    migration.name_runners(live_apps, None)
    keys = dict(TestRun.objects.values_list("pk", "runner_key"))
    assert keys == {dispatched.pk: "actions", other.pk: "default", kept.pk: "local"}
