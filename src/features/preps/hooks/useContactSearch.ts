import { useEffect, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { crmApi } from "@/lib/api/crm";
import { api } from "@/shared/lib/api-client";

type Hit = { contact_id: string; name?: string | null; email?: string | null; jobtitle?: string | null };
export type ContactHit = { id: string; name: string; detail: string | null };

const PROVIDER_KEY = ["crm-search-provider"] as const;
const RECENT_KEY = ["crm-contacts-recent"] as const;
const MINUTES = 60_000;

function useDebounced<T>(value: T, ms: number) {
  const [out, setOut] = useState(value);
  useEffect(() => {
    const id = window.setTimeout(() => setOut(value), ms);
    return () => window.clearTimeout(id);
  }, [value, ms]);
  return out;
}

/** Which CRM the picker searches: the primary connection, else the only one; HubSpot when it cannot be told. Read once
 * (not before every search, which cost two requests per keystroke). */
async function searchProvider(): Promise<"hubspot" | "pipedrive"> {
  try {
    const [prefs, { connections }] = await Promise.all([crmApi.getCrmPreferences(), crmApi.listConnections()]);
    const ok = (connections || []).filter((c) => c.status === "connected");
    const target = ok.find((c) => c.id === prefs.primary_crm_connection_id) ?? (ok.length === 1 ? ok[0] : undefined);
    return target?.provider === "pipedrive" ? "pipedrive" : "hubspot";
  } catch {
    return "hubspot";
  }
}

function search(provider: "hubspot" | "pipedrive", q: string) {
  return provider === "pipedrive"
    ? api.get<Hit[]>(`/crm/pipedrive/search/persons?q=${encodeURIComponent(q)}`)
    : api.get<Hit[]>(`/crm/hubspot/search/contacts?q=${encodeURIComponent(q)}`);
}

const shown = (rows: Hit[] | undefined): ContactHit[] =>
  (rows ?? [])
    .map((h) => ({ id: h.contact_id, name: (h.name || h.email || "").trim(), detail: h.jobtitle || h.email || null }))
    .filter((h) => h.name);

function useProvider() {
  return useQuery({ queryKey: PROVIDER_KEY, queryFn: searchProvider, staleTime: 10 * MINUTES });
}

/** The contacts last contacted (HubSpot), for a picker before anything is typed. `prefetch` warms it so it opens filled. */
export function useRecentContacts(enabled = true) {
  const provider = useProvider();
  const recent = useQuery({
    queryKey: RECENT_KEY,
    queryFn: () => search("hubspot", ""),
    enabled: enabled && provider.data === "hubspot",
    staleTime: 5 * MINUTES,
  });
  return shown(recent.data);
}

/** Warms the CRM and the recent contacts (Inicio does it on load, so the panel and the @ open with them). */
export function usePrefetchContacts() {
  const client = useQueryClient();
  useEffect(() => {
    void client.fetchQuery({ queryKey: PROVIDER_KEY, queryFn: searchProvider, staleTime: 10 * MINUTES }).then((provider) => {
      if (provider === "hubspot")
        void client.prefetchQuery({ queryKey: RECENT_KEY, queryFn: () => search("hubspot", ""), staleTime: 5 * MINUTES });
    });
  }, [client]);
}

/** CRM contacts matching a name, email or phone (the connected CRM's own search), from two characters on. While the
 * next results load, the last ones stay on screen. Shared by the Ask composer's @ and the preparation panel. */
export function useContactSearch(query: string | null) {
  const provider = useProvider();
  const q = useDebounced((query ?? "").trim(), 150);
  const result = useQuery({
    queryKey: ["crm-contact-search", provider.data, q],
    queryFn: () => search(provider.data ?? "hubspot", q),
    enabled: q.length >= 2 && Boolean(provider.data),
    staleTime: MINUTES,
    placeholderData: keepPreviousData,
  });
  const active = (query ?? "").trim().length >= 2;
  return {
    hits: active ? shown(result.data) : [],
    loading: active && !result.data,
    searched: active && Boolean(result.data) && !result.isPlaceholderData,
  };
}
