# Adding a project

A project is a product whose pull requests are reviewed here (Trio, Loop, Nocturne, Rockit,
UnifiedAID, Simulators): a main repository, the repositories it is built from, and a rule for who
may start tests. Adding one is a change to `webapp/config/projects.toml`, reviewed like code. No
screen or code changes: the project bar, the lists, the Test strategies page and the picker are
all drawn from the file.

## The block

```toml
[projects.example]
name = "Example"                          # shown to people
root = "example-org/example"              # the main repository
base_branch = "main"                      # the branch its pull requests are listed against
discover = "gitmodules"                   # also list the github.com repositories in root's .gitmodules
                                          # (a submodule with `branch =` shows only pull requests into it)
extra_repos = ["example-org/library"]     # more repositories that belong to it
access = [{ team = "example-org/maintainers" }]
forks = true                              # a fork of any of these counts as this project
```

`webapp/config/projects.example.toml` documents every key and is checked by CI, so it cannot drift from
the code. `discover = "org"` lists every repository of `root`'s owner (an organisation, or a
user), archived ones left out, so a repository made there later is included at the next
housekeeping run (Rockit covers the whole Nascence-Biomed organisation this way, and UnifiedAID
the whole open-source-aid one). Private ones
are listed only where osaid-review is installed in that organisation. `discover = "none"` lists
only `root` and `extra_repos` (Simulators names its three repositories, each of a different
owner, this way). A repository can belong to
several projects (Trio and Loop both list TandemKit); the same pull request can then be tested in
each.

## Who may start tests

`access` is a list of rules, and passing any one is enough. An empty list means nobody.

- `{ team = "org/slug" }`: membership of a GitHub team. Needs osaid-review installed in that
  organisation, or GitHub will not say who is in the team.
- `{ permission = "write" }`: that permission or more on the project's root (`repo = "..."` names
  another repository). Needs nothing installed, if GitHub reports a person's permission on a
  repository the app is not installed on. That is still to be checked against real GitHub; if it
  fails, use the team rule.

Everyone signed in can read every project. The rule decides only who may start and cancel a test.
It is always checked on the project's own repositories, never on a fork: everyone administers
their own fork.

## Forks and private repositories

- `forks = false` turns off testing pull requests that live in forks. Leave it off for a project
  until its strategy is known to build such a pull request (Trio, for now). Such a pull request
  is still shown by its address (a pasted link, GitHub's address on this server, or `/pr/...`)
  when its fork is public and the fork's owner can use osaid-review themselves (they pass one
  project's rule, or an administrator's grant), with no test, autofill or agentic review offered
  on it. The lists and the API leave it out. The owner's rules are checked without their own
  GitHub sign-in, as for an API token: a team always, a repository permission only where the
  GitHub App is installed on that repository.
- A private repository is listed only once osaid-review is installed on it, and tested only if a
  strategy's `can_read_private` names it. See `adding-a-strategy.md`.
- A private repository is seen only by people GitHub lets read it: for anyone else it is not
  there at all (lists, counts, search, its pages are a 404, the runs, the API, the MCP tools and
  the admin, administrators included). A project whose `root`, or a repository its access rules
  name, is hidden from someone is hidden from them whole, and so is a strategy whose words (label,
  summary, fixed inputs, form, runners' words) name such a repository. Each person's read access
  is asked of GitHub when they sign in (after their first sign-in, in the background) and again on
  every housekeeping run, and saved; pages only read what is saved. A repository with no saved answer, or one GitHub could not give, is a no.
  Which installed repositories are public is what housekeeping last listed (its
  `repo_privacy` step). See `webapp/accounts/repo_access.py` and `repo_readers.py`.

## Which files are tests

The Files changed page can hide test files. It knows them by name: folders called `tests`, `test`
or `__tests__` or ending in `Tests`, and files such as `test_*.py`, `*_test.py`, `*_test.go`,
`*Test.swift`, `*Tests.swift`, `*.spec.ts` and `*.test.js`. If the project keeps its tests
elsewhere, add `test_paths`, a list of at most 50 patterns:

```toml
test_paths = ["spec/*", "*/spec/*", "*_spec.rb", "test_*.py", "*/test_*.py"]
```

Each pattern is matched against the whole path from the repository's root, and `*` also matches
`/`, so a rule for a file name comes twice (`test_*.py` and `*/test_*.py`) to cover the top folder
and every folder below it. Listing patterns replaces the built-in ones for that project; a
repository that belongs to several projects uses the patterns of all of them. Leave the key out
unless the built-in ones miss something.

## Before you open the pull request

```sh
.venv/bin/python manage.py check_config
```

It reports every problem at once, each with its place in the file. A project with no strategy is
valid: its pull requests are listed with "No test set up". Then run `./run_local_testdata.sh` and look
at `/strategies/` and `/p/<key>/`.

Add the project's repositories to `webapp/fixtures/github.toml` if you want it in the offline demo.
