import { useState } from "react";
import { Check } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { pointSays } from "@/lib/live-brain";
import { cn } from "@/lib/utils";
import { clock, type LiveCopy } from "./copy";
import { KIND_ICON, quoted, sayKind } from "./SaySlot";
import type { LivePoint } from "./types";

/** When a card reached the screen: its visible moment when the app knows it, else when it was said. */
const shownAt = (point: LivePoint) =>
  typeof (point as { visible_t?: unknown }).visible_t === "number" ? (point as { visible_t: number }).visible_t : point.said_at;

/** Dealt with: the rep asked or answered it, promised it, or ticked it away. */
const dealtWith = (point: LivePoint) => point.outcome === "answered" || point.outcome === "promised" || point.outcome === "dismissed";

/**
 * The cards before the one on screen, newest first, as one timeline: when it came and its kind on the left, what to say,
 * and above it why it was there (the brain's reading, or their own words for an answer); a check at the right when it
 * was dealt with. Each card is two lines at most; a tap shows it whole.
 */
export function OlderCards({ points, copy }: { points: LivePoint[]; copy: LiveCopy }) {
  const open = points.filter((point) => point.outcome === "open");
  const current = open[open.length - 1] ?? null;
  const past = points.filter((point) => point !== current).reverse();
  const [whole, setWhole] = useState<string | null>(null);
  return (
    <ol className="px-1.5 pb-3">
      {past.map((point) => {
        const kind = sayKind(point);
        const Icon = KIND_ICON[kind];
        const why = point.read ?? (point.quote ? quoted(point.quote) : point.title ? quoted(point.title) : null);
        const isWhole = whole === point.id;
        const done = dealtWith(point);
        return (
          <li key={point.id}>
            <button
              type="button"
              aria-expanded={isWhole}
              onClick={() => setWhole(isWhole ? null : point.id)}
              className={cn(
                "flex w-full min-w-0 items-start gap-2.5 rounded-xl px-2 py-2 text-left transition-colors duration-150",
                "hover:bg-secondary/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-beige/60 motion-reduce:transition-none",
                isWhole && "bg-secondary/50",
              )}
            >
              <span className="flex w-9 shrink-0 flex-col items-center gap-1 pt-[1px]">
                <span className="text-[11px] tabular-nums text-muted-foreground">{clock(shownAt(point))}</span>
                <Icon className="h-3 w-3 text-muted-foreground/70" strokeWidth={1.5} aria-label={copy.compact.kinds[kind]} />
              </span>
              <span className="min-w-0 flex-1">
                {why ? (
                  <span className={cn("block select-text text-[11.5px] leading-snug text-muted-foreground", !isWhole && "truncate")}>{why}</span>
                ) : null}
                <span className={cn("block select-text pt-0.5 text-[13px] leading-snug", done ? "text-foreground/90" : "text-foreground/70", !isWhole && "line-clamp-2")}>
                  {pointSays(point)}
                </span>
              </span>
              <span className="flex w-4 shrink-0 justify-center pt-[3px]">
                {done ? (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Check className="h-3.5 w-3.5 text-beige" strokeWidth={2} aria-label={copy.outcomes[point.outcome]} />
                    </TooltipTrigger>
                    <TooltipContent side="left">
                      {point.outcome === "answered" ? copy.compact.done[kind === "explore" ? "explore" : "answer"] : copy.outcomes[point.outcome]}
                    </TooltipContent>
                  </Tooltip>
                ) : null}
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}
