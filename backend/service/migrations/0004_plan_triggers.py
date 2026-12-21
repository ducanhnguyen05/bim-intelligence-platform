"""PostgreSQL guards for maintenance plans and confirmed locations (v0.6.0 CP2, ADR-006). They hold for every writer.

- Plans: on a current asset of their project when created; project, asset, number, kind, basis and creation never
  change; a retired plan is frozen; the default technician is a technician of the project when set. A retired asset
  has no plan that is not retired (checked at commit, so the service may retire them in either order).
- Orders from a plan: the plan is enabled, of the same project, asset and kind when the order is created; the plan and
  the occurrence date never change. (Uniqueness per plan and date, and "both or neither", are constraints in 0003.)
- Confirmed location: an asset's confirmed version only moves to a newer usable version of the same model that
  contains the element, while the element is present and its identity is not in question.
- History: a plan is a subject of `service_event` like the others; events stay append-only.
- Deletion: plans go only together with their project.
"""

from django.db import migrations

INTEGRITY = "integrity_constraint_violation"

PLAN = f"""
CREATE FUNCTION maintenance_plan_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF service_only_users_cleared(to_jsonb(NEW), to_jsonb(OLD), ARRAY['default_assignee_id', 'created_by_id']) THEN
            RETURN NEW;
        END IF;
        IF (NEW.project_id, NEW.asset_id, NEW.number, NEW.kind, NEW.basis, NEW.created_at, NEW.created_by_id)
           IS DISTINCT FROM
           (OLD.project_id, OLD.asset_id, OLD.number, OLD.kind, OLD.basis, OLD.created_at, OLD.created_by_id) THEN
            RAISE EXCEPTION 'maintenance_plan %: project, asset, number, kind, basis and creation cannot change', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF OLD.state = 'retired' THEN
            RAISE EXCEPTION 'maintenance_plan %: a retired plan cannot be changed', OLD.id USING ERRCODE = '{INTEGRITY}';
        END IF;
    ELSE
        IF NEW.state <> 'enabled' THEN
            RAISE EXCEPTION 'maintenance_plan %: a new plan is enabled', NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM service_asset
                       WHERE id = NEW.asset_id AND project_id = NEW.project_id AND status <> 'retired') THEN
            RAISE EXCEPTION 'maintenance_plan %: needs a current asset of its project', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    END IF;
    IF NEW.state <> 'retired' AND EXISTS (SELECT 1 FROM service_asset WHERE id = NEW.asset_id AND status = 'retired') THEN
        RAISE EXCEPTION 'maintenance_plan %: the asset is retired', NEW.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.default_assignee_id IS NOT NULL
       AND (TG_OP = 'INSERT' OR NEW.default_assignee_id IS DISTINCT FROM OLD.default_assignee_id)
       AND NOT service_has_role(NEW.project_id, NEW.default_assignee_id, ARRAY['technician']) THEN
        RAISE EXCEPTION 'maintenance_plan %: the default assignee must be a technician of the project', NEW.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER maintenance_plan_guard BEFORE INSERT OR UPDATE ON maintenance_plan
    FOR EACH ROW EXECUTE FUNCTION maintenance_plan_guard();

CREATE FUNCTION service_asset_retired_plans() RETURNS trigger AS $$
BEGIN
    IF NEW.status = 'retired' AND EXISTS (
        SELECT 1 FROM maintenance_plan WHERE asset_id = NEW.id AND state <> 'retired') THEN
        RAISE EXCEPTION 'service_asset %: retire its maintenance plans too', NEW.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NULL;
END
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER service_asset_retired_plans AFTER UPDATE ON service_asset
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION service_asset_retired_plans();
"""

