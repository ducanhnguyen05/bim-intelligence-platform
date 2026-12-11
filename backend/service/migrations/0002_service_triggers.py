"""PostgreSQL guards for service management (v0.6.0, ADR-006). They hold for every writer, including direct SQL.

- Same project: every row refers only to rows of its own project; an order's request and a request's source order are
  about the same asset as the row itself.
- Assets: registered on an element that is present and whose identity is not in question; the element never changes;
  a retired asset is frozen, except that its replacement (on the same element) is recorded once; an asset with active
  orders or undecided requests cannot be retired; the responsible person is an owner or facility manager.
- Work orders: only the status changes of the matrix below; completed and cancelled orders are frozen; an order under
  review is frozen until it is decided. A new assignee must be a technician of the project and always starts from
  `open`. Review cannot be switched off after the start, or once anything was submitted.
- No completion without its record: an order reaches awaiting_review, completed or the way back only together with a
  record in the matching state (checked on the order, and at commit on the record).
- Completion records change only once, from pending to approved or rejected, by an owner or facility manager. Their
  own CHECK constraint (migration 0001) refuses a reviewer who performed or submitted the work.
- Requests: the original text never changes; decided and withdrawn requests are frozen; an accepted defect has a work
  order at commit.
- Amendments and events are append-only.
- Deletion: rows go only together with their project, as in logistics (a deferred check at commit).

The one change allowed on any frozen row is Django setting a user reference to NULL when the account is deleted; the
*_name columns keep the name.
"""

from django.db import migrations

INTEGRITY = "integrity_constraint_violation"

HELPERS = """
-- Only user references changed, and each of them to NULL: the account was deleted.
CREATE FUNCTION service_only_users_cleared(new_row jsonb, old_row jsonb, user_columns text[]) RETURNS boolean AS $$
    SELECT new_row - user_columns = old_row - user_columns
       AND new_row <> old_row
       AND NOT EXISTS (
           SELECT 1 FROM unnest(user_columns) c
           WHERE new_row -> c <> old_row -> c AND new_row -> c <> 'null'::jsonb
       )
$$ LANGUAGE sql IMMUTABLE;

CREATE FUNCTION service_has_role(p uuid, u integer, roles text[]) RETURNS boolean AS $$
    SELECT EXISTS (SELECT 1 FROM project_membership WHERE project_id = p AND user_id = u AND role = ANY(roles))
$$ LANGUAGE sql STABLE;
"""

