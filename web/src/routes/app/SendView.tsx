import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  ExternalLink,
  Layers,
  Loader2,
  RefreshCw,
  Send,
  ShieldCheck,
  UserPlus,
} from "lucide-react";
import { AddressAvatar } from "../../components/AddressAvatar";
import {
  createBatchPayout,
  createPayout,
  createQuote,
  submitPayout,
  type AppConfig,
  type Balances,
  type Payee,
  type PayoutResponse,
  type Quote,
} from "../../lib/api";
import {
  afterSpread,
  explorerTxUrl,
  formatNaira,
  formatRateNaira,
  formatSpreadPct,
  formatUsdc,
  formatUsdcPlain,
  parseUsdc,
  secondsLeft,
  shortAddr,
} from "../../lib/format";
import { notify } from "../../lib/notify";
import { signPartialTransaction, type NetworkState } from "../../lib/wallet";
import { ErrorBanner, StatusPill } from "./types";

type Props = {
  payer: string;
  network: NetworkState;
  config: AppConfig | null;
  balances: Balances | null;
  payees: Payee[];
  initialDraft?: { payeeId?: string; amountText?: string } | null;
  onClearDraft?: () => void;
  onSettled: () => Promise<void>;
  onRouteToRules: (err: unknown) => void;
  onGoAddPayee: () => void;
};

type BatchRow = {
  payee: Payee;
  amountText: string;
  selected: boolean;
};

type BatchRunItem = {
  payeeName: string;
  quote: Quote;
  payoutId: string;
  status: "queued" | "signing" | "settled" | "held" | "failed" | "unknown";
  txid?: string | null;
  receiptId?: string | null;
  error?: string;
};

