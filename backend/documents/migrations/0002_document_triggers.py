"""PostgreSQL guards and the search column for operational documents (v0.6.0 CP3.1, ADR-007).

They hold for every writer, including direct SQL:

- Same project: a revision's document and bytes, a link's document and target, an event's subject, an asset's
  equipment type and warranty source all belong to one project.
- Nothing is deleted (CP3-D10): blobs, documents, revisions, pages, links and events. Deleting a project that has
  documents fails (the foreign keys are PROTECT); the API answers 409.
- A revision's bytes and identity never change. Its own metadata changes only while it is a draft. The record of what
  it was accepted for (`accepted_scope`) is written once, on publication, and never changes. Its page count is set
  once. Extraction results change only before publication.
- Review states follow the matrix below. At commit, a document's current revision is one of its own revisions and is
  published, and every published revision is its document's current one.
- Pages are written only by a running extraction of an unpublished revision, within the page count, and never change.
- Links change only by being removed (once). Events are append-only.
- Search: `document_page.tsv` is computed by PostgreSQL from the page's text and codes, with the `simple`, `finnish`
  and `english` configurations (no extension). Long text is cut at the tsvector limits by PostgreSQL itself only after
  the extraction limits (documents/extraction.py) have already refused oversized pages.

The one change allowed on otherwise frozen rows is Django setting a user reference to NULL when the account is
deleted (service_only_users_cleared, migration service 0002); the *_name columns keep the name.
"""

from django.db import migrations

INTEGRITY = "integrity_constraint_violation"

SEARCH = """
CREATE FUNCTION document_page_tsv(body text, codes text) RETURNS tsvector AS $$
    SELECT setweight(to_tsvector('simple'::regconfig, coalesce(codes, '')), 'A')
        || setweight(to_tsvector('simple'::regconfig, coalesce(body, '')), 'B')
        || to_tsvector('finnish'::regconfig, coalesce(body, ''))
        || to_tsvector('english'::regconfig, coalesce(body, ''))
$$ LANGUAGE sql IMMUTABLE PARALLEL SAFE;

ALTER TABLE document_page ADD COLUMN tsv tsvector GENERATED ALWAYS AS (document_page_tsv(text, codes)) STORED;
CREATE INDEX idx_document_page_tsv ON document_page USING gin (tsv);
"""

NO_DELETE = f"""
CREATE FUNCTION document_no_delete() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '%: documents keep their history; rows are never deleted (CP3-D10)', TG_TABLE_NAME
        USING ERRCODE = '{INTEGRITY}';
END;
$$ LANGUAGE plpgsql;
"""

TYPE = f"""
CREATE FUNCTION equipment_type_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND (NEW.project_id <> OLD.project_id OR NEW.created_at <> OLD.created_at) THEN
        RAISE EXCEPTION 'equipment_type %: its project never changes', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER equipment_type_guard BEFORE UPDATE ON equipment_type FOR EACH ROW EXECUTE FUNCTION equipment_type_guard();
"""

BLOB = f"""
CREATE FUNCTION document_blob_guard() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'document_blob %: stored bytes never change', OLD.id USING ERRCODE = '{INTEGRITY}';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_blob_guard BEFORE UPDATE ON document_blob FOR EACH ROW EXECUTE FUNCTION document_blob_guard();
"""

DOCUMENT = f"""
CREATE FUNCTION document_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND service_only_users_cleared(
        to_jsonb(NEW), to_jsonb(OLD), ARRAY['archived_by_id', 'created_by_id']) THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.project_id <> OLD.project_id OR NEW.domain <> OLD.domain
                             OR NEW.created_at <> OLD.created_at) THEN
        RAISE EXCEPTION 'document %: its project and domain never change', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.status = 'archived' THEN
        RAISE EXCEPTION 'document %: an archived document is frozen', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_guard BEFORE INSERT OR UPDATE ON document FOR EACH ROW EXECUTE FUNCTION document_guard();
"""

