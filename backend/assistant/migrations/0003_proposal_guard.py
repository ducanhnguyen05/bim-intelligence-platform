"""PostgreSQL guard for assistant proposals (v0.5.0 CP3, ADR-005 §9), in the style of logistics migration 0004.

- What the user is asked to confirm never changes after the proposal is made: project, requester, kind, role,
  arguments, preview, expected versions, run, sequence, provider, model and times. Only the decision columns change
  (state, decided_at, decided_by, result, failure_code), and Django may clear the requester, run and decider when
  their rows are deleted.
- A decision is final: once a proposal is confirmed, rejected, expired or failed, nothing but those deletions can
  change it. A failed concurrent request can therefore never overwrite a confirmation.
"""

from django.db import migrations

INTEGRITY = "integrity_constraint_violation"

FORWARD = f"""
CREATE FUNCTION ai_proposal_guard() RETURNS trigger AS $$
DECLARE
    decision text[] := ARRAY['state', 'decided_at', 'decided_by_id', 'result', 'failure_code'];
    cleared text[] := ARRAY['user_id', 'run_id', 'decided_by_id'];
BEGIN
    IF (to_jsonb(NEW) - decision - cleared) <> (to_jsonb(OLD) - decision - cleared)
       OR (NEW.user_id IS DISTINCT FROM OLD.user_id AND NEW.user_id IS NOT NULL)
       OR (NEW.run_id IS DISTINCT FROM OLD.run_id AND NEW.run_id IS NOT NULL) THEN
        RAISE EXCEPTION 'ai_proposal %: a proposal cannot be changed after it is made', OLD.id
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    IF OLD.state <> 'pending' AND (
        (to_jsonb(NEW) - cleared) <> (to_jsonb(OLD) - cleared)
        OR (NEW.decided_by_id IS DISTINCT FROM OLD.decided_by_id AND NEW.decided_by_id IS NOT NULL)) THEN
        RAISE EXCEPTION 'ai_proposal %: the decision on a % proposal is final', OLD.id, OLD.state
            USING ERRCODE = '{INTEGRITY}';
    END IF;
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER ai_proposal_guard BEFORE UPDATE ON ai_proposal
    FOR EACH ROW EXECUTE FUNCTION ai_proposal_guard();
"""

BACKWARD = """
DROP TRIGGER IF EXISTS ai_proposal_guard ON ai_proposal;
DROP FUNCTION IF EXISTS ai_proposal_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("assistant", "0002_aiproposal")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
