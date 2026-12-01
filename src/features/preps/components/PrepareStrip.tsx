import { useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { CalendarClock, Check, ClipboardList } from "lucide-react";
import { PREPS_KEY, prepsApi } from "@/features/preps/api";
import { usePrefetchContacts } from "@/features/preps/hooks/useContactSearch";
import { calendarApi } from "@/lib/api/calendar";
import { useLanguage } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import { meetingWhen, prepPath } from "../when";

type Meeting = {
  id: string;
  title?: string | null;
  start_time: string;
  people: { name?: string | null; email: string; external: boolean; hubspot_contact_id?: string | null }[];
};

const MAX_CHIPS = 3;
const CHIP =
  "inline-flex h-8 max-w-[15rem] items-center gap-1.5 rounded-full border border-[hsl(var(--hairline))] bg-card/60 px-3 text-[13px] text-foreground/85 transition-colors hover:bg-secondary/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/**
 * Under Inicio's question box: the next meetings with someone in the CRM (a check once prepared), each opening its
 * preparation, and Preparación with how many are prepared.
 */
export function PrepareStrip() {
  const { t } = useLanguage();
  const p = t.product;
  const copy = p.preps;
  const navigate = useNavigate();
  usePrefetchContacts();
  const upcoming = useQuery({ queryKey: ["calendar", "upcoming"], queryFn: calendarApi.upcoming, retry: false, staleTime: 60_000 });
  const preps = useQuery({ queryKey: [...PREPS_KEY, "list"], queryFn: prepsApi.list, retry: false });
  const prepared = useMemo(() => new Set((preps.data?.preps ?? []).map((x) => x.contact?.id).filter(Boolean)), [preps.data]);

  const meetings = useMemo(
    () =>
      ((upcoming.data ?? []) as Meeting[]).flatMap((m) => {
        const guest = m.people.find((x) => x.external && x.hubspot_contact_id);
        return guest
          ? [{ id: guest.hubspot_contact_id as string, name: guest.name || guest.email, sub: m.title ?? null, when: meetingWhen(m.start_time, p.hourLocale) }]
          : [];
      }),
    [upcoming.data, p.hourLocale],
  );

  return (
    <div className="flex flex-wrap items-center justify-center gap-2">
      {meetings.slice(0, MAX_CHIPS).map((m) => (
        <button key={m.id} type="button" className={CHIP} onClick={() => navigate(prepPath(m.id), { state: m })}>
          {prepared.has(m.id) ? (
            <Check size={13} strokeWidth={2} className="shrink-0 text-success" aria-hidden="true" />
          ) : (
            <CalendarClock size={13} strokeWidth={1.5} className="shrink-0 text-muted-foreground" aria-hidden="true" />
          )}
          <span className="shrink-0 tabular-nums text-muted-foreground">{m.when}</span>
          <span className="truncate">{m.name}</span>
        </button>
      ))}
      <button type="button" className={cn(CHIP, "gap-2")} onClick={() => navigate("/dashboard/prep")}>
        <ClipboardList size={14} strokeWidth={1.5} className="shrink-0 text-muted-foreground" aria-hidden="true" />
        {copy.title}
        {prepared.size > 0 ? <span className="tabular-nums text-muted-foreground">{prepared.size}</span> : null}
      </button>
    </div>
  );
}
