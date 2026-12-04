"""AI policy on projects (v0.5.0, ADR-005).

- data_provenance: "private" (default) or "synthetic_demo" (set only by the demo seed, at creation).
- ai_mode: "disabled" (default) or "local" (the operator's local model server). Hosted inference is not part of
  v0.5.0, so no value allows it.

project (BEFORE UPDATE): data_provenance may change only from synthetic_demo to private (an upload or import
taints a demo project), never back.
"""

from django.conf import settings
from django.db import migrations, models

PROVENANCE_TRIGGER = """
CREATE FUNCTION project_provenance_one_way() RETURNS trigger AS $$
BEGIN
    IF NEW.data_provenance IS DISTINCT FROM OLD.data_provenance AND NEW.data_provenance <> 'private' THEN
        RAISE EXCEPTION 'project %: data provenance can only change to private', OLD.id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER project_provenance_one_way BEFORE UPDATE ON project
    FOR EACH ROW EXECUTE FUNCTION project_provenance_one_way();
"""

DROP = """
DROP TRIGGER IF EXISTS project_provenance_one_way ON project;
DROP FUNCTION IF EXISTS project_provenance_one_way();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0005_logistics_role"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="ai_mode",
            field=models.CharField(
                choices=[("disabled", "Disabled"), ("local", "Local")], default="disabled", max_length=16
            ),
        ),
        migrations.AddField(
            model_name="project",
            name="data_provenance",
            field=models.CharField(
                choices=[("private", "Private"), ("synthetic_demo", "Synthetic Demo")], default="private", max_length=16
            ),
        ),
        migrations.AddConstraint(
            model_name="project",
            constraint=models.CheckConstraint(
                condition=models.Q(("data_provenance__in", ["private", "synthetic_demo"])),
                name="project_provenance_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="project",
            constraint=models.CheckConstraint(
                condition=models.Q(("ai_mode__in", ["disabled", "local"])), name="project_ai_mode_valid"
            ),
        ),
        migrations.RunSQL(PROVENANCE_TRIGGER, DROP),
    ]
