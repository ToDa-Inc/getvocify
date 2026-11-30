/** Preparations: how to run one sale, read into steps, objections, what to find out and «Cómo trabajamos», assigned to
 * a CRM contact or a calendar meeting. While it applies, the live brain follows it instead of the call type's playbook
 * (backend services/playbooks/call_preps.py). */
import { api } from "@/shared/lib/api-client";
import type { Conduct } from "@/features/playbooks/api";

export type PrepStep = { step_id: string; label: string; criterion?: string };
export type PrepObjection = { id?: string; category: string; label?: string; trigger?: string; guidance: string };
export type PrepCriterion = { criterion_id: string; label: string; good?: string };
export type Prep = {
  id: string;
  name: string;
  text: string;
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
export type PrepMeeting = { id: string; title?: string | null; start: string };
export type PrepPatch = {
  name?: string;
  contact?: PrepContact | null;
  meeting?: PrepMeeting | null;
  conduct?: Conduct;
  steps?: PrepStep[];
  archived?: boolean;
};

export const PREPS_KEY = ["preps"] as const;
export const prepsPageKey = (offset: number) => ["preps", "page", offset] as const;
export const prepForContactKey = (contactId: string) => ["preps", "for-contact", contactId] as const;
export const prepConductKey = (id: string) => ["preps", "conduct", id] as const;

/** Reading a text takes the playbook import and a «Cómo trabajamos» reading: well past the default timeout. */
const CREATE_TIMEOUT_MS = 90_000;

export const prepsApi = {
  list: (offset = 0, limit = 20) => api.get<{ preps: Prep[]; more: boolean }>(`/preps?limit=${limit}&offset=${offset}`),
  get: (id: string) => api.get<{ prep: Prep }>(`/preps/${encodeURIComponent(id)}`),
  create: (body: { text: string; name?: string; contact?: PrepContact; meeting?: PrepMeeting }) =>
    api.post<{ prep: Prep }>("/preps", body, { timeoutMs: CREATE_TIMEOUT_MS }),
  update: (id: string, patch: PrepPatch) => api.patch<{ prep: Prep }>(`/preps/${encodeURIComponent(id)}`, patch),
  forContact: (contactId: string) => api.get<{ prep: Prep | null }>(`/preps/for-contact/${encodeURIComponent(contactId)}`),
};