export function SendView({
  payer,
  network,
  config,
  balances,
  payees,
  initialDraft,
  onClearDraft,
  onSettled,
  onRouteToRules,
  onGoAddPayee,
}: Props) {
  const [mode, setMode] = useState<"single" | "batch">("single");

  // Single payout state
  const [payeeId, setPayeeId] = useState(initialDraft?.payeeId || payees[0]?.id || "");
  const [amountText, setAmountText] = useState(initialDraft?.amountText || "");
  const [quote, setQuote] = useState<Quote | null>(null);
  const [remaining, setRemaining] = useState(0);
  const [busy, setBusy] = useState(false);
  const [signingStage, setSigningStage] = useState<"" | "building" | "signing" | "submitting">("");
  const [result, setResult] = useState<PayoutResponse | null>(null);
  const [error, setError] = useState<unknown>(null);

  // Batch payday state
  const [batchRows, setBatchRows] = useState<BatchRow[]>([]);
  const [batchRun, setBatchRun] = useState<BatchRunItem[] | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);
  const [batchError, setBatchError] = useState<unknown>(null);

  useEffect(() => {
    if (initialDraft?.payeeId) setPayeeId(initialDraft.payeeId);
    if (initialDraft?.amountText) setAmountText(initialDraft.amountText);
    if (initialDraft) {
      setMode("single");
      setQuote(null);
      setResult(null);
      setError(null);
      onClearDraft?.();
    }
  }, [initialDraft, onClearDraft]);

  useEffect(() => {
    if (!payeeId && payees.length > 0) setPayeeId(payees[0].id);
  }, [payeeId, payees]);

  useEffect(() => {
    setBatchRows((prev) =>
      payees.map((p) => {
        const existing = prev.find((r) => r.payee.id === p.id);
        return existing ?? { payee: p, amountText: "", selected: false };
      }),
    );
  }, [payees]);

  // Quote countdown timer
  useEffect(() => {
    if (!quote) {
      setRemaining(0);
      return;
    }
    const tick = () => setRemaining(secondsLeft(quote.expires_at));
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [quote]);

  const selectedPayee = useMemo(
    () => payees.find((p) => p.id === (quote?.payee_id || payeeId)) || null,
    [payees, payeeId, quote],
  );

  async function requestQuote(e?: FormEvent) {
    e?.preventDefault();
    setError(null);
    setResult(null);
    if (!payeeId) {
      setError({ code: "VALIDATION", message: "Choose a saved payee first." });
      return;
    }
    let amountUnits: number;
    try {
      amountUnits = parseUsdc(amountText);
    } catch (err) {
      setError(err);
      return;
    }

    setBusy(true);
    try {
      const q = await createQuote(payeeId, amountUnits);
      setQuote(q);
    } catch (err) {
      const eObj = err as { code?: string };
      if (eObj?.code === "RULES_REQUIRED") {
        onRouteToRules(err);
        return;
      }
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function signAndSubmit() {
    if (!quote) return;
    if (remaining <= 0) {
      setError({ code: "QUOTE_EXPIRED", message: "This quote expired. Refresh to get a new firm rate." });
      return;
    }
    setError(null);
    setBusy(true);
    setSigningStage("building");
    const toastTx = notify.tx(`Sending ${formatUsdc(quote.amount_in_usdc)} → cNGN`);

    try {
      const built = await createPayout(quote.id);
      if (built.payout.status === "held" || !built.unsigned_tx) {
        toastTx.done("Payout held for approval", "Threshold exceeded. No money moved yet.");
        setResult(built);
        setQuote(null);
        await onSettled();
        return;
      }

      setSigningStage("signing");
      const signedTx = await signPartialTransaction(built.unsigned_tx, payer, network);

      setSigningStage("submitting");
      toastTx.submitting();
      const submitted = await submitPayout(built.payout.id, signedTx);
      setResult(submitted);
      setQuote(null);

      if (submitted.payout.status === "settled") {
        toastTx.done(
          `${formatNaira(submitted.payout.amount_out_cngn)} sent`,
          selectedPayee ? `Delivered to ${selectedPayee.name}` : "Settled on Solana devnet",
          submitted.payout.txid || undefined,
        );
      } else {
        toastTx.dismiss();
      }
      await onSettled();
    } catch (err) {
      const eObj = err as { code?: string; detail?: { txid?: string } };
      if (eObj?.code === "RULES_REQUIRED") {
        toastTx.dismiss();
        onRouteToRules(err);
        return;
      }
      toastTx.failed(err, undefined, eObj?.detail?.txid);
      setError(err);
    } finally {
      setBusy(false);
      setSigningStage("");
    }
  }

  async function runPaydayBatch() {
    setBatchError(null);
    const chosen = batchRows.filter((r) => r.selected && r.amountText.trim());
    if (chosen.length === 0) {
      setBatchError({ code: "VALIDATION", message: "Select at least one payee and enter an amount." });
      return;
    }

    let parsed: { payee: Payee; amount: number }[];
    try {
      parsed = chosen.map((r) => ({ payee: r.payee, amount: parseUsdc(r.amountText) }));
    } catch (err) {
      setBatchError(err);
      return;
    }

    setBatchBusy(true);
    try {
      const quotes: Quote[] = [];
      for (const item of parsed) {
        quotes.push(await createQuote(item.payee.id, item.amount));
      }

      const batch = await createBatchPayout(quotes.map((q) => q.id));
      const items: BatchRunItem[] = batch.payouts.map((p, idx) => ({
        payeeName: parsed[idx]?.payee.name || shortAddr(p.payee_id),
        quote: quotes[idx],
        payoutId: p.id,
        status: p.status === "held" ? "held" : "queued",
        txid: p.txid,
        receiptId: p.receipt_id,
      }));
      setBatchRun([...items]);

      for (let i = 0; i < batch.payouts.length; i += 1) {
        const unsignedTx = batch.unsigned_txs[i];
        if (!unsignedTx || items[i].status === "held") continue;

        items[i] = { ...items[i], status: "signing" };
        setBatchRun([...items]);

        try {
          const signedTx = await signPartialTransaction(unsignedTx, payer, network);
          const submitted = await submitPayout(items[i].payoutId, signedTx);
          items[i] = {
            ...items[i],
            status: submitted.payout.status === "settled" ? "settled" : (submitted.payout.status as BatchRunItem["status"]),
            txid: submitted.payout.txid,
            receiptId: submitted.receipt?.id || submitted.payout.receipt_id,
          };
        } catch (err) {
          const eObj = err as { code?: string; message?: string };
          items[i] = {
            ...items[i],
            status: eObj?.code === "UNKNOWN_OUTCOME" ? "unknown" : "failed",
            error: `${eObj?.code || "ERROR"}: ${eObj?.message || "Failed"}`,
          };
        }
        setBatchRun([...items]);
      }

      await onSettled();
      notify.success("Payday batch finished", "Review each leg below.");
    } catch (err) {
      const eObj = err as { code?: string };
      if (eObj?.code === "RULES_REQUIRED") {
        onRouteToRules(err);
        return;
      }
      setBatchError(err);
    } finally {
      setBatchBusy(false);
    }
  }

  function startNew() {
    setQuote(null);
    setResult(null);
    setError(null);
    setBatchRun(null);
    setBatchError(null);
  }

  if (payees.length === 0) {
    return (
      <div className="surface rounded-2xl p-6 sm:p-8">
        <h2 className="font-display text-3xl">Add your first payee</h2>
        <p className="mt-2 max-w-md text-sm" style={{ color: "var(--text-muted)" }}>
          Before quoting a payout, save a recipient's name and Solana wallet address.
        </p>
        <button
          type="button"
          onClick={onGoAddPayee}
          className="pressable mt-5 inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold"
          style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
        >
          <UserPlus className="h-4 w-4" /> Add a person
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Mode switch: Single payout vs Payday batch */}
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="font-display text-3xl sm:text-4xl">Send naira</h1>
          <p className="text-sm" style={{ color: "var(--text-muted)" }}>
            Atomic USDC → cNGN fill on Solana devnet.
          </p>
        </div>
        <div
          className="inline-flex rounded-xl p-1 text-xs font-semibold"
          style={{ background: "var(--bg-sunken)", border: "1px solid var(--line)" }}
        >
          <button
            type="button"
            onClick={() => {
              setMode("single");
              startNew();
            }}
            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition-colors"
            style={mode === "single" ? { background: "var(--bg-raised)", color: "var(--text)" } : { color: "var(--text-muted)" }}
          >
            <Send className="h-3.5 w-3.5" /> Single
          </button>
          <button
            type="button"
            onClick={() => {
              setMode("batch");
              startNew();
            }}
            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition-colors"
            style={mode === "batch" ? { background: "var(--bg-raised)", color: "var(--text)" } : { color: "var(--text-muted)" }}
          >
            <Layers className="h-3.5 w-3.5" /> Payday
          </button>
        </div>
      </div>

      {mode === "single" ? (
        <>
          <ErrorBanner error={error} onDismiss={() => setError(null)} />

          {/* Result card */}
          {result ? (
            <motion.div
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              className="surface rounded-[1.5rem] p-6 sm:p-8"
            >
              <div className="flex items-start justify-between gap-4">
                <div>
                  <StatusPill status={result.payout.status} />
                  <h2 className="mt-3 font-display text-4xl leading-none tabular-nums">
                    {formatNaira(result.payout.amount_out_cngn)}
                  </h2>
                  <p className="mt-1.5 text-sm" style={{ color: "var(--text-muted)" }}>
                    {result.payout.status === "settled"
                      ? `Sent ${formatUsdc(result.payout.amount_in_usdc)} → cNGN${selectedPayee ? ` to ${selectedPayee.name}` : ""}.`
                      : result.payout.status === "held"
                        ? "Held because this amount exceeds your approval threshold. No money moved."
                        : `Status: ${result.payout.status}.`}
                  </p>
                </div>
                <CheckCircle2 className="h-8 w-8 shrink-0" style={{ color: "var(--accent)" }} />
              </div>

              <div className="mt-6 flex flex-wrap gap-3">
                {(result.receipt?.id || result.payout.receipt_id) && (
                  <Link
                    to={`/r/${encodeURIComponent(result.receipt?.id || result.payout.receipt_id || "")}`}
                    className="pressable inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold"
                    style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                  >
                    Open verifiable receipt <ArrowRight className="h-4 w-4" />
                  </Link>
                )}
                {result.payout.txid && (
                  <a
                    href={explorerTxUrl(result.payout.txid)}
                    target="_blank"
                    rel="noreferrer"
                    className="surface pressable inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold"
                  >
                    Solana Explorer <ExternalLink className="h-4 w-4" />
                  </a>
                )}
                <button
                  type="button"
                  onClick={startNew}
                  className="surface pressable rounded-xl px-4 py-2.5 text-sm font-semibold"
                >
                  Send another
                </button>
              </div>
            </motion.div>
          ) : quote ? (
            /* Firm quote review card */
            <motion.div
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              className="surface rounded-[1.5rem] p-6 sm:p-8"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  {selectedPayee && <AddressAvatar address={selectedPayee.wallet} size={42} />}
                  <div>
                    <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
                      Firm quote
                    </p>
                    <p className="font-semibold">{selectedPayee?.name || shortAddr(quote.payee_id)}</p>
                  </div>
                </div>
                <span
                  className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold tabular-nums"
                  style={{
                    background: remaining > 0 ? "var(--accent-soft)" : "var(--danger-soft)",
                    color: remaining > 0 ? "var(--accent)" : "var(--danger)",
                  }}
                >
                  <Clock className="h-3.5 w-3.5" />
                  {remaining > 0 ? `Expires in ${remaining}s` : "Expired"}
                </span>
              </div>

              <div className="mt-6 rounded-2xl p-5" style={{ background: "var(--bg-sunken)" }}>
                <p className="text-xs uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
                  They receive
                </p>
                <p className="mt-1 font-display text-4xl leading-none tabular-nums">
                  {formatNaira(quote.amount_out_cngn)}{" "}
                  <span className="font-sans text-base font-medium" style={{ color: "var(--text-muted)" }}>
                    cNGN
                  </span>
                </p>
              </div>

              <dl className="mt-5 divide-y text-sm" style={{ borderColor: "var(--line)" }}>
                {[
                  ["You send", formatUsdc(quote.amount_in_usdc)],
                  [
                    "Effective rate",
                    `1 USDC = ${formatRateNaira(quote.rate_out_micro ?? afterSpread(quote.rate_micro, quote.spread_bps))}`,
                  ],
                  ["Reference rate", `1 USDC = ${formatRateNaira(quote.rate_micro)}`],
                  ["Desk spread", formatSpreadPct(quote.spread_bps)],
                  ["Minimum received", `${formatNaira(quote.min_out_cngn)} cNGN`],
                  ["Desk co-signer", shortAddr(quote.desk, 6)],
                ].map(([k, v]) => (
                  <div key={k} className="flex items-center justify-between gap-4 py-2.5">
                    <dt style={{ color: "var(--text-muted)" }}>{k}</dt>
                    <dd className="font-medium tabular-nums">{v}</dd>
                  </div>
                ))}
              </dl>

              {remaining <= 0 && (
                <p className="mt-4 rounded-xl p-3 text-xs font-medium" style={{ background: "var(--amber-soft)", color: "var(--amber)" }}>
                  Rate expired. No money moved. Refresh the quote to get a new firm rate.
                </p>
              )}

              {network === "other" && (
                <p className="mt-4 flex items-center gap-2 rounded-xl p-3 text-xs font-medium" style={{ background: "var(--danger-soft)", color: "var(--danger)" }}>
                  <AlertTriangle className="h-4 w-4 shrink-0" />
                  Wrong network detected. Switch your wallet to Solana devnet before signing.
                </p>
              )}

              <div className="mt-6 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  disabled={busy || remaining <= 0 || network === "other"}
                  onClick={() => void signAndSubmit()}
                  className="pressable inline-flex items-center gap-2 rounded-xl px-5 py-3 text-sm font-semibold disabled:opacity-50"
                  style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                >
                  {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}
                  {signingStage === "building"
                    ? "Building transaction…"
                    : signingStage === "signing"
                      ? "Sign in wallet…"
                      : signingStage === "submitting"
                        ? "Co-signing & submitting…"
                        : `Sign & send ${formatUsdc(quote.amount_in_usdc)}`}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void requestQuote()}
                  className="surface pressable inline-flex items-center gap-1.5 rounded-xl px-4 py-3 text-sm font-semibold"
                >
                  <RefreshCw className="h-4 w-4" /> Refresh quote
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setQuote(null)}
                  className="rounded-xl px-3 py-3 text-sm font-medium underline underline-offset-4"
                  style={{ color: "var(--text-muted)" }}
                >
                  Edit
                </button>
              </div>
            </motion.div>
          ) : (
            /* Amount + Payee form */
            <form onSubmit={(e) => void requestQuote(e)} className="surface rounded-[1.5rem] p-6 sm:p-8">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <label htmlFor="send-payee" className="text-sm font-semibold">
                    Payee
                  </label>
                  <button
                    type="button"
                    onClick={onGoAddPayee}
                    className="text-xs font-semibold underline underline-offset-4"
                    style={{ color: "var(--accent)" }}
                  >
                    + New person
                  </button>
                </div>
                <div className="mt-2.5 grid gap-2 sm:grid-cols-2">
                  {payees.map((p) => {
                    const active = p.id === payeeId;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        onClick={() => setPayeeId(p.id)}
                        className="pressable flex items-center gap-3 rounded-xl border p-3 text-left transition-colors"
                        style={{
                          borderColor: active ? "var(--accent)" : "var(--line)",
                          background: active ? "var(--accent-soft)" : "var(--bg-raised)",
                        }}
                      >
                        <AddressAvatar address={p.wallet} size={36} />
                        <div className="min-w-0">
                          <p className="truncate text-sm font-semibold">{p.name}</p>
                          <p className="truncate font-mono text-xs" style={{ color: "var(--text-muted)" }}>
                            {shortAddr(p.wallet, 5)}
                          </p>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="mt-6">
                <div className="flex items-center justify-between gap-2">
                  <label htmlFor="send-amount" className="text-sm font-semibold">
                    Amount (USDC)
                  </label>
                  {balances && (
                    <button
                      type="button"
                      onClick={() => setAmountText(formatUsdcPlain(balances.usdc))}
                      className="text-xs font-medium tabular-nums underline underline-offset-4"
                      style={{ color: "var(--text-muted)" }}
                    >
                      Balance: {formatUsdc(balances.usdc)}
                    </button>
                  )}
                </div>
                <div className="mt-2 flex items-center gap-2">
                  <input
                    id="send-amount"
                    type="text"
                    inputMode="decimal"
                    value={amountText}
                    onChange={(e) => setAmountText(e.target.value)}
                    placeholder="e.g. 0.50"
                    className="field flex-1 text-lg font-semibold tabular-nums"
                    required
                  />
                  <span className="rounded-xl px-3.5 py-2.5 text-sm font-semibold" style={{ background: "var(--bg-sunken)" }}>
                    USDC
                  </span>
                </div>
                {config && config.max_payout_usdc > 0 && (
                  <p className="mt-2 text-xs" style={{ color: "var(--text-muted)" }}>
                    Platform maximum: {formatUsdc(config.max_payout_usdc)} per payout. Your personal rule limits apply.
                  </p>
                )}
              </div>

              <div className="mt-6">
                <button
                  type="submit"
                  disabled={busy}
                  className="pressable inline-flex w-full items-center justify-center gap-2 rounded-xl px-5 py-3.5 text-[15px] font-semibold disabled:opacity-60 sm:w-auto"
                  style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                >
                  {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowRight className="h-4 w-4" />}
                  {busy ? "Getting firm quote…" : "Get firm quote"}
                </button>
              </div>
            </form>
          )}
        </>
      ) : (
        /* Payday batch view */
        <div className="space-y-4">
          <ErrorBanner error={batchError} onDismiss={() => setBatchError(null)} />

          {batchRun ? (
            <div className="surface rounded-[1.5rem] p-6">
              <div className="flex items-center justify-between gap-3">
                <h2 className="font-display text-3xl">Payday summary</h2>
                <button
                  type="button"
                  disabled={batchBusy}
                  onClick={startNew}
                  className="surface pressable rounded-xl px-3.5 py-2 text-xs font-semibold"
                >
                  New payday
                </button>
              </div>
              <p className="mt-1 text-xs" style={{ color: "var(--text-muted)" }}>
                Each payee gets their own atomic fill and receipt. Unknown outcomes are never retried automatically.
              </p>
              <ul className="mt-5 divide-y" style={{ borderColor: "var(--line)" }}>
                {batchRun.map((item) => (
                  <li key={item.payoutId} className="flex flex-wrap items-center justify-between gap-3 py-3.5">
                    <div>
                      <p className="font-semibold">{item.payeeName}</p>
                      <p className="text-xs tabular-nums" style={{ color: "var(--text-muted)" }}>
                        {formatUsdc(item.quote.amount_in_usdc)} → {formatNaira(item.quote.amount_out_cngn)} cNGN
                      </p>
                      {item.error && (
                        <p className="mt-0.5 text-xs" style={{ color: "var(--danger)" }}>
                          {item.error}
                        </p>
                      )}
                    </div>
                    <div className="flex items-center gap-2.5">
                      <StatusPill status={item.status} />
                      {item.receiptId && (
                        <Link
                          to={`/r/${encodeURIComponent(item.receiptId)}`}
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
            </div>
          ) : (
            <div className="surface rounded-[1.5rem] p-6">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <h2 className="font-display text-3xl">Payday batch</h2>
                  <p className="text-sm" style={{ color: "var(--text-muted)" }}>
                    Pick people and enter USDC amounts. NairaRail quotes all legs and walks you through each signature.
                  </p>
                </div>
              </div>
              <ul className="mt-5 space-y-2.5">
                {batchRows.map((row, idx) => (
                  <li
                    key={row.payee.id}
                    className="flex flex-wrap items-center gap-3 rounded-xl border p-3"
                    style={{
                      borderColor: row.selected ? "var(--accent)" : "var(--line)",
                      background: row.selected ? "var(--accent-soft)" : "var(--bg-raised)",
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={row.selected}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        setBatchRows((prev) =>
                          prev.map((r, i) => (i === idx ? { ...r, selected: checked } : r)),
                        );
                      }}
                      className="h-4 w-4 accent-[var(--accent)]"
                      aria-label={`Include ${row.payee.name}`}
                    />
                    <AddressAvatar address={row.payee.wallet} size={34} />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-semibold">{row.payee.name}</p>
                      <p className="truncate font-mono text-xs" style={{ color: "var(--text-muted)" }}>
                        {shortAddr(row.payee.wallet, 5)}
                      </p>
                    </div>
                    <input
                      type="text"
                      inputMode="decimal"
                      value={row.amountText}
                      onChange={(e) => {
                        const val = e.target.value;
                        setBatchRows((prev) =>
                          prev.map((r, i) =>
                            i === idx ? { ...r, amountText: val, selected: val.trim() ? true : r.selected } : r,
                          ),
                        );
                      }}
                      placeholder="USDC"
                      className="field w-28 text-right text-sm font-semibold tabular-nums"
                    />
                  </li>
                ))}
              </ul>
              <div className="mt-6">
                <button
                  type="button"
                  disabled={batchBusy}
                  onClick={() => void runPaydayBatch()}
                  className="pressable inline-flex items-center gap-2 rounded-xl px-5 py-3 text-sm font-semibold disabled:opacity-60"
                  style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                >
                  {batchBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Layers className="h-4 w-4" />}
                  {batchBusy ? "Running payday…" : "Quote & run payday"}
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
