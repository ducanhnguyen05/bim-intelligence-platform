"""PostgreSQL enforces that anchors and snapshots never mix models (v0.2.1).

- bim_object.first_version / last_seen_version must be versions of the anchor's own model (composite FKs to
  model_version (id, model_id), deferred, no ON DELETE action: Django handles deletion order).
- element_snapshot: a BEFORE INSERT trigger checks that the snapshot's version and its anchor belong to the
  same model and that the GlobalIds match. (Updates are already refused by 0002.)
"""

from django.db import migrations

CHECKS = {
    "anchors pointing to another model's first version": (
        "SELECT o.id FROM bim_object o JOIN model_version v ON v.id = o.first_version_id WHERE v.model_id <> o.model_id"
    ),
    "anchors pointing to another model's last seen version": (
        "SELECT o.id FROM bim_object o JOIN model_version v ON v.id = o.last_seen_version_id "
        "WHERE v.model_id <> o.model_id"
    ),
    "snapshots whose anchor belongs to another model or GlobalId": (
        "SELECT s.id FROM element_snapshot s JOIN bim_object o ON o.id = s.bim_object_id "
        "JOIN model_version v ON v.id = s.version_id WHERE o.model_id <> v.model_id OR o.global_id <> s.global_id"
    ),
}

TRIGGER = """
CREATE FUNCTION element_snapshot_same_model() RETURNS trigger AS $$
DECLARE
    consistent boolean;
BEGIN
    SELECT o.model_id = v.model_id AND o.global_id = NEW.global_id INTO consistent
    FROM bim_object o, model_version v
    WHERE o.id = NEW.bim_object_id AND v.id = NEW.version_id;
    IF consistent IS NOT TRUE THEN
        RAISE EXCEPTION 'element_snapshot %: its version and bim_object must belong to the same model and GlobalId',
            NEW.global_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER element_snapshot_same_model BEFORE INSERT ON element_snapshot
    FOR EACH ROW EXECUTE FUNCTION element_snapshot_same_model();
"""


def refuse_inconsistent_rows(apps, schema_editor):
    problems = []
    with schema_editor.connection.cursor() as c:
        for what, sql in CHECKS.items():
            c.execute(sql)
            ids = [str(r[0]) for r in c.fetchall()]
            if ids:
                problems.append(f"{len(ids)} {what}: {ids[:10]}")
    if problems:
        raise RuntimeError("Cannot add the same-model constraints: " + "; ".join(problems))


class Migration(migrations.Migration):
    dependencies = [("bim", "0003_identity_review"), ("projects", "0003_same_model_current_version")]

    operations = [
        migrations.RunPython(refuse_inconsistent_rows, migrations.RunPython.noop),
        migrations.RunSQL(
            [
                "ALTER TABLE bim_object ADD CONSTRAINT fk_first_version_same_model "
                "FOREIGN KEY (first_version_id, model_id) REFERENCES model_version (id, model_id) "
                "DEFERRABLE INITIALLY DEFERRED",
                "ALTER TABLE bim_object ADD CONSTRAINT fk_last_seen_version_same_model "
                "FOREIGN KEY (last_seen_version_id, model_id) REFERENCES model_version (id, model_id) "
                "DEFERRABLE INITIALLY DEFERRED",
                TRIGGER,
            ],
            [
                "DROP TRIGGER element_snapshot_same_model ON element_snapshot",
                "DROP FUNCTION element_snapshot_same_model()",
                "ALTER TABLE bim_object DROP CONSTRAINT fk_last_seen_version_same_model",
                "ALTER TABLE bim_object DROP CONSTRAINT fk_first_version_same_model",
            ],
        ),
    ]
