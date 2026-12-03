"""Entry point of the worker's child process.

Kept free of module-level Django imports: a spawned interpreter imports this module to find the target
before Django is set up.
"""

import os
import signal
import sys

PR_SET_PDEATHSIG = 1


def die_with_parent(parent_pid: int) -> None:
    """Linux: ask the kernel to kill this process when the worker that started it dies (best effort).

    Without it, a job orphaned by a killed worker keeps running. Its results would be discarded anyway (the
    claim token no longer matches), but it would still use memory and CPU.
    """
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes

        ctypes.CDLL("libc.so.6", use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
    except (OSError, AttributeError):
        return
    if os.getppid() != parent_pid:  # the parent died before prctl took effect
        os._exit(1)


def main(version_id: str, claim_token: str, overrides: dict, target_path: str, parent_pid: int) -> None:
    die_with_parent(parent_pid)

    import importlib

    import django
    from django.conf import settings

    django.setup()
    settings.DATABASES["default"]["NAME"] = overrides["db_name"]
    settings.STORAGE_ROOT = overrides["storage_root"]
    module, _, func = target_path.rpartition(".")
    getattr(importlib.import_module(module), func)(version_id, claim_token)
