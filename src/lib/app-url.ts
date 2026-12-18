/**
 * App subdomain URL - used when landing (getvocify.com) and app (app.getvocify.com) are split.
 * Landing links (Get Started, Login) point here. In dev, defaults to current origin.
 */
function resolveAppUrl(): string {
  const env = import.meta.env.VITE_APP_URL;
  if (env) return env.replace(/\/$/, "");
  if (typeof window !== "undefined") {
    const host = window.location.hostname.toLowerCase();
    if (host === "getvocify.com" || host === "www.getvocify.com") return "https://app.getvocify.com";
    // Shark's site (formerly Vocify) has no app of its own yet: its sign-in and sign-up go to the same app.
    if (host === "getshark.io" || host === "www.getshark.io") return "https://app.getvocify.com";
    return window.location.origin; // app subdomain or localhost
  }
  return "http://localhost:8080";
}
export const APP_URL = resolveAppUrl();

const STAGING_API = "https://getvocify-staging.up.railway.app/api/v1";

/** Staging hostname always uses the staging Railway API, even if Vercel baked prod `VITE_API_URL`. */
export function resolveApiBase(): string {
  if (typeof window !== "undefined") {
    const host = window.location.hostname.toLowerCase();
    if (host === "staging.getvocify.com") return STAGING_API;
  }
  return import.meta.env.VITE_API_URL ?? "http://localhost:8888/api/v1";
}

/** Booking link for the demo call (founder-led sales, no self-serve signup yet) */
export const DEMO_BOOKING_URL =
  "https://meetings-eu1.hubspot.com/dani-zal/vocify-discovery";

/** Whether we're on the landing domain (marketing site only) */
export function isLandingDomain(): boolean {
  if (typeof window === "undefined") return false;
  const host = window.location.hostname.toLowerCase();
  return host === "getvocify.com" || host === "www.getvocify.com" || isSharkDomain();
}

/** Whether we're on Shark's own domain (getshark.io), where the Shark landing is the home page. */
export function isSharkDomain(): boolean {
  if (typeof window === "undefined") return false;
  const host = window.location.hostname.toLowerCase();
  return host === "getshark.io" || host === "www.getshark.io";
}

/** The Shark landing's address in a language: / and /en on getshark.io, /shark and /shark/en elsewhere. */
export function sharkHomePath(lang: "ES" | "EN"): string {
  const base = isSharkDomain() ? "" : "/shark";
  return lang === "EN" ? `${base}/en` : base || "/";
}

/** Paths that are valid on the landing domain (no redirect to app) */
const LANDING_PATHS = [
  "/",
  "/en",
  "/shark",
  "/shark/en",
  "/privacy",
  "/about",
  "/blog",
  "/terms",
  "/docs",
  "/docs/hubspot",
  "/support",
  "/mcp",
  "/download",
  "/teams/sdrs",
  "/teams/account-executives",
  "/teams/sales-managers",
  "/teams/field-reps",
  "/teams/revops",
];

export function isLandingPath(path: string): boolean {
  return LANDING_PATHS.includes(path);
}

/** The public address search engines should index for a landing path: on getshark.io, with the old /shark paths
 *  folded into the home page. Null for anything that is not a landing page (the app). */
export function canonicalLandingUrl(path: string): string | null {
  if (!isLandingPath(path)) return null;
  const folded = path === "/shark" ? "/" : path === "/shark/en" ? "/en" : path;
  return `https://getshark.io${folded}`;
}
