import { lazy, Suspense } from "react";
import { Toaster } from "@/components/ui/toaster";
import { Toaster as Sonner } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import Index from "./pages/Index";
import RoleLandingPage from "./pages/teams/RoleLandingPage";
import McpPage from "./pages/McpPage";
import DownloadPage from "./pages/DownloadPage";
import PrivacyPage from "./pages/PrivacyPage";
import AboutPage from "./pages/AboutPage";
import BlogPage from "./pages/BlogPage";
import TermsPage from "./pages/TermsPage";
import DocsPage from "./pages/DocsPage";
import SupportPage from "./pages/SupportPage";
import NotFound from "./pages/NotFound";
import LoginPage from "./pages/auth/LoginPage";
import SignupPage from "./pages/auth/SignupPage";
import ForgotPasswordPage from "./pages/auth/ForgotPasswordPage";
import ResetPasswordPage from "./pages/auth/ResetPasswordPage";
import InviteAcceptPage from "./pages/auth/InviteAcceptPage";
import TeamPage from "./pages/dashboard/TeamPage";
import { InsightsRoute, ManagerOnly, RepOnly } from "./pages/dashboard/headOfSalesRoutes";
import SalesProcessPage from "./pages/dashboard/SalesProcessPage";
import TeamRepDetailPage from "./pages/dashboard/TeamRepDetailPage";
import CoachPage from "./pages/dashboard/CoachPage";
import ReportPage from "./pages/dashboard/ReportPage";
import BillingPage from "./pages/dashboard/BillingPage";
import AdminCompaniesPage from "./pages/admin/AdminCompaniesPage";
import AdminCompanyDetailPage from "./pages/admin/AdminCompanyDetailPage";
import DashboardLayout from "./components/dashboard/DashboardLayout";
import { DashboardThemeProvider } from "./components/ThemeProvider";
import DashboardHome from "./pages/dashboard/DashboardHome";
import RecordPage from "./pages/dashboard/RecordPage";
import { RepHome } from "@/features/today/components/RepHome";
import { PrepListPage } from "@/features/preps/components/PrepListPage";
import { PrepPage } from "@/features/preps/components/PrepPage";
import InteractionsPage from "./pages/dashboard/InteractionsPage";
import MemoDetail from "./pages/dashboard/MemoDetail";
import IntegrationsPage from "./pages/dashboard/IntegrationsPage";
import SettingsPage from "./pages/dashboard/SettingsPage";
import SettingsLayout from "./pages/dashboard/settings/SettingsLayout";
import CallingSection from "./pages/dashboard/settings/CallingSection";
import SystemSection from "./pages/dashboard/settings/SystemSection";
import { CalendarSettings } from "@/components/dashboard/settings/CalendarSettings";
import OfferSection from "./pages/dashboard/settings/OfferSection";
import PreferencesSection from "./pages/dashboard/settings/PreferencesSection";
import CrmProviderPage from "./pages/dashboard/settings/CrmProviderPage";
import SettingsIndex from "./pages/dashboard/settings/SettingsIndex";
import AgentsSection from "./pages/dashboard/settings/AgentsSection";
import ConsentPage from "./pages/oauth/ConsentPage";
import ProfilePage from "./pages/dashboard/ProfilePage";
import UsagePage from "./pages/dashboard/UsagePage";
import DemoBuyerSection from "@/features/demo-buyer/DemoBuyerSection";
import ObjectionCopilotPage from "./pages/dashboard/ObjectionCopilotPage";
import AdminLayout from "./components/admin/AdminLayout";
import AdminAccountsPage from "./pages/admin/AdminAccountsPage";
import AdminAccountDetailPage from "./pages/admin/AdminAccountDetailPage";

import { LanguageProvider } from "@/lib/i18n";
import { AuthProvider, useAuth } from "@/features/auth";
import { Navigate, useLocation } from "react-router-dom";
import { useEffect } from "react";
import { isLandingDomain, isLandingPath, isSharkDomain, canonicalLandingUrl, APP_URL } from "@/lib/app-url";
import { sessionGateView } from "@/lib/auth-session";
import { VocifyLoader } from "@/components/ui/vocify-loader";

/** An old route that lives on elsewhere; its query (`?author=`) and hash come along. */
const MovedTo = ({ pathname }: { pathname: string }) => {
  const { search, hash } = useLocation();
  return <Navigate to={{ pathname, search, hash }} replace />;
};

/** What search engines read for this address: its own canonical on getshark.io, the ES/EN pair on the home page,
 *  and noindex for the app (app.getvocify.com) and any page that is not part of the public site. */
