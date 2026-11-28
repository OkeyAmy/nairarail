import { useEffect, useState, type CSSProperties } from "react";
import { toast, Toaster } from "sonner";
import { explorerTxUrl, shortAddr } from "./format";

export function friendlyError(e: unknown, fallback = "Something went wrong."): string {
  const err = (e ?? {}) as { code?: string | number; message?: string };
  const raw = String(err.message ?? (typeof e === "string" ? e : "") ?? "");
  if (
    err.code === 4001 ||
    err.code === "WALLET_REJECTED" ||
    /user (rejected|denied|cancel)|rejected the request|request rejected/i.test(raw)
  ) {
    return "You cancelled it in your wallet. No money moved.";
  }
  if (/Failed to fetch|NetworkError|NETWORK_ERROR/i.test(raw)) {
    return "The API could not be reached. Check your connection and try again.";
  }
  if (!raw) return fallback;
  return raw.length > 200 ? `${raw.slice(0, 197)}\u2026` : raw;
}

const viewTx = (txid: string, label = "Solana Explorer") => ({
  label,
  onClick: () => window.open(explorerTxUrl(txid), "_blank", "noopener,noreferrer"),
});

let announced: string | null = null;

export const notify = {
  connected(address: string) {
    if (announced === address) return;
    const first = announced === null;
    announced = address;
    toast.success(first ? "Wallet signed in" : "Wallet switched", {
      id: "wallet",
      description: shortAddr(address, 5),
    });
  },
  signedOut() {
    announced = null;
    toast("Signed out", { id: "wallet", description: "Session cleared from this tab." });
  },
  error(e: unknown, fallback?: string, opts: { txid?: string; label?: string } = {}) {
    toast.error(friendlyError(e, fallback), {
      ...(opts.txid ? { action: viewTx(opts.txid, opts.label) } : {}),
    });
  },
  success(title: string, description?: string, opts: { txid?: string; label?: string } = {}) {
    toast.success(title, {
      description,
      ...(opts.txid ? { action: viewTx(opts.txid, opts.label) } : {}),
    });
  },
  info(title: string, description?: string) {
    toast(title, { description });
  },
  tx(title: string) {
    const id = toast.loading(title, { description: "Approve the transaction in your wallet." });
    return {
      submitting() {
        toast.loading(title, { id, description: "Desk co-signing and submitting to Solana devnet\u2026" });
      },
      done(doneTitle: string, description?: string, txid?: string) {
        toast.success(doneTitle, {
          id,
          description,
          ...(txid ? { action: viewTx(txid) } : {}),
        });
      },
      failed(e: unknown, fallback?: string, txid?: string) {
        toast.error(friendlyError(e, fallback), {
          id,
          description: undefined,
          ...(txid ? { action: viewTx(txid) } : {}),
        });
      },
      dismiss() {
        toast.dismiss(id);
      },
    };
  },
};

function useDocTheme(): "light" | "dark" {
  const read = (): "light" | "dark" =>
    document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  const [theme, setTheme] = useState(read);
  useEffect(() => {
    const obs = new MutationObserver(() => setTheme(read()));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);
  return theme;
}

export function AppToaster() {
  const theme = useDocTheme();
  return (
    <Toaster
      theme={theme}
      position="top-center"
      closeButton
      offset={20}
      mobileOffset={12}
      visibleToasts={4}
      gap={10}
      style={
        {
          "--normal-bg": "var(--bg-raised)",
          "--normal-text": "var(--text)",
          "--normal-border": "var(--line)",
          "--border-radius": "16px",
          fontFamily: "var(--font-sans)",
        } as CSSProperties
      }
      toastOptions={{ className: "nr-toast", duration: 5000 }}
    />
  );
}
