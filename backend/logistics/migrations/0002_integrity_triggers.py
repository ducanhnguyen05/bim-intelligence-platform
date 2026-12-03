"""PostgreSQL guards for logistics (v0.4.0, ADR-004). They hold for every writer, including direct SQL.

- Same project: every row refers only to rows of its own project; a ledger row's requirement or delivery line is
  for the same material as the row itself.
- Immutable references: project, task, material, delivery and supplier links never change; neither does a
  delivery line's ordered quantity, nor a material's unit once anything refers to the material.
- Whole pieces: quantities of materials counted in `pcs` are whole numbers.
- The ledger is the source of truth:
  - inserting an inventory_txn row applies its deltas to stock_balance, the requirement (reserved, issued) and the
    delivery line (received), in the same statement;
  - those counters start at zero and change only from inside that trigger (pg_trigger_depth() > 1), never by a
    direct UPDATE;
  - the CHECK constraints on them (migration 0001) refuse negative stock, over-reservation, over-issue and
    over-receipt.
- History: inventory_txn rows cannot be updated, except Django setting actor_id to NULL when the actor's account
  is deleted (actor_name keeps the name).
- Deletion: logistics rows can be deleted only together with their project. A deferred constraint trigger checks
  at commit that the project of every deleted row is gone too, so deleting a project (which deletes its rows and
  then the project, in one transaction) keeps working, and any other delete is rolled back.
- Archived materials cannot get new requirements or delivery lines; a task marked "no materials needed" cannot
  get an active requirement, and the mark cannot be set while it has one.
"""

from django.db import migrations

INTEGRITY = "integrity_constraint_violation"

HELPERS = """
CREATE FUNCTION logistics_whole(unit text, qty numeric) RETURNS boolean AS $$
    SELECT unit IS DISTINCT FROM 'pcs' OR qty = trunc(qty)
$$ LANGUAGE sql IMMUTABLE;
"""

MATERIAL = f"""
CREATE FUNCTION material_guard() RETURNS trigger AS $$
BEGIN
    IF NEW.project_id <> OLD.project_id THEN
        RAISE EXCEPTION 'material %: the project cannot change', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.unit <> OLD.unit AND (
        EXISTS (SELECT 1 FROM task_material_requirement WHERE material_id = OLD.id)
        OR EXISTS (SELECT 1 FROM delivery_line WHERE material_id = OLD.id)
        OR EXISTS (SELECT 1 FROM inventory_txn WHERE material_id = OLD.id)
    ) THEN
        RAISE EXCEPTION 'material %: the unit cannot change once the material is in use', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER material_guard BEFORE UPDATE ON material FOR EACH ROW EXECUTE FUNCTION material_guard();

CREATE FUNCTION material_balance_row() RETURNS trigger AS $$
BEGIN
    INSERT INTO stock_balance (material_id, project_id, on_hand, reserved, issued)
    VALUES (NEW.id, NEW.project_id, 0, 0, 0);
    RETURN NULL;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER material_balance_row AFTER INSERT ON material
    FOR EACH ROW EXECUTE FUNCTION material_balance_row();
"""

STOCK_BALANCE = f"""
CREATE FUNCTION stock_balance_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.on_hand <> 0 OR NEW.reserved <> 0 OR NEW.issued <> 0 THEN
            RAISE EXCEPTION 'stock_balance %: a balance starts at zero; stock changes only through the ledger',
                NEW.material_id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM material WHERE id = NEW.material_id AND project_id = NEW.project_id) THEN
            RAISE EXCEPTION 'stock_balance %: must belong to its material''s project', NEW.material_id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    ELSE
        IF NEW.material_id <> OLD.material_id OR NEW.project_id <> OLD.project_id THEN
            RAISE EXCEPTION 'stock_balance %: the material and project cannot change', OLD.material_id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF (NEW.on_hand, NEW.reserved, NEW.issued) IS DISTINCT FROM (OLD.on_hand, OLD.reserved, OLD.issued)
           AND pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'stock_balance %: stock changes only through the inventory ledger', OLD.material_id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER stock_balance_guard BEFORE INSERT OR UPDATE ON stock_balance
    FOR EACH ROW EXECUTE FUNCTION stock_balance_guard();
"""

