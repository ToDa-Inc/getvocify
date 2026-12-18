import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowDown, ArrowRight } from "lucide-react";
import { motion } from "framer-motion";
import { AppleMark, WindowsMark } from "./brand-icons";
import HeroMoment from "./HeroMoment";
import { DEMO_BOOKING_URL } from "@/lib/app-url";
import { useLanguage } from "@/lib/i18n";
import { cardsCopy } from "@/lib/landing-cards";

const OCEAN = "/shark/ocean-dark.jpg";

/**
 * The opening, as on the Shark banner (the promise on the left, the dark ocean on the right), but what floats on the
 * water is one still moment of the product instead of the logo: what the prospect said and Shark's card for it.
 * The examples are further down (WhereItFalls); the hero only has to show, at a glance, what Shark does.
 * One entrance for everything; the ocean fades in once it has loaded, so nothing pops.
 */
const SharkHero = () => {
  const { t, language } = useLanguage();
  const card = t.hero.card;
  const cards = cardsCopy[language];
  const [oceanReady, setOceanReady] = useState(false);


  useEffect(() => {
    const img = new Image();
    img.onload = () => setOceanReady(true);
    img.src = OCEAN;
    if (img.complete) setOceanReady(true);
  }, []);

  return (
    <section className="relative overflow-hidden bg-ink text-cream">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-y-0 right-0 w-full bg-cover bg-center transition-opacity duration-1000 lg:w-[62%]"
        style={{
          backgroundImage: `url(${OCEAN})`,
          opacity: oceanReady ? undefined : 0,
          WebkitMaskImage: "linear-gradient(to right, transparent, #000 45%)",
          maskImage: "linear-gradient(to right, transparent, #000 45%)",
        }}
      />
      <div aria-hidden className="pointer-events-none absolute inset-0 bg-ink/50 lg:hidden" />
      <div aria-hidden className="pointer-events-none absolute inset-x-0 bottom-0 h-40 bg-gradient-to-b from-transparent to-ink" />

      <motion.div
        initial={{ opacity: 0, y: 16 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.8, ease: [0.16, 1, 0.3, 1] }}
        className="container relative z-10 mx-auto grid min-h-[100svh] items-center gap-12 px-6 pb-20 pt-32 lg:grid-cols-[1.1fr_0.9fr] lg:gap-16 lg:pt-28"
      >
        <div>
          {/* As on the Shark banner: Geist semibold, the second line in grey. */}
          <h1 className="mb-7 text-balance font-sans text-[clamp(2.9rem,6vw,5.25rem)] font-semibold leading-[1.02] tracking-[-0.045em] text-cream">
            {t.hero.title1}
            <br />
            <span className="text-cream/50">
              {t.hero.title2Prefix} {t.hero.title2Word}
            </span>
          </h1>
          <p className="mb-10 max-w-xl text-lg leading-relaxed text-cream/65 md:text-xl">
            {t.hero.subtitle1} <span className="font-medium text-cream">{t.hero.subtitle2}</span> {t.hero.subtitle3}
          </p>
          <div className="mb-8 flex flex-col gap-3 sm:flex-row">
            <a
              href={DEMO_BOOKING_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="group inline-flex h-12 w-full items-center justify-center gap-2 rounded-2xl bg-cream px-6 text-sm font-semibold text-ink transition-colors duration-300 ease-silk hover:bg-white active:scale-[0.98] sm:w-auto"
            >
              {t.hero.cta1}
              <ArrowRight className="h-4 w-4 transition-transform duration-300 ease-silk group-hover:translate-x-0.5" />
            </a>
            <a
              href="#como-funciona"
              className="edge-lit-quiet group inline-flex h-12 w-full items-center justify-center gap-2 rounded-2xl px-6 text-sm font-semibold text-cream active:scale-[0.98] sm:w-auto"
            >
              {t.hero.cta2}
              <ArrowDown className="h-4 w-4 transition-transform duration-300 ease-silk group-hover:translate-y-0.5" />
            </a>
          </div>
          <Link to="/download" className="mb-8 inline-flex items-center gap-2.5 text-sm font-medium text-cream/70 transition-colors hover:text-cream">
            <WindowsMark className="h-3.5 w-3.5" />
            <AppleMark className="h-3.5 w-3.5" />
            {t.finalCta.download}
          </Link>
          <div className="flex flex-wrap items-center gap-4 text-xs font-medium text-cream/45 md:gap-8">
            {[t.hero.trust1, t.hero.trust2, t.hero.trust3].map((trust: string) => (
              <span key={trust} className="flex items-center gap-2">
                <span className="flex h-4 w-4 items-center justify-center rounded-full bg-white/10 text-[8px] text-cream/80">✓</span>
                {trust}
              </span>
            ))}
          </div>
        </div>

        <HeroMoment moment={cards.hero} cards={cards} client={card.them} live={card.live} />
      </motion.div>
    </section>
  );
};

export default SharkHero;
