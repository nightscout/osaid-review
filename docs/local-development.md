# Running osaid-review on your machine

```sh
./run_local_testdata.sh     # invented data; needs uv; serves http://localhost:8000/ (PORT=8800 to change)
./run_local_gh.sh           # real GitHub data, read with the GitHub CLI's session (gh auth login first)
```

No configuration, beyond a signed-in GitHub CLI for the second. Each builds `.venv` from the
locked requirements, migrates its SQLite database under `data/` and loads invented demo data.
`run_local_testdata.sh` signs you in as an invented person; `run_local_gh.sh` as the GitHub CLI's
account. With `run_local_testdata.sh`, a strip at the top of every page says the data is fake, so a
screenshot is never mistaken for the real tool. With `run_local_gh.sh` the data and the runs are
real, so there is no strip; the confirm page says that starting a test starts a real run.

## Modes

| Mode | Run | GitHub data | Starting a test |
|---|---|---|---|
| Offline | `./run_local_testdata.sh` | Invented, from `webapp/fixtures/github.toml` | A stand-in that walks a run through its steps on a timer (`FAKE_DRIVER_STEP_SECONDS`, default 5), and the confirm page asks how it should end. The only mode that fakes a run |
| Live read | `./run_local_gh.sh` | Real repositories, pull requests and forks, read with the GitHub CLI's session | **Real: the runner's own backend, on real machines, as your GitHub CLI account.** GitHub Actions dispatches the strategy's workflow (which works only where that account has write access to the strategy's repository), and "This computer" runs here (below). The confirm page says so |

Nothing fakes a run on a real pull request. There used to be a separate live-runs mode
(`LOCAL_REAL_RUNS=1 ./run_local_gh.sh`) for real runs, while live read faked them; live read
starts them itself now, and `LOCAL_REAL_RUNS` is gone. The mode kept its name, which names its
data folder.

**Autofill.** Offline a stand-in fills in a test's form: it reads no code, takes about ten
seconds, and answers with the form's defaults and steps made from the title. In live read it is
the real thing: `claude -p` with this computer's Claude Code login (or `CLAUDE_CODE_OAUTH_TOKEN`
when it is set), reading the pull request and its code, at that account's cost; with no `claude`
command installed there is no Autofill button. Its files are in `autofill/<id>/` in the mode's
data folder. README "Autofill" says what it may do.

**This computer.** A test can also run here, on the computer the app runs on (a `local_process`
runner: for Trio and Loop, `./trio-test-harness job run` in your trio-test-harness checkout,
`~/repos/trio-test-harness` or the folder `TRIO_TEST_HARNESS_DIR` names). It is offered in every
local mode unless `LOCAL_RUNS=0`, and when deployed only with `LOCAL_RUNS=1`. Offline the stand-in
runs it, as everything else; in live read it is real: it checks out and builds the
pull request on this machine, with your own git, GitHub CLI and Claude logins, and the confirm page
says so in red. Each run's log, exit code and results are in `local-runs/<run id>/` in the mode's data folder.
A harness checkout from before 29 December 2026 needs a `git pull` to take a thinking level: its
`job run` refuses the `claude_effort` input. One from before 30 December 2026 refuses Trio's `cgm`
and `nightscout` too (the emulated Libre 3 and the local Nightscout). "Command to copy" gives the
same command to run yourself, in any mode, to anyone who can see the pull request.

Real GitHub sign-in is phase 2 and is not described here.

Each mode keeps its own database and reports: offline in `data/`, live read in `data/live-read/`
(a `data/live-runs/` left by the old live-runs mode is no longer read). So invented pull requests
and demo runs never mix with real ones, and switching mode is only a matter of which script you
run. Neither script is turned into another mode by a `GITHUB_TOKEN` exported in your shell. In live read the Runs page starts empty,
because the demo runs belong to the invented pull requests. `DATA_DIR` chooses another folder.

