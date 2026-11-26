"""MOCK-UP: writes the v2 Files changed and single-commit templates from an invented history.

The history is three commits on an invented pull request (TandemKit #9004 in the fixtures), with
the diff of every commit and of every range of commits, review threads and CI errors on their
lines, and Swift highlighted with Pygments (a development dependency). Run from the repository
root after changing anything here:

    .venv/bin/python scripts/mockup_files.py

It overwrites templates/pulls/pull_v2_files_mockup.html and pull_v2_commit_mockup.html.
"""

# ruff: noqa: E501, RUF001  (HTML reads better on one line; the minus and arrow glyphs are deliberate)
import html
import re
import sys
from pathlib import Path

from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import SwiftLexer

LEXER, FORMATTER = SwiftLexer(), HtmlFormatter(nowrap=True)


def hl(text):
    return highlight(text, LEXER, FORMATTER).rstrip("\n") if text.strip() else ""


INLINE = {
    "annot": '<tr class="inline"><td colspan="3"><div class="inline-box inline-annot"><span class="ci ci-failure">SwiftLint</span> Line should be 120 characters or less; currently 131 (line_length)</div></td></tr>',
    "annot2": '<tr class="inline"><td colspan="3"><div class="inline-box inline-annot"><span class="ci ci-failure">SwiftLint</span> Lines should not have trailing whitespace (trailing_whitespace)</div></td></tr>',
    "thread": """<tr class="inline" id="thread-1"><td colspan="3"><div class="inline-box">
<div class="inline-c"><p class="inline-who"><strong>another-example</strong> <span class="muted">4 days ago</span></p><p>Should this sit above Status? Last contact is what people look for first.</p></div>
<div class="inline-c"><p class="inline-who"><strong>example-dev</strong> <span class="muted">3 days ago</span></p><p>Keeping it next to Status so the two read together.</p></div>
<p class="inline-foot"><a href="#">Reply on GitHub ↗</a></p></div></td></tr>""",
    "resolved": """<tr class="inline"><td colspan="3"><details class="inline-box inline-resolved">
<summary><span class="tag">Resolved</span> <strong>another-example</strong> Does the timer keep running after the screen closes?</summary>
<div class="inline-c"><p class="inline-who"><strong>another-example</strong> <span class="muted">4 days ago</span></p><p>Does the timer keep running after the screen closes?</p></div>
<div class="inline-c"><p class="inline-who"><strong>example-dev</strong> <span class="muted">3 days ago</span></p><p>No: <code>autoconnect()</code> stops it when the view goes away. Checked in Instruments.</p></div>
<p class="inline-foot"><a href="#">Open on GitHub ↗</a></p></details></td></tr>""",
}

ROW_FINAL = """import SwiftUI
import TandemCore

/// A row on the pump settings screen: when the app last heard from the pump.
struct LastContactRow: View {
    let lastContact: Date?
    @State private var now = Date()

    private let timer = Timer.publish(every: 60, on: .main, in: .common).autoconnect()

    var body: some View {
        HStack {
            Text("Last contact")
            Spacer()
            Text(label)
                .foregroundColor(.secondary)
        }
        .onReceive(timer) { now = $0 }
    }

    private var label: String {
        guard let lastContact else { return NSLocalizedString("Waiting for pump", comment: "Last contact row, before the first status") }
        return RelativeDateTimeFormatter().localizedString(for: lastContact, relativeTo: now)
    }
}"""

ROW_FIRST = """import SwiftUI
import TandemCore

/// A row on the pump settings screen: when the app last heard from the pump.
struct LastContactRow: View {
    let lastContact: Date?

    var body: some View {
        HStack {
            Text("Last contact")
            Spacer()
            Text(label)
                .foregroundColor(.secondary)
        }
    }

    private var label: String {
        guard let lastContact else { return "Never" }
        return lastContact.formatted(date: .omitted, time: .shortened)
    }
}"""