ASSET = f"""
CREATE FUNCTION service_asset_guard() RETURNS trigger AS $$
DECLARE
    o_model uuid;
    o_project uuid;
    o_status text;
    o_review boolean;
BEGIN
    IF TG_OP = 'UPDATE' AND service_only_users_cleared(
        to_jsonb(NEW), to_jsonb(OLD), ARRAY['responsible_id', 'created_by_id']) THEN
        RETURN NEW;
    END IF;
    SELECT o.model_id, m.project_id, o.status, o.needs_review INTO o_model, o_project, o_status, o_review
    FROM bim_object o JOIN ifc_model m ON m.id = o.model_id WHERE o.id = NEW.bim_object_id;
    IF o_project IS DISTINCT FROM NEW.project_id
       OR NOT EXISTS (SELECT 1 FROM model_version WHERE id = NEW.confirmed_version_id AND model_id = o_model) THEN
        RAISE EXCEPTION 'service_asset %: its element and confirmed version must belong to one model of its project',
            NEW.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'retired' THEN
            RAISE EXCEPTION 'service_asset %: a new asset is not retired', NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF o_status <> 'active' OR o_review OR NOT EXISTS (
            SELECT 1 FROM element_snapshot
            WHERE bim_object_id = NEW.bim_object_id AND version_id = NEW.confirmed_version_id
        ) THEN
            RAISE EXCEPTION 'service_asset %: the element is removed or its identity needs review', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    ELSE
        IF (NEW.project_id, NEW.bim_object_id, NEW.created_at, NEW.created_by_id)
           IS DISTINCT FROM (OLD.project_id, OLD.bim_object_id, OLD.created_at, OLD.created_by_id) THEN
            RAISE EXCEPTION 'service_asset %: the project, element and registration cannot change', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF OLD.status = 'retired' THEN
            IF OLD.replaced_by_id IS NULL AND NEW.replaced_by_id IS NOT NULL
               AND to_jsonb(NEW) - 'replaced_by_id' = to_jsonb(OLD) - 'replaced_by_id'
               AND NEW.replaced_by_id <> OLD.id
               AND EXISTS (SELECT 1 FROM service_asset r WHERE r.id = NEW.replaced_by_id
                           AND r.project_id = OLD.project_id AND r.bim_object_id = OLD.bim_object_id
                           AND r.status <> 'retired') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'service_asset %: a retired asset cannot be changed', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.status = 'retired' AND (
            EXISTS (SELECT 1 FROM work_order WHERE asset_id = OLD.id AND status NOT IN ('completed', 'cancelled'))
            OR EXISTS (SELECT 1 FROM service_request
                       WHERE asset_id = OLD.id AND status IN ('submitted', 'needs_clarification'))
        ) THEN
            RAISE EXCEPTION 'service_asset %: it has open work orders or undecided requests', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    END IF;
    IF NEW.responsible_id IS NOT NULL
       AND (TG_OP = 'INSERT' OR NEW.responsible_id IS DISTINCT FROM OLD.responsible_id)
       AND NOT service_has_role(NEW.project_id, NEW.responsible_id, ARRAY['owner', 'facility_manager']) THEN
        RAISE EXCEPTION 'service_asset %: the responsible person must be an owner or facility manager', NEW.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER service_asset_guard BEFORE INSERT OR UPDATE ON service_asset
    FOR EACH ROW EXECUTE FUNCTION service_asset_guard();
"""

REQUEST = f"""
CREATE FUNCTION service_request_guard() RETURNS trigger AS $$
DECLARE
    fixed_new jsonb;
    fixed_old jsonb;
    decision text[] := ARRAY['status', 'decided_by_id', 'decided_by_name', 'decided_at', 'decision_note',
                             'row_version', 'updated_at'];
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'submitted' THEN
            RAISE EXCEPTION 'service_request %: a new request is undecided', NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM work_order w JOIN service_asset a ON a.id = w.asset_id
            WHERE w.id = NEW.source_order_id AND w.project_id = NEW.project_id AND w.asset_id = NEW.asset_id
              AND a.project_id = NEW.project_id AND w.assignee_id = NEW.requester_id
              AND w.status NOT IN ('completed', 'cancelled')
        ) OR NOT service_has_role(NEW.project_id, NEW.requester_id, ARRAY['technician']) THEN
            RAISE EXCEPTION 'service_request %: the requester must be working on an active order for this asset',
                NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        RETURN NEW;
    END IF;
    IF service_only_users_cleared(to_jsonb(NEW), to_jsonb(OLD), ARRAY['requester_id', 'decided_by_id']) THEN
        RETURN NEW;
    END IF;
    fixed_new := to_jsonb(NEW) - decision;
    fixed_old := to_jsonb(OLD) - decision;
    IF fixed_new <> fixed_old THEN
        RAISE EXCEPTION 'service_request %: a request cannot be rewritten', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF OLD.status NOT IN ('submitted', 'needs_clarification')
       OR (NEW.status = OLD.status) THEN
        RAISE EXCEPTION 'service_request %: no change from % to %', OLD.id, OLD.status, NEW.status
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.status IN ('accepted', 'answered', 'rejected')
       AND (NEW.decided_by_id IS NULL
            OR NOT service_has_role(NEW.project_id, NEW.decided_by_id, ARRAY['owner', 'facility_manager'])) THEN
        RAISE EXCEPTION 'service_request %: only an owner or facility manager decides', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER service_request_guard BEFORE INSERT OR UPDATE ON service_request
    FOR EACH ROW EXECUTE FUNCTION service_request_guard();

CREATE FUNCTION service_request_accepted_has_order() RETURNS trigger AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM service_request WHERE id = NEW.id AND status = 'accepted')
       AND NOT EXISTS (SELECT 1 FROM work_order WHERE request_id = NEW.id) THEN
        RAISE EXCEPTION 'service_request %: an accepted defect has a work order', NEW.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NULL;
END
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER service_request_accepted_has_order AFTER UPDATE ON service_request
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION service_request_accepted_has_order();
"""

