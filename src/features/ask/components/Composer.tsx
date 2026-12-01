import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowUp, FileText, Paperclip, Square, X } from "lucide-react";
import { api } from "@/shared/lib/api-client";
import { IconAction } from "@/components/ui/icon-action";
import { useLanguage } from "@/lib/i18n";
import { insertMention, mentionAt, rememberMention, type Mention } from "@/lib/ask-mentions";
import { useContactSearch, useRecentContacts } from "@/features/preps/hooks/useContactSearch";
import { MentionMenu } from "./MentionMenu";
import VoiceComposer from "./VoiceComposer";

// One line of text is exactly as tall as the buttons beside it (36px): 22px line + 7px padding top and bottom.
const MAX_HEIGHT = 168;

async function transcribe(blob: Blob): Promise<string> {
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
  const comma = dataUrl.indexOf(",");
  const result = await api.post<{ text: string; memo_id: null }>("/ask/transcribe", {
    audio_base64: comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl,
  });
  return result.text;
}

/** The composer's primary action: filled when there is something to send, like the Record button elsewhere. */
function PrimaryAction({ label, disabled, onClick, children }: { label: string; disabled?: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <IconAction label={label} tone="primary" disabled={disabled} onClick={onClick}>
      {children}
    </IconAction>
  );
}

export default function Composer({
  value,
  onChange,
  onSend,
  onStop,
  busy,
  autoFocus = false,
  file = null,
  onFile,
  placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
  busy: boolean;
  autoFocus?: boolean;
  /** Where files can be attached (a preparation's chat): the file waiting to go, and how to set or clear it. */
  file?: File | null;
  onFile?: (file: File | null) => void;
  placeholder?: string;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const { t } = useLanguage();
  const field = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = field.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
    el.style.overflowY = el.scrollHeight > MAX_HEIGHT ? "auto" : "hidden";
  }, [value]);

  useEffect(() => {
    if (autoFocus) field.current?.focus({ preventScroll: true });
  }, [autoFocus]);

  // "@name" at the caret: CRM contacts to pick from, above the field.
  const [caret, setCaret] = useState(0);
  const [dismissed, setDismissed] = useState<number | null>(null);
  const typing = mentionAt(value, caret);
  const open = typing && typing.start !== dismissed ? typing : null;
  const found = useContactSearch(open ? open.query : null);
  // "@" alone: the contacts last contacted, at once; typing narrows to the CRM's search.
  const recent = useRecentContacts(Boolean(open) && open!.query.trim().length < 2);
  const typed = Boolean(open) && open!.query.trim().length >= 2;
  const hits = typed ? found.hits : recent;
  const loading = typed && found.loading;
  const [active, setActive] = useState(0);
  useEffect(() => setActive(0), [open?.query]);
  const menuShown = Boolean(open) && (loading || hits.length > 0);
  // Above the field, unless the field sits near the top (Inicio's home box): then below it.
  const form = useRef<HTMLFormElement>(null);
  const below = menuShown && (form.current?.getBoundingClientRect().top ?? 1000) < 320;

  const pick = (mention: Mention) => {
    if (!open) return;
    rememberMention(mention);
    // This @ is done: the list does not open again for it while the rep keeps typing.
    setDismissed(open.start);
    const next = insertMention(value, open.start, caret, mention.name);
    onChange(next.text);
    setCaret(next.caret);
    requestAnimationFrame(() => {
      field.current?.focus({ preventScroll: true });
      field.current?.setSelectionRange(next.caret, next.caret);
    });
  };

  const canSend = (value.trim().length > 0 || Boolean(file)) && !busy;
  return (
    <form
      ref={form}
      className="relative pb-[env(safe-area-inset-bottom)]"
      onSubmit={(event) => {
        event.preventDefault();
        if (canSend) onSend();
      }}
    >
      {menuShown ? <MentionMenu hits={hits} loading={loading} active={active} below={below} onPick={pick} onHover={setActive} /> : null}
      <div className="ask-composer rounded-[22px] p-1.5">
      {file ? (
        <div className="px-2 pb-1 pt-1">
          <span className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-border bg-card px-2.5 py-1 text-[12.5px] text-foreground/85">
            <FileText size={13} strokeWidth={1.5} className="text-muted-foreground" aria-hidden="true" />
            <span className="truncate">{file.name}</span>
            <button type="button" onClick={() => onFile?.(null)} aria-label={t.product.preps.remove} className="text-muted-foreground hover:text-foreground">
              <X size={12} strokeWidth={1.75} />
            </button>
          </span>
        </div>
      ) : null}
      <div className="flex items-end gap-1">
        {onFile ? (
          <IconAction label={t.product.preps.file} disabled={busy} onClick={() => picker.current?.click()}>
            <Paperclip size={16} strokeWidth={1.5} />
          </IconAction>
        ) : null}
        <textarea
          ref={field}
          rows={1}
          value={value}
          maxLength={4000}
          aria-label={placeholder ?? t.product.askPlaceholder}
          placeholder={busy ? t.product.askPlaceholderWorking : placeholder ?? t.product.askPlaceholder}
          className="block h-9 min-w-0 flex-1 resize-none overflow-hidden bg-transparent py-[7px] pl-3 pr-1 text-[15px] leading-[22px] text-foreground outline-none placeholder:text-muted-foreground/80"
          onChange={(event) => {
            onChange(event.target.value);
            setCaret(event.target.selectionStart ?? event.target.value.length);
          }}
          onSelect={(event) => setCaret(event.currentTarget.selectionStart ?? 0)}
          onKeyDown={(event) => {
            if (menuShown && open) {
              if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                const step = event.key === "ArrowDown" ? 1 : -1;
                setActive((i) => (hits.length ? (i + step + hits.length) % hits.length : 0));
                return;
              }
              if (event.key === "Enter" || event.key === "Tab") {
                // While the contacts load, Enter waits for them instead of sending a half-typed name.
                event.preventDefault();
                if (hits[active]) pick(hits[active]);
                return;
              }
              if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                setDismissed(open.start);
                return;
              }
            }
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              if (canSend) onSend();
            }
          }}
        />
        <VoiceComposer onText={onChange} transcribe={transcribe} />
        {busy ? (
          <PrimaryAction label={t.product.askStop} onClick={onStop}>
            <Square size={13} strokeWidth={1.5} fill="currentColor" />
          </PrimaryAction>
        ) : (
          <PrimaryAction label={t.product.askSend} disabled={!canSend} onClick={onSend}>
            <ArrowUp size={16} strokeWidth={2.25} />
          </PrimaryAction>
        )}
      </div>
      </div>
      {onFile ? (
        <input
          ref={picker}
          type="file"
          accept=".pdf,.txt,.md,audio/*"
          className="hidden"
          onChange={(event) => {
            onFile(event.target.files?.[0] ?? null);
            event.target.value = "";
          }}
        />
      ) : null}
    </form>
  );
}
