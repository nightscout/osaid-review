"""The documented contract for new strategies (docs/result-contract.md): an artifact named
`osaid-review-result` holding a `result.json`. Everything in it is untrusted and validated
strictly: a part that is not what the contract says is left out, with a problem noted, never
trusted or repaired."""

from drivers.artifacts import MAX_JSON_BYTES, MAX_REPORT_BYTES, MAX_TEXT_BYTES
from drivers.base import ArtifactSource

from .base import (
    FULL_SHA,
    MAX_SUMMARY_CHARS,
    MAX_TESTED,
    MEMBER_NAME,
    PROVIDES,
    REPO,
    VERDICTS,
    Problem,
    Result,
    Run,
    clean_gap,
    clean_text,
    decode_text,
    fetch,
    parse_json_object,
    register_adapter,
)

ARTIFACT = "osaid-review-result"
RESULT_FILE = "result.json"
SCHEMA = 1


def _tested(value: object, problems: list[Problem]) -> list[dict[str, str]]:
    if not isinstance(value, list):
        problems.append(Problem("invalid", '"tested" is not a list; ignored.'))
        return []
    entries: list[dict[str, str]] = []
    for position, entry in enumerate(value, 1):
        repo = entry.get("repo") if isinstance(entry, dict) else None
        sha = entry.get("sha") if isinstance(entry, dict) else None
        if not (
            isinstance(repo, str)
            and isinstance(sha, str)
            and REPO.fullmatch(repo)
            and FULL_SHA.fullmatch(sha)
        ):
            problems.append(
                Problem(
                    "invalid", f'"tested" entry {position} is not a repo and a full sha; left out.'
                )
            )
            continue
        item = {"repo": repo, "sha": sha.lower()}
        if item not in entries:
            entries.append(item)
    if len(entries) > MAX_TESTED:
        problems.append(
            Problem(
                "invalid", f'"tested" has more than {MAX_TESTED} entries; the rest are left out.'
            )
        )
        entries = entries[:MAX_TESTED]
    return entries


def _member_name(doc: dict, key: str, problems: list[Problem]) -> str | None:
    name = doc.get(key)
    if name is None:
        return None
    if (
        not isinstance(name, str)
        or not MEMBER_NAME.fullmatch(name)
        or ".." in name
        or name == RESULT_FILE
    ):
        problems.append(
            Problem("invalid", f'"{key}" is not the plain name of a file in the artifact; ignored.')
        )
        return None
    return name


def _member(
    source: ArtifactSource, name: str, cap: int, label: str, problems: list[Problem]
) -> bytes | None:
    before = len(problems)
    data = fetch(source, ARTIFACT, name, cap, problems, label)
    if data is None and len(problems) == before:
        problems.append(Problem("missing", f"{label} ({name}) is not in the artifact."))
    return data


class OsaidReviewResultAdapter:
    key = "osaid_review_result"
    provides = frozenset(PROVIDES)

    def collect(self, source: ArtifactSource, run: Run) -> Result:
        problems: list[Problem] = []
        raw = fetch(source, ARTIFACT, RESULT_FILE, MAX_JSON_BYTES, problems, RESULT_FILE)
        if raw is None:
            if not problems:
                problems.append(
                    Problem("missing", f"The run left no {RESULT_FILE} in a {ARTIFACT} artifact.")
                )
            return Result(problems=tuple(problems))
        doc = parse_json_object(raw)
        if doc is None:
            problems.append(Problem("invalid", f"{RESULT_FILE} is not a JSON object."))
            return Result(problems=tuple(problems))
        schema = doc.get("schema")
        if type(schema) is not int or schema != SCHEMA:
            problems.append(
                Problem(
                    "invalid",
                    f'{RESULT_FILE} has "schema" {schema!r}; only {SCHEMA} is understood.',
                )
            )
            return Result(problems=tuple(problems))

        verdict = doc.get("verdict")
        if verdict is not None and (not isinstance(verdict, str) or verdict not in VERDICTS):
            problems.append(
                Problem("invalid", f'"verdict" must be one of {", ".join(VERDICTS)}; ignored.')
            )
            verdict = None

        summary = doc.get("summary")
        if summary is not None and not isinstance(summary, str):
            problems.append(Problem("invalid", '"summary" is not text; ignored.'))
            summary = None

        tested = _tested(doc["tested"], problems) if doc.get("tested") is not None else []

        report = None
        report_name = _member_name(doc, "report", problems)
        if report_name:
            report = _member(source, report_name, MAX_REPORT_BYTES, "The report", problems)

        comment = None
        comment_name = _member_name(doc, "comment", problems)
        if comment_name:
            data = _member(source, comment_name, MAX_TEXT_BYTES, "The comment", problems)
            comment = decode_text(data, MAX_TEXT_BYTES) if data else None

        return Result(
            verdict=verdict,
            gap=clean_gap(verdict, doc.get("gap")),
            summary=clean_text(summary, MAX_SUMMARY_CHARS) if summary else "",
            report=report or None,
            comment=comment or None,
            tested=tested,
            problems=tuple(problems),
        )


register_adapter(OsaidReviewResultAdapter())
