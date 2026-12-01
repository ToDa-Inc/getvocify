import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  Archive,
  ArrowLeft,
  ListOrdered,
  CircleHelp,
  Clock,
  Target,
  ChevronDown,
  Briefcase,
  Building2,
  CalendarClock,
  CircleDashed,
  History,
  Paperclip,
  Plus,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { IconAction } from "@/components/ui/icon-action";
import { Skeleton } from "@/components/ui/skeleton";
import { VocifySpinner } from "@/components/ui/vocify-loader";
import {
  PREPS_KEY,
  prepContextKey,
  prepForContactKey,
  prepsApi,
  type Prep,
  type PrepStep,
} from "@/features/preps/api";
import { TypeMenu, usePrepTypes } from "@/features/preps/components/ContactPrep";
import AskThread from "@/features/ask/components/AskThread";
import { useAskConversation } from "@/features/ask/hooks/useAskConversation";
import { prepChatId } from "@/features/preps/when";
import { useLanguage } from "@/lib/i18n";
import { THEME_TOKENS } from "@/lib/theme/tokens";
import { cn } from "@/lib/utils";

type Copy = ReturnType<typeof useLanguage>["t"]["product"]["preps"];

/** A text that reads as text until clicked, then edits in place; saved on blur when it changed. */
function Editable({
  value,
  placeholder,
  className,
  multiline = false,
  disabled,
  onSave,
}: {
  value: string;
  placeholder: string;
  className?: string;
  multiline?: boolean;
  disabled?: boolean;
  onSave: (next: string) => void;
}) {
  const [draft, setDraft] = useState(value);
  const area = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    setDraft(value);
  }, [value]);
  useLayoutEffect(() => {
    const node = area.current;
    if (!node) return;
    node.style.height = "auto";
    node.style.height = `${node.scrollHeight}px`;
  }, [draft]);
  return (
    <textarea
      ref={area}
      rows={1}
      value={draft}
      disabled={disabled}
      placeholder={placeholder}
      aria-label={placeholder}
      onChange={(event) => setDraft(multiline ? event.target.value : event.target.value.replace(/\n/g, " "))}
      onKeyDown={(event) => {
        if (event.key === "Enter" && !multiline) {
          event.preventDefault();
          event.currentTarget.blur();
        }
        if (event.key === "Escape") {
          setDraft(value);
          event.currentTarget.blur();
        }
      }}
      onBlur={() => {
        const next = draft.trim();
        if (next !== value.trim()) onSave(next);
      }}
      className={cn(
        "-mx-1.5 block w-[calc(100%+0.75rem)] resize-none overflow-hidden rounded-md bg-transparent px-1.5 py-0.5 outline-none transition-colors",
        "placeholder:text-muted-foreground/50 hover:bg-secondary/40 focus:bg-secondary/50 disabled:opacity-60",
        className,
      )}
    />
  );
}

function Section({ icon, title, action, dim = false, children }: { icon: ReactNode; title: string; action?: ReactNode; dim?: boolean; children: ReactNode }) {
  return (
    <section className={cn(THEME_TOKENS.cards.base, THEME_TOKENS.radius.card, "p-5")} aria-busy={dim || undefined}>
      <header className="mb-4 flex items-center gap-2">
        <span className="text-muted-foreground">{icon}</span>
        <h2 className={cn(THEME_TOKENS.typography.sectionTitle, "flex-1")}>{title}</h2>
        {dim ? <VocifySpinner className="size-4" /> : action}
      </header>
      <div className={cn("transition-opacity duration-300", dim && "pointer-events-none opacity-50")}>{children}</div>
    </section>
  );
}

function slug(text: string, taken: Set<string>) {
  const base = text.toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 40) || "paso";
  let id = base;
  for (let i = 2; taken.has(id); i += 1) id = `${base}_${i}`;
  return id;
}

