"""Who may start tests where: the access rules, evaluated through the gateway (plan 6.3,
requirements 1, 2, 10 and 12, acceptance test 10)."""

import pytest
from django.test import RequestFactory

from accounts.access import Decision, decide, project_decisions, start_projects
from github.fixtures import FixtureGateway, Identity
from github.gateway import CannotCheck
from registry import get_registry
from registry.testing import CONNECTIONS
from tests.conftest import SHIPPED_FIXTURES, make_gateway

DEV = "example-dev"


class Spy(FixtureGateway):
    """Records which team and repository every access rule was evaluated on."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asked: list[tuple] = []

    def team_membership(self, org, team_slug, login):
        self.asked.append(("team", f"{org}/{team_slug}", login))
        return super().team_membership(org, team_slug, login)

    def repo_permission(self, full_name, login, user_token):
        self.asked.append(("permission", full_name, login, user_token))
        return super().repo_permission(full_name, login, user_token)


def spy(**identities) -> Spy:
    return Spy.from_path(SHIPPED_FIXTURES, identities)


class Person:
    is_authenticated = True

    def __init__(self, login):
        self.login = login

    def get_username(self):
        return self.login


def request_for(login, django_user_model=None):
    """A signed-in request with no session."""
    request = RequestFactory().get("/")
    request.user = Person(login)
    return request


def decisions(gateway, login, django_user_model, use_gateway):
    """Decided afresh: what an earlier call saved is forgotten first."""
    from housekeeping.models import AccessDecision

    use_gateway(gateway)
    AccessDecision.objects.all().delete()
    return project_decisions(request_for(login, django_user_model))


def test_a_team_rule_passes_by_membership(use_gateway, django_user_model):
    gw = make_gateway(**{DEV: Identity(teams={"nightscout/trio-codeowners"})})
    result = decisions(gw, DEV, django_user_model, use_gateway)
    assert result["trio"] == Decision(True, "you are in nightscout/trio-codeowners", involved=True)


def test_a_permission_rule_passes_by_permission(use_gateway, django_user_model):
    gw = make_gateway(**{DEV: Identity(permissions={"LoopKit/LoopWorkspace": "write"})})
    result = decisions(gw, DEV, django_user_model, use_gateway)
    assert result["loop"] == Decision(
        True, "you have write access to LoopKit/LoopWorkspace", involved=True
    )


def test_passing_one_project_leaves_the_others_view_only_with_the_reason(
    use_gateway, django_user_model
):
    gw = make_gateway(
        **{
            DEV: Identity(
                teams={"nightscout/trio-codeowners"}, permissions={"nightscout/nocturne": "read"}
            )
        }
    )
    result = decisions(gw, DEV, django_user_model, use_gateway)
    assert [k for k, d in result.items() if d.allowed] == ["trio"]
    assert result["loop"] == Decision(
        False, "Starting Loop tests needs write access to LoopKit/LoopWorkspace."
    )
    assert result["nocturne"] == Decision(
        False, "Starting Nocturne tests needs write access to nightscout/nocturne."
    )


def test_rockit_needs_write_access_to_its_root_repository(use_gateway, django_user_model):
    writer = make_gateway(**{DEV: Identity(permissions={"Nascence-Biomed/rockit": "write"})})
    result = decisions(writer, DEV, django_user_model, use_gateway)
    assert result["rockit"] == Decision(
        True, "you have write access to Nascence-Biomed/rockit", involved=True
    )
    # read, or write on another of the organisation's repositories, is not enough
    reader = make_gateway(
        **{
            DEV: Identity(
                permissions={
                    "Nascence-Biomed/rockit": "read",
                    "Nascence-Biomed/rockit-interfaces": "admin",
                }
            )
        }
    )
    result = decisions(reader, DEV, django_user_model, use_gateway)
    assert result["rockit"] == Decision(
        False, "Starting Rockit tests needs write access to Nascence-Biomed/rockit."
    )


def test_write_access_to_the_root_makes_a_person_part_of_a_project_without_letting_them_test():
    from registry.loader import load_text

    # A rule that is only a team: write access to the root is not that, but it is being part of it
    registry = load_text(
        CONNECTIONS
        + """
