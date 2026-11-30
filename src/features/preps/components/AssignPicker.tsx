import { useEffect, useRef, useState } from "react";
import { CalendarDays, Search, User, X } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { Input } from "@/components/ui/input";
import { VocifySpinner } from "@/components/ui/vocify-loader";
import { useAuth } from "@/features/auth";
import type { PrepContact, PrepMeeting } from "@/features/preps/api";
import { crmApi } from "@/lib/api/crm";
import { calendarApi } from "@/lib/api/calendar";
import type { ContactHit } from "@/lib/contact-panel";
import { useLanguage } from "@/lib/i18n";
import type { UpcomingMeeting } from "@/lib/meeting-heads-up";
import { THEME_TOKENS } from "@/lib/theme/tokens";
import { cn } from "@/lib/utils";

const SEARCH_DELAY_MS = 300;
const MIN_QUERY = 2;

export type Assignment = { contact: PrepContact | null; meeting: PrepMeeting | null };

const day = (iso: string, language: string) =>
  new Date(iso).toLocaleString(language === "EN" ? "en-GB" : "es-ES", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

/** Who a preparation is for: a CRM contact (found by name), or one of the rep's next meetings (and its guest). */
export function AssignPicker({ value, onChange }: { value: Assignment; onChange: (next: Assignment) => void }) {
  const { t, language } = useLanguage();
  const copy = t.product.preps;
  const { user } = useAuth();
  const calendarOn = Boolean(user?.company?.features?.includes("RECALL_BOT_ENABLED"));
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<ContactHit[]>([]);
  const [searching, setSearching] = useState(false);
  const latest = useRef("");
  const meetings = useQuery({ queryKey: ["preps", "upcoming"], queryFn: calendarApi.upcoming, enabled: calendarOn, staleTime: 60_000 });

  useEffect(() => {
    const q = query.trim();
    latest.current = q;
    if (q.length < MIN_QUERY) {
      setHits([]);
      return;
    }
    const timer = window.setTimeout(async () => {
      setSearching(true);
      try {
        const found = ((await crmApi.searchContacts(q)) ?? []) as ContactHit[];
        if (latest.current === q) setHits(found.filter((h) => h.contact_id));
      } catch {
        if (latest.current === q) setHits([]);
      } finally {
        if (latest.current === q) setSearching(false);
      }
    }, SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [query]);

  const pickMeeting = (m: UpcomingMeeting) => {
    const guest = m.people.find((p) => p.external && p.hubspot_contact_id) ?? m.people.find((p) => p.hubspot_contact_id);
    onChange({
      meeting: { id: m.id, title: m.title, start: m.start_time },
      contact: guest?.hubspot_contact_id ? { id: guest.hubspot_contact_id, name: guest.name ?? guest.email } : value.contact,
    });
  };

  if (value.contact || value.meeting) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        {value.contact ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-secondary/10 py-1 pl-2.5 pr-2 text-xs text-foreground">
            <User size={12} strokeWidth={1.5} className="text-muted-foreground" aria-label={copy.contact} />
            {value.contact.name || value.contact.id}
          </span>
        ) : null}
        {value.meeting ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-secondary/10 py-1 pl-2.5 pr-2 text-xs text-foreground" title={value.meeting.title ?? ""}>
            <CalendarDays size={12} strokeWidth={1.5} className="text-muted-foreground" aria-label={copy.meeting} />
            {day(value.meeting.start, language)}
          </span>
        ) : null}
        <button
          type="button"
          title={t.product.playbookEditorRemove}
          aria-label={t.product.playbookEditorRemove}
          onClick={() => onChange({ contact: null, meeting: null })}
          className="text-muted-foreground hover:text-foreground"
        >
          <X className="h-3.5 w-3.5" strokeWidth={1.5} />
        </button>
      </div>
    );
  }

  const upcoming = (meetings.data ?? []).filter((m) => m.people.some((p) => p.hubspot_contact_id)).slice(0, 5);
  return (
    <div className="space-y-2">
      <div className="relative">
        <Search className="absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground/40" strokeWidth={1.5} />
        <Input aria-label={copy.contact} value={query} onChange={(e) => setQuery(e.target.value)} className="h-9 rounded-full border-border/40 bg-background pl-10" />
        {searching ? <VocifySpinner size={12} className="absolute right-3.5 top-1/2 -translate-y-1/2" /> : null}
      </div>
      {hits.length > 0 ? (
        <ul className="space-y-0.5">
          {hits.slice(0, 8).map((h) => (
            <li key={h.contact_id!}>
              <button
                type="button"
                onClick={() => onChange({ contact: { id: h.contact_id!, name: h.name ?? null }, meeting: null })}
                className={cn("flex w-full items-center gap-2.5 rounded-lg px-3 py-1.5 text-left", THEME_TOKENS.interaction.rowHover)}
              >
                <User size={13} strokeWidth={1.5} className="flex-none text-muted-foreground" />
                <span className="truncate text-[13px] text-foreground">{h.name || h.contact_id}</span>
                {h.company_name ? <span className="truncate text-xs text-muted-foreground">{h.company_name}</span> : null}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {!query && upcoming.length > 0 ? (
        <ul className="space-y-0.5">
          {upcoming.map((m) => (
            <li key={m.id}>
              <button type="button" onClick={() => pickMeeting(m)} className={cn("flex w-full items-center gap-2.5 rounded-lg px-3 py-1.5 text-left", THEME_TOKENS.interaction.rowHover)}>
                <CalendarDays size={13} strokeWidth={1.5} className="flex-none text-muted-foreground" aria-label={copy.meeting} />
                <span className="flex-none text-xs tabular-nums text-muted-foreground">{day(m.start_time, language)}</span>
                <span className="truncate text-[13px] text-foreground">{m.title || m.people[0]?.name || m.people[0]?.email}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
