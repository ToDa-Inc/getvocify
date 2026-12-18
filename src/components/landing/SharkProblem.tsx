import { useEffect, useRef, useState } from "react";
import { animate, motion, useInView, useReducedMotion, type AnimationPlaybackControls } from "framer-motion";
import { useLanguage } from "@/lib/i18n";

const EASE = [0.32, 0.72, 0, 1] as const;

/**
 * The 53%, counted up the first time it is on screen. Once started it always runs to the end: it used to stop when
 * the figure scrolled out of view mid-count and stay frozen on a number like 31.
 */
const Count = ({ to, run }: { to: number; run: boolean }) => {
  const still = useReducedMotion() ?? false;
  const [n, setN] = useState(still ? to : 0);
  const controls = useRef<AnimationPlaybackControls | null>(null);
  useEffect(() => {
    if (!run || controls.current || still) return;
    controls.current = animate(0, to, { duration: 1.4, ease: [0.16, 1, 0.3, 1], onUpdate: (v) => setN(Math.round(v)) });
  }, [run, to, still]);
  useEffect(() => () => controls.current?.stop(), []);
  return <>{n}</>;
};

/**
 * The problem: the 53% of deals given up as lost that could have been won, lost by a misstep during the sale.
 * It holds the screen for a while (pinned) so the figure lands before the page moves on to where those missteps happen.
 */
const SharkProblem = () => {
  const { t } = useLanguage();
  const b = t.bestRep;
  const figure = useRef<HTMLDivElement>(null);
  const onScreen = useInView(figure, { amount: 0.5 });
  const still = useReducedMotion() ?? false;

  return (
    <section id="como-funciona" className="relative scroll-mt-0 bg-ink text-cream" style={{ height: still ? "auto" : "190vh" }}>
      <div className={`${still ? "py-28" : "sticky top-0 h-[100svh]"} flex items-center`}>
        <div className="container mx-auto max-w-5xl px-6">
          <motion.div
            ref={figure}
            initial={{ opacity: 0, y: 24 }}
            whileInView={{ opacity: 1, y: 0 }}
            viewport={{ once: true, amount: 0.4 }}
            transition={{ duration: 0.7, ease: EASE }}
            className="text-center"
          >
            <h2 className="h-display text-balance text-2xl text-cream/80 md:text-4xl">
              {b.title1} <span className="accent-serif">{b.title2}</span>
            </h2>
            <p className="mt-8 font-sans text-[clamp(6.5rem,17vw,13rem)] font-semibold leading-[0.85] tracking-[-0.06em] text-cream tabular-nums">
              <Count to={53} run={onScreen} />%
            </p>
            <p className="mx-auto mt-6 max-w-3xl text-balance text-2xl leading-snug tracking-[-0.02em] text-cream/85 md:text-4xl">
              {b.statLead} <span className="text-beige-light">{b.statAccent}</span>
            </p>
            <motion.p
              initial={{ opacity: 0 }}
              whileInView={{ opacity: 1 }}
              viewport={{ once: true }}
              transition={{ duration: 0.6, delay: 1.2 }}
              className="mt-4 text-lg text-cream/55 md:text-xl"
            >
              {b.statNote}
            </motion.p>
            <p className="mt-8 text-xs text-cream/30">{b.source}</p>
          </motion.div>
        </div>
      </div>
    </section>
  );
};

export default SharkProblem;
