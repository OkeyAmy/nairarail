import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { motion } from "framer-motion";
import {
  ArrowLeft,
  CheckCircle2,
  Copy,
  ExternalLink,
  Hash,
  Loader2,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { Shell } from "../components/Shell";
import { AddressAvatar } from "../components/AddressAvatar";
import { getPublicReceipt, type PublicReceipt } from "../lib/api";
import {
  explorerTxUrl,
  formatDateTime,
  formatNaira,
  formatRateNaira,
  formatSpreadPct,
  formatUsdc,
  shortAddr,
} from "../lib/format";
import { notify } from "../lib/notify";

async function sha256Hex(text: string): Promise<string> {
  const bytes = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export function ReceiptPage() {
  const { id } = useParams();
  const [receipt, setReceipt] = useState<PublicReceipt | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [computedHash, setComputedHash] = useState<string | null>(null);

  useEffect(() => {
    if (!id) {
      setError("Missing receipt id.");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    setComputedHash(null);
    getPublicReceipt(id)
      .then((res) => setReceipt(res.receipt))
      .catch((e: { message?: string }) => setError(e?.message || "Receipt not found."))
      .finally(() => setLoading(false));
  }, [id]);

  async function onRecompute() {
    if (!receipt?.memo) return;
    try {
      const hex = await sha256Hex(receipt.memo);
      setComputedHash(hex);
      if (hex.toLowerCase() === (receipt.memo_hash || "").toLowerCase()) {
        notify.success("Memo hash verified", "Browser SHA-256 matches the on-chain receipt hash.");
      } else {
        notify.error("Hash mismatch", "Computed SHA-256 does not match the stored hash.");
      }
    } catch {
      notify.error("Could not compute SHA-256 in this browser.");
    }
  }

  function copy(value: string, label: string) {
    navigator.clipboard?.writeText(value).then(() => notify.success(`${label} copied`));
  }

  const hashMatches =
    computedHash !== null &&
    receipt?.memo_hash &&
    computedHash.toLowerCase() === receipt.memo_hash.toLowerCase();

  return (
    <Shell>
      <main className="mx-auto max-w-2xl px-5 pt-8 pb-20">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 text-sm font-medium hover:underline"
          style={{ color: "var(--text-muted)" }}
        >
          <ArrowLeft className="h-4 w-4" /> Back to NairaRail
        </Link>

        {loading ? (
          <div className="surface mt-6 flex items-center gap-3 rounded-2xl p-8">
            <Loader2 className="h-5 w-5 animate-spin" style={{ color: "var(--accent)" }} />
            <span className="text-sm" style={{ color: "var(--text-muted)" }}>
              Loading public receipt…
            </span>
          </div>
        ) : error || !receipt ? (
          <div className="surface mt-6 rounded-2xl p-6">
            <ShieldAlert className="h-6 w-6" style={{ color: "var(--danger)" }} />
            <h1 className="mt-3 font-display text-3xl">Receipt not found</h1>
            <p className="mt-2 text-sm" style={{ color: "var(--text-muted)" }}>
              {error || "No receipt matches this id."}
            </p>
            <Link
              to="/app"
              className="pressable mt-5 inline-flex rounded-xl px-4 py-2.5 text-sm font-semibold"
              style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
            >
              Open payer app
            </Link>
          </div>
        ) : (
          <motion.div
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.35 }}
            className="mt-6 space-y-4"
          >
            <div className="surface rounded-[1.5rem] p-6 sm:p-8">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <span
                    className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold"
                    style={{
                      background: receipt.verified ? "var(--accent-soft)" : "var(--amber-soft)",
                      color: receipt.verified ? "var(--accent)" : "var(--amber)",
                    }}
                  >
                    {receipt.verified ? (
                      <>
                        <ShieldCheck className="h-3.5 w-3.5" /> Verified on Solana devnet
                      </>
                    ) : (
                      <>
                        <ShieldAlert className="h-3.5 w-3.5" /> Unverified
                      </>
                    )}
                  </span>
                  <h1 className="mt-3 font-display text-4xl leading-none tabular-nums">
                    {receipt.amount_out_cngn != null ? formatNaira(receipt.amount_out_cngn) : "Receipt"}
                  </h1>
                  <p className="mt-1.5 text-sm" style={{ color: "var(--text-muted)" }}>
                    {receipt.amount_in_usdc != null ? `${formatUsdc(receipt.amount_in_usdc)} → cNGN` : receipt.id}
                    {receipt.payee_name ? ` · ${receipt.payee_name}` : ""}
                  </p>
                </div>

                {receipt.recipient && <AddressAvatar address={receipt.recipient} size={48} />}
              </div>

              <dl className="mt-6 divide-y text-sm" style={{ borderColor: "var(--line)" }}>
                {(
                  [
                    ["Receipt ID", receipt.id],
                    ["Transaction", shortAddr(receipt.txid, 8), receipt.txid],
                    ["Slot", receipt.slot ? String(receipt.slot) : "—"],
                    ["Timestamp", formatDateTime(receipt.created_at)],
                    receipt.rate_micro ? ["Rate", `1 USDC = ${formatRateNaira(receipt.rate_micro)}`] : null,
                    receipt.spread_bps != null ? ["Desk spread", formatSpreadPct(receipt.spread_bps)] : null,
                    receipt.payer ? ["Payer", shortAddr(receipt.payer, 6), receipt.payer] : null,
                    receipt.recipient ? ["Recipient", shortAddr(receipt.recipient, 6), receipt.recipient] : null,
                  ] as ([string, string] | [string, string, string] | null)[]
                )
                  .filter((row): row is [string, string] | [string, string, string] => row !== null)
                  .map(([label, display, copyVal]) => (
                    <div key={label} className="flex items-center justify-between gap-4 py-3">
                      <dt style={{ color: "var(--text-muted)" }}>{label}</dt>
                      <dd className="flex items-center gap-1.5 font-mono text-xs sm:text-sm tabular-nums">
                        <span>{display}</span>
                        {copyVal && (
                          <button
                            type="button"
                            onClick={() => copy(copyVal, label)}
                            aria-label={`Copy ${label}`}
                            className="pressable rounded p-1"
                            style={{ color: "var(--text-muted)" }}
                          >
                            <Copy className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </dd>
                    </div>
                  ))}
              </dl>

              <div className="mt-6 flex flex-wrap gap-3">
                {receipt.txid && (
                  <a
                    href={explorerTxUrl(receipt.txid)}
                    target="_blank"
                    rel="noreferrer"
                    className="pressable inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold"
                    style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                  >
                    View on Solana Explorer <ExternalLink className="h-4 w-4" />
                  </a>
                )}
                <button
                  type="button"
                  onClick={() => void onRecompute()}
                  className="surface pressable inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold"
                >
                  <Hash className="h-4 w-4" /> Recompute SHA-256
                </button>
              </div>
            </div>

            {/* Memo & Hash verification */}
            <div className="surface rounded-2xl p-6">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-base font-semibold">On-chain memo & hash</h2>
                {computedHash !== null && (
                  <span
                    className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold"
                    style={{
                      background: hashMatches ? "var(--accent-soft)" : "var(--danger-soft)",
                      color: hashMatches ? "var(--accent)" : "var(--danger)",
                    }}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    {hashMatches ? "Browser hash matches" : "Mismatch"}
                  </span>
                )}
              </div>
              <p className="mt-2 font-mono text-xs break-all" style={{ color: "var(--text-muted)" }}>
                SHA-256: {receipt.memo_hash}
              </p>
              {receipt.memo && (
                <pre
                  className="mt-3 overflow-x-auto rounded-xl p-3 font-mono text-xs leading-relaxed"
                  style={{ background: "var(--bg-sunken)", border: "1px solid var(--line)" }}
                >
                  {receipt.memo}
                </pre>
              )}
            </div>

            <p className="text-center text-xs" style={{ color: "var(--text-muted)" }}>
              This is a Solana devnet receipt (test funds only). Anyone with this link can verify it without an account.
            </p>
          </motion.div>
        )}
      </main>
    </Shell>
  );
}
