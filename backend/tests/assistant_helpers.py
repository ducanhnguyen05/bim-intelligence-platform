"""Shared fixtures for the assistant tests: the Riverside Clinic demo, seeded once per module.

The seed runs inside an outer transaction that is rolled back when the module finishes; every test runs in its own
savepoint inside it (pytest-django), so tests cannot see each other's changes and nothing outlives the module.
"""

from __future__ import annotations

import io
import os
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from assistant import providers
from assistant.handles import Handles
from assistant.tools import RunContext
from projects import access
from projects.management.commands.seed_demo import PROJECT
from projects.models import Project, ProjectMembership

AI_ON = {"AI_ENABLED": True, "AI_PROVIDER": "fake", "AI_EVAL_TRACE": True}


@pytest.fixture(scope="module")
def riverside(django_db_setup, django_db_blocker, tmp_path_factory):
    storage = tmp_path_factory.mktemp("riverside-storage")
    with django_db_blocker.unblock(), override_settings(STORAGE_ROOT=storage), transaction.atomic():
        previous = os.environ.get("ALLOW_DEMO_DATA")
        os.environ["ALLOW_DEMO_DATA"] = "true"
        try:
            call_command("seed_demo", stdout=io.StringIO())
        finally:
            if previous is None:
                os.environ.pop("ALLOW_DEMO_DATA")
            else:
                os.environ["ALLOW_DEMO_DATA"] = previous
        project = Project.objects.get(name=PROJECT)
        users = {u.username: u for u in get_user_model().objects.filter(username__startswith="demo.")}
        viewer = get_user_model().objects.create_user("demo.viewer", password="x" * 20)
        ProjectMembership.objects.create(project=project, user=viewer, role=ProjectMembership.Role.VIEWER)
        users["demo.viewer"] = viewer
        Project.objects.filter(pk=project.pk).update(ai_mode=Project.AiMode.LOCAL)
        project.refresh_from_db()
        yield SimpleNamespace(project=project, users=users, storage=storage)
        transaction.set_rollback(True)


@pytest.fixture
def ai_on(settings):
    for k, v in AI_ON.items():
        setattr(settings, k, v)
    cache.clear()  # rate-limit counters and cancel flags
    yield settings
    providers.install_for_tests(None)
    cache.clear()


def ctx_for(world, username: str, handles: Handles | None = None) -> RunContext:
    user = world.users[username]
    project = Project.objects.get(pk=world.project.pk)
    return RunContext(user, project, access.role_in(user, project), handles or Handles(), timezone.localdate())
