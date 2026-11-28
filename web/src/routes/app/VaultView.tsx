import { Link } from "react-router-dom";
import { VaultCard } from "./AgentView";
import type { Payee } from "../../lib/api";

type Props = {
  payees: Payee[];
  onRefresh: () => Promise<void>;
};

export function VaultView({ payees, onRefresh }: Props) {
  return (
    <div className="space-y-5">
      <div>
        <h1 className="font-display text-3xl sm:text-4xl">Vault</h1>
        <p className="mt-1 text-sm" style={{ color: "var(--text-muted)" }}>
          Your program-owned USDC account. Sign the limits once, fund it, and the agent can pay
          inside them without asking your wallet for every payout.
        </p>
      </div>

      <VaultCard payees={payees} onRefresh={onRefresh} />

      <div className="surface rounded-2xl p-4 text-sm" style={{ color: "var(--text-muted)" }}>
        <p>
          The vault is not a general wallet: the agent can only pay the allowlisted payee, within
          the caps you signed. You can always withdraw, freeze or change the mandate.
        </p>
        <p className="mt-2">
          <Link to="/guide/vault" className="font-semibold underline underline-offset-2" style={{ color: "var(--accent)" }}>
            Read what the vault is used for
          </Link>
        </p>
      </div>
    </div>
  );
}
