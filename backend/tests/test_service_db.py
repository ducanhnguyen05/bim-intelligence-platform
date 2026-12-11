"""The database refuses what the service layer never does: direct SQL against the guards of service migration 0002."""

# ruff: noqa: S608  (statements are built from constants of this file)
from __future__ import annotations

import json
import uuid

import pytest
from django.db import IntegrityError, connection, transaction

from bim.models import BimObject
from projects.models import ProjectMembership
from service import services
from service.models import CompletionRecord, RecordAmendment, ServiceAsset, ServiceEvent, ServiceRequest, WorkOrder

from .ifc_edits import COLUMN, WALL_EAST
from .service_helpers import today

pytestmark = pytest.mark.django_db


def sql(statement, *params) -> int:
    """Runs one statement and the checks deferred to commit."""
    with transaction.atomic(), connection.cursor() as c:
        c.execute(statement, params)
        n = c.rowcount
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        c.execute("SET CONSTRAINTS ALL DEFERRED")
    return n


def refused(statement, *params, match=None):
    with pytest.raises(IntegrityError, match=match):
        sql(statement, *params)


def copy_row(model, pk, **changes) -> str:
    """INSERT of a copy of a row with other values."""
    table = model._meta.db_table
    new = {"id": str(uuid.uuid4()), **{k: None if v is None else str(v) for k, v in changes.items()}}
    return (
        f"INSERT INTO {table} SELECT (jsonb_populate_record(t, '{json.dumps(new)}'::jsonb)).* "
        f"FROM {table} t WHERE id = '{pk}'"
    )


@pytest.fixture
def foreign(sv, make_project, make_version, make_user):
    """Another project with its own model, element, technician and asset."""
    from types import SimpleNamespace

    from bim.models import ElementSnapshot
    from projects.models import IfcModel

    owner = make_user("olga")
    project = make_project(owner, "Other")
    model = IfcModel.objects.create(project=project, name="M")
    v = make_version(model, sha="b" * 64, status="ready")
    IfcModel.objects.filter(pk=model.pk).update(current_version=v)
    obj = BimObject.objects.create(model=model, global_id="X" * 22, ifc_class="IFCDOOR", first_version=v,
                                   last_seen_version=v)  # fmt: skip
    ElementSnapshot.objects.create(version=v, bim_object=obj, global_id=obj.global_id, step_id=1, ifc_class="IFCDOOR",
                                   has_body=True, is_opening=False, is_spatial=False)  # fmt: skip
    tech = make_user("tomi")
    ProjectMembership.objects.create(project=project, user=tech, role="technician")
    asset = services.register_asset(owner, project, version_id=v.pk, global_id=obj.global_id, code="D-1", name="Door")
    return SimpleNamespace(owner=owner, project=project, version=v, object=obj, tech=tech, asset=asset)


# --- assets ---------------------------------------------------------------------------------------------------------


def test_asset_uniqueness_and_project_relations(sv, foreign):
    column = BimObject.objects.get(global_id=COLUMN)
    a = sv.asset.pk
    refused(copy_row(ServiceAsset, a, code="W-2"), match="uniq_service_asset_current")
    refused(copy_row(ServiceAsset, a, bim_object_id=column.pk), match="uniq_service_asset_code")
    assert sql(copy_row(ServiceAsset, a, bim_object_id=column.pk, code="C-9")) == 1
    refused(copy_row(ServiceAsset, a, bim_object_id=foreign.object.pk, code="X"), match="one model of its project")
    refused(copy_row(ServiceAsset, a, confirmed_version_id=foreign.version.pk, code="X"), match="one model")
    refused(copy_row(ServiceAsset, a, project_id=foreign.project.pk, code="X"), match="one model of its project")


def test_assets_start_on_a_usable_element(sv):
    for change in ({"needs_review": True}, {"status": "removed"}):
        BimObject.objects.filter(global_id=COLUMN).update(needs_review=False, status="active")
        BimObject.objects.filter(global_id=COLUMN).update(**change)
        column = BimObject.objects.get(global_id=COLUMN)
        refused(copy_row(ServiceAsset, sv.asset.pk, bim_object_id=column.pk, code="C-9"), match="identity needs review")


