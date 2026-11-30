import { useState } from "react";
import { Archive, Compass, ListOrdered, MessagesSquare, Target } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { IconAction } from "@/components/ui/icon-action";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tabs, TabsContent, TabsList, TabsTrigger, TabCount } from "@/components/ui/tabs";
import type { Conduct } from "@/features/playbooks/api";
import { PlaybookConduct } from "@/features/playbooks/components/PlaybookConduct";
import { PREPS_KEY, prepConductKey, prepsApi, type Prep, type PrepPatch } from "@/features/preps/api";
import { AssignPicker } from "@/features/preps/components/AssignPicker";
import { useLanguage } from "@/lib/i18n";
import { THEME_TOKENS } from "@/lib/theme/tokens";
import { cn } from "@/lib/utils";

const EMPTY_CONDUCT: Conduct = { goal: "", also_good: "", stop_when: "", criteria: [], core: [], situations: [] };

/** One preparation: who it is for, and what it reads as (its steps, objections and «Cómo trabajamos», the last editable). */
export function PrepSheet({ prep, onOpenChange }: { prep: Prep | null; onOpenChange: (open: boolean) => void }) {
  const { t } = useLanguage();
  const copy = t.product.preps;
  const blocks = t.product.pb2.blocks;
  const queryClient = useQueryClient();
  const [current, setCurrent] = useState<Prep | null>(prep);
  const [name, setName] = useState(prep?.name ?? "");
  const [error, setError] = useState(false);
  if (prep && current?.id !== prep.id) {
    setCurrent(prep);
    setName(prep.name);
  }
  const shown = current && prep ? current : prep;

  const update = async (patch: PrepPatch) => {
    if (!shown) return null;
    setError(false);
    try {
      const { prep: saved } = await prepsApi.update(shown.id, patch);
      setCurrent(saved);
      await queryClient.invalidateQueries({ queryKey: PREPS_KEY });
      return saved;
    } catch {
      setError(true);
      return null;
    }
  };

  return (
    <Sheet open={Boolean(prep)} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-[600px]">
        {shown ? (
          <>
            <SheetHeader className="pr-8">
              <SheetTitle className="sr-only">{shown.name}</SheetTitle>
              <div className="flex items-center gap-2">
                <Input
                  aria-label={copy.text}
                  value={name}
                  maxLength={80}
                  onChange={(e) => setName(e.target.value)}
                  onBlur={() => name.trim() && name.trim() !== shown.name && void update({ name: name.trim() })}
                  className="h-9 border-transparent bg-transparent px-0 text-lg font-medium shadow-none focus-visible:border-border/40 focus-visible:px-2"
                />
                <IconAction
                  label={copy.archive}
                  onClick={async () => {
                    if (await update({ archived: true })) onOpenChange(false);
                  }}
                >
                  <Archive size={15} strokeWidth={1.5} />
                </IconAction>
              </div>
            </SheetHeader>
            <div className="mt-3">
              <AssignPicker value={{ contact: shown.contact, meeting: shown.meeting }} onChange={(next) => void update({ contact: next.contact, meeting: next.meeting })} />
            </div>
            {error ? <p className="mt-2 text-xs text-destructive">{copy.saveError}</p> : null}
            <Tabs defaultValue="steps" className="mt-5">
              <TabsList aria-label={shown.name}>
                <TabsTrigger value="steps">
                  <ListOrdered size={15} strokeWidth={1.5} />
                  {blocks.steps}
                  <TabCount value={shown.steps.length} />
                </TabsTrigger>
                <TabsTrigger value="objections">
                  <MessagesSquare size={15} strokeWidth={1.5} />
                  {blocks.objections}
                  <TabCount value={shown.objections.length} />
                </TabsTrigger>
                <TabsTrigger value="conduct">
                  <Compass size={15} strokeWidth={1.5} />
                  {blocks.conduct}
                </TabsTrigger>
              </TabsList>
              <TabsContent value="steps" className="pt-4">
                <ol className="space-y-1">
                  {shown.steps.map((step, index) => (
                    <li key={step.step_id} className={cn("flex gap-3 rounded-xl px-3 py-2", THEME_TOKENS.interaction.rowHover)}>
                      <span className="mt-0.5 w-4 flex-none text-xs tabular-nums text-muted-foreground">{index + 1}</span>
                      <div className="min-w-0">
                        <p className="text-[13px] font-medium text-foreground">{step.label}</p>
                        {step.criterion ? <p className="text-xs text-muted-foreground">{step.criterion}</p> : null}
                      </div>
                    </li>
                  ))}
                </ol>
                {shown.qualification.length > 0 ? (
                  <div className="mt-4 flex flex-wrap items-center gap-1.5 border-t border-border/30 px-3 pt-4">
                    <Target size={14} strokeWidth={1.5} className="text-muted-foreground" aria-label={blocks.qualification} />
                    {shown.qualification.map((q) => (
                      <span key={q.criterion_id} className="rounded-full bg-secondary/10 px-2.5 py-1 text-xs text-foreground" title={q.good ?? ""}>
                        {q.label}
                      </span>
                    ))}
                  </div>
                ) : null}
              </TabsContent>
              <TabsContent value="objections" className="space-y-1 pt-4">
                {shown.objections.map((o, index) => (
                  <div key={o.id ?? `${o.category}-${index}`} className={cn("rounded-xl px-3 py-2", THEME_TOKENS.interaction.rowHover)}>
                    <p className="text-[13px] font-medium text-foreground">{o.trigger ? `«${o.trigger}»` : o.label || o.category}</p>
                    <p className="text-xs text-muted-foreground">{o.guidance}</p>
                  </div>
                ))}
              </TabsContent>
              <TabsContent value="conduct" className="pt-4">
                <PlaybookConduct
                  key={shown.id}
                  motionKey={`prep:${shown.id}`}
                  source={{
                    queryKey: prepConductKey(shown.id),
                    load: async () => ({ conduct: shown.conduct ?? EMPTY_CONDUCT }),
                    save: (conduct) => update({ conduct }),
                  }}
                />
              </TabsContent>
            </Tabs>
          </>
        ) : null}
      </SheetContent>
    </Sheet>
  );
}
