# Status lines and public run pages

When someone starts a test or an agentic review, the bot says so on the pull request, with a link to
a page about the run that anyone can open:

> **example-dev** triggered [Trio Simulator test](#)<br>
> [Trio Simulator test](#) complete: Works as expected

## The status line

It is one comment for each run, posted by `osaid-review-bot[bot]` within about 30 seconds of the
start. The second line is added by editing that comment when the run ends, which notifies nobody.
Posting the comment does notify the pull request's subscribers.

It is a comment because GitHub's API has no call that adds an App's own words to a pull request's
timeline as a line. A commit status or a check run could hold them, but would sit among the pull
request's own checks and need more permission for App C. A comment needs none: **Pull requests: Read
and write** covers posting and editing.

A project turns it on in `webapp/config/projects.toml`:

```toml
[projects.trio.status_lines]
post = true      # false, or no table, and the bot says nothing
report = false   # true only where the repository the tests run in is public
```

- Only runs that a person starts get one. Past runs, auto-run reviews and Autofill get none.
- It never posts twice. The posting is done by the background sync, not by the session that runs, so
  a session that a worker starts again says nothing; a comment is claimed in the database before it
  is posted, and a post that fails is not tried again. The edit is, for an hour.
- A comment that someone deletes is not posted again.
- The page that starts a test or a review says that the line will be posted, and so does the API's and
  the MCP server's preview (`status_line`).
- Each post, edit and refusal is in the audit log, as `status_line`.

It is apart from the longer comments that a person asks for: a review's
([agentic review](agentic-review.md)) and a finished test's
([result contract](result-contract.md#posting-the-comment)).

## The public page

`/public/runs/<run_uuid>` needs no sign-in, and has no navigation and nothing to press. Its address
ends in 64 random hex digits, kept on every test run and review (`run_uuid`); past ones got theirs in
a migration. The run's own page links it. It asks search engines to keep out, and opening it only
reads what is saved.

| | Shown | Left out |
|---|---|---|
| A test | Its state, verdict and summary; the steps and their times; who started it; the options and what to test; the commit | The report and the link to its log, unless the project sets `report = true`; the comment written for the pull request; why it could not start; every control |
| An agentic review | Its findings, summary, tier, checks and files; who asked for it; the commit | What the agent did step by step, its cost, the text of an error, the kit's record; every control |

So where the line is on, an agentic review can be read by anyone who follows the link, whether or not
the person asking also had it posted as a comment.

**A run of a private repository has no public page and no status line**, whatever the project sets.
Neither has one of a project whose own repository is private, of a test whose words in `projects.toml`
name a private repository that a project lists, or of a project that is no longer in the file. The
rule is the one every page goes by (`accounts.repo_access`), asked for someone who can read nothing
private, each time the page is opened: a repository made private since takes its pages with it.

So do not list a private test harness as one of a project's repositories: the tests that name it
would lose their public pages and their lines.
