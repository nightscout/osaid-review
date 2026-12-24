# The admin

`/admin/` is Django's admin, set up for this app: every record the app keeps can be looked at
there, and it is where an administrator lets a person start a project's tests by hand.

## Who gets in

Only users with **staff status**. The admin has no sign-in of its own and nobody has a password:
it stands behind the same gate as every page, so a person signs in with GitHub, must be let into
at least one project, and is then let into the admin if they are staff. Anyone else who is signed
in gets a 403. Staff see a link to it in the header.

- **Staff** may open the admin and see what their permissions allow (a "Can view test run"
  permission shows the test runs, and so on).
- **Superuser** sees everything in it and may change users and groups.

Neither lets anyone past the sign-in check or start a test. That takes a project's access rule,
or a group, as below.

`migrate` makes the GitHub login `jwoglom` an administrator
(`webapp/accounts/migrations/0002_initial_admin.py`), once on each database. Others are made on a
user's page, or from a shell on the server:

```
python manage.py make_admin <github-login>            # staff and superuser
python manage.py make_admin <github-login> --revoke
```

A person who has never signed in is added by that command, and is recognised by their login the
first time they sign in with GitHub.

Locally, `/admin/` opens without a command: `example-dev` is staff in
`webapp/config/local_users.toml` (`staff = true`), and with `./run_local_gh.sh` the GitHub CLI's
account is.

## Who may start tests

There are two ways into a project, and either is enough:

| | GitHub's rule | An administrator's grant |
| --- | --- | --- |
| Where it is set | `access` in `webapp/config/projects.toml`, reviewed like code | A group in the admin |
| What it says | Members of a team, or people with a permission on a repository | The people in the group |
| When it is read | At sign-in (after the first, in the background once they are in), then on every housekeeping run (every 6 hours), and saved; again at the moment a test is started or stopped | On every page, from the database |
| What the person is told | "You are in nightscout/trio-codeowners." | "An administrator added you to the group Trio testers." |

Both give exactly the same thing: sign-in, and that project's tests, autofills and agentic
reviews, with the same per-person limits. Every page and the API ask one function for the answer
(`accounts.access`), which looks at the grant first and asks GitHub only about the projects a
person was not granted. So someone granted every project needs nothing of GitHub, and a GitHub
outage does not shut them out.

### The groups

Every project has a permission, "Can start *Project* tests", and a group that carries it,
"*Project* testers" (Trio testers, Loop testers and so on, one per project). `migrate` makes them, and
makes them for a project added to `projects.toml` later; `python manage.py sync_access_groups`
does the same on its own.

- **To allow a person:** open the group (Groups, or its link on the admin's first page) and move
  them into Members. It takes effect on their next page. Removing them does too.
- **A person who has never signed in** has no user yet. Add one under Users with their GitHub
  login, then put it in the group. Whoever holds that login on GitHub when they first sign in
  becomes that user. Add the user shortly before they sign in: a login that is given up on GitHub
  can be taken by someone else.
- **Groups of your own:** a group may be renamed, and a new group may carry several projects'
  permissions ("Pump testers": Trio and Loop). `migrate` makes a project's group again only when
  no group carries its permission.
- A permission can also be given to one user directly, on their page. A group is easier to see.
- A superuser is not granted any project for being one. Put them in a group like anyone else.

### Seeing why someone can or cannot

- The admin's first page lists every project with its GitHub rule beside its groups and their
  member counts.
- A user's page has the same table for that person, and **Ask GitHub about this person now**,
  which shows what GitHub's rules say at that moment beside what was granted. GitHub is asked
  through the GitHub App, without the person's own sign-in, so a permission on a repository the
  App is not installed on shows as not passing there even if their browser session passes it.
- The Users list has an "Allowed by hand" column and a filter for it.
- The person themself sees the reason on the Test strategies page.

Every change made in the admin (a member added, staff given) is in **Log entries**, with who
made it.

## Everything else

The app's own records are shown and cannot be added, changed or deleted in the admin: test runs,
agentic reviews, autofills, the audit log, pull requests and repositories as saved from GitHub,
API tokens and MCP clients (never a token's digest), and what housekeeping learned. They are
written by the app's code, and what they say is relied on. Each has search, filters and, where it
has one, a link to its page in the app. JSON columns are shown indented.

Only users and groups can be changed. A user has no password, email address or name to edit: only
whether they are active, staff or a superuser, and their groups. Deactivate a user instead of
deleting one; a user with runs cannot be deleted.
