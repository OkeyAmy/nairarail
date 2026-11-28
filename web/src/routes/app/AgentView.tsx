import { useEffect, useState, type FormEvent } from "react";
import { ArrowRight, Bot, Check, Loader2, Pause, Play, Send, ShieldCheck, Sparkles, X } from "lucide-react";
import {
  createRule,
  getVault,
  pauseRule,
  payFromVault,
  resumeRule,
  sendChat,
  type ChatAction,
  type ChatTurn,
  type Payee,
  type VaultStatus,
} from "../../lib/api";
import { dateToEpoch, formatNaira, formatRateNaira, parseOptionalUsdc, parseRateMicro, parseUsdc, shortAddr } from "../../lib/format";
import { notify } from "../../lib/notify";

type Props = {
  payees: Payee[];
  onHandOffQuote: (payeeId: string, amountText: string) => void;
  onRefresh: () => Promise<void>;
};

const QUICK_PROMPTS = [
  "What is the rate?",
  "Show my rules",
  "Show my payees",
  "Show receipts",
];

function ActionCard({
  action,
  payees,
  onHandOffQuote,
  onRefresh,
  onDismiss,
}: {
  action: ChatAction;
  payees: Payee[];
  onHandOffQuote: (payeeId: string, amountText: string) => void;
  onRefresh: () => Promise<void>;
  onDismiss: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState("");
  const [errMsg, setErrMsg] = useState("");

  // Editable rule proposal fields (pre-filled ONLY from what the user stated)
  const [perCap, setPerCap] = useState(action.per_payout_cap_usdc ?? "");
  const [weeklyCap, setWeeklyCap] = useState(action.weekly_cap_usdc ?? "");
  const [minRate, setMinRate] = useState(
    action.min_rate_micro && action.min_rate_micro > 0 ? String(action.min_rate_micro / 1_000_000) : "",
  );
  const [approval, setApproval] = useState(
    action.approval_threshold_usdc && action.approval_threshold_usdc > 0
      ? String(action.approval_threshold_usdc / 1_000_000)
      : "",
  );

  if (done) {
    return (
      <div
        className="mt-3 flex items-center gap-2 rounded-xl px-3.5 py-2.5 text-xs font-semibold"
        style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
      >
        <Check className="h-4 w-4" /> {done}
      </div>
    );
  }

  if (action.type === "quote" || action.type === "pay") {
    const payee = payees.find((p) => p.id === action.payee_id);
    return (
      <div className="surface mt-3 rounded-xl p-4">
        <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--accent)" }}>
          Proposed payout — nothing has moved
        </p>
        <p className="mt-1 text-sm font-semibold">
          {action.amount_usdc} USDC → {payee?.name || action.payee_id}
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => {
              if (action.payee_id && action.amount_usdc) {
                onHandOffQuote(action.payee_id, action.amount_usdc);
              }
            }}
            className="pressable inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-xs font-semibold"
            style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
          >
            Get firm quote <ArrowRight className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onDismiss}
            className="rounded-lg px-3 py-2 text-xs font-medium"
            style={{ color: "var(--text-muted)" }}
          >
            Cancel
          </button>
        </div>
      </div>
    );
  }

  if (action.type === "set_rules") {
    async function confirmRules() {
      setErrMsg("");
      setBusy(true);
      try {
        const perUnits = parseUsdc(perCap);
        const weekUnits = parseUsdc(weeklyCap);
        const rateMicro = parseRateMicro(minRate);
        const approvalUnits = parseOptionalUsdc(approval);
        const expiryEpoch =
          action.expires_at != null ? dateToEpoch(String(action.expires_at)) : null;
        await createRule({
          per_payout_cap_usdc: perUnits,
          weekly_cap_usdc: weekUnits,
          min_rate_micro: rateMicro,
          approval_threshold_usdc: approvalUnits,
          payee_allowlist: [],
          expires_at: expiryEpoch,
        });
        setDone("Rules saved and active.");
        notify.success("Rules confirmed");
        await onRefresh();
      } catch (e) {
        setErrMsg((e as { message?: string })?.message || "Could not save rules.");
      } finally {
        setBusy(false);
      }
    }

    return (
      <div className="surface mt-3 rounded-xl p-4 space-y-3">
        <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--accent)" }}>
          Rule proposal — confirm to save
        </p>
        <div className="grid gap-2.5 sm:grid-cols-2">
          <label className="text-xs">
            <span style={{ color: "var(--text-muted)" }}>Per-payout cap (USDC)</span>
            <input value={perCap} onChange={(e) => setPerCap(e.target.value)} className="field mt-1 text-sm tabular-nums" />
          </label>
          <label className="text-xs">
            <span style={{ color: "var(--text-muted)" }}>Weekly cap (USDC)</span>
            <input value={weeklyCap} onChange={(e) => setWeeklyCap(e.target.value)} className="field mt-1 text-sm tabular-nums" />
          </label>
          <label className="text-xs">
            <span style={{ color: "var(--text-muted)" }}>Min rate (NGN/USDC)</span>
            <input
              value={minRate}
              onChange={(e) => setMinRate(e.target.value)}
              placeholder={action.min_rate_micro ? formatRateNaira(action.min_rate_micro) : "Optional"}
              className="field mt-1 text-sm tabular-nums"
            />
          </label>
          <label className="text-xs">
            <span style={{ color: "var(--text-muted)" }}>Approval threshold (USDC)</span>
            <input
              value={approval}
              onChange={(e) => setApproval(e.target.value)}
              placeholder="Optional"
              className="field mt-1 text-sm tabular-nums"
            />
          </label>
        </div>
        {errMsg && (
          <p className="text-xs font-medium" style={{ color: "var(--danger)" }}>
            {errMsg}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void confirmRules()}
            className="pressable inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-xs font-semibold"
            style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
          >
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ShieldCheck className="h-3.5 w-3.5" />}
            Confirm rules
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onDismiss}
            className="inline-flex items-center gap-1 rounded-lg px-3 py-2 text-xs font-medium"
            style={{ color: "var(--text-muted)" }}
          >
            <X className="h-3.5 w-3.5" /> Cancel
          </button>
        </div>
      </div>
    );
  }

  if (action.type === "pause" || action.type === "resume") {
    const isPause = action.type === "pause";
    async function confirmToggle() {
      setErrMsg("");
      setBusy(true);
      try {
        if (isPause) await pauseRule();
        else await resumeRule();
        setDone(isPause ? "Payouts paused." : "Payouts resumed.");
        notify.success(isPause ? "Payouts paused" : "Payouts resumed");
        await onRefresh();
      } catch (e) {
        setErrMsg((e as { message?: string })?.message || "Could not update rule status.");
      } finally {
        setBusy(false);
      }
    }

    return (
      <div className="surface mt-3 rounded-xl p-4">
        <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--accent)" }}>
          Confirmation required
        </p>
        <p className="mt-1 text-sm">{isPause ? "Pause your active payout rule?" : "Resume your paused payout rule?"}</p>
        {errMsg && (
          <p className="mt-1 text-xs font-medium" style={{ color: "var(--danger)" }}>
            {errMsg}
          </p>
        )}
        <div className="mt-3 flex gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void confirmToggle()}
            className="pressable inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-xs font-semibold"
            style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
          >
            {busy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : isPause ? (
              <Pause className="h-3.5 w-3.5" />
            ) : (
              <Play className="h-3.5 w-3.5" />
            )}
            {isPause ? "Confirm pause" : "Confirm resume"}
          </button>
          <button type="button" onClick={onDismiss} className="rounded-lg px-3 py-2 text-xs" style={{ color: "var(--text-muted)" }}>
            Cancel
          </button>
        </div>
      </div>
    );
  }

  return null;
}

