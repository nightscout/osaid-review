# ruff: noqa: E501
"""Writes the canned artifacts in this directory. Everything in them is invented.

    python webapp/fixtures/artifacts/generate.py

The commits and pull requests the fixtures refer to are the constants just below: change them
here, run the script, and every file follows. tests/test_adapter_fixtures.py fails when the
committed files and this script disagree.

Layout, for `drivers.artifacts.DirectoryArtifactSource`: each directory below a set's directory is
a zipped artifact, each file next to them is an un-zipped one.
"""

import base64
import html
import json
import shutil
import sys
from pathlib import Path

# ---- the one place to change what the fixtures say they tested ----------------------------
APP_REPO = "nightscout/Trio"
APP_PR = 9001
APP_PR_SHA = "9a1c0e5b7d3f4826a0b1c2d3e4f5061728394a5b"
APP_BRANCH_SHA = (
    "c3d4e5f60718293a4b5c6d7e8f9012a3b4c5d6e7"  # the app's branch a submodule PR rides on
)
SUBMODULE_REPO = "jwoglom/TandemKit"
SUBMODULE_PR = 9004
SUBMODULE_PR_SHA = "4d2e8f6a0c1b3957e8d7c6b5a4f3e2d1c0b9a8f7"
SHORT = 10  # the harness records abbreviated commits
RUN_IDS = {
    "works": "100000000001",
    "broken": "100000000002",
    "inconclusive": "100000000003",
    "no-verdict": "100000000004",
    "partial": "100000000005",
}
# --------------------------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
LABELS = {
    "works": "Works as expected",
    "partial": "Partly verified",
    "broken": "Not working as expected",
    "inconclusive": "Inconclusive",
}
COLORS = {
    "works": "#1a7f37",
    "partial": "#9a6700",
    "broken": "#cf222e",
    "inconclusive": "#9a6700",
    None: "#656d76",
}
GAP = "Dynamic Island not checked"

APP_TITLE = "Show override name on the Live Activity"
APP_STEPS = [
    "Launch the app and reach the home screen.",
    "Start an override named Example override.",
    "Open the Live Activity on the lock screen: the name shows under the current reading.",
    "End the override: the name disappears and the other rows keep their layout.",
]
APP_CAPTIONS = [
    "Lock screen with an override running",
    "Lock screen after the override ended",
    "Override list with one active",
]
SUB_TITLE = "Settings screen: show time of last pump contact"
SUB_STEPS = [
    "Launch the app and reach the home screen.",
    "Open the pump settings screen.",
    "Look for the new last-contact row.",
]
SUB_CAPTIONS = ["Pump settings screen", "Pump settings screen, scrolled down"]

CSS = """
:root{--bg:#fff;--fg:#1f2328;--muted:#656d76;--card:#f6f8fa;--line:#d0d7de}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#8d96a0;--card:#161b22;--line:#30363d}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}
main{max-width:960px;margin:0 auto}
h1{font-size:22px;margin:0 0 6px} h2{font-size:18px;margin:20px 0 8px}
.pill{display:inline-block;padding:2px 10px;border-radius:999px;color:#fff;font-size:13px;font-weight:600}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:14px}
figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
figure img{display:block;width:100%;aspect-ratio:9/16;object-fit:contain;background:#000}
figcaption{padding:8px 10px;font-size:13px;color:var(--muted)}
ol{padding-left:22px} li{margin:4px 0}
"""


def short(sha: str) -> str:
    return sha[:SHORT]


