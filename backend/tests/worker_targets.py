"""Fault-injection targets for worker tests. Run inside the spawned child process instead of bim.ingest.ingest."""

import os
import time


def crash(version_id: str) -> None:
    os._exit(3)  # simulates a hard crash (e.g. a segfault in native code): no cleanup, no status update


def hang(version_id: str) -> None:
    time.sleep(600)


def allocate(version_id: str) -> None:
    """Grows resident memory well past any test limit (1 GiB of touched pages), then idles."""
    blocks = []
    for _ in range(64):
        blocks.append(bytearray(16 * 1024 * 1024))  # bytearray zero-fills, so every page is resident
    time.sleep(600)
