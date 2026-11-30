import { useEffect, useMemo, useRef, useState } from "react";
import { Building2, CircleDollarSign, Plus, Search, User, X, type LucideIcon } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Input } from "@/components/ui/input";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { VocifySpinner } from "@/components/ui/vocify-loader";
import { errorCode, playbooksApi, type CrmFieldRef, type CrmObject } from "@/features/playbooks/api";
import { SaveStatus } from "@/features/playbooks/components/SaveStatus";
import { fieldsKey } from "@/features/playbooks/keys";
import { useIntegrations } from "@/features/integrations/hooks/useIntegrations";
import { crmApi, type CRMSchema } from "@/lib/api/crm";
import { useLanguage } from "@/lib/i18n";
import type { SaveState } from "@/lib/playbook-doc";
import { THEME_TOKENS } from "@/lib/theme/tokens";
import { cn } from "@/lib/utils";

/** The same limit as the API (services/playbooks/crm_fields.py). */
const MAX_FIELDS = 8;
const SAVE_DELAY_MS = 600;
const RESULTS = 12;
const OBJECTS: { id: CrmObject; icon: LucideIcon }[] = [
  { id: "contacts", icon: User },
  { id: "companies", icon: Building2 },
  { id: "deals", icon: CircleDollarSign },
];
const iconOf = (object: CrmObject) => OBJECTS.find((o) => o.id === object)!.icon;

/** The company's connected CRM the live brain reads: HubSpot first, else Pipedrive (backend routing.crm_connection). */
function useCrm(): "hubspot" | "pipedrive" | null | undefined {
  const integrations = useIntegrations();
  if (!integrations.data) return integrations.isError ? null : undefined;
  const connected = integrations.data.filter((c) => c.status === "connected").map((c) => c.provider);
  return connected.includes("hubspot") ? "hubspot" : connected.includes("pipedrive") ? "pipedrive" : null;
}

/**
 * «Campos»: the CRM fields of the contact, its company or its deal that the live assistant reads before each call of
 * this type. Their current values are context it can cite, and the criteria of «Cómo trabajamos» can name them. Like
 * «Cómo trabajamos» it is not drafted and published: it saves as it changes and applies from the next call.
 */