TESTS = """import XCTest
@testable import TandemKit

final class LastContactRowTests: XCTestCase {
    func testBeforeTheFirstStatusSaysWaiting() {
        let row = LastContactRow(lastContact: nil)
        XCTAssertEqual(row.labelForTesting, "Waiting for pump")
    }

    func testAfterAStatusSaysHowLongAgo() {
        let row = LastContactRow(lastContact: Date(timeIntervalSinceNow: -300))
        XCTAssertEqual(row.labelForTesting, "5 minutes ago")
    }
}"""

STATUS_FILE = {
    "id": "f-status",
    "path": "TandemKit/PumpManager/TandemPumpManager+Status.swift",
    "status": "M",
    "hunks": [
        (
            "@@ -58,9 +58,15 @@ extension TandemPumpManager {",
            58,
            58,
            [
                " func didReceive(status: PumpStatusResponse) {",
                "     state.reservoir = status.insulinRemaining",
                "     state.batteryPercent = status.battery",
                "+    state.lastContact = Date()",
                "     notifyDelegateOfStateChange()",
                " }",
                "+",
                "+/// When the pump last answered a status request, or nil before the first answer.",
                "+var lastContact: Date? {",
                "+    state.lastContact",
                "+}",
                "+",
                "",
                " func pumpDidDisconnect() {",
            ],
        )
    ],
}

SETTINGS_HUNK = (
    "@@ -112,8 +112,13 @@ struct PumpSettingsView: View {",
    112,
    112,
    [
        "         Section {",
        "             StatusRow(status: viewModel.status)",
        "-            ReservoirRow(units: viewModel.reservoir)",
        "+            LastContactRow(lastContact: viewModel.lastContact)",
        "+            ReservoirRow(units: viewModel.reservoir)",
        "+",
        "+            if viewModel.showsBattery {",
        "+                BatteryRow(percent: viewModel.battery) ",
        "+            }",
        "         }",
        '         Section(header: Text("Delivery")) {',
        "             BasalRatesRow(schedule: viewModel.basalSchedule)",
    ],
)


def new_file(path, fid, text, after=None, **extra):
    lines = text.split("\n")
    return {
        "id": fid,
        "path": path,
        "status": "A",
        "after_new": after or {},
        "hunks": [(f"@@ -0,0 +1,{len(lines)} @@", 0, 1, ["+" + line for line in lines])],
        **extra,
    }


BODIES = {
    "a17c3d0": "The pump manager records when each status response arrives, and the settings screen shows it under Status.\n\nThe time is a clock time for now.",
    "e02d6b1": "Shows \u201c5 minutes ago\u201d instead of a clock time, and updates every minute while the screen is open.",
    "4d2e8f6": "Before the first status the row said \u201cNever\u201d, which read as if the pump had never been paired.\n\nAdds tests for both labels.",
}
SIDE = {
    "4d2e8f6": '<a class="commit-ci" href="{{ pr.path }}?v=2&amp;tab=checks"><span class="ci ci-failure">1</span> <span class="ci ci-running">1</span> <span class="ci ci-success">4</span></a>\n{% with run=runs.0 %}{% if run %}<a href="{{ run.path }}">{% include "partials/run_result.html" with run=run %}</a>{% endif %}{% endwith %}',
    "e02d6b1": '<a class="commit-ci" href="{{ pr.path }}?v=2&amp;tab=checks&amp;sha=e02d6b1"><span class="ci ci-failure">2</span> <span class="ci ci-success">3</span></a>\n{% with run=runs.2 %}{% if run %}<a href="{{ run.path }}">{% include "partials/run_result.html" with run=run %}</a>{% endif %}{% endwith %}',
    "a17c3d0": "",
}

COMMITS = [
    ("a17c3d0", "Add the last-contact row", "5 days ago"),
    ("e02d6b1", "Format the time as relative", "5 days ago"),
    ("4d2e8f6", "Say “Waiting for pump” before the first status", "3 days ago"),
]

ROW_E02 = ROW_FINAL.replace(
    'guard let lastContact else { return NSLocalizedString("Waiting for pump", comment: "Last contact row, before the first status") }',
    'guard let lastContact else { return "Never" }',
)