In live read, every GitHub read goes through the gateway (`webapp/github/`), which
asks the GitHub CLI for the session's token (`gh auth token --hostname github.com`) itself: when
it first needs it, again after a minute, and at once when GitHub refuses it. So a `gh auth login`
or `gh auth switch` is picked up without a restart, and a signed-out CLI shows on the pages as
GitHub being unreachable. `LOCAL_GITHUB_AUTH=gh` is what `run_local_gh.sh` sets for this; a
`GITHUB_TOKEN` set without it is read instead, for running `manage.py` by hand.

With the CLI's session you are the CLI's account, not an invented person: the header names it, and
there is no user switcher and no simulated outage. What you may do is read from GitHub with the
CLI's token, by the projects' rules as the deployed tool reads them: a team rule asks GitHub
whether you are in the team, and a permission rule asks about you as a collaborator, or, where
GitHub only answers that for people with push access, reads the repository as you. Someone those
rules let in nowhere gets the Access denied page. With a `GITHUB_TOKEN` set by hand instead, the
people stay invented and the fixtures decide.

## Commands

All are `.venv/bin/python manage.py <command>`.

| Command | What it does |
|---|---|
| `seed_demo` | Loads the pull requests and, offline, the invented runs, agentic reviews, autofills and tabs of "Where to see each feature". Safe to repeat; both scripts run it |
| `sync_prs [project]` | Reads the open pull requests now instead of when a page needs them |
| `advance_run <id>` | Moves a stand-in run on by one step (the demo runs are held where they are until you do) |
| `collect_results <id>` | Reads a finished run's result again |
| `check_config [path]` | Checks `webapp/config/projects.toml` (or another file) and lists every problem |
| `demo_limits busy\|used-up\|clear` | Offline: adds invented runs that make the test form's limits bite, or removes them |
| `make_admin <login> [--revoke]` | Makes a person an administrator of the admin at `/admin/` (staff and superuser), or takes that away. Not needed for `example-dev` or the GitHub CLI's account, who are administrators locally |
| `sync_access_groups` | Makes each project's "Can start … tests" permission and its group of testers, as `migrate` does |
| `autofill_run <id>` | Runs one queued autofill to its end. The Autofill button starts it in the background; by hand it is for a look at its log (`autofill/<id>/log.txt` in the mode's data folder) |

`PROJECTS_CONFIG=webapp/fixtures/projects.demo.toml` runs with a second configuration that adds what the
shipped one has not got yet (marked `DEMO:` in the file): Trio forks on, an invented private
repository (`example-org/private-kit`) that Trio's runners can read, a Loop strategy that cannot
read it, and two Nocturne strategies. The rows below that need it say so.
Run it with its own database: `DATA_DIR=data/demo PROJECTS_CONFIG=webapp/fixtures/projects.demo.toml ./run_local_testdata.sh`.

## Tour: every screen and state of the interface design

With `run_local_testdata.sh`, switch person with the footer's "Switch local user". The four people:

- `example-dev` starts Trio tests, can only view Nocturne, owns a fork of Nocturne.
- `another-example` passes Loop, so can start Loop tests and only view Trio's.
- `sample-contributor` starts Trio and Nocturne tests.
- `no-access-example` passes no project's rule.

`example-dev` is also an administrator (`staff = true` in `webapp/config/local_users.toml`), so
the header has an **Admin** link to `/admin/` ([admin.md](admin.md)). To see a grant work: as
`example-dev`, open Groups ▸ Loop testers and add `no-access-example` (switch to them once first,
so that the user exists, or add them under Users), then switch to `no-access-example`: they are
let in, and Test strategies says an administrator added them to the group.

Demo runs are numbered in the order of `webapp/fixtures/seed_runs.toml` in a fresh database
(`rm data/local.sqlite3`, then run again): `/runs/1/` to `/runs/25/`, listed at the end.

## Where to see each feature

All of it is there on a fresh offline start, and a data folder that already exists gets it at its
next start (its new runs then have other numbers). Times are relative to now. The extra pull
requests are in `webapp/fixtures/github_demo.toml`, what is kept about them in
`seed_runs_demo.toml` and `demo_extras.toml` beside it. None of it is loaded with real GitHub data.

| To see | Where (as `example-dev` unless it says) |
|---|---|
| Assignee line: you, several, more than five | `/all/`: #9101, #9102, #9103 |
| Assignee: a bot, a very long login, nobody | #9104, #9105, #9001 |
| Approved (no assignee line) · approval dismissed | #9106 · #9107 |
| Changes requested · more than five reviewers · no review | #9102 · #9103 · #9108 |
| CI passed · failed · partly running · all queued · none · held for approval | #9101 · #9102 · #9103 · #9104 · #9105 · #9114 |
| Draft, very long title and branch, very large diff | #9108 |
| Merged and closed pull requests, with assignees | search `snooze` |
| Waited hours for a runner, just started · still queued after hours | `/runs/17/` · `/runs/18/` |
| Queued but GitHub has not shown it · "Could not check just now" | `/runs/19/` · `/runs/20/` |
| Timed out · given up while starting | `/runs/21/` · `/runs/22/` |
| A Loop run in progress · one with the bot's comment posted (nothing was) | `/runs/23/` · `/runs/24/` |
| Partly verified, with what was not checked | `/runs/25/`, and Agentic tests on #9106 |
| Public run page | "Public page" on a run's page |
| Agentic review: findings, its public page · clean | the Agentic review tab of Trio #9102 · #9106 |
| Agentic review: failed · queued · running · skipped · of an earlier commit | #9101 · #9103 · #9105 · #9107 · TandemKit #9004 |
| Autofill: ready · running · failed · waiting | the Agentic testing tab of #9101 · #9102 · #9103 · #9104 |
| Groups (some repositories left out; single repositories), a hidden tab, adjusted tabs, per-project choices and repository overrides in Your projects | switch to `sample-contributor` |
| Tabs as everyone starts with them | `example-dev` (Trio), `another-example` (Loop) |

The run that "could not be checked" (#20) is one the stand-in refuses to answer for, so the
server's log has a "Could not check run" traceback for it now and then. That is expected. The
queued and running reviews and autofills stay as they are: nothing runs them.

**Sign in**
- [ ] Access denied, on any page: switch to `no-access-example`.
- [ ] "Could not verify your access with GitHub": press "Simulate GitHub outage" in the footer. Your next page shows it. "End simulated GitHub outage" undoes it.
- [ ] The sign-in page itself: not reachable here. Both offline modes sign you in on every address, `/accounts/login/` included. It shows in real sign-in mode.

**Pull requests** (`/all/`, `/p/trio/`)
- [ ] One row per pull request, newest update first, with a First-time contributor tag (Trio #9002; pull requests from forks, the usual kind, carry no tag), Draft (#9003), a repository in two projects (TandemKit and OmnipodKit: one row, one cell for each project), each state and verdict as the latest test: `example-dev`, `/all/`.
- [ ] Reviews (the review decision, then everyone other than the author who reviewed or commented: ✓ approved, ✕ asked for changes, a speech bubble for the rest; five named, the others counted), CI checks ("None" when the head commit has none), sizes and comment counts: invented offline, real in live read. They are read with the list when it changed (a pull request new, updated or at another head commit), and otherwise once they are ten minutes old (`PULLS_FACTS_SECONDS`), since a check finishing changes nothing in the list; Refresh reads them at once. A repository with nothing open is not asked. Facts about an older head commit are not shown.
- [ ] "Needs a test": the box in the Filter menu, and "Needs a test first" in Sort (the rows carry no label). In the demo it keeps the pull requests never tested, and Trio #9002 (its one test that started is of an older commit). Start a test on one and it drops out. Drafts never need one.
- [ ] "Mine" (the signed-in person's pull requests) and "Hide drafts", in the Filter menu, whose button counts the boxes ticked; the Repository and Assignee menus (Anyone, Me, Nobody, or one of the people assigned: `&assignee=@me`, `@none` or a login). All of it is in the address (`/?mine=1&needs=1&sort=needs`).
- [ ] Sort: "Updated date", "Created date" or "Needs a test first", and the arrow next to it turns the order round (`&dir=asc`: oldest first).
- [ ] Group by: Project, Repository, Assignee, Author or Status puts the rows under headings (`&group=status`: Approved, Changes requested, Review required, No review). By project, a pull request of a repository two projects share is under each; by assignee, one assigned to several people is under each of them, and "Not assigned" comes last.
- [ ] "Loop, Nocturne: no test set up yet (2 open)" folded at the bottom of `/`, and "No test set up" on `/p/loop/` and `/p/nocturne/`.
- [ ] No Test button or "View only" on the rows: a test is started from the pull request's Agentic testing tab.
- [ ] "No open pull requests match": `/?repo=nobody/nothing`.
- [ ] Refresh twice within a minute: the second press reads nothing from GitHub, and the line says "Refreshed 20 seconds ago · Refresh" instead of "Updated …". The minute (`PULLS_REFRESH_COOLDOWN_SECONDS`) is per repository and shared by everyone: Refresh on `/p/nocturne/`, then on `/all/`, and `/all/` reads every repository but Nocturne's.
- [ ] "Showing the list as of 14:02. GitHub could not be reached": needs two browser sessions, because turning the outage on makes your own next page ask GitHub about you. In window 1 (a private window, as anyone) open `/`. In window 2 press "Simulate GitHub outage". In window 1 press Refresh, within ten minutes.

**Search** (the box in the top bar; press `/` to reach it). It looks at saved pull requests, so open `/all/` first.
- [ ] Words: `override` finds a title, `sample-contributor` an author, in any case. Open ones come first; closed ones are tagged.
- [ ] `#9001` or `9001`: one saved pull request opens it; a number in two repositories lists both.
- [ ] `Trio#9001`: that number in repositories called Trio (a fork's too); one opens at once. `nightscout/Trio#9001` is opened as its link would be.
- [ ] A link opens the pull request (`https://github.com/nightscout/Trio/pull/9001`) or says why not:
  - `https://github.com/example-dev/private-kit/pull/1`: cannot read it, may be private, install link.
  - `https://github.com/example-org/sample-cli-tool/pull/1`: not part of any project.
  - `https://github.com/example-dev/Trio/pull/12`: shipped, Trio takes no forks yet, but example-dev can use osaid-review, so it opens with no test offered ("Pull requests in forks of Trio are not offered for testing here" on Agentic tests, and no agentic review); demo configuration, opens as any fork does.
  - `https://github.com/nightscout/Trio/pull/424242`: not found. `https://example.com/x`: not a pull request link.

**Your tabs** (the bar over every pull request list). Each person arranges their own; nobody else's changes.
- [ ] As `example-dev`, who has never changed anything: Your projects (★, the home page opens on it) and Trio. The caret on the right lists the hidden ones: All projects and the other projects. `sample-contributor` has arranged theirs: Your projects, Trio and two groups, with Nocturne hidden.
- [ ] Drag a tab along the bar with the mouse, or drag it into the open caret panel's Hidden list; drag a hidden one back up. The order is kept after a reload. On a phone (or without JavaScript), the panel's ↑ ↓, Hide and Show buttons do the same; the panel's grips drag by touch.
- [ ] "Opens first" in the panel: choose Loop and `/` shows Loop's pull requests, its tab marked ★; Your projects is then at `/mine/`.
- [ ] `+`: a name and some projects make a tab of your own at `/g/<number>/`, listing their pull requests (as Your projects does, with or without a test); Edit and Delete it under "Your groups" in the panel. Another person gets "not found" at its address.
- [ ] The arrow on the selected tab, on a project's or a group's tab (not Your projects or All projects): "The usual ones" is what the tab always listed. "except some" shows a box per repository to leave out; ones the project gains later still appear. "Only the ones I choose" starts from nothing and takes any project's repositories (type to find one); nothing is added later, and editing a group's projects does not change its list. Save, and the rows, the Repository filter, Refresh and the button's tooltip follow; "Reset to the usual repositories" undoes it. A project's choice also applies to that project in Your projects, not to groups that include it, and never to All projects. It is yours alone and changes nothing about access or testing. Deleting a group, or "Reset to the usual tabs", drops the groups' choices; projects' choices stay.
- [ ] A hidden tab's page (open `/all/`) still shows its tab, in italics, while you are on it. "Reset to the usual tabs" goes back to the start.

**Your projects** (`/` unless you chose another tab to open first, and always `/mine/`)
- [ ] The pull requests of every repository of the projects you are part of (write access to the root, an access team, or asked to review one of their pull requests), and no others, test or no test: as `example-dev`, Trio's; switch to `another-example` for Loop's. The filters, the sort and the pages work as on `/all/`.
- [ ] "Projects" beside Refresh: each project is Automatic (saying whether that includes it), Always include or Leave out; Save and the list follows, on `/`, `/mine/` and after a reload; "Set every project back to automatic" undoes all of it. It is yours alone, gives no right to test, and leaves your tabs as they are.
- [ ] In the Your projects menu each project has "Repositories: same as its tab", which opens to the same choices as a tab's, plus "Same as its tab" (the default). Any other choice (the usual ones, except some, only the chosen ones) is for Your projects alone: its tab, and groups, are unaffected. Save at the foot of the menu saves every project at once, along with Always include and Leave out. "Set every project's repositories back to its tab's" undoes these.
- [ ] In the `+` menu (and a group's Edit), tick a project and open "Leave some out" under it and tick the repositories the group should not list; they are left out of the whole group, and show as left out in the menu on its tab. With no project ticked, the group is only the single repositories picked.
- [ ] "Show all branches": a submodule a project follows on a branch (`branch =` in the root's `.gitmodules`) lists only its pull requests into that branch; the toggle adds the rest. Repositories are named in full (`owner/name`) on every page.
- [ ] The filter box: type `trio` and the list narrows in place, with the cursor kept and `q=trio` in the address; clear it and every row is back.
- [ ] Pages: with `PULLS_PAGE_SIZE=3` in `.env`, `/` shows three rows, "Page 1 of …" and Next; Next keeps the filters and the sort in its address.

**One pull request** (`/pr/<owner>/<repo>/<number>/`) is a page of tabs under a pinned heading: Overview, Commits, Checks, Files changed, and Agentic testing (where a test is started). The heading's tab counts, the checks glyph and the diffstat come from GitHub; every tab keeps `?project=` from where it was opened.
- [ ] Overview, the whole conversation: `example-dev`, `/pr/jwoglom/TandemKit/9004/?project=trio`. The description as GitHub renders it, two pushes with their checks (the earlier one as "Failed" linking to the Checks tab, the head one tagged "head" with an expandable list), a review that requested changes with "2 comments on the code", a comment with a checklist, a video and a screenshot, a folded bot comment, an approval. The Oldest first / Newest first switch is remembered in the browser.
- [ ] The rail beside it: Reviews first ("Approved" and ✓ another-example, read from the conversation, as the list's Reviews cell shows it but naming everyone), then Checks: a failed check with "Failed at “Run SwiftLint”" and "2 errors" to open, one still running, the passing ones folded, and "Not tested yet." with a "Trio Simulator Test" button (sparkle: it starts an autofill) until a test is started; with `?project=loop` the button is a white "Loop Simulator Test", which opens the empty form (start one on the Agentic testing tab and it joins the conversation and the rail).
- [ ] Assignees, under Reviews: as `sample-contributor`, `/pr/nightscout/nocturne/9020/`, press Change, pick or take out people and Save; the list says "assigned to …" too. The invented data keeps the change until the server restarts. As `example-dev`, Change says triage or write access is needed.
- [ ] Workflows held for approval: `/pr/nightscout/nocturne/9020/`. A banner at the top of the rail, and "No checks on this commit."
- [ ] Any other pull request has a conversation and checks invented from its name, so every tab has something to show. "Simulate GitHub outage" (page footer, from a second window as above): the saved description appears as plain text, the heading says GitHub could not be reached, and a pull request never opened before gives the "could not be reached" page.
- [ ] Agentic testing: each test that applies, with its access line and two buttons, Autofill and Manual: `example-dev`, `/pr/jwoglom/TandemKit/9004/testing/?project=trio`. Loop's test, view only for `example-dev`, has Manual alone (for its command).
- [ ] Manual: the test's form on a page of its own, under the pull request's heading, with the fields that depend on others: `/pr/jwoglom/TandemKit/9004/testing/new/?project=trio&strategy=simulator`. TandemKit's only pump is the emulated Tandem one, so Pump setup and Pump history are there; on `/pr/nightscout/Trio/9001/testing/new/?project=trio&strategy=simulator`, every pump is offered: choose an emulated Omnipod and Pump setup appears, or the emulated Tandem pump and Pump history appears with it. CGM (the Glucose Simulator or an emulated Libre 3) is there with the Pump Simulator and the emulated Tandem pump and goes with an Omnipod; Local Nightscout, a checkbox, is there with every pump. Loop's form has neither.
- [ ] Autofill (offline, the stand-in: it reads no code and invents a plausible answer from the title): press it on the tab. "Autofilling", with the steps it has taken, updates in place every 5 seconds (without JavaScript the page reloads itself); after about ten seconds the form is filled in, with a sparkle and the reason under each field, and "Filled by the offline stand-in from 4d2e8f6 · 124,596 tokens in, 3,073 out · $0.26. Check every value before you start." (the tokens and cost are invented and differ each time; hovering them shows the turns and tool calls) Review and start goes to Confirm as usual. On the tab, the test's first button then reads "Use existing autofill" (it opens that page again), and "Create new autofill", a link after Manual, asks for another.
- [ ] While one is running, the tab's first button reads "Autofilling…" and opens it, with no "Create new autofill" (asking again would open the same one). A failed one gives the tab its Autofill button back, with "Last autofill" after Manual.
- [ ] Autofill again while one is running opens that one. A failed one: press Autofill, then end its process (`pkill -f "manage.py autofill_run"`) and open its page again: it starts again. End that one too: "Autofill failed. It stopped before it finished.", with Autofill again and Fill in manually. Another person opening its address gets "not found".
- [ ] Run with (on the Manual page): "GitHub Actions", "This computer" and "Command to copy" on the same form; each shows where it runs, "This computer" whether it is free, and the two that start something how many tests you have left today; the button reads "Show the command" for the last. GitHub Actions has no limit on how many run at once: GitHub queues them. "Show the command" opens a page with the command and a Copy button, and starts nothing.
- [ ] Loop's option beside Trio's, view only for `example-dev` (who still gets its command): the same page.
- [ ] Earlier tests, with "newer commits": the same page.
- [ ] View only, with the rule that decides: `another-example`, `/pr/nightscout/Trio/9001/testing/`. No Autofill; Manual's form offers only "Command to copy".
- [ ] Loop's test, the harness in its Loop mode: `another-example`, `/pr/LoopKit/Loop/9010/testing/` ("LoopWorkspace branch"), and `/pr/jwoglom/TandemKit/9004/testing/?project=loop` (the emulated Tandem pump, as for Trio).
- [ ] "No test is set up for this repository yet": `/pr/LoopKit/Loop/9010/testing/`.
- [ ] Closed: `/pr/nightscout/Trio/8990/testing/`.
- [ ] Two strategies on the tab, each with its own form (demo configuration): `sample-contributor`, `/pr/nightscout/nocturne/9020/testing/?project=nocturne`.
- [ ] Own fork, no access to the original (demo configuration): `example-dev`, `/pr/example-dev/nocturne/3/testing/`.
- [ ] A private repository the strategy's machines cannot read (demo configuration; `example-org/private-kit` is invented): `example-dev`, `/pr/example-org/private-kit/3/testing/?project=loop`. Trio's test lists it and can read it: `/pr/example-org/private-kit/3/testing/?project=trio`.
- [ ] A private repository the person cannot read on GitHub: `another-example` (who can read none). `/pr/example-org/private-kit/3/` is a 404, the pull request is in no list or search, and Rockit (whose repositories are private) is on no page; as `example-dev` all of it is back.
- [ ] This computer busy: `manage.py demo_limits busy` (a Trio test running on this computer), then any Trio pull request's Manual page as `example-dev`, or Loop's test as `another-example`, with "This computer" chosen. It reads "Busy: a test is already running on this computer" with a link to that run, and the button is off. One test at a time is counted across every project and strategy; GitHub Actions stays open. Starting a "This computer" test by hand does the same: offline, the stand-in that runs it in its place counts too.
- [ ] Personal limit used up: `manage.py demo_limits used-up`, as `example-dev`, with GitHub Actions chosen. It says when the next one is available. The limit is 6 tests in 6 hours (`max_per_user` and `limit_hours` in the config), so the seeded runs it adds are all under 6 hours old.
  `demo_limits clear` removes both. A run that is stuck "starting" for 10 minutes is given up on and stops counting.

**Confirm**
- [ ] A team member's own branch, no warning: `example-dev`, Trio #9001, "Review and start".
- [ ] Fork and first-time warning: `example-dev`, Trio #9002.
- [ ] "Outcome of this fake run" (offline only; never with real GitHub data): choose how the stand-in run ends.
- [ ] Back returns to the test's own page with every choice kept.
- [ ] "Already being tested": start a test, then "Review and start" again with the same options.
- [ ] "Could not start": choose outcome "Could not start", then Start test. The run page says GitHub answered 422.

**Run in progress and result** (`/runs/<id>/`)
- [ ] Live update, queued to running to result without a reload: start a test and leave the page open (35 seconds; `FAKE_DRIVER_STEP_SECONDS=60` to slow it).
- [ ] Cancel asks first: `example-dev` on #11 (running, with steps). `sample-contributor` has no Cancel on it.
- [ ] "Waiting for a free machine": #8. Running without steps: #9. Starting: #5.
- [ ] Verdicts: #1 works, #2 inconclusive, #3 no verdict, #12 not working with "Tested ... newer than ...", #25 partly verified with "Dynamic Island not checked" beside it.
- [ ] Failed at a step: #14. Cancelled: #7. Could not start: #4.
- [ ] Results expired: #6. Report too large: #13.
- [ ] Strategy gives no verdict: #16. Strategy retired: #15, #16 (and #5, #8, #9, #10 in the shipped configuration).
- [ ] Copy puts the comment text on the clipboard (it selects the text when the browser refuses).
- [ ] Post on the pull request asks first, then says that this server does not post as the bot.
- [ ] "Test again with these options" fills the form on the test's own page and still goes through Confirm.

**Runs** (`/runs/`) and **Test strategies** (`/strategies/`)
- [ ] Filters: My runs, a state, a project or strategy, with retired ones listed.
- [ ] Strategies: Trio "You can start tests", Loop and Nocturne "View only" and "No test strategy is set up".

| Run | What it is |
|---|---|
| 1, 2, 3 | Trio #9001: works, inconclusive, no verdict |
| 4, 6 | Trio #9002: could not start; results expired, of an older commit |
| 7 | Trio #9003: cancelled |
| 11, 12, 13 | TandemKit #9004: running, not working with newer commits, report too large |
| 14, 15 | OmnipodKit #9005: failed, retired Smoke test |
| 5, 8, 9, 10, 16 | Nocturne #9020: starting, queued, running, works, report only |
| 17 to 25 | Trio #9101 to #9107 and Loop #9110 and #9111: see "Where to see each feature" |

## What was checked against what

The README's Status table says which parts have met real GitHub. Local mode proves the screens
and the rules, not the integrations.

## Opening it to your local network

To use the local app from another device, such as a phone on the same Wi-Fi, name the addresses
this computer has on the network:

```sh
LOCAL_LAN_HOSTS=192.168.4.20,my-mac.local ./run_local_gh.sh
```

The script then listens on every interface instead of only on localhost, and prints each address.
Local mode's safety check still refuses any host that isn't named there; a wildcard, a whole
domain (`.local`) or `0.0.0.0` is refused.

**Anyone who can reach it is signed in as your GitHub CLI account**, sees what that account can see
(private repositories too), and can start real runs and autofills as you. DEBUG is on, so error
pages show the app's internals. Use it only on a network you trust, and leave `LOCAL_LAN_HOSTS`
unset otherwise. The macOS firewall may ask whether Python may accept incoming connections.