WORK_ORDER = f"""
CREATE FUNCTION work_order_guard() RETURNS trigger AS $$
DECLARE
    reassigned boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'open' THEN
            RAISE EXCEPTION 'work_order %: a new order is open', NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM service_asset
                       WHERE id = NEW.asset_id AND project_id = NEW.project_id AND status <> 'retired') THEN
            RAISE EXCEPTION 'work_order %: needs a current asset of its project', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.request_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM service_request WHERE id = NEW.request_id AND project_id = NEW.project_id
            AND asset_id = NEW.asset_id AND kind = 'defect' AND status = 'accepted'
        ) THEN
            RAISE EXCEPTION 'work_order %: its request must be an accepted defect of the same asset', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        reassigned := NEW.assignee_id IS NOT NULL;
    ELSE
        IF service_only_users_cleared(to_jsonb(NEW), to_jsonb(OLD), ARRAY['assignee_id', 'created_by_id']) THEN
            RETURN NEW;
        END IF;
        IF (NEW.project_id, NEW.asset_id, NEW.request_id, NEW.number, NEW.kind, NEW.created_at, NEW.created_by_id)
           IS DISTINCT FROM
           (OLD.project_id, OLD.asset_id, OLD.request_id, OLD.number, OLD.kind, OLD.created_at, OLD.created_by_id)
        THEN
            RAISE EXCEPTION 'work_order %: project, asset, request, number, kind and creation cannot change', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF OLD.status IN ('completed', 'cancelled') THEN
            RAISE EXCEPTION 'work_order %: a % order is final', OLD.id, OLD.status USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF OLD.status = 'awaiting_review' AND NEW.status = OLD.status THEN
            RAISE EXCEPTION 'work_order %: it is under review', OLD.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.status <> OLD.status AND (OLD.status, NEW.status) NOT IN (
            ('open', 'in_progress'), ('open', 'cancelled'),
            ('in_progress', 'open'), ('in_progress', 'blocked'), ('in_progress', 'awaiting_review'),
            ('in_progress', 'completed'), ('in_progress', 'cancelled'),
            ('blocked', 'open'), ('blocked', 'in_progress'), ('blocked', 'cancelled'),
            ('awaiting_review', 'completed'), ('awaiting_review', 'in_progress'), ('awaiting_review', 'open')
        ) THEN
            RAISE EXCEPTION 'work_order %: no change from % to %', OLD.id, OLD.status, NEW.status
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        reassigned := NEW.assignee_id IS DISTINCT FROM OLD.assignee_id;
        IF reassigned AND NEW.status <> 'open' THEN
            RAISE EXCEPTION 'work_order %: a new assignee starts from an open order', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.status = 'open' AND OLD.status <> 'open' AND NOT reassigned AND NEW.assignee_id IS NOT NULL THEN
            RAISE EXCEPTION 'work_order %: it returns to open only with another assignee or none', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.status IN ('in_progress', 'blocked') AND OLD.status <> NEW.status AND NEW.assignee_id IS NULL THEN
            RAISE EXCEPTION 'work_order %: nobody is assigned', OLD.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF OLD.review_required AND NOT NEW.review_required AND (
            OLD.status <> 'open' OR EXISTS (SELECT 1 FROM completion_record WHERE work_order_id = OLD.id)
        ) THEN
            RAISE EXCEPTION 'work_order %: review cannot be switched off after the start', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.checklist IS DISTINCT FROM OLD.checklist AND OLD.status <> 'open' THEN
            RAISE EXCEPTION 'work_order %: the checklist is fixed once work has started', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF OLD.status = 'awaiting_review' AND EXISTS (
            SELECT 1 FROM completion_record WHERE work_order_id = OLD.id AND review = 'pending') THEN
            RAISE EXCEPTION 'work_order %: its submission is not decided', OLD.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.status = 'awaiting_review' AND NOT EXISTS (
            SELECT 1 FROM completion_record WHERE work_order_id = OLD.id AND review = 'pending') THEN
            RAISE EXCEPTION 'work_order %: nothing was submitted for review', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.status = 'completed' AND NOT EXISTS (
            SELECT 1 FROM completion_record WHERE work_order_id = OLD.id
            AND review = CASE WHEN NEW.review_required THEN 'approved' ELSE 'not_required' END) THEN
            RAISE EXCEPTION 'work_order %: it has no accepted completion record', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    END IF;
    IF reassigned AND NEW.assignee_id IS NOT NULL
       AND NOT service_has_role(NEW.project_id, NEW.assignee_id, ARRAY['technician']) THEN
        RAISE EXCEPTION 'work_order %: the assignee must be a technician of the project', NEW.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER work_order_guard BEFORE INSERT OR UPDATE ON work_order
    FOR EACH ROW EXECUTE FUNCTION work_order_guard();
"""

