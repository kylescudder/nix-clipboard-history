"""Record each passed runtime scenario so tests/verify_results.py can detect missing ones.

A scenario is recorded only after all of its assertions pass. A crash, a removed call
or an early exit therefore leaves it missing, and the verifier fails the run.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def results_dir() -> Path:
    return Path(os.environ.get("E2E_RESULTS_DIR", ROOT / "artifacts" / "e2e"))


def results_file(suite: str) -> Path:
    return results_dir() / f"results-{suite}.jsonl"


def reset(suite: str):
    path = results_file(suite)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")


def record(suite: str, scenario: str):
    path = results_file(suite)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as output:
        output.write(json.dumps({"scenario": scenario, "status": "passed"}) + "\n")
    print(f"PASS {suite}: {scenario}", flush=True)
