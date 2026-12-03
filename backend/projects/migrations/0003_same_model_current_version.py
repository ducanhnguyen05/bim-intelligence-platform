"""PostgreSQL enforces that a model's current version belongs to that model (v0.2.1).

Django has no composite foreign keys, so this is SQL: model_version gets UNIQUE (id, model_id) and
ifc_model (current_version_id, id) references it. Deferred, with no ON DELETE action: Django itself clears
current_version before deleting versions (SET_NULL), and checks run at commit.
"""

from django.db import migrations


def refuse_inconsistent_rows(apps, schema_editor):
    with schema_editor.connection.cursor() as c:
        c.execute(
            "SELECT m.id FROM ifc_model m JOIN model_version v ON v.id = m.current_version_id WHERE v.model_id <> m.id"
        )
        bad = [str(r[0]) for r in c.fetchall()]
    if bad:
        raise RuntimeError(
            f"{len(bad)} model(s) point to another model's version as current_version: {bad[:10]}. "
            "Fix them (e.g. UPDATE ifc_model SET current_version_id = NULL WHERE id IN (...)) and migrate again."
        )


class Migration(migrations.Migration):
    dependencies = [("projects", "0002_version_claim_token")]

    operations = [
        migrations.RunPython(refuse_inconsistent_rows, migrations.RunPython.noop),
        migrations.RunSQL(
            [
                "ALTER TABLE model_version ADD CONSTRAINT uniq_version_id_model UNIQUE (id, model_id)",
                "ALTER TABLE ifc_model ADD CONSTRAINT fk_current_version_same_model "
                "FOREIGN KEY (current_version_id, id) REFERENCES model_version (id, model_id) "
                "DEFERRABLE INITIALLY DEFERRED",
            ],
            [
                "ALTER TABLE ifc_model DROP CONSTRAINT fk_current_version_same_model",
                "ALTER TABLE model_version DROP CONSTRAINT uniq_version_id_model",
            ],
        ),
    ]
