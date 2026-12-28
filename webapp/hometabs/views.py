"""Changing one's tabs: every button and drag of the tab bar posts here (`/tabs/`). What is in
one's Your projects is chosen on that page and posted to `/tabs/yours/`, and which repositories
a project's or a group's tab lists on that tab's page, posted to `/tabs/repos/`.

A form post (no JavaScript, or a button in the caret panel) is answered with a redirect back to
the page it came from (`next`, which must be an address on this site), or to a new group's page.
A drag posts the same form with `X-Requested-With: fetch` and is answered with the tab bar
itself, rendered afresh, so the page can swap it in without reloading. A change that cannot be
made is said in the tab bar's panel."""

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import store
from .layout import (
    EXCLUDE,
    HOME_PATH,
    MINE,
    ONLY,
    USUAL,
    Editor,
    RepoRule,
    TabChangeError,
    group_id,
    group_path,
    repo_rule,
)

NOTICE_KEY = "tabs_notice"
REPOS_NOTICE_KEY = "tab_repos_notice"  # [tab id, the words], for that tab's page
FETCH_HEADER = "fetch"
GROUP_OPS = ("group_new", "group_edit")
# What the Your projects form sends for each project
YOURS = {"auto": None, "in": True, "out": False}


def _next(request: HttpRequest) -> str:
    wanted = request.POST.get("next", "")
    if wanted.startswith("/") and url_has_allowed_host_and_scheme(
        wanted, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return wanted
    return HOME_PATH


def _number(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise TabChangeError("That group no longer exists.") from None


def _apply(request: HttpRequest, editor: Editor) -> str | None:
    """Make the change the form asks for; the address to go to when it is not back where it
    came from."""
    form = request.POST
    op = form.get("op", "")
    tab = form.get("tab", "")
    if op == "order":
        editor.order(i for i in form.get("order", "").split(",") if i)
    elif op == "show":
        editor.show(tab)
    elif op == "hide":
        editor.hide(tab)
    elif op == "up":
        editor.move(tab, -1)
    elif op == "down":
        editor.move(tab, 1)
    elif op == "default":
        editor.make_default(tab)
    elif op == "group_new":
        number = editor.add_group(
            form.get("name", ""), form.getlist("projects"), form.getlist("repos")
        )
        return group_path(number)
    elif op == "group_edit":
        editor.edit_group(
            _number(form.get("group", "")),
            form.get("name", ""),
            form.getlist("projects"),
            form.getlist("repos"),
        )
    elif op == "group_delete":
        editor.delete_group(_number(form.get("group", "")))
    else:
        raise TabChangeError("Nothing was changed.")
    return None


def _group_left_out(request: HttpRequest, editor: Editor) -> tuple[str, RepoRule | None] | None:
    """The repositories the group form leaves out of the projects ticked in it (`exclude:<key>`),
    as the new or edited group's choice of repositories: (tab id, rule), or None to leave the
    choice as it is (the form did not offer it, or the tab lists only chosen ones)."""
    form = request.POST
    op = form.get("op", "")
    if op not in GROUP_OPS or not form.get("exclusions"):
        return None
    number = editor.next_group - 1 if op == "group_new" else _number(form.get("group", ""))
    group = next(g for g in editor.groups if g.number == number)
    before = None
    if op == "group_edit":
        before = store.repo_rules(request.user).get(group_id(number))
    if before and before.mode == ONLY:
        return None
    picked = [name for key in group.projects for name in form.getlist(f"exclude:{key}")]
    if before:
        # one left out in the tab's menu that only a single picked repository brings in has no
        # box here: it stays out while the group keeps that repository
        old = store.layout_for(request).group(number)
        of_projects = {n.lower() for n in store.usual_repos(request, group.projects)}
        kept = {n.lower() for n in group.repos} & {n.lower() for n in old.repos}
        picked += [n for n in before.repos if n.lower() in kept - of_projects]
    offered = store.usual_repos(request, group.projects, group.repos)
    return group_id(number), repo_rule(EXCLUDE, picked, offered, before)


@require_POST
def edit(request: HttpRequest) -> HttpResponse:
    by_fetch = request.headers.get("X-Requested-With") == FETCH_HEADER
    go = _next(request)
    if request.POST.get("op") == "reset":
        store.reset(request)
    else:
        picks_repos = request.POST.get("op") in GROUP_OPS
        repos = store.group_choices(request).repo_names if picks_repos else ()
        editor = Editor(store.visible_registry(request), store.layout_for(request), repos)
        try:
            elsewhere = _apply(request, editor)
            left_out = _group_left_out(request, editor)
        except TabChangeError as error:
            request.session[NOTICE_KEY] = str(error)
        else:
            store.save(request, editor.saved())
            if left_out:
                store.save_repo_rule(request.user, *left_out)
            if elsewhere and not by_fetch:
                go = elsewhere
    if by_fetch:
        html = render_to_string(
            "hometabs/_tabbar.html",
            {
                "project_bar_current": request.POST.get("current", ""),
                "tabs_next": go,
            },
            request=request,
        )
        return HttpResponse(html)
    return HttpResponseRedirect(go)


def _asked_rule(request: HttpRequest, tab, suffix: str, before: RepoRule | None):
    """The RepoRule the fields `mode`, `exclude` and `repos` (each with `suffix`) ask for, for
    the repositories of `tab` (hometabs.layout.Tab)."""
    mode = request.POST.get(f"mode{suffix}", "")
    picked = request.POST.getlist(f"{'repos' if mode == ONLY else 'exclude'}{suffix}")
    if mode == ONLY:
        offered = store.group_choices(request).repo_names
    elif tab.group:
        offered = store.usual_repos(request, tab.group.projects, tab.group.repos)
    else:
        offered = store.usual_repos(request, (tab.id,))
    return repo_rule(mode, picked, offered, before)


def _save_yours_repos(request: HttpRequest) -> None:
    """Each project's repositories in Your projects. One that cannot be saved is said on that
    page, and the others are saved."""
    layout = store.layout_for(request)
    before = store.yours_repo_overrides(request.user)
    problems = []
    for key in store.visible_registry(request).project_keys:
        mode = request.POST.get(f"mode:{key}")
        tab = layout.tab(key)
        if mode is None or tab is None:
            continue
        if mode == "tab":
            rule = None
        else:
            try:
                rule = _asked_rule(request, tab, f":{key}", before.get(key))
            except TabChangeError as error:
                problems.append(f"{tab.label}: {error}")
                continue
            rule = rule or RepoRule(USUAL, ())  # not the tab's: the usual ones
        store.save_repo_rule(request.user, store.YOURS_PREFIX + key, rule)
    if problems:
        request.session[REPOS_NOTICE_KEY] = [MINE, " ".join(problems)]


@require_POST
def choose_yours(request: HttpRequest) -> HttpResponse:
    """Save which projects are in the person's Your projects (`project:<key>` = auto, in or out)
    and which repositories of each it lists (`mode:<key>` = tab, default, exclude with
    `exclude:<key>`, or only with `repos:<key>`). `op=reset` puts every project back to
    automatic, `op=reset_repos` every project's repositories back to what its tab lists. Only
    projects the person may see are taken."""
    if request.user.is_authenticated:
        if request.POST.get("op") == "reset":
            store.reset_yours_choices(request.user)
        elif request.POST.get("op") == "reset_repos":
            store.reset_yours_repos(request.user)
        else:
            choices = {}
            for key in store.visible_registry(request).project_keys:
                wanted = request.POST.get(f"project:{key}", "")
                if wanted in YOURS:
                    choices[key] = YOURS[wanted]
            store.save_yours_choices(request.user, choices)
            _save_yours_repos(request)
    return HttpResponseRedirect(_next(request))


@require_POST
def choose_repos(request: HttpRequest) -> HttpResponse:
    """Save which repositories one project's or group's tab lists for the person (`tab`, `mode` =
    default, exclude with `exclude`, or only with `repos`). Only tabs they have are taken, and
    only repositories of projects they may see."""
    if request.user.is_authenticated:
        tab = store.layout_for(request).tab(request.POST.get("tab", ""))
        if tab is not None and tab.kind != "builtin":
            try:
                before = store.repo_rules(request.user).get(tab.id)
                rule = _asked_rule(request, tab, "", before)
            except TabChangeError as error:
                request.session[REPOS_NOTICE_KEY] = [tab.id, str(error)]
            else:
                store.save_repo_rule(request.user, tab.id, rule)
    return HttpResponseRedirect(_next(request))
