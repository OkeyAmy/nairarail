import { AlertTriangle, CheckCircle2, Clock, PauseCircle, XCircle } from "lucide-react";
import { errorBannerText } from "../../lib/format";

export type AppTab = "home" | "send" | "payees" | "activity" | "rules" | "agent" | "vault" | "settings";

export function StatusPill({ status }: { status: string }) {
  const s = (status || "").toLowerCase();
  const cfg =
    s === "settled" || s === "active"
      ? { bg: "var(--accent-soft)", color: "var(--accent)", Icon: CheckCircle2, label: s }
      : s === "held" || s === "paused" || s === "quoted" || s === "built" || s === "submitted"
        ? { bg: "var(--amber-soft)", color: "var(--amber)", Icon: s === "paused" ? PauseCircle : Clock, label: s }
        : s === "unknown"
          ? { bg: "var(--danger-soft)", color: "var(--danger)", Icon: AlertTriangle, label: "unknown · check chain" }
          : { bg: "var(--danger-soft)", color: "var(--danger)", Icon: XCircle, label: s || "failed" };
  const Icon = cfg.Icon;
  return (
    <span
      className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold capitalize"
      style={{ background: cfg.bg, color: cfg.color }}
    >
      <Icon className="h-3 w-3 shrink-0" />
      {cfg.label}
    </span>
  );
}

export function ErrorBanner({ error, onDismiss }: { error: unknown; onDismiss?: () => void }) {
  if (!error) return null;
  const { code, message, suffix } = errorBannerText(error);
  return (
    <div
      role="alert"
      className="flex items-start justify-between gap-3 rounded-2xl border p-4 text-sm"
      style={{
        background: "var(--danger-soft)",
        borderColor: "color-mix(in srgb, var(--danger) 30%, var(--line))",
        color: "var(--danger)",
      }}
    >
      <div className="min-w-0">
        <p className="font-semibold">
          <span className="font-mono text-xs">{code}</span> — {suffix}
        </p>
        <p className="mt-0.5 text-[13px] opacity-90">{message}</p>
      </div>
      {onDismiss && (
        <button type="button" onClick={onDismiss} className="shrink-0 text-xs font-semibold underline">
          Dismiss
        </button>
      )}
    </div>
  );
}
