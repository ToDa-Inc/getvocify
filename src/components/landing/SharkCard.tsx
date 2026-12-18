import { useEffect, useState } from "react";
import { ArrowRight, ChevronDown, History, Repeat2, Reply, RotateCw, Search, X, type LucideIcon } from "lucide-react";
import type { CardKind, CardsCopy, LandingCard } from "@/lib/landing-cards";
import { cn } from "@/lib/utils";

/** The five kinds, by what the rep does with the card (as in the side-v2 / island v2 prototypes). */
const KIND_ICON: Record<CardKind, LucideIcon> = { preguntar: Search, responder: Reply, vuelta: Repeat2, recuperar: History, avanzar: ArrowRight };

/**
 * A Shark card in its agreed shape: the kind's icon, what is happening (the reading, in the accent), what to do (short,
 * large). Closed by default; a tap opens the words to say, with another way to say them. Works on dark and on light.
 */
const SharkCard = ({
  card,
  labels,
  tone = "dark",
  className,
}: {
  card: LandingCard;
  labels: Pick<CardsCopy, "kinds" | "open" | "close" | "another">;
  tone?: "dark" | "light";
  className?: string;
}) => {
  const [open, setOpen] = useState(false);
  const [alt, setAlt] = useState(0);
  const dark = tone === "dark";
  const Icon = KIND_ICON[card.kind];
  const name = labels.kinds[card.kind];

  // A new card starts closed, on its first way of saying it.
  useEffect(() => {
    setOpen(false);
    setAlt(0);
  }, [card]);

  return (
    <div className={cn("rounded-2xl", dark ? "bg-white/[0.06]" : "bg-secondary/40", className)}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-label={open ? labels.close : labels.open}
        className={cn(
          "flex w-full items-start gap-3 rounded-2xl p-4 text-left transition-colors duration-200 focus-visible:outline-none focus-visible:ring-2",
          dark ? "hover:bg-white/[0.04] focus-visible:ring-beige/60" : "hover:bg-secondary/60 focus-visible:ring-beige/50",
        )}
      >
        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-beige/15 text-beige" title={name}>
          <Icon className="h-4 w-4" strokeWidth={1.75} aria-label={name} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-medium leading-snug text-beige">{card.read}</span>
          <span className={cn("block pt-1 text-lg font-semibold leading-snug tracking-[-0.02em]", dark ? "text-cream" : "text-foreground")}>{card.direction}</span>
        </span>
        <span className={cn("mt-1 flex h-6 w-6 shrink-0 items-center justify-center rounded-full", dark ? "text-cream/50" : "text-muted-foreground")}>
          {open ? <X className="h-3.5 w-3.5" strokeWidth={1.75} /> : <ChevronDown className="h-4 w-4" strokeWidth={1.75} />}
        </span>
      </button>

      <div className={cn("grid transition-[grid-template-rows] duration-300 ease-silk", open ? "grid-rows-[1fr]" : "grid-rows-[0fr]")}>
        <div className="overflow-hidden">
          <div className="flex items-start gap-2 px-4 pb-4 pl-[3.75rem]">
            <p key={alt} className={cn("min-w-0 flex-1 text-[15px] leading-snug animate-in fade-in duration-200", dark ? "text-cream/90" : "text-foreground/90")}>
              «{card.say[alt % card.say.length]}»
            </p>
            {card.say.length > 1 ? (
              <button
                type="button"
                onClick={() => setAlt((a) => a + 1)}
                aria-label={labels.another}
                title={labels.another}
                className={cn(
                  "flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition-colors duration-150",
                  dark ? "text-cream/55 hover:bg-white/10 hover:text-cream" : "text-muted-foreground hover:bg-secondary hover:text-foreground",
                )}
              >
                <RotateCw className="h-3.5 w-3.5" strokeWidth={1.75} />
              </button>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
};

export default SharkCard;
