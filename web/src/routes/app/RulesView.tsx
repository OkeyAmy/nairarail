import { useState, type FormEvent } from "react";
import { Loader2, Pause, Play, ShieldCheck } from "lucide-react";
import {
  createRule,
  pauseRule,
  resumeRule,
  type AppConfig,
  type Payee,
  type Rule,
} from "../../lib/api";
import {
  dateToEpoch,
  formatDateTime,
  formatRateNaira,
  formatUsdc,
  parseOptionalUsdc,
  parseRateMicro,
  parseUsdc,
} from "../../lib/format";
import { notify } from "../../lib/notify";
import { ErrorBanner, StatusPill } from "./types";

type Props = {
  rules: Rule[];
  payees: Payee[];
  config: AppConfig | null;
  promptError?: unknown;
  onClearPrompt?: () => void;
  onRefresh: () => Promise<void>;
};

export function RulesView({ rules, payees, config, promptError, onClearPrompt, onRefresh }: Props) {
  const latest = rules[0] ?? null;

  // Always start empty: NairaRail never pre-fills hidden 5/20 default caps.
  const [perPayout, setPerPayout] = useState("");
  const [weeklyCap, setWeeklyCap] = useState("");
  const [minRate, setMinRate] = useState("");
  const [approvalThreshold, setApprovalThreshold] = useState("");
  const [expiresAt, setExpiresAt] = useState("");
  const [selectedPayees, setSelectedPayees] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  function togglePayee(id: string) {
    setSelectedPayees((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    let perCapUnits: number;
    let weeklyUnits: number;
    let minRateMicro: number;
    let approvalUnits: number;
    let expiryEpoch: number | null;
    try {
      perCapUnits = parseUsdc(perPayout);
      weeklyUnits = parseUsdc(weeklyCap);
      if (perCapUnits > weeklyUnits) {
        throw { code: "VALIDATION", message: "Per-payout cap cannot exceed the weekly cap." };
      }
      minRateMicro = parseRateMicro(minRate);
      approvalUnits = parseOptionalUsdc(approvalThreshold);
      expiryEpoch = dateToEpoch(expiresAt);
    } catch (err) {
      setError(err);
      return;
    }

    setBusy(true);
    try {
      const saved = await createRule({
        per_payout_cap_usdc: perCapUnits,
        weekly_cap_usdc: weeklyUnits,
        min_rate_micro: minRateMicro,
        approval_threshold_usdc: approvalUnits,
        payee_allowlist: selectedPayees,
        expires_at: expiryEpoch,
      });
      notify.success("Rules saved", `Version ${saved.version} is now active.`);
      onClearPrompt?.();
      setPerPayout("");
      setWeeklyCap("");
      setMinRate("");
      setApprovalThreshold("");
      setExpiresAt("");
      await onRefresh();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function onTogglePause() {
    if (!latest) return;
    setError(null);
    setBusy(true);
    try {
      const updated = latest.active ? await pauseRule() : await resumeRule();
      notify.success(updated.active ? "Rules resumed" : "Rules paused");
      await onRefresh();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <div>
        <h1 className="font-display text-3xl sm:text-4xl">Your payout rules</h1>
        <p className="text-sm" style={{ color: "var(--text-muted)" }}>
          Explicit limits enforced on every payout and autonomous agent run. No silent defaults.
        </p>
      </div>

      <ErrorBanner error={promptError} onDismiss={onClearPrompt} />
      <ErrorBanner error={error} onDismiss={() => setError(null)} />

      {/* Current active rule */}
      {latest ? (
        <div className="surface rounded-[1.5rem] p-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <ShieldCheck className="h-5 w-5" style={{ color: "var(--accent)" }} />
              <h2 className="font-semibold">Active rule · v{latest.version}</h2>
              <StatusPill status={latest.active ? "active" : "paused"} />
            </div>
            <button
              type="button"
              disabled={busy}
              onClick={() => void onTogglePause()}
              className="surface pressable inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold"
            >
              {latest.active ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {latest.active ? "Pause payouts" : "Resume payouts"}
            </button>
          </div>

          <dl className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {[
              ["Per-payout cap", formatUsdc(latest.per_payout_cap_usdc)],
              ["Weekly cap", formatUsdc(latest.weekly_cap_usdc)],
              ["Minimum rate", latest.min_rate_micro > 0 ? formatRateNaira(latest.min_rate_micro) : "Any desk rate"],
              [
                "Approval threshold",
                latest.approval_threshold_usdc > 0 ? formatUsdc(latest.approval_threshold_usdc) : "None",
              ],
            ].map(([label, val]) => (
              <div key={label} className="rounded-xl p-3.5" style={{ background: "var(--bg-sunken)" }}>
                <dt className="text-xs" style={{ color: "var(--text-muted)" }}>
                  {label}
                </dt>
                <dd className="mt-1 text-base font-semibold tabular-nums">{val}</dd>
              </div>
            ))}
          </dl>

          <p className="mt-4 text-xs" style={{ color: "var(--text-muted)" }}>
            Allowlist: {latest.payee_allowlist.length > 0 ? `${latest.payee_allowlist.length} selected payees` : "All allowlisted payees"}
            {" · "}
            Expiry: {latest.expires_at ? formatDateTime(latest.expires_at) : "No expiry"}
          </p>
        </div>
      ) : (
        <div
          className="rounded-2xl border p-5 text-sm"
          style={{ background: "var(--amber-soft)", borderColor: "var(--line)", color: "var(--amber)" }}
        >
          No rule configured yet. Set your own per-payout and weekly caps below before requesting a quote.
        </div>
      )}

      {/* Set new rule form — intentionally blank */}
      <form onSubmit={(e) => void onSubmit(e)} className="surface rounded-[1.5rem] p-6 space-y-5">
        <div>
          <h2 className="font-display text-2xl">{latest ? "Update rules (new version)" : "Set your limits"}</h2>
          {config && (
            <p className="mt-1 text-xs" style={{ color: "var(--text-muted)" }}>
              Platform maximum (service ceiling, not your rule):{" "}
              <span className="font-semibold tabular-nums">
                {formatUsdc(config.max_payout_usdc)} / payout
              </span>{" "}
              and{" "}
              <span className="font-semibold tabular-nums">
                {formatUsdc(config.weekly_cap_usdc)} / week
              </span>
              .
            </p>
          )}
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="rule-per-payout" className="block text-sm font-semibold">
              Per-payout cap (USDC) *
            </label>
            <input
              id="rule-per-payout"
              type="text"
              inputMode="decimal"
              value={perPayout}
              onChange={(e) => setPerPayout(e.target.value)}
              placeholder="Enter your cap, e.g. 2"
              className="field mt-1.5 tabular-nums"
              required
            />
          </div>
          <div>
            <label htmlFor="rule-weekly" className="block text-sm font-semibold">
              Weekly cap (USDC) *
            </label>
            <input
              id="rule-weekly"
              type="text"
              inputMode="decimal"
              value={weeklyCap}
              onChange={(e) => setWeeklyCap(e.target.value)}
              placeholder="Enter your weekly cap, e.g. 10"
              className="field mt-1.5 tabular-nums"
              required
            />
          </div>
          <div>
            <label htmlFor="rule-min-rate" className="block text-sm font-semibold">
              Minimum rate (NGN / USDC, optional)
            </label>
            <input
              id="rule-min-rate"
              type="text"
              inputMode="decimal"
              value={minRate}
              onChange={(e) => setMinRate(e.target.value)}
              placeholder="e.g. 1420"
              className="field mt-1.5 tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="rule-approval" className="block text-sm font-semibold">
              Approval threshold (USDC, optional)
            </label>
            <input
              id="rule-approval"
              type="text"
              inputMode="decimal"
              value={approvalThreshold}
              onChange={(e) => setApprovalThreshold(e.target.value)}
              placeholder="Hold payouts above this amount"
              className="field mt-1.5 tabular-nums"
            />
          </div>
          <div className="sm:col-span-2">
            <label htmlFor="rule-expiry" className="block text-sm font-semibold">
              Expiry (optional)
            </label>
            <input
              id="rule-expiry"
              type="datetime-local"
              value={expiresAt}
              onChange={(e) => setExpiresAt(e.target.value)}
              className="field mt-1.5"
            />
          </div>
        </div>

        {payees.length > 0 && (
          <div>
            <p className="text-sm font-semibold">Restrict to specific payees (optional)</p>
            <p className="text-xs" style={{ color: "var(--text-muted)" }}>
              Leave all unchecked to allow any allowlisted saved payee.
            </p>
            <div className="mt-2.5 flex flex-wrap gap-2">
              {payees.map((p) => {
                const checked = selectedPayees.includes(p.id);
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => togglePayee(p.id)}
                    className="pressable rounded-xl border px-3 py-1.5 text-xs font-semibold"
                    style={{
                      borderColor: checked ? "var(--accent)" : "var(--line)",
                      background: checked ? "var(--accent-soft)" : "var(--bg-raised)",
                      color: checked ? "var(--accent)" : "var(--text)",
                    }}
                  >
                    {p.name}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        <button
          type="submit"
          disabled={busy}
          className="pressable inline-flex items-center gap-2 rounded-xl px-5 py-3 text-sm font-semibold disabled:opacity-60"
          style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
        >
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}
          {busy ? "Saving…" : "Save rules"}
        </button>
      </form>
    </div>
  );
}