REVISION = f"""
CREATE FUNCTION document_revision_guard() RETURNS trigger AS $$
DECLARE
    o jsonb := to_jsonb(OLD);
    n jsonb := to_jsonb(NEW);
    meta text[] := ARRAY['title', 'category', 'language', 'issuer', 'audience', 'system_tag', 'original_title',
                         'original_reference', 'issued_on', 'source_reference'];
    fixed text[] := ARRAY['id', 'document_id', 'project_id', 'number', 'blob_id', 'size_bytes', 'original_filename',
                          'origin', 'uploaded_by_name', 'uploaded_at'];
    extraction text[] := ARRAY['extraction_state', 'attempts', 'claim_token', 'heartbeat_at', 'defer_until',
                               'extraction_code', 'extraction_detail', 'engine', 'normaliser_version',
                               'pages_with_text', 'text_chars', 'extracted_at'];
    c text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (SELECT 1 FROM document d WHERE d.id = NEW.document_id AND d.project_id = NEW.project_id
                       AND d.status = 'active')
           OR NOT EXISTS (SELECT 1 FROM document_blob b WHERE b.id = NEW.blob_id AND b.project_id = NEW.project_id
                          AND b.size_bytes = NEW.size_bytes) THEN
            RAISE EXCEPTION 'document_revision: its active document and its bytes must belong to its project'
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        IF NEW.review_state <> 'draft' OR NEW.accepted_scope IS NOT NULL OR NEW.page_count IS NOT NULL
           OR NEW.extraction_state <> 'queued' THEN
            RAISE EXCEPTION 'document_revision: a new revision starts as a queued draft' USING ERRCODE = '{INTEGRITY}';
        END IF;
        RETURN NEW;
    END IF;
    IF service_only_users_cleared(n, o, ARRAY['decided_by_id', 'uploaded_by_id']) THEN
        RETURN NEW;
    END IF;
    FOREACH c IN ARRAY fixed LOOP
        IF n -> c IS DISTINCT FROM o -> c THEN
            RAISE EXCEPTION 'document_revision %: % never changes', OLD.id, c USING ERRCODE = '{INTEGRITY}';
        END IF;
    END LOOP;
    IF NOT (OLD.review_state = 'draft' AND NEW.review_state = 'draft') THEN
        FOREACH c IN ARRAY meta LOOP
            IF n -> c IS DISTINCT FROM o -> c THEN
                RAISE EXCEPTION 'document_revision %: its metadata is frozen once it leaves draft (%)', OLD.id, c
                    USING ERRCODE = '{INTEGRITY}';
            END IF;
        END LOOP;
    END IF;
    IF OLD.accepted_scope IS NOT NULL AND n -> 'accepted_scope' IS DISTINCT FROM o -> 'accepted_scope'
       OR OLD.applicability_confirmed_at IS NOT NULL
          AND NEW.applicability_confirmed_at IS DISTINCT FROM OLD.applicability_confirmed_at
       OR OLD.page_count IS NOT NULL AND NEW.page_count IS DISTINCT FROM OLD.page_count THEN
        RAISE EXCEPTION 'document_revision %: the acceptance record and the page count are written once', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF OLD.review_state NOT IN ('draft', 'in_review') THEN
        FOREACH c IN ARRAY extraction || ARRAY['page_count'] LOOP
            IF n -> c IS DISTINCT FROM o -> c THEN
                RAISE EXCEPTION 'document_revision %: extraction results are frozen after the review', OLD.id
                    USING ERRCODE = '{INTEGRITY}';
            END IF;
        END LOOP;
    END IF;
    IF NEW.review_state <> OLD.review_state AND NOT (
        (OLD.review_state = 'draft' AND NEW.review_state IN ('in_review', 'published', 'discarded'))
        OR (OLD.review_state = 'in_review' AND NEW.review_state IN ('published', 'rejected'))
        OR (OLD.review_state = 'published' AND NEW.review_state IN ('superseded', 'withdrawn'))
    ) THEN
        RAISE EXCEPTION 'document_revision %: % cannot become %', OLD.id, OLD.review_state, NEW.review_state
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.review_state = 'published' AND OLD.review_state <> 'published'
       AND (OLD.accepted_scope IS NOT NULL OR NEW.accepted_scope IS NULL OR NEW.applicability_confirmed_at IS NULL) THEN
        RAISE EXCEPTION 'document_revision %: publication records what it was accepted for', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF OLD.review_state IN ('superseded', 'withdrawn', 'rejected', 'discarded') AND n - 'row_version' <> o - 'row_version'
    THEN
        RAISE EXCEPTION 'document_revision %: a % revision is frozen', OLD.id, OLD.review_state
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_revision_guard BEFORE INSERT OR UPDATE ON document_revision
    FOR EACH ROW EXECUTE FUNCTION document_revision_guard();

-- At commit: the current revision is the document's own published one, and a published revision is current.
CREATE FUNCTION document_current_check(doc uuid) RETURNS void AS $$
DECLARE
    cur uuid;
BEGIN
    SELECT current_revision_id INTO cur FROM document WHERE id = doc;
    IF cur IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM document_revision r WHERE r.id = cur AND r.document_id = doc AND r.review_state = 'published'
    ) OR EXISTS (
        SELECT 1 FROM document_revision r
        WHERE r.document_id = doc AND r.review_state = 'published' AND r.id IS DISTINCT FROM cur
    ) THEN
        RAISE EXCEPTION 'document %: its current revision must be its one published revision', doc
            USING ERRCODE = '{INTEGRITY}';
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION document_current_after_document() RETURNS trigger AS $$
BEGIN
    PERFORM document_current_check(NEW.id);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER document_current_on_document AFTER INSERT OR UPDATE ON document
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION document_current_after_document();

CREATE FUNCTION document_current_after_revision() RETURNS trigger AS $$
BEGIN
    PERFORM document_current_check(NEW.document_id);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER document_current_on_revision AFTER INSERT OR UPDATE ON document_revision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION document_current_after_revision();
"""

