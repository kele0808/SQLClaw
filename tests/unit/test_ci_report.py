"""A green process exit alone does not prove the database suites ran."""

from pathlib import Path

import pytest

from tests.ci_report import verify


@pytest.mark.parametrize("outcome", ["skipped", "error", "failure"])
def test_reject_partial_evidence(tmp_path: Path, outcome: str) -> None:
    report = tmp_path / "results.xml"
    report.write_text(
        f"<testsuites><testsuite><testcase/><testcase><{outcome}/></testcase></testsuite></testsuites>"
    )
    with pytest.raises(ValueError):
        verify(report)


def test_require_at_least_one_test(tmp_path: Path) -> None:
    report = tmp_path / "results.xml"
    report.write_text("<testsuites/>")
    with pytest.raises(ValueError):
        verify(report)
    report.write_text("<testsuites><testsuite><testcase/><testcase/></testsuite></testsuites>")
    assert verify(report) == 2