export function VaultCard({
  payees,
  onRefresh,
}: {
  payees: Payee[];
  onRefresh: () => Promise<void>;
}) {
  const [status, setStatus] = useState<VaultStatus | null>(null);
  const [payeeId, setPayeeId] = useState(payees[0]?.id || "");
  const [amount, setAmount] = useState("0.10");
  const [stage, setStage] = useState<"idle" | "review" | "paying">("idle");
  const [error, setError] = useState("");
  const [paid, setPaid] = useState<{ txid?: string; receipt?: string; out?: number } | null>(null);

  useEffect(() => {
    getVault()
      .then((next) => setStatus(next))
      .catch(() => setStatus(null));
  }, []);

  useEffect(() => {
    if (!payeeId && payees[0]?.id) setPayeeId(payees[0].id);
  }, [payees, payeeId]);

  if (!status) return null;
  if (!status.configured) {
    return (
      <div className="surface rounded-2xl p-4 sm:p-5">
        <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--accent)" }}>
          Mandate vault
        </p>
        <p className="mt-1 text-sm" style={{ color: "var(--text-muted)" }}>
          Create a USDC vault owned by the NairaRail guard program. Your wallet signs the limits once;
          the agent can then pay inside them without asking for a signature every time.
        </p>
        <a
          href="/vault-setup"
          className="pressable mt-3 inline-block rounded-xl px-4 py-2 text-sm font-semibold"
          style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
        >
          Create your vault
        </a>
      </div>
    );
  }
  const payee = payees.find((p) => p.id === payeeId);

  async function pay() {
    setError("");
    setStage("paying");
    try {
      const base = parseUsdc(amount);
      const result = await payFromVault(payeeId, base);
      if (!result.ok) throw new Error(result.message || result.code || "Vault payout failed.");
      await onRefresh();
      setPaid({
        txid: result.txid || undefined,
        receipt: result.data?.receipt_id,
        out: result.data?.amount_out_cngn,
      });
      setStage("idle");
      notify.success("Vault paid", "The agent paid from the mandate vault.");
    } catch (e) {
      setError((e as { message?: string }).message || "Vault payout failed. No money moved.");
      setStage("idle");
    }
  }

  return (
    <div className="surface rounded-2xl p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--accent)" }}>
            Mandate vault
          </p>
          <p className="mt-1 text-sm" style={{ color: "var(--text-muted)" }}>
            The agent pays from this vault inside your signed caps. No wallet signature for this path.{" "}
            <a href="/guide/vault" className="underline underline-offset-2" style={{ color: "var(--accent)" }}>
              What is the vault?
            </a>
          </p>
        </div>
        <span className="rounded-full px-2.5 py-0.5 text-xs font-semibold" style={{ background: "var(--amber-soft)", color: "var(--amber)" }}>
          {status.cluster || "devnet"} · {shortAddr(status.owner || "", 4)}
        </span>
      </div>

      <div className="mt-4 grid gap-2 sm:grid-cols-[minmax(0,1fr)_8rem_auto]">
        <select
          value={payeeId}
          onChange={(e) => { setPayeeId(e.target.value); setStage("idle"); setPaid(null); }}
          className="rounded-xl border px-3 py-2 text-sm"
          style={{ borderColor: "var(--line)", background: "var(--bg-raised)" }}
        >
          {payees.map((p) => (
            <option key={p.id} value={p.id}>{p.name}</option>
          ))}
        </select>
        <input
          value={amount}
          onChange={(e) => { setAmount(e.target.value); setStage("idle"); setPaid(null); }}
          inputMode="decimal"
          aria-label="Vault payout amount in USDC"
          className="rounded-xl border px-3 py-2 text-sm tabular-nums"
          style={{ borderColor: "var(--line)", background: "var(--bg-raised)" }}
        />
        <button
          type="button"
          disabled={!payeeId || stage === "paying"}
          onClick={() => setStage("review")}
          className="pressable rounded-xl px-4 py-2 text-sm font-semibold disabled:opacity-50"
          style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
        >
          Review
        </button>
      </div>

      {stage === "review" && (
        <div className="mt-3 rounded-xl border p-3 text-sm" style={{ borderColor: "var(--line)" }}>
          <p>
            Pay <b>{amount} USDC</b> to <b>{payee?.name || "payee"}</b> from the vault.
            The agent checks your caps and submits; the wallet is not asked.
          </p>
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              onClick={() => void pay()}
              className="pressable rounded-lg px-3 py-1.5 text-xs font-semibold"
              style={{ background: "var(--accent)", color: "var(--accent-ink)" }}
            >
              Confirm vault payout
            </button>
            <button type="button" onClick={() => setStage("idle")} className="rounded-lg px-3 py-1.5 text-xs font-semibold">
              Cancel
            </button>
          </div>
        </div>
      )}

      {stage === "paying" && (
        <p className="mt-3 inline-flex items-center gap-2 text-xs" style={{ color: "var(--text-muted)" }}>
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> Paying from the vault…
        </p>
      )}

      {error && <p className="mt-3 text-xs" style={{ color: "var(--danger)" }}>{error}</p>}

      {paid && (
        <p className="mt-3 text-xs" style={{ color: "var(--accent)" }}>
          Paid {paid.out ? formatNaira(paid.out) : ""} from the vault.
          {paid.receipt && (
            <a className="ml-2 underline" href={`/r/${encodeURIComponent(paid.receipt)}`}>Receipt</a>
          )}
        </p>
      )}
    </div>
  );
}

