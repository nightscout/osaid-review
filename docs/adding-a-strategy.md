# Adding a strategy

A strategy is one way of testing a pull request in a project: a name, a description, whose
machines run it, its own form and limits, and how its result is read. It goes in
`webapp/config/projects.toml` under its project. No screen changes: the picker, the form, the run page
and the Test strategies page are drawn from the block.

## 1. The risk review, before anything else

Starting a test builds and runs a pull request's code on the strategy's machines. The access rule
is the only control: the app makes forks and first-time authors obvious and keeps an audit log,
but cannot make an untrusted pull request safe to build. Whoever approves the change decides:

- Whose machines run it, and who pays for them.
- Which secrets the job has in its environment (tokens, API keys). Build the pull request in a
  step that has none, if it can be arranged.
- Who may start it (the project's `access`), for pull requests from any fork.
- Whether it may read private repositories (`can_read_private`).
- That it uses simulated or demo data only. Nothing here is medical advice, and no strategy may
  touch therapy settings.

## 2. The connection

A strategy that starts GitHub Actions runs (`driver = "github_workflow"`) does so through a
named GitHub App connection, so the app never uses a person's own access:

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
runs_on = "Whose machines it runs on"
typical_minutes = [10, 30]
max_active = 2                  # at once
max_per_user_per_day = 5
can_read_private = []           # private repositories its machines can clone
driver = "github_workflow"
connection = "runner"
result = "osaid_review_result"
repo = "example-org/test-runner"
workflow = "check.yml"          # needs a workflow_dispatch trigger
ref = "main"
job = "check"                   # the job whose steps show as progress

[projects.example.strategies.check.pr_inputs]
root = { target = "{pr.url}" }  # how the pull request becomes workflow inputs, by role

[[projects.example.strategies.check.fields]]
input = "notes"
label = "What to test"
type = "text"
max_length = 500
```

`webapp/config/projects.example.toml` has every key, the field types, `show_if`, `only_repos`,
`only_roles` and `except_repos` (a choice not offered for some repositories: Trio's pump is always
the emulated Tandem one for TandemKit this way), and the `{placeholders}`. `can_read_private` is a statement by the strategy's owner
that their machines hold a credential for each repository listed. The app never forwards its own
or the person's credential to a test machine.

## 4. The result

Have the run upload an artifact named `osaid-review-result` and set
`result = "osaid_review_result"`: no code. The contract is in `result-contract.md`. A strategy that
cannot do that needs a result adapter, which is code and reviewed as code.

## 5. Check it

```sh
.venv/bin/python manage.py check_config
```

Then `./run_local_testdata.sh`: a stand-in driver runs the strategy offline, so its form and pages
can be looked at before anything real runs. A real run is `LOCAL_REAL_RUNS=1` (see
`local-development.md`).
