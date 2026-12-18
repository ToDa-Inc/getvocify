import { useEffect, useMemo } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import FAQSection from "@/components/landing/FAQSection";
import FoundersSection from "@/components/landing/FoundersSection";
import SharkFooter from "@/components/landing/SharkFooter";
import SharkHeader from "@/components/landing/SharkHeader";
import SharkHero from "@/components/landing/SharkHero";
import SharkPricing from "@/components/landing/SharkPricing";
import SharkProblem from "@/components/landing/SharkProblem";
import TeamsSection from "@/components/landing/TeamsSection";
import WhereItFalls from "@/components/landing/WhereItFalls";
import "@/components/landing/brand-shark.css";
import { LanguageContext, useLanguage, type Language } from "@/lib/i18n";
import { sharkHomePath } from "@/lib/app-url";
import { htmlLang, writeStoredAppLanguage } from "@/lib/app-language";
import { sharkTranslations } from "@/lib/i18n-shark";

/**
 * The Shark landing (/shark): the new name, palette and story, beside the current landing at /, which is unchanged.
 * Every component on the page reads its copy from the language context; this page gives them the Shark copy, so the
 * shared sections (Equipos, FAQ) say Shark here and Vocify on /.
 */
const SharkLandingPage = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const app = useLanguage();
  // The address says the language, so an English link stays English: /en and /shark/en are English, the rest Spanish.
  const language: Language = location.pathname === "/en" || location.pathname.startsWith("/shark/en") ? "EN" : "ES";
  const value = useMemo(
    () => ({
      ...app,
      language,
      t: sharkTranslations[language],
      setLanguage: (next: Language) => {
        writeStoredAppLanguage(next);
        navigate(sharkHomePath(next) + location.hash);
      },
    }),
    [app, language, navigate, location.hash],
  );

  useEffect(() => {
    document.documentElement.lang = htmlLang(language);
    document.title = language === "EN" ? "Shark · An unfair advantage in every sale" : "Shark · Una ventaja injusta en cada venta";
  }, [language]);

  useEffect(() => {
    const previous = document.title;
    // Pulling past the top (the rubber-band bounce on Mac and iPhone) showed the page's cream background as a white
    // band above the dark hero. On this page the canvas is charcoal, and the bounce is turned off.
    const root = document.documentElement;
    const before = { bg: root.style.backgroundColor, bodyBg: document.body.style.backgroundColor, overscroll: root.style.overscrollBehaviorY };
    root.style.backgroundColor = "hsl(0 0% 4%)";
    document.body.style.backgroundColor = "hsl(0 0% 4%)";
    root.style.overscrollBehaviorY = "none";
    return () => {
      document.title = previous;
      root.style.backgroundColor = before.bg;
      document.body.style.backgroundColor = before.bodyBg;
      root.style.overscrollBehaviorY = before.overscroll;
    };
  }, []);

  useEffect(() => {
    const raw = location.hash.replace(/^#/, "");
    if (!raw) return;
    const el = document.getElementById(decodeURIComponent(raw));
    if (el) requestAnimationFrame(() => el.scrollIntoView({ behavior: "smooth", block: "start" }));
  }, [location.pathname, location.hash]);

  return (
    <LanguageContext.Provider value={value}>
      <div className="brand-shark min-h-screen bg-background">
        <SharkHeader />
        <main>
          <SharkHero />
          <SharkProblem />
          <WhereItFalls />
          <TeamsSection />
          <FoundersSection />
          <SharkPricing />
          <FAQSection />
        </main>
        <SharkFooter />
      </div>
    </LanguageContext.Provider>
  );
};

export default SharkLandingPage;
