/** Playbooks v2 API (plan §12). One place for every call the playbook screens make. */

import { api, ApiError } from "@/shared/lib/api-client";
import type { LiveChannel, TypeDetection } from "@/lib/type-channels";
import type { draftPayload, EditorSnapshot } from "@/lib/playbook-editor";
import type { MotionStatus } from "@/lib/playbook-setup";
import type { Knowledge, KnowledgeDoc } from "@/lib/playbook-knowledge";
import type {
  AppliesTo,
  CatalogType,
  PlaybookDetail,
  PlaybookInsights,
  PlaybookSource,
  SourceKind,
  StructureResult,
} from "@/lib/playbook-doc";

export type EditorDoc = EditorSnapshot & {
  updated_at?: string | null;
  has_live?: boolean;
  /** Switched off: this is the paused version, shown read-only until it is resumed. */
  paused?: boolean;
  /** What the playbook was structured from. `source` is the draft/published/empty state. */
  source_doc?: PlaybookSource | null;
};

/** POST /playbooks/structure: one source for the whole company, split by call type and saved as drafts. */
export type IntakeResult = {
  source: PlaybookSource | null;
  fallback: boolean;
  /** Why the AI path failed when `fallback` is true: shown under the question, not guessed. */
  error?: { kind: "timeout" | "invalid_answer" | "model_error"; detail: string } | null;
  reason: null | "no_process";
  candidates: { key: string; label: string }[];
  types: { sales_motion_key: string; reason: null | "grouped" | "too_short"; editor: EditorDoc }[];
  /** What went to "Vuestra empresa": merged into what was there, never overwriting it. */
  company: (KnowledgeDoc & { filled: string[] }) | null;
};

/** POST /playbooks/{key}/fill: the playbook with the manager's request applied. Not saved: the editor drafts it. */
export type FillResult = Pick<StructureResult, "steps" | "objections" | "qualification"> & {
  changes: number;
  summary: string;
};

/** POST /playbooks/company/fill: saved at once, like a PUT. */
export type CompanyFillResult = KnowledgeDoc & { filled: string[]; summary: string };

/** A "Completar" on one item: only it may change (1-based indexes into what is sent as `current`). */
export type FillScope = {
  steps?: number[];
  qualification?: number[];
  objections?: { category: string; label?: string }[];
};

/** A "Completar" in "Vuestra empresa": one list item (by its name) or some text fields. */
export type CompanyFillScope = { list?: string; name?: string; texts?: string[] };

/** What the manager gives Vocify: text, or a PDF / audio in base64. */
export type FillSource = { kind: SourceKind; payload: string; name?: string };

/** A ready-made qualification method, offered for the roles it is usually used in. */
export type QualificationTemplate = {
  key: string;
  label: string;
  roles: ("sdr" | "ae")[];
  summary: Record<"es" | "en", string>;
  criteria: Record<"es" | "en", { criterion_id: string; label: string; good?: string }[]>;
};

export type PlaybookList = {
  motions: Record<string, MotionStatus>;
  goals?: Record<string, string>;
  details?: Record<string, PlaybookDetail>;
  /** Types by channel: present when the company's types go by channel; whether detection runs. */
  type_detection?: TypeDetection;
};

export type TypeEdit = { label?: string; channels?: LiveChannel[]; recognize?: string };
export type TypeStats = { days: number; types: Record<string, { count: number; corrected: number }> };

const path = (key: string) => `/playbooks/${encodeURIComponent(key)}`;

/** «Cómo trabajamos» of a call type: what a good call is and how the company conducts it (not versioned). */
/** A block of how Vocify decides in any moment of these calls, kept whole as the company wrote it. */
export type ConductBlock = { name: string; text: string };
/** A recognisable moment and what to do in it, kept whole as the company wrote it. */
export type ConductSituation = {
  name: string;
  when: string;
  do: string;
  example: string;
  avoid: string;
  /** The Vocify practice it was imported from; empty when it is the company's own (or was edited). */
  practice?: string;
};
/** A Vocify buena práctica for a call type, imported as a situation. */
export type Practice = { id: string; name: string; when: string; do: string; avoid: string };
export type Conduct = {
  goal: string;
  also_good: string;
  stop_when: string;
  criteria: string[];
  core?: ConductBlock[];
  situations?: ConductSituation[];
};

/** «Campos»: a CRM field a call type reads (its object and its property name). */
export type CrmObject = "contacts" | "companies" | "deals";
export type CrmFieldRef = { object: CrmObject; name: string; label: string };
/** A field's current value for one contact, the option's label when it has options. */
export type CrmFieldValue = CrmFieldRef & { label: string; value: string };

/** The `detail.code` of a 4xx, when the API sent one. */
export function errorCode(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const detail = (error.data as { detail?: unknown } | null | undefined)?.detail;
  if (detail && typeof detail === "object" && "code" in detail) return String((detail as { code: unknown }).code);
  return null;
}

export function blobBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const value = String(reader.result || "");
      const comma = value.indexOf(",");
      resolve(comma >= 0 ? value.slice(comma + 1) : value);
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