const SearchTags = () => {
  const { pathname } = useLocation();
  useEffect(() => {
    const head = document.head;
    const canonical = isLandingDomain() ? canonicalLandingUrl(pathname) : null;
    const link = head.querySelector<HTMLLinkElement>('link[rel="canonical"]');
    if (link && canonical) link.href = canonical;
    const ogUrl = head.querySelector<HTMLMetaElement>('meta[property="og:url"]');
    if (ogUrl && canonical) ogUrl.content = canonical;
    const home = canonical === "https://getshark.io/" || canonical === "https://getshark.io/en";
    head.querySelectorAll('link[rel="alternate"][hreflang]').forEach((alt) => alt.remove());
    if (home) {
      for (const [lang, href] of [["es", "https://getshark.io/"], ["en", "https://getshark.io/en"], ["x-default", "https://getshark.io/"]]) {
        const alt = document.createElement("link");
        alt.rel = "alternate";
        alt.hreflang = lang;
        alt.href = href;
        head.appendChild(alt);
      }
    }
    const rule = canonical ? "index, follow, max-image-preview:large, max-snippet:-1, max-video-preview:-1" : "noindex, nofollow";
    for (const name of ["robots", "googlebot"]) {
      let meta = head.querySelector<HTMLMetaElement>(`meta[name="${name}"]`);
      if (!meta) {
        meta = document.createElement("meta");
        meta.name = name;
        head.appendChild(meta);
      }
      meta.content = rule;
    }
  }, [pathname]);
  return null;
};

/** Redirects getvocify.com/login, /dashboard, etc. → app.getvocify.com */
const LandingDomainRedirect = () => {
  const location = useLocation();
  const needsRedirect = isLandingDomain() && !isLandingPath(location.pathname);

  useEffect(() => {
    if (needsRedirect) {
      window.location.replace(APP_URL + location.pathname + location.search);
    }
  }, [needsRedirect, location.pathname, location.search]);

  if (needsRedirect) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-cream">
        <VocifyLoader size="md" />
      </div>
    );
  }
  return null;
};

const ProtectedRoute = ({ children }: { children: React.ReactNode }) => {
  const { isAuthenticated, isLoading, hasStoredSession, restoreSession, logout } = useAuth();
  const gate = sessionGateView({ isLoading, hasStoredSession, isAuthenticated });

  if (gate === "loading") {
    return (
      <div className="min-h-screen flex items-center justify-center bg-cream">
        <VocifyLoader size="md" />
      </div>
    );
  }

  if (gate === "login") {
    return <Navigate to="/login" replace />;
  }

  if (gate === "restore-failed") {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center gap-4 bg-cream px-6">
        <VocifyLoader size="md" label="Restoring your session" />
        <button
          type="button"
          className="text-[10px] font-black uppercase tracking-widest text-beige hover:underline"
          onClick={() => restoreSession()}
        >
          Try again
        </button>
        <button
          type="button"
          data-testid="session-sign-out"
          className="text-[10px] font-black uppercase tracking-widest text-muted-foreground hover:text-foreground hover:underline"
          onClick={async () => {
            await logout();
            window.location.replace("/login");
          }}
        >
          Sign out
        </button>
      </div>
    );
  }
  
  return <>{children}</>;
};

// The Shark landing (/shark), loaded only when visited so / keeps its bundle.
const SharkLandingPage = lazy(() => import("./pages/SharkLandingPage"));
const sharkPage = <Suspense fallback={null}><SharkLandingPage /></Suspense>;


// Development only: every state of the playbook assistant screens with made-up data (no login). The condition is a
// build-time constant, so the page is not part of the production bundle.
const PlaybookAssistantPreview = import.meta.env.DEV ? lazy(() => import("./pages/dev/PlaybookAssistantPreview")) : null;
const PlaybookWindowsPreview = import.meta.env.DEV ? lazy(() => import("./pages/dev/PlaybookWindowsPreview")) : null;
const CoachingCallPreview = import.meta.env.DEV ? lazy(() => import("./pages/dev/CoachingCallPreview")) : null;

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: Infinity,
      gcTime: Infinity,
      refetchOnWindowFocus: false,
    },
  },
});