RECORD = f"""
CREATE FUNCTION completion_record_guard() RETURNS trigger AS $$
DECLARE
    w work_order%ROWTYPE;
    decision text[] := ARRAY['review', 'reviewed_by_id', 'reviewed_by_name', 'reviewed_at', 'review_note'];
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT * INTO w FROM work_order WHERE id = NEW.work_order_id;
        IF w.project_id IS DISTINCT FROM NEW.project_id OR w.status <> 'in_progress'
           OR NEW.performed_by_id IS DISTINCT FROM w.assignee_id THEN
            RAISE EXCEPTION 'completion_record %: needs an order in progress, performed by its assignee', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.review <> (CASE WHEN w.review_required THEN 'pending' ELSE 'not_required' END) THEN
            RAISE EXCEPTION 'completion_record %: the order decides whether it is reviewed', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        -- One day of slack: the service compares with the project's local date, this with UTC.
        IF NEW.performed_on > (NEW.submitted_at AT TIME ZONE 'UTC')::date + 1 THEN
            RAISE EXCEPTION 'completion_record %: performed in the future', NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        RETURN NEW;
    END IF;
    IF service_only_users_cleared(
        to_jsonb(NEW), to_jsonb(OLD), ARRAY['performed_by_id', 'submitted_by_id', 'reviewed_by_id']) THEN
        RETURN NEW;
    END IF;
    IF OLD.review <> 'pending' OR NEW.review NOT IN ('approved', 'rejected')
       OR to_jsonb(NEW) - decision <> to_jsonb(OLD) - decision THEN
        RAISE EXCEPTION 'completion_record %: a submitted record cannot be changed; add an amendment', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.reviewed_by_id IS NULL
       OR NOT service_has_role(NEW.project_id, NEW.reviewed_by_id, ARRAY['owner', 'facility_manager']) THEN
        RAISE EXCEPTION 'completion_record %: only an owner or facility manager reviews', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER completion_record_guard BEFORE INSERT OR UPDATE ON completion_record
    FOR EACH ROW EXECUTE FUNCTION completion_record_guard();

CREATE FUNCTION completion_record_matches_order() RETURNS trigger AS $$
DECLARE
    r_review text;
    w_status text;
BEGIN
    SELECT r.review, w.status INTO r_review, w_status
    FROM completion_record r JOIN work_order w ON w.id = r.work_order_id WHERE r.id = NEW.id;
    IF (r_review = 'pending' AND w_status <> 'awaiting_review')
       OR (r_review IN ('approved', 'not_required') AND w_status <> 'completed') THEN
        RAISE EXCEPTION 'completion_record %: a % record does not match a % order', NEW.id, r_review, w_status
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NULL;
END
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER completion_record_matches_order AFTER INSERT OR UPDATE ON completion_record
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION completion_record_matches_order();
"""

