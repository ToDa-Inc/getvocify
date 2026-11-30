import { useRef, useState } from "react";
import { FileText } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { IconAction } from "@/components/ui/icon-action";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { VocifySpinner } from "@/components/ui/vocify-loader";
import { errorCode } from "@/features/playbooks/api";
import { PREPS_KEY, prepsApi, type Prep } from "@/features/preps/api";
import { AssignPicker, type Assignment } from "@/features/preps/components/AssignPicker";
import { useLanguage } from "@/lib/i18n";

/** A new preparation: the text (pasted or from a text file) and who it is for. Reading it takes a few seconds. */
export function PrepCreateSheet({ open, onOpenChange, onCreated }: { open: boolean; onOpenChange: (open: boolean) => void; onCreated: (prep: Prep) => void }) {
  const { t } = useLanguage();
  const copy = t.product.preps;
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const [assign, setAssign] = useState<Assignment>({ contact: null, meeting: null });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);

  const addFile = async (file: File | undefined) => {
    if (!file) return;
    const added = await file.text();
    setText((current) => (current ? `${current}\n\n` : "") + added);
  };
  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const { prep } = await prepsApi.create({ text, contact: assign.contact ?? undefined, meeting: assign.meeting ?? undefined });
      await queryClient.invalidateQueries({ queryKey: PREPS_KEY });
      setText("");
      setAssign({ contact: null, meeting: null });
      onCreated(prep);
    } catch (err) {
      const code = errorCode(err);
      setError(code === "no_process" ? copy.noProcess : code === "not_activated" ? copy.unavailable : copy.createError);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Sheet open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <SheetContent side="right" className="flex w-full flex-col gap-4 overflow-y-auto sm:max-w-[560px]">
        <SheetHeader>
          <SheetTitle>{copy.text}</SheetTitle>
        </SheetHeader>
        <div className="relative" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); void addFile(e.dataTransfer.files[0]); }}>
          <textarea
            aria-label={copy.text}
            value={text}
            disabled={busy}
            onChange={(e) => setText(e.target.value)}
            maxLength={20000}
            className="min-h-[260px] w-full resize-y rounded-xl border border-border/40 bg-background px-3 py-2.5 text-[13px] leading-relaxed outline-none focus:border-beige/50"
          />
          <input ref={picker} type="file" accept=".txt,.md,.csv,.eml,text/*" hidden onChange={(e) => void addFile(e.target.files?.[0])} />
          <div className="absolute bottom-3 right-3">
            <IconAction label={copy.file} disabled={busy} onClick={() => picker.current?.click()}>
              <FileText size={14} strokeWidth={1.5} />
            </IconAction>
          </div>
        </div>
        <AssignPicker value={assign} onChange={setAssign} />
        <div className="flex items-center gap-3">
          <Button className="rounded-full bg-beige text-cream hover:bg-beige/90" disabled={!text.trim() || busy} onClick={() => void create()}>
            {busy ? <VocifySpinner size={12} /> : null}
            {copy.create}
          </Button>
          {error ? <span className="text-xs text-destructive">{error}</span> : null}
        </div>
      </SheetContent>
    </Sheet>
  );
}
