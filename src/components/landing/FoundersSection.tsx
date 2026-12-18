import { useRef } from "react";
import { motion, useReducedMotion, useScroll, useTransform, type MotionValue } from "framer-motion";
import { useLanguage } from "@/lib/i18n";
import { blurReveal } from "@/lib/scrollReveal";

const FOUNDERS = [
  { name: "Toni", photo: "/team/toni.webp" },
  { name: "Dani", photo: "/team/dani.webp" },
];

/** One sentence of the story: it lights up as the section scrolls past, like the words in "El problema". */
const Line = ({ text, range, progress, still }: { text: string; range: [number, number]; progress: MotionValue<number>; still: boolean }) => {
  const opacity = useTransform(progress, range, [0.18, 1]);
  return (
    <motion.p style={still ? undefined : { opacity }} className="text-xl leading-snug tracking-[-0.02em] text-cream md:text-2xl">
      {text}
    </motion.p>
  );
};

const FounderCard = ({ name, photo, role, y, still }: { name: string; photo: string; role: string; y: MotionValue<number>; still: boolean }) => (
  <motion.figure style={still ? undefined : { y }} className="edge-lit group rounded-[28px] p-2">
    <div className="overflow-hidden rounded-[22px]">
      <img
        src={photo}
        alt={name}
        loading="lazy"
        className="aspect-[4/5] w-full object-cover object-[50%_30%] transition-transform duration-700 ease-silk group-hover:scale-[1.03]"
      />
    </div>
    <figcaption className="px-3 pb-2 pt-4">
      <span className="block text-lg font-medium tracking-[-0.02em] text-cream">{name}</span>
      <span className="mt-0.5 block text-sm text-muted-foreground">{role}</span>
    </figcaption>
  </motion.figure>
);

const FoundersSection = () => {
  const { t } = useLanguage();
  const f = t.founders;
  const lines: string[] = f.lines;
  const still = useReducedMotion() ?? false;

  const story = useRef<HTMLDivElement>(null);
  const { scrollYProgress: storyProgress } = useScroll({ target: story, offset: ["start 0.8", "end 0.5"] });

  const cards = useRef<HTMLDivElement>(null);
  const { scrollYProgress: cardsProgress } = useScroll({ target: cards, offset: ["start end", "end start"] });
  const yFirst = useTransform(cardsProgress, [0, 1], [40, -40]);
  const ySecond = useTransform(cardsProgress, [0, 1], [110, -10]);

  return (
    <section id="founders" className="relative overflow-hidden bg-ink py-28 text-cream md:py-36">
      <div className="container mx-auto grid max-w-6xl items-center gap-16 px-6 lg:grid-cols-[1fr_1.05fr]">
        <div>
          <motion.div {...blurReveal()}>
            <span className="section-label mb-6">{f.label}</span>
            <h2 className="h-display text-balance text-4xl md:text-6xl">
              {f.title1} <span className="accent-serif">{f.title2}</span>
            </h2>
          </motion.div>
          <div ref={story} className="mt-10 space-y-3">
            {lines.map((line, i) => (
              <Line
                key={line}
                text={line}
                range={[i / lines.length, Math.min(1, (i + 1.2) / lines.length)]}
                progress={storyProgress}
                still={still}
              />
            ))}
          </div>
        </div>

        <div ref={cards} className="grid grid-cols-2 gap-4 md:gap-5">
          {FOUNDERS.map((founder, i) => (
            <motion.div key={founder.name} {...blurReveal(i * 0.12, 36, 0.96)}>
              <FounderCard name={founder.name} photo={founder.photo} role={f.role} y={i === 0 ? yFirst : ySecond} still={still} />
            </motion.div>
          ))}
        </div>
      </div>
    </section>
  );
};

export default FoundersSection;
