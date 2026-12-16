"""The admin at /admin/ (osaid_review.adminsite, docs/admin.md): who gets in, that every model can
be looked at and the app's own records cannot be changed, and the pages that grant access."""

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.core.management import CommandError, call_command
from django.urls import reverse

from accounts import grants
from github.fixtures import Identity, simulate_outage
from registry import get_registry
from tests.conftest import make_gateway

TRIO_TEAM = "nightscout/trio-codeowners"
PRIVATE_REPOS = (
    "Nascence-Biomed/rockit",
    "Nascence-Biomed/rockit-interfaces",
    "Nascence-Biomed/example-archived",
    "example-org/private-kit",
)


@pytest.fixture
def people(use_gateway):
    """GitHub lets "boss", "helper" and "someone" in by the first project's team; "outsider"
    passes nothing. The three can read every private repository, so the admin shows them all
    (tests/test_repo_access.py has an administrator who cannot)."""
    member = Identity(teams={TRIO_TEAM}, permissions=dict.fromkeys(PRIVATE_REPOS, "read"))
    return use_gateway(
        make_gateway(boss=member, helper=member, someone=member, outsider=Identity())
    )


@pytest.fixture
def boss(client, people, django_user_model):
    """A superuser, signed in."""
    user = django_user_model.objects.create_superuser("boss")
    client.force_login(user)
    return user


def body(response) -> str:
    return response.content.decode()


def group_for(project_key: str) -> Group:
    """The group sync made for the project (the first that carries its permission)."""
    grants.sync()
    return Group.objects.filter(permissions=grants.permission(project_key)).order_by("pk")[0]


# ---------------------------------------------------------------- who gets in


def test_nobody_signed_in_is_sent_to_sign_in_and_sees_no_admin_form(client):
    response = client.get("/admin/")
    assert response.status_code == 302
    assert response["Location"] == "/accounts/login/?next=%2Fadmin%2F"
    assert client.get("/admin/login/").status_code == 302  # the gate, not a password form


def test_a_signed_in_person_who_is_not_staff_is_refused(client, people, django_user_model):
    client.force_login(django_user_model.objects.create_user("someone"))
    response = client.get("/admin/")
    assert response.status_code == 302 and response["Location"].startswith("/admin/login/")
    refused = client.get(response["Location"])
    assert refused.status_code == 403
    assert "The admin is for osaid-review's administrators." in body(refused)
    assert "password" not in body(refused).lower()
    assert client.get("/admin/auth/user/").status_code == 302
    assert "Admin" not in body(client.get("/strategies/"))


def test_staff_get_in_and_see_only_what_their_permissions_allow(client, people, django_user_model):
    helper = django_user_model.objects.create_user("helper", is_staff=True)
    client.force_login(helper)
    page = body(client.get("/admin/"))
    assert "have permission to view or edit anything." in page
    assert "Who may start tests" not in page
    assert client.get("/admin/runs/testrun/").status_code == 403

    helper.user_permissions.add(Permission.objects.get(codename="view_testrun"))
    assert client.get("/admin/runs/testrun/").status_code == 200
    assert client.get("/admin/auth/user/").status_code == 403
    assert 'href="/admin/"' in body(client.get("/strategies/"))  # the header's Admin link


def test_being_staff_lets_nobody_past_the_gate(client, people, django_user_model):
    client.force_login(django_user_model.objects.create_superuser("outsider"))
    assert client.get("/admin/").status_code == 403  # the gate's refusal: no project lets them in
    assert client.get("/admin/").status_code == 302  # and they were signed out


def test_the_admin_has_no_passwords_and_signing_out_is_the_apps(client, boss):
    assert client.get("/admin/password_change/").status_code == 404
    assert client.get("/admin/login/")["Location"] == "/admin/"
    assert client.get("/admin/logout/").status_code == 405
    assert client.post("/admin/logout/")["Location"] == "/"
    assert client.get("/admin/").status_code == 302


# ---------------------------------------------------------------- the index


