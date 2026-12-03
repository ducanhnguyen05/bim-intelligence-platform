"""Entry point of the worker's child process.

Kept free of module-level Django imports: a spawned interpreter imports this module to find the target
before Django is set up.
"""

import os
import signal
import sys

PR_SET_PDEATHSIG = 1
MEMORY_EXIT_CODE = 75  # the job ran out of its memory budget (MemoryError under RLIMIT_AS)

# Numeric libraries size their thread pools from the CPUs they can see (128 on a large host even inside a
# 10-CPU container); each pool thread reserves address space. Extraction is single-threaded, so one thread
# keeps the virtual size close to the resident size (measured: 3.4 GB -> 0.9 GB for a 73 MB file, same speed).
SINGLE_THREAD_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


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


def limit_address_space(megabytes: int) -> None:
    """RLIMIT_AS: allocations beyond this fail (MemoryError) instead of growing further. Linux/Unix only."""
    if megabytes <= 0:
        return
    try:
        import resource

        limit = megabytes * 1024 * 1024
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    except (ImportError, ValueError, OSError):
        pass


def main(version_id: str, claim_token: str, overrides: dict, target_path: str, parent_pid: int) -> None:
    die_with_parent(parent_pid)
    for key, value in SINGLE_THREAD_ENV.items():
        os.environ.setdefault(key, value)  # before numpy/IfcOpenShell are imported
    limit_address_space(overrides.get("address_space_limit_mb", 0))
    try:
        run(version_id, claim_token, overrides, target_path)
    except MemoryError:
        os._exit(MEMORY_EXIT_CODE)  # no cleanup that could allocate; the worker records the failure


def run(version_id: str, claim_token: str, overrides: dict, target_path: str) -> None:
    import importlib

    import django
    from django.conf import settings

    django.setup()
    settings.DATABASES["default"]["NAME"] = overrides["db_name"]
    settings.STORAGE_ROOT = overrides["storage_root"]
    module, _, func = target_path.rpartition(".")
    getattr(importlib.import_module(module), func)(version_id, claim_token)