export function PlaybookFields({ motionKey }: { motionKey: string }) {
  const { t } = useLanguage();
  const copy = t.product.pb2;
  const queryClient = useQueryClient();
  const crm = useCrm();
  const key = fieldsKey(motionKey);
  const query = useQuery({
    queryKey: key,
    queryFn: () => playbooksApi.fields(motionKey),
    retry: (count, error) => errorCode(error) !== "not_activated" && count < 1,
  });
  const [object, setObject] = useState<CrmObject>("contacts");
  const schema = useQuery({
    queryKey: ["playbook-fields-schema", crm, object],
    queryFn: (): Promise<CRMSchema> => (crm === "pipedrive" ? crmApi.getPipedriveSchema(object) : crmApi.getSchema(object)),
    enabled: Boolean(crm),
    staleTime: 10 * 60_000,
  });
  const [fields, setFields] = useState<CrmFieldRef[] | null>(null);
  const [search, setSearch] = useState("");
  const [state, setState] = useState<SaveState>("idle");
  const [dirty, setDirty] = useState(false);
  const timer = useRef<number | null>(null);
  const pending = useRef<CrmFieldRef[] | null>(null);

  useEffect(() => {
    if (query.data && fields === null) setFields(query.data.fields);
  }, [query.data, fields]);

  const save = async (next: CrmFieldRef[]) => {
    setState("saving");
    try {
      await playbooksApi.saveFields(motionKey, next);
      if (pending.current === next) {
        pending.current = null;
        setDirty(false);
      }
      setState("saved");
    } catch {
      setState("error");
    }
  };

  // Leaving the tab with a change not yet saved: it is saved now.
  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
      if (pending.current) void playbooksApi.saveFields(motionKey, pending.current).catch(() => undefined);
    },
    [motionKey],
  );

  const change = (next: CrmFieldRef[]) => {
    setFields(next);
    setDirty(true);
    pending.current = next;
    queryClient.setQueryData(key, { fields: next });
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      timer.current = null;
      void save(next);
    }, SAVE_DELAY_MS);
  };

  const results = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q || !schema.data || !fields) return [];
    return schema.data.properties
      .filter((p) => !fields.some((f) => f.object === object && f.name === p.name))
      .filter((p) => p.label.toLowerCase().includes(q) || p.name.toLowerCase().includes(q))
      .slice(0, RESULTS);
  }, [search, schema.data, fields, object]);

  if (query.isError) {
    const unavailable = errorCode(query.error) === "not_activated";
    return <p className="py-6 text-sm text-muted-foreground">{unavailable ? copy.conductUnavailable : copy.conductLoadError}</p>;
  }
  if (crm === null) {
    return (
      <Link to="/dashboard/settings/integrations" className="inline-flex py-6 text-sm text-beige underline-offset-2 hover:underline">
        {copy.fieldsConnect}
      </Link>
    );
  }
  if (!fields || crm === undefined) {
    return (
      <div className="flex justify-center py-10">
        <VocifySpinner size={16} />
      </div>
    );
  }

  const full = fields.length >= MAX_FIELDS;
  const retry = () => void save(fields);

  return (
    <section aria-label={copy.blocks.fields} className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
        <div className="flex flex-wrap items-center gap-2" role="tablist" aria-label={copy.blocks.fields}>
          {OBJECTS.map(({ id, icon: Icon }) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={object === id}
              onClick={() => {
                setObject(id);
                setSearch("");
              }}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[12px] transition-all",
                object === id ? "border-beige/40 bg-beige/15 text-beige" : "border-border/30 bg-secondary/5 text-muted-foreground hover:border-border/50",
              )}
            >
              <Icon size={13} strokeWidth={1.5} />
              {copy.fieldObjects[id]}
              <span className="tabular-nums opacity-50">{fields.filter((f) => f.object === id).length}</span>
            </button>
          ))}
        </div>
        <SaveStatus state={state} dirty={dirty} onRetry={retry} onReload={retry} />
      </div>

      <Tooltip>
        <TooltipTrigger asChild>
          <div className="relative">
            <Search className="absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground/40" strokeWidth={1.5} />
            <Input
              aria-label={copy.fieldsSearch}
              value={search}
              disabled={full}
              onChange={(event) => setSearch(event.target.value)}
              className="h-9 rounded-full border-border/40 bg-background pl-10"
            />
            {schema.isFetching ? <VocifySpinner size={12} className="absolute right-3.5 top-1/2 -translate-y-1/2" /> : null}
          </div>
        </TooltipTrigger>
        {full ? <TooltipContent>{copy.fieldsMax.replace("{n}", String(MAX_FIELDS))}</TooltipContent> : null}
      </Tooltip>

      {results.length > 0 ? (
        <div className="flex flex-wrap gap-1.5 border-b border-dashed border-border/60 pb-3">
          {results.map((p) => (
            <button
              key={p.name}
              type="button"
              title={p.name}
              onClick={() => {
                change([...fields, { object, name: p.name, label: p.label }]);
                setSearch("");
              }}
              className="inline-flex items-center gap-1 rounded-full border border-border/60 px-2.5 py-1 text-xs text-muted-foreground hover:text-foreground"
            >
              <Plus className="h-3 w-3" strokeWidth={1.5} />
              {p.label}
            </button>
          ))}
        </div>
      ) : null}

      {fields.length > 0 ? (
        <ul className="space-y-1">
          {fields.map((f) => {
            const Icon = iconOf(f.object);
            return (
              <li key={`${f.object}:${f.name}`} className={cn("flex items-center gap-2.5 rounded-xl px-3 py-2", THEME_TOKENS.interaction.rowHover)}>
                <Icon size={14} strokeWidth={1.5} className="flex-none text-muted-foreground" aria-label={copy.fieldObjects[f.object]} />
                <span className="min-w-0 flex-1 truncate text-[13px] text-foreground" title={f.name}>
                  {f.label}
                </span>
                <button
                  type="button"
                  title={t.product.playbookEditorRemove}
                  aria-label={`${t.product.playbookEditorRemove} ${f.label}`}
                  onClick={() => change(fields.filter((x) => !(x.object === f.object && x.name === f.name)))}
                  className="text-muted-foreground hover:text-foreground"
                >
                  <X className="h-3.5 w-3.5" strokeWidth={1.5} />
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