def test_the_index_says_who_may_start_tests_and_groups_the_models_by_purpose(client, boss):
    group_for("loop").user_set.add(boss)
    page = body(client.get("/admin/"))
    assert "Who may start tests" in page
    assert "Members of the team <code>nightscout/trio-codeowners</code>" in page
    assert f'<a href="/admin/auth/group/{group_for("loop").pk}/change/">Loop testers</a>' in page
    assert "(1 member)" in page and "(0 members)" in page
    sections = ["People and access", "Tests and reviews", "Pull requests", "API and MCP", "Records"]
    assert sorted(sections, key=page.index) == sections
    for name in ("Users", "Test runs", "Agentic reviews", "Audit events", "API tokens"):
        assert f">{name}</a>" in page
    for gone in ("Email addresses", "Social applications", "Social application tokens"):
        assert gone not in page


# ---------------------------------------------------------------- every model, read only


def test_every_model_the_app_saves_is_in_the_admin():
    from django.apps import apps

    ours = {"runs", "autofill", "reviews", "pulls", "tokens", "housekeeping", "auth"}
    missing = [
        model._meta.label
        for model in apps.get_models()
        if model._meta.app_label in ours
        and model._meta.label != "auth.Permission"
        and not admin.site.is_registered(model)
    ]
    assert missing == []


def test_every_list_and_every_record_opens(local_client):
    """Offline local mode with its demo data, as example-dev (staff there): every model's list,
    its search, and the page of one record of each."""
    from runs.models import AuditEvent, TestRun

    call_command("seed_demo", verbosity=0)
    assert local_client.get("/admin/").status_code == 200
    run = TestRun.objects.first()
    AuditEvent.objects.create(action=AuditEvent.START, login="example-dev", run=run, pull=run.pull)
    opened = 0
    for model in admin.site._registry:
        name = f"admin:{model._meta.app_label}_{model._meta.model_name}"
        assert local_client.get(reverse(f"{name}_changelist")).status_code == 200, model
        assert local_client.get(reverse(f"{name}_changelist"), {"q": "a"}).status_code == 200, model
        record = model.objects.first()
        if record is not None:
            page = local_client.get(reverse(f"{name}_change", args=[record.pk]))
            assert page.status_code == 200, model
            opened += 1
    assert opened >= 8  # users, groups, runs, audit events, pull requests, repositories...


def test_the_links_between_records_lead_to_filtered_lists(local_client, django_user_model):
    call_command("seed_demo", verbosity=0)
    local_client.get("/admin/")
    user = django_user_model.objects.get(username="example-dev")
    page = body(local_client.get(f"/admin/auth/user/{user.pk}/change/"))
    link = f"/admin/runs/testrun/?requested_by__id__exact={user.pk}"
    assert link in page
    listed = local_client.get(link)
    assert listed.status_code == 200 and "?e=1" not in listed.get("Location", "")
    assert local_client.get("/admin/runs/auditevent/", {"login": "example-dev"}).status_code == 200


def test_the_apps_own_records_cannot_be_added_changed_or_deleted(local_client):
    from runs.models import AuditEvent, TestRun

    call_command("seed_demo", verbosity=0)
    AuditEvent.objects.create(action=AuditEvent.START, login="example-dev")
    local_client.get("/admin/")  # sets the CSRF cookie
    token = {"csrfmiddlewaretoken": local_client.cookies["csrftoken"].value}
    for model in (TestRun, AuditEvent):
        name = f"admin:{model._meta.app_label}_{model._meta.model_name}"
        record = model.objects.first()
        before = model.objects.count()
        assert local_client.get(reverse(f"{name}_add")).status_code == 403
        for action in ("change", "delete"):
            url = reverse(f"{name}_{action}", args=[record.pk])
            assert local_client.post(url, token).status_code == 403
        assert model.objects.count() == before
        page = body(local_client.get(reverse(f"{name}_change", args=[record.pk])))
        assert 'name="_save"' not in page and "deletelink" not in page