VARIANTS = {
    "all": [
        STATUS_FILE,
        new_file(
            "TandemKit/Settings/LastContactRow.swift",
            "f-lastcontactrow",
            ROW_FINAL,
            {9: "resolved", 22: "annot"},
            errors=1,
            comments=2,
        ),
        {
            "id": "f-pumpsettingsview",
            "path": "TandemKit/Settings/PumpSettingsView.swift",
            "status": "M",
            "errors": 1,
            "comments": 2,
            "after_new": {114: "thread", 118: "annot2"},
            "hunks": [SETTINGS_HUNK],
        },
        new_file("TandemKitTests/LastContactRowTests.swift", "f-tests", TESTS),
    ],
    "a17c3d0": [
        STATUS_FILE,
        new_file("TandemKit/Settings/LastContactRow.swift", "f-lastcontactrow", ROW_FIRST),
        {
            "id": "f-pumpsettingsview",
            "path": "TandemKit/Settings/PumpSettingsView.swift",
            "status": "M",
            "comments": 2,
            "after_new": {114: "thread"},
            "hunks": [SETTINGS_HUNK],
        },
    ],
    "e02d6b1": [
        {
            "id": "f-lastcontactrow",
            "path": "TandemKit/Settings/LastContactRow.swift",
            "status": "M",
            "comments": 2,
            "after_new": {9: "resolved"},
            "hunks": [
                (
                    "@@ -4,18 +4,24 @@",
                    4,
                    4,
                    [
                        " /// A row on the pump settings screen: when the app last heard from the pump.",
                        " struct LastContactRow: View {",
                        "     let lastContact: Date?",
                        "+    @State private var now = Date()",
                        "",
                        "+    private let timer = Timer.publish(every: 60, on: .main, in: .common).autoconnect()",
                        "+",
                        "     var body: some View {",
                        "         HStack {",
                        '             Text("Last contact")',
                        "             Spacer()",
                        "             Text(label)",
                        "                 .foregroundColor(.secondary)",
                        "         }",
                        "+        .onReceive(timer) { now = $0 }",
                        "     }",
                        "",
                        "     private var label: String {",
                        '         guard let lastContact else { return "Never" }',
                        "-        return lastContact.formatted(date: .omitted, time: .shortened)",
                        "+        return RelativeDateTimeFormatter().localizedString(for: lastContact, relativeTo: now)",
                        "     }",
                        " }",
                    ],
                )
            ],
        },
    ],
    "a17c3d0..e02d6b1": [
        STATUS_FILE,
        new_file(
            "TandemKit/Settings/LastContactRow.swift",
            "f-lastcontactrow",
            ROW_E02,
            {9: "resolved"},
            comments=2,
        ),
        {
            "id": "f-pumpsettingsview",
            "path": "TandemKit/Settings/PumpSettingsView.swift",
            "status": "M",
            "comments": 2,
            "after_new": {114: "thread"},
            "hunks": [SETTINGS_HUNK],
        },
    ],
    "e02d6b1..4d2e8f6": [
        {
            "id": "f-lastcontactrow",
            "path": "TandemKit/Settings/LastContactRow.swift",
            "status": "M",
            "errors": 1,
            "comments": 2,
            "after_new": {9: "resolved", 22: "annot"},
            "hunks": [
                (
                    "@@ -4,18 +4,24 @@",
                    4,
                    4,
                    [
                        " /// A row on the pump settings screen: when the app last heard from the pump.",
                        " struct LastContactRow: View {",
                        "     let lastContact: Date?",
                        "+    @State private var now = Date()",
                        "",
                        "+    private let timer = Timer.publish(every: 60, on: .main, in: .common).autoconnect()",
                        "+",
                        "     var body: some View {",
                        "         HStack {",
                        '             Text("Last contact")',
                        "             Spacer()",
                        "             Text(label)",
                        "                 .foregroundColor(.secondary)",
                        "         }",
                        "+        .onReceive(timer) { now = $0 }",
                        "     }",
                        "",
                        "     private var label: String {",
                        '-        guard let lastContact else { return "Never" }',
                        "-        return lastContact.formatted(date: .omitted, time: .shortened)",
                        '+        guard let lastContact else { return NSLocalizedString("Waiting for pump", comment: "Last contact row, before the first status") }',
                        "+        return RelativeDateTimeFormatter().localizedString(for: lastContact, relativeTo: now)",
                        "     }",
                        " }",
                    ],
                )
            ],
        },
        new_file("TandemKitTests/LastContactRowTests.swift", "f-tests", TESTS),
    ],
    "4d2e8f6": [
        {
            "id": "f-lastcontactrow",
            "path": "TandemKit/Settings/LastContactRow.swift",
            "status": "M",
            "errors": 1,
            "after_new": {22: "annot"},
            "hunks": [
                (
                    "@@ -19,7 +19,7 @@ struct LastContactRow: View {",
                    19,
                    19,
                    [
                        "     }",
                        "",
                        "     private var label: String {",
                        '-        guard let lastContact else { return "Never" }',
                        '+        guard let lastContact else { return NSLocalizedString("Waiting for pump", comment: "Last contact row, before the first status") }',
                        "         return RelativeDateTimeFormatter().localizedString(for: lastContact, relativeTo: now)",
                        "     }",
                        " }",
                    ],
                )
            ],
        },
        new_file("TandemKitTests/LastContactRowTests.swift", "f-tests", TESTS),
    ],
}

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|[^/]*Tests)/|(^|/)test_[^/]*\\.py$|_test\\.(py|go)$|Tests?\\.swift$|\\.(spec|test)\\.[jt]sx?$"
)