SUPPLIER_AND_DELIVERY = f"""
CREATE FUNCTION supplier_guard() RETURNS trigger AS $$
BEGIN
    IF NEW.project_id <> OLD.project_id THEN
        RAISE EXCEPTION 'supplier %: the project cannot change', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER supplier_guard BEFORE UPDATE ON supplier FOR EACH ROW EXECUTE FUNCTION supplier_guard();

CREATE FUNCTION delivery_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND (NEW.project_id <> OLD.project_id OR NEW.supplier_id <> OLD.supplier_id) THEN
        RAISE EXCEPTION 'delivery %: the project and supplier cannot change', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM supplier WHERE id = NEW.supplier_id AND project_id = NEW.project_id) THEN
        RAISE EXCEPTION 'delivery %: the supplier must belong to the delivery''s project', NEW.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER delivery_guard BEFORE INSERT OR UPDATE ON delivery FOR EACH ROW EXECUTE FUNCTION delivery_guard();

CREATE FUNCTION delivery_line_guard() RETURNS trigger AS $$
DECLARE
    d_project uuid;
    m_project uuid;
    m_unit text;
    m_archived timestamptz;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.received_quantity <> 0 THEN
            RAISE EXCEPTION 'delivery_line %: nothing is received yet; receipts go through the ledger', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        SELECT project_id INTO d_project FROM delivery WHERE id = NEW.delivery_id;
        SELECT project_id, unit, archived_at INTO m_project, m_unit, m_archived FROM material
        WHERE id = NEW.material_id;
        IF d_project IS DISTINCT FROM NEW.project_id OR m_project IS DISTINCT FROM NEW.project_id THEN
            RAISE EXCEPTION 'delivery_line %: its delivery and material must belong to its project', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF m_archived IS NOT NULL THEN
            RAISE EXCEPTION 'delivery_line %: the material is archived', NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NOT logistics_whole(m_unit, NEW.ordered_quantity) THEN
            RAISE EXCEPTION 'delivery_line %: pieces are counted in whole numbers', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    ELSE
        IF NEW.project_id <> OLD.project_id OR NEW.delivery_id <> OLD.delivery_id
           OR NEW.material_id <> OLD.material_id OR NEW.ordered_quantity <> OLD.ordered_quantity THEN
            RAISE EXCEPTION 'delivery_line %: project, delivery, material and ordered quantity cannot change', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.received_quantity IS DISTINCT FROM OLD.received_quantity AND pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'delivery_line %: received quantities change only through the inventory ledger', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER delivery_line_guard BEFORE INSERT OR UPDATE ON delivery_line
    FOR EACH ROW EXECUTE FUNCTION delivery_line_guard();
"""

