import { useRef, useState } from "react";
import { AnimatePresence, motion, useMotionValueEvent, useReducedMotion, useScroll } from "framer-motion";
import { useLanguage } from "@/lib/i18n";
import { cardsCopy, type CardsCopy, type FallMoment } from "@/lib/landing-cards";
import SharkCard from "./SharkCard";
import FinMark from "./shark/FinMark";

const EASE = [0.32, 0.72, 0, 1] as const;

/** Their words, with the part that matters marked once the moment has landed. */
const Said = ({ text, mark, marked }: { text: string; mark?: string; marked: boolean }) => {
  const at = mark ? text.indexOf(mark) : -1;
  if (at < 0 || !mark) return <>{text}</>;
  return (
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
        {mark}
      </span>
      {text.slice(at + mark.length)}
    </>
  );
};

/**
 * The right side of one moment, read as the conversation it is: the prospect's words on the left, the rep's answer
 * without Shark on the right (greyed: the slip), and Shark's card under them, closed: a tap opens what to say.
 */
const Moment = ({ m, cards }: { m: FallMoment; cards: CardsCopy }) => {
  const still = useReducedMotion() ?? false;
  const [marked, setMarked] = useState(still);
  const rise = (delay: number) => ({
    initial: still ? false : { opacity: 0, y: 10 },
    animate: { opacity: 1, y: 0 },
    transition: { duration: 0.35, delay: still ? 0 : delay, ease: EASE },
  });
  return (
    <div className="edge-lit w-full max-w-[30rem] rounded-[24px] p-4 md:rounded-[28px] md:p-6">
      <motion.div {...rise(0)} onAnimationComplete={() => setMarked(true)} className="flex flex-col items-start">
        <span className="text-xs text-cream/45">{cards.falls.client}</span>
        <p className="mt-1.5 max-w-[88%] rounded-[14px] rounded-bl-[4px] bg-white/[0.09] px-3.5 py-2 text-[15px] leading-snug text-cream/90">
          <Said text={m.them ?? ""} mark={m.mark} marked={marked} />
        </p>
      </motion.div>

      <motion.div {...rise(0.12)} className="mt-4 flex flex-col items-end">
        <span className="text-xs text-cream/35">{cards.falls.rep}</span>
        <p className="mt-1.5 max-w-[88%] rounded-[14px] rounded-br-[4px] border border-white/10 px-3.5 py-2 text-[14px] leading-snug text-cream/40">{m.today}</p>
      </motion.div>

      <motion.div {...rise(0.24)} className="mt-5 border-t border-white/10 pt-4">
        <span className="flex items-center gap-1.5 text-xs font-medium text-beige-light">
          <FinMark className="w-3.5" />
          {cards.falls.shark}
        </span>
        <SharkCard card={m} labels={cards} className="mt-2" />
      </motion.div>
    </div>
  );
};

/**
 * Where a sale falls, on one pinned screen that stays while you scroll: four moments, one at a time in the same place.
 * Each is a real kind of slip (short discovery, no pain, an opportunity going by, a next step left hanging) with the
 * same three beats on the right: what the buyer said, what the rep answered today, and what Shark says in the moment.
 */
const WhereItFalls = () => {
  const { language } = useLanguage();
  const cards = cardsCopy[language];
  const f = cards.falls;
  const moments = f.moments;
  const still = useReducedMotion() ?? false;

  const track = useRef<HTMLDivElement>(null);
  const { scrollYProgress } = useScroll({ target: track, offset: ["start start", "end end"] });
  const [index, setIndex] = useState(0);
  useMotionValueEvent(scrollYProgress, "change", (v) => {
    const next = Math.min(moments.length - 1, Math.floor(v * moments.length));
    setIndex((cur) => (cur === next ? cur : next));
  });
  const m = moments[index];

  return (
    <section id="donde-se-cae" ref={track} className="relative bg-ink text-cream" style={{ height: `${moments.length * 120 + 20}vh` }}>
      <div className="sticky top-0 flex h-[100svh] items-center overflow-hidden">
        <div className="container mx-auto max-w-6xl px-6 pt-14">
          <div className="mb-5 md:mb-12">
            <h2 className="h-display text-balance text-2xl md:text-5xl">{f.title}</h2>
            <p className="mt-3 hidden max-w-2xl text-cream/55 md:block md:text-xl">{f.sub}</p>
          </div>

          <div className="grid items-start gap-5 lg:grid-cols-[1fr_1fr] lg:gap-16">
            <div>
              <div className="mb-4 flex gap-1.5 md:mb-6" aria-hidden>
                {moments.map((_, i) => (
                  <span key={i} className="h-1 w-10 overflow-hidden rounded-full bg-white/10">
                    <span className={`block h-full rounded-full bg-cream/80 transition-all duration-500 ${i <= index ? "w-full" : "w-0"}`} />
                  </span>
                ))}
              </div>
              <AnimatePresence mode="wait" initial={false}>
                <motion.div
                  key={`${language}-${index}`}
                  initial={still ? false : { opacity: 0, y: 20, filter: "blur(6px)" }}
                  animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
                  exit={still ? undefined : { opacity: 0, y: -20, filter: "blur(6px)", transition: { duration: 0.25 } }}
                  transition={{ duration: 0.5, ease: EASE }}
                >
                  <span className="font-mono text-sm text-cream/45">{String(index + 1).padStart(2, "0")}</span>
                  <p className="mt-2 text-balance text-2xl font-semibold leading-[1.08] tracking-[-0.04em] md:text-5xl">{m.title}</p>
                  <p className="mt-2 text-base text-cream/55 md:mt-3 md:text-xl">{m.line}</p>
                  {m.stat ? (
                    <div className="mt-8 hidden max-w-md border-t border-white/10 pt-5 md:block">
                      <p className="text-4xl font-semibold leading-none tracking-[-0.04em] text-beige-light">{m.stat.value}</p>
                      <p className="mt-3 text-[15px] leading-snug text-cream/70">{m.stat.text}</p>
                      <p className="mt-2 text-xs text-cream/30">{m.stat.source}</p>
                    </div>
                  ) : null}
                </motion.div>
              </AnimatePresence>
            </div>

            <div className="flex justify-center lg:justify-end">
              <AnimatePresence mode="wait" initial={false}>
                <motion.div
                  key={`${language}-${index}`}
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={{ opacity: 0, transition: { duration: 0.2 } }}
                  className="w-full max-w-[30rem]"
                >
                  <Moment m={m} cards={cards} />
                </motion.div>
              </AnimatePresence>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
};

export default WhereItFalls;
