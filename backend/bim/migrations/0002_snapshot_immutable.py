"""Element snapshots are IFC-derived and immutable: reject any UPDATE at the database level.

Inserts (ingestion) and deletes (removing a version or project) stay allowed.
"""

from django.db import migrations

FORWARD = """
CREATE FUNCTION element_snapshot_forbid_update() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'element_snapshot rows are immutable (IFC-derived data); insert a new model version instead'
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER element_snapshot_no_update
    BEFORE UPDATE ON element_snapshot
    FOR EACH ROW EXECUTE FUNCTION element_snapshot_forbid_update();
"""

REVERSE = """
DROP TRIGGER IF EXISTS element_snapshot_no_update ON element_snapshot;
DROP FUNCTION IF EXISTS element_snapshot_forbid_update();
"""


class Migration(migrations.Migration):
    dependencies = [("bim", "0001_initial")]

    operations = [migrations.RunSQL(FORWARD, REVERSE)]
