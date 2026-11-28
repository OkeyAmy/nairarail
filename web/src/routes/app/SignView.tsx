import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ArrowLeft,
  CheckCircle2,
  Loader2,
  ShieldCheck,
  Wallet,
} from "lucide-react";
import {
  getPayoutTransaction,
  submitPayout,
  type Payee,
  type PayoutTxResponse,
} from "../../lib/api";
import { formatNaira, formatUsdc, shortAddr } from "../../lib/format";
import { notify } from "../../lib/notify";
import { signPartialTransaction, type NetworkState } from "../../lib/wallet";
import { ErrorBanner, StatusPill } from "./types";

type Props = {
  payoutId: string;
  payer: string;
  network: NetworkState;
  payees: Payee[];
  onSettled: () => Promise<void>;
};

type Stage = "" | "signing" | "submitting";

/**
 * The page a Telegram payout link opens. The bot builds the transaction and
 * hands out this URL; only the payer's wallet can sign it here.
 */
export function SignView({ payoutId, payer, network, payees, onSettled }: Props) {
  const navigate = useNavigate();
  const [built, setBuilt] = useState<PayoutTxResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [error, setError] = useState<unknown>(null);
  const [stage, setStage] = useState<Stage>("");

  useEffect(() => {
    let live = true;
    setLoading(true);
    setLoadError(null);
    getPayoutTransaction(payoutId)
      .then((next) => {
        if (live) setBuilt(next);
      })
      .catch((err) => {
        if (live) setLoadError(err);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [payoutId]);

  const payee = useMemo(
    () => payees.find((p) => p.id === built?.payout.payee_id),
    [payees, built],
  );

  async function signAndSubmit() {
    if (!built?.unsigned_tx) return;
    setError(null);
    setStage("signing");
    try {
      const signedTx = await signPartialTransaction(built.unsigned_tx, payer, network);
      setStage("submitting");
      const result = await submitPayout(built.payout.id, signedTx);
      await onSettled();
      if (result.receipt?.id) {
        navigate(`/r/${encodeURIComponent(result.receipt.id)}`);
        return;
      }
      notify.success("Payout submitted", "Waiting for the chain to settle both legs.");
      navigate(`/app/activity`);
    } catch (err) {
      notify.error(err, "The payout was not submitted.");
      setError(err);
      setStage("");
    }
  }

  const reason =
    loadError && String((loadError as { code?: string }).code || "") === "NOT_FOUND"
      ? "This payout belongs to another wallet. Sign in with the wallet that built it, then open the link again."
      : "This payout is not waiting for a signature. It may already be settled, or it was never built.";

  return (
    <div className="mx-auto max-w-xl space-y-5">
      <div className="flex items-center justify-between gap-3">
        <Link
          to="/app"
          className="inline-flex items-center gap-1.5 text-sm font-medium"
          style={{ color: "var(--text-muted)" }}
        >
          <ArrowLeft className="h-4 w-4" /> Back to app
        </Link>
        {built && <StatusPill status={built.payout.status} />}
      </div>

      {loading && (
        <div className="surface rounded-[1.75rem] p-6 sm:p-8">
          <p className="inline-flex items-center gap-2 text-sm" style={{ color: "var(--text-muted)" }}>
            <Loader2 className="h-4 w-4 animate-spin" /> Loading the transaction…
          </p>
        </div>
      )}

      {!loading && Boolean(loadError) && (
        <div className="surface rounded-[1.75rem] p-6 sm:p-8">
          <h1 className="font-display text-3xl leading-tight">Nothing to sign.</h1>
          <p className="mt-3 text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
            {reason}
          </p>
          <div className="mt-4">
            <ErrorBanner error={loadError} />
          </div>
          <p className="mt-4 text-xs" style={{ color: "var(--text-muted)" }}>
            Signed in as <span className="font-mono">{shortAddr(payer, 5)}</span>
          </p>
          <div className="mt-5 flex flex-wrap gap-2">
            <Link
              to={`/app/activity`}
              className="rounded-xl px-4 py-2.5 text-sm font-semibold"
              style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
            >
              Open activity
            </Link>
            <Link to="/app/settings" className="surface rounded-xl px-4 py-2.5 text-sm font-semibold">
              Switch wallet
            </Link>
          </div>
        </div>
      )}

      {!loading && built && (
        <div className="surface rounded-[1.75rem] p-6 sm:p-8">
          <span
            className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold"
            style={{ background: "var(--amber-soft)", color: "var(--amber)" }}
          >
            <ShieldCheck className="h-3.5 w-3.5" /> Built by NairaRail · signs in your wallet
          </span>
          <h1 className="mt-4 font-display text-4xl leading-tight tracking-tight">
            Sign this payout.
          </h1>
          <p className="mt-2 text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
            Telegram cannot sign a transaction for you. This page asks your wallet to approve
            exactly the payout you confirmed in the chat.
          </p>

          <dl className="mt-6 divide-y" style={{ borderColor: "var(--line)" }}>
            <Row label="Your person gets">
              <span className="font-display text-3xl tabular-nums">
                {formatNaira(built.payout.amount_out_cngn)}
              </span>
            </Row>
            <Row label="You send">
              <span className="tabular-nums">{formatUsdc(built.payout.amount_in_usdc)}</span>
            </Row>
            <Row label="Payee">
              <span className="truncate">
                {payee?.name || shortAddr(built.payout.payee_id, 6)}
                <span className="ml-2 font-mono text-xs" style={{ color: "var(--text-muted)" }}>
                  {shortAddr(payee?.wallet || "", 4)}
                </span>
              </span>
            </Row>
            <Row label="Network fee">
              <span className="text-sm" style={{ color: "var(--text-muted)" }}>
                Paid by your wallet in SOL · devnet
              </span>
            </Row>
          </dl>

          <ErrorBanner error={error} onDismiss={() => setError(null)} />

          {network !== "devnet" && network !== "unknown" ? (
            <p
              className="mt-4 rounded-xl p-3 text-sm"
              style={{ background: "var(--danger-soft)", color: "var(--danger)" }}
            >
              Switch your wallet to Solana devnet before signing.
            </p>
          ) : null}

          <button
            type="button"
            disabled={Boolean(stage) || network === "other"}
            onClick={() => void signAndSubmit()}
            className="pressable mt-5 inline-flex w-full items-center justify-center gap-2 rounded-xl px-5 py-3.5 text-[15px] font-semibold disabled:opacity-60"
            style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
          >
            {stage === "signing" ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" /> Waiting for your wallet…
              </>
            ) : stage === "submitting" ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" /> Submitting…
              </>
            ) : (
              <>
                <Wallet className="h-4 w-4" /> Sign &amp; send
              </>
            )}
          </button>

          <p className="mt-3 inline-flex items-center gap-1.5 text-xs" style={{ color: "var(--text-muted)" }}>
            <CheckCircle2 className="h-3.5 w-3.5" />
            Nothing moves until you approve it in your wallet.
          </p>
        </div>
      )}
    </div>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <dt className="text-sm" style={{ color: "var(--text-muted)" }}>
        {label}
      </dt>
      <dd className="min-w-0 text-right font-medium">{children}</dd>
    </div>
  );
}