def test_a_run_links_to_its_page_and_shows_its_json_indented(local_client):
    from runs.models import TestRun

    call_command("seed_demo", verbosity=0)
    run = TestRun.objects.exclude(options=[]).first()
    page = body(local_client.get(f"/admin/runs/testrun/{run.pk}/change/"))
    assert f'href="/runs/{run.pk}/"' in page
    assert '<pre class="json">' in page
    assert f"/admin/pulls/pullrequest/{run.pull_id}/change/" in page


def test_a_tokens_digest_is_never_shown(client, boss):
    from django.utils import timezone

    from tokens.models import ApiToken

    token = ApiToken.objects.create(
        user=boss,
        name="a script",
        prefix="osr_abcd",
        digest="d" * 64,
        expires_at=timezone.now() + timezone.timedelta(days=1),
    )
    page = body(client.get(f"/admin/tokens/apitoken/{token.pk}/change/"))
    assert "osr_abcd" in page and "d" * 64 not in page
    assert "d" * 64 not in body(client.get("/admin/tokens/apitoken/"))


# ---------------------------------------------------------------- users


def test_a_person_is_added_by_github_login_with_no_password(client, boss, django_user_model):
    page = body(client.get("/admin/auth/user/add/"))
    assert "GitHub login" in page and "password" not in page.lower()
    response = client.post("/admin/auth/user/add/", {"username": "new-person", "_continue": "1"})
    assert response.status_code == 302
    added = django_user_model.objects.get(username="new-person")
    assert not added.has_usable_password() and not added.is_staff

    for bad in ("New-Person", "not a login", "-dash", "x" * 40):
        assert client.post("/admin/auth/user/add/", {"username": bad}).status_code == 200
    assert django_user_model.objects.count() == 2


def test_a_users_page_shows_both_ways_in_side_by_side(client, boss, django_user_model):
    someone = django_user_model.objects.create_user("someone")
    someone.groups.add(group_for("loop"))
    page = body(client.get(f"/admin/auth/user/{someone.pk}/change/"))
    assert "People with write access to <code>LoopKit/LoopWorkspace</code>" in page
    assert f'<a href="/admin/auth/group/{group_for("loop").pk}/change/">Loop testers</a>' in page
    others = len(get_registry().projects) - 1
    assert page.count('<span class="quiet">No</span>') == others  # every other project
    assert f"/admin/auth/user/{someone.pk}/access/" in page
    assert 'name="password"' not in page and 'name="email"' not in page

    listed = body(client.get("/admin/auth/user/"))
    assert "Allowed by hand" in listed and ">Loop<" in listed.replace("\n", "")
    only = body(client.get("/admin/auth/user/", {"granted": "loop"}))
    assert "someone" in only and "1 user" in only


def test_asking_github_about_a_person_shows_its_answer_beside_the_grant(
    client, boss, django_user_model
):
    someone = django_user_model.objects.create_user("someone")
    someone.groups.add(group_for("loop"))
    page = body(client.get(f"/admin/auth/user/{someone.pk}/access/"))
    assert '<span class="yes">Passes</span>: you are in nightscout/trio-codeowners' in page
    # all but Trio, whose team the fixture's person is in (Loop's grant does not change GitHub's no)
    assert page.count('<span class="no">Does not pass</span>') == len(get_registry().projects) - 1
    assert "Loop testers</a>" in page
    assert client.get("/admin/auth/user/99999/access/").status_code == 404


def test_asking_github_during_an_outage_says_so_and_still_shows_the_grants(
    client, boss, django_user_model
):
    someone = django_user_model.objects.create_user("someone")
    every = [group_for(key) for key in get_registry().project_keys]
    someone.groups.add(*every)
    boss.groups.add(*every)  # so the gate holds
    simulate_outage(True)
    page = body(client.get(f"/admin/auth/user/{someone.pk}/access/"))
    assert "GitHub could not be reached just now" in page
    assert "GitHub says" not in page and "Trio testers</a>" in page


