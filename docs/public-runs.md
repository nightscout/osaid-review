# The bot's comments and public run pages

When a test or an agentic review that someone started ends, the bot comments on the pull request with
what came of it, and links a page about the run that anyone can open.

## The comment

Its form, for a review and for a test (`publicruns/layout.py`):

```
<!-- osaid-review-status-update-comment:<run_uuid> -->

<details><summary>
🤖 @example-dev triggered an agentic review of this PR. There were 4 important findings and one nit:

</summary>
<p>

the findings, the summary and the checks

</p>
</details>
```

```
🤖 @example-dev triggered an agentic test of this PR with Trio Simulator test. The verdict was: <b>✅  Works as expected</b>.
```

```
🤖 @example-dev triggered an agentic test of this PR with Trio Simulator test. The verdict was: <b>🟡  Partly verified: profile switching not tested</b>.
```

- The `run_uuid` in the marker is the one on the run's row (`TestRun` or `AgenticReview`), so a comment
  can be traced to its run; the row has the comment's address (`comment_url`).
- A test's details are the commit, that it is automated and not an approval, the public page's link,
  and then the comment the test itself wrote ([result contract](result-contract.md)). Nobody reads that
  before it is posted. It goes last, so that nothing it leaves open can hide the rest.
- A review's are its findings, its summary, its checks, the same notice that a human review is still
  pending, and the link. Findings that do not fit in one comment are counted instead.
- The person who started the run is mentioned, so GitHub notifies them, and the pull request's
  subscribers as with any comment. Every other mention is broken.
- A run that fails or times out says so in the first line, and a test says where it stopped. **A
  cancelled test, or one that could not start, gets no comment**: nothing said that it had started.
- A failed review's comment has no link. Asked for again, the review keeps its row and gets a new
  `run_uuid`, so its page and its comment are not taken for the failed one's; the audit log keeps the
  failed one's address.
- The text an agent wrote cannot end the fold early or pass for another run's marker, and is cut where
  GitHub's limit would refuse the comment. Folds of its own stay when each tag starts a line, they match
  and none is near a code block that could be misread; otherwise the tags show as text.

A project turns it on in `webapp/config/projects.toml`:

```toml
[projects.trio.status_comments]
post = true      # false, or no table, and the bot comments only when someone asks it to
report = false   # true only where the repository the tests run in is public
```

- It is posted within about 30 seconds of the end. Only runs that a person started get one: no past
  run, no auto-run review and no Autofill.
- **One comment for each run.** Where this is on, a review has no box to tick for a comment, and a
  test's page offers **Post on the pull request** only if it has no comment (an older run, or one GitHub
  refused).
- It never posts twice. The posting is done by the background sync, not by the session that runs, so
  a session that a worker starts again posts nothing more; a comment is claimed in the database before
  it is posted, and one that fails is not tried again unless GitHub answered with its rate limit.
- The page that starts a test or a review says that the bot will comment, and so does the API's and the
  MCP server's preview (`status_comment`).
- Once a new comment is up, the bot hides its earlier ones of the same kind on that pull request as
  outdated (GitHub's own **Hide**), their words untouched: a test hides earlier tests by the same
  strategy, a review hides earlier reviews. It finds them in the audit log. If GitHub refuses, they
  stay as they are and the server logs it.
- A refusal by GitHub is said on the run's or review's own page, and each post and refusal is in the
  audit log, as `run_comment` and `review_comment`.

App C needs no permission it does not have: **Pull requests: Read and write** covers it.

## The public page

A test's page is `/public/runs/<run_uuid>` and a review's is `/public/reviews/<run_uuid>`. Neither
needs a sign-in or has navigation or anything to press. Each address
ends in 64 random hex digits, kept on every test run and review (`run_uuid`); past ones got theirs
in a migration. The run's own page links it. It asks search engines to keep out, and opening it only
reads what is saved.

| | Shown | Left out |
|---|---|---|
| A test | Its state, verdict and summary; the steps and their times; who started it; the options and what to test; the commit | The report and the link to its log, unless the project sets `report = true`; the comment written for the pull request; why it could not start; every control |
| An agentic review | Its findings, summary, tier, checks and files; who asked for it; the commit | What the agent did step by step, its cost, the text of an error, the kit's record; every control |

**A run of a private repository has no public page and no comment of this kind**, whatever the project
sets. Neither has one of a project whose own repository is private, of a test whose words in
`projects.toml` name a private repository that a project lists, or of a project that is no longer in
the file. The rule is the one every page goes by (`accounts.repo_access`), asked for someone who can
read nothing private, each time the page is opened: a repository made private since takes its pages
with it.

So do not list a private test harness as one of a project's repositories: the tests that name it
would lose their public pages and the bot's comments.
