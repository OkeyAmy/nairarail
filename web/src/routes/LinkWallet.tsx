import { useCallback, useEffect, useState } from "react";
import { motion } from "framer-motion";
import { animated } from "@react-spring/web";
import { BadgeCheck, Check, ExternalLink, Loader2, ShieldCheck, TriangleAlert, Wallet } from "lucide-react";
import { Shell } from "../components/Shell";
import { getLinkStatus, verifyLink, type LinkStatus } from "../lib/api";
import { signTelegramLinkMessage } from "../lib/wallet";
import { shortAddr } from "../lib/format";
import { friendlyError, notify } from "../lib/notify";
import { useLift } from "../lib/springs";

const BOT_URL = "https://t.me/NairaRail_bot";

export function LinkWalletPage() {
  const code = (new URLSearchParams(window.location.search).get("code") || "").trim().toUpperCase();
  const [status, setStatus] = useState<LinkStatus | null>(null);
  const [loading, setLoading] = useState(Boolean(code));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [linkedWallet, setLinkedWallet] = useState<string | null>(null);
  const btn = useLift(2);

  const refresh = useCallback(async () => {
    if (!code) return;
    setLoading(true);
    try {
      const s = await getLinkStatus(code);
      setStatus(s);
      if (s.linked && s.wallet) setLinkedWallet(s.wallet);
    } catch (e) {
      setError(friendlyError(e, "Could not load this link code."));
    } finally {
      setLoading(false);
    }
  }, [code]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function onLink() {
    if (!code) return;
    setError("");
    setMessage("Sign the link message in your Solana wallet. No fee and no money moves.");
    setBusy(true);
    try {
      const signed = await signTelegramLinkMessage(code);
      const res = await verifyLink({
        code,
        wallet: signed.wallet,
        message: signed.message,
        signature: signed.signature,
      });
      setLinkedWallet(res.wallet);
      setMessage("Wallet linked to your Telegram account.");
      notify.success("Wallet linked", shortAddr(res.wallet, 5));
      await refresh();
    } catch (e) {
      const msg = friendlyError(e, "Could not link wallet.");
      setError(msg);
      setMessage("");
      notify.error(e, msg);
    } finally {
      setBusy(false);
    }
  }

  if (!code) {
    return (
      <Shell>
        <main className="mx-auto max-w-lg px-5 py-12">
          <div className="surface rounded-2xl p-6">
            <TriangleAlert className="h-5 w-5" style={{ color: "var(--amber)" }} />
            <h1 className="mt-3 font-display text-3xl">Open this from Telegram</h1>
            <p className="mt-2 text-sm leading-relaxed" style={{ color: "var(--text-muted)" }}>
              Send <code>/connect</code> to @NairaRail_bot in Telegram and tap the link it gives you. Link codes are single-use and expire after 10 minutes.
            </p>
            <a
              href={BOT_URL}
              target="_blank"
              rel="noreferrer"
              className="pressable mt-5 inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold"
              style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
            >
              Open @NairaRail_bot <ExternalLink className="h-4 w-4" />
            </a>
          </div>
        </main>
      </Shell>
    );
  }

  const done = Boolean(linkedWallet && (status?.used || status?.linked));
  const unusable = !done && Boolean(status?.expired || status?.used);

  return (
    <Shell>
      <main className="mx-auto max-w-lg px-5 py-10">
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.4 }}
          className="surface rounded-[1.5rem] p-6 sm:p-8"
        >
          <div className="flex items-center justify-between gap-3">
            <span
              className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold"
              style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
            >
              <ShieldCheck className="h-3.5 w-3.5" /> Telegram wallet link
            </span>
            <span className="font-mono text-xs font-semibold tracking-widest" style={{ color: "var(--text-muted)" }}>
              {code}
            </span>
          </div>

          <h1 className="mt-4 font-display text-4xl leading-tight tracking-tight">
            {done ? "Wallet linked." : "Connect your Solana wallet"}
          </h1>
          <p className="mt-2.5 text-[15px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
            {done
              ? "Your Solana address is now bound to your Telegram account. Return to @NairaRail_bot to quote and pay."
              : "Sign a one-time message in Phantom or Solflare to prove wallet ownership. This is not a transaction and moves no funds."}
          </p>

          {loading ? (
            <div className="mt-6 flex items-center gap-2 text-sm" style={{ color: "var(--text-muted)" }}>
              <Loader2 className="h-4 w-4 animate-spin" /> Checking code…
            </div>
          ) : done ? (
            <div className="mt-6 space-y-4">
              <div
                className="flex items-center gap-3 rounded-xl p-4"
                style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
              >
                <BadgeCheck className="h-5 w-5 shrink-0" />
                <div className="min-w-0">
                  <p className="text-sm font-semibold">Linked address</p>
                  <p className="truncate font-mono text-xs">{linkedWallet}</p>
                </div>
              </div>
              <a
                href={BOT_URL}
                className="pressable inline-flex w-full items-center justify-center gap-2 rounded-xl px-5 py-3.5 text-sm font-semibold"
                style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
              >
                Return to Telegram <ExternalLink className="h-4 w-4" />
              </a>
            </div>
          ) : unusable ? (
            <div
              className="mt-6 rounded-xl p-4 text-sm"
              style={{ background: "var(--danger-soft)", color: "var(--danger)" }}
            >
              This link code has {status?.expired ? "expired" : "already been used"}. Run <code>/connect</code> in Telegram for a fresh one.
            </div>
          ) : (
            <div className="mt-6 space-y-4">
              <animated.button
                type="button"
                disabled={busy}
                onClick={() => void onLink()}
                {...btn.bind}
                style={{ ...btn.style, background: "var(--brand)", color: "var(--brand-ink)" }}
                className="inline-flex w-full items-center justify-center gap-2 rounded-xl px-5 py-3.5 text-[15px] font-semibold disabled:opacity-60"
              >
                {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wallet className="h-4 w-4" />}
                {busy ? "Waiting for wallet…" : "Connect & sign message"}
              </animated.button>

              {message && (
                <p className="flex items-center gap-2 text-xs" style={{ color: "var(--text-muted)" }}>
                  <Check className="h-3.5 w-3.5" style={{ color: "var(--accent)" }} />
                  {message}
                </p>
              )}
              {error && (
                <p className="rounded-xl p-3 text-xs font-medium" style={{ background: "var(--danger-soft)", color: "var(--danger)" }}>
                  {error}
                </p>
              )}
            </div>
          )}
        </motion.div>
      </main>
    </Shell>
  );
}
