import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ExternalLink, FileCheck2 } from "lucide-react";
import { type Payee, type Payout } from "../../lib/api";
import { explorerTxUrl, formatDateTime, formatNaira, formatUsdc, shortAddr } from "../../lib/format";
import { StatusPill } from "./types";

type Props = {
  payouts: Payout[];
  payees: Payee[];
};

const FILTERS = ["all", "settled", "held", "failed", "unknown"] as const;

export function ActivityView({ payouts, payees }: Props) {
  const [filter, setFilter] = useState<(typeof FILTERS)[number]>("all");

  const payeeMap = useMemo(() => {
    const map = new Map<string, Payee>();
    for (const p of payees) map.set(p.id, p);
    return map;
  }, [payees]);

  const filtered = useMemo(() => {
    if (filter === "all") return payouts;
    return payouts.filter((p) => p.status.toLowerCase() === filter);
  }, [payouts, filter]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-3xl sm:text-4xl">Activity</h1>
          <p className="text-sm" style={{ color: "var(--text-muted)" }}>
            Every payout attempt and verifiable receipt.
          </p>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => {
            const active = f === filter;
            return (
              <button
                key={f}
                type="button"
                onClick={() => setFilter(f)}
                className="pressable rounded-full px-3 py-1 text-xs font-semibold capitalize"
                style={{
                  background: active ? "var(--text)" : "var(--bg-sunken)",
                  color: active ? "var(--bg)" : "var(--text-muted)",
                }}
              >
                {f}
              </button>
            );
          })}
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="surface rounded-2xl p-6 text-sm" style={{ color: "var(--text-muted)" }}>
          No payouts match this filter yet.
        </div>
      ) : (
        <ul className="space-y-2.5">
          {filtered.map((p) => {
            const payee = payeeMap.get(p.payee_id);
            return (
              <li key={p.id} className="surface rounded-2xl p-4 sm:p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="font-semibold">{payee?.name || shortAddr(p.payee_id, 6)}</p>
                      <StatusPill status={p.status} />
                    </div>
                    <p className="mt-1 text-xs tabular-nums" style={{ color: "var(--text-muted)" }}>
                      {formatUsdc(p.amount_in_usdc)} → {formatNaira(p.amount_out_cngn)} cNGN ·{" "}
                      {formatDateTime(p.created_at)}
                    </p>
                    {p.error_code && (
                      <p className="mt-1 font-mono text-xs" style={{ color: "var(--danger)" }}>
                        {p.error_code}
                      </p>
                    )}
                  </div>

                  <div className="flex items-center gap-2">
                    {p.receipt_id && (
                      <Link
                        to={`/r/${encodeURIComponent(p.receipt_id)}`}
                        className="pressable inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold"
                        style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
                      >
                        <FileCheck2 className="h-3.5 w-3.5" /> Receipt
                      </Link>
                    )}
                    {p.txid && (
                      <a
                        href={explorerTxUrl(p.txid)}
                        target="_blank"
                        rel="noreferrer"
                        className="surface pressable inline-flex items-center gap-1 rounded-xl px-3 py-1.5 text-xs font-semibold"
                      >
                        Explorer <ExternalLink className="h-3 w-3" />
                      </a>
                    )}
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
