/** Preparations: how to run one sale, built by Vocify from what the rep loads about the client (a regulation, a document
 * of theirs, notes) and the call type the call would run on. Assigned to a CRM contact; while it applies, the live brain
 * follows it instead of the call type's playbook and may cite its facts (backend services/playbooks/call_preps.py). */
import { api } from "@/shared/lib/api-client";
import type { Conduct, FillSource } from "@/features/playbooks/api";

/** A line of what is known about the client: a fact, or something pending with them. */
export type PrepFact = { text: string; approx: boolean; kind?: "fact" | "pending" };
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
  /** The call type it follows. */
  motion_key: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
};
export type PrepContact = { id: string; name?: string | null };
/** What Vocify already knows about a contact before the call (GET /preps/context). */
export type PrepContext = {
  contact: { id: string; name: string | null; title: string | null; email: string | null; phone: string | null; company: string | null };
  deals: { name: string; stage: string | null; amount: string | null; closed: boolean }[];
  known: { text: string; at: string | null }[];
};
export const prepContextKey = (contactId: string) => ["preps", "context", contactId] as const;

export const PREPS_KEY = ["preps"] as const;
export const prepForContactKey = (contactId: string) => ["preps", "for-contact", contactId] as const;

/** Reading a file and building the preparation take a model call over the whole material. */
const CREATE_TIMEOUT_MS = 120_000;

export const prepsApi = {
  /** A new preparation for a contact, or (`addsTo`) the same one built again with more material or (no `source`) on
   * another call type. `motionKey`: the call type it follows. */
  create: (source: FillSource | null, target: { contact?: PrepContact; addsTo?: string; motionKey?: string | null }) =>
    api.post<{ prep: Prep; changed?: string[] }>(
      "/preps",
      {
        ...(source ?? {}),
        ...(target.contact ? { contact: target.contact } : {}),
        ...(target.addsTo ? { adds_to: target.addsTo } : {}),
        ...(target.motionKey ? { motion_key: target.motionKey } : {}),
      },
      { timeoutMs: CREATE_TIMEOUT_MS },
    ),
  /** The company's active preparations, newest first. */
  list: () => api.get<{ preps: Prep[]; more: boolean }>("/preps?limit=20"),
  /** What Vocify knows about the contact (CRM record, deals, earlier conversations); a few seconds the first time. */
  context: (contactId: string) => api.get<PrepContext>(`/preps/context/${encodeURIComponent(contactId)}`),
  patch: (id: string, body: Partial<Pick<Prep, "context" | "qualification" | "conduct" | "steps">>) =>
    api.patch<{ prep: Prep }>(`/preps/${encodeURIComponent(id)}`, body),
  archive: (id: string) => api.patch<{ prep: Prep }>(`/preps/${encodeURIComponent(id)}`, { archived: true }),
  /** The preparation calls with this contact run on, and the call type it follows (with none, the one a new one would). */
  forContact: (contactId: string) =>
    api.get<{ prep: Prep | null; motion_key?: string | null }>(`/preps/for-contact/${encodeURIComponent(contactId)}`),
};
