import type { ReactNode } from "react";
import { Link, NavLink } from "react-router-dom";
import { BookOpen, Moon, Send, Sun, type LucideIcon } from "lucide-react";
import { Wordmark } from "../brand/Logo";
import { useTheme } from "../lib/theme";

function NavItem({ to, icon: Icon, children }: { to: string; icon: LucideIcon; children: ReactNode }) {
  return (
    <NavLink
      to={to}
      className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm font-medium transition-colors"
      style={({ isActive }) => ({
        color: isActive ? "var(--text)" : "var(--text-muted)",
        background: isActive ? "var(--bg-sunken)" : "transparent",
      })}
    >
      {({ isActive }) => (
        <>
          <Icon className="h-4 w-4" aria-hidden="true" style={{ color: isActive ? "var(--accent)" : "currentColor" }} />
          {children}
        </>
      )}
    </NavLink>
  );
}

export function Shell({
  children,
  rightSlot,
  compactFooter = false,
}: {
  children: ReactNode;
  rightSlot?: ReactNode;
  compactFooter?: boolean;
}) {
  const { theme, toggle } = useTheme();
  return (
    <div className="flex min-h-dvh flex-col">
      <header
        className="sticky top-0 z-30 border-b backdrop-blur-md"
        style={{
          background: "color-mix(in srgb, var(--bg) 84%, transparent)",
          borderColor: "color-mix(in srgb, var(--line) 70%, transparent)",
        }}
      >
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3 sm:px-5 sm:py-3.5">
          <div className="flex min-w-0 items-center gap-2.5">
            <Link to="/" aria-label="NairaRail home" className="min-w-0 rounded-lg">
              <Wordmark className="gap-2 [&_.font-display]:text-[1.35rem] sm:[&_.font-display]:text-[1.55rem]" />
            </Link>
            <span
              className="hidden rounded-full px-2.5 py-0.5 text-[11px] font-semibold tracking-wide uppercase sm:inline-flex"
              style={{ background: "var(--amber-soft)", color: "var(--amber)" }}
              title="Solana devnet — test funds only"
            >
              devnet
            </span>
          </div>

          <nav className="flex shrink-0 items-center gap-1" aria-label="Site">
            {rightSlot ?? (
              <>
                <NavItem to="/app" icon={Send}>
                  App
                </NavItem>
                <NavItem to="/guide" icon={BookOpen}>
                  Guide
                </NavItem>
              </>
            )}
            <button
              type="button"
              onClick={toggle}
              aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
              className="surface pressable ml-1.5 rounded-full p-2"
            >
              {theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
          </nav>
        </div>
      </header>

      <div className="flex-1">{children}</div>

      <footer
        className={`mx-auto w-full max-w-6xl px-5 text-sm ${compactFooter ? "pt-8 pb-24 md:pb-10" : "pt-12 pb-10"}`}
        style={{ color: "var(--text-muted)" }}
      >
        <div className="h-px w-full" style={{ background: "var(--line)" }} />
        <div className="flex flex-wrap items-center justify-between gap-x-8 gap-y-4 pt-6">
          <div className="flex items-center gap-3">
            <Wordmark className="gap-2 [&_.font-display]:text-[1.3rem]" />
            <span
              className="rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
              style={{ background: "var(--amber-soft)", color: "var(--amber)" }}
            >
              devnet · test funds
            </span>
          </div>
          <nav className="flex flex-wrap items-center gap-x-5 gap-y-2" aria-label="Footer">
            <a
              href="https://t.me/NairaRail_bot"
              target="_blank"
              rel="noreferrer"
              className="rounded hover:underline"
            >
              Telegram
            </a>
            <Link to="/app" className="rounded hover:underline">
              Payer app
            </Link>
            <Link to="/guide" className="rounded hover:underline">
              Guide
            </Link>
            <a href="/docs" className="rounded hover:underline">
              API docs
            </a>
            <a href="/health" className="rounded hover:underline">
              Health
            </a>
          </nav>
        </div>
        <p className="max-w-[72ch] pt-4 text-[13px] leading-relaxed">
          Solana devnet · test funds only · unaudited. USDC and cNGN settle in a single atomic transaction
          with an on-chain receipt memo. Bank redemption is coming soon and is not part of this build.
        </p>
      </footer>
    </div>
  );
}
