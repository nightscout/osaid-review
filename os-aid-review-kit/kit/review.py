#!/usr/bin/env python3
"""Review records: which files were reviewed, by what, against which checks, and by whom since.

A record is one markdown file under .review/records/, written when a change is reviewed and
committed with it. It names every file the review covered together with the git blob hash of the
exact content reviewed (or "deleted" for a removal), so anyone can tell whether the code in front of
them is the code that was reviewed: a file whose current hash appears in no valid record has not
been reviewed in that form. The record carries the tier, who or what wrote the change, the checks
run and their results, the findings of a fresh-context review and what was done about each, the
author's own account of the change, and the human review, which starts as pending and is filled in
by `signoff`.

A record is an attestation and not a proof: anyone able to run this script can write one. The
coverage check therefore accepts a record only when it is internally consistent with the rules
(its tiers are no lower than the files' tiers now, a high-tier record shows every check passing and
a way back, a person has not asked for changes), and CI reruns the checks independently.

The machine-readable part is a JSON block at the top of the file; the prose below it is rendered
from that block, so the two cannot disagree.

    review.py tier [--base REF]                tier of each changed file (staged when no --base)
    review.py checks [--base REF]              run the gate's checks on the staged change (or commits since REF)
    review.py record [--base REF] --author A --reviewer R --explanation FILE [--findings FILE] [--way-back TEXT]
    review.py check [--base REF]               fail if a changed file's content is in no valid record
    review.py check-push                       pre-push hook: check every ref being pushed (refs on stdin)
    review.py status                           what awaits human review, and what changed since
    review.py signoff ID --by NAME [--verdict approved|changes-requested] [--notes TEXT]
    review.py pr-body --base REF               markdown summary for a pull request description
    review.py trailers MSGFILE                 commit-msg hook: append the record's trailers
    review.py base                             merge-base with the upstream (or default) branch
    review.py status --all                     pending records across every repository in the ledger
    REF may be :root, meaning everything the tip holds (a repository's first commits).

The kit may sit in a subdirectory of a larger repository. The script works in the nearest directory,
from where it is run up to the repository's top, that holds .review/: it gates the files under that
directory and no others, and every path it reads or writes is relative to it.

A repository without the kit installed is reviewed in ambient mode, through the global hooks that
`global.py` points git at. Its records live outside the tree, in a ledger under ~/.review-ledger
with one directory per checkout, so that a fork of somebody else's project gains no `.review/`
directory; its tiers come from the preset that matches its layout, copied into the ledger the first
time and editable there, and the commit trailers name the ledger directory.
"""
import argparse
import collections
import datetime
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib

# git and the tools print UTF-8; Windows would otherwise decode their output as cp1252
UTF8 = {"text": True, "encoding": "utf-8", "errors": "replace"}

DIR = ".review"
RECORDS = DIR + "/records"  # git's separator, since installed-mode records are compared with git's paths
LAST_CHECKS = DIR + "/.last-checks.json"
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.environ.get("REVIEW_LEDGER") or os.path.expanduser("~/.review-ledger")
AMBIENT = False
TIERS = ["low", "medium", "high"]
DELETED = "deleted"
ZERO = "0" * 40
# The gate's own configuration is reviewed at the highest tier, so a change cannot loosen the gate
# and pass through it in the same commit.
GATE = [".review/tiers.toml", ".review/bin/*", ".review/trufflehog-exclude.txt", "lefthook.yml", ".lefthook.yml",
        ".lefthook/*", ".semgrep/*",
        "trufflehog.yml", "trivy.yaml", ".trivyignore", ".github/workflows/*", "biome.json", "biome.jsonc",
        "ruff.toml", ".ruff.toml", "pyproject.toml", ".editorconfig", "detekt.yml", "config/detekt/detekt.yml",
        ".swiftlint.yml", ".pr_agent.toml"]
EXEMPT = [".review/records/*.md", ".review/records/.gitkeep", ".review/README.md", ".review/.last-checks.json",
          ".review/.test-output.txt", ".review/.test-integration.txt"]


