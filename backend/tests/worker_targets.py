"""Fault-injection targets for worker tests. Run inside the spawned child process instead of bim.ingest.ingest."""

import os
import time


def crash(version_id: str) -> None:
    os._exit(3)  # simulates a hard crash (e.g. a segfault in native code): no cleanup, no status update


def hang(version_id: str) -> None:
    time.sleep(600)
