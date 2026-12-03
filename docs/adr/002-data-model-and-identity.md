# ADR-002: Data model and element identity for stored IFC models

- Status: **Accepted** (2026-12-03, v0.2.0 plan approved by the project owner)
- Implemented for tasks in v0.3.0: see [ADR-003](003-roles-tasks-and-history.md)
- Code: `backend/projects/models.py`, `backend/bim/models.py`, `backend/bim/ingest.py`
- Tests: `backend/tests/test_models.py`, `test_ingest.py`, `test_permissions.py`, `test_corpus.py`

## Context

v0.2.0 stores uploaded IFC files and extracts their elements into PostgreSQL. Later milestones attach operational
data to building elements: tasks, logistics records, service-manual entries. That data must stay attached to the
right element when a model is uploaded again in a revised version, and it must never be mixed up with what the
IFC file says.

Three facts constrain the design:

1. **The IFC GlobalId is the only identifier that survives re-export**, and only when the authoring tool keeps it.
   STEP line numbers (`#123`) change on every export.
2. **GlobalIds are not unique across files.** Discipline models of the same building often reuse GlobalIds for
   storeys, grids and copied elements. Inside one file they should be unique, but exporters sometimes duplicate
   them.
3. **Some exporters regenerate all GlobalIds** on every export. No automatic method can then tell which new element
   is which old one.

## Decision

### Tables

| Table | Holds | Written |
|---|---|---|
| `Project`, `ProjectMembership` | a project and who may see it (role `owner`; `viewer` reserved) | by users |
| `IfcModel` | one discipline model in a project, e.g. "Architecture"; points to its `current_version` | by users |
| `StoredFile` | one uploaded file, keyed by its SHA-256; stored once however often it is uploaded | on upload |
| `ModelVersion` | one upload of a model: number, file, schema, status, error, warnings, stats. Also the worker's job row. | on upload, by the worker |
| `ElementSnapshot` | everything extracted for one element in one version: class, name, description, type, container, storey, materials, property sets, quantities, classification, STEP id | once, by the worker; **never updated** |
| `BimObject` | the **stable anchor** of an element within a model | by the worker (reconciliation) |

### Identity

- **A `BimObject` is unique per (model, GlobalId)**, not per project and not per GlobalId alone (fact 2).
- **The `BimObject`'s UUID is the stable application reference.** Future tables (tasks, logistics, manuals) point
  to it with a foreign key. Nothing outside the IFC data references a snapshot row or a STEP id.
- A new version is reconciled against the model's anchors in the same transaction that stores its snapshots:
  - GlobalId seen before → same anchor; `last_seen_version` moves forward; a class change is reported as a warning.
  - New GlobalId → new anchor.
  - GlobalId no longer present → anchor marked `removed`. **Anchors are never deleted**, so references from future
    operational data never dangle. An anchor that reappears in a later version becomes `active` again.
- `first_version` is the lowest-numbered version the element appears in and `last_seen_version` the highest,
  whatever order the versions finish processing in (v0.2.1).
- Inside one file, a duplicated GlobalId keeps the element with the lowest STEP id and is reported; a missing or
  malformed GlobalId skips the element and is reported.
- If more than half of a model's active anchors disappear in one upload (and there were at least 10), the version
  carries a `possible_global_id_regeneration` warning (fact 3). Nothing is merged automatically.
### Ambiguous identity (`needs_review`, v0.2.1)

A GlobalId is only a reliable identity while exactly one element carries it. Two situations make an anchor
ambiguous, and the anchor is then **flagged, never re-pointed or deleted**:

| Reason (`review_reasons[].code`) | When | Recorded detail |
|---|---|---|
| `duplicate_global_id` | several elements in one version's file carry the GlobalId; the lowest STEP id is stored | version, elements sharing it, kept and skipped STEP ids; the snapshot's `duplicate_count` |
| `class_changed` | the element's IFC class differs between versions (e.g. `IFCWALL` → `IFCSLAB`) | version, from, to |

- `needs_review` stays set until a person reviews the anchor. Later clean versions do not clear it, because a
  past mix-up may already have attached data to the wrong element.