REQUIREMENT = f"""
CREATE FUNCTION requirement_guard() RETURNS trigger AS $$
DECLARE
    t_project uuid;
    t_no_materials boolean;
    m_project uuid;
    m_unit text;
    m_archived timestamptz;
BEGIN
    SELECT project_id, unit, archived_at INTO m_project, m_unit, m_archived FROM material WHERE id = NEW.material_id;
    IF TG_OP = 'INSERT' THEN
        IF NEW.reserved_quantity <> 0 OR NEW.issued_quantity <> 0 THEN
            RAISE EXCEPTION 'requirement %: starts with nothing reserved or issued; stock moves through the ledger',
                NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        SELECT project_id, materials_not_required INTO t_project, t_no_materials FROM task WHERE id = NEW.task_id;
        IF t_project IS DISTINCT FROM NEW.project_id OR m_project IS DISTINCT FROM NEW.project_id THEN
            RAISE EXCEPTION 'requirement %: its task and material must belong to its project', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF m_archived IS NOT NULL THEN
            RAISE EXCEPTION 'requirement %: the material is archived', NEW.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.status <> 'cancelled' AND t_no_materials THEN
            RAISE EXCEPTION 'requirement %: the task is marked as needing no materials', NEW.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    ELSE
        IF NEW.project_id <> OLD.project_id OR NEW.task_id <> OLD.task_id OR NEW.material_id <> OLD.material_id THEN
            RAISE EXCEPTION 'requirement %: project, task and material cannot change', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF (NEW.reserved_quantity, NEW.issued_quantity) IS DISTINCT FROM (OLD.reserved_quantity, OLD.issued_quantity)
           AND pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'requirement %: reserved and issued quantities change only through the inventory ledger',
                OLD.id USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF OLD.status = 'cancelled' AND NEW.status <> 'cancelled' THEN
            RAISE EXCEPTION 'requirement %: a cancelled requirement stays cancelled', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
    END IF;
    IF NOT logistics_whole(m_unit, NEW.required_quantity) THEN
        RAISE EXCEPTION 'requirement %: pieces are counted in whole numbers', NEW.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER requirement_guard BEFORE INSERT OR UPDATE ON task_material_requirement
    FOR EACH ROW EXECUTE FUNCTION requirement_guard();

CREATE FUNCTION task_materials_flag() RETURNS trigger AS $$
BEGIN
    IF NEW.materials_not_required AND NOT OLD.materials_not_required AND EXISTS (
        SELECT 1 FROM task_material_requirement WHERE task_id = NEW.id AND status <> 'cancelled'
    ) THEN
        RAISE EXCEPTION 'task %: it has active material requirements', NEW.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER task_materials_flag BEFORE UPDATE OF materials_not_required ON task
    FOR EACH ROW EXECUTE FUNCTION task_materials_flag();
"""

LEDGER = f"""
CREATE FUNCTION inventory_txn_check() RETURNS trigger AS $$
DECLARE
    m_project uuid;
    m_unit text;
BEGIN
    SELECT project_id, unit INTO m_project, m_unit FROM material WHERE id = NEW.material_id;
    IF m_project IS DISTINCT FROM NEW.project_id THEN
        RAISE EXCEPTION 'inventory_txn: the material must belong to the row''s project'
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.requirement_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM task_material_requirement
        WHERE id = NEW.requirement_id AND project_id = NEW.project_id AND material_id = NEW.material_id
    ) THEN
        RAISE EXCEPTION 'inventory_txn: the requirement must be for the same material and project'
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.delivery_line_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM delivery_line
        WHERE id = NEW.delivery_line_id AND project_id = NEW.project_id AND material_id = NEW.material_id
    ) THEN
        RAISE EXCEPTION 'inventory_txn: the delivery line must be for the same material and project'
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NOT (logistics_whole(m_unit, NEW.on_hand_delta) AND logistics_whole(m_unit, NEW.reserved_delta)
            AND logistics_whole(m_unit, NEW.issued_delta)) THEN
        RAISE EXCEPTION 'inventory_txn: pieces are counted in whole numbers' USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.kind = 'opening' AND EXISTS (SELECT 1 FROM inventory_txn WHERE material_id = NEW.material_id) THEN
        RAISE EXCEPTION 'inventory_txn: opening stock only for a material without stock history'
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER inventory_txn_check BEFORE INSERT ON inventory_txn
    FOR EACH ROW EXECUTE FUNCTION inventory_txn_check();

CREATE FUNCTION inventory_txn_apply() RETURNS trigger AS $$
BEGIN
    UPDATE stock_balance
    SET on_hand = on_hand + NEW.on_hand_delta,
        reserved = reserved + NEW.reserved_delta,
        issued = issued + NEW.issued_delta
    WHERE material_id = NEW.material_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'inventory_txn %: the material has no stock balance', NEW.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.requirement_id IS NOT NULL THEN
        UPDATE task_material_requirement
        SET reserved_quantity = reserved_quantity + NEW.reserved_delta,
            issued_quantity = issued_quantity + NEW.issued_delta
        WHERE id = NEW.requirement_id;
    END IF;
    IF NEW.delivery_line_id IS NOT NULL THEN
        UPDATE delivery_line
        SET received_quantity = received_quantity + NEW.on_hand_delta,
            last_received_at = CASE WHEN NEW.kind = 'receipt' THEN NEW.at ELSE last_received_at END
        WHERE id = NEW.delivery_line_id;
    END IF;
    RETURN NULL;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER inventory_txn_apply AFTER INSERT ON inventory_txn
    FOR EACH ROW EXECUTE FUNCTION inventory_txn_apply();

CREATE FUNCTION inventory_txn_append_only() RETURNS trigger AS $$
BEGIN
    IF NEW.actor_id IS NULL AND OLD.actor_id IS NOT NULL
       AND to_jsonb(NEW) - 'actor_id' = to_jsonb(OLD) - 'actor_id' THEN
        RETURN NEW;  -- the actor's account was deleted
    END IF;
    RAISE EXCEPTION 'inventory_txn %: the stock ledger cannot be changed; record a correction instead', OLD.id
        USING ERRCODE = '{INTEGRITY}';
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER inventory_txn_append_only BEFORE UPDATE ON inventory_txn
    FOR EACH ROW EXECUTE FUNCTION inventory_txn_append_only();
"""