def is_test(path):
    return bool(TEST_PATH.search(path))


STATUS = {"A": "Added", "M": "Modified", "D": "Deleted"}
ICON = {
    "A": ("i-file-added", "ft-added"),
    "M": ("i-file-modified", "ft-modified"),
    "D": ("i-file-removed", "ft-removed"),
}

SPRITE = """  <svg class="sprite" aria-hidden="true" focusable="false">
    <symbol id="i-chev" viewBox="0 0 16 16"><path d="M4.5 6.25 8 9.75l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></symbol>
    <symbol id="i-folder" viewBox="0 0 16 16"><path d="M1.5 3.75c0-.55.45-1 1-1h3.6l1.5 1.6h5.9c.55 0 1 .45 1 1v6.9c0 .55-.45 1-1 1h-11c-.55 0-1-.45-1-1z" fill="currentColor"/></symbol>
    <symbol id="i-file-added" viewBox="0 0 16 16"><g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="M3.75 1.75h5.5l3 3v9.5h-8.5z"/><path d="M8 7v5M5.5 9.5h5" stroke-linecap="round"/></g></symbol>
    <symbol id="i-file-modified" viewBox="0 0 16 16"><g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="M3.75 1.75h5.5l3 3v9.5h-8.5z"/><path d="M8 6.25v3.5M6.25 8h3.5M6.25 11.75h3.5" stroke-linecap="round"/></g></symbol>
    <symbol id="i-file-removed" viewBox="0 0 16 16"><g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="M3.75 1.75h5.5l3 3v9.5h-8.5z"/><path d="M5.5 9.5h5" stroke-linecap="round"/></g></symbol>
    <symbol id="i-comment" viewBox="0 0 16 16"><path d="M2.25 2.75h11.5v8h-6.5l-3 2.5v-2.5h-2z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></symbol>
    <symbol id="i-sliders" viewBox="0 0 16 16"><path d="M2.5 4.5h11M4.5 8h7M6.5 11.5h3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></symbol>
    <symbol id="i-commit" viewBox="0 0 16 16"><g fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="2.75"/><path d="M1 8h4.25M10.75 8H15" stroke-linecap="round"/></g></symbol>
    <symbol id="i-check" viewBox="0 0 16 16"><path d="m3.5 8.5 3 3 6-7" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  </svg>"""


def icon(symbol, cls, label=""):
    title = f"<title>{label}</title>" if label else ""
    hidden = "" if label else ' aria-hidden="true"'
    return f'<svg class="ico {cls}"{hidden}>{title}<use href="#{symbol}"/></svg>'


