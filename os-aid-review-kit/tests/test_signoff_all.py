import importlib.util
import os

spec = importlib.util.spec_from_file_location(
    "signoff_all", os.path.join(os.path.dirname(__file__), "..", "tools", "signoff_all.py"))
signoff_all = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signoff_all)

STATUS = """\
pending  medium 20261120-185720-88cd67f  /Users/t/Diabettech/Boost-3426  4 file(s), written by claude-opus-5-5
pending  high   20261130-154352-2914512  /Users/t/My Repos/Trio-safety  31 file(s), written by a (with b)
review: 2 record(s) in /Users/t/.review-ledger/repos await human review
"""


def test_pending_reads_each_pending_line_and_nothing_else():
    assert signoff_all.pending(STATUS) == [
        ("medium", "20261120-185720-88cd67f", "/Users/t/Diabettech/Boost-3426", "4"),
        ("high", "20261130-154352-2914512", "/Users/t/My Repos/Trio-safety", "31"),  # a space in the path
    ]