def test_only_a_superuser_hands_out_the_admin_itself(client, people, django_user_model):
    helper = django_user_model.objects.create_user("helper", is_staff=True)
    helper.user_permissions.add(
        *Permission.objects.filter(codename__in=["view_user", "change_user"])
    )
    client.force_login(helper)
    page = body(client.get(f"/admin/auth/user/{helper.pk}/change/"))
    assert 'name="groups"' in page
    for field in ("is_superuser", "is_staff", "user_permissions"):
        assert f'name="{field}"' not in page
    client.post(
        f"/admin/auth/user/{helper.pk}/change/",
        {"is_active": "on", "is_superuser": "on", "groups": []},
    )
    helper.refresh_from_db()
    assert not helper.is_superuser


# ---------------------------------------------------------------- groups


def test_a_groups_members_are_chosen_on_its_own_page_and_that_grants_access(
    client, boss, django_user_model
):
    from accounts.access import granted_decisions

    someone = django_user_model.objects.create_user("someone")
    group = group_for("loop")
    page = body(client.get(f"/admin/auth/group/{group.pk}/change/"))
    assert "Its members may start Loop tests, autofills and agentic reviews" in page
    assert 'name="users"' in page

    kept = [str(perm.pk) for perm in group.permissions.all()]
    form = {"name": group.name, "users": [str(someone.pk)], "permissions": kept}
    assert client.post(f"/admin/auth/group/{group.pk}/change/", form).status_code == 302
    assert list(group.user_set.all()) == [someone]
    assert granted_decisions(someone)["loop"].allowed

    form["users"] = []
    client.post(f"/admin/auth/group/{group.pk}/change/", form)
    assert not group.user_set.exists() and granted_decisions(someone) == {}

    listed = body(client.get("/admin/auth/group/"))
    assert "Loop tests" in listed and "Lets its members start" in listed


def test_what_changes_in_the_admin_is_in_its_log(client, boss, django_user_model):
    someone = django_user_model.objects.create_user("someone")
    group = group_for("trio")
    kept = [str(perm.pk) for perm in group.permissions.all()]
    client.post(
        f"/admin/auth/group/{group.pk}/change/",
        {"name": group.name, "users": [str(someone.pk)], "permissions": kept},
    )
    page = body(client.get("/admin/admin/logentry/"))
    assert "Trio testers" in page and "Changed Members." in page


# ---------------------------------------------------------------- administrators


def test_make_admin_makes_and_unmakes_an_administrator(db, django_user_model, capsys):
    call_command("make_admin", "new-boss")
    made = django_user_model.objects.get(username="new-boss")
    assert made.is_staff and made.is_superuser and not made.has_usable_password()
    assert "they have not signed in yet" in capsys.readouterr().out

    call_command("make_admin", "NEW-BOSS", "--revoke")  # found whatever the case
    made.refresh_from_db()
    assert not made.is_staff and not made.is_superuser
    assert django_user_model.objects.count() == 1

    with pytest.raises(CommandError):
        call_command("make_admin", "not a login")
    with pytest.raises(CommandError):
        call_command("make_admin", "nobody-here", "--revoke")


def test_locally_the_user_the_file_marks_as_staff_is_an_administrator(
    local_client, django_user_model
):
    assert local_client.get("/admin/").status_code == 200
    first = django_user_model.objects.get(username="example-dev")
    assert first.is_staff and first.is_superuser
    assert "Local: offline fixtures" in body(local_client.get("/admin/"))

    local_client.get("/")
    token = local_client.cookies["csrftoken"].value
    local_client.post(
        "/accounts/local/switch/",
        {"login": "another-example", "next": "/", "csrfmiddlewaretoken": token},
    )
    assert local_client.get("/strategies/").status_code == 200
    other = django_user_model.objects.get(username="another-example")
    assert not other.is_staff
    assert local_client.get("/admin/", follow=True).status_code == 403
