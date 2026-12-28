"""Validate pytest's local JUnit output without publishing sensitive failure text."""

import sys
from pathlib import Path
from xml.etree import ElementTree


def verify(path: Path) -> int:
    """Count executed tests, independently of optional suite-level counters."""
    # Read only the report produced by pytest in this job, never an uploaded artifact.
    cases = ElementTree.parse(path).findall(".//testcase")  # noqa: S314
    outcomes = ("failure", "error", "skipped")
    counts = {tag: sum(case.find(tag) is not None for case in cases) for tag in outcomes}
    if not cases or any(counts.values()):
        raise ValueError(f"Incomplete pytest run: {len(cases)} cases, {counts}")
    return len(cases)


if __name__ == "__main__":
    print(f"{verify(Path(sys.argv[1]))} tests passed with no skips.")
