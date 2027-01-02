"""Signs off, in one run, the pending ambient review records that `review.py status --all` lists.

A sign-off says the person named read the code, so the script lists what it is about to sign and
asks for the count to be typed back at a terminal before it enters anything; the kit's guard
refuses to let an assistant run it without --dry-run. Each sign-off goes through `review.py
signoff` in the record's own repository, so a record whose files changed since review is refused
and reported, and the rest carry on. A record that `review.py status` marks invalid (a file's tier
has risen since it was recorded) is not caught here: it is signed, and still does not count as
review. Records whose repository no longer exists (deleted worktrees) are listed and skipped.

Records committed inside a repository with the kit installed (`.review/records/`) are not in
`status --all`; sign those in their repository and commit the changed record.

Usage:
    python3 tools/signoff_all.py --by "Tim Street" [--tier high] [--repo SUBSTRING]
        [--notes TEXT] [--dry-run]
"""
import argparse
import os
import re
import subprocess
import sys

REVIEW = os.path.expanduser("~/.review-kit/kit/review.py")  # the live copy the hooks run
LINE = re.compile(r"^pending\s+(high|medium|low)\s+(\S+)\s+(.+?)\s+(\d+) file\(s\)")


def pending(text):
    """(tier, id, repository, file count) for each pending line of `status --all` output."""
    return [m.groups() for m in map(LINE.match, text.splitlines()) if m]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--by", required=True, help="the person who read the code")
    ap.add_argument("--tier", choices=["high", "medium", "low"], action="append",
                    help="only these tiers (repeatable); default all")
    ap.add_argument("--repo", help="only repositories whose path contains this text")
    ap.add_argument("--notes")
    ap.add_argument("--dry-run", action="store_true", help="list what would be signed and stop")
    a = ap.parse_args(argv)

    out = subprocess.run([sys.executable, REVIEW, "status", "--all"], capture_output=True, text=True)
    if out.returncode != 0:  # otherwise an empty stdout would read as "nothing to sign"
        sys.exit(f"review.py status --all failed: {out.stderr.strip()}")
    rows = [r for r in pending(out.stdout)
            if (not a.tier or r[0] in a.tier) and (not a.repo or a.repo in r[2])]
    gone = [r for r in rows if not os.path.isdir(r[2])]
    rows = [r for r in rows if os.path.isdir(r[2])]
    for tier, rid, repo, n in rows:
        print(f"{tier:6} {rid}  {repo.replace(os.path.expanduser('~'), '~')}  ({n} files)")
    for _, rid, repo, _ in gone:
        print(f"skip   {rid}  {repo}  (repository no longer exists)")
    if not rows or a.dry_run:
        print(f"{len(rows)} record(s) would be signed off by {a.by}" if rows else "nothing to sign")
        return 0
    if not sys.stdin.isatty():
        sys.exit("refused: the confirmation must be typed at a terminal by the person signing")
    answer = input(f"Sign off {len(rows)} record(s) as read by {a.by}? Type {len(rows)} to confirm: ")
    if answer.strip() != str(len(rows)):
        print("not confirmed; nothing signed")
        return 1

    refused = []
    for _, rid, repo, _ in rows:
        cmd = [sys.executable, REVIEW, "signoff", rid, "--by", a.by, *(["--notes", a.notes] if a.notes else [])]
        p = subprocess.run(cmd, cwd=repo, capture_output=True, text=True)
        if p.returncode == 0:
            print(f"signed  {rid}")
        else:
            refused.append(rid)
            print(f"REFUSED {rid}: {((p.stderr or p.stdout).strip().splitlines() or [''])[-1]}")
    print(f"{len(rows) - len(refused)} signed, {len(refused)} refused, {len(gone)} skipped")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