HISTORY = f"""
CREATE FUNCTION record_amendment_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF service_only_users_cleared(to_jsonb(NEW), to_jsonb(OLD), ARRAY['author_id']) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'record_amendment %: an amendment cannot be changed; add another one', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM completion_record WHERE id = NEW.record_id AND project_id = NEW.project_id
                   AND review IN ('approved', 'not_required')) THEN
        RAISE EXCEPTION 'record_amendment %: only accepted records of the same project are amended', NEW.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER record_amendment_guard BEFORE INSERT OR UPDATE ON record_amendment
    FOR EACH ROW EXECUTE FUNCTION record_amendment_guard();

CREATE FUNCTION service_event_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF service_only_users_cleared(to_jsonb(NEW), to_jsonb(OLD), ARRAY['actor_id']) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'service_event %: service history cannot be changed', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.project_id IS DISTINCT FROM COALESCE(
        (SELECT project_id FROM service_asset WHERE id = NEW.asset_id),
        (SELECT project_id FROM work_order WHERE id = NEW.work_order_id),
        (SELECT project_id FROM service_request WHERE id = NEW.request_id)
    ) THEN
        RAISE EXCEPTION 'service_event: its subject must belong to its project' USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER service_event_guard BEFORE INSERT OR UPDATE ON service_event
    FOR EACH ROW EXECUTE FUNCTION service_event_guard();
"""

TABLES = ("service_asset", "service_request", "work_order", "completion_record", "record_amendment", "service_event")

DELETE_GUARD = f"""
CREATE FUNCTION service_delete_only_with_project() RETURNS trigger AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM project WHERE id = OLD.project_id) THEN
        RAISE EXCEPTION '%: service records are deleted only together with their project', TG_TABLE_NAME
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NULL;
END
$$ LANGUAGE plpgsql;
""" + "".join(
    f"""
CREATE CONSTRAINT TRIGGER {table}_delete_guard AFTER DELETE ON {table}
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION service_delete_only_with_project();
"""
    for table in TABLES
)

# trigger: (table, function)
TRIGGERS = {
    "service_event_guard": "service_event",
    "record_amendment_guard": "record_amendment",
    "completion_record_matches_order": "completion_record",
    "completion_record_guard": "completion_record",
    "work_order_guard": "work_order",
    "service_request_accepted_has_order": "service_request",
    "service_request_guard": "service_request",
    "service_asset_guard": "service_asset",
}

BACKWARD = (
    [f"DROP TRIGGER {t}_delete_guard ON {t}" for t in TABLES]
    + ["DROP FUNCTION service_delete_only_with_project()"]
    + [sql for name, table in TRIGGERS.items() for sql in (f"DROP TRIGGER {name} ON {table}", f"DROP FUNCTION {name}()")]
    + [
        "DROP FUNCTION service_has_role(uuid, integer, text[])",
        "DROP FUNCTION service_only_users_cleared(jsonb, jsonb, text[])",
    ]
)


def refuse_while_in_use(apps, schema_editor):
    """Going back drops the service tables. Refuse while they hold anything, or while members have the new roles:
    otherwise the tables would be gone before projects.0007 gets to refuse."""
    assets = apps.get_model("service", "ServiceAsset").objects.count()
    members = apps.get_model("projects", "ProjectMembership").objects.filter(
        role__in=["facility_manager", "technician"]
    ).count()
    if assets or members:
        raise RuntimeError(
            f"Cannot remove service management: {assets} asset(s) and {members} member(s) with a service role exist. "
            "Restore a backup from before the upgrade, or remove the projects and roles that use it first."
        )


class Migration(migrations.Migration):
    dependencies = [("service", "0001_initial"), ("bim", "0004_same_model_references")]

    operations = [
        migrations.RunSQL([HELPERS, ASSET, REQUEST, WORK_ORDER, RECORD, HISTORY, DELETE_GUARD], BACKWARD),
        migrations.RunPython(migrations.RunPython.noop, refuse_while_in_use),  # last, so it runs first backwards
    ]
