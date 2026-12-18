import type { ReactNode } from "react";
import SharkLogo from "@/components/landing/shark/SharkLogo";

/** Login and sign-up (Shark kit): the form on a solid light surface, a strip of the dark ocean beside it on wide
 *  screens. On a phone the ocean is left out and the wordmark sits above the form. */
const AuthShell = ({ children }: { children: ReactNode }) => (
  <div className="grid min-h-screen bg-background lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
    <aside className="relative hidden overflow-hidden bg-ink lg:block">
      <img src="/shark/ocean-dark.jpg" alt="" className="absolute inset-0 h-full w-full object-cover" />
      <div className="absolute inset-0 bg-gradient-to-b from-black/40 via-transparent to-black/50" aria-hidden />
      <SharkLogo className="relative z-10 m-10 h-7 text-white" />
    </aside>
    <main className="flex flex-col items-center justify-center p-6">
      <SharkLogo className="mb-10 h-6 text-foreground lg:hidden" />
      {children}
    </main>
  </div>
);

export default AuthShell;