def screenshot(title: str, accent: str) -> str:
    """A small invented phone screen as an SVG image, as a data: URI."""
    rows = "".join(
        f'<rect x="20" y="{110 + i * 34}" width="{200 - (i % 3) * 30}" height="14" rx="4" fill="#d0d7de"/>'
        for i in range(8)
    )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="426" viewBox="0 0 240 426">'
        '<rect width="240" height="426" fill="#f6f8fa"/>'
        f'<rect width="240" height="64" fill="{accent}"/>'
        f'<text x="20" y="40" font-family="sans-serif" font-size="16" fill="#fff">{html.escape(title)}</text>'
        f"{rows}</svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def report_html(
    title: str,
    verdict: str | None,
    status: str,
    summary: str,
    steps: list[str],
    captions: list[str],
) -> str:
    accent = COLORS[verdict]
    heading = LABELS.get(verdict or "", "No verdict")
    figures = "".join(
        f'<figure><img alt="{html.escape(caption)}" src="{screenshot(caption, accent)}">'
        f"<figcaption>{html.escape(caption)}</figcaption></figure>"
        for caption in captions
    )
    items = "".join(f"<li>{html.escape(step)}</li>" for step in steps)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body><main>"
        f'<h1>{html.escape(title)}</h1><span class="pill" style="background:{accent}">{html.escape(status)}</span>'
        f"<h2>{html.escape(heading)}</h2><p>{html.escape(summary)}</p>"
        f'<div class="grid">{figures}</div><h2>All steps</h2><ol>{items}</ol></main></body></html>\n'
    )


def comment_md(title: str, verdict: str | None, summary: str, sha: str) -> str:
    heading = LABELS.get(verdict or "", "No verdict")
    return (
        f"### {title}\n\n- **Commit:** `{short(sha)}`\n- **Result:** {heading}\n\n{summary}\n\n"
        "<sub>Invented example. All steps are in the full report.</sub>\n"
    )


def _json(value: object) -> str:
    return json.dumps(value, indent=1) + "\n"


def trio_harness(outcome: str) -> dict[str, str]:
    """One run of the harness's workflow: its zip as a directory, and the two un-zipped files."""
    submodule_run = outcome == "broken"
    title = f"Trio test: {SUB_TITLE if submodule_run else APP_TITLE} (simulator)"
    captions = SUB_CAPTIONS if submodule_run else APP_CAPTIONS
    status = "passed" if outcome in ("works", "partial", "inconclusive") else "failed"
    verdict = outcome if outcome in LABELS else None
    summaries = {
        "works": (
            "The Live Activity shows the name of the active override under the current reading "
            "while it runs, and drops it when the override ends. The other rows kept their layout."
        ),
        "broken": (
            "The pump settings screen has no last-contact row: it looks the same as before the "
            "change, and scrolling to the bottom shows nothing new."
        ),
        "partial": (
            "The override name appeared on the lock screen and went away with the override, but the "
            "Dynamic Island could not be opened on this simulator, so that layout was not checked."
        ),
        "inconclusive": (
            "The override could not be started on this simulator, so neither the lock screen nor "
            "the Dynamic Island was seen with one running."
        ),
    }
    run_summary = (
        "The agent step ended before the review step: the app was installed and launched, but the "
        "lock screen was not reached."
    )
    git: dict = {"app": "trio", "describe": "Example commit message"}
    if submodule_run:
        git |= {
            "pr": f"{SUBMODULE_REPO}#{SUBMODULE_PR}",
            "pr_url": f"https://github.com/{SUBMODULE_REPO}/pull/{SUBMODULE_PR}",
            "branch": "example-dev:last-contact-row",
            "trio_branch": "feat/example",
            "submodule_pr": {
                "kind": "submodule",
                "slug": SUBMODULE_REPO,
                "number": SUBMODULE_PR,
                "submodule": "TandemKit",
                "trio_branch": "feat/example",
            },
            "submodule_overrides": [
                {
                    "name": "TandemKit",
                    "ref": f"pull/{SUBMODULE_PR}/head",
                    "url": f"https://github.com/{SUBMODULE_REPO}.git",
                    "pr": None,
                }
            ],
            "sha": short(APP_BRANCH_SHA),
            "submodules": {"LoopKit": "babddf0453", "TandemKit": short(SUBMODULE_PR_SHA)},
        }
        report_sha = APP_BRANCH_SHA
    else:
        git |= {
            "pr": f"{APP_REPO}#{APP_PR}",
            "pr_url": f"https://github.com/{APP_REPO}/pull/{APP_PR}",
            "branch": "example-dev:override-name-live-activity",
            "base_branch": "dev",
            "sha": short(APP_PR_SHA),
            "submodules": {"LoopKit": "babddf0453", "TandemKit": "3eec92f5ab"},
        }
        report_sha = APP_PR_SHA
    meta = {
        "name": f"pr-{SUBMODULE_PR if submodule_run else APP_PR}-sim",
        "created": "2026-01-15T10:00:00",
        "finished": "2026-01-15T10:41:00",
        "status": status,
        "target": "sim",
        "mode": "simulator",
        "app": "trio",
        "title": title,
        "build": {
            "target": "sim",
            "configuration": "Debug",
            "source_dir": "/work/example/Trio",
            "xcode": "26.2",
            "scheme": "Trio",
            "app": "trio",
            "git": git,
        },
        "summary": summaries.get(outcome, run_summary),
    }
    if outcome == "no-verdict":
        meta["summary"] = run_summary
    steps = SUB_STEPS if submodule_run else APP_STEPS
    report = report_html(title, verdict, status, meta["summary"], steps, captions)
    comment = comment_md(title, verdict, meta["summary"], report_sha)
    zip_name = f"trio-e2e-{RUN_IDS[outcome]}"
    files = {
        f"{zip_name}/run.json": _json(meta),
        f"{zip_name}/agent-summary.md": (
            f"Walked the app on the simulator. {meta['summary']}\n\nNothing else to report.\n"
        ),
        f"{zip_name}/comment.md": comment,
        f"{zip_name}/report.html": report,
        f"{zip_name}/steps.jsonl": "".join(
            json.dumps({"action": "note", "note": step}) + "\n" for step in steps
        ),
    }
    if verdict:
        highlights = [
            {"screenshot": f"screenshots/{i:02d}.png", "caption": caption}
            for i, caption in enumerate(captions, 1)
        ]
        review = {"verdict": verdict, "summary": summaries[outcome], "highlights": highlights}
        if verdict == "partial":
            review["gap"] = GAP
        files[f"{zip_name}/highlights.json"] = _json(review)
        files["report.html"] = report
        files["comment.md"] = comment
    return files


