"""Fail when tests are skipped, missing or silently fewer than expected.

  python tests/verify_results.py unit              # run unit tests; no skips, count floor
  python tests/verify_results.py static            # reject committed skip/xfail markers
  python tests/verify_results.py e2e journey ...   # every expected runtime scenario passed

Removing a test or a scenario on purpose means updating the floor or the list here,
in the same reviewed change.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(ROOT), str(TESTS)]

from results import results_file  # noqa: E402

MIN_UNIT_TESTS = 58

GTK_STEPS = ("initial", "search_found", "search_empty", "capture", "copy")
EXPECTED = {
    "journey": [
        "empty-history-copies-nothing",
        "search-copies-older-item",
        "search-without-match-copies-nothing",
        "pin-and-delete-from-popup",
        "history-survives-daemon-restart",
        "popup-refreshes-while-open",
        "copy-failure-then-retry",
        "watcher-crash-stops-daemon",
        "restarted-daemon-captures-again",
    ],
    "wayland": [
        "text-capture-and-ownership",
        "repeated-copy-deduplicated",
        "image-capture-and-ownership",
        "sensitive-copy-not-stored",
        "paused-copy-not-stored",
        "resumed-capture",
        "layer-shell-popup-copy",
        "offer:mixed-text-image",
        "offer:svg-before-png",
        "offer:png-preferred-over-gif",
        "offer:unsupported-image-text-fallback",
        "offer:unsupported-image-only",
        "offer:sensitive-multi-format",
        *(
            f"popup:{mode}"
            for mode in (
                "outside-button1",
                "outside-button2",
                "outside-button3",
                "other-monitor",
                "enter",
                "alt-select",
                "copy-only",
                "paste-error",
                "escape",
                "cancel-copy",
            )
        ),
        "duplicate-daemon-refused",
        "daemon-sigterm-shutdown",
        "watcher-capture-failure-reported",
        "offer:images-disabled-text-fallback",
        "offer:images-disabled-image-only",
        "text-only-daemon-shutdown",
    ],
    "gtk": [
        *(
            f"{case}:{step}"
            for case in ("default", "light", "compact", "custom", "invalid")
            for step in GTK_STEPS
        ),
        "empty:first_run",
    ],
}

FORBIDDEN = re.compile(
    r"\bskipTest\b|\bSkipTest\b|\bunittest\.skip|@skip\w*\b|\bexpectedFailure\b"
    r"|\bpytest\.(mark\.)?(skip|xfail)\b"
)


def unit() -> list[str]:
    suite = unittest.defaultTestLoader.discover(str(TESTS))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    problems = []
    if not result.wasSuccessful():
        problems.append(f"{len(result.failures)} failed, {len(result.errors)} errors")
    for test, reason in result.skipped:
        problems.append(f"skipped: {test.id()} ({reason})")
    for test, _trace in result.expectedFailures:
        problems.append(f"expected failure: {test.id()}")
    for test in result.unexpectedSuccesses:
        problems.append(f"unexpected success: {test.id()}")
    if result.testsRun < MIN_UNIT_TESTS:
        problems.append(f"only {result.testsRun} unit tests ran; floor is {MIN_UNIT_TESTS}")
    skipped = len(result.skipped)
    print(f"Unit tests: {result.testsRun} ran, {skipped} skipped (floor {MIN_UNIT_TESTS})")
    return problems


def static() -> list[str]:
    problems = []
    for path in sorted(TESTS.glob("*.py")):
        if path.name == Path(__file__).name:
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if FORBIDDEN.search(line):
                problems.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    if problems:
        problems.insert(0, "Committed skip or expected-failure markers:")
    return problems


def e2e(suites: list[str]) -> list[str]:
    problems = []
    for suite in suites:
        if suite not in EXPECTED:
            problems.append(f"unknown suite {suite!r}")
            continue
        path = results_file(suite)
        recorded = {}
        if path.exists():
            for line in path.read_text().splitlines():
                item = json.loads(line)
                recorded[item["scenario"]] = item["status"]
        expected = EXPECTED[suite]
        missing = [name for name in expected if name not in recorded]
        failed = [name for name, status in recorded.items() if status != "passed"]
        unexpected = [name for name in recorded if name not in expected]
        passed = len(recorded) - len(failed) - len(unexpected)
        print(
            f"{suite}: {passed}/{len(expected)} passed, {len(missing)} missing, "
            f"{len(failed)} failed, {len(unexpected)} not listed ({path})"
        )
        problems += [f"{suite}: missing {name}" for name in missing]
        problems += [f"{suite}: failed {name}" for name in failed]
        problems += [f"{suite}: not in EXPECTED list {name}" for name in unexpected]
    return problems


def main(argv: list[str]) -> int:
    if (
        not argv
        or argv[0] not in ("unit", "static", "e2e")
        or (argv[0] == "e2e") != (len(argv) > 1)
    ):
        print(__doc__, file=sys.stderr)
        return 2
    problems = {"unit": unit, "static": static}[argv[0]]() if argv[0] != "e2e" else e2e(argv[1:])
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