PAGE = f"""
CREATE FUNCTION document_page_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'document_page %: extracted pages never change', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM document_revision r
        WHERE r.id = NEW.revision_id AND r.extraction_state = 'running' AND r.review_state IN ('draft', 'in_review')
          AND r.page_count IS NOT NULL AND NEW.page_number <= r.page_count
    ) THEN
        RAISE EXCEPTION 'document_page: pages are written by a running extraction, within the page count'
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_page_guard BEFORE INSERT OR UPDATE ON document_page
    FOR EACH ROW EXECUTE FUNCTION document_page_guard();
"""

LINK = f"""
CREATE FUNCTION document_link_guard() RETURNS trigger AS $$
DECLARE
    target_project uuid;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
           OR to_jsonb(NEW) - ARRAY['removed_at', 'removed_by_name'] <> to_jsonb(OLD) - ARRAY['removed_at', 'removed_by_name']
        THEN
            RAISE EXCEPTION 'document_link %: a link only changes by being removed, once', OLD.id
                USING ERRCODE = '{INTEGRITY}';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.equipment_type_id IS NOT NULL THEN
        SELECT project_id INTO target_project FROM equipment_type WHERE id = NEW.equipment_type_id;
    ELSIF NEW.asset_id IS NOT NULL THEN
        SELECT project_id INTO target_project FROM service_asset WHERE id = NEW.asset_id;
    ELSIF NEW.work_order_id IS NOT NULL THEN
        SELECT project_id INTO target_project FROM work_order WHERE id = NEW.work_order_id;
    ELSE
        target_project := NEW.project_id;
    END IF;
    IF target_project IS DISTINCT FROM NEW.project_id
       OR NOT EXISTS (SELECT 1 FROM document d WHERE d.id = NEW.document_id AND d.project_id = NEW.project_id
                      AND d.status = 'active')
       OR NEW.removed_at IS NOT NULL THEN
        RAISE EXCEPTION 'document_link: a new link joins an active document and a target of the same project'
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_link_guard BEFORE INSERT OR UPDATE ON document_link
    FOR EACH ROW EXECUTE FUNCTION document_link_guard();
"""