/**
 * One contact's preparation, at /dashboard/prep/:contactId: what Vocify already knows (CRM, deals, earlier
 * conversations), what the rep loaded, the steps with their questions and the likely objections. The three blocks are
 * what the island uses in the call: Contexto (what the cards may cite), Pasos (its Pasos tab), Objeciones (the answers).
 */
export function PrepPage() {
  const { contactId = "" } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { t } = useLanguage();
  const copy = t.product.preps;
  const arrived = (location.state ?? {}) as { name?: string; sub?: string | null; when?: string | null };

  const context = useQuery({ queryKey: prepContextKey(contactId), queryFn: () => prepsApi.context(contactId), staleTime: 5 * 60_000, retry: false });
  const prepQuery = useQuery({ queryKey: prepForContactKey(contactId), queryFn: () => prepsApi.forContact(contactId), retry: false });
  const prep = prepQuery.data?.prep ?? null;
  const types = usePrepTypes();
  const [picked, setPicked] = useState<string | null>(null);
  const motion = prep?.motion_key ?? picked ?? prepQuery.data?.motion_key ?? null;
  const [busy, setBusy] = useState(false);

  // The preparation's own conversation with Vocify: one per contact, kept on this device.
  const [chatId] = useState(() => prepChatId(contactId));
  const nameRef = useRef("");
  const chat = useAskConversation({ pinnedId: chatId, turnExtras: () => ({ prep: { id: contactId, name: nameRef.current } }) });
  const [folded, setFolded] = useState(false);
  const wasBusy = useRef(false);
  useEffect(() => {
    // An answer just landed: the document reads what it applied, and what it changed is lit.
    if (wasBusy.current && !chat.busy) {
      void queryClient.invalidateQueries({ queryKey: prepForContactKey(contactId) });
      void queryClient.invalidateQueries({ queryKey: [...PREPS_KEY, "list"] });
      const last = chat.thread.messages[chat.thread.messages.length - 1];
      const card = last?.cards?.find((c) => c.kind === "prep") as { changed?: string[] } | undefined;
      if (card?.changed?.length) setChanged(new Set(card.changed));
    }
    wasBusy.current = chat.busy;
  }, [chat.busy, chat.thread.messages, contactId, queryClient]);
  const talked = chat.thread.messages.length > 0;

  const contact = context.data?.contact;
  const name = contact?.name || prep?.contact?.name || arrived.name || "";
  nameRef.current = name;
  const known = context.data?.known ?? [];
  // A fact the preparation took from the history is already listed: shown once.
  const same = (text: string) => text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const knownSet = new Set(known.map((line) => same(line.text)));
  const facts = (prep?.context ?? []).filter((fact) => fact.kind !== "pending" && !knownSet.has(same(fact.text)));

  const show = (next: Prep | null) => {
    queryClient.setQueryData(prepForContactKey(contactId), { prep: next, motion_key: next?.motion_key ?? null });
    void queryClient.invalidateQueries({ queryKey: [...PREPS_KEY, "list"] });
  };
  // What the last message changed, lit for a few seconds so the rep sees where it went.
  const [changed, setChanged] = useState<Set<string>>(new Set());
  useEffect(() => {
    if (!changed.size) return;
    const id = window.setTimeout(() => setChanged(new Set()), 6000);
    return () => window.clearTimeout(id);
  }, [changed]);
  const run = async (work: () => Promise<{ prep: Prep; changed?: string[] } | void>) => {
    setBusy(true);
    try {
      const out = await work();
      if (out) {
        show(out.prep);
        setChanged(new Set(out.changed ?? []));
      }
      return true;
    } catch {
      toast.error(copy.buildFailed);
      return false;
    } finally {
      setBusy(false);
    }
  };
  // With nothing loaded yet: asked in the chat, so the answer says what it built and what is missing.
  const buildFromHistory = () => chat.send(copy.buildAsk);
  const retype = (key: string) => {
    if (key === motion) return;
    if (!prep) {
      setPicked(key);
      return;
    }
    void run(() => prepsApi.create(null, { addsTo: prep.id, motionKey: key }));
  };
  const save = async (body: Parameters<typeof prepsApi.patch>[1]) => {
    if (!prep) return;
    try {
      show((await prepsApi.patch(prep.id, body)).prep);
    } catch {
      toast.error(copy.saveFailed);
    }
  };
  const archive = () =>
    run(async () => {
      if (!prep) return;
      await prepsApi.archive(prep.id);
      setPicked(null);
      show(null);
    });

  const goal = prep?.conduct?.goal ?? "";
  const steps = prep?.steps ?? [];
  // A preparation always keeps at least one milestone: the call runs on them.
  const setSteps = (next: PrepStep[]) => (next.length ? void save({ steps: next }) : undefined);
  const pending = (prep?.context ?? []).filter((c) => c.kind === "pending");
  const unknowns = prep?.qualification ?? [];
  const setUnknowns = (next: { criterion_id: string; label: string }[]) => void save({ qualification: next });
  const [adding, setAdding] = useState("");

  // The first build has nothing to show yet; an update keeps the document on screen, dimmed, until it lands.
  const building = busy && !prep ? (
    <div className="flex items-center gap-2 py-6 text-muted-foreground">
      <VocifySpinner className="size-4" />
    </div>
  ) : null;
  const updating = busy && Boolean(prep);

  return (
    <div className={cn("mx-auto max-w-3xl space-y-5 pb-16", THEME_TOKENS.motion.fadeIn, "motion-reduce:animate-none")}>
      <div className="flex items-start gap-3">
        <IconAction label={copy.back} onClick={() => navigate("/dashboard/prep")}>
          <ArrowLeft size={18} strokeWidth={1.5} />
        </IconAction>
        <div className="min-w-0 flex-1 pt-0.5">
          {name ? (
            <h1 className="truncate text-[1.75rem] font-normal leading-tight tracking-tight text-foreground">{name}</h1>
          ) : (
            <Skeleton className="h-8 w-56" />
          )}
          <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[13.5px] text-muted-foreground">
            {contact?.title ? <span>{contact.title}</span> : null}
            {contact?.company ? (
              <span className="inline-flex items-center gap-1.5">
                <Building2 size={13} strokeWidth={1.5} aria-hidden="true" />
                {contact.company}
              </span>
            ) : null}
            {arrived.when ? (
              <span className="inline-flex items-center gap-1.5">
                <CalendarClock size={13} strokeWidth={1.5} aria-hidden="true" />
                {arrived.when}
              </span>
            ) : null}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1 pt-1.5">
          {types.length ? <TypeMenu value={motion} options={types} disabled={busy} label={copy.type} onPick={retype} /> : null}
          {prep ? (
            <IconAction label={copy.archive} disabled={busy} onClick={() => void archive()}>
              <Archive size={16} strokeWidth={1.5} />
            </IconAction>
          ) : null}
        </div>
      </div>

      <div className="relative">
        {talked ? (
          <button
            type="button"
            onClick={() => setFolded((now) => !now)}
            aria-expanded={!folded}
            aria-label={copy.message}
            className="absolute -top-1 right-3 z-10 inline-flex size-7 items-center justify-center rounded-full text-muted-foreground hover:bg-secondary/60 hover:text-foreground"
          >
            <ChevronDown size={15} strokeWidth={1.75} className={cn("transition-transform", !folded && "rotate-180")} />
          </button>
        ) : null}
        <div
          className={cn(
            "transition-[height] duration-300 motion-reduce:transition-none",
            talked && !folded ? cn(THEME_TOKENS.cards.base, THEME_TOKENS.radius.card, "h-[420px]") : "[&_[role=log]]:hidden",
          )}
        >
          <AskThread conversation={chat} files placeholder={copy.message} empty={() => null} visible />
        </div>
      </div>

      <Section
        dim={updating}
        icon={<Target size={16} strokeWidth={1.5} />}
        title={copy.goalTitle}
        action={
          prep ? null : (
            <Button type="button" size="sm" disabled={busy || chat.busy || context.isPending} onClick={() => void buildFromHistory()}>
              {copy.build}
            </Button>
          )
        }
      >
        {building ??
          (prep ? (
            <div className={cn("rounded-lg transition-colors duration-700", changed.has("goal") && "bg-beige/10")}>
              <Editable
                value={goal}
                placeholder={copy.goal}
                className="text-[17px] leading-snug text-foreground"
                onSave={(next) => void save({ conduct: { ...(prep.conduct ?? {}), goal: next } as Prep["conduct"] })}
              />
            </div>
          ) : (
            <p className="text-[15px] text-muted-foreground/50">{copy.goal}</p>
          ))}
      </Section>

      {prep ? (
        <Section dim={updating} icon={<ListOrdered size={16} strokeWidth={1.5} />} title={copy.steps}>
          <ol className="space-y-2.5">
            {steps.map((step, index) => (
              <li
                key={step.step_id}
                className={cn("group -mx-2 flex gap-3 rounded-lg px-2 py-1 transition-colors duration-700", changed.has(step.step_id) && "bg-beige/10")}
              >
                <span className="w-4 shrink-0 pt-1 text-[13px] tabular-nums text-muted-foreground">{index + 1}</span>
                <div className="min-w-0 flex-1">
                  <Editable
                    value={step.label}
                    placeholder={copy.stepName}
                    className="text-[14.5px] font-medium text-foreground"
                    onSave={(label) => setSteps(steps.map((x) => (x.step_id === step.step_id ? { ...x, label: label || x.label } : x)))}
                  />
                  <Editable
                    value={step.criterion ?? ""}
                    placeholder={copy.doneWhen}
                    className="text-[13.5px] leading-snug text-muted-foreground"
                    onSave={(criterion) => setSteps(steps.map((x) => (x.step_id === step.step_id ? { ...x, criterion } : x)))}
                  />
                </div>
                {steps.length > 1 ? (
                  <IconAction label={copy.remove} onClick={() => setSteps(steps.filter((x) => x.step_id !== step.step_id))}>
                    <X size={14} strokeWidth={1.5} className="opacity-0 transition-opacity group-hover:opacity-100" />
                  </IconAction>
                ) : null}
              </li>
            ))}
          </ol>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="mt-2"
            onClick={() => setSteps([...steps, { step_id: slug(`${copy.stepName} ${steps.length + 1}`, new Set(steps.map((x) => x.step_id))), label: copy.stepName, criterion: "" }])}
          >
            <Plus size={14} strokeWidth={1.75} />
            {copy.addStep}
          </Button>
        </Section>
      ) : null}

      <Section icon={<History size={16} strokeWidth={1.5} />} title={copy.context}>
        <div className="space-y-4">
          {context.data?.deals.length ? (
            <div className="flex flex-wrap gap-2">
              {context.data.deals.map((deal) => (
                <span key={deal.name} className="inline-flex h-8 items-center gap-1.5 rounded-full bg-secondary/60 px-3 text-[13px] text-foreground/85">
                  <Briefcase size={13} strokeWidth={1.5} className="text-muted-foreground" aria-hidden="true" />
                  <span className="max-w-[14rem] truncate">{deal.name}</span>
                  {deal.stage ? <span className="text-muted-foreground">{deal.stage}</span> : null}
                </span>
              ))}
            </div>
          ) : null}

          {context.isPending ? (
            <div className="space-y-2">
              <Skeleton className="h-4 w-4/5" />
              <Skeleton className="h-4 w-3/5" />
              <Skeleton className="h-4 w-2/3" />
            </div>
          ) : known.length || facts.length ? (
            <ul className="space-y-2">
              {known.map((line) => (
                <li key={line.text} className="flex items-start gap-2.5 text-[14px] leading-snug text-foreground/85">
                  <History size={13} strokeWidth={1.5} className="mt-[3px] shrink-0 text-muted-foreground/60" aria-hidden="true" />
                  <span className="min-w-0 flex-1">{line.text}</span>
                  {line.at ? (
                    <span className="shrink-0 text-[12.5px] tabular-nums text-muted-foreground">
                      {new Intl.DateTimeFormat(t.product.hourLocale, { day: "numeric", month: "short" }).format(new Date(line.at))}
                    </span>
                  ) : null}
                </li>
              ))}
              {facts.map((fact) => (
                <li
                  key={fact.text}
                  className={cn("-mx-2 flex items-start gap-2.5 rounded-lg px-2 text-[14px] leading-snug text-foreground/85 transition-colors duration-700",
                    changed.has(`fact:${fact.text}`) && "bg-beige/10")}
                >
                  <Paperclip size={13} strokeWidth={1.5} className="mt-[3px] shrink-0 text-muted-foreground/60" aria-hidden="true" />
                  <span className="min-w-0 flex-1">{fact.text}</span>
                  {fact.approx ? (
                    <CircleDashed size={13} strokeWidth={1.5} className="mt-[3px] shrink-0 text-warning" aria-label={copy.approx}>
                      <title>{copy.approx}</title>
                    </CircleDashed>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}

          {pending.length ? (
            <div className="border-t border-[hsl(var(--hairline))] pt-4">
              <h3 className={cn(THEME_TOKENS.typography.fieldLabel, "mb-2")}>{copy.pending}</h3>
              <ul className="space-y-2">
                {pending.map((line) => (
                  <li
                    key={line.text}
                    className={cn("-mx-2 flex items-start gap-2.5 rounded-lg px-2 text-[14px] leading-snug text-foreground/85 transition-colors duration-700",
                      changed.has(`fact:${line.text}`) && "bg-beige/10")}
                  >
                    <Clock size={13} strokeWidth={1.5} className="mt-[3px] shrink-0 text-warning" aria-hidden="true" />
                    <span className="min-w-0 flex-1">{line.text}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </Section>

      {prep ? (
        <Section dim={updating} icon={<CircleHelp size={16} strokeWidth={1.5} />} title={copy.unknowns}>
          <div className="flex flex-wrap items-center gap-2">
            {unknowns.map((q) => (
              <span
                key={q.criterion_id}
                className={cn("group inline-flex h-8 items-center gap-1 rounded-full border border-dashed border-border pl-3 pr-1 text-[13.5px] text-foreground/85 transition-colors duration-700",
                  changed.has(q.criterion_id) && "border-beige/40 bg-beige/10")}
              >
                {q.label}
                <button
                  type="button"
                  onClick={() => setUnknowns(unknowns.filter((x) => x.criterion_id !== q.criterion_id))}
                  aria-label={`${copy.remove} ${q.label}`}
                  className="flex size-6 items-center justify-center rounded-full text-muted-foreground opacity-0 transition-opacity hover:bg-secondary group-hover:opacity-100"
                >
                  <X size={12} strokeWidth={1.75} />
                </button>
              </span>
            ))}
            <form
              onSubmit={(event) => {
                event.preventDefault();
                const label = adding.trim();
                if (!label) return;
                setAdding("");
                setUnknowns([...unknowns, { criterion_id: slug(label, new Set(unknowns.map((x) => x.criterion_id))), label }]);
              }}
            >
              <label className="inline-flex h-8 items-center gap-1 rounded-full px-2 text-[13.5px] text-muted-foreground focus-within:bg-secondary/50 hover:bg-secondary/40">
                <Plus size={13} strokeWidth={1.75} aria-hidden="true" />
                <input
                  value={adding}
                  onChange={(event) => setAdding(event.target.value)}
                  aria-label={copy.addUnknown}
                  placeholder={copy.addUnknown}
                  className="w-28 bg-transparent outline-none placeholder:text-muted-foreground/70 focus:w-40"
                />
              </label>
            </form>
          </div>
        </Section>
      ) : null}
    </div>
  );
}
