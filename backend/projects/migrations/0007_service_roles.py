"""Two project roles for service management (v0.6.0, ADR-006): facility_manager and technician.

Only the list of allowed values grows; no membership changes. The reverse narrows the list again and refuses while
anyone still has one of the new roles: their access must be decided by a person, never mapped to another role.
"""

from django.db import migrations, models

OLD = ["owner", "manager", "worker", "viewer", "logistics"]
NEW = [*OLD, "facility_manager", "technician"]
LABELS = {"owner": "Owner", "manager": "Manager", "worker": "Worker", "viewer": "Viewer", "logistics": "Logistics",
          "facility_manager": "Facility Manager", "technician": "Service Technician"}


def refuse_while_in_use(apps, schema_editor):
    n = apps.get_model("projects", "ProjectMembership").objects.filter(
        role__in=["facility_manager", "technician"]
    ).count()
    if n:
        raise RuntimeError(
            f"Cannot remove the service roles: {n} project membership(s) still use facility_manager or technician. "
            "Change or remove those members first."
        )


class Migration(migrations.Migration):
    dependencies = [("projects", "0006_ai_policy")]

    operations = [
        migrations.RemoveConstraint(model_name="projectmembership", name="membership_role_valid"),
        migrations.AlterField(
            model_name="projectmembership",
            name="role",
            field=models.CharField(choices=[(r, LABELS[r]) for r in NEW], max_length=16),
        ),
        migrations.AddConstraint(
            model_name="projectmembership",
            constraint=models.CheckConstraint(condition=models.Q(role__in=NEW), name="membership_role_valid"),
        ),
        # Last, so it runs first when migrating backwards.
        migrations.RunPython(migrations.RunPython.noop, refuse_while_in_use),
    ]