[projects.teamonly]
name = "Team only"
access = [{ team = "nightscout/trio-codeowners" }]
root = "o/team-only"
base_branch = "main"
discover = "none"
""",
        "test",
    )
    project = registry.project("teamonly")
    writer = make_gateway(me=Identity(permissions={"o/team-only": "write"}))
    decision = decide(project, writer, "me", None)
    assert (decision.allowed, decision.involved) == (False, True)
    reader = make_gateway(me=Identity(permissions={"o/team-only": "read"}))
    decision = decide(project, reader, "me", None)
    assert (decision.allowed, decision.involved) == (False, False)


def test_trio_takes_its_team_or_write_access_to_its_root(use_gateway, django_user_model):
    writer = make_gateway(**{DEV: Identity(permissions={"nightscout/Trio": "write"})})
    trio = decisions(writer, DEV, django_user_model, use_gateway)["trio"]
    assert (trio.allowed, trio.involved) == (True, True)
    assert trio.reason == "you have write access to nightscout/Trio"
    reader = make_gateway(**{DEV: Identity(permissions={"nightscout/Trio": "read"})})
    trio = decisions(reader, DEV, django_user_model, use_gateway)["trio"]
    assert (trio.allowed, trio.involved) == (False, False)


def test_a_team_member_and_a_writer_are_part_of_the_project_and_nobody_else_is(
    use_gateway, django_user_model
):
    gw = make_gateway(
        **{
            DEV: Identity(
                teams={"nightscout/trio-codeowners"},
                permissions={"nightscout/nocturne": "write", "LoopKit/LoopWorkspace": "triage"},
            )
        }
    )
    result = decisions(gw, DEV, django_user_model, use_gateway)
    assert {k for k, d in result.items() if d.involved} == {"trio", "nocturne"}
    # Nocturne has a rule and no test: part of it, though no test is to be started there


def test_a_team_refusal_names_the_team(use_gateway, django_user_model):
    result = decisions(make_gateway(), DEV, django_user_model, use_gateway)
    assert result["trio"] == Decision(
        False,
        "Starting Trio tests needs membership of the team nightscout/trio-codeowners "
        "or write access to nightscout/Trio.",
    )


def test_start_projects_is_the_set_of_allowed_keys(use_gateway, django_user_model):
    use_gateway(make_gateway(**{DEV: Identity(teams={"nightscout/trio-codeowners"})}))
    assert start_projects(request_for(DEV, django_user_model)) == frozenset({"trio"})
    anonymous = RequestFactory().get("/")
    from django.contrib.auth.models import AnonymousUser

    anonymous.user = AnonymousUser()
    assert start_projects(anonymous) == frozenset()


def test_the_levels_are_ordered_read_triage_write_maintain_admin():
    project = get_registry().project("loop")  # a write rule on its main repository

    def outcome(level):
        gateway = make_gateway(me=Identity(permissions={project.root: level}))
        return decide(project, gateway, "me", None).allowed

    assert [outcome(level) for level in ("read", "triage", "write", "maintain", "admin")] == [
        False,
        False,
        True,
        True,
        True,
    ]
    assert decide(project, make_gateway(), "me", None).allowed is False


def test_a_higher_rule_level_is_not_met_by_write():
    from registry.loader import load_text

    registry = load_text(
        CONNECTIONS
        + """