GUARDED_TABLES = (
    "material",
    "stock_balance",
    "supplier",
    "delivery",
    "delivery_line",
    "task_material_requirement",
    "inventory_txn",
)

DELETE_GUARD = f"""
CREATE FUNCTION logistics_delete_only_with_project() RETURNS trigger AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM project WHERE id = OLD.project_id) THEN
        RAISE EXCEPTION '%: logistics records are deleted only together with their project', TG_TABLE_NAME
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NULL;
END
$$ LANGUAGE plpgsql;
""" + "".join(
    f"""
CREATE CONSTRAINT TRIGGER {table}_delete_guard AFTER DELETE ON {table}
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION logistics_delete_only_with_project();
"""
    for table in GUARDED_TABLES
)

FORWARD = [HELPERS, MATERIAL, STOCK_BALANCE, SUPPLIER_AND_DELIVERY, REQUIREMENT, LEDGER, DELETE_GUARD]

BACKWARD = (
    [f"DROP TRIGGER {table}_delete_guard ON {table}" for table in GUARDED_TABLES]
    + [
        "DROP FUNCTION logistics_delete_only_with_project()",
        "DROP TRIGGER inventory_txn_append_only ON inventory_txn",
        "DROP FUNCTION inventory_txn_append_only()",
        "DROP TRIGGER inventory_txn_apply ON inventory_txn",
        "DROP FUNCTION inventory_txn_apply()",
        "DROP TRIGGER inventory_txn_check ON inventory_txn",
        "DROP FUNCTION inventory_txn_check()",
        "DROP TRIGGER task_materials_flag ON task",
        "DROP FUNCTION task_materials_flag()",
        "DROP TRIGGER requirement_guard ON task_material_requirement",
        "DROP FUNCTION requirement_guard()",
        "DROP TRIGGER delivery_line_guard ON delivery_line",
        "DROP FUNCTION delivery_line_guard()",
        "DROP TRIGGER delivery_guard ON delivery",
        "DROP FUNCTION delivery_guard()",
        "DROP TRIGGER supplier_guard ON supplier",
        "DROP FUNCTION supplier_guard()",
        "DROP TRIGGER stock_balance_guard ON stock_balance",
        "DROP FUNCTION stock_balance_guard()",
        "DROP TRIGGER material_balance_row ON material",
        "DROP FUNCTION material_balance_row()",
        "DROP TRIGGER material_guard ON material",
        "DROP FUNCTION material_guard()",
        "DROP FUNCTION logistics_whole(text, numeric)",
    ]
)


class Migration(migrations.Migration):
    dependencies = [("logistics", "0001_initial"), ("tasks", "0003_materials_not_required")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