@pytest.mark.parametrize(
    "assignment",
    ["status = 'lost'", "condition = 'good'", "condition = 'shiny'", "criticality = 'max'", "code = ''",
     "row_version = 0", "retired_at = now()", "created_at = now()", "project_id = gen_random_uuid()"],
)  # fmt: skip
def test_invalid_asset_values(sv, assignment):
    refused(f"UPDATE service_asset SET {assignment} WHERE id = %s", sv.asset.pk)


def test_an_asset_never_moves_to_another_element(sv):
    east = BimObject.objects.get(global_id=WALL_EAST)
    refused("UPDATE service_asset SET bim_object_id = %s WHERE id = %s", east.pk, sv.asset.pk, match="cannot change")


def test_the_responsible_person_is_an_owner_or_facility_manager(sv, foreign):
    for user in (sv.tess, sv.maria, foreign.owner):
        refused("UPDATE service_asset SET responsible_id = %s WHERE id = %s", user.pk, sv.asset.pk, match="responsible")
    assert sql("UPDATE service_asset SET responsible_id = %s WHERE id = %s", sv.frank.pk, sv.asset.pk) == 1


def test_retirement_is_final_and_needs_finished_work(sv, foreign):
    retire = "UPDATE service_asset SET status = 'retired', retired_at = now() WHERE id = %s"
    w = sv.order()
    refused(retire, sv.asset.pk, match="open work orders")
    services.change_status(sv.fiona, w.pk, 1, "cancelled", "x")
    assert sql(retire, sv.asset.pk) == 1
    refused("UPDATE service_asset SET status = 'in_service', retired_at = NULL WHERE id = %s", sv.asset.pk)
    refused("UPDATE service_asset SET name = 'x' WHERE id = %s", sv.asset.pk, match="retired asset cannot be changed")
    replace = "UPDATE service_asset SET replaced_by_id = %s WHERE id = %s"
    other = sv.register(COLUMN, "C-1", "Column")
    for wrong in (other.pk, sv.asset.pk, foreign.asset.pk):  # another element, itself, another project
        refused(replace, wrong, sv.asset.pk)
    new = sv.register(code="W-2")
    assert sql(replace, new.pk, sv.asset.pk) == 1
    refused(replace, None, sv.asset.pk)
    refused("UPDATE work_order SET status = 'open', cancelled_at = NULL WHERE id = %s", w.pk, match="final")


# --- work orders ----------------------------------------------------------------------------------------------------


def test_order_relations(sv, foreign):
    w = sv.order()
    refused(copy_row(WorkOrder, w.pk), match="uniq_work_order_number")
    refused(copy_row(WorkOrder, w.pk, number=9, asset_id=foreign.asset.pk), match="current asset of its project")
    refused(copy_row(WorkOrder, w.pk, number=9, assignee_id=foreign.tech.pk), match="technician of the project")
    refused(copy_row(WorkOrder, w.pk, number=9, assignee_id=sv.wendy.pk), match="technician of the project")
    refused(copy_row(WorkOrder, w.pk, number=9, status="in_progress"), match="a new order is open")
    refused(copy_row(WorkOrder, w.pk, number=9, review_required="false"), match="work_order_review_unless_routine")
    r, _ = sv.request(w)
    refused(copy_row(WorkOrder, w.pk, number=9, kind="corrective", request_id=r.pk), match="accepted defect")
    refused("UPDATE work_order SET assignee_id = %s WHERE id = %s", sv.maria.pk, w.pk, match="technician")
    for column, value in (("asset_id", foreign.asset.pk), ("project_id", foreign.project.pk), ("number", 7),
                          ("kind", "corrective")):  # fmt: skip
        refused(f"UPDATE work_order SET {column} = %s WHERE id = %s", value, w.pk, match="cannot change")


EXTRA = {"completed": ", completed_at = now()", "cancelled": ", cancelled_at = now()"}


