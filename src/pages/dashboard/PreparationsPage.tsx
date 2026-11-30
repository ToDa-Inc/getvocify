import { useState } from "react";
import { CalendarDays, FileText, Plus, User } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { VocifySpinner } from "@/components/ui/vocify-loader";
import { errorCode } from "@/features/playbooks/api";
import { prepsApi, prepsPageKey, type Prep } from "@/features/preps/api";
import { PrepCreateSheet } from "@/features/preps/components/PrepCreateSheet";
import { PrepSheet } from "@/features/preps/components/PrepSheet";
import { useLanguage } from "@/lib/i18n";
import { THEME_TOKENS } from "@/lib/theme/tokens";
import { cn } from "@/lib/utils";

const PAGE = 20;

/**
 * Preparaciones: how to run one sale, each assigned to a contact or a meeting. While it applies, the live assistant
 * follows it instead of the call type's playbook. Any member creates them (a rep prepares their own meetings).
 */
export default function PreparationsPage() {
  const { t, language } = useLanguage();
  const p = t.product;
  const [pages, setPages] = useState(1);
  const [creating, setCreating] = useState(false);
  const [open, setOpen] = useState<Prep | null>(null);
  const query = useQuery({
    queryKey: [...prepsPageKey(0), pages],
    queryFn: async () => {
      const out: Prep[] = [];
      let more = false;
      for (let i = 0; i < pages; i++) {
        const page = await prepsApi.list(i * PAGE, PAGE);
        out.push(...page.preps);
        more = page.more;
        if (!more) break;
      }
      return { preps: out, more };
    },
    retry: (count, error) => errorCode(error) !== "not_activated" && count < 1,
    placeholderData: (previous) => previous,
  });
  const date = (iso: string, withTime = false) =>
    new Date(iso).toLocaleString(language === "EN" ? "en-GB" : "es-ES", { day: "numeric", month: "short", ...(withTime ? { hour: "2-digit", minute: "2-digit" } : {}) });

  return (
    <main className={`mx-auto max-w-5xl space-y-6 ${THEME_TOKENS.motion.fadeIn}`}>
      <header className="flex items-center justify-between gap-4">
        <h1 className={THEME_TOKENS.typography.pageTitle}>{p.navPreps}</h1>
        <Button className="rounded-full" onClick={() => setCreating(true)}>
          <Plus size={15} strokeWidth={1.5} />
          {p.preps.new}
        </Button>
      </header>

      {query.isError ? (
        <p className="py-6 text-sm text-muted-foreground">{errorCode(query.error) === "not_activated" ? p.preps.unavailable : p.preps.loadError}</p>
      ) : !query.data ? (
        <div className="flex justify-center py-16">
          <VocifySpinner size={16} />
        </div>
      ) : (
        <>
          <ul className="divide-y divide-border/20">
            {query.data.preps.map((prep) => (
              <li key={prep.id}>
                <button
                  type="button"
                  onClick={() => setOpen(prep)}
                  className={cn("flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left", THEME_TOKENS.interaction.rowHover)}
                >
                  <FileText size={16} strokeWidth={1.5} className="flex-none text-beige" />
                  <span className="min-w-0 flex-1 truncate text-[14px] font-medium text-foreground">{prep.name}</span>
                  {prep.contact ? (
                    <span className="hidden min-w-0 max-w-[30%] items-center gap-1.5 text-xs text-muted-foreground sm:flex" title={p.preps.contact}>
                      <User size={12} strokeWidth={1.5} className="flex-none" />
                      <span className="truncate">{prep.contact.name || prep.contact.id}</span>
                    </span>
                  ) : null}
                  {prep.meeting ? (
                    <span className="flex flex-none items-center gap-1.5 text-xs tabular-nums text-muted-foreground" title={prep.meeting.title ?? p.preps.meeting}>
                      <CalendarDays size={12} strokeWidth={1.5} />
                      {date(prep.meeting.start, true)}
                    </span>
                  ) : null}
                  <span className="w-14 flex-none text-right text-xs tabular-nums text-muted-foreground/60">{date(prep.created_at)}</span>
                </button>
              </li>
            ))}
          </ul>
          {query.data.more ? (
            <div className="flex justify-center">
              <Button variant="ghost" className="rounded-full" disabled={query.isFetching} onClick={() => setPages((n) => n + 1)}>
                {query.isFetching ? <VocifySpinner size={12} /> : null}
                {p.preps.more}
              </Button>
            </div>
          ) : null}
        </>
      )}

      <PrepCreateSheet open={creating} onOpenChange={setCreating} onCreated={(prep) => { setCreating(false); setOpen(prep); }} />
      <PrepSheet prep={open} onOpenChange={(next) => !next && setOpen(null)} />
    </main>
  );
}
