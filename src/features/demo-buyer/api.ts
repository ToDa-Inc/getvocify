import { api } from "@/shared/lib/api-client";
import type { DemoTurn } from "@/lib/demo-session";

export type DemoLanguage = "es" | "en";

export interface DemoPersona {
  name: string;
  gender: "male" | "female";
  role: string;
  company: string;
  background: string;
}

export interface DemoClip {
  id: string;
  label: string;
  line: string;
  /** Absent on a buyer read back from the list: the audio is only kept by the page that made it. */
  audio_b64?: string;
}

/** A demo buyer as the list shows it (backend services/demo_profile.py public). */
export interface DemoBuyer {
  id: string;
  /** The company being demoed. */
  name: string;
  /** Who the buyer is: "Ramón Castillo · INDOTEL". */
  prospect: string | null;
  /** Offered in the island's call menu. */
  active: boolean;
  scenario: DemoScenario | null;
  created_at: string;
}

export interface DemoScenario {
  /** The buyer this scenario made (a new scenario only). */
  buyer?: DemoBuyer;
  persona: DemoPersona;
  /** What the buyer knows about their own work, told only when asked ("Topic: detail"): the live voice's brief. */
  brief?: string[];
  voice: string;
  language: DemoLanguage;
  opening: DemoClip;
  objections: DemoClip[];
}

export interface DemoScenarioRequest {
  offer: string;
  niche: string;
  company: string | null;
  prospect_name: string | null;
  /** The company being demoed, as read from its website: live help answers as it. */
  seller_company: string | null;
  knowledge: DemoKnowledge | null;
  facts: string[];
  language: DemoLanguage;
}

export interface DemoReply {
  line: string;
  audio_b64: string;
}

export interface DemoKnowledge {
  value_short: string;
  differentiators: string[];
  proofs: { customer: string; change: string }[];
}

export interface DemoUrlAnalysis {
  company: string;
  offer: string;
  /** Who the company sells to. */
  buyer: string;
  knowledge: DemoKnowledge;
  facts: string[];
}

export const demoBuyerApi = {
  analyzeUrl: (url: string) => api.post<DemoUrlAnalysis>("/demo/analyze-url", { url }),
  buyers: () => api.get<{ buyers: DemoBuyer[] }>("/demo/buyers"),
  setActive: (id: string, active: boolean) => api.patch<{ buyer: DemoBuyer }>(`/demo/buyers/${encodeURIComponent(id)}`, { active }),
  setBrief: (id: string, brief: string[]) => api.patch<{ buyer: DemoBuyer }>(`/demo/buyers/${encodeURIComponent(id)}`, { brief }),
  remove: (id: string) => api.delete(`/demo/buyers/${encodeURIComponent(id)}`),
  createScenario: (body: DemoScenarioRequest) => api.post<DemoScenario>("/demo/scenario", body),
  reply: (scenario: DemoScenario, history: DemoTurn[], sellerText: string) =>
    api.post<DemoReply>("/demo/reply", {
      persona: scenario.persona,
      language: scenario.language,
      voice: scenario.voice,
      history,
      seller_text: sellerText,
    }),
};
