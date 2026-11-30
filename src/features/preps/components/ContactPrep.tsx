import { useState } from "react";
import { Archive, CircleDashed, Plus } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { IconAction } from "@/components/ui/icon-action";
import type { FillSource } from "@/features/playbooks/api";
import { FillBox } from "@/features/playbooks/components/FillBox";
import { prepForContactKey, prepsApi, type Prep } from "@/features/preps/api";
import { useLanguage } from "@/lib/i18n";
import { THEME_TOKENS } from "@/lib/theme/tokens";

/**
 * A contact's preparation in their panel: the rep drops what they have about the client (a regulation, a document of
 * theirs, notes, by text, voice or file) and Vocify builds it from that and the call type: the client's facts and the
 * steps, each with the question to ask. Calls with this contact then run on it.
 */
export function ContactPrep({ contactId, name }: { contactId: string; name: string }) {
  const { t } = useLanguage();
  const copy = t.product.preps;
  const queryClient = useQueryClient();
  const key = prepForContactKey(contactId);
  const query = useQuery({ queryKey: key, queryFn: () => prepsApi.forContact(contactId), staleTime: 60_000, retry: false });
  const prep = query.data?.prep ?? null;
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [archiving, setArchiving] = useState(false);

  const show = (next: Prep | null) => queryClient.setQueryData(key, { prep: next });
  const submit = async (source: FillSource) => {
    setBusy(true);
    try {
      const { prep: built } = await prepsApi.create(source, prep ? { addsTo: prep.id } : { contact: { id: contactId, name } });
      show(built);
      setAdding(false);
    } finally {
      setBusy(false);
    }
  };
  const archive = async () => {
    if (!prep) return;
    setArchiving(true);
    try {
      await prepsApi.archive(prep.id);
      show(null);
    } finally {
      setArchiving(false);
    }
  };

  if (query.isPending) return null;
  const box = <FillBox placeholder={copy.prepare.replace("{name}", name)} busy={busy} submit={submit} />;
  if (!prep) return <section className="mt-6">{box}</section>;

  return (
    <section className="mt-6" aria-label={prep.name}>
      <div className="mb-2.5 flex items-center gap-1">
        <p className={`min-w-0 flex-1 truncate ${THEME_TOKENS.typography.capsLabel}`}>{prep.name}</p>
        <IconAction label={copy.add} expanded={adding} disabled={busy} onClick={() => setAdding((open) => !open)}>
          <Plus size={14} strokeWidth={1.5} />
        </IconAction>
        <IconAction label={copy.archive} pending={archiving} disabled={busy} onClick={() => void archive()}>
          <Archive size={14} strokeWidth={1.5} />
        </IconAction>
      </div>
      {adding || busy ? <div className="mb-4">{box}</div> : null}

      {prep.context.length > 0 ? (
        <ul className="mb-4 grid gap-1.5">
          {prep.context.map((fact) => (
            <li key={fact.text} className="flex items-start gap-2 text-[13px] leading-snug text-muted-foreground">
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

      <ol className="grid gap-3">
        {prep.steps.map((step, index) => (
          <li key={step.step_id} className="flex gap-3">
            <span className="w-3 flex-none pt-px text-[13px] tabular-nums text-muted-foreground">{index + 1}</span>
            <div className="min-w-0">
              <p className="text-[14px] leading-snug text-foreground">{step.label}</p>
              {step.example ? <p className="mt-0.5 text-[13.5px] leading-snug text-foreground/70">{step.example}</p> : null}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}