def rows(f):
    out, adds, dels = [], 0, 0
    after = f.get("after_new", {})
    for header, old, new, lines in f["hunks"]:
        out.append(
            f'<tr class="hunk"><td class="num"></td><td class="num"></td><td class="code">{html.escape(header)}</td></tr>'
        )
        for line in lines:
            sign, text = (line[:1], line[1:]) if line else (" ", "")
            code = hl(text)
            if sign == "+":
                adds += 1
                out.append(
                    f'<tr class="add" id="{f["id"]}-L{new}"><td class="num"></td><td class="num">{new}</td><td class="code">{code}</td></tr>'
                )
                if new in after:
                    out.append(INLINE[after[new]])
                new += 1
            elif sign == "-":
                dels += 1
                out.append(
                    f'<tr class="del"><td class="num">{old}</td><td class="num"></td><td class="code">{code}</td></tr>'
                )
                old += 1
            else:
                out.append(
                    f'<tr><td class="num">{old}</td><td class="num">{new}</td><td class="code">{code}</td></tr>'
                )
                if new in after:
                    out.append(INLINE[after[new]])
                old += 1
                new += 1
    return "\n".join(out), adds, dels


def tree_html(files):
    root = {}
    for f in files:
        parts = f["path"].split("/")
        node = root
        for part in parts[:-1]:
            node = node.setdefault(part + "/", {})
        node[parts[-1]] = f

    def walk(node, depth):
        out = []
        for d in sorted(k for k in node if k.endswith("/")):
            out.append(
                f'<li class="ft-dir"><details open><summary class="ft-row d{depth}">{icon("i-chev", "ft-chev")}{icon("i-folder", "ft-folder")}<span class="ft-name">{html.escape(d[:-1])}</span></summary>'
            )
            out.append("<ul>" + "".join(walk(node[d], depth + 1)) + "</ul></details></li>")
        for name in sorted(k for k in node if not k.endswith("/")):
            f = node[name]
            sym, cls = ICON[f["status"]]
            badges = ""
            if f.get("comments"):
                badges += f'<span class="ft-badge">{icon("i-comment", "ft-cmt")}{f["comments"]}<span class="sr-only"> comments</span></span>'
            if f.get("errors"):
                badges += f'<span class="ft-badge ci ci-failure">{f["errors"]}<span class="sr-only"> CI errors</span></span>'
            out.append(
                f'<li class="ft-file" data-path="{html.escape(f["path"])}" data-errors="{f.get("errors", 0)}" data-comments="{f.get("comments", 0)}" data-nontest="{0 if is_test(f["path"]) else 1}">'
                f'<a class="ft-row d{depth}" href="#{f["id"]}" data-spy-link title="{html.escape(f["path"])}"><span class="ft-pad"></span>'
                f'{icon(sym, "ft-st " + cls, STATUS[f["status"]])}<span class="ft-name">{html.escape(name)}</span><span class="ft-badges">{badges}</span></a></li>'
            )
        return out

    return "<ul>" + "".join(walk(root, 0)) + "</ul>"


def variant(files):
    sections, total_a, total_d = [], 0, 0
    for f in files:
        body, a, d = rows(f)
        total_a, total_d = total_a + a, total_d + d
        sym, cls = ICON[f["status"]]
        counts = f'<span class="add">+{a}</span>' + (f' <span class="del">−{d}</span>' if d else "")
        sections.append(f'''      <details class="file" id="{f["id"]}" open>
        <summary class="file-head">{icon(sym, "ft-st " + cls, STATUS[f["status"]])}<span class="mono file-path">{html.escape(f["path"])}</span><span class="file-counts">{counts}</span><a class="file-link" href="#">View file ↗</a></summary>
        <div class="diff-wrap"><table class="diff">
{body}
        </table></div>
      </details>''')
    return tree_html(files), "\n".join(sections), len(files), total_a, total_d


def chain(parts):
    """{% if %}/{% elif %}/{% else %} over the commit choice; `parts` maps a key to template text."""
    out = []
    keys = [k for k in parts if k != "all"]
    for i, key in enumerate(keys):
        out.append(("{% if" if i == 0 else "{% elif") + f' commit == "{key}" %}}\n{parts[key]}\n')
    out.append("{% else %}\n" + parts["all"] + "\n{% endif %}")
    return "".join(out)


