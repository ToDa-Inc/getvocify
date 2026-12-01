import { useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { CalendarClock, CheckCircle2, Circle, Search, UserRound } from "lucide-react";
import { VocifySpinner } from "@/components/ui/vocify-loader";
import { PREPS_KEY, prepsApi } from "@/features/preps/api";
import { useContactSearch, useRecentContacts } from "@/features/preps/hooks/useContactSearch";
import { calendarApi } from "@/lib/api/calendar";
import { useLanguage } from "@/lib/i18n";
import { THEME_TOKENS } from "@/lib/theme/tokens";
import { cn } from "@/lib/utils";
import { meetingWhen, prepPath } from "../when";

type Meeting = {
  id: string;
  title?: string | null;
  start_time: string;
  people: { name?: string | null; email: string; external: boolean; hubspot_contact_id?: string | null }[];
};

type Row = { id: string; name: string; sub?: string | null; when?: string | null; icon: ReactNode };

function Group({ title, rows, prepared, onOpen }: { title: string; rows: Row[]; prepared: Set<string>; onOpen: (row: Row) => void }) {
  const { t } = useLanguage();
  const copy = t.product.preps;
  if (rows.length === 0) return null;
  return (
    <section className="space-y-2">
      <h2 className={THEME_TOKENS.typography.groupTitle}>{title}</h2>
      <ul className={cn(THEME_TOKENS.cards.base, THEME_TOKENS.radius.card, "divide-y divide-[hsl(var(--hairline))] overflow-hidden")}>
        {rows.map((row) => {
          const ready = prepared.has(row.id);
          return (
            <li key={`${title}-${row.id}`}>
              <button
                type="button"
                onClick={() => onOpen(row)}
                className={cn("flex w-full items-center gap-3 px-4 py-3 text-left", THEME_TOKENS.interaction.rowHover)}
              >
                <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-secondary text-muted-foreground">{row.icon}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[15px] text-foreground">{row.name}</span>
                  {row.sub ? <span className="block truncate text-[13px] text-muted-foreground">{row.sub}</span> : null}
                </span>
                {row.when ? <span className="shrink-0 text-[13px] tabular-nums text-muted-foreground">{row.when}</span> : null}
                {ready ? (
                  <CheckCircle2 size={16} strokeWidth={1.75} className="shrink-0 text-success" aria-label={copy.ready} />
                ) : (
                  <Circle size={16} strokeWidth={1.5} className="shrink-0 text-muted-foreground/40" aria-label={copy.notReady} />
                )}
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/**
 * Preparación: one place for the next conversation with a contact, call or meeting alike: the calendar's next meetings,
 * the contacts already prepared and the recently contacted ones, with the CRM search on top. Each row opens that
 * contact's preparation.
 */
export function PrepListPage() {
  const { t } = useLanguage();
  const p = t.product;
  const copy = p.preps;
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const { hits, loading } = useContactSearch(query);
  const searching = query.trim().length >= 2;

  const upcoming = useQuery({ queryKey: ["calendar", "upcoming"], queryFn: calendarApi.upcoming, retry: false, staleTime: 60_000 });
  const preps = useQuery({ queryKey: [...PREPS_KEY, "list"], queryFn: prepsApi.list, retry: false });
  const recent = useRecentContacts(!searching);
  const prepared = useMemo(() => new Set((preps.data?.preps ?? []).map((x) => x.contact?.id).filter(Boolean) as string[]), [preps.data]);

  const meetings: Row[] = ((upcoming.data ?? []) as Meeting[]).flatMap((m) => {
    const guest = m.people.find((x) => x.external && x.hubspot_contact_id);
    return guest
      ? [{ id: guest.hubspot_contact_id as string, name: guest.name || guest.email, sub: m.title, when: meetingWhen(m.start_time, p.hourLocale),
           icon: <CalendarClock size={16} strokeWidth={1.5} aria-hidden="true" /> }]
      : [];
  });
  const shown = new Set(meetings.map((m) => m.id));
  const preparedRows: Row[] = (preps.data?.preps ?? [])
    .filter((x) => x.contact && !shown.has(x.contact.id))
    .map((x) => ({ id: x.contact!.id, name: x.contact!.name || x.name, sub: x.name, icon: <UserRound size={16} strokeWidth={1.5} aria-hidden="true" /> }));
  preparedRows.forEach((r) => shown.add(r.id));
  const recentRows: Row[] = recent
    .filter((c) => !shown.has(c.id))
    .map((c) => ({ id: c.id, name: c.name, sub: c.detail, icon: <UserRound size={16} strokeWidth={1.5} aria-hidden="true" /> }));
  const hitRows: Row[] = hits.map((h) => ({ id: h.id, name: h.name, sub: h.detail, icon: <UserRound size={16} strokeWidth={1.5} aria-hidden="true" /> }));

  const open = (row: Row) => navigate(prepPath(row.id), { state: { name: row.name, sub: row.sub ?? null, when: row.when ?? null } });

  return (
    <div className={cn("mx-auto max-w-3xl space-y-8", THEME_TOKENS.motion.fadeIn, "motion-reduce:animate-none")}>
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <h1 className={THEME_TOKENS.typography.pageTitle}>{copy.title}</h1>
        <label className="flex h-10 w-full items-center gap-2 rounded-full border border-border bg-card px-3.5 focus-within:ring-2 focus-within:ring-ring sm:w-80">
          <Search size={15} strokeWidth={1.5} className="shrink-0 text-muted-foreground" aria-hidden="true" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={copy.search}
            aria-label={copy.search}
            className="min-w-0 flex-1 bg-transparent text-[14px] text-foreground outline-none placeholder:text-muted-foreground/80"
          />
          {loading ? <VocifySpinner className="size-4" /> : null}
        </label>
      </div>

      {searching ? (
        hitRows.length > 0 ? (
          <Group title={copy.search} rows={hitRows} prepared={prepared} onOpen={open} />
        ) : loading ? null : (
          <div className="flex justify-center py-10 text-muted-foreground/40">
            <UserRound size={28} strokeWidth={1} aria-hidden="true" />
          </div>
        )
      ) : (
        <>
          <Group title={copy.upcoming} rows={meetings} prepared={prepared} onOpen={open} />
          <Group title={copy.prepared} rows={preparedRows} prepared={prepared} onOpen={open} />
          <Group title={copy.recent} rows={recentRows} prepared={prepared} onOpen={open} />
        </>
      )}
    </div>
  );
}
