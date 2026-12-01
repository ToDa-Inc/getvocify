import { useState } from "react";
import { Archive, ChevronDown, CircleDashed, Clock, Plus, Target } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { IconAction } from "@/components/ui/icon-action";
import { chipClass } from "@/features/interactions/components/TypeChip";
import { useTypeOptions } from "@/features/interactions/hooks/useTypeOptions";
import { playbooksApi, type FillSource } from "@/features/playbooks/api";
import { FillBox } from "@/features/playbooks/components/FillBox";
import { PLAYBOOKS_KEY } from "@/features/playbooks/keys";
import { PREPS_KEY, prepForContactKey, prepsApi, type Prep } from "@/features/preps/api";
import { INTERNAL_KEY } from "@/lib/interactions";
import { byChannel, channelTypeOptions } from "@/lib/type-channels";
import { useLanguage } from "@/lib/i18n";
import { THEME_TOKENS } from "@/lib/theme/tokens";
import { cn } from "@/lib/utils";

/**
 * A contact's preparation in their panel: the rep drops what they have about the client (a regulation, a document of
 * theirs, notes, by text, voice or file) and Vocify builds it: the goal of the next conversation, what is known and
 * pending, what is not known yet. Context, never a script; calls with this contact read it on top of the playbook. The call type is the rep's to pick (a
 * meeting with a regulator is not the company's usual demo): by default the one a meeting with this contact routes to;
 * another one builds the same material again on it.
 */