ORDER = f"""
CREATE FUNCTION work_order_plan_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.plan_id, NEW.occurrence_date) IS DISTINCT FROM (OLD.plan_id, OLD.occurrence_date) THEN
            RAISE EXCEPTION 'work_order %: its plan and occurrence cannot change', OLD.id USING ERRCODE = '{INTEGRITY}';
        END IF;
    ELSIF NEW.plan_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM maintenance_plan WHERE id = NEW.plan_id AND project_id = NEW.project_id
        AND asset_id = NEW.asset_id AND kind = NEW.kind AND state = 'enabled'
    ) THEN
        RAISE EXCEPTION 'work_order %: its plan must be an enabled plan of the same asset and kind', NEW.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER work_order_plan_guard BEFORE INSERT OR UPDATE ON work_order
    FOR EACH ROW EXECUTE FUNCTION work_order_plan_guard();
"""

LOCATION = f"""
CREATE FUNCTION service_asset_location_guard() RETURNS trigger AS $$
BEGIN
    IF NEW.confirmed_version_id IS DISTINCT FROM OLD.confirmed_version_id AND NOT EXISTS (
        SELECT 1 FROM model_version n
        JOIN model_version o ON o.id = OLD.confirmed_version_id AND o.model_id = n.model_id
        JOIN bim_object b ON b.id = NEW.bim_object_id AND b.model_id = n.model_id
        WHERE n.id = NEW.confirmed_version_id AND n.number > o.number
          AND n.status IN ('ready', 'ready_with_warnings')
          AND b.status = 'active' AND NOT b.needs_review
          AND EXISTS (SELECT 1 FROM element_snapshot s WHERE s.version_id = n.id AND s.bim_object_id = b.id)
    ) THEN
        RAISE EXCEPTION 'service_asset %: a location is confirmed only in a newer usable version that contains the '
            'element, while its identity is not in question', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER service_asset_location_guard BEFORE UPDATE OF confirmed_version_id ON service_asset
    FOR EACH ROW EXECUTE FUNCTION service_asset_location_guard();
"""

EVENT_BODY = """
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
        (SELECT project_id FROM service_request WHERE id = NEW.request_id){plan}
    ) THEN
        RAISE EXCEPTION 'service_event: its subject must belong to its project' USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
"""


def event_guard(with_plan: bool) -> str:
    plan = ",\n        (SELECT project_id FROM maintenance_plan WHERE id = NEW.plan_id)" if with_plan else ""
    body = EVENT_BODY.replace("{INTEGRITY}", INTEGRITY).replace("{plan}", plan)
    return f"CREATE OR REPLACE FUNCTION service_event_guard() RETURNS trigger AS $${body}$$ LANGUAGE plpgsql;"


DELETE_GUARD = """
CREATE CONSTRAINT TRIGGER maintenance_plan_delete_guard AFTER DELETE ON maintenance_plan
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION service_delete_only_with_project();
"""

BACKWARD = [
    "DROP TRIGGER maintenance_plan_delete_guard ON maintenance_plan",
    event_guard(with_plan=False),
    "DROP TRIGGER service_asset_location_guard ON service_asset",
    "DROP FUNCTION service_asset_location_guard()",
    "DROP TRIGGER work_order_plan_guard ON work_order",
    "DROP FUNCTION work_order_plan_guard()",
    "DROP TRIGGER service_asset_retired_plans ON service_asset",
    "DROP FUNCTION service_asset_retired_plans()",
    "DROP TRIGGER maintenance_plan_guard ON maintenance_plan",
    "DROP FUNCTION maintenance_plan_guard()",
]


def refuse_while_in_use(apps, schema_editor):
    """Going back drops the plans and the plan links of work orders. Refuse while any plan, or any event without a
    person (the scheduler's), exists: their history would be lost."""
    plans = apps.get_model("service", "MaintenancePlan").objects.count()
    system = apps.get_model("service", "ServiceEvent").objects.exclude(operation="").count()
    if plans or system:
        raise RuntimeError(
            f"Cannot remove maintenance plans: {plans} plan(s) and {system} scheduler event(s) exist. "
            "Restore a backup from before the upgrade instead."
        )


class Migration(migrations.Migration):
    dependencies = [("service", "0003_maintenance_plans")]

    operations = [
        migrations.RunSQL([PLAN, ORDER, LOCATION, event_guard(with_plan=True), DELETE_GUARD], BACKWARD),
        migrations.RunPython(migrations.RunPython.noop, refuse_while_in_use),  # last, so it runs first backwards
    ]