def git(*args, check=True, strip=True):
    p = subprocess.run(["git", "-c", "core.quotepath=off", *args], capture_output=True, **UTF8)
    if check and p.returncode != 0:
        raise SystemExit(f"review: git {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout.strip() if strip else p.stdout


def project_root():
    """The nearest directory from here up to the repository's top that holds .review/, else the top.
    A kit in a subdirectory of a larger repository gates that subdirectory and nothing outside it."""
    top = git("rev-parse", "--show-toplevel")
    parts = [p for p in git("rev-parse", "--show-prefix").split("/") if p]
    for n in range(len(parts), 0, -1):
        here = os.path.join(top, *parts[:n])
        if os.path.isdir(os.path.join(here, ".review")):
            return here
    return top


def ambient_dir(toplevel):
    """The ledger directory for a checkout: its path under the home directory, or its absolute path."""
    top, home = os.path.abspath(toplevel), os.path.abspath(os.path.expanduser("~"))
    if os.path.normcase(top).startswith(os.path.normcase(home) + os.sep):
        rel = os.path.join("home", os.path.relpath(top, home))
    else:
        # the drive becomes a directory name rather than being dropped, so C:\\src\\x and D:\\src\\x
        # stay apart, and a Windows path cannot replace the ledger root in the join
        drive, tail = os.path.splitdrive(top)
        rel = os.path.join("abs", drive.rstrip(":").replace("\\", "_").replace("/", "_") or "root", tail.lstrip("\\/"))
    return os.path.join(LEDGER, "repos", rel)


def enter_ambient(toplevel):
    global DIR, RECORDS, LAST_CHECKS, AMBIENT
    AMBIENT = True
    DIR = ambient_dir(toplevel)
    home = os.path.abspath(os.path.expanduser("~"))
    old = os.path.join(LEDGER, "repos", os.path.relpath(os.path.abspath(toplevel), home))
    inside = os.path.normcase(os.path.abspath(toplevel)).startswith(os.path.normcase(home) + os.sep)
    if inside and not os.path.exists(DIR) and os.path.isdir(os.path.join(old, "records")):
        os.makedirs(os.path.dirname(DIR), exist_ok=True)
        os.rename(old, DIR)  # the ledger layout before 20 November 2026 had no home/ or abs/ prefix
    RECORDS = os.path.join(DIR, "records")
    LAST_CHECKS = os.path.join(DIR, ".last-checks.json")
    tiers = os.path.join(DIR, "tiers.toml")
    if not os.path.exists(tiers):
        sys.path.insert(0, os.path.join(KIT, "kit"))
        from install import detect_preset
        os.makedirs(DIR, exist_ok=True)
        preset = os.path.join(KIT, "templates", "tiers", f"{detect_preset(toplevel)}.toml")
        with open(preset, encoding="utf-8") as src, \
                open(tiers, "w", encoding="utf-8") as dst:
            dst.write(f"# Ambient-mode tiers for {toplevel}, copied from the kit's preset; edit freely.\n" + src.read())
    # lintgate reads the exempt list from here, and lints with the kit's configs where the repo has none
    os.environ["REVIEW_TIERS"] = tiers
    os.environ["REVIEW_CONFIG_FALLBACK"] = os.path.join(KIT, "templates", "ambient")


def ledger_commit(path, message):
    """The ledger is its own git repository, so a record's history (a sign-off included) is kept."""
    if not os.path.isdir(os.path.join(LEDGER, ".git")):
        git("init", "-q", LEDGER)
        git("-C", LEDGER, "config", "review.ambient", "false")
        with open(os.path.join(LEDGER, ".gitignore"), "w", encoding="utf-8") as f:
            f.write(".last-checks.json\n")
    git("-C", LEDGER, "add", "-A")  # the whole ledger, so a directory moved by the layout change is kept
    git("-C", LEDGER, "commit", "-q", "--no-verify", "-m", message)


def config():
    path = os.environ.get("REVIEW_TIERS") or os.path.join(DIR, "tiers.toml")
    if not os.path.exists(path):
        raise SystemExit(f"review: {path} is missing; run the kit's install.py on this repository")
    with open(path, "rb") as f:
        return tomllib.load(f)


def match(path, patterns):
    return next((p for p in patterns if fnmatch.fnmatch(path, p)), None)


def tier_of(path, cfg):
    """Highest tier whose patterns match; unmatched code takes the configured default (medium)."""
    if match(path, GATE):
        return "high", "part of the review gate"
    if match(path, EXEMPT) or match(path, cfg.get("exempt", {}).get("paths", [])):
        return None, "exempt"
    for t in reversed(TIERS):
        p = match(path, cfg.get(t, {}).get("paths", []))
        if p:
            return t, f"matches {p}"
    return cfg.get("default_tier", "medium"), "no pattern matched; default tier"


def has_commit(ref="HEAD"):
    return subprocess.run(["git", "rev-parse", "--verify", "-q", ref], capture_output=True).returncode == 0


def span_of(base=None, tip=None):
    """(old, new): new is '' for the index, else a commit; old is what the change is measured from."""
    if base is None:
        return ("HEAD" if has_commit() else None), ""
    tip = tip or "HEAD"
    if base == ":root":  # everything the tip holds, as for a first push
        return git("hash-object", "-t", "tree", "/dev/null"), git("rev-parse", tip)
    p = subprocess.run(["git", "merge-base", base, tip], capture_output=True, **UTF8)
    if p.returncode == 1 and not p.stdout.strip():
        # unrelated histories, as after a rewrite: nothing is shared, so everything the tip holds is new
        print(f"review: {tip} shares no history with {base}, so it is measured from the empty tree", file=sys.stderr)
        return span_of(":root", tip)
    return git("merge-base", base, tip), git("rev-parse", tip)  # any other failure (a bad ref) still stops here


def changed(span):
    """{path: status} for every file the span adds, modifies, deletes or changes the type of."""
    old, new = span
    # --relative: only this directory's files, with paths from it, where the kit is in a subdirectory
    args = ["diff", "--name-status", "-z", "--no-renames", "--relative"]
    if new == "":
        args.append("--cached")
        if old is None:
            args.append(git("hash-object", "-t", "tree", "/dev/null"))
    else:
        args += [old, new]
    parts = git(*args).split("\0")
    return {parts[i + 1]: parts[i][0] for i in range(0, len(parts) - 1, 2) if parts[i]}


def blob(path, spec, status="M"):
    # ./ makes git read the path from the working directory, as every path here is, not from the top
    return DELETED if status == "D" else git("rev-parse", f"{spec}:./{path}")


def reviewable(span, cfg):
    return {p: s for p, s in changed(span).items() if tier_of(p, cfg)[0]}


def parse_record(text):
    m = re.search(r"```json\n(.*?)\n```", text, re.S)
    return json.loads(m.group(1)) if m else None


def records_at(spec):
    """Records as git holds them: '' for the index (what a commit will contain), or a commit. In
    ambient mode the records are not in the tree, and every record in the ledger is read instead."""
    if AMBIENT:
        return load_records()
    if spec is None:
        return []
    listing = (git("ls-files", "--cached", "--", RECORDS) if spec == "" else
               git("ls-tree", "-r", "--name-only", spec, "--", RECORDS, check=False))
    recs = [parse_record(git("show", f"{spec}:./{p}")) for p in listing.splitlines() if p.endswith(".md")]
    return [r for r in recs if r]


def load_records():
    recs = []
    if os.path.isdir(RECORDS):
        for name in sorted(os.listdir(RECORDS)):
            if name.endswith(".md"):
                with open(os.path.join(RECORDS, name), encoding="utf-8") as f:
                    r = parse_record(f.read())
                if r:
                    recs.append(r)
    return recs


def invalid(rec, cfg):
    """Why a record cannot count as coverage, or None. `record` refuses on the same rules, so a record
    found in a tree or the ledger is held to exactly what its creation was."""
    need = {"id", "tier", "author", "reviewer", "files", "checks", "findings", "explanation", "human_review"}
    if not isinstance(rec, dict) or need - rec.keys():
        return f"missing {sorted(need - rec.keys()) if isinstance(rec, dict) else 'everything'}"
    if rec["human_review"].get("status") == "changes-requested":
        return "a human reviewer asked for changes"
    for f in rec["findings"]:
        if not isinstance(f, dict) or f.get("label") not in ("important", "nit", "pre-existing") \
                or not f.get("summary") or not f.get("disposition"):
            return f"a finding needs a label (important/nit/pre-existing), a summary and a disposition: {f}"
        if f["label"] == "important" and f["disposition"] != "fixed":
            return f"an important finding must be fixed before commit: {f.get('summary')}"
    if not rec["checks"] or not any(c.get("name", "").startswith("lint") for c in rec["checks"]):
        return "no checks recorded"
    tests = [c for c in rec["checks"] if c.get("name", "").startswith("tests")]
    failed = [c["name"] for c in tests if c.get("result") not in ("pass", "not configured")]
    if failed:
        return f"tests that did not pass: {', '.join(failed)}"
    for f in rec["files"]:
        now = tier_of(f["path"], cfg)[0]
        if now and TIERS.index(now) > TIERS.index(f.get("tier", "low")):
            return f"{f['path']} is {now} tier now but was recorded as {f.get('tier')}"
    if rec["tier"] == "high" or any(f.get("tier") == "high" for f in rec["files"]):
        failed = [c["name"] for c in rec["checks"] if c.get("result") not in ("pass", "not configured")]
        if failed:
            return f"a high-tier change needs every check to pass; not passing: {', '.join(failed)}"
        if not rec.get("way_back"):
            return "a high-tier change needs --way-back (how to undo it once used)"
        # the dose path needs tests; gate configuration is high tier so it cannot loosen itself, not for this
        dose = [f["path"] for f in rec["files"] if tier_of(f["path"], cfg)[1].startswith("matches")
                and tier_of(f["path"], cfg)[0] == "high"]
        if dose and not any(c.get("result") == "pass" for c in tests):
            return f"a change to {dose[0]} needs tests that ran and passed; name them under [tests] in tiers.toml"
    return None


def coverage(recs, cfg):
    out = {}
    for r in recs:
        if not invalid(r, cfg):
            for f in r["files"]:
                out[(f["path"], f["blob"])] = r["id"]
    return out


def render(rec):
    lines = [f"# Review record {rec['id']}", "",
             "Generated by review.py from the JSON block; edit through `review.py`, not by hand.", "",
             "```json", json.dumps(rec, indent=1), "```", "",
             f"Tier: {rec['tier']}. Written by {rec['author']}. Reviewed by {rec['reviewer']}.",
             f"Recorded {rec['created']} on branch {rec['branch']}, parent commit {rec['parent'][:10]}; "
             f"covers the {rec.get('scope', 'staged change')}.", "",
             "## Files reviewed", "", "| File | Blob | Tier | Why |", "|---|---|---|---|"]
    lines += [f"| `{f['path']}` | `{f['blob'][:10]}` | {f['tier']} | {f['tier_reason']} |" for f in rec["files"]]
    lines += ["", "## The change, in the author's words", "", rec["explanation"].strip(), "",
              "## Checks", "", "| Check | Result | Detail |", "|---|---|---|"]
    lines += [f"| {c['name']} | {c['result']} | {c.get('detail', '')} |" for c in rec["checks"]]
    lines += ["", "## Review findings", ""]
    if rec["findings"]:
        lines += ["| Label | Finding | Disposition |", "|---|---|---|"]
        lines += [f"| {f['label']} | {f['summary']} | {f['disposition']} |" for f in rec["findings"]]
    else:
        lines += ["The reviewer reported no findings."]
    lines += ["", "## Way back", "", rec.get("way_back") or "Not stated.", "", "## Human review", ""]
    h = rec["human_review"]
    if h["status"] == "pending":
        script = os.path.join(KIT, "kit", "review.py") if AMBIENT else ".review/bin/review.py"
        where = rec.get("repo", "the repository")
        lines += [f"Pending. Run `python3 {script} signoff {rec['id']} --by NAME` in {where} "
                  "after reading the files listed above."]
    else:
        lines += [f"{h['status']} by {h['by']} on {h['date']}.", "", h.get("notes") or ""]
    return "\n".join(lines) + "\n"


def write(rec):
    os.makedirs(RECORDS, exist_ok=True)
    path = os.path.join(RECORDS, f"{rec['id']}.md")
    text = render(rec)  # before the file is opened, so a failure cannot leave an empty record behind
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if AMBIENT:
        ledger_commit(path, f"{rec['id']} {rec['human_review']['status']}: {rec.get('repo', '')}")
    return path


def unstaged(paths):
    """Staged files whose working copy differs from the index. The scanners and tests read the
    working copy, so they would be checking something other than what gets committed."""
    present = [p for p in paths if os.path.exists(p)]
    if not present:
        return []
    return [p for p in git("diff", "--name-only", "-z", "--relative", "--", *present).split("\0") if p]


def tree_dirty(against):
    """Tracked edits or untracked files outside what is being checked. The configured tests run on the
    working tree as a whole, so any of these would feed them content that is not being committed."""
    # not stripped: the first entry's leading space is its index column. Porcelain paths start at the
    # repository's top whatever the directory, so in a subdirectory they are cut to this directory's
    prefix = git("rev-parse", "--show-prefix")
    # --no-renames: with -z a rename's old path comes as an entry of its own, which would read as a status line
    lines = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", "--", ".",
                strip=False).split("\0")
    out = []
    for line in lines:
        if not line:
            continue
        x, y, path = line[0], line[1], line[3:].removeprefix(prefix)
        if path.startswith(DIR + "/"):
            continue
        if line.startswith("??") or y != " " or (against == "HEAD" and x != " "):
            out.append(path)
    return out