EVENT = f"""
CREATE FUNCTION document_event_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF service_only_users_cleared(to_jsonb(NEW), to_jsonb(OLD), ARRAY['actor_id']) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'document_event %: document history cannot be changed', OLD.id USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF NEW.document_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM document WHERE id = NEW.document_id AND project_id = NEW.project_id)
       OR NEW.revision_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM document_revision WHERE id = NEW.revision_id AND document_id = NEW.document_id)
       OR NEW.equipment_type_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM equipment_type WHERE id = NEW.equipment_type_id AND project_id = NEW.project_id) THEN
        RAISE EXCEPTION 'document_event: its subject must belong to its project' USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_event_guard BEFORE INSERT OR UPDATE ON document_event
    FOR EACH ROW EXECUTE FUNCTION document_event_guard();
"""

ASSET = f"""
-- The asset's equipment type and warranty source belong to its project (service_asset_guard keeps its other rules).
CREATE FUNCTION service_asset_document_guard() RETURNS trigger AS $$
BEGIN
    IF NEW.equipment_type_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM equipment_type WHERE id = NEW.equipment_type_id AND project_id = NEW.project_id)
       OR NEW.warranty_source_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM document_revision WHERE id = NEW.warranty_source_id AND project_id = NEW.project_id) THEN
        RAISE EXCEPTION 'service_asset: its equipment type and warranty source must belong to its project'
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER service_asset_document_guard BEFORE INSERT OR UPDATE OF equipment_type_id, warranty_source_id
    ON service_asset FOR EACH ROW EXECUTE FUNCTION service_asset_document_guard();
"""

TABLES = ("document_blob", "document", "document_revision", "document_page", "document_link", "document_event",
          "equipment_type")  # fmt: skip
DELETE_TRIGGERS = "\n".join(
    f"CREATE TRIGGER {t}_no_delete BEFORE DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION document_no_delete();"
    for t in TABLES
)

FORWARD = SEARCH + NO_DELETE + TYPE + BLOB + DOCUMENT + REVISION + PAGE + LINK + EVENT + ASSET + DELETE_TRIGGERS

TRIGGERS = {
    "equipment_type_guard": "equipment_type",
    "document_blob_guard": "document_blob",
    "document_guard": "document",
    "document_revision_guard": "document_revision",
    "document_current_on_document": "document",
    "document_current_on_revision": "document_revision",
    "document_page_guard": "document_page",
    "document_link_guard": "document_link",
    "document_event_guard": "document_event",
    "service_asset_document_guard": "service_asset",
} | {f"{t}_no_delete": t for t in TABLES}
FUNCTIONS = [
    "equipment_type_guard()", "document_blob_guard()", "document_guard()", "document_revision_guard()",
    "document_current_after_document()", "document_current_after_revision()", "document_current_check(uuid)",
    "document_page_guard()", "document_link_guard()", "document_event_guard()", "service_asset_document_guard()",
    "document_no_delete()",
]  # fmt: skip
REVERSE = (
    "\n".join(f"DROP TRIGGER {name} ON {table};" for name, table in TRIGGERS.items())
    + "\n"
    + "\n".join(f"DROP FUNCTION {f};" for f in FUNCTIONS)
    + "\nDROP INDEX idx_document_page_tsv;\nALTER TABLE document_page DROP COLUMN tsv;\n"
    + "DROP FUNCTION document_page_tsv(text, text);\n"
)


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0001_initial"),
        ("service", "0005_asset_type_and_warranty_source"),
    ]

    operations = [migrations.RunSQL(FORWARD, REVERSE)]
