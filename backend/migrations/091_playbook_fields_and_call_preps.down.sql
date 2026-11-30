-- Drops the call types' «Campos» and the preparations; the brain goes back to the type's playbook alone.

BEGIN;

DROP TABLE IF EXISTS call_preps;
ALTER TABLE playbooks DROP COLUMN IF EXISTS crm_fields;

COMMIT;
