import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { animated } from "@react-spring/web";
import {
  ArrowRight,
  ArrowUpRight,
  BadgeCheck,
  Briefcase,
  ChevronDown,
  FileCheck2,
  HeartHandshake,
  Home,
  Lock,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Users,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { Shell } from "../components/Shell";
import { FlowDiagram } from "../components/FlowDiagram";
import { Counter } from "../components/Counter";
import { useLift } from "../lib/springs";
import { getPublicMetrics, getPublicRate, type PublicMetrics, type PublicRate } from "../lib/api";
import {
  afterSpread,
  expiryMs,
  formatClock,
  formatNaira,
  formatRateNaira,
  formatSpreadPct,
  shortAddr,
} from "../lib/format";

const BOT_URL = "https://t.me/NairaRail_bot";
const PROOF_PAYER_TX =
  "3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb";
const PROOF_AGENT_TX =
  "3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y";
const MANDATE_PROGRAM = "7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8";
const USDC_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU";
const CNGN_MINT = "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg";

const USE_CASES: { img: string; alt: string; icon: LucideIcon; title: string; line: string }[] = [
  {
    img: "/images/compound.webp",
    alt: "A quiet residential street",
    icon: Briefcase,
    title: "Contractors",
    line: "Pay Lagos & Abuja teams straight in cNGN",
  },
  {
    img: "/images/phone-yellow.webp",
    alt: "A woman checking her phone",
    icon: HeartHandshake,
    title: "Family support",
    line: "No hidden FX spread or bank screenshots",
  },
  {
    img: "/images/school.webp",
    alt: "Students smiling",
    icon: Home,
    title: "Recurring bills",
    line: "Schedule paydays inside strict weekly caps",
  },
  {
    img: "/images/house-chat.webp",
    alt: "People working together",
    icon: Users,
    title: "Remote payroll",
    line: "Batch-quote your saved list in one review",
  },
];

const STEPS: { icon: LucideIcon; title: string; line: string }[] = [
  { icon: Zap, title: "Get a firm quote", line: "Live reference rate, spread, min received, and countdown" },
  { icon: Lock, title: "Sign once", line: "USDC to desk and cNGN to recipient settle in one atomic tx" },
  { icon: FileCheck2, title: "Verify the receipt", line: "Both sides check the memo hash directly on Solana" },
];

const ASSETS: { img: string; code: string; label: string }[] = [
  { img: "/logos/usdc.svg", code: "USDC", label: "Dollar leg in" },
  { img: "/logos/cngn.svg", code: "cNGN", label: "Naira leg out" },
  { img: "/flags/ng.svg", code: "NGN", label: "Nigeria corridor" },
  { img: "/flags/us.svg", code: "USD", label: "Treasury balance" },
];

const RAILS: { img: string; name: string; what: string }[] = [
  { img: "/logos/solana.svg", name: "Solana", what: "Atomic settlement" },
  { img: "/logos/usdc.svg", name: "USDC", what: "Circle devnet dollar" },
  { img: "/logos/cngn.svg", name: "cNGN", what: "Token-2022 naira" },
  { img: "/logos/jupiter.svg", name: "Jupiter", what: "Live reference rate" },
  { img: "/logos/phantom.svg", name: "Phantom", what: "SIWS & tx signing" },
  { img: "/logos/solflare.svg", name: "Solflare", what: "Or any Solana wallet" },
  { img: "/logos/telegram.svg", name: "Telegram", what: "@NairaRail_bot" },
  { img: "/icon.svg", name: "Mandate Guard", what: "On-chain SPL vault" },
];

const FAQ: { q: string; a: string }[] = [
  {
    q: "Does NairaRail hold my USDC?",
    a: "No. In payer-signed mode your USDC stays in your wallet until the exact atomic transaction that delivers cNGN to the recipient. In autonomous mode, your USDC sits in a program-owned Mandate vault that only your owner key can withdraw.",
  },
  {
    q: "Can the desk take my USDC and fail to send cNGN?",
    a: "Not in a settled fill. Both transfers and the receipt memo live in one Solana transaction. Either both legs land together or the entire transaction fails and no money moves.",
  },
  {
    q: "Can the AI agent spend more than I allow?",
    a: "No. Chat never moves money—it only proposes confirmation cards. Autonomous payouts run in vault mode where the on-chain Mandate program enforces per-payout caps, rolling 24-hour caps, destination allowlists, freeze, and expiry.",
  },
  {
    q: "What happens if a transaction outcome is unknown?",
    a: "NairaRail never retries blindly. A post-send read failure is marked UNKNOWN_OUTCOME with its transaction id and stopped for a human to verify first.",
  },
  {
    q: "Can recipients withdraw cNGN straight to a Nigerian bank?",
    a: "Not in this devnet build. Today recipients receive on-chain cNGN in their Solana wallet. Bank redemption via the issuer's KYC merchant API is planned for mainnet.",
  },
];

function FaqItem({ q, a }: { q: string; a: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div className="border-t" style={{ borderColor: "var(--line)" }}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-controls={id}
        className="flex w-full items-center justify-between gap-6 rounded-lg py-4 text-left text-[15px] font-semibold"
      >
        <span>{q}</span>
        <ChevronDown
          className="h-4 w-4 shrink-0 transition-transform duration-200"
          style={{ color: "var(--accent)", transform: open ? "rotate(180deg)" : "none" }}
        />
      </button>
      <div
        id={id}
        className="grid transition-[grid-template-rows] duration-200"
        style={{
          gridTemplateRows: open ? "1fr" : "0fr",
          transitionTimingFunction: "var(--ease-out)",
        }}
      >
        <div className="min-h-0 overflow-hidden">
          <p className="max-w-[62ch] pb-5 text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
            {a}
          </p>
        </div>
      </div>
    </div>
  );
}

function UseCaseTile({ item, className = "" }: { item: (typeof USE_CASES)[number]; className?: string }) {
  const Icon = item.icon;
  return (
    <figure className={`group relative overflow-hidden rounded-2xl ${className}`}>
      <img
        src={item.img}
        alt={item.alt}
        loading="lazy"
        decoding="async"
        className="h-full w-full object-cover transition-transform duration-700 group-hover:scale-[1.04]"
        style={{ transitionTimingFunction: "var(--ease-out)" }}
      />
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 bottom-0 h-2/3 bg-gradient-to-t from-black/80 via-black/35 to-transparent"
      />
      <figcaption className="absolute inset-x-0 bottom-0 flex items-end gap-3 p-4 text-white md:p-5">
        <span
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl"
          style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
        >
          <Icon className="h-[18px] w-[18px]" strokeWidth={2.2} />
        </span>
        <span className="min-w-0">
          <span className="block font-display text-2xl leading-none md:text-[1.75rem]">{item.title}</span>
          <span className="mt-1 block text-[13px] text-white/85">{item.line}</span>
        </span>
      </figcaption>
    </figure>
  );
}

export function Landing() {
  const [rate, setRate] = useState<PublicRate | null>(null);
  const [rateLoading, setRateLoading] = useState(true);
  const [rateError, setRateError] = useState<string | null>(null);
  const [metrics, setMetrics] = useState<PublicMetrics | null>(null);
  const [receiptId, setReceiptId] = useState("");
  const [receiptErr, setReceiptErr] = useState("");

  const navigate = useNavigate();
  const cta = useLift(2);
  const cta2 = useLift(2);

  const loadRate = useCallback(async () => {
    setRateLoading(true);
    setRateError(null);
    try {
      const r = await getPublicRate();
      setRate(r);
    } catch (e) {
      setRate(null);
      const err = e as { code?: string; message?: string };
      setRateError(err?.code ? `${err.code}: ${err.message || "Rate unavailable"}` : "Rate unavailable");
    } finally {
      setRateLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRate();
    getPublicMetrics().then(setMetrics).catch(() => setMetrics(null));
  }, [loadRate]);

  const effectiveMicro = rate
    ? rate.rate_out_micro || Number(afterSpread(rate.rate_micro, rate.spread_bps))
    : 0;
  const isRateStale =
    !!rate && (rate.stale || (rate.expires_at ? expiryMs(rate.expires_at) < Date.now() : false));
  const fiveDollarCngn = effectiveMicro ? 5n * BigInt(effectiveMicro) : null;

  function onLookupReceipt(e: FormEvent) {
    e.preventDefault();
    const cleaned = receiptId.trim();
    if (!cleaned) {
      setReceiptErr("Enter a receipt id, payout id, or Solana transaction signature.");
      return;
    }
    setReceiptErr("");
    navigate(`/r/${encodeURIComponent(cleaned)}`);
  }

  return (
    <Shell>
      <main>
        {/* Hero */}
        <section className="mx-auto grid max-w-6xl items-center gap-12 px-5 pt-8 pb-24 md:grid-cols-[1fr_1.05fr] md:gap-10 md:pt-14 md:pb-28">
          <div className="max-w-xl">
            <div className="mb-4 inline-flex items-center gap-2 rounded-full px-3 py-1 text-xs font-semibold" style={{ background: "var(--amber-soft)", color: "var(--amber)" }}>
              <span className="h-2 w-2 rounded-full" style={{ background: "var(--amber)" }} />
              Solana devnet · test funds only
            </div>

            <h1 className="font-display text-[3.1rem] leading-[1.02] tracking-[-0.02em] text-balance md:text-[4.5rem]">
              Pay people in naira, from USDC, on{" "}
              <span className="highlight px-2">Solana.</span>
            </h1>

            <p className="mt-6 max-w-md text-[17px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
              Hold USDC. Get a firm naira quote, settle both legs atomically into cNGN, and give both sides an on-chain receipt — inside limits you set.
            </p>

            <div className="mt-8 flex flex-wrap items-center gap-x-5 gap-y-3">
              <animated.div {...cta.bind} style={cta.style}>
                <Link
                  to="/app"
                  style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                  className="group inline-flex items-center gap-2 rounded-xl px-5 py-3.5 text-[15px] font-semibold shadow-[0_8px_20px_-10px_rgb(0_0_0/0.35)]"
                >
                  Start a payout
                  <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" />
                </Link>
              </animated.div>
              <a
                href={BOT_URL}
                target="_blank"
                rel="noreferrer"
                className="rounded-lg text-[15px] font-medium underline underline-offset-4"
                style={{ color: "var(--text)" }}
              >
                Open @NairaRail_bot
              </a>
            </div>

            {/* Live public rate strip — never hardcoded */}
            <div
              className="surface mt-8 rounded-2xl p-4"
              role="status"
              aria-live="polite"
            >
              <div className="flex items-center justify-between gap-3">
                <span className="text-xs font-semibold tracking-wide uppercase" style={{ color: "var(--text-muted)" }}>
                  Live public rate
                </span>
                <div className="flex items-center gap-2">
                  {rateLoading ? (
                    <span className="rounded-full px-2.5 py-0.5 text-xs font-medium" style={{ background: "var(--bg-sunken)", color: "var(--text-muted)" }}>
                      Loading
                    </span>
                  ) : rateError ? (
                    <span className="rounded-full px-2.5 py-0.5 text-xs font-medium" style={{ background: "var(--danger-soft)", color: "var(--danger)" }}>
                      Rate unavailable
                    </span>
                  ) : (
                    <span
                      className="rounded-full px-2.5 py-0.5 text-xs font-medium"
                      style={{
                        background: isRateStale ? "var(--amber-soft)" : "var(--accent-soft)",
                        color: isRateStale ? "var(--amber)" : "var(--accent)",
                      }}
                    >
                      {isRateStale ? "Stale" : "Fresh"}
                    </span>
                  )}
                  <button
                    type="button"
                    onClick={() => void loadRate()}
                    aria-label="Refresh public rate"
                    className="pressable rounded-lg p-1"
                    style={{ color: "var(--text-muted)" }}
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${rateLoading ? "animate-spin" : ""}`} />
                  </button>
                </div>
              </div>

              {rate ? (
                <div className="mt-2">
                  <p className="text-xl font-semibold tabular-nums">
                    1 USDC = {formatRateNaira(effectiveMicro)} <span className="text-sm font-normal" style={{ color: "var(--text-muted)" }}>cNGN</span>
                  </p>
                  <p className="mt-1 text-xs tabular-nums" style={{ color: "var(--text-muted)" }}>
                    Ref {formatRateNaira(rate.rate_micro)} via {rate.source} · {formatSpreadPct(rate.spread_bps)} spread · observed {formatClock(rate.at_iso ?? rate.at)}
                  </p>
                </div>
              ) : rateError ? (
                <div className="mt-2">
                  <p className="text-sm font-semibold" style={{ color: "var(--danger)" }}>
                    Rate unavailable
                  </p>
                  <p className="mt-0.5 text-xs" style={{ color: "var(--text-muted)" }}>
                    No rate is shown when the public feed is unreachable ({rateError}).
                  </p>
                </div>
              ) : (
                <p className="mt-2 text-sm" style={{ color: "var(--text-muted)" }}>
                  Reading live desk quote…
                </p>
              )}
            </div>

            <ul className="mt-7 flex flex-wrap items-center gap-x-6 gap-y-2.5 text-sm" style={{ color: "var(--text-muted)" }}>
              <li className="flex items-center gap-2">
                <ShieldCheck className="h-4 w-4" style={{ color: "var(--accent)" }} />
                Atomic USDC → cNGN
              </li>
              <li className="flex items-center gap-2">
                <Sparkles className="h-4 w-4" style={{ color: "var(--accent)" }} />
                AI agent inside caps
              </li>
              <li className="flex items-center gap-2">
                <FileCheck2 className="h-4 w-4" style={{ color: "var(--accent)" }} />
                On-chain receipt memo
              </li>
            </ul>
          </div>

          <div className="relative mx-auto w-full max-w-[34rem] md:mx-0 md:justify-self-end">
            <div className="overflow-hidden rounded-[1.75rem] shadow-[0_30px_60px_-30px_rgb(0_0_0/0.45)]">
              <img
                src="/images/friends.webp"
                alt="People reviewing a payout on their phone"
                width={1800}
                height={1200}
                fetchPriority="high"
                className="aspect-[4/5] w-full object-cover object-[60%_center] md:aspect-[5/6]"
              />
            </div>
            <div
              className="absolute top-5 right-5 flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[13px] font-semibold shadow-[0_8px_18px_-8px_rgb(0_0_0/0.4)]"
              style={{ background: "var(--bg-raised)", color: "var(--text)" }}
            >
              <Lock className="h-3.5 w-3.5" style={{ color: "var(--accent)" }} />
              Atomic · Both legs or neither
            </div>
            <div
              className="surface absolute -bottom-10 left-3 w-[82%] rounded-2xl p-3 shadow-[0_24px_48px_-20px_rgb(0_0_0/0.5)] sm:left-5 md:-left-10 md:w-[78%]"
            >
              <FlowDiagram className="w-full" large />
            </div>
          </div>
        </section>

        {/* Use cases */}
        <section className="py-20" style={{ background: "var(--bg-sunken)" }}>
          <div className="mx-auto max-w-6xl px-5">
            <h2 className="font-display text-4xl tracking-[-0.02em] text-balance md:text-5xl">
              Dollar treasury. Naira payday.
            </h2>
            <div className="mt-10 grid grid-cols-2 gap-3 md:h-[34rem] md:grid-cols-3 md:grid-rows-2 md:gap-4">
              <UseCaseTile item={USE_CASES[0]} className="col-span-2 h-72 md:col-span-1 md:row-span-2 md:h-auto" />
              <UseCaseTile item={USE_CASES[1]} className="h-56 md:h-auto" />
              <UseCaseTile item={USE_CASES[2]} className="h-56 md:h-auto" />
              <UseCaseTile item={USE_CASES[3]} className="col-span-2 h-56 md:h-auto" />
            </div>
          </div>
        </section>

        {/* Three steps */}
        <section className="mx-auto max-w-6xl px-5 py-20">
          <h2 className="font-display text-4xl tracking-[-0.02em] md:text-5xl">Three moments.</h2>
          <ol className="mt-10 grid gap-8 sm:grid-cols-3 sm:gap-6">
            {STEPS.map((s, i) => {
              const Icon = s.icon;
              return (
                <li key={s.title} className="flex items-start gap-4 sm:flex-col sm:gap-5">
                  <span
                    className="relative flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl"
                    style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                  >
                    <Icon className="h-6 w-6" strokeWidth={2} />
                    <span
                      className="absolute -top-2 -right-2 flex h-6 w-6 items-center justify-center rounded-full text-[11px] font-bold tabular-nums"
                      style={{ background: "var(--text)", color: "var(--bg)" }}
                      aria-hidden="true"
                    >
                      {i + 1}
                    </span>
                  </span>
                  <span>
                    <span className="block text-lg font-semibold">{s.title}</span>
                    <span className="mt-0.5 block text-[15px]" style={{ color: "var(--text-muted)" }}>
                      {s.line}
                    </span>
                  </span>
                </li>
              );
            })}
          </ol>
        </section>

        {/* Corridor + Receipt lookup */}
        <section id="verify" className="mx-auto max-w-6xl px-5 pb-20">
          <div
            className="grid items-center gap-10 overflow-hidden rounded-[1.75rem] md:grid-cols-2"
            style={{ background: "var(--accent-soft)" }}
          >
            <div className="p-6 md:p-10">
              <h2 className="font-display text-4xl tracking-[-0.02em] text-balance md:text-5xl">
                USDC in. cNGN out.
              </h2>
              <p className="mt-3 text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
                {fiveDollarCngn
                  ? `At the current public reference, 5.00 USDC converts to roughly ${formatNaira(fiveDollarCngn)} cNGN after the desk spread. Your firm quote locks the exact minimum before you sign.`
                  : "Request a firm quote in the app to lock the exact rate, spread, and minimum cNGN received before you sign."}
              </p>
              <ul className="mt-6 grid grid-cols-2 gap-2.5">
                {ASSETS.map((a) => (
                  <li
                    key={a.code}
                    className="flex items-center gap-2.5 rounded-xl px-3 py-2.5"
                    style={{ background: "var(--bg-raised)" }}
                  >
                    <span className="flex h-8 w-8 shrink-0 items-center justify-center overflow-hidden rounded-full bg-white ring-1 ring-black/5">
                      <img
                        src={a.img}
                        alt=""
                        className={a.img.includes("/flags/") ? "h-full w-full object-cover" : "h-5 w-5"}
                      />
                    </span>
                    <span className="min-w-0 leading-tight">
                      <span className="block text-sm font-semibold">{a.code}</span>
                      <span className="block text-xs" style={{ color: "var(--text-muted)" }}>
                        {a.label}
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            </div>

            <div className="p-6 pt-0 md:p-10 md:pl-0">
              <div className="surface rounded-2xl p-6">
                <h3 className="font-display text-3xl tracking-[-0.01em]">Verify a receipt</h3>
                <p className="mt-1.5 text-sm" style={{ color: "var(--text-muted)" }}>
                  No account required. Paste a receipt id (<code>rc_…</code>), payout id, or Solana signature to recompute the memo hash and inspect both legs.
                </p>
                <form onSubmit={onLookupReceipt} className="mt-4 flex flex-col gap-3 sm:flex-row">
                  <input
                    type="text"
                    value={receiptId}
                    onChange={(e) => setReceiptId(e.target.value)}
                    placeholder="rc_… or tx signature"
                    aria-label="Receipt ID"
                    className="field flex-1"
                  />
                  <button
                    type="submit"
                    className="pressable shrink-0 rounded-xl px-4 py-2.5 text-sm font-semibold"
                    style={{ background: "var(--accent)", color: "var(--accent-ink)" }}
                  >
                    Verify
                  </button>
                </form>
                {receiptErr && (
                  <p className="mt-2 text-xs font-medium" style={{ color: "var(--danger)" }}>
                    {receiptErr}
                  </p>
                )}
              </div>
            </div>
          </div>
        </section>

        {/* Built on open rails */}
        <section className="border-y py-16" style={{ borderColor: "var(--line)" }}>
          <div className="mx-auto max-w-6xl px-5">
            <h2 className="font-display text-3xl tracking-[-0.02em] md:text-4xl">Built on Solana rails.</h2>
            <ul className="mt-8 grid grid-cols-2 gap-x-6 gap-y-6 sm:grid-cols-4">
              {RAILS.map((r) => (
                <li key={r.name} className="flex items-center gap-3">
                  <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-white ring-1 ring-black/5">
                    <img src={r.img} alt="" className="h-7 w-7 object-contain" />
                  </span>
                  <span className="min-w-0 leading-tight">
                    <span className="block font-semibold">{r.name}</span>
                    <span className="block text-[13px]" style={{ color: "var(--text-muted)" }}>
                      {r.what}
                    </span>
                  </span>
                </li>
              ))}
            </ul>
          </div>
        </section>

        {/* Rules & autonomous guard */}
        <section className="mx-auto max-w-6xl px-5 py-20">
          <h2 className="font-display text-4xl tracking-[-0.02em] md:text-5xl">Inside limits you set.</h2>
          <p className="mt-3 max-w-xl text-[15px]" style={{ color: "var(--text-muted)" }}>
            Ask the AI agent in web chat or Telegram—or let the vault agent settle recurring paydays—knowing the rules are enforced before a single token moves.
          </p>
          <ul className="mt-8 grid gap-3 sm:grid-cols-3">
            {[
              [
                "Explicit caps only",
                "You choose your per-payout cap, weekly cap, and minimum naira rate. There are no hidden defaults.",
              ],
              [
                "Allowlisted payees",
                "The AI agent can never invent a destination wallet. Every payout targets a payee you explicitly saved.",
              ],
              [
                "On-chain SPL vault",
                "In autonomous mode the agent signs execute_spl; the Mandate program checks caps, freeze, and expiry on-chain.",
              ],
            ].map(([title, line]) => (
              <li key={title} className="rounded-2xl p-5" style={{ background: "var(--bg-sunken)" }}>
                <span className="block font-semibold">{title}</span>
                <span className="mt-1.5 block text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
                  {line}
                </span>
              </li>
            ))}
          </ul>
        </section>

        {/* FAQ */}
        <section id="faq" className="mx-auto grid max-w-6xl gap-10 px-5 py-20 md:grid-cols-[1fr_1.4fr]">
          <div>
            <h2 className="font-display text-4xl tracking-[-0.02em] md:text-5xl">Before you pay.</h2>
            <Link
              to="/guide/architecture"
              className="mt-4 inline-flex items-center gap-1 rounded text-sm underline underline-offset-4"
              style={{ color: "var(--accent)" }}
            >
              Read architecture guide <ArrowUpRight className="h-3.5 w-3.5" />
            </Link>
          </div>
          <div className="border-b" style={{ borderColor: "var(--line)" }}>
            {FAQ.map((item) => (
              <FaqItem key={item.q} q={item.q} a={item.a} />
            ))}
          </div>
        </section>

        {/* Proof & CTA */}
        <section className="mx-auto max-w-6xl px-5 pb-8">
          <div
            className="relative overflow-hidden rounded-[1.75rem] px-6 py-12 md:px-12 md:py-14"
            style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
          >
            <div className="grid gap-10 md:grid-cols-[1.2fr_1fr] md:items-end">
              <div>
                <h2 className="font-display text-4xl leading-[1.05] tracking-[-0.02em] text-balance md:text-6xl">
                  See the rate. Sign once. Keep the proof.
                </h2>
                {metrics && Number(metrics.payouts_settled ?? 0) > 0 && (
                  <p className="mt-4 text-[15px]">
                    <Counter to={Number(metrics.payouts_settled)} className="font-bold" /> settled devnet{" "}
                    {Number(metrics.payouts_settled) === 1 ? "payout" : "payouts"} across{" "}
                    <Counter to={Number(metrics.payees_total ?? 0)} className="font-bold" /> saved payees.
                  </p>
                )}
                <div className="mt-8 flex flex-wrap items-center gap-3">
                  <animated.div {...cta2.bind} style={cta2.style}>
                    <Link
                      to="/app"
                      style={{ background: "var(--brand-ink)", color: "var(--brand)" }}
                      className="group inline-flex items-center gap-2 rounded-xl px-5 py-3.5 text-[15px] font-semibold"
                    >
                      Open payer app
                      <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" />
                    </Link>
                  </animated.div>
                  <a
                    href={BOT_URL}
                    target="_blank"
                    rel="noreferrer"
                    className="rounded-xl px-4 py-3 text-sm font-semibold underline underline-offset-4"
                    style={{ color: "var(--brand-ink)" }}
                  >
                    Try in Telegram
                  </a>
                </div>
              </div>

              <ul className="grid gap-2 text-sm">
                {[
                  {
                    href: `https://explorer.solana.com/tx/${PROOF_PAYER_TX}?cluster=devnet`,
                    label: "Payer-signed fill",
                    value: "0.1 USDC → 139.99 cNGN",
                  },
                  {
                    href: `https://explorer.solana.com/tx/${PROOF_AGENT_TX}?cluster=devnet`,
                    label: "Autonomous vault fill",
                    value: "execute_spl · 140 cNGN",
                  },
                  {
                    href: `https://explorer.solana.com/address/${MANDATE_PROGRAM}?cluster=devnet`,
                    label: "Mandate program",
                    value: shortAddr(MANDATE_PROGRAM, 5),
                  },
                  {
                    href: `https://explorer.solana.com/address/${USDC_MINT}?cluster=devnet`,
                    label: "USDC (devnet)",
                    value: shortAddr(USDC_MINT, 5),
                  },
                  {
                    href: `https://explorer.solana.com/address/${CNGN_MINT}?cluster=devnet`,
                    label: "cNGN (Token-2022)",
                    value: shortAddr(CNGN_MINT, 5),
                  },
                ].map((p) => (
                  <li key={p.label}>
                    <a
                      href={p.href}
                      target="_blank"
                      rel="noreferrer"
                      className="group flex items-center justify-between gap-4 rounded-xl px-4 py-3 transition-colors"
                      style={{ background: "rgb(10 10 8 / 0.08)" }}
                    >
                      <span className="flex items-center gap-2 font-medium">
                        <BadgeCheck className="h-4 w-4" /> {p.label}
                      </span>
                      <span className="inline-flex items-center gap-1 tabular-nums">
                        {p.value}
                        <ArrowUpRight className="h-3.5 w-3.5 transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" />
                      </span>
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      </main>
    </Shell>
  );
}