@pytest.mark.parametrize("target", WorkOrder.Status.values)
@pytest.mark.parametrize("status", WorkOrder.Status.values)
def test_direct_sql_cannot_skip_a_step(sv, status, target):
    """Without a matching record, no update reaches review or completion; the other steps follow the matrix."""
    from .test_service import ALLOWED, in_status

    w = in_status(sv, status)
    statement = f"UPDATE work_order SET status = '{target}'{EXTRA.get(target, '')} WHERE id = %s"
    if (status, target) in ALLOWED or (status == target and status in ("open", "in_progress", "blocked")):
        assert sql(statement, w.pk) == 1
    else:
        refused(statement, w.pk)


def test_nobody_gets_started_work_without_a_restart(sv):
    w = sv.start(sv.order())
    refused("UPDATE work_order SET assignee_id = %s WHERE id = %s", sv.theo.pk, w.pk, match="open order")
    refused("UPDATE work_order SET checklist = '[{}]' WHERE id = %s", w.pk, match="checklist is fixed")
    w2 = sv.order(assignee=None)
    refused("UPDATE work_order SET status = 'in_progress' WHERE id = %s", w2.pk, match="nobody is assigned")


def test_review_cannot_be_switched_off_to_complete(sv):
    w = sv.start(sv.order(kind="preventive"))
    refused("UPDATE work_order SET review_required = false WHERE id = %s", w.pk, match="switched off")
    w, _ = sv.submit(w)
    refused("UPDATE work_order SET review_required = false WHERE id = %s", w.pk, match="under review")
    refused("UPDATE work_order SET status = 'completed', completed_at = now(), review_required = false "
            "WHERE id = %s", w.pk)  # fmt: skip


# --- records --------------------------------------------------------------------------------------------------------


def test_a_submitted_record_is_immutable(sv):
    w, record = sv.submitted()
    for change in ("work_done = 'x'", "condition = 'poor'", "performed_on = '2020-01-01'", "checklist = '[{}]'",
                   "performed_by_name = 'x'", "parts_text = 'x'", "context = '{}'", "sequence = 5",
                   "review = 'not_required'"):  # fmt: skip
        refused(f"UPDATE completion_record SET {change} WHERE id = %s", record.pk)
    refused("UPDATE completion_record SET performed_by_id = %s WHERE id = %s", sv.theo.pk, record.pk)
    sv.review(w)
    for change in ("review_note = 'x'", "review = 'rejected', review_note = 'x'", "reviewed_at = now()",
                   "review = 'pending', reviewed_by_id = NULL, reviewed_by_name = '', reviewed_at = NULL"):  # fmt: skip
        refused(f"UPDATE completion_record SET {change} WHERE id = %s", record.pk, match="add an amendment")


DECIDE = ("UPDATE completion_record SET review = 'approved', reviewed_by_id = %s, reviewed_by_name = 'x', "
          "reviewed_at = now() WHERE id = %s")  # fmt: skip


def test_the_database_refuses_self_review_and_ineligible_reviewers(sv):
    from projects import members

    w = services.change_status(sv.fiona, sv.order().pk, 1, "in_progress", on_behalf_of=sv.tess.pk)
    _, record = sv.submit(w, sv.fiona, on_behalf_of=sv.tess.pk)
    refused(DECIDE, sv.fiona.pk, record.pk, match="no_self_review")  # entered it
    refused(DECIDE, sv.tess.pk, record.pk, match="only an owner or facility manager")
    refused(DECIDE, sv.maria.pk, record.pk, match="only an owner or facility manager")
    members.change_role(sv.owner, sv.project, sv.tess.pk, "owner")
    refused(DECIDE, sv.tess.pk, record.pk, match="no_self_review")  # did it, whatever their role is now
    refused(DECIDE, sv.frank.pk, record.pk, match="does not match")  # the order has to follow in the same commit