[projects.strict]
name = "Strict"
access = [{ permission = "maintain" }]
root = "o/strict"
base_branch = "main"
discover = "none"
""",
        "test",
    )
    project = registry.project("strict")
    levels = {}
    for level in ("write", "maintain", "admin"):
        gateway = make_gateway(me=Identity(permissions={"o/strict": level}))
        levels[level] = decide(project, gateway, "me", None)
    assert [levels[k].allowed for k in levels] == [False, True, True]
    assert levels["maintain"].reason == "you have maintain access to o/strict"
    assert levels["write"].reason == "Starting Strict tests needs maintain access to o/strict."


TEAM_AND_PERMISSION = (
    CONNECTIONS
    + """
[projects.both]
name = "Both"
access = [{ team = "nightscout/trio-codeowners" }, { permission = "triage", repo = "o/other" }]
root = "o/main"
base_branch = "main"
discover = "none"

[projects.nobody]
name = "Nobody"
access = []
root = "o/nobody"
base_branch = "main"
discover = "none"

[projects.elsewhere]
name = "Elsewhere"
access = [{ team = "other-org/reviewers" }]
root = "other-org/app"
base_branch = "main"
discover = "none"
"""
)


def test_any_one_rule_is_enough_and_an_empty_list_passes_nobody(
    use_registry, use_gateway, django_user_model
):
    use_registry(TEAM_AND_PERMISSION)
    by_team = decisions(
        make_gateway(me=Identity(teams={"nightscout/trio-codeowners"})),
        "me",
        django_user_model,
        use_gateway,
    )
    assert by_team["both"].reason == "you are in nightscout/trio-codeowners"
    by_permission = decisions(
        make_gateway(me=Identity(permissions={"o/other": "write"})),
        "me",
        django_user_model,
        use_gateway,
    )
    assert by_permission["both"].reason == "you have write access to o/other"
    neither = decisions(make_gateway(), "me", django_user_model, use_gateway)
    assert neither["both"].reason == (
        "Starting Both tests needs membership of the team nightscout/trio-codeowners "
        "or triage access to o/other."
    )
    for key in ("nobody",):
        assert by_team[key].allowed is False
        assert by_permission[key].allowed is False
    assert neither["nobody"].reason == "Nobody can start Nobody tests: no access rule is set."


def test_a_team_rule_in_an_organisation_without_the_installation_fails_closed(
    use_registry, use_gateway, django_user_model
):
    use_registry(TEAM_AND_PERMISSION)
    # Even someone the (unreachable) team lists is not let in: the rule cannot be checked
    gw = make_gateway(me=Identity(teams={"other-org/reviewers"}))
    result = decisions(gw, "me", django_user_model, use_gateway)
    assert result["elsewhere"].allowed is False
    assert result["elsewhere"].cannot_check is True
    assert result["elsewhere"].reason == (
        "Starting Elsewhere tests needs membership of the team other-org/reviewers. "
        "The rule for the team other-org/reviewers cannot be checked because "
        "osaid-review is not installed in other-org."
    )
    assert result["both"].cannot_check is False


def test_cannot_check_can_be_raised_by_any_gateway():
    class Blind(FixtureGateway):
        def team_membership(self, org, team_slug, login):
            raise CannotCheck("no installation")

    project = get_registry().project("trio")
    decision = decide(project, Blind.from_path(SHIPPED_FIXTURES, {}), "me", None)
    assert decision.allowed is False and decision.cannot_check is True


def test_rules_are_only_ever_evaluated_on_the_projects_repository_or_team(
    use_gateway, django_user_model
):
    """Requirement 12: everyone administers their own fork, so no pull request's repository
    is ever asked about. There is no pull request argument at all."""
    gw = spy(**{DEV: Identity(permissions={"nightscout/nocturne": "read"})})
    result = decisions(gw, DEV, django_user_model, use_gateway)
    assert result["nocturne"].allowed is False
    assert gw.asked == [
        ("team", "nightscout/trio-codeowners", DEV),
        # Trio has only a team rule: write access to its root is asked about for Your projects
        ("permission", "nightscout/Trio", DEV, None),
        ("permission", "LoopKit/LoopWorkspace", DEV, None),
        ("permission", "nightscout/nocturne", DEV, None),
        ("permission", "Nascence-Biomed/rockit", DEV, None),
        ("permission", "open-source-aid/guidelines", DEV, None),
        ("permission", "nightscout/ESP-Sim", DEV, None),
        ("permission", "jwoglom/faketandem", DEV, None),
        ("permission", "LoopKit/pod", DEV, None),
    ]
    # example-dev owns example-dev/nocturne and so administers it; that changed nothing above
    assert gw.repo_permission("example-dev/nocturne", DEV, None) == "admin"


def test_the_decision_function_takes_no_pull_request():
    import inspect

    assert list(inspect.signature(decide).parameters) == ["project", "gateway", "login", "token"]
    assert list(inspect.signature(start_projects).parameters) == ["request"]


NO_INSTALLATION = (
    CONNECTIONS
    + """