- Even benign-looking changes (`IFCWALL` ↔ `IFCWALLSTANDARDCASE` between exports) are flagged: only a person can
  tell whether it is still the same physical element.
- The flag and its reasons are part of the element and object API responses, and the viewer shows a warning in
  the "Stored in project" section.

**Binding requirements for v0.3.0 (task management)**, which links operational data to anchors:

1. **No new tasks on ambiguous elements.** Creating a task (or any operational link) for an anchor with
   `needs_review` is refused until a person resolves the review.
2. **No silent transfer.** Existing tasks are never moved, re-pointed or re-matched automatically to another
   anchor or element. When an anchor becomes ambiguous, its existing tasks stay attached to the same anchor UUID
   and are themselves marked for review, so a person decides whether they still apply to the element now
   carrying that GlobalId.
3. **No misleading highlights.** The 3D view does not present an ambiguous anchor as a confirmed task location:
   a task whose anchor needs review is shown as "location needs review" (not highlighted as the element), until
   the review is resolved.
4. **Preserve for review.** Resolving a review records who decided what and when; nothing about the earlier
   association is deleted.

- Linking the same physical object across two models (e.g. a column in Architecture and in Structure) is not
  automatic. It is a later, human-confirmed feature.

### IFC data versus operational data

- `ElementSnapshot` holds **only data read from the IFC file**, one column per kind of value, with instance and
  type property sets kept apart. `step_id`, `extractor_version` and `ifcopenshell_version` record where every value
  came from.
- Snapshots are immutable: a PostgreSQL trigger rejects `UPDATE`, the API has no write endpoint for them, and the
  admin is read-only. A revised model is a new version with new snapshots.
- Operational data will live in its own apps and tables, linked to `BimObject`. It is never stored inside snapshot
  JSON and never written back into IFC data.
- `NULL` means "not present in the file", distinct from an empty string; the viewer shows it as *not present in
  file*, as in v0.1.0.

### Versions and consistency

- A version's snapshots, anchor reconciliation, stats, warnings, status and the model's `current_version` are
  written in **one transaction**. A failure at any stage leaves no snapshot rows and does not move
  `current_version`; the original file is kept and the version can be retried.
- `current_version` only moves forward, to a version that finished `ready` or `ready_with_warnings`.
- Uploading a file whose SHA-256 matches an existing version of the same model returns that version (`200`) and
  creates nothing. The same bytes in another model create a new version that shares the stored file.

### What is extracted

Every `IfcElement` (walls, slabs, doors, windows, kerbs, openings, …) and every spatial element (site, building,
storey, space, facility parts), so that anything the viewer can select, including a storey in the tree, resolves
to stored data. Annotations, grids, ports and other non-physical products are not extracted.

## Alternatives considered

- **Anchor on (project, GlobalId).** Rejected: discipline models reuse GlobalIds (fact 2), so two different
  elements would share one anchor.
- **Use the snapshot row as the reference.** Rejected: a new version creates new snapshot rows, so every reference
  would need migrating on each upload.
- **Update element rows in place on re-upload.** Rejected: loses history, and makes it impossible to tell which
  version a task was created against.
- **Match elements by geometry or name when GlobalIds change.** Rejected for now: unreliable without human review.
  The regeneration warning makes the problem visible instead.
- **Graph database for relations.** Not needed for v0.2.0: container and storey are columns, the viewer builds the
  spatial tree from the file, and PostgreSQL JSONB holds property sets.

## Consequences

- Future features can reference `BimObject.id` and rely on it across uploads, as long as the authoring tool keeps
  GlobalIds.
- Storage grows with every version, since snapshots are never overwritten. The 73 MB test file produces 11,298
  snapshot rows per version.
- Exporters that regenerate GlobalIds produce all-new anchors on every upload. Users are warned, and references
  made against the old anchors stay on the `removed` anchors.
- Changing the extractor (`EXTRACTOR_VERSION`) does not rewrite old snapshots; re-extracting a version is a later
  feature.
