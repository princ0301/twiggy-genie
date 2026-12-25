"""One-shot launcher for the P6-C4D live all-40 benchmark, after the P6-C4C corrections.

    python -m scripts.p6_c4d_live_run preflight
    python -m scripts.p6_c4d_live_run run --authorize "<owner's approval>"

The checks, configuration and journal are those of the P6-C4B launcher, which stays as it
was. Only the frozen commit, the evaluator version and the results folder differ.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import scripts.p6_c4b_live_run as launcher

launcher.OUTPUT = launcher.ROOT / "artifacts" / "p6-c4d-live-all-40"
launcher.ATTEMPTS = launcher.OUTPUT / "attempts.jsonl"
launcher.PREFLIGHT = launcher.OUTPUT / "preflight.json"
launcher.FROZEN_COMMIT = "a835acd75100fce02b56c382618885859143e199"
launcher.EVALUATOR = "p6-c4c.1"
launcher.QUOTA_REASON = "Owner accepted unverified NVIDIA quota for P6-C4D"
launcher.FROZEN_PATHS = [*launcher.FROZEN_PATHS, "scripts/p6_c4b_live_run.py"]
# Earlier results must still be exactly as recorded.
launcher.BASELINE_PATHS = [
    *launcher.BASELINE_PATHS,
    "artifacts/p6-c4b-live-all-40",
    "artifacts/p6-c4b-live-all-40-run-2",
]
_check_freeze = launcher.check_freeze


def check_freeze() -> dict[str, Any]:
    frozen = _check_freeze()
    del frozen["cancelled_run_1_sha256"]  # checked, but it belongs to P6-C4B
    return {
        **frozen,
        "phase": "P6-C4D",
        "run": 1,
        "launcher_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }


launcher.check_freeze = check_freeze

if __name__ == "__main__":
    raise SystemExit(launcher.main())
