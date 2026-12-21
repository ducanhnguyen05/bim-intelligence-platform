"""Migrating from the v0.5.0 schema and back (ADR-006). The way back is refused while anything would be lost."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)

V050 = [("projects", "0006_ai_policy"), ("service", None), ("bim", "0004_same_model_references")]


def migrate(targets):
    """Migrates and returns the models as they are there."""
    MigrationExecutor(connection).migrate(targets)
    return MigrationExecutor(connection).loader.project_state([t for t in targets if t[1]]).apps


def latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


def tables() -> set[str]:
    return {
        t for t in connection.introspection.table_names() if t.startswith(("service_", "work_order", "completion_"))
    }


@pytest.fixture(autouse=True)
def back_to_latest():
    """A refused way back still undoes the later migrations it passed: every test ends on the latest schema."""
    yield
    migrate(latest())


@pytest.fixture
def v050():
    apps = migrate(V050)
    yield apps
    migrate(latest())


def test_forward_from_v050_keeps_memberships_and_adds_the_roles(v050):
    User, Project = v050.get_model("auth", "User"), v050.get_model("projects", "Project")
    Membership = v050.get_model("projects", "ProjectMembership")
    assert tables() == set()
    project = Project.objects.create(name="Old project")
    for role in ("owner", "manager", "worker", "viewer", "logistics"):
        Membership.objects.create(project=project, user=User.objects.create(username=role), role=role)
    newcomer = User.objects.create(username="new")
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(project=project, user=newcomer, role="technician")
    before = sorted(Membership.objects.values_list("id", "user_id", "role", "created_at"))
    migrate(latest())
    from projects.models import ProjectMembership as Current

    assert sorted(Current.objects.values_list("id", "user_id", "role", "created_at")) == before
    Current.objects.create(project_id=project.pk, user_id=newcomer.pk, role="technician")
    assert "service_asset" in tables()

    # the way back would orphan the technician's access: refused, with the tables still there
    with pytest.raises(RuntimeError, match="1 member"):
        migrate(V050)
    assert "service_asset" in tables() and Current.objects.filter(role="technician").count() == 1
    Current.objects.filter(role="technician").delete()
    migrate(V050)
    assert tables() == set() and Current.objects.count() == 5


def test_backward_is_refused_while_assets_exist(sv):
    from projects.models import ProjectMembership

    ProjectMembership.objects.filter(role__in=["facility_manager", "technician"]).update(role="viewer")
    with pytest.raises(RuntimeError, match="1 asset"):
        migrate(V050)
    assert "service_asset" in tables()
    assert "maintenance_plan" not in connection.introspection.table_names()  # 0004 and 0003 had nothing to lose


CP1 = [("service", "0002_service_triggers")]


def test_cp2_forward_and_back_while_there_are_no_plans(sv):
    """0003/0004 add plans to a CP1 database without touching its rows, and go back while nothing would be lost."""
    from service.models import WorkOrder

    w = sv.order()
    migrate(CP1)
    assert "maintenance_plan" not in connection.introspection.table_names()
    migrate(latest())
    w2 = WorkOrder.objects.get(pk=w.pk)
    assert (w2.plan_id, w2.occurrence_date, w2.row_version) == (None, None, w.row_version)


def test_cp2_backward_is_refused_while_plans_exist(sv):
    from datetime import timedelta

    from service import plans

    from .service_helpers import today

    plans.create_plan(sv.fiona, sv.asset.pk, kind="inspection", title="Check", basis="calendar",
                      interval_unit="month", interval_count=1, first_due=today() + timedelta(days=30))  # fmt: skip
    with pytest.raises(RuntimeError, match="1 plan"):
        migrate(CP1)
    assert "maintenance_plan" in connection.introspection.table_names()
