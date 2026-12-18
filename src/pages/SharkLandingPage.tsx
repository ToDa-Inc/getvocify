import { useEffect, useMemo } from "react";
import { useLocation } from "react-router-dom";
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
import { LanguageContext, useLanguage } from "@/lib/i18n";
import { sharkTranslations } from "@/lib/i18n-shark";

/**
 * The Shark landing (/shark): the new name, palette and story, beside the current landing at /, which is unchanged.
 * Every component on the page reads its copy from the language context; this page gives them the Shark copy, so the
 * shared sections (Equipos, FAQ) say Shark here and Vocify on /.
 */
const SharkLandingPage = () => {
  const location = useLocation();
  const app = useLanguage();
  const value = useMemo(() => ({ ...app, t: sharkTranslations[app.language] }), [app]);

  useEffect(() => {
    const previous = document.title;
    document.title = "Shark · Una ventaja injusta en cada venta";
    return () => {
      document.title = previous;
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
