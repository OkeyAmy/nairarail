import { useState, type FormEvent } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { ArrowRight, Loader2, Plus, ShieldCheck, X } from "lucide-react";
import { AddressAvatar } from "../../components/AddressAvatar";
import { createPayee, type Payee } from "../../lib/api";
import { formatDay, shortAddr } from "../../lib/format";
import { notify } from "../../lib/notify";
import { ErrorBanner } from "./types";

type Props = {
  payees: Payee[];
  initialOpenNew?: boolean;
  onRefresh: () => Promise<void>;
  onPayPayee: (payeeId: string) => void;
};

export function PayeesView({ payees, initialOpenNew = false, onRefresh, onPayPayee }: Props) {
  const [showNew, setShowNew] = useState(initialOpenNew || payees.length === 0);
  const [name, setName] = useState("");
  const [wallet, setWallet] = useState("");
  const [allowlisted, setAllowlisted] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!name.trim() || !wallet.trim()) {
      setError({ code: "VALIDATION", message: "Enter both a name and a Solana wallet address." });
      return;
    }
    setBusy(true);
    try {
      const created = await createPayee({
        name: name.trim(),
        wallet: wallet.trim(),
        allowlisted,
      });
      notify.success("Payee saved", created.name);
      setName("");
      setWallet("");
      setAllowlisted(true);
      setShowNew(false);
      await onRefresh();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-display text-3xl sm:text-4xl">Saved payees</h1>
          <p className="text-sm" style={{ color: "var(--text-muted)" }}>
            Only saved, allowlisted wallets can receive payouts from you or the agent.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setShowNew((v) => !v)}
          className="pressable inline-flex items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold"
          style={
            showNew
              ? { border: "1px solid var(--line)", color: "var(--text-muted)" }
              : { background: "var(--brand)", color: "var(--brand-ink)" }
          }
        >
          {showNew ? <X className="h-4 w-4" /> : <Plus className="h-4 w-4" />}
          {showNew ? "Cancel" : "Add person"}
        </button>
      </div>

      <ErrorBanner error={error} onDismiss={() => setError(null)} />

      <AnimatePresence>
        {showNew && (
          <motion.form
            initial={{ opacity: 0, y: -8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            onSubmit={(e) => void onSubmit(e)}
            className="surface rounded-[1.5rem] p-6 space-y-4"
          >
            <h2 className="font-display text-2xl">Add a recipient</h2>
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label htmlFor="payee-name" className="block text-sm font-semibold">
                  Name
                </label>
                <input
                  id="payee-name"
                  type="text"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. Ada Okafor"
                  className="field mt-1.5"
                  required
                />
              </div>
              <div>
                <label htmlFor="payee-wallet" className="block text-sm font-semibold">
                  Solana wallet address
                </label>
                <input
                  id="payee-wallet"
                  type="text"
                  value={wallet}
                  onChange={(e) => setWallet(e.target.value)}
                  placeholder="Base58 public key"
                  className="field mt-1.5 font-mono text-xs"
                  required
                />
              </div>
            </div>
            <label className="flex items-center gap-2.5 text-sm">
              <input
                type="checkbox"
                checked={allowlisted}
                onChange={(e) => setAllowlisted(e.target.checked)}
                className="h-4 w-4 accent-[var(--accent)]"
              />
              <span>Allowlisted for payouts</span>
            </label>
            <button
              type="submit"
              disabled={busy}
              className="pressable inline-flex items-center gap-2 rounded-xl px-5 py-2.5 text-sm font-semibold disabled:opacity-60"
              style={{ background: "var(--accent)", color: "var(--accent-ink)" }}
            >
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
              {busy ? "Saving…" : "Save payee"}
            </button>
          </motion.form>
        )}
      </AnimatePresence>

      {payees.length === 0 ? (
        <div className="surface rounded-2xl p-6 text-sm" style={{ color: "var(--text-muted)" }}>
          No payees saved yet. Add someone above to get started.
        </div>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2">
          {payees.map((p) => (
            <li key={p.id} className="surface flex flex-col justify-between gap-4 rounded-2xl p-5">
              <div className="flex items-start gap-3.5">
                <AddressAvatar address={p.wallet} size={44} />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <p className="truncate font-semibold">{p.name}</p>
                    {p.allowlisted && (
                      <ShieldCheck
                        className="h-4 w-4 shrink-0"
                        style={{ color: "var(--accent)" }}
                        aria-label="Allowlisted"
                      />
                    )}
                  </div>
                  <p className="mt-0.5 truncate font-mono text-xs" style={{ color: "var(--text-muted)" }}>
                    {shortAddr(p.wallet, 7)}
                  </p>
                  <p className="mt-1 text-xs" style={{ color: "var(--text-muted)" }}>
                    Added {formatDay(p.created_at)}
                  </p>
                </div>
              </div>
              <div className="flex items-center justify-end">
                <button
                  type="button"
                  onClick={() => onPayPayee(p.id)}
                  className="pressable inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold"
                  style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
                >
                  Pay {p.name.split(" ")[0]} <ArrowRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
