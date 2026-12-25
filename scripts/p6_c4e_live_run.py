"""One-shot launcher for the P6-C4E live all-40 benchmark, after the needless-question fix.

    python -m scripts.p6_c4e_live_run preflight
    python -m scripts.p6_c4e_live_run run --authorize "<owner's approval>"

Same checks, configuration, evaluator and cases as P6-C4D. Only the frozen commit and the
results folder differ, and the P6-C4D records are now protected too.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import scripts.p6_c4d_live_run as previous

launcher = previous.launcher
launcher.OUTPUT = launcher.ROOT / "artifacts" / "p6-c4e-live-all-40"
launcher.ATTEMPTS = launcher.OUTPUT / "attempts.jsonl"
launcher.PREFLIGHT = launcher.OUTPUT / "preflight.json"
launcher.FROZEN_COMMIT = "b53c55e4640bf2dd41a99fb65a57a590de7dcf56"
launcher.QUOTA_REASON = "Owner accepted unverified NVIDIA quota for P6-C4E"
launcher.FROZEN_PATHS = [*launcher.FROZEN_PATHS, "scripts/p6_c4d_live_run.py"]
launcher.BASELINE_PATHS = [*launcher.BASELINE_PATHS, "artifacts/p6-c4d-live-all-40"]


def check_freeze() -> dict[str, Any]:
    return {
        **previous.check_freeze(),
        "phase": "P6-C4E",
        "launcher_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }


launcher.check_freeze = check_freeze

if __name__ == "__main__":
    raise SystemExit(launcher.main())