[projects.plain]
name = "Plain"
access = [{ permission = "write" }]
root = "LoopKit/LoopWorkspace"
base_branch = "main"
discover = "none"
"""
)


def test_acceptance_10_a_permission_rule_works_without_an_installation(
    use_registry, use_gateway, django_user_model
):
    use_registry(NO_INSTALLATION)
    gw = spy(
        writer=Identity(permissions={"LoopKit/LoopWorkspace": "write"}),
        reader=Identity(permissions={"LoopKit/LoopWorkspace": "read"}),
    )
    # osaid-review is not installed on that repository, or in its organisation
    assert gw.installed_orgs == {"nightscout", "nascence-biomed"}
    assert "loopkit" not in gw.installed_orgs
    assert decisions(gw, "writer", django_user_model, use_gateway)["plain"].allowed is True
    refused = decisions(gw, "reader", django_user_model, use_gateway)["plain"]
    assert refused == Decision(
        False, "Starting Plain tests needs write access to LoopKit/LoopWorkspace."
    )
    assert {call[0] for call in gw.asked} == {"permission"}


# ---------------------------------------------------------------- saved, read by housekeeping


class OwnTokenOnly(FixtureGateway):
    """GitHub as it is where the App is not installed on LoopKit/LoopWorkspace: a permission
    there is told only to the person's own token."""

    def answers_permission(self, full_name):
        return full_name.lower() != "loopkit/loopworkspace"

    def repo_permission(self, full_name, login, user_token):
        if not self.answers_permission(full_name) and user_token is None:
            return "none"
        return super().repo_permission(full_name, login, user_token)


BOTH_KINDS = (
    NO_INSTALLATION
    + """
[projects.team]
name = "Team"
access = [{ team = "nightscout/trio-codeowners" }]
root = "nightscout/Trio"
base_branch = "main"
discover = "none"
"""
)


def test_housekeeping_keeps_what_only_a_sign_in_could_read_and_reads_the_rest_again(
    use_registry, use_gateway, django_user_model
):
    from accounts import access
    from housekeeping.models import AccessDecision

    use_registry(BOTH_KINDS)
    gw = use_gateway(
        OwnTokenOnly.from_path(
            SHIPPED_FIXTURES,
            {
                DEV: Identity(
                    teams={"nightscout/trio-codeowners"},
                    permissions={"LoopKit/LoopWorkspace": "write"},
                )
            },
        )
    )
    user = django_user_model.objects.create(username=DEV)
    # signing in reads both with the person's own token
    access.save(DEV, access.BROWSER, access.decide_all(gw, DEV, "ghu_own", {}))

    gw.identities[DEV].teams.clear()
    assert access.refresh_everyone() == "1 people checked"
    browser = {
        k: d["allowed"] for k, d in AccessDecision.objects.get(kind="browser").decisions.items()
    }
    app = {k: d["allowed"] for k, d in AccessDecision.objects.get(kind="app").decisions.items()}
    assert browser == {"plain": True, "team": False}  # the sign-in's answer, and the team's now
    assert app == {"plain": False, "team": False}  # a token only has what the App can read

    # someone with no browser answers saved gets none: their next page reads them as they sign in
    AccessDecision.objects.filter(kind="browser").delete()
    access.refresh(user)
    assert not AccessDecision.objects.filter(kind="browser").exists()