def scope(a, cfg):
    """(span, {path: status}, {path: blob}) for the staged change or the commits since --base."""
    span = span_of(a.base)
    files = reviewable(span, cfg)
    spec = span[1]
    if a.base is not None and spec:
        # Upstream's own content, as the push hook judges it, is not the fork's change: a sync merge is
        # checked and recorded on the files the fork changed, never on upstream's (29 Nov 2026).
        upstream = published({p: blob(p, spec, st) for p, st in files.items()}, span[0], [spec])
        files = {p: st for p, st in files.items() if p not in upstream}
    if spec == "":
        dirty = unstaged(list(files))
        if dirty:
            raise SystemExit("review: these staged files also have unstaged edits, so the checks would "
                             f"read different content from what is committed: {', '.join(dirty)}. "
                             "Stage or stash the edits (git stash --keep-index) first.")
    elif files:
        live = [p for p, s in files.items() if s != "D"]
        if live and subprocess.run(["git", "diff", "--quiet", "HEAD", "--", *live]).returncode:
            raise SystemExit("review: with --base the files must match HEAD on disk; commit or stash the edits")
    return span, files, {p: blob(p, spec, s) for p, s in files.items()}


def cmd_base(a):
    """The commit a push or pull request is measured from: the upstream, else the default branch."""
    for ref in ("@{u}", "origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if has_commit(ref):
            print(git("merge-base", ref, "HEAD"))
            return 0
    raise SystemExit("review: no upstream or default branch to compare against")


def cmd_tier(a):
    cfg = config()
    for p, s in changed(span_of(a.base)).items():
        t, why = tier_of(p, cfg)
        print(f"{t or '-':7} {s} {p}  ({why})")


def cmd_checks(a):
    """Run the configured checks on the change and remember the results against its blobs."""
    cfg = config()
    here = os.path.dirname(os.path.abspath(__file__))
    lint = [sys.executable, os.path.join(here, "lintgate.py"), "--mode", cfg.get("mode", "adopt")]
    if cfg.get("tests"):
        dirty = tree_dirty("index" if a.base is None else "HEAD")
        if dirty:
            raise SystemExit("review: the tests run on the whole working tree, and it holds changes that are not "
                             f"part of this {'commit' if a.base is None else 'range'}: {', '.join(dirty[:8])}"
                             f"{' ...' if len(dirty) > 8 else ''}. Run `git stash push --keep-index "
                             "--include-untracked`, rerun, then `git stash pop`.")
    span, files, blobs = scope(a, cfg)
    # a symlink's content is its target's path; semgrep refuses one as a scan root
    live = [p for p, s in files.items() if s != "D" and not os.path.islink(p)]
    only = []
    if a.base is not None:
        fd, listing = tempfile.mkstemp(prefix="review-lint-", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("".join(f"{p}\0" for p in files))  # NUL: a path may hold a newline
        only = ["--only", listing]
    checks = [("lint (new findings)", [*lint, *(["--staged"] if a.base is None else ["--base", a.base]), *only])]
    if live:
        checks.append(("secrets (trufflehog)", [sys.executable, os.path.join(here, "review.py"), "secrets", *live]))
        checks.append(("semgrep (kit rules)", [sys.executable, os.path.join(here, "review.py"), "semgrep", *live]))
    for name, command in cfg.get("tests", {}).items():
        # sh where there is one (Git for Windows provides it); otherwise the platform's own shell
        checks.append((f"tests: {name}", ["sh", "-c", command] if shutil.which("sh") else command))
    results = []
    try:
        for name, command in checks:
            try:
                if isinstance(command, list):
                    command = [shutil.which(command[0]) or command[0], *command[1:]]  # finds .cmd shims on Windows
                p = subprocess.run(command, capture_output=True, **UTF8, shell=isinstance(command, str))  # noqa: S602 nosemgrep
                result = "pass" if p.returncode == 0 else "fail"
                tail = (p.stdout + p.stderr).strip().splitlines()[-1:] or [""]
                results.append({"name": name, "result": result, "detail": tail[0][:200].replace("|", "/")})
            except FileNotFoundError:
                results.append({"name": name, "result": "not run", "detail": f"{command[0]} is not installed"})
            print(f"{results[-1]['result']:8} {name}  {results[-1]['detail']}")
    finally:
        if only:  # the scope list, written above for lintgate
            os.unlink(only[1])
    if not cfg.get("tests"):
        # said in the record, so a reader is not left to infer it from a test row that is missing
        results.append({"name": "tests", "result": "not configured", "detail": "no [tests] in tiers.toml"})
        print("not configured  tests")
    with open(LAST_CHECKS, "w", encoding="utf-8") as f:
        json.dump({"base": a.base, "blobs": blobs, "checks": results}, f, indent=1)
    return 1 if any(r["result"] not in ("pass", "not configured") for r in results) else 0


def cmd_semgrep(a):
    """The kit's Semgrep rules on the named files. A finding the same rule also makes, on the same text,
    in upstream's copy of the file (a branch of upstream_refs) is written to a report to send upstream
    and does not fail: the fork did not introduce it, and changing upstream's lines here would only
    conflict with upstream later. Both must hold: the content match keeps the fork's edit to one line of
    a multi-line finding, or its removal of a guard, its own, and the blame keeps the fork's own lines its
    own where they also reached a branch named as upstream. Every other finding fails, and so does a scan
    that errors or prints no report."""
    ambient = AMBIENT or not os.path.exists(DIR)  # a child of `checks`: the repository says, as for cmd_secrets
    rules = os.path.join(KIT, "templates", ".semgrep") if ambient else ".semgrep/"
    results = semgrep_results(rules, a.paths)
    upstream = {}
    for ref in upstream_refs():
        with tempfile.TemporaryDirectory(prefix="review-upstream-") as tmp:
            copied = []
            for path in sorted({r["path"] for r in results}):
                text = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True).stdout
                if text:
                    os.makedirs(os.path.dirname(os.path.join(tmp, path)) or tmp, exist_ok=True)
                    with open(os.path.join(tmp, path), "wb") as f:
                        f.write(text)
                    copied.append(path)
            if copied:
                found = semgrep_results(rules, copied, cwd=tmp)
                upstream[ref] = collections.Counter(finding_key(r, tmp) for r in found)
    own, theirs = [], []
    for r in results:
        key = finding_key(r)
        # each finding upstream has covers one here, so a copy the fork made of upstream's pattern is its own;
        # and upstream wrote every line of it, so the fork's work cherry-picked onto a branch named as upstream,
        # or its edit to one line of the span, stays the fork's
        ref = next((u for u, found in upstream.items() if found[key] and upstream_wrote(r, u)), None)
        if ref:
            upstream[ref][key] -= 1
        (theirs if ref else own).append((r, ref))
    for r, _ in own:
        print(f"FINDING  {r['check_id'].rsplit('.', 1)[-1]} {r['path']}:{r['start']['line']}")
    report = ""
    if theirs:
        folder = os.path.join(ambient_dir(os.getcwd()) if ambient else DIR, "upstream-findings")
        os.makedirs(folder, exist_ok=True)
        report = os.path.join(folder, datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S-%f") + ".md")
        with open(report, "w", encoding="utf-8") as f:
            f.write(upstream_report(theirs))
    print(f"semgrep: {len(own)} finding(s) of this change" +
          (f", {len(theirs)} also in upstream's copy, reported in {report}" if theirs else ""))
    return 1 if own else 0


def upstream_wrote(r, ref):
    """Whether every line of the finding blames to a commit that ref contains (an uncommitted line never does)."""
    out = git("blame", "--porcelain", "-L", f"{r['start']['line']},{r['end']['line']}", "--", r["path"], check=False)
    header = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})? \d+ \d+")  # SHA-1 or SHA-256
    shas = {line.split(" ", 1)[0] for line in out.splitlines() if header.match(line)}
    return bool(shas) and all(sha.strip("0") and subprocess.run(
        ["git", "merge-base", "--is-ancestor", sha, ref], capture_output=True).returncode == 0 for sha in shas)


