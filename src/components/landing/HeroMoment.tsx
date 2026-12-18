import { useEffect, useState } from "react";
import { useReducedMotion } from "framer-motion";
import FinMark from "./shark/FinMark";
import SharkCard from "./SharkCard";
import type { CardsCopy, LandingCard } from "@/lib/landing-cards";

/**
 * The hero's one moment, still: what the prospect said, with the words that matter marked, and Shark's card under it,
 * closed (what is happening, what to do); a tap opens what to say. Nothing rotates: the examples are further down.
 */
const HeroMoment = ({ moment, cards, client, live }: { moment: LandingCard; cards: CardsCopy; client: string; live: string }) => {
  const still = useReducedMotion() ?? false;
  const [marked, setMarked] = useState(still);
  useEffect(() => {
    if (still) return;
    const timer = window.setTimeout(() => setMarked(true), 900);
    return () => window.clearTimeout(timer);
  }, [still]);

  const text = moment.them ?? "";
  const at = moment.mark ? text.indexOf(moment.mark) : -1;

  return (
    <div className="hero-card-float mx-auto w-full max-w-[27rem] lg:mr-0">
      <div className="edge-lit rounded-[26px] p-5 md:p-6">
        <div className="flex items-center justify-between">
          <span className="text-xs text-cream/45">{client}</span>
          <span className="flex items-center gap-1.5 text-xs text-cream/70">
            <span className="h-1.5 w-1.5 rounded-full bg-destructive shadow-[0_0_6px_1px_rgb(219_75_75/0.65)]" />
            {live}
          </span>
        </div>
        <p className="mt-2 flex">
          <span className="max-w-[90%] rounded-[14px] rounded-bl-[4px] bg-white/[0.09] px-3.5 py-2 text-[15px] leading-snug text-cream/90">
            {at < 0 || !moment.mark ? (
              text
            ) : (
              <>
                {text.slice(0, at)}
                <span
                  className="text-cream transition-[background-size] duration-700 ease-out"
                  style={{
                    backgroundImage: "linear-gradient(hsl(var(--beige-light) / 0.32), hsl(var(--beige-light) / 0.32))",
                    backgroundRepeat: "no-repeat",
                    backgroundPosition: "0 88%",
                    backgroundSize: marked ? "100% 45%" : "0% 45%",
                  }}
                >
                  {moment.mark}
                </span>
                {text.slice(at + moment.mark.length)}
              </>
            )}
          </span>
        </p>

        <span className="mt-5 flex items-center gap-1.5 border-t border-white/10 pt-4 text-xs font-medium text-beige-light">
          <FinMark className="w-3.5" />
          Shark
        </span>
        <SharkCard card={moment} labels={cards} className="mt-2" />
      </div>
    </div>
  );
};

export default HeroMoment;