def osaid_review_result(outcome: str) -> dict[str, str]:
    """An artifact written to the generic contract (docs/result-contract.md)."""
    title = f"Example check of {APP_REPO}#{APP_PR}: {APP_TITLE}"
    artifact = "osaid-review-result"
    if outcome == "report-only":
        return {
            f"{artifact}/result.json": _json({"schema": 1, "report": "report.html"}),
            f"{artifact}/report.html": report_html(
                title,
                None,
                "finished",
                "This check produces a report and no verdict.",
                APP_STEPS,
                APP_CAPTIONS,
            ),
        }
    summary = "The Live Activity shows the active override name while it runs."
    return {
        f"{artifact}/result.json": _json(
            {
                "schema": 1,
                "verdict": "works",
                "summary": summary,
                "tested": [{"repo": APP_REPO, "sha": APP_PR_SHA}],
                "report": "report.html",
                "comment": "comment.md",
            }
        ),
        f"{artifact}/report.html": report_html(
            title, "works", "finished", summary, APP_STEPS, APP_CAPTIONS
        ),
        f"{artifact}/comment.md": comment_md(title, "works", summary, APP_PR_SHA),
    }


SETS = {
    "trio_harness": (trio_harness, ("works", "partial", "broken", "inconclusive", "no-verdict")),
    "osaid_review_result": (osaid_review_result, ("works", "report-only")),
}


def generate(destination: Path) -> None:
    for adapter, (build, outcomes) in SETS.items():
        shutil.rmtree(destination / adapter, ignore_errors=True)
        for outcome in outcomes:
            for relative, text in build(outcome).items():
                path = destination / adapter / outcome / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    generate(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE)
    print("written to", HERE)
