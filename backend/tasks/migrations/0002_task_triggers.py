"""PostgreSQL guards for tasks and their history (v0.3.0, ADR-003).

task (BEFORE INSERT OR UPDATE):
- on insert, the element must belong to a model of the task's project, and the creation version to that model;
- project_id, bim_object_id and created_on_version_id never change;
- a newly set assignee must be a worker of the task's project.

task_event (BEFORE UPDATE): history is append-only. The one update allowed is Django setting actor_id to NULL
when the actor's account is deleted; actor_name keeps the name. Rows are deleted only with their task.
"""

from django.db import migrations

TASK_TRIGGER = """
CREATE FUNCTION task_consistency() RETURNS trigger AS $$
DECLARE
    consistent boolean;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.project_id <> OLD.project_id OR NEW.bim_object_id <> OLD.bim_object_id
           OR NEW.created_on_version_id <> OLD.created_on_version_id THEN
            RAISE EXCEPTION 'task %: project, element and creation version cannot change', OLD.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    ELSE
        SELECT m.project_id = NEW.project_id AND v.model_id = o.model_id INTO consistent
        FROM bim_object o JOIN ifc_model m ON m.id = o.model_id, model_version v
        WHERE o.id = NEW.bim_object_id AND v.id = NEW.created_on_version_id;
        IF consistent IS NOT TRUE THEN
            RAISE EXCEPTION 'task %: its element and creation version must belong to one model of its project', NEW.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    END IF;
    IF NEW.assignee_id IS NOT NULL AND (TG_OP = 'INSERT' OR NEW.assignee_id IS DISTINCT FROM OLD.assignee_id) THEN
        IF NOT EXISTS (
            SELECT 1 FROM project_membership
            WHERE project_id = NEW.project_id AND user_id = NEW.assignee_id AND role = 'worker'
        ) THEN
            RAISE EXCEPTION 'task %: the assignee must be a worker of the project', NEW.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER task_consistency BEFORE INSERT OR UPDATE ON task
    FOR EACH ROW EXECUTE FUNCTION task_consistency();
"""

EVENT_TRIGGER = """
CREATE FUNCTION task_event_append_only() RETURNS trigger AS $$
BEGIN
    IF NEW.actor_id IS NULL AND OLD.actor_id IS NOT NULL
       AND (NEW.id, NEW.task_id, NEW.actor_name, NEW.at, NEW.kind, NEW.changes, NEW.comment)
           IS NOT DISTINCT FROM (OLD.id, OLD.task_id, OLD.actor_name, OLD.at, OLD.kind, OLD.changes, OLD.comment) THEN
        RETURN NEW;  -- the actor's account was deleted
    END IF;
    RAISE EXCEPTION 'task_event %: task history cannot be changed', OLD.id
        USING ERRCODE = 'integrity_constraint_violation';
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER task_event_append_only BEFORE UPDATE ON task_event
    FOR EACH ROW EXECUTE FUNCTION task_event_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [("tasks", "0001_initial")]

    operations = [
        migrations.RunSQL(
            [TASK_TRIGGER, EVENT_TRIGGER],
            [
                "DROP TRIGGER task_event_append_only ON task_event",
                "DROP FUNCTION task_event_append_only()",
                "DROP TRIGGER task_consistency ON task",
                "DROP FUNCTION task_consistency()",
            ],
        ),
    ]
