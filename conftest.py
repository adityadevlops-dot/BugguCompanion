"""Pytest bootstrap for the Buggu project.

Two jobs:
1. Put the repo root on ``sys.path`` so ``import buggu`` works from any shell
   without setting ``PYTHONPATH`` (pytest prepends the rootdir containing this
   conftest).
2. Make the harness honest: tests must not touch the user's real encrypted DB,
   keyring, mic, camera, speakers or paid APIs unless they are explicitly
   marked ``live`` or ``cloud``.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def pytest_configure(config) -> None:
    # Keep the app's module-level audio/WinRT imports from opening devices.
    os.environ.setdefault("BUGGU_TEST_MODE", "1")
    # Never write test turns/transitions into the real debug log the user reads.
    # Must be set before any ``buggu`` module is imported.
    if not os.environ.get("BUGGU_LOGS_DIR"):
        tmp_logs = Path(tempfile.gettempdir()) / "buggu_test_logs"
        tmp_logs.mkdir(parents=True, exist_ok=True)
        os.environ["BUGGU_LOGS_DIR"] = str(tmp_logs)