def test_records_need_an_order_in_progress_and_its_assignee(sv):
    w, record = sv.submitted()
    w, record = sv.review(w, decision="rejected", note="x")
    fresh = {"sequence": 2, "review": "pending", "reviewed_by_id": None, "reviewed_by_name": "", "reviewed_at": None}
    refused(copy_row(CompletionRecord, record.pk, **fresh, performed_by_id=sv.theo.pk), match="its assignee")
    refused(copy_row(CompletionRecord, record.pk, **fresh | {"review": "not_required"}), match="whether it is reviewed")
    refused(copy_row(CompletionRecord, record.pk, **fresh, performed_on="2999-01-01"), match="in the future")
    refused(copy_row(CompletionRecord, record.pk, **fresh), match="does not match")  # no transition with it
    refused(copy_row(CompletionRecord, record.pk, **fresh | {"sequence": 1}), match="uniq_completion_record_sequence")


def test_history_and_amendments_are_append_only(sv):
    w, record = sv.submitted()
    _, pending = sv.submitted()
    sv.review(w)
    amendment = services.amend(sv.fiona, record.pk, "x", "y")
    refused("UPDATE record_amendment SET text = 'z' WHERE id = %s", amendment.pk, match="add another one")
    refused("UPDATE record_amendment SET author_id = %s WHERE id = %s", sv.frank.pk, amendment.pk)
    refused(copy_row(RecordAmendment, amendment.pk, record_id=pending.pk), match="only accepted records")
    event = ServiceEvent.objects.first()
    refused("UPDATE service_event SET comment = 'x' WHERE id = %s", event.pk, match="cannot be changed")
    refused("UPDATE service_event SET actor_id = %s WHERE id = %s", sv.frank.pk, event.pk)
    refused("UPDATE service_event SET work_order_id = NULL WHERE id = %s", event.pk)


def test_rows_are_not_deleted_on_their_own(sv):
    w, record = sv.submitted()
    sv.request(w)
    sv.review(w)
    amendment = services.amend(sv.fiona, record.pk, "x", "y")
    for table, pk in (("record_amendment", amendment.pk), ("service_event", ServiceEvent.objects.last().pk)):
        refused(f"DELETE FROM {table} WHERE id = %s", pk, match="only together with their project")
    for table in ("completion_record", "service_request", "work_order", "service_asset"):
        refused(f"DELETE FROM {table}")


# --- requests -------------------------------------------------------------------------------------------------------


def test_request_rules(sv, foreign):
    w = sv.start(sv.order())
    r, _ = sv.request(w)
    new_id = {"request_id": uuid.uuid4()}
    refused(copy_row(ServiceRequest, r.pk), match="uniq_service_request_id")
    refused(copy_row(ServiceRequest, r.pk, **new_id, requester_id=sv.theo.pk), match="active order")
    refused(copy_row(ServiceRequest, r.pk, **new_id, asset_id=foreign.asset.pk), match="active order")
    refused(copy_row(ServiceRequest, r.pk, **new_id, project_id=foreign.project.pk), match="active order")
    refused("UPDATE service_request SET description = 'x' WHERE id = %s", r.pk, match="cannot be rewritten")
    refused("UPDATE service_request SET priority = 'low' WHERE id = %s", r.pk, match="cannot be rewritten")
    accept = ("UPDATE service_request SET status = %s, decided_by_id = %s, decided_by_name = 'x', decided_at = now(), "
              "decision_note = 'x' WHERE id = %s")  # fmt: skip
    refused(accept, "answered", sv.fiona.pk, r.pk, match="status_valid")  # a defect is not answered
    refused(accept, "accepted", sv.fiona.pk, r.pk, match="has a work order")  # checked at commit
    refused(accept, "rejected", sv.tess.pk, r.pk, match="facility manager decides")
    services.decide(sv.fiona, r.pk, 1, "accept")
    refused(accept, "rejected", sv.fiona.pk, r.pk, match="no change from")
    repair = WorkOrder.objects.get(request=r)
    refused(copy_row(WorkOrder, repair.pk, number=99), match="request_id")  # one request, one order


def test_a_clean_world_passes_its_own_deferred_checks(sv):
    w, _ = sv.submitted(performed_on=today())
    sv.review(w)
    assert sql("SELECT 1") == 1
