-- Two things the live brain reads before a call.
--
-- 1. «Campos» per call type: the CRM fields (of the contact, its company or its deal) whose current values the brain
--    gets for the call's contact. Not versioned, like `conduct` (087): a change applies to the next call.
--      crm_fields  [{"object": "contacts" | "companies" | "deals", "name": "<property>"}], at most 8. NULL = none.
--
-- 2. Preparations (`call_preps`): how to run ONE sale, built by Vocify from what the rep loads about the client
--    (`source_text`) and the call type it would run on (`motion_key`): steps with their questions, objections, what to
--    find out, «Cómo trabajamos» and `context` (the client's facts the brain may cite). Assigned to a CRM contact, and
--    optionally to one calendar meeting with them (then it applies only around `event_start`). While it applies it
--    replaces the call type's playbook for the brain. Archived, never deleted, so a past call's preparation can still
--    be read.
--
-- Read and written by the backend (service role) with plain selects, inserts and updates: no function changes, so the
-- app works the same until this is applied (the new tab and section then say they cannot save).
-- NUMBER: 091 (090 crm_call_targets): if someone else adds a 091, renumber this file.
-- Rollback: 091_playbook_fields_and_call_preps.down.sql

BEGIN;

ALTER TABLE playbooks ADD COLUMN IF NOT EXISTS crm_fields JSONB;

CREATE TABLE IF NOT EXISTS call_preps (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  created_by UUID,
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  source_text TEXT NOT NULL CHECK (char_length(source_text) <= 20000),
  context JSONB NOT NULL DEFAULT '[]'::jsonb,
  motion_key TEXT,
  steps JSONB NOT NULL DEFAULT '[]'::jsonb,
  objections JSONB NOT NULL DEFAULT '[]'::jsonb,
  qualification JSONB NOT NULL DEFAULT '[]'::jsonb,
  conduct JSONB,
  contact_id TEXT,
  contact_name TEXT,
  calendar_event_id TEXT,
  event_title TEXT,
  event_start TIMESTAMPTZ,
  archived_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS call_preps_company_created ON call_preps (company_id, created_at DESC) WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS call_preps_company_contact ON call_preps (company_id, contact_id) WHERE archived_at IS NULL;

ALTER TABLE call_preps ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
    REVOKE ALL ON call_preps FROM anon;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
    REVOKE ALL ON call_preps FROM authenticated;
  END IF;
END $$;

COMMIT;