def semgrep_results(rules, paths, cwd=None):
    exe = shutil.which("semgrep")
    if exe is None:
        raise SystemExit("review: semgrep is not installed, so the rule scan cannot run")
    p = subprocess.run([exe, "scan", "--metrics=off", "--json", "--quiet", "--config", os.path.abspath(rules), *paths],
                       capture_output=True, cwd=cwd, **UTF8)
    try:
        out = json.loads(p.stdout)
    except ValueError:
        raise SystemExit(f"review: semgrep printed no report: {p.stderr.strip()[-300:]}") from None
    if p.returncode != 0 or out.get("errors"):
        why = json.dumps(out["errors"]) if out.get("errors") else p.stderr.strip()[-300:]
        raise SystemExit(f"review: semgrep failed: {why}")
    return out["results"]


def finding_key(r, root="."):
    """A finding by rule, file and the text it spans, whitespace collapsed, so it matches wherever the line moved."""
    with open(os.path.join(root, r["path"]), encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()[r["start"]["line"] - 1:r["end"]["line"]]
    return r["check_id"].rsplit(".", 1)[-1], r["path"], " ".join(" ".join(lines).split())


def upstream_report(findings):
    """Markdown for upstream: each finding with its rule, its line and the commit that last wrote that line."""
    head = git("rev-parse", "--short", "HEAD", check=False)
    lines = ["# Semgrep findings on upstream's lines", "",
             f"Repository {os.path.basename(os.getcwd())}, branch {git('branch', '--show-current', check=False)}, "
             f"HEAD {head}. These lines were written upstream and were not changed here; the kit lists them "
             "to send upstream and does not block on them.", ""]
    by_rule = {}
    for r, ref in findings:
        by_rule.setdefault((r["check_id"].rsplit(".", 1)[-1], r["extra"]["message"]), []).append((r, ref))
    for (rule, message), items in sorted(by_rule.items()):
        lines += [f"## {rule} ({len(items)})", "", message, ""]
        for r, ref in items:
            line = r["start"]["line"]
            sha = git("blame", "--porcelain", "-L", f"{line},{line}", "--", r["path"], check=False).split(" ", 1)[0]
            who = (git("log", "-1", "--date=short", "--format=%h %ad %an: %s", sha, check=False)
                   if sha.strip("0") else "uncommitted")
            lines += [f"- `{r['path']}:{line}`, last written in {who} (also in {ref.removeprefix('refs/remotes/')})",
                      f"  `{source_line(r['path'], line)[:160]}`"]
        lines.append("")
    return "\n".join(lines)


def source_line(path, n):
    """The line itself, read from the file: Semgrep without a login prints `requires login` in its place."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return next((line.strip() for i, line in enumerate(f, 1) if i == n), "")


def cmd_secrets(a):
    """TruffleHog on the named files. A value the same file already holds on a remote-tracking branch is
    listed but does not fail, since it has left the machine already and this commit sends nothing new: the
    Firebase keys in AndroidAPS's google-services.json and Trio's GoogleService-Info.plist are public
    by design, and TruffleHog reads their AIza prefix as a Gemini key."""
    hog = shutil.which("trufflehog")
    if hog is None:
        raise SystemExit("review: trufflehog is not installed, so the secret scan cannot run")
    # `checks` runs this as a child that inherits REVIEW_TIERS and so skips enter_ambient; the repository
    # itself says which mode applies, as it does for the gate in main (cwd is the toplevel here)
    ambient = AMBIENT or not os.path.exists(DIR)
    hog_cfg = os.path.join(KIT, "templates", "trufflehog.yml") if ambient else "trufflehog.yml"
    p = subprocess.run([hog, "filesystem", "--no-update", "--no-verification", "--json",
                        "--config", hog_cfg, *a.paths], capture_output=True, **UTF8)
    if p.returncode != 0:
        raise SystemExit(f"review: trufflehog failed: {p.stderr.strip()[-300:]}")
    remotes = git("for-each-ref", "--format=%(refname)", "refs/remotes", check=False).split()
    new = 0
    for line in p.stdout.splitlines():
        r = json.loads(line)
        fs = r["SourceMetadata"]["Data"]["Filesystem"]
        # RawV2 is set where Raw is only the public half of a pair (an AWS key ID), and git grep reads a
        # newline in -e as two patterns, so neither kind is ever counted as known
        known = remotes and r["Raw"] and not r.get("RawV2") and "\n" not in r["Raw"] and subprocess.run(
            ["git", "grep", "-q", "-F", "-e", r["Raw"], *remotes, "--", f":(literal){fs['file']}"],
            capture_output=True).returncode == 0
        new += not known
        name = (r.get("ExtraData") or {}).get("name") or r["DetectorName"]  # custom detectors keep theirs here
        print(f"{'published' if known else 'SECRET':9} {name} in {fs['file']}:{fs.get('line')}"
              f"{'  (already on a remote-tracking branch, not blocking)' if known else ''}")
    print(f"secret scan: {new} new finding(s)")
    return 1 if new else 0


def cmd_record(a):
    cfg = config()
    span, files, blobs = scope(a, cfg)
    if not files:
        raise SystemExit("review: nothing in this change needs a record")
    try:
        with open(LAST_CHECKS, encoding="utf-8") as f:
            last = json.load(f)
    except FileNotFoundError:
        raise SystemExit("review: run `review.py checks` on this change first") from None
    if last["blobs"] != blobs or last.get("base") != a.base:
        raise SystemExit("review: the files changed after `review.py checks` ran, or it ran on a different "
                         "range; run it again with the same arguments")
    with open(a.findings, encoding="utf-8") if a.findings else open(os.devnull, encoding="utf-8") as fh:
        findings = json.loads(fh.read() or "[]")
    tiers = {p: tier_of(p, cfg) for p in files}
    tier = max((t for t, _ in tiers.values()), key=TIERS.index)
    now = datetime.datetime.now(datetime.UTC)
    with open(a.explanation, encoding="utf-8") as fh:
        explanation = fh.read()
    rec = {
        "id": now.strftime("%Y%m%d-%H%M%S") + "-" + git("write-tree")[:7],
        "created": now.isoformat(timespec="seconds"),
        "branch": git("branch", "--show-current", check=False) or "(detached)",
        "parent": git("rev-parse", "HEAD") if has_commit() else "(first commit)",
        "scope": "staged change" if a.base is None else f"commits since {span[0][:10]}",
        "tier": tier,
        "author": a.author,
        "reviewer": a.reviewer,
        "files": [{"path": p, "blob": blobs[p], "tier": tiers[p][0], "tier_reason": tiers[p][1]} for p in files],
        "explanation": explanation,
        "checks": last["checks"],
        "findings": findings,
        "way_back": a.way_back,
        "human_review": {"status": "pending"},
    }
    if AMBIENT:
        # a committed record stays free of local paths; a ledger record needs them to be found again
        rec["repo"] = os.getcwd()
        rec["origin"] = re.sub(r"//[^/@]+@", "//", git("remote", "get-url", "origin", check=False))  # no tokens
    why = invalid(rec, cfg)
    if why:
        raise SystemExit(f"review: {why}")
    path = write(rec)
    if not AMBIENT:
        git("add", path)
    print(path)


def upstream_refs():
    """The branches whose content counts as somebody else's: `review.upstream` (repeatable) where set,
    else the default branch of each remote other than origin. Never every remote-tracking ref, since
    the developer's own pushed branches are remote-tracking refs too, and never origin by default,
    since in a repository that is not a fork origin's default branch is the developer's own."""
    # --local, so `git -c review.upstream=HEAD push` cannot exempt everything; and only remote-tracking
    # refs, since naming a local branch would make the tip its own upstream
    named = git("config", "--local", "--get-all", "review.upstream", check=False).split()
    if named:
        full = [git("rev-parse", "--symbolic-full-name", n, check=False) for n in named]
        return [f for f in full if f.startswith("refs/remotes/")]
    refs = []
    for remote in git("remote", check=False).split():
        if remote == "origin":
            continue
        head = git("symbolic-ref", "-q", f"refs/remotes/{remote}/HEAD", check=False)
        refs += [head] if head else [r for r in (f"refs/remotes/{remote}/{b}" for b in ("main", "master", "dev"))
                                     if has_commit(r)][:1]
    return refs


def blobs_at(spec, paths):
    out = {}
    for entry in git("ls-tree", "-z", spec, "--", *paths).split("\0"):
        if "\t" in entry:
            meta, path = entry.split("\t", 1)
            out[path] = meta.split()[2]
    return out


def published(pairs, base, tips):
    """Paths whose state in this change is upstream's doing, through a merge. For each upstream branch,
    m = merge-base(ref, tip) is what the tip has taken in from it; a point the base already contained
    brought nothing new. A path counts only when the fork never changed it (identical, or absent, at
    the base and where fork and upstream diverged) and the tip now matches m, so upstream made the
    change and taking it overrides no work of the fork's: a revert of the fork's own change, or a
    deletion of a file the fork modified, still needs a record."""
    left = dict(pairs)
    found = set()
    if not base:
        return found
    for r in upstream_refs():
        for t in tips:
            m = git("merge-base", r, t, check=False)
            # captured: with a tree base (`:root`) git prints an error, which is not a failure here
            contained = subprocess.run(["git", "merge-base", "--is-ancestor", m, base], capture_output=True)
            if not left or not m or contained.returncode == 0:
                continue
            at_m = blobs_at(m, list(left))
            if has_commit(f"{base}^{{commit}}"):
                fork = git("merge-base", m, base)
                at_fork, at_base = (blobs_at(c, list(left)) for c in (fork, base))
            else:  # `:root`, measured from the empty tree: the fork held nothing before the span
                at_fork = at_base = {}
            for path, b in list(left.items()):
                ours = None if b == DELETED else b
                if at_base.get(path) == at_fork.get(path) and at_m.get(path) == ours:
                    found.add(path)
                    del left[path]
    return found


def on_disk(path):
    """The blob hash git would store for the file as it is now; for a symlink that is the link
    itself, not the file it points to, which is what `git hash-object PATH` would read."""
    if os.path.islink(path):
        return subprocess.run(["git", "hash-object", "--stdin"], input=os.fsencode(os.readlink(path)),
                              capture_output=True, check=True).stdout.decode().strip()
    return git("hash-object", path)


def drifted(f):
    """Whether a recorded file is no longer on disk as it was reviewed: changed, gone, or back after
    a reviewed deletion."""
    if f["blob"] == DELETED:
        return os.path.lexists(f["path"])
    return not os.path.lexists(f["path"]) or on_disk(f["path"]) != f["blob"]


def uncovered(span, cfg):
    """Files in the span whose content is in no valid record held at the span's tip, leaving out
    content already published on a remote-tracking branch."""
    files = reviewable(span, cfg)
    cov = coverage(records_at(span[1]), cfg)
    missing = {p: blob(p, span[1], s) for p, s in files.items()}
    missing = {p: b for p, b in missing.items() if (p, b) not in cov}
    if not missing:
        return []
    tips = [span[1]] if span[1] else [t for t in ("MERGE_HEAD",) if has_commit(t)]
    done = published(missing, span[0], tips) if tips else set()
    return [p for p in missing if p not in done]


def report(missing):
    for p in missing:
        print(f"unreviewed: {p}")
    if missing:
        print("review: these files are in no valid review record in their current form. Run "
              "`review.py checks`, a fresh-context review, then `review.py record`.", file=sys.stderr)
        return 1
    return 0


def cmd_check(a):
    cfg = config()
    span = span_of(a.base)
    if a.base is None:
        dirty = unstaged(list(reviewable(span, cfg)))
        if dirty:
            print("review: staged files with unstaged edits (the commit hooks would scan the wrong content): "
                  + ", ".join(dirty), file=sys.stderr)
            return 1
    missing = uncovered(span, cfg)
    if os.environ.get("REVIEW_SKIP") and a.base is None:
        print(f"review: REVIEW_SKIP set ({os.environ['REVIEW_SKIP']}); {len(missing)} unreviewed file(s) "
              "will be flagged in the commit trailers and must be recorded before push")
        return 0
    return report(missing)


def nearest_origin_branch(tip):
    """The origin branch the fewest of tip's commits are missing from, so a branch made from a feature
    branch is measured from that branch and not the default one; ':root' when there is none. Only
    refs whose commit origin still has count, since a local remote-tracking ref can be set by hand."""
    p = subprocess.run(["git", "ls-remote", "--heads", "origin"], capture_output=True, **UTF8)
    if p.returncode != 0:  # origin unreachable: the default branch, as before, rather than exempting more
        return next((r for r in ("origin/HEAD", "origin/main", "origin/master") if has_commit(r)), ":root")
    live = {line.split()[0] for line in p.stdout.splitlines() if line.strip()}
    best = None
    for ref in git("for-each-ref", "--format=%(refname)", "refs/remotes/origin", check=False).split():
        sha = git("rev-parse", ref, check=False)
        if sha not in live:
            continue
        mb = subprocess.run(["git", "merge-base", ref, tip], capture_output=True, **UTF8).stdout.strip()
        if mb:
            n = int(git("rev-list", "--count", f"{mb}..{tip}"))
            best = min(best or (n, ref), (n, ref))
    return best[1] if best else ":root"


def cmd_check_push(a):
    """Lines on stdin are '<local ref> <local sha> <remote ref> <remote sha>', one per ref pushed."""
    cfg = config()
    missing = []
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4 or parts[1] == ZERO:
            continue  # malformed, or a deletion of the remote ref
        local, remote = parts[1], parts[3]
        if remote != ZERO and has_commit(remote):
            base = remote
        else:
            # a new branch: measure from the origin branch it grew from, or from nothing on a first push
            base = nearest_origin_branch(local)
            if base == ":root":
                print(f"review: no remote sha, and no origin branch shares history with {parts[0]}, so it is "
                      "measured from the empty tree and every file it holds needs a record", file=sys.stderr)
        missing += [f"{p} (in {parts[0]})" for p in uncovered(span_of(base, local), cfg)]
    return report(missing)


def status_all():
    """Records awaiting a person across every checkout in the ledger. Repositories with the kit
    installed keep their records in their own tree, so they are not listed here."""
    root = os.path.join(LEDGER, "repos")
    n = 0
    for d, _, names in sorted(os.walk(root)):
        for name in sorted(names):
            if d.endswith(os.sep + "records") and name.endswith(".md"):
                with open(os.path.join(d, name), encoding="utf-8") as f:
                    r = parse_record(f.read())
                if r and r.get("human_review", {}).get("status") == "pending":
                    n += 1
                    print(f"pending  {r['tier']:6} {r['id']}  {r.get('repo', d)}  {len(r['files'])} file(s), "
                          f"written by {r['author']}")
    print(f"review: {n} record(s) in {root} await human review")
    return 0


def cmd_status(a):
    cfg = config()
    recs = load_records()
    pending = [r for r in recs if r.get("human_review", {}).get("status") == "pending"]
    for r in sorted(pending, key=lambda r: (-TIERS.index(r["tier"]), r["id"])):
        print(f"pending  {r['tier']:6} {r['id']}  {len(r['files'])} file(s), written by {r['author']}")
    for r in recs:
        why = invalid(r, cfg)
        if why:
            print(f"invalid  {r.get('id', '?')}: {why}; it does not count as review")
    latest = {}
    for r in recs:
        for f in r["files"]:
            latest[f["path"]] = (f, r["id"])
    for path, (f, rid) in sorted(latest.items()):
        if os.path.lexists(path) and drifted(f):  # a missing file may only belong to another branch
            print(f"changed  {path}: differs from the content reviewed in {rid}")
    if not pending:
        print("review: no records await human review")


def cmd_signoff(a):
    recs = {r["id"]: r for r in load_records()}
    rec = recs.get(a.id) or sys.exit(f"review: no record {a.id}")
    drift = [f["path"] for f in rec["files"] if drifted(f)]
    if drift and not a.force:
        raise SystemExit("review: these files differ from the reviewed content, so a sign-off would not "
                         f"describe what is on disk: {', '.join(drift)} (use --force to sign the record anyway)")
    rec["human_review"] = {"status": a.verdict, "by": a.by, "notes": a.notes or "",
                           "date": datetime.date.today().isoformat(), "files_differ_at_signoff": drift}
    print(write(rec))


def cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def cmd_pr_body(a):
    """The evidence behind a branch, written for the maintainer who reads the pull request: each
    record in full, then every file with the content that was reviewed and a command to confirm it."""
    cfg = config()
    span = span_of(a.base)
    recs = records_at(span[1])
    cov = coverage(recs, cfg)
    files = reviewable(span, cfg)
    keyed = {p: (p, blob(p, span[1], s)) for p, s in files.items()}
    ids = sorted({cov[k] for k in keyed.values() if k in cov})
    missing = uncovered(span, cfg)
    print("## Verification\n")
    upstream = len(files) - len(missing) - sum(k in cov for k in keyed.values())
    print(f"Measured at commit `{span[1]}` against `{span[0]}`. {len(files) - len(missing) - upstream} of "
          f"{len(files)} changed files are in a valid review record in exactly the form this pull request holds"
          + (f", and {upstream} are upstream's own content, taken in by a merge." if upstream else "."))
    where = git("rev-parse", "--show-prefix")  # the kit's subdirectory, or '' at the repository's top
    if where:
        print(f"Paths are relative to `{where}`, and files outside it are not gated here.")
    for r in (r for r in recs if r["id"] in ids):
        h = r["human_review"]
        human = ("No person has signed it off yet." if h["status"] == "pending" else
                 f"Human review: {h['status']} by {h['by']} on {h['date']}. {h.get('notes') or ''}".strip())
        if h.get("files_differ_at_signoff"):
            human += (" It was signed while these files differed from the reviewed content: "
                      + ", ".join(f"`{p}`" for p in h["files_differ_at_signoff"]) + ".")
        print(f"\n### Record `{r['id']}`\n\n{r['tier'].capitalize()} tier. Written by {r['author']}. "
              f"Reviewed by {r['reviewer']}. {human}\n")
        print(f"#### What it changes and what could go wrong\n\n{r['explanation'].strip()}\n")
        print("#### Checks, run on the reviewed content\n\n| Check | Result | Detail |\n|---|---|---|")
        print("\n".join(f"| {cell(c['name'])} | {c['result']} | {cell(c.get('detail', ''))} |" for c in r["checks"]))
        if not any(c["name"].startswith("tests") for c in r["checks"]):
            print("\nNo tests ran for this record.")
        print("\n#### Review findings\n")
        if r["findings"]:
            print("| Label | Finding | Outcome |\n|---|---|---|")
            print("\n".join(f"| {f['label']} | {cell(f['summary'])} | {cell(f['disposition'])} |"
                            for f in r["findings"]))
        else:
            print("The reviewer reported no findings.")
        print(f"\n#### Way back\n\n{r.get('way_back') or 'Not stated.'}")
    if missing:
        print("\n### Not covered\n\nThese files are in no valid record in their current form: "
              + ", ".join(f"`{p}`" for p in missing))
    print("\n<details><summary>Files and the content reviewed</summary>\n")
    print("| File | Blob reviewed | Record |\n|---|---|---|")
    print("\n".join(f"| `{cell(p)}` | `{b}` | {cov.get((p, b), 'none')} |" for p, (_, b) in sorted(keyed.items())))
    live = [p for p, s in sorted(files.items()) if s != "D"]
    if live:
        print("\nTo confirm each blob is the one in this pull request, compare the third column of:\n\n"
              f"    git {f'-C {shlex.quote(where)} ' if where else ''}ls-tree -r {span[1]} -- "
              f"{' '.join(shlex.quote(p) for p in live)}")
    print("\n</details>")


def cmd_trailers(a):
    if AMBIENT:
        # the record is not staged with the commit, so it is found by the content it covers
        cfg = config()
        span = span_of()
        pairs = {(p, blob(p, "", s)) for p, s in reviewable(span, cfg).items()}
        new = [r for r in load_records() if not invalid(r, cfg)
               and pairs & {(f["path"], f["blob"]) for f in r["files"]}]
    else:
        staged = set(git("diff", "--cached", "--name-only", "-z", "--relative").split("\0"))
        new = [r for r in records_at("") if f"{RECORDS}/{r['id']}.md" in staged]
    lines = []
    for r in new:
        lines += [f"Review-Record: {r['id']}", f"Review-Tier: {r['tier']}", f"Written-By: {r['author']}",
                  f"Reviewed-By: {r['reviewer']}", f"Human-Review: {r['human_review']['status']}"]
    if new and AMBIENT:
        lines.append("Review-Ledger: ~/.review-ledger")  # where, without this machine's directory layout
    if os.environ.get("REVIEW_SKIP"):
        lines.append(f"Review-Skipped: {os.environ['REVIEW_SKIP']}")
    if lines:
        with open(a.msgfile, encoding="utf-8") as f:
            msg = f.read()
        lines = [line for line in lines if line not in msg]
        if lines:
            with open(a.msgfile, "w", encoding="utf-8") as f:
                f.write(msg.rstrip("\n") + "\n\n" + "\n".join(lines) + "\n")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # a pipe on Windows otherwise takes the code page
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("tier"); s.add_argument("--base")
    s = sub.add_parser("checks"); s.add_argument("--base", help="review commits since REF instead of the staged change")
    sub.add_parser("base")
    s = sub.add_parser("record")
    s.add_argument("--base", help="record commits since REF instead of the staged change")
    s.add_argument("--author", required=True, help="who or what wrote the change, e.g. claude-opus-5-5 or a name")
    s.add_argument("--reviewer", required=True, help="who or what reviewed it, e.g. 'claude-opus-5-5, fresh context'")
    s.add_argument("--explanation", required=True, help="file: what the change does, why, and what could go wrong")
    s.add_argument("--findings", help="file: JSON list of {label, summary, disposition}")
    s.add_argument("--way-back")
    s = sub.add_parser("check"); s.add_argument("--base")
    sub.add_parser("check-push")
    s = sub.add_parser("secrets"); s.add_argument("paths", nargs="+")
    s = sub.add_parser("semgrep"); s.add_argument("paths", nargs="+")
    s = sub.add_parser("status"); s.add_argument("--all", action="store_true")
    s = sub.add_parser("signoff"); s.add_argument("id"); s.add_argument("--by", required=True)
    s.add_argument("--verdict", choices=["approved", "changes-requested"], default="approved")
    s.add_argument("--notes"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("pr-body"); s.add_argument("--base", required=True)
    s = sub.add_parser("trailers"); s.add_argument("msgfile")
    a = ap.parse_args(argv)
    if a.cmd == "status" and a.all:
        return status_all()
    start = os.getcwd()
    os.chdir(project_root())
    if os.getcwd() != start:
        # files named on the command line were named from where the script started
        for name in ("explanation", "findings", "msgfile"):
            if getattr(a, name, None):
                setattr(a, name, os.path.join(start, getattr(a, name)))
        if getattr(a, "paths", None):
            a.paths = [os.path.relpath(os.path.join(start, p)).replace(os.sep, "/") for p in a.paths]
    # ambient only where nothing of an installed kit is present, so deleting tiers.toml fails closed
    if not os.environ.get("REVIEW_TIERS") and not os.path.exists(DIR):
        enter_ambient(os.getcwd())
    return {"tier": cmd_tier, "checks": cmd_checks, "record": cmd_record, "check": cmd_check,
            "check-push": cmd_check_push, "status": cmd_status, "signoff": cmd_signoff,
            "pr-body": cmd_pr_body, "trailers": cmd_trailers, "base": cmd_base, "secrets": cmd_secrets,
            "semgrep": cmd_semgrep}[a.cmd](a) or 0


if __name__ == "__main__":
    sys.exit(main())
