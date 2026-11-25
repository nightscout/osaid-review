import pytest

from adapters.base import REPO, clean_text, sha_matches


@pytest.mark.parametrize(
    ("left", "right", "same"),
    [
        ("9a1c0e5b7d", "9a1c0e5b7d3f4826a0b1c2d3e4f5061728394a5b", True),
        ("9a1c0e5b7d3f4826a0b1c2d3e4f5061728394a5b", "9A1C0E5", True),
        ("9a1c0e5b7d", "9a1c0e5b7e", False),
        ("9a1c0e", "9a1c0e5b7d", False),  # under 7 digits is not a commit id
        ("", "9a1c0e5b7d", False),
        (None, "9a1c0e5b7d", False),
        ("xyzxyzxyz", "xyzxyzxyz", False),
    ],
)
def test_sha_matches(left, right, same):
    assert sha_matches(left, right) is same


def test_clean_text_keeps_newlines_and_tabs_only():
    assert clean_text(" a\r\nb\rc\x00\x07\td‮⁦ ") == "a\nb\nc\td"
    assert clean_text("x" * 20, limit=10) == "x" * 9 + "…"


@pytest.mark.parametrize("slug", ["owner/name", "a-b/c.d_e", "nightscout/Trio", "o/.github"])
def test_repo_accepts_github_names(slug):
    assert REPO.fullmatch(slug)


@pytest.mark.parametrize(
    "slug", ["../x", "./x", "o/..", "o/.", "o", "o/n/x", "-o/n", "o/n ", "o/n\n", "/n", "o/"]
)
def test_repo_refuses_the_rest(slug):
    assert not REPO.fullmatch(slug)
