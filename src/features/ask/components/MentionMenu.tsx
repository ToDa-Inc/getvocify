import { UserRound } from "lucide-react";
import { VocifySpinner } from "@/components/ui/vocify-loader";
import type { Mention } from "@/lib/ask-mentions";
import { cn } from "@/lib/utils";

/** The CRM contacts matching what follows the @ (useContactSearch), above or below the composer. Arrow keys and Enter
 * come from the field. */
export function MentionMenu({
  hits,
  loading,
  active,
  below,
  onPick,
  onHover,
}: {
  hits: (Mention & { detail: string | null })[];
  loading: boolean;
  active: number;
  below: boolean;
  onPick: (mention: Mention) => void;
  onHover: (index: number) => void;
}) {
  if (!loading && hits.length === 0) return null;
  return (
    <div
      role="listbox"
      className={cn(
        "ask-enter absolute inset-x-0 z-30 max-h-72 overflow-y-auto rounded-2xl border border-[hsl(var(--hairline))] bg-popover p-1 shadow-medium",
        below ? "top-full mt-2" : "bottom-full mb-2",
      )}
    >
      {loading ? (
        <div className="flex justify-center py-3">
          <VocifySpinner className="size-4" />
        </div>
      ) : (
        hits.map((hit, index) => (
          <button
            key={hit.id}
            type="button"
            role="option"
            aria-selected={index === active}
            // Before the field loses focus, so the caret is still where the @ is.
            onMouseDown={(event) => {
              event.preventDefault();
              onPick({ id: hit.id, name: hit.name });
            }}
            onMouseEnter={() => onHover(index)}
            className={cn(
              "flex w-full items-center gap-2.5 rounded-xl px-2.5 py-1.5 text-left",
              index === active ? "bg-secondary/70" : "hover:bg-secondary/40",
            )}
          >
            <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-secondary text-muted-foreground">
              <UserRound size={14} strokeWidth={1.5} aria-hidden="true" />
            </span>
            <span className="min-w-0">
              <span className="block truncate text-[14px] text-foreground">{hit.name}</span>
              {hit.detail ? <span className="block truncate text-[12.5px] text-muted-foreground">{hit.detail}</span> : null}
            </span>
          </button>
        ))
      )}
    </div>
  );
}