export function AgentView({ payees, onHandOffQuote, onRefresh }: Props) {
  const [messages, setMessages] = useState<ChatTurn[]>([]);
  const [conversationId, setConversationId] = useState<string | undefined>(undefined);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [dismissed, setDismissed] = useState<Record<number, boolean>>({});

  async function submitMessage(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    setDraft("");
    setMessages((prev) => [...prev, { role: "user", content: trimmed, action: null }]);
    setBusy(true);
    try {
      const res = await sendChat(trimmed, conversationId);
      setConversationId(res.conversation_id);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          action: res.action,
          model: res.model,
        },
      ]);
    } catch (e) {
      const err = e as { code?: string; message?: string };
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: `${err?.message || "Could not reach the assistant."} No money moved.`,
          action: null,
          errorCode: err?.code || "ERROR",
        },
      ]);
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void submitMessage(draft);
  }

  return (
    <div className="space-y-5">
      <div>
        <div className="flex items-center gap-2">
          <Sparkles className="h-5 w-5" style={{ color: "var(--accent)" }} />
          <h1 className="font-display text-3xl sm:text-4xl">Ask the agent</h1>
        </div>
        <p className="mt-1 text-sm" style={{ color: "var(--text-muted)" }}>
          Same conversational agent as Telegram. It proposes confirmation cards and never moves money on its own.
        </p>
      </div>

      <VaultCard payees={payees} onRefresh={onRefresh} />

      {/* Starter chips */}
      <div className="flex flex-wrap gap-2">
        {QUICK_PROMPTS.map((q) => (
          <button
            key={q}
            type="button"
            disabled={busy}
            onClick={() => void submitMessage(q)}
            className="surface pressable rounded-full px-3.5 py-1.5 text-xs font-medium"
          >
            {q}
          </button>
        ))}
      </div>

      {/* Transcript */}
      <div className="surface rounded-[1.5rem] p-4 sm:p-6">
        <div className="min-h-[16rem] max-h-[28rem] space-y-4 overflow-y-auto pr-1">
          {messages.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-12 text-center">
              <span
                className="flex h-12 w-12 items-center justify-center rounded-2xl"
                style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
              >
                <Bot className="h-6 w-6" />
              </span>
              <p className="mt-3 text-sm font-semibold">Try asking in plain English</p>
              <p className="mt-1 max-w-sm text-xs leading-relaxed" style={{ color: "var(--text-muted)" }}>
                “What is the rate?”, “Pay Ada 0.1”, or “Cap me at 2 per payout, 10 per week”.
              </p>
            </div>
          ) : (
            messages.map((m, idx) => (
              <div
                key={idx}
                className={`flex ${m.role === "user" ? "justify-end" : "justify-start"}`}
              >
                <div
                  className="max-w-[88%] rounded-2xl px-4 py-3 text-sm leading-relaxed"
                  style={
                    m.role === "user"
                      ? { background: "var(--text)", color: "var(--bg)" }
                      : { background: "var(--bg-sunken)", color: "var(--text)" }
                  }
                >
                  {m.errorCode && (
                    <p className="mb-1 font-mono text-[11px] font-semibold" style={{ color: "var(--danger)" }}>
                      {m.errorCode}
                    </p>
                  )}
                  <p className="whitespace-pre-wrap">{m.content}</p>
                  {m.action && !dismissed[idx] && (
                    <ActionCard
                      action={m.action}
                      payees={payees}
                      onHandOffQuote={onHandOffQuote}
                      onRefresh={onRefresh}
                      onDismiss={() => setDismissed((d) => ({ ...d, [idx]: true }))}
                    />
                  )}
                </div>
              </div>
            ))
          )}
          {busy && (
            <div className="flex items-center gap-2 text-xs" style={{ color: "var(--text-muted)" }}>
              <Loader2 className="h-3.5 w-3.5 animate-spin" /> Thinking…
            </div>
          )}
        </div>

        <form onSubmit={onSubmit} className="mt-4 flex gap-2 border-t pt-4" style={{ borderColor: "var(--line)" }}>
          <input
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="Ask about rates, rules, payees, or propose a payout…"
            className="field flex-1"
            disabled={busy}
          />
          <button
            type="submit"
            disabled={busy || !draft.trim()}
            aria-label="Send message"
            className="pressable inline-flex items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold disabled:opacity-50"
            style={{ background: "var(--brand)", color: "var(--brand-ink)" }}
          >
            <Send className="h-4 w-4" />
          </button>
        </form>
      </div>
    </div>
  );
}