export const playbooksApi = {
  list: () => api.get<PlaybookList>("/playbooks"),
  editor: (key: string) => api.get<EditorDoc>(`${path(key)}/editor`),
  /** The live version, as a call uses it: never a pending draft (the live assistant's Pasos). */
  liveEditor: (key: string) => api.get<EditorDoc>(`${path(key)}/editor?live=true`),
  saveDraft: (
    key: string,
    body: ReturnType<typeof draftPayload> & {
      base_updated_at?: string | null;
      source_id?: string | null;
    },
  ) => api.put<EditorDoc>(`${path(key)}/draft`, body),
  discardDraft: (key: string) => api.delete<EditorDoc>(`${path(key)}/draft`),
  conduct: (key: string) => api.get<{ conduct: Conduct }>(`${path(key)}/conduct`),
  practices: (key: string, goal?: string) =>
    api.get<{ practices: Practice[] }>(`${path(key)}/practices${goal ? `?goal=${encodeURIComponent(goal)}` : ""}`),
  saveConduct: (key: string, conduct: Conduct) => api.put<{ conduct: Conduct }>(`${path(key)}/conduct`, conduct),
  fields: (key: string) => api.get<{ fields: CrmFieldRef[] }>(`${path(key)}/fields`),
  saveFields: (key: string, fields: CrmFieldRef[]) => api.put<{ fields: CrmFieldRef[] }>(`${path(key)}/fields`, { fields }),
  fieldValues: (key: string, contactId: string) =>
    api.get<{ values: CrmFieldValue[] }>(`${path(key)}/fields/values?contact_id=${encodeURIComponent(contactId)}`),
  publish: (key: string) => api.post<{ motions: Record<string, MotionStatus> }>(`${path(key)}/publish`),
  // Waits on transcription (audio) and up to two model calls, well past the default 20 s.
  structure: (key: string, kind: SourceKind, payload: string, name?: string) =>
    api.post<StructureResult>(
      `${path(key)}/structure`,
      { kind, payload, ...(name ? { name } : {}) },
      { timeoutMs: 120_000 },
    ),
  intake: (kind: SourceKind, payload: string, name?: string) =>
    api.post<IntakeResult>("/playbooks/structure", { kind, payload, ...(name ? { name } : {}) }, { timeoutMs: 120_000 }),
  // "Dile a Vocify": waits on transcription (audio) and a model call.
  fill: (key: string, source: FillSource, current: ReturnType<typeof draftPayload>, scope?: FillScope) =>
    api.post<FillResult>(`${path(key)}/fill`, { ...source, current, ...(scope ? { scope } : {}) }, { timeoutMs: 120_000 }),
  fillCompany: (source: FillSource, baseUpdatedAt: string | null, scope?: CompanyFillScope) =>
    api.post<CompanyFillResult>(
      "/playbooks/company/fill",
      { ...source, base_updated_at: baseUpdatedAt, ...(scope ? { scope } : {}) },
      { timeoutMs: 120_000 },
    ),
  // The text of a pasted text, PDF or audio note as it is (the company window's "Producto" area).
  readCompany: (source: FillSource) => api.post<{ text: string }>("/playbooks/company/read", source, { timeoutMs: 120_000 }),
  // Plan §16: switch a playbook off and on, delete it, and undo the delete.
  pause: (key: string) => api.post<PlaybookList>(`${path(key)}/pause`),
  resume: (key: string) => api.post<PlaybookList>(`${path(key)}/resume`),
  remove: (key: string) => api.delete<PlaybookList>(path(key)),
  restore: (key: string) => api.post<PlaybookList>(`${path(key)}/restore`),
  catalog: () => api.get<{ types: CatalogType[] }>("/playbooks/catalog"),
  qualificationTemplates: () => api.get<{ templates: QualificationTemplate[] }>("/playbooks/qualification-templates"),
  company: () => api.get<KnowledgeDoc>("/playbooks/company"),
  saveCompany: (knowledge: Knowledge, baseUpdatedAt: string | null) =>
    api.put<KnowledgeDoc>("/playbooks/company", { knowledge, base_updated_at: baseUpdatedAt }),
  addType: (body: { type_key: string; name: string; applies_to?: AppliesTo; channels?: LiveChannel[] }) =>
    api.post<PlaybookList>("/playbooks/types", body),
  // Types by channel: a type's name, channels and recognition sentence; Vocify's draft of the sentence.
  editType: (key: string, body: TypeEdit) => api.patch<PlaybookList>(`${path(key)}/type`, body),
  draftRecognize: (body: { name: string; channels: LiveChannel[]; language: "es" | "en" }) =>
    api.post<{ recognize: string | null }>("/playbooks/types/recognize", body, { timeoutMs: 15_000 }),
  typeStats: () => api.get<TypeStats>("/playbooks/type-stats"),
  saveRule: (key: string, appliesTo: AppliesTo) =>
    api.put<{ sales_motion_key: string; applies_to: AppliesTo }>(`${path(key)}/rule`, { applies_to: appliesTo }),
  dealStages: () => api.get<{ stages: { id: string; label: string }[] }>("/playbooks/deal-stages"),
  insights: (key: string, period: "week" | "month" = "month") =>
    api.get<PlaybookInsights>(`${path(key)}/insights?period=${period}`),
  changeMemoPlaybook: (memoId: string, key: string) =>
    api.post<{ sales_motion_key: string; playbook_version_id: string; status: string }>(
      `/memos/${encodeURIComponent(memoId)}/playbook`,
      { sales_motion_key: key },
    ),
  /** Dictation: the same transcription Ask uses. */
  transcribe: async (blob: Blob) => {
    // A few minutes of explaining the process takes longer to transcribe than an Ask question.
    const result = await api.post<{ text: string }>(
      "/ask/transcribe",
      { audio_base64: await blobBase64(blob) },
      { timeoutMs: 120_000 },
    );
    return result.text;
  },
};
