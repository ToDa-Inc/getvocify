-- Demo buyers: the companies a sales demo can play for, several per company, each switched on or off by hand (no
-- expiry). While one is on, the rep can pick it for a call in the island's call menu; only then does live help answer
-- as that company (its offer, what it knows, one approved answer per objection the buyer raises). A call with no
-- buyer picked is the company's own, always. Replaces 081 demo_profiles (one row per user that took over every call
-- of that user for 6 hours): that table is no longer read and can be dropped later.
-- Service role only, like 081.
-- NUMBER: 092 (091 playbook_fields_and_call_preps): if someone else adds a 092, renumber this file.
-- Rollback: 092_demo_buyers.down.sql

BEGIN;

CREATE TABLE IF NOT EXISTS demo_buyers (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  created_by UUID,
  -- The company being demoed ("Implemental Systems") and who the buyer is ("Ramón Castillo · INDOTEL").
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
  prospect TEXT CHECK (char_length(prospect) <= 200),
  -- What live help answers with: {company, offer, knowledge, entries} (services/demo_profile.py profile_from).
  profile JSONB NOT NULL,
  -- The buyer as the demo page plays it, without audio: {persona, voice, language, opening, objections}.
  scenario JSONB,
  active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS demo_buyers_company_created ON demo_buyers (company_id, created_at DESC);

ALTER TABLE demo_buyers ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
    REVOKE ALL ON demo_buyers FROM anon;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
    REVOKE ALL ON demo_buyers FROM authenticated;
  END IF;
END $$;

COMMIT;
