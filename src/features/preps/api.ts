/** Preparations: how to run one sale, built by Vocify from what the rep loads about the client (a regulation, a document
 * of theirs, notes) and the call type the call would run on. Assigned to a CRM contact; while it applies, the live brain
 * follows it instead of the call type's playbook and may cite its facts (backend services/playbooks/call_preps.py). */
import { api } from "@/shared/lib/api-client";
import type { Conduct, FillSource } from "@/features/playbooks/api";

export type PrepFact = { text: string; approx: boolean };
export type PrepStep = { step_id: string; label: string; criterion?: string; example?: string };
export type PrepObjection = { id?: string; category: string; label?: string; trigger?: string; guidance: string };
export type PrepCriterion = { criterion_id: string; label: string; good?: string };
export type Prep = {
  id: string;
  name: string;
  text: string;
  context: PrepFact[];
  steps: PrepStep[];
  objections: PrepObjection[];
  qualification: PrepCriterion[];
  conduct: Conduct | null;
  contact: { id: string; name: string | null } | null;
  meeting: { id: string; title: string | null; start: string } | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
};
export type PrepContact = { id: string; name?: string | null };

export const PREPS_KEY = ["preps"] as const;
export const prepForContactKey = (contactId: string) => ["preps", "for-contact", contactId] as const;

/** Reading a file and building the preparation take a model call over the whole material. */
const CREATE_TIMEOUT_MS = 120_000;

export const prepsApi = {
  /** A new preparation for a contact, or (`addsTo`) the same one built again with more material. */
  create: (source: FillSource, target: { contact?: PrepContact; addsTo?: string }) =>
    api.post<{ prep: Prep }>(
      "/preps",
      { ...source, ...(target.contact ? { contact: target.contact } : {}), ...(target.addsTo ? { adds_to: target.addsTo } : {}) },
      { timeoutMs: CREATE_TIMEOUT_MS },
    ),
  archive: (id: string) => api.patch<{ prep: Prep }>(`/preps/${encodeURIComponent(id)}`, { archived: true }),
  forContact: (contactId: string) => api.get<{ prep: Prep | null }>(`/preps/for-contact/${encodeURIComponent(contactId)}`),
};
