import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { animated } from "@react-spring/web";
import {
  Activity,
  ArrowRight,
  Bot,
  ExternalLink,
  Home,
  Loader2,
  LogOut,
  RefreshCw,
  Send,
  Settings,
  ShieldCheck,
  Users,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { Shell } from "../components/Shell";
import { AddressAvatar } from "../components/AddressAvatar";
import {
  getAppConfig,
  getBalances,
  getPublicRate,
  listPayees,
  listPayouts,
  listRules,
  onAuthExpired,
  readSession,
  type AppConfig,
  type Balances,
  type Payee,
  type Payout,
  type PublicRate,
  type Rule,
  type Session,
} from "../lib/api";
import {
  afterSpread,
  expiryMs,
  formatClock,
  formatCngn,
  formatDay,
  formatNaira,
  formatRateNaira,
  formatSpreadPct,
  formatUsdc,
  shortAddr,
} from "../lib/format";
import { notify } from "../lib/notify";
import { useLift } from "../lib/springs";
import {
  checkDevnetGenesis,
  detectWallet,
  signInWithSolana,
  signOutWallet,
  type NetworkState,
} from "../lib/wallet";
import { ErrorBanner, StatusPill, type AppTab } from "./app/types";
import { SendView } from "./app/SendView";
import { SignView } from "./app/SignView";
import { PayeesView } from "./app/PayeesView";
import { ActivityView } from "./app/ActivityView";
import { RulesView } from "./app/RulesView";
import { AgentView } from "./app/AgentView";
import { VaultView } from "./app/VaultView";

const TABS: { id: AppTab; label: string; icon: LucideIcon }[] = [
  { id: "home", label: "Home", icon: Home },
  { id: "send", label: "Send", icon: Send },
  { id: "payees", label: "Payees", icon: Users },
  { id: "activity", label: "Activity", icon: Activity },
  { id: "rules", label: "Rules", icon: ShieldCheck },
  { id: "agent", label: "Agent", icon: Bot },
  { id: "vault", label: "Vault", icon: ShieldCheck },
  { id: "settings", label: "Settings", icon: Settings },
];

function tabFromLocation(pathname: string, hash: string): AppTab {
  const raw = (hash.replace(/^#\/?/, "") || pathname.replace(/^\/app\/?/, "")).split("/")[0].toLowerCase();
  if (raw === "send" || raw === "payday") return "send";
  if (raw === "payees") return "payees";
  if (raw === "activity") return "activity";
  if (raw === "rules") return "rules";
  if (raw === "agent") return "agent";
  if (raw === "vault") return "vault";
  if (raw === "settings") return "settings";
  return "home";
}

export function AppPage() {
  const location = useLocation();
  const navigate = useNavigate();

  const [session, setSession] = useState<Session>(() => readSession());
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [network, setNetwork] = useState<NetworkState>("unknown");
  const [rate, setRate] = useState<PublicRate | null>(null);
  const [rateError, setRateError] = useState<string | null>(null);
  const [balances, setBalances] = useState<Balances | null>(null);
  const [payees, setPayees] = useState<Payee[]>([]);
  const [payouts, setPayouts] = useState<Payout[]>([]);
  const [rules, setRules] = useState<Rule[]>([]);
  const [loading, setLoading] = useState(false);
  const [signingIn, setSigningIn] = useState(false);
  const [authError, setAuthError] = useState<unknown>(null);
  const [rulePrompt, setRulePrompt] = useState<unknown>(null);
  const [sendDraft, setSendDraft] = useState<{ payeeId?: string; amountText?: string } | null>(null);
  const [openNewPayee, setOpenNewPayee] = useState(false);

  const tab = tabFromLocation(location.pathname, location.hash);
  const signId = (() => {
    const path = location.pathname.match(/^\/app\/sign\/([^/]+)/);
    if (path) return decodeURIComponent(path[1]);
    const hash = (location.hash || "").match(/^#?\/?sign\/([^/]+)/);
    return hash ? decodeURIComponent(hash[1]) : "";
  })();
  const connectBtn = useLift(2);

  function goTab(next: AppTab) {
    setOpenNewPayee(false);
    navigate(next === "home" ? "/app" : `/app/${next}`);
  }

  const refreshPublic = useCallback(async () => {
    const cfg = await getAppConfig().catch(() => null);
    if (cfg) setConfig(cfg);
    try {
      const r = await getPublicRate();
      setRate(r);
      setRateError(null);
    } catch (e) {
      setRate(null);
      setRateError((e as { code?: string })?.code || "RATE_UNAVAILABLE");
    }
    if (cfg?.rpc) {
      checkDevnetGenesis(cfg.rpc).then(setNetwork).catch(() => setNetwork("unavailable"));
    }
  }, []);

  const refreshAccount = useCallback(async () => {
    const active = readSession();
    if (!active.token || !active.payer) return;
    setLoading(true);
    try {
      const [b, ps, po, rl] = await Promise.all([
        getBalances(active.payer).catch(() => null),
        listPayees().catch(() => [] as Payee[]),
        listPayouts(50).catch(() => [] as Payout[]),
        listRules().catch(() => [] as Rule[]),
      ]);
      if (b) setBalances(b);
      setPayees(ps);
      setPayouts(po);
      setRules(rl);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshPublic();
  }, [refreshPublic]);

  useEffect(() => {
    onAuthExpired((err) => {
      setSession({ token: "", payer: "", walletName: "" });
      setAuthError(err);
    });
    return () => onAuthExpired(null);
  }, []);

  useEffect(() => {
    if (session.token && session.payer) {
      void refreshAccount();
    }
  }, [session.token, session.payer, refreshAccount]);

  async function onSignIn() {
    setAuthError(null);
    setSigningIn(true);
    try {
      const { session: next } = await signInWithSolana();
      setSession(next);
      notify.connected(next.payer);
      if (config?.rpc) {
        checkDevnetGenesis(config.rpc).then(setNetwork).catch(() => setNetwork("unavailable"));
      }
    } catch (err) {
      setAuthError(err);
      notify.error(err, "Could not sign in with wallet.");
    } finally {
      setSigningIn(false);
    }
  }

  async function onSignOut() {
    await signOutWallet();
    setSession({ token: "", payer: "", walletName: "" });
    setBalances(null);
    setPayees([]);
    setPayouts([]);
    setRules([]);
    notify.signedOut();
    navigate("/app");
  }

  const signedIn = Boolean(session.token && session.payer);
  const latestRule = rules[0] ?? null;

  // Compute rolling 7-day settled USDC spend for the weekly cap bar
  const weeklySpentUsdc = useMemo(() => {
    const cutoff = Date.now() - 7 * 24 * 60 * 60 * 1000;
    return payouts
      .filter((p) => p.status === "settled" && Date.parse(p.created_at) >= cutoff)
      .reduce((acc, p) => acc + Number(p.amount_in_usdc || 0), 0);
  }, [payouts]);

  const weeklyCapPct =
    latestRule && latestRule.weekly_cap_usdc > 0
      ? Math.min(100, Math.round((weeklySpentUsdc / latestRule.weekly_cap_usdc) * 100))
      : 0;

  const effectiveMicro = rate
    ? rate.rate_out_micro || Number(afterSpread(rate.rate_micro, rate.spread_bps))
    : 0;
  const isRateStale =
    !!rate && (rate.stale || (rate.expires_at ? expiryMs(rate.expires_at) < Date.now() : false));

  const networkLabel =
    network === "devnet"
      ? "devnet"
      : network === "other"
        ? "wrong network"
        : network === "unavailable"
          ? "network unchecked"
          : "checking…";

  const walletSlot = signedIn ? (
    <button
      type="button"
      onClick={() => goTab("settings")}
      className="surface pressable inline-flex items-center gap-2 rounded-full px-3 py-1.5 text-xs font-semibold"
    >
      <span
        className="h-2 w-2 rounded-full"
        style={{
          background:
            network === "devnet" ? "var(--accent)" : network === "other" ? "var(--danger)" : "var(--amber)",
        }}
      />
      <span className="font-mono">{shortAddr(session.payer, 4)}</span>
      <span className="hidden sm:inline" style={{ color: "var(--text-muted)" }}>
        · {networkLabel}
      </span>
    </button>
  ) : (
    <button
      type="button"
      disabled={signingIn}
      onClick={() => void onSignIn()}
      className="pressable inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-xs font-semibold"
      style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
    >
      <Wallet className="h-3.5 w-3.5" />
      {signingIn ? "Signing in…" : "Sign in"}
    </button>
  );

  if (signId) {
    return (
      <Shell rightSlot={walletSlot} compactFooter>
        <main className="mx-auto max-w-5xl px-4 pt-6 pb-24 sm:px-5 md:pt-8 md:pb-14">
          {signedIn ? (
            <SignView
              payoutId={signId}
              payer={session.payer}
              network={network}
              payees={payees}
              onSettled={refreshAccount}
            />
          ) : (
            <div className="mx-auto max-w-xl space-y-5 pt-4">
              <ErrorBanner error={authError} onDismiss={() => setAuthError(null)} />
              <div className="surface rounded-[1.75rem] p-6 sm:p-8">
                <h1 className="font-display text-4xl leading-tight tracking-tight sm:text-5xl">
                  Sign in to sign this payout.
                </h1>
                <p className="mt-3 text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
                  This link belongs to a payout built in Telegram. Sign in with the same wallet to
                  approve it.
                </p>
                <button
                  type="button"
                  disabled={signingIn}
                  onClick={() => void onSignIn()}
                  className="pressable mt-6 inline-flex items-center gap-2 rounded-xl px-5 py-3.5 text-[15px] font-semibold disabled:opacity-60"
                  style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                >
                  {signingIn ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wallet className="h-4 w-4" />}
                  {signingIn ? "Waiting for signature…" : `Connect ${detectWallet()?.name || "Solana wallet"}`}
                </button>
              </div>
            </div>
          )}
        </main>
      </Shell>
    );
  }

  return (
    <Shell rightSlot={walletSlot} compactFooter>
      <main className="mx-auto max-w-5xl px-4 pt-6 pb-24 sm:px-5 md:pt-8 md:pb-14">
        {!signedIn ? (
          /* Signed-out SIWS screen */
          <div className="mx-auto max-w-xl space-y-5 pt-4">
            <ErrorBanner error={authError} onDismiss={() => setAuthError(null)} />

            <div className="surface rounded-[1.75rem] p-6 sm:p-8">
              <span
                className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold"
                style={{ background: "var(--amber-soft)", color: "var(--amber)" }}
              >
                Solana devnet · test funds only
              </span>
              <h1 className="mt-4 font-display text-4xl leading-tight tracking-tight sm:text-5xl">
                Sign in with your Solana wallet.
              </h1>
              <p className="mt-3 text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
                NairaRail proves wallet ownership with a one-time signature (SIWS). It is not a transaction, costs no fee, and moves no funds.
              </p>

              <div className="mt-6 flex flex-wrap items-center gap-3">
                <animated.button
                  type="button"
                  disabled={signingIn}
                  onClick={() => void onSignIn()}
                  {...connectBtn.bind}
                  style={{ ...connectBtn.style, background: "var(--brand)", color: "var(--brand-ink)" }}
                  className="inline-flex items-center gap-2 rounded-xl px-5 py-3.5 text-[15px] font-semibold disabled:opacity-60"
                >
                  {signingIn ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wallet className="h-4 w-4" />}
                  {signingIn ? "Waiting for signature…" : `Connect ${detectWallet()?.name || "Solana wallet"}`}
                </animated.button>
                <Link
                  to="/"
                  className="rounded-xl px-3 py-3 text-sm font-medium underline underline-offset-4"
                  style={{ color: "var(--text-muted)" }}
                >
                  Back to overview
                </Link>
              </div>

              <div className="mt-6 flex flex-wrap items-center gap-4 border-t pt-5 text-xs" style={{ borderColor: "var(--line)", color: "var(--text-muted)" }}>
                <span className="inline-flex items-center gap-1.5">
                  <img src="/logos/phantom.svg" alt="" className="h-4 w-4 rounded" /> Phantom
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <img src="/logos/solflare.svg" alt="" className="h-4 w-4 rounded" /> Solflare
                </span>
                <span>Session stored in this tab only</span>
              </div>
            </div>

            {/* Public rate preview */}
            <div className="surface rounded-2xl p-5">
              <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
                Current public rate
              </p>
              {rate ? (
                <p className="mt-1.5 text-lg font-semibold tabular-nums">
                  1 USDC = {formatRateNaira(effectiveMicro)} cNGN{" "}
                  <span className="text-xs font-normal" style={{ color: "var(--text-muted)" }}>
                    ({rate.source} · {formatSpreadPct(rate.spread_bps)} spread)
                  </span>
                </p>
              ) : (
                <p className="mt-1 text-sm" style={{ color: "var(--text-muted)" }}>
                  {rateError ? `Rate unavailable (${rateError}).` : "Loading public rate…"}
                </p>
              )}
            </div>
          </div>
        ) : (
          /* Signed-in workspace */
          <div className="grid gap-6 md:grid-cols-[12.5rem_minmax(0,1fr)]">
            {/* Desktop sidebar nav */}
            <aside className="hidden md:block">
              <nav aria-label="Payer app" className="sticky top-24 space-y-1">
                {TABS.map((t) => {
                  const Icon = t.icon;
                  const active = t.id === tab;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => goTab(t.id)}
                      className="flex w-full items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm transition-colors"
                      style={{
                        background: active ? "var(--accent-soft)" : "transparent",
                        color: active ? "var(--accent)" : "var(--text-muted)",
                        fontWeight: active ? 600 : 500,
                      }}
                    >
                      <Icon className="h-4 w-4 shrink-0" />
                      {t.label}
                    </button>
                  );
                })}
              </nav>
            </aside>

            {/* Main content area */}
            <div className="min-w-0">
              {tab === "home" && (
                <div className="space-y-5">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <h1 className="font-display text-3xl sm:text-4xl">Overview</h1>
                      <p className="text-sm" style={{ color: "var(--text-muted)" }}>
                        {session.walletName || "Solana wallet"} · <span className="font-mono">{shortAddr(session.payer, 5)}</span>
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => {
                          void refreshPublic();
                          void refreshAccount();
                        }}
                        aria-label="Refresh"
                        className="surface pressable rounded-xl p-2.5"
                      >
                        <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
                      </button>
                      <button
                        type="button"
                        onClick={() => goTab("send")}
                        className="pressable inline-flex items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold"
                        style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                      >
                        Send naira <ArrowRight className="h-4 w-4" />
                      </button>
                    </div>
                  </div>

                  {/* Balances & Live Rate */}
                  <div className="grid gap-3 sm:grid-cols-3">
                    <div className="surface rounded-2xl p-5">
                      <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
                        USDC balance
                      </p>
                      <p className="mt-2 font-display text-3xl leading-none tabular-nums">
                        {balances ? formatUsdc(balances.usdc) : "—"}
                      </p>
                      <p className="mt-1.5 text-xs" style={{ color: "var(--text-muted)" }}>
                        Circle devnet USDC
                      </p>
                    </div>

                    <div className="surface rounded-2xl p-5">
                      <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
                        cNGN balance
                      </p>
                      <p className="mt-2 font-display text-3xl leading-none tabular-nums">
                        {balances ? formatCngn(balances.cngn) : "—"}
                      </p>
                      <p className="mt-1.5 text-xs" style={{ color: "var(--text-muted)" }}>
                        Token-2022 naira
                      </p>
                    </div>

                    <div className="surface rounded-2xl p-5">
                      <div className="flex items-center justify-between gap-2">
                        <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
                          Live rate
                        </p>
                        {rate && (
                          <span
                            className="rounded-full px-2 py-0.5 text-[11px] font-semibold"
                            style={{
                              background: isRateStale ? "var(--amber-soft)" : "var(--accent-soft)",
                              color: isRateStale ? "var(--amber)" : "var(--accent)",
                            }}
                          >
                            {isRateStale ? "stale" : "fresh"}
                          </span>
                        )}
                      </div>
                      {rate ? (
                        <>
                          <p className="mt-2 font-display text-3xl leading-none tabular-nums">
                            {formatRateNaira(effectiveMicro)}
                          </p>
                          <p className="mt-1.5 text-xs tabular-nums" style={{ color: "var(--text-muted)" }}>
                            {rate.source} · {formatClock(rate.at_iso ?? rate.at)}
                          </p>
                        </>
                      ) : (
                        <p className="mt-2 text-sm font-semibold" style={{ color: "var(--danger)" }}>
                          Rate unavailable
                        </p>
                      )}
                    </div>
                  </div>

                  {/* Weekly Cap Progress Bar (Earmark DriveRow style) */}
                  <div className="surface rounded-2xl p-5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <p className="font-semibold">Weekly spend limit</p>
                        <p className="text-xs" style={{ color: "var(--text-muted)" }}>
                          {latestRule
                            ? `Rule v${latestRule.version} · per-payout cap ${formatUsdc(latestRule.per_payout_cap_usdc)}`
                            : "No personal payout rule set yet."}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => goTab("rules")}
                        className="text-xs font-semibold underline underline-offset-4"
                        style={{ color: "var(--accent)" }}
                      >
                        {latestRule ? "Manage rules" : "Set rules"}
                      </button>
                    </div>
                    {latestRule && (
                      <div className="mt-4">
                        <div className="h-2 w-full overflow-hidden rounded-full" style={{ background: "var(--line)" }}>
                          <div
                            className="h-full rounded-full transition-all duration-300"
                            style={{
                              width: `${weeklyCapPct}%`,
                              background: latestRule.active ? "var(--accent)" : "var(--pending)",
                            }}
                          />
                        </div>
                        <div className="mt-2 flex justify-between text-xs tabular-nums">
                          <span className="font-semibold">{formatUsdc(weeklySpentUsdc)} spent this week</span>
                          <span style={{ color: "var(--text-muted)" }}>of {formatUsdc(latestRule.weekly_cap_usdc)}</span>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Quick Payees & Recent Activity */}
                  <div className="grid gap-4 lg:grid-cols-2">
                    <div className="surface rounded-2xl p-5">
                      <div className="flex items-center justify-between">
                        <h2 className="font-semibold">Quick payees</h2>
                        <button
                          type="button"
                          onClick={() => goTab("payees")}
                          className="text-xs font-semibold underline underline-offset-4"
                          style={{ color: "var(--accent)" }}
                        >
                          View all ({payees.length})
                        </button>
                      </div>
                      {payees.length === 0 ? (
                        <p className="mt-3 text-sm" style={{ color: "var(--text-muted)" }}>
                          No payees yet. Add someone to send cNGN.
                        </p>
                      ) : (
                        <ul className="mt-3 divide-y" style={{ borderColor: "var(--line)" }}>
                          {payees.slice(0, 4).map((p) => (
                            <li key={p.id} className="flex items-center justify-between gap-3 py-2.5">
                              <div className="flex min-w-0 items-center gap-2.5">
                                <AddressAvatar address={p.wallet} size={32} />
                                <div className="min-w-0">
                                  <p className="truncate text-sm font-medium">{p.name}</p>
                                  <p className="truncate font-mono text-xs" style={{ color: "var(--text-muted)" }}>
                                    {shortAddr(p.wallet, 4)}
                                  </p>
                                </div>
                              </div>
                              <button
                                type="button"
                                onClick={() => {
                                  setSendDraft({ payeeId: p.id });
                                  goTab("send");
                                }}
                                className="surface pressable rounded-lg px-3 py-1 text-xs font-semibold"
                              >
                                Pay
                              </button>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>

                    <div className="surface rounded-2xl p-5">
                      <div className="flex items-center justify-between">
                        <h2 className="font-semibold">Recent payouts</h2>
                        <button
                          type="button"
                          onClick={() => goTab("activity")}
                          className="text-xs font-semibold underline underline-offset-4"
                          style={{ color: "var(--accent)" }}
                        >
                          All activity
                        </button>
                      </div>
                      {payouts.length === 0 ? (
                        <p className="mt-3 text-sm" style={{ color: "var(--text-muted)" }}>
                          No payouts yet. Your settled receipts will appear here.
                        </p>
                      ) : (
                        <ul className="mt-3 divide-y" style={{ borderColor: "var(--line)" }}>
                          {payouts.slice(0, 4).map((p) => (
                            <li key={p.id} className="flex items-center justify-between gap-3 py-2.5">
                              <div className="min-w-0">
                                <p className="text-sm font-semibold tabular-nums">{formatNaira(p.amount_out_cngn)}</p>
                                <p className="text-xs tabular-nums" style={{ color: "var(--text-muted)" }}>
                                  {formatUsdc(p.amount_in_usdc)} · {formatDay(p.created_at)}
                                </p>
                              </div>
                              <div className="flex items-center gap-2">
                                <StatusPill status={p.status} />
                                {p.receipt_id && (
                                  <Link
                                    to={`/r/${encodeURIComponent(p.receipt_id)}`}
                                    className="text-xs font-semibold underline"
                                    style={{ color: "var(--accent)" }}
                                  >
                                    Receipt
                                  </Link>
                                )}
                              </div>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>
                </div>
              )}

              {tab === "send" && (
                <SendView
                  payer={session.payer}
                  network={network}
                  config={config}
                  balances={balances}
                  payees={payees}
                  initialDraft={sendDraft}
                  onClearDraft={() => setSendDraft(null)}
                  onSettled={refreshAccount}
                  onRouteToRules={(err) => {
                    setRulePrompt(err);
                    goTab("rules");
                  }}
                  onGoAddPayee={() => {
                    setOpenNewPayee(true);
                    navigate("/app/payees");
                  }}
                />
              )}

              {tab === "payees" && (
                <PayeesView
                  payees={payees}
                  initialOpenNew={openNewPayee}
                  onRefresh={refreshAccount}
                  onPayPayee={(id) => {
                    setSendDraft({ payeeId: id });
                    goTab("send");
                  }}
                />
              )}

              {tab === "activity" && <ActivityView payouts={payouts} payees={payees} />}

              {tab === "rules" && (
                <RulesView
                  rules={rules}
                  payees={payees}
                  config={config}
                  promptError={rulePrompt}
                  onClearPrompt={() => setRulePrompt(null)}
                  onRefresh={refreshAccount}
                />
              )}

              {tab === "vault" && <VaultView payees={payees} onRefresh={refreshAccount} />}

              {tab === "agent" && (
                <AgentView
                  payees={payees}
                  onHandOffQuote={(id, amt) => {
                    setSendDraft({ payeeId: id, amountText: amt });
                    goTab("send");
                  }}
                  onRefresh={refreshAccount}
                />
              )}

              {tab === "settings" && (
                <div className="space-y-5">
                  <h1 className="font-display text-3xl sm:text-4xl">Settings</h1>
                  <div className="surface rounded-[1.5rem] p-6 space-y-4">
                    <div className="flex items-center gap-3.5">
                      <AddressAvatar address={session.payer} size={48} />
                      <div className="min-w-0">
                        <p className="font-semibold">{session.walletName || "Solana Wallet"}</p>
                        <p className="truncate font-mono text-xs" style={{ color: "var(--text-muted)" }}>
                          {session.payer}
                        </p>
                      </div>
                    </div>

                    <dl className="divide-y text-sm" style={{ borderColor: "var(--line)" }}>
                      {[
                        ["Cluster", config?.cluster || "devnet (test funds)"],
                        ["RPC status", networkLabel],
                        ["USDC mint", config?.usdc_mint ? shortAddr(config.usdc_mint, 6) : "—"],
                        ["cNGN mint", config?.cngn_mint ? shortAddr(config.cngn_mint, 6) : "—"],
                        ["Desk co-signer", config?.desk ? shortAddr(config.desk, 6) : "—"],
                        ["Version", config?.version || "—"],
                      ].map(([k, v]) => (
                        <div key={k} className="flex items-center justify-between gap-4 py-2.5">
                          <dt style={{ color: "var(--text-muted)" }}>{k}</dt>
                          <dd className="font-mono text-xs">{v}</dd>
                        </div>
                      ))}
                    </dl>

                    <div className="flex flex-wrap gap-3 pt-2">
                      <button
                        type="button"
                        onClick={() => void onSignOut()}
                        className="pressable inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold"
                        style={{ background: "var(--danger-soft)", color: "var(--danger)" }}
                      >
                        <LogOut className="h-4 w-4" /> Sign out
                      </button>
                      <a
                        href="https://t.me/NairaRail_bot"
                        target="_blank"
                        rel="noreferrer"
                        className="surface pressable inline-flex items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold"
                      >
                        Open Telegram bot <ExternalLink className="h-4 w-4" />
                      </a>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </main>

      {/* Mobile bottom tabbar when signed in */}
      {signedIn && (
        <nav
          aria-label="Mobile navigation"
          className="fixed inset-x-0 bottom-0 z-30 flex items-center justify-around border-t px-1 py-1.5 backdrop-blur-md md:hidden"
          style={{
            background: "color-mix(in srgb, var(--bg) 92%, transparent)",
            borderColor: "var(--line)",
          }}
        >
          {TABS.filter((t) => t.id !== "settings").map((t) => {
            const Icon = t.icon;
            const active = t.id === tab;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => goTab(t.id)}
                className="flex min-w-[3.2rem] flex-col items-center gap-0.5 rounded-lg px-2 py-1 text-[11px] font-medium"
                style={{ color: active ? "var(--accent)" : "var(--text-muted)" }}
              >
                <Icon className="h-4 w-4" />
                {t.label}
              </button>
            );
          })}
        </nav>
      )}
    </Shell>
  );
}