def _own_token(use_registry, use_gateway, **identity):
    use_registry(BOTH_KINDS)
    return use_gateway(OwnTokenOnly.from_path(SHIPPED_FIXTURES, {DEV: Identity(**identity)}))


WRITER = {"LoopKit/LoopWorkspace": "write"}
CODEOWNER = {"nightscout/trio-codeowners"}


def test_reading_access_again_after_the_token_expired_takes_no_silence_for_a_no(
    db, use_registry, use_gateway
):
    from accounts import access

    gw = _own_token(use_registry, use_gateway, teams=set(CODEOWNER), permissions=WRITER)
    access.save(DEV, access.BROWSER, access.decide_all(gw, DEV, "ghu_own", {}))
    gw.identities[DEV].teams.clear()
    access.expire(request_for(DEV))  # the request has no token, as once it expired
    result = project_decisions(request_for(DEV))
    assert result["plain"].allowed and result["plain"].involved  # as their sign-in read it
    assert not result["team"].allowed  # the App can say


def test_a_project_added_since_the_sign_in_is_not_known_and_the_others_stay(
    db, use_registry, use_gateway
):
    from accounts import access

    gw = _own_token(use_registry, use_gateway, teams=set(CODEOWNER), permissions=WRITER)
    before = access.decide_all(gw, DEV, "ghu_own", {})
    del before["team"]
    access.save(DEV, access.BROWSER, before)
    result = project_decisions(request_for(DEV))
    assert result["plain"].allowed and result["team"].allowed

    before = access.decide_all(gw, DEV, "ghu_own", {})
    del before["plain"]
    access.save(DEV, access.BROWSER, before)
    plain = project_decisions(request_for(DEV))["plain"]
    assert not plain.allowed and plain.sign_in and plain.cannot_check
    assert plain.reason.startswith("Sign in with GitHub again")


def test_deciding_now_without_the_token_asks_for_a_sign_in_and_saves_no_refusal(
    db, use_registry, use_gateway
):
    from accounts import access

    gw = _own_token(use_registry, use_gateway, teams=set(CODEOWNER), permissions=WRITER)
    answers = access.decide_all(gw, DEV, "ghu_own", {})
    access.save(DEV, access.BROWSER, answers)
    request = request_for(DEV)
    with pytest.raises(access.SignInAgain):
        access.decide_now(request, "plain")
    assert access.saved(DEV, access.BROWSER)[0] == answers
    assert access.needs_sign_in(request, "plain") and not access.needs_sign_in(request, "team")

    assert access.decide_now(request, "team").allowed  # the App can say
    gw.identities[DEV].teams.clear()
    assert not access.decide_now(request_for(DEV), "team").allowed


def test_an_api_token_is_refused_there_as_before_and_not_asked_to_sign_in(
    db, use_registry, use_gateway
):
    from accounts import access

    _own_token(use_registry, use_gateway, permissions=WRITER)
    request = request_for(DEV)
    request.api_token = object()
    decision = access.decide_now(request, "plain")
    assert not decision.allowed and "only a browser session can confirm" in decision.reason
    assert not access.needs_sign_in(request, "plain")


def test_a_page_reads_the_saved_answers_once_and_asks_github_nothing(
    use_gateway, django_user_model
):
    from accounts import access

    gw = use_gateway(spy(**{DEV: Identity(teams={"nightscout/trio-codeowners"})}))
    request = request_for(DEV)
    first = project_decisions(request)
    assert gw.asked
    gw.asked.clear()
    assert project_decisions(request) is first  # once per request
    assert project_decisions(request_for(DEV)) == first  # and from the saved row after
    assert gw.asked == []
    assert access.saved(DEV, access.BROWSER)[0] == first
