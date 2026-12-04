"""Usage limits (ADR-005): concurrent runs across all server processes, daily tokens per user, cancellation.

Concurrency uses PostgreSQL session advisory locks (one per slot), held for the whole run on this request's
connection and released in `finally`; if the process dies, PostgreSQL releases them with the connection.
The per-user request rate is the DRF throttle "assistant" (THROTTLE_ASSISTANT).
"""

from __future__ import annotations

import contextlib
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import F, Sum
from django.utils import timezone

from .models import AiRun
from .policy import AssistantError

SLOT_NAMESPACE = 0x1A1  # pg_try_advisory_lock(namespace, slot)


@contextlib.contextmanager
def slot():
    held = None
    with connection.cursor() as c:
        for i in range(max(1, settings.AI_MAX_CONCURRENT_RUNS)):
            c.execute("SELECT pg_try_advisory_lock(%s, %s)", [SLOT_NAMESPACE, i])
            if c.fetchone()[0]:
                held = i
                break
    if held is None:
        raise AssistantError(429, "ai_busy", "The assistant is busy with other questions. Try again in a moment.")
    try:
        yield
    finally:
        with connection.cursor() as c:
            c.execute("SELECT pg_advisory_unlock(%s, %s)", [SLOT_NAMESPACE, held])


def check_daily_tokens(user) -> None:
    limit = settings.AI_USER_DAILY_TOKENS
    if not limit:
        return
    since = timezone.now() - timedelta(hours=24)
    used = (
        AiRun.objects.filter(user=user, started_at__gte=since).aggregate(n=Sum(F("input_tokens") + F("output_tokens")))[
            "n"
        ]
        or 0
    )
    if used >= limit:
        raise AssistantError(429, "ai_quota", "You have used today's assistant allowance. Try again later.")


def _cancel_key(user_id, run_id) -> str:
    # Namespaced by user: a run id can only be cancelled by the user who started it. The client chooses the run id
    # before asking, so a cancel may arrive before the run exists; the flag then waits for it.
    return f"assistant:cancel:{user_id}:{run_id}"


def request_cancel(user_id, run_id) -> None:
    cache.set(_cancel_key(user_id, run_id), True, timeout=settings.AI_RUN_DEADLINE_SECONDS + 60)


def cancelled(user_id, run_id) -> bool:
    return bool(cache.get(_cancel_key(user_id, run_id)))
