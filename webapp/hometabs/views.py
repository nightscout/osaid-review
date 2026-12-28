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
from .layout import HOME_PATH, ONLY, Editor, TabChangeError, group_path, repo_rule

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
        except TabChangeError as error:
            request.session[NOTICE_KEY] = str(error)
        else:
            store.save(request, editor.saved())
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


@require_POST
def choose_yours(request: HttpRequest) -> HttpResponse:
    """Save which projects are in the person's Your projects (`project:<key>` = auto, in or out),
    or put them all back to automatic (`op=reset`). Only projects the person may see are taken."""
    if request.user.is_authenticated:
        if request.POST.get("op") == "reset":
            store.reset_yours_choices(request.user)
        else:
            choices = {}
            for key in store.visible_registry(request).project_keys:
                wanted = request.POST.get(f"project:{key}", "")
                if wanted in YOURS:
                    choices[key] = YOURS[wanted]
            store.save_yours_choices(request.user, choices)
    return HttpResponseRedirect(_next(request))


@require_POST
def choose_repos(request: HttpRequest) -> HttpResponse:
    """Save which repositories one project's or group's tab lists for the person (`tab`, `mode` =
    default, exclude with `exclude`, or only with `repos`). Only tabs they have are taken, and
    only repositories of projects they may see."""
    if request.user.is_authenticated:
        tab = store.layout_for(request).tab(request.POST.get("tab", ""))
        if tab is not None and tab.kind != "builtin":
            mode = request.POST.get("mode", "")
            picked = request.POST.getlist("repos" if mode == ONLY else "exclude")
            offered = (
                store.group_choices(request).repo_names
                if mode == ONLY
                else store.usual_repos(request, tab)
            )
            try:
                rule = repo_rule(mode, picked, offered, store.repo_rules(request.user).get(tab.id))
            except TabChangeError as error:
                request.session[REPOS_NOTICE_KEY] = [tab.id, str(error)]
            else:
                store.save_repo_rule(request.user, tab.id, rule)
    return HttpResponseRedirect(_next(request))
