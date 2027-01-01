# The result contract

A strategy whose run uploads a workflow artifact named `osaid-review-result` needs no adapter
code: set `result = "osaid_review_result"` on the strategy. The artifact holds a `result.json`
and, optionally, the files it names.

```json
{"schema": 1, "verdict": "works", "summary": "Plain text.",
 "tested": [{"repo": "owner/name", "sha": "<40 hex digits>"}],
 "report": "report.html", "comment": "comment.md"}
```

| Key | Meaning |
|---|---|
| `schema` | Required, the number `1`. Anything else and the whole result is refused. |
| `verdict` | `works`, `partial`, `broken` or `inconclusive` ([which](#the-verdict)). Anything else is dropped. Leave it out if the run gives no verdict. |
| `gap` | With `partial`: the biggest thing that was not checked, in a few words, such as `profile switching not tested`. Up to 100 characters, on one line. Ignored with any other verdict. |
| `summary` | Plain text, up to 10,000 characters. Shown escaped, as written. |
| `tested` | The repositories and exact commits the run used. An entry that is not `owner/name` plus a full 40-digit sha is dropped. At most 20. |
| `report` | The name of an HTML file in the same artifact. |
| `comment` | The name of a text or markdown file in the same artifact, offered for copying into a pull request, and for posting on it as the bot where the project allows it (below). |

Every key but `schema` is optional. `report` and `comment` are plain file names: letters,
digits, `.`, `_` and `-`, no `/`, no `..`. Anything else is ignored. Whatever is left out, or
dropped as invalid, is listed on the run page so a reader can see why.

## The verdict

| `verdict` | Shown as | When |
|---|---|---|
| `works` | Works as expected | Everything that matters for the change was checked, and it worked. |
| `partial` | Partly verified, then the `gap` | The main change was seen working and nothing failed, but something that matters could not be checked, or the evidence for it is weak. |
| `broken` | Not working as expected | Something failed, whatever else could not be checked. |
| `inconclusive` | Inconclusive | The main change itself could not be judged. |

The words are in one place, `VERDICT_LABELS` in `webapp/runs/models.py`. A run keeps the verdict it was
given: those from before `partial` existed may say `works` and name what was not checked only in
their summary.

## Limits

An artifact over 200 MB is not read. Inside it, `result.json` may be 1 MB, `comment` 1 MB
and `report` 25 MB (uncompressed). A file over its limit is not kept; the run page says so.
Files are read straight from the artifact and are never written to disk.

## How it is shown

The summary and comment are untrusted text: shown escaped, never as HTML. The report is
untrusted HTML. It is served from its own address with a `sandbox` Content-Security-Policy
and shown in a sandboxed frame without scripts, so write it self-contained: inline CSS, images
as `data:` URIs, no scripts, no external requests. They will not run or load.

### Posting the comment

A project with `[projects.<key>.run_comments] post = true` offers **Post on the pull request**
on a finished, successful run whose comment is shown, to a person who may start that project's
tests (GitHub is asked again before it posts). The bot App posts it once, in
[the form all its comments about runs have](public-runs.md#the-comment): a line with who started the
test and the verdict, and this text folded under it. In the text, @mentions are broken, a tag that
would end the fold early is defused, and images are left out, keeping their captions, unless the pull
request's account is in `inline_images`, or it is `["*"]` (screenshots a test uploads to a private repository show as
broken images to everyone else). The run's page then links the comment. Every post and refusal is in
the audit log, as `run_comment` and `comment_refused`.

Where the project has `[projects.<key>.status_comments] post = true`, the bot posts it by itself when
the test ends, and the button is left for runs without a comment.

## Writing it from GitHub Actions

```yaml
- name: Write result
  if: always()
  run: |
    mkdir -p result
    cp report.html comment.md result/
    jq -n --arg sha "$(git rev-parse HEAD)" --arg repo "$GITHUB_REPOSITORY" \
      '{schema: 1, verdict: "works", summary: "What was checked, in a sentence.",
        tested: [{repo: $repo, sha: $sha}], report: "report.html", comment: "comment.md"}' \
      > result/result.json
- uses: actions/upload-artifact@v7
  if: always()
  with:
    name: osaid-review-result
    path: result/
    retention-days: 14
```

Set `verdict` from what the run actually found; a green job is not a passing test, and a check that
could not be made is not a passing check. The files
expire with the artifact (`retention-days`), so the run page keeps its own copy of the report
the first time someone opens a finished run.
