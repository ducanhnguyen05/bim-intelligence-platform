"""Data provenance of projects (v0.5.0, ADR-005).

A project is "synthetic_demo" only if the demo seed created it so. Any IFC upload or Excel import into such a
project makes it "private" with the assistant disabled, in the same transaction as the upload or import: from
then on it may contain real data, and only an operator can enable the (local) assistant again.

The seed itself uploads the synthetic demo building and imports the synthetic workbook. It does that inside
`trusted_seed()`, a context-local flag that only server-side code can set; no request can reach it.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar

from .models import Project

_trusted_seed: ContextVar[bool] = ContextVar("trusted_seed", default=False)


@contextlib.contextmanager
def trusted_seed():
    """Uploads and imports inside this block keep a synthetic demo project synthetic. Seed code only."""
    token = _trusted_seed.set(True)
    try:
        yield
    finally:
        _trusted_seed.reset(token)


def in_trusted_seed() -> bool:
    return _trusted_seed.get()


def taint(project_id) -> bool:
    """New data from an upload or import: a synthetic demo project becomes private with the assistant disabled.

    Call inside the transaction that stores the data. Returns True if the project changed."""
    if in_trusted_seed():
        return False
    changed = Project.objects.filter(pk=project_id, data_provenance=Project.Provenance.SYNTHETIC_DEMO).update(
        data_provenance=Project.Provenance.PRIVATE, ai_mode=Project.AiMode.DISABLED
    )
    return changed > 0
