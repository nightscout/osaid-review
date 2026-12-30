# Adding a strategy

A strategy is one way of testing a pull request in a project: a name, a description, its own
form, and how its result is read. Its runners say how it can be run, each with whose machines
run it and how many runs one person may start that way in a while: on GitHub Actions, on the
computer osaid-review runs on, or as a command the person copies into their own terminal. It goes
in `webapp/config/projects.toml` under its project. No screen changes: the Agentic testing tab, the
form, the run page and the Test strategies page are drawn from the block.

## 1. The risk review, before anything else

Starting a test builds and runs a pull request's code on the runner's machines. The access rule
is the only control: the app makes forks and first-time authors obvious and keeps an audit log,
but cannot make an untrusted pull request safe to build. Whoever approves the change decides:

- Whose machines run it, and who pays for them.
- Which secrets the job has in its environment (tokens, API keys). Build the pull request in a
  step that has none, if it can be arranged.
- Who may start it (the project's `access`), for pull requests from any fork.
- Whether it may read private repositories (`can_read_private`, per runner).
- Whether it may run on the computer osaid-review runs on (a `local_process` runner). Such a
  runner is offered only where `LOCAL_RUNS` is on: off when deployed unless it is set, on in
  local mode unless `LOCAL_RUNS=0`. The command gets a small environment, never the app's
  secrets, and the person's own logins on that computer do the rest.
- That it uses simulated or demo data only. Nothing here is medical advice, and no strategy may
  touch therapy settings.
- Whether an agent may fill in its form (an `autofill` block, below). Autofill sends the pull
  request, its diff, the earlier tests of it and the code at its head to Anthropic, through the
  server's Claude Code credentials, for anyone who can start the test.

## 2. The connection

A runner that starts GitHub Actions runs (`driver = "github_workflow"`) does so through a named
GitHub App connection, so the app never uses a person's own access:

1. The runner's owner creates a GitHub App with only Actions: read and write and Metadata: read,
   no callback, no webhook, and installs it on the repository that holds the workflow.
2. Add `[connections.<name>]` to the config and give the server `CONN_<NAME>_APP_ID`,
   `CONN_<NAME>_PRIVATE_KEY` and `CONN_<NAME>_INSTALLATION_ID` (name upper-cased, `-` as `_`). Keys
   live in environment secrets, never in the file.

## 3. The block

```toml
[projects.example.strategies.check]
label = "Nightly check"
summary = "One sentence, in plain words."
result = "osaid_review_result"

[projects.example.strategies.check.pr_inputs]
root = { target = "{pr.url}" }  # how the pull request becomes inputs, by role

[[projects.example.strategies.check.fields]]
input = "notes"
label = "What to test"
type = "text"
max_length = 500

[projects.example.strategies.check.autofill]     # optional: an agent fills in the form
facts = "autofill/example-check.md"              # relative to webapp/config/
rail_button = true                               # optional: the side rail's button autofills

[projects.example.strategies.check.runners.actions]
driver = "github_workflow"
runs_on = "Whose machines it runs on"
typical_minutes = [10, 30]
max_per_user = 5                # runs one person may start this way in any `limit_hours` hours
limit_hours = 24                # optional: whole hours, 1 to 168; default 24
can_read_private = []           # private repositories its machines can clone
connection = "runner"
repo = "example-org/test-runner"
workflow = "check.yml"          # needs a workflow_dispatch trigger
ref = "main"
job = "check"                   # the job whose steps show as progress

[projects.example.strategies.check.runners.command]
driver = "command"              # runs nothing: hands the person a command
runs_on = "What their computer needs"
setup = ["git clone https://github.com/example-org/test-runner.git", "cd test-runner"]
command = ["./run-check"]
input_flag = "-f"
```

With one way to run, the runner's keys may go in the strategy's own table instead (`driver`,
`runs_on`, ...), as the demo strategies do.

How many runs go at once is not configured, and `check_config` refuses a `max_active`. GitHub
queues Actions runs itself, so the app sets no limit on them. This computer runs one test at a
time, counted across every project and strategy (Trio's and Loop's share one Mac): while any test
runs on it, the form says it is busy, links to that run, and refuses to start another. A runner
that hands out a command has no limits at all. A runner that runs something has a personal limit:
`max_per_user` starts by one person in any `limit_hours` hours (a rolling window, 24 if left out;
the old `max_per_user_per_day` was renamed `max_per_user`, and `check_config` says so). The form
and the Test strategies page say it as "per day" for 24 and "every 6 hours" for 6. An active run of the same pull request, run the
same way with the same options, is never started twice.

`webapp/config/projects.example.toml` has every key: each driver's (a workflow chosen by a
field's value, the inputs a workflow takes, a command on this computer and the contract it keeps),
the field types, `show_if`, `only_repos`, `only_roles` and `except_repos` (a choice not offered
for some repositories: Trio's pump is always the emulated Tandem one for TandemKit this way), and
the `{placeholders}`. `can_read_private` is a statement by the runner's owner that their machines
hold a credential for each repository listed. The app never forwards its own or the person's
credential to a test machine.

Trio's and Loop's strategy shows all three: GitHub Actions on the harness's workflow for the app
and pump (`trio-e2e-tandemkit.yml`, ...), each sent only the inputs it declares; this computer,
through its trio-test-harness checkout's `job run` command; and that same command to copy. A
checkout from before 29 December 2026 needs a `git pull` before those two can send a thinking level
(`claude_effort`). One last pulled before 31 December 2026 may need it before they can send Trio's
local Nightscout (`nightscout`) or an emulated CGM (`cgm`): the harness gained the Libre 3 and, hours
later, the Dexcom G7 on the 30th.

Those two are Trio's only: Loop's workflows declare neither. `nightscout` is an input of all four of
Trio's workflows, so it is in the runner's `inputs`. `cgm` is one of the simulator's and TandemKit's
only, so it is in those workflows' own `inputs`, and the field's `show_if` hides it with a pod: a
hidden field's value is dropped, whichever way the test runs.

A field left at its default is not sent, so its default must be the harness's own. Trio's and Loop's
Model offers full model IDs from the harness's `harness/models.py`. When a choice's value changes,
list the old one in the new choice's `formerly`: earlier runs, saved autofills and API requests that
hold it are then read as the new choice (`sonnet` as `claude-sonnet-5-6`).

## 4. Autofill, optional

With an `autofill` block, the Agentic testing tab offers Autofill beside Manual for this test, to
people who can start it, on a server whose `AUTOFILL_BACKEND` allows it (README "Autofill"). An
agent reads the pull request, its diff, the earlier tests of it and the code at its head, and fills
in every field of the form; the person checks the values and starts the test as usual. The schema
it answers with is drawn from the fields (only those the repository's role sees, each choice
limited to the values offered there), and the form checks its answer: a value it refuses goes back
to the default, and the page says so under the field.

`facts` names a Markdown file in `webapp/config/` (check_config refuses one that is missing, not
`.md` or outside that folder) of what the agent cannot learn from the pull request:

- where things are in the app: its tabs, its settings, where each device's screens are;
- what the test machines can and cannot reach: the simulated devices, what each can do, what only
  real hardware shows;
- what each of the form's choices means, and when one is worth choosing.

Facts only, no instructions to the agent: the job, the shape of "What to test" and the safety rules
are the app's, in `webapp/autofill/prompt.py`. No machine names, tokens, device identifiers or
personal names. `webapp/config/autofill/trio-simulator.md` is an example.

While a pull request has no test, the side rail's Agentic tests card has a button for the first test
the tab lists. It opens the test's empty form. With `rail_button = true` (Trio's test has it) it has
a sparkle and starts an autofill instead, or opens the person's own one that is running or done;
where they cannot autofill, or have used up the day's autofills, it opens the empty form as well.
Someone who cannot use the test at all gets no button.

## 5. The result

Have the run upload an artifact named `osaid-review-result` and set
`result = "osaid_review_result"`: no code. The contract is in `result-contract.md`. A strategy that
cannot do that needs a result adapter, which is code and reviewed as code.

## 6. Check it

```sh
.venv/bin/python manage.py check_config
```

Then `./run_local_testdata.sh`: a stand-in driver runs the strategy offline (a run on this
computer too), so its form and pages can be looked at before anything real runs. With
`./run_local_gh.sh` every start is real, on someone's machines or on this computer (see
`local-development.md`).
