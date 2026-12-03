"""Project roles and membership management (v0.3.0, ADR-003)."""

import pytest
from django.db import IntegrityError, connection

from projects.models import ProjectMembership

pytestmark = pytest.mark.django_db


def test_the_database_refuses_an_unknown_role(project, bob):
    with pytest.raises(IntegrityError, match="membership_role_valid"), connection.cursor() as c:
        c.execute(
            "INSERT INTO project_membership (project_id, user_id, role, created_at) VALUES (%s, %s, 'admin', now())",
            [project.pk, bob.pk],
        )


@pytest.mark.parametrize("role", ["owner", "manager", "worker", "viewer"])
def test_every_role_can_be_stored(project, bob, role):
    ProjectMembership.objects.create(project=project, user=bob, role=role)
