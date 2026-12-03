"""Fault-injection targets for worker tests. Run inside the spawned child process instead of bim.ingest.ingest."""

import os
import time


def crash(version_id: str, claim_token: str) -> None:
    os._exit(3)  # simulates a hard crash (e.g. a segfault in native code): no cleanup, no status update


def hang(version_id: str, claim_token: str) -> None:
    time.sleep(600)


def allocate(version_id: str, claim_token: str) -> None:
    """Grows resident memory well past any test limit (1 GiB of touched pages), then idles."""
    blocks = []
    for _ in range(64):
        blocks.append(bytearray(16 * 1024 * 1024))  # bytearray zero-fills, so every page is resident
    time.sleep(600)


def wait_then_ingest(version_id: str, claim_token: str) -> None:
    """A slow attempt: waits until the test creates the file named by BIM_TEST_BARRIER, then ingests."""
    from pathlib import Path

    barrier = Path(os.environ["BIM_TEST_BARRIER"])
    deadline = time.monotonic() + 120
    while not barrier.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    from bim.ingest import ingest

    ingest(version_id, claim_token)


def killed(version_id: str, claim_token: str) -> None:
    """Killed from outside with SIGKILL, as the kernel's out-of-memory killer would."""
    import signal

    os.kill(os.getpid(), signal.SIGKILL)