export function ContactPrep({ contactId, name, shortName }: { contactId: string; name: string; shortName?: string }) {
  const { t } = useLanguage();
  const copy = t.product.preps;
  const queryClient = useQueryClient();
  const key = prepForContactKey(contactId);
  const query = useQuery({ queryKey: key, queryFn: () => prepsApi.forContact(contactId), staleTime: 60_000, retry: false });
  const prep = query.data?.prep ?? null;
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [archiving, setArchiving] = useState(false);
  // The type a new preparation follows, once the rep picks one; until then the one the server routes to.
  const [picked, setPicked] = useState<string | null>(null);
  const types = usePrepTypes();
  const motion = prep ? prep.motion_key : (picked ?? query.data?.motion_key ?? null);

  const show = (next: Prep | null) => {
    queryClient.setQueryData(key, { prep: next, motion_key: next?.motion_key ?? motion });
    // The lists of preparations (Inicio's count, the panel) follow.
    void queryClient.invalidateQueries({ queryKey: [...PREPS_KEY, "list"] });
  };
  const build = async (source: FillSource | null, motionKey: string | null) => {
    setBusy(true);
    try {
      const target = prep ? { addsTo: prep.id } : { contact: { id: contactId, name } };
      const { prep: built } = await prepsApi.create(source, { ...target, motionKey });
      show(built);
      setAdding(false);
    } finally {
      setBusy(false);
    }
  };
  const submit = (source: FillSource) => build(source, motion);
  const retype = async (motionKey: string) => {
    if (motionKey === motion) return;
    if (!prep) {
      setPicked(motionKey);
      return;
    }
    try {
      await build(null, motionKey);
    } catch {
      toast.error(copy.retypeFailed);
    }
  };
  const archive = async () => {
    if (!prep) return;
    setArchiving(true);
    try {
      await prepsApi.archive(prep.id);
      // The archived one's type goes with it: the next one starts from the type a meeting with them routes to.
      setPicked(null);
      queryClient.setQueryData(key, { prep: null, motion_key: null });
      void queryClient.invalidateQueries({ queryKey: [...PREPS_KEY, "list"] });
      void queryClient.invalidateQueries({ queryKey: key });
    } catch {
      toast.error(copy.archiveFailed);
    } finally {
      setArchiving(false);
    }
  };

  if (query.isPending) return null;
  const box = <FillBox placeholder={copy.prepare.replace("{name}", shortName || name)} busy={busy} submit={submit} />;
  const type = types.length ? (
    <TypeMenu value={motion} options={types} disabled={busy} label={copy.type} onPick={(next) => void retype(next)} />
  ) : null;
  if (!prep) {
    return (
      <section className="mt-6">
        {type ? <div className="mb-2">{type}</div> : null}
        {box}
      </section>
    );
  }

  return (
    <section className="mt-6" aria-label={prep.name}>
      <div className="mb-2.5 flex items-center gap-1">
        <p className={`min-w-0 flex-1 truncate ${THEME_TOKENS.typography.capsLabel}`}>{prep.name}</p>
        {type}
        <IconAction label={copy.add} expanded={adding} disabled={busy} onClick={() => setAdding((open) => !open)}>
          <Plus size={14} strokeWidth={1.5} />
        </IconAction>
        <IconAction label={copy.archive} pending={archiving} disabled={busy} onClick={() => void archive()}>
          <Archive size={14} strokeWidth={1.5} />
        </IconAction>
      </div>
      {adding || busy ? <div className="mb-4">{box}</div> : null}

      {prep.conduct?.goal ? (
        <p className="mb-3 flex items-start gap-2 text-[14px] leading-snug text-foreground">
          <Target size={13} strokeWidth={1.5} className="mt-[3px] flex-none text-muted-foreground" aria-label={copy.goalTitle} />
          <span className="min-w-0 flex-1">{prep.conduct.goal}</span>
        </p>
      ) : null}
      {prep.context.length > 0 ? (
        <ul className="mb-3 grid gap-1.5">
          {prep.context.map((fact) => (
            <li key={fact.text} className="flex items-start gap-2 text-[13px] leading-snug text-muted-foreground">
              {fact.kind === "pending" ? (
                <Clock size={12} strokeWidth={1.5} className="mt-0.5 flex-none text-warning" aria-label={copy.pending} />
              ) : null}
              <span className="min-w-0 flex-1">{fact.text}</span>
              {fact.approx ? (
                <CircleDashed size={12} strokeWidth={1.5} className="mt-0.5 flex-none" aria-label={copy.approx}>
                  <title>{copy.approx}</title>
                </CircleDashed>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {prep.qualification.length > 0 ? (
        <div className="flex flex-wrap gap-1.5" aria-label={copy.unknowns}>
          {prep.qualification.map((q) => (
            <span key={q.criterion_id} className="inline-flex h-7 items-center rounded-full border border-dashed border-border px-2.5 text-[12.5px] text-foreground/80">
              {q.label}
            </span>
          ))}
        </div>
      ) : null}
    </section>
  );
}

/** The company's types a preparation can follow, calls and meetings alike (a preparation is for the next conversation
 * with the contact, whatever the channel): those with a live playbook (its steps are the molde). */
export function usePrepTypes() {
  const { options } = useTypeOptions();
  const list = useQuery({ queryKey: PLAYBOOKS_KEY, queryFn: playbooksApi.list, retry: false });
  const both = byChannel(list.data)
    ? [...channelTypeOptions(options, list.data, "call"), ...channelTypeOptions(options, list.data, "meeting")]
    : options;
  const seen = new Set<string>();
  return both.filter((option) => {
    if (option.key === INTERNAL_KEY || option.status !== "published" || seen.has(option.key)) return false;
    seen.add(option.key);
    return true;
  });
}

export function TypeMenu({
  value,
  options,
  disabled,
  label,
  onPick,
}: {
  value: string | null;
  options: { key: string; label: string }[];
  disabled: boolean;
  label: string;
  onPick: (key: string) => void;
}) {
  const current = options.find((option) => option.key === value);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={current ? `${label}: ${current.label}` : label}
          disabled={disabled}
          className={cn(
            chipClass,
            "max-w-[13rem] transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none disabled:opacity-60",
            current ? "bg-beige/10 text-beige hover:bg-beige/20" : "border border-dashed border-border text-muted-foreground hover:text-foreground",
          )}
        >
          <span className="truncate">{current?.label ?? label}</span>
          <ChevronDown aria-hidden className="h-3 w-3 shrink-0 opacity-60" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="max-h-72 overflow-y-auto">
        <DropdownMenuRadioGroup value={value ?? ""} onValueChange={onPick}>
          {options.map((option) => (
            <DropdownMenuRadioItem key={option.key} value={option.key}>
              {option.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
