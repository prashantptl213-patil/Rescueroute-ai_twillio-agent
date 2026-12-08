import { LayoutDashboard } from "lucide-react";
import Link from "next/link";

import { BrandMark, GithubIcon } from "@/components/landing/brand";
import { buttonStyles } from "@/components/ui/primitives";
import { NAV, SITE } from "@/lib/site";

export function SiteHeader() {
  return (
    <header className="sticky top-0 z-40 border-b border-shade/14 bg-ink-950/70 backdrop-blur-xl">
      <div className="mx-auto flex h-16 max-w-7xl items-center justify-between gap-6 px-5 sm:px-8">
        <BrandMark />
        <nav className="hidden items-center gap-1 md:flex" aria-label="Main">
          {NAV.map((item) => (
            <Link key={item.href} href={item.href} className={buttonStyles.ghost}>
              {item.label}
            </Link>
          ))}
        </nav>
        <div className="flex items-center gap-2">
          <a href={SITE.repository} className={buttonStyles.ghost} target="_blank" rel="noreferrer" aria-label="Source on GitHub">
            <GithubIcon className="h-5 w-5" />
          </a>
          <span className="hidden sm:block">
            <Link href="/dashboard" className={`${buttonStyles.secondary} px-4 py-2`}>
              <LayoutDashboard className="h-4 w-4" aria-hidden /> Dashboard
            </Link>
          </span>
        </div>
      </div>
    </header>
  );
}

export function SiteFooter() {
  return (
    <footer className="border-t border-shade/14">
      <div className="mx-auto flex max-w-7xl flex-col gap-6 px-5 py-10 text-sm text-ink-400 sm:flex-row sm:items-center sm:justify-between sm:px-8">
        <div className="flex items-center gap-3">
          <BrandMark compact />
          <p>
            Built by {SITE.author}. Providers, prices and dispatch are simulated — no real vehicle is sent.
          </p>
        </div>
        <div className="flex items-center gap-5">
          <a href={SITE.repository} target="_blank" rel="noreferrer" className="flex items-center gap-2 hover:text-ink-50">
            <GithubIcon className="h-4 w-4" /> Source
          </a>
          <Link href="/dashboard" className="hover:text-ink-50">
            Operations dashboard
          </Link>
          <span>MIT licence</span>
        </div>
      </div>
    </footer>
  );
}
