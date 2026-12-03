"""PostgreSQL guards for Excel imports (v0.4.0, ADR-004), in the style of migration 0002.

- An import's project, file digest and normalized rows never change. Only a preview changes status (to applied,
  rejected or expired); after that the row is final, except Django clearing created_by/applied_by when an account
  is deleted.
- A delivery or ledger row that names its source import must be in the import's project.
- Import rows are deleted only together with their project (the deferred guard of migration 0002).
"""

from django.db import migrations

INTEGRITY = "integrity_constraint_violation"

FORWARD = f"""
CREATE FUNCTION material_import_guard() RETURNS trigger AS $$
BEGIN
    IF NEW.project_id <> OLD.project_id OR NEW.file_sha256 <> OLD.file_sha256 OR NEW.rows <> OLD.rows
       OR NEW.digest <> OLD.digest THEN
        RAISE EXCEPTION 'material_import %: the project, file and rows cannot change', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF OLD.status <> 'preview'
       AND to_jsonb(NEW) - 'created_by_id' - 'applied_by_id' <> to_jsonb(OLD) - 'created_by_id' - 'applied_by_id' THEN
        RAISE EXCEPTION 'material_import %: a % import is final', OLD.id, OLD.status USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER material_import_guard BEFORE UPDATE ON material_import
    FOR EACH ROW EXECUTE FUNCTION material_import_guard();

CREATE FUNCTION logistics_source_import_check() RETURNS trigger AS $$
BEGIN
    IF NEW.source_import_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM material_import WHERE id = NEW.source_import_id AND project_id = NEW.project_id
    ) THEN
        RAISE EXCEPTION '%: the source import must belong to the same project', TG_TABLE_NAME
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.source_import_id IS DISTINCT FROM OLD.source_import_id THEN
        RAISE EXCEPTION '%: the source import cannot change', TG_TABLE_NAME USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER delivery_source_import BEFORE INSERT OR UPDATE ON delivery
    FOR EACH ROW EXECUTE FUNCTION logistics_source_import_check();
CREATE TRIGGER inventory_txn_source_import BEFORE INSERT ON inventory_txn
    FOR EACH ROW EXECUTE FUNCTION logistics_source_import_check();

CREATE CONSTRAINT TRIGGER material_import_delete_guard AFTER DELETE ON material_import
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION logistics_delete_only_with_project();
"""

BACKWARD = [
    "DROP TRIGGER material_import_delete_guard ON material_import",
    "DROP TRIGGER inventory_txn_source_import ON inventory_txn",
    "DROP TRIGGER delivery_source_import ON delivery",
    "DROP FUNCTION logistics_source_import_check()",
    "DROP TRIGGER material_import_guard ON material_import",
    "DROP FUNCTION material_import_guard()",
]


class Migration(migrations.Migration):
    dependencies = [("logistics", "0003_material_import")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