SHAS = [c[0] for c in COMMITS]


def covers(key):
    if key == "all":
        return set(SHAS)
    lo, _, hi = key.partition("..")
    hi = hi or lo
    return set(SHAS[SHAS.index(lo) : SHAS.index(hi) + 1])


TOOLS = (
    """      <div class="files-tools">
        <label class="sr-only" for="file-filter">Filter files</label>
        <input type="search" id="file-filter" class="files-filter" placeholder="Filter files…" autocomplete="off">
        <details class="files-opts">
          <summary class="files-opts-btn" title="Filter options">"""
    + icon("i-sliders", "", "Filter options")
    + """</summary>
          <div class="files-menu">
            <label class="check"><input type="checkbox" data-only="errors"> Only files with CI errors</label>
            <label class="check"><input type="checkbox" data-only="comments"> Only files with comments</label>
            <label class="check"><input type="checkbox" data-only="nontest"> Only non-test files</label>
          </div>
        </details>
      </div>"""
)


def side(tree, picker=""):
    return f"""    <div class="files-side" data-file-filter>
{picker}{TOOLS}
      <nav class="ftree" aria-label="Changed files">
{tree}
        <p class="ft-none muted" hidden>No files match.</p>
      </nav>
    </div>"""


def head(template_title, page_class=True):
    return (
        '{% extends "base.html" %}\n{% load run_tags %}\n'
        f"{{% block title %}}{template_title}: {{{{ pr.title }}}}{{% endblock %}}\n"
        + ("{% block page_class %} page-wide{% endblock %}\n" if page_class else "")
        + "{% block content %}\n{% runs_of pr as runs %}\n"
    )


def main(target):
    built = {key: variant(files) for key, files in VARIANTS.items()}
    trees = chain({k: "        " + v[0] for k, v in built.items()})
    mains = {}
    for key, (_, sections, n, a, d) in built.items():
        if key == "all":
            mains[key] = sections
            continue
        if ".." in key:
            lo, hi = key.split("..")
            what = f'{len(covers(key))} commits, <span class="mono">{lo}</span> to <span class="mono">{hi}</span>'
        else:
            what = f'<span class="mono">{key}</span> only'
        mains[key] = (
            f'      <p class="files-note">Changes in {what}: {n} file{"s" if n != 1 else ""}, '
            f'<span class="file-counts"><span class="add">+{a}</span> <span class="del">−{d}</span></span>. '
            f'<a href="?v=2&amp;tab=files">Show all commits</a></p>\n' + sections
        )
    labels = {
        "all": "All commits",
        **{s: f'<span class="mono">{s}</span> {html.escape(m)}' for s, m, _ in COMMITS},
    }
    for key in VARIANTS:
        if ".." in key:
            lo, hi = key.split("..")
            labels[key] = f'{len(covers(key))} commits <span class="mono">{lo}…{hi}</span>'

    def member(sha):
        return " or ".join(f'commit == "{k}"' for k in VARIANTS if sha in covers(k))

    options = [
        f"""          <a class="commit-opt commit-all{{% if commit == "all" %}} here{{% endif %}}" href="?v=2&amp;tab=files"{{% if commit == "all" %}} aria-current="true"{{% endif %}}><span class="commit-opt-body"><span class="commit-opt-title">All commits</span><span class="commit-opt-meta">{len(COMMITS)} commits</span></span></a>
          <p class="commit-hint">Shift-click to select a range</p>"""
    ]
    for sha, msg, when in COMMITS:
        options.append(
            f"""          <a class="commit-opt{{% if {member(sha)} %}} here{{% endif %}}" href="?v=2&amp;tab=files&amp;commits={sha}" data-sha="{sha}"><span class="commit-box" aria-hidden="true">{icon("i-check", "")}</span><span class="commit-opt-body"><span class="commit-opt-title">{html.escape(msg)}</span><span class="commit-opt-meta"><span class="mono">{sha}</span> example-dev, {when}</span></span></a>"""
        )
    picker = f"""      <details class="commit-pick">
        <summary class="commit-pick-btn">{icon("i-commit", "commit-pick-ico")}<span class="commit-pick-label">{chain(labels)}</span>{icon("i-chev", "commit-pick-chev")}</summary>
        <div class="commit-menu" data-commit-pick data-current="{{{{ commit }}}}">
{chr(10).join(options)}
        </div>
      </details>
"""
    template = (
        head("Files changed")
        + '{% include "pulls/_v2_head.html" with tab="files" run_count=runs|length %}\n'
        + "{# MOCK-UP: generated from an invented history of three commits #}\n"
        + SPRITE
        + "\n"
        + '{% with commit=request.GET.commits|default:"all" %}\n'
        + '  <div class="files-layout" data-spy>\n'
        + side(trees, picker)
        + "\n"
        + '    <div class="files-main stack">\n'
        + chain(mains)
        + "\n    </div>\n  </div>\n"
        + "{% endwith %}\n{% endblock %}\n"
    )
    Path(target).write_text(template)
    if len(sys.argv) > 2:
        commit_page(sys.argv[2], built)
    for key, v in built.items():
        print(key, f"{v[2]} files +{v[3]} -{v[4]}")