const App = () => (
  <QueryClientProvider client={queryClient}>
    <AuthProvider>
      <LanguageProvider>
      <TooltipProvider delayDuration={200}>
        <Toaster />
        <Sonner />
        <BrowserRouter>
          <LandingDomainRedirect />
          <SearchTags />
          <Routes>
            <Route path="/" element={isSharkDomain() ? sharkPage : <Index />} />
            {PlaybookAssistantPreview ? (
              <Route path="/__preview/playbook-assistant" element={<Suspense fallback={null}><PlaybookAssistantPreview /></Suspense>} />
            ) : null}
            {PlaybookWindowsPreview ? (
              <Route path="/__preview/playbook-windows" element={<Suspense fallback={null}><PlaybookWindowsPreview /></Suspense>} />
            ) : null}
            {CoachingCallPreview ? (
              <Route path="/__preview/coaching-call" element={<Suspense fallback={null}><CoachingCallPreview /></Suspense>} />
            ) : null}
            <Route path="/en" element={isSharkDomain() ? sharkPage : <Index />} />
            <Route path="/shark" element={sharkPage} />
            <Route path="/shark/en" element={sharkPage} />
            <Route path="/mcp" element={<McpPage />} />
            <Route path="/download" element={<DownloadPage />} />
            <Route path="/teams/sdrs" element={<RoleLandingPage role="sdr" />} />
            <Route path="/teams/account-executives" element={<RoleLandingPage role="ae" />} />
            <Route path="/teams/sales-managers" element={<RoleLandingPage role="manager" />} />
            <Route path="/teams/field-reps" element={<RoleLandingPage role="field" />} />
            <Route path="/teams/revops" element={<RoleLandingPage role="revops" />} />
            <Route path="/privacy" element={<PrivacyPage />} />
            <Route path="/about" element={<AboutPage />} />
            <Route path="/blog" element={<BlogPage />} />
            <Route path="/terms" element={<TermsPage />} />
            <Route path="/docs" element={<DocsPage />} />
            <Route path="/docs/hubspot" element={<DocsPage />} />
            <Route path="/support" element={<SupportPage />} />
            <Route path="/login" element={<LoginPage />} />
            <Route path="/oauth/consent" element={<ConsentPage />} />
            <Route path="/signup" element={<SignupPage />} />
            <Route path="/forgot-password" element={<ForgotPasswordPage />} />
            <Route path="/reset-password/:token" element={<ResetPasswordPage />} />
            <Route path="/invite/:token" element={<InviteAcceptPage />} />
            <Route path="/admin" element={<AdminLayout />}>
              <Route index element={<AdminAccountsPage />} />
              <Route path="companies" element={<AdminCompaniesPage />} />
              <Route path="companies/:companyId" element={<AdminCompanyDetailPage />} />
              <Route path="accounts/:userId" element={<AdminAccountDetailPage />} />
            </Route>
            <Route path="/dashboard" element={
              <DashboardThemeProvider>
                <ProtectedRoute>
                  <DashboardLayout />
                </ProtectedRoute>
              </DashboardThemeProvider>
            }>
              <Route index element={<DashboardHome />} />
              <Route path="record" element={<RecordPage />} />
              <Route path="conversations" element={<InteractionsPage />} />
              <Route path="interactions" element={<MovedTo pathname="/dashboard/conversations" />} />
              <Route path="memos" element={<MovedTo pathname="/dashboard/conversations" />} />
              <Route path="memos/:id" element={<MemoDetail />} />
              <Route path="integrations" element={<IntegrationsPage />} />
              <Route path="profile" element={<ProfilePage />} />
              <Route path="settings" element={<SettingsLayout />}>
                <Route index element={<SettingsIndex />} />
                <Route path="preferences" element={<PreferencesSection />} />
                <Route path="crm" element={<SettingsPage />} />
                <Route path="crm/:provider" element={<CrmProviderPage />} />
                <Route path="calling" element={<CallingSection />} />
                <Route path="calendar" element={<CalendarSettings />} />
                <Route path="offer" element={<OfferSection />} />
                <Route path="transcription" element={<Navigate to="/dashboard/settings/preferences" replace />} />
                <Route path="brief" element={<Navigate to="/dashboard/settings/preferences" replace />} />
                <Route path="team" element={<TeamPage />} />
                <Route path="integrations" element={<IntegrationsPage />} />
                <Route path="usage" element={<UsagePage />} />
                <Route path="agents" element={<AgentsSection />} />
                <Route path="billing" element={<BillingPage />} />
                <Route path="system" element={<SystemSection />} />
                <Route path="demo" element={<DemoBuyerSection />} />
              </Route>
              <Route path="insights" element={<InsightsRoute />} />
              {/* Playbook: the editor (Head of Sales); a member lands on the Coaching tab. Its health and objections are in Equipo. */}
              <Route path="playbook" element={<ManagerOnly><SalesProcessPage /></ManagerOnly>} />
              <Route path="process" element={<MovedTo pathname="/dashboard/playbook" />} />
              {/* The playbook editor left Ajustes; outside the settings layout so its tab guard does not bounce the old URL first. */}
              <Route path="settings/playbooks" element={<Navigate to="/dashboard/playbook" replace />} />
              <Route path="insights/rep/:userId" element={<TeamRepDetailPage />} />
              <Route path="coach" element={<RepOnly><CoachPage /></RepOnly>} />
              {/* T13: MANAGER_HOME_ENABLED moves an owner/admin's home to the team panel;
                  this is where "go to my Today" points a manager who also sells. */}
              <Route path="today" element={<RepHome />} />
              <Route path="prep" element={<PrepListPage />} />
              <Route path="prep/:contactId" element={<PrepPage />} />
              <Route path="ask" element={<Navigate to="/dashboard" replace state={{ ask: true }} />} />
              <Route path="reports/:id" element={<ReportPage />} />
              <Route path="team" element={<Navigate to="/dashboard/settings/team" replace />} />
              <Route path="billing" element={<Navigate to="/dashboard/settings/billing" replace />} />
              <Route path="calling" element={<Navigate to="/dashboard/settings/calling" replace />} />
              <Route path="settings/glossary" element={<Navigate to="/dashboard/settings/preferences" replace />} />
              <Route path="usage" element={<Navigate to="/dashboard/settings/usage" replace />} />
              <Route path="copilot" element={<ObjectionCopilotPage />} />
              <Route path="*" element={<NotFound />} />
            </Route>
            <Route path="*" element={<NotFound />} />
          </Routes>
        </BrowserRouter>
      </TooltipProvider>
    </LanguageProvider>
  </AuthProvider>
</QueryClientProvider>
);

export default App;
