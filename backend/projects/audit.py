"""Which assistant proposal an operation comes from (v0.5.0 CP3, ADR-005 §9).

While a confirmed proposal runs a task or inventory service, its id is set here; the service's own audit rows
(task_event, inventory_txn) record it in their ai_proposal column. The actor of those rows stays the confirming
user: the model is never recorded as responsible for a decision. Outside a confirmation the value is None.
"""

from __future__ import annotations

import contextlib
import contextvars

_proposal: contextvars.ContextVar = contextvars.ContextVar("ai_proposal", default=None)


def current_proposal():
    return _proposal.get()


@contextlib.contextmanager
def from_proposal(proposal_id):
    token = _proposal.set(proposal_id)
    try:
        yield
    finally:
        _proposal.reset(token)