def commit_page(target, built):
    blocks = []
    for i, (sha, msg, when) in enumerate(COMMITS):
        tree, sections, n, a, d = built[sha]
        older = COMMITS[i - 1][0] if i > 0 else None
        newer = COMMITS[i + 1][0] if i + 1 < len(COMMITS) else None

        def nav(to, glyph, word):
            if to is None:
                return f'<span class="pager-btn" aria-disabled="true"><span aria-hidden="true">{glyph}</span><span class="sr-only">No {word.lower()} commit</span></span>'
            return f'<a class="pager-btn" href="?v=2&amp;tab=commits&amp;sha={to}" title="{word} commit: {to}"><span aria-hidden="true">{glyph}</span><span class="sr-only">{word} commit</span></a>'

        head_tag = ' <span class="tag">head</span>' if i == len(COMMITS) - 1 else ""
        body = "\n    ".join(f"<p>{html.escape(par)}</p>" for par in BODIES[sha].split("\n\n"))
        block = f"""  <div class="commit-list commit-card">
    <div class="commit">
      <div class="commit-main">
        <p class="commit-msg"><span class="commit-msg-text">{html.escape(msg)}</span>{head_tag}</p>
        <p class="commit-meta"><strong>example-dev</strong> committed {when}</p>
      </div>
      <div class="commit-side">
        {SIDE[sha]}
        <a class="commit-sha mono" href="#">{sha} ↗</a>
        <span class="pager-pair">{nav(older, "‹", "Previous")}{nav(newer, "›", "Next")}</span>
      </div>
    </div>
  </div>
  <section class="commit-message" aria-label="Commit message">
    <h2 class="m-h2">{html.escape(msg)}</h2>
    {body}
  </section>
  <div class="files-layout" data-spy>
{side("        " + tree)}
    <div class="files-main stack">
      <p class="files-note">{n} file{"s" if n != 1 else ""} changed, <span class="file-counts"><span class="add">+{a}</span> <span class="del">−{d}</span></span></p>
{sections}
    </div>
  </div>"""
        blocks.append(("{% if" if i == 0 else "{% elif") + f' sha == "{sha}" %}}\n{block}\n')
    blocks.append(
        '{% else %}\n  <p class="banner">That commit is not part of this pull request.</p>\n{% endif %}'
    )
    template = (
        head("Commit")
        + '{% include "pulls/_v2_head.html" with tab="commits" run_count=runs|length %}\n'
        + "{# MOCK-UP: one commit of an invented history #}\n"
        + SPRITE
        + "\n{% with sha=request.GET.sha %}\n"
        + "".join(blocks)
        + "\n{% endwith %}\n{% endblock %}\n"
    )
    Path(target).write_text(template)


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent / "templates" / "pulls"
    sys.argv[1:] = sys.argv[1:] or [
        str(root / "pull_v2_files_mockup.html"),
        str(root / "pull_v2_commit_mockup.html"),
    ]
    main(sys.argv[1])
