import { Transaction } from "@solana/web3.js";
import {
  clearStoredSession,
  requestAuthNonce,
  verifyAuthNonce,
  writeSession,
  type Session,
} from "./api";
import { base58Encode, base64ToBytes, bytesToBase64, fail } from "./format";

export const DEVNET_GENESIS = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG";

export type NetworkState = "unknown" | "devnet" | "other" | "unavailable";

export interface SolanaProvider {
  isPhantom?: boolean;
  isSolflare?: boolean;
  publicKey?: { toString(): string } | string | null;
  connect(): Promise<{ publicKey?: { toString(): string } } | void>;
  disconnect?: () => Promise<void>;
  signMessage?: (message: Uint8Array, display?: string) => Promise<{ signature?: Uint8Array } | Uint8Array>;
  signTransaction?: (tx: Transaction) => Promise<Transaction>;
  on?: (event: string, cb: (...args: unknown[]) => void) => void;
  off?: (event: string, cb: (...args: unknown[]) => void) => void;
}

declare global {
  interface Window {
    phantom?: { solana?: SolanaProvider };
    solflare?: SolanaProvider;
    backpack?: SolanaProvider;
    solana?: SolanaProvider;
  }
}

export type DetectedWallet = {
  provider: SolanaProvider;
  name: string;
};

export function detectWallet(): DetectedWallet | null {
  if (window.phantom?.solana?.isPhantom) {
    return { provider: window.phantom.solana, name: "Phantom" };
  }
  if (window.solflare?.isSolflare) {
    return { provider: window.solflare, name: "Solflare" };
  }
  if (window.solana?.isPhantom) {
    return { provider: window.solana, name: "Phantom" };
  }
  if (window.backpack) {
    return { provider: window.backpack, name: "Backpack" };
  }
  if (window.solana && typeof window.solana.connect === "function") {
    return { provider: window.solana, name: "Solana Wallet" };
  }
  return null;
}

export async function checkDevnetGenesis(rpcUrl?: string): Promise<NetworkState> {
  const rpc = rpcUrl || "https://api.devnet.solana.com";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 6000);
  try {
    const res = await fetch(rpc, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "getGenesisHash" }),
      cache: "no-store",
      signal: controller.signal,
    });
    if (!res.ok) return "unavailable";
    const payload = (await res.json()) as { result?: string };
    if (payload.result === DEVNET_GENESIS) return "devnet";
    return payload.result ? "other" : "unavailable";
  } catch {
    return "unavailable";
  } finally {
    clearTimeout(timer);
  }
}

export async function signInWithSolana(): Promise<{ session: Session; wallet: DetectedWallet }> {
  const found = detectWallet();
  if (!found) {
    throw fail("WALLET_NOT_FOUND", "No Solana wallet found. Install Phantom or Solflare.");
  }
  if (typeof found.provider.signMessage !== "function") {
    throw fail("WALLET_NO_SIGN_MESSAGE", "This wallet cannot sign the login message.");
  }

  const res = await found.provider.connect();
  const pk = (res && "publicKey" in res ? res.publicKey : undefined) ?? found.provider.publicKey;
  const address = pk && typeof pk === "object" ? pk.toString() : String(pk || "");
  if (!address) {
    throw fail("WALLET_NOT_CONNECTED", "The wallet did not return an address.");
  }

  const challenge = await requestAuthNonce(address);
  if (!challenge?.message || !challenge?.nonce) {
    throw fail("AUTH", "The API did not return a sign-in challenge.");
  }

  let signed: { signature?: Uint8Array } | Uint8Array;
  try {
    signed = await found.provider.signMessage(new TextEncoder().encode(challenge.message), "utf8");
  } catch (cause) {
    const err = cause as { code?: number; message?: string };
    const text = String(err?.message || cause || "");
    if (err?.code === 4001 || /reject|denied|cancel/i.test(text)) {
      throw fail("WALLET_REJECTED", "The wallet rejected the sign-in message.");
    }
    throw fail("AUTH", "The wallet did not sign the login message.");
  }

  const sigBytes =
    signed && typeof signed === "object" && "signature" in signed && signed.signature
      ? signed.signature
      : (signed as Uint8Array);
  if (!sigBytes || typeof sigBytes.length !== "number") {
    throw fail("AUTH", "The wallet did not return a signature.");
  }

  const verified = await verifyAuthNonce(address, base58Encode(sigBytes), challenge.nonce);
  if (!verified?.token) {
    throw fail("AUTH", "The API did not issue a session.");
  }

  const session: Session = {
    token: verified.token,
    payer: verified.payer || address,
    walletName: found.name,
  };
  writeSession(session);
  return { session, wallet: found };
}

export async function signOutWallet() {
  const found = detectWallet();
  clearStoredSession();
  try {
    await found?.provider.disconnect?.();
  } catch {
    // Best effort disconnect.
  }
}

export function preflightWallet(expectedPayer: string, network: NetworkState): DetectedWallet {
  if (network === "other") {
    throw fail("WRONG_NETWORK", "Switch your wallet to Solana devnet, then try again.");
  }
  const found = detectWallet();
  if (!found) {
    throw fail("WALLET_NOT_CONNECTED", "Connect the wallet that owns this payer address.");
  }
  const pk = found.provider.publicKey;
  const live = pk && typeof pk === "object" ? pk.toString() : String(pk || "");
  if (live && expectedPayer && live !== expectedPayer) {
    throw fail("WALLET_MISMATCH", "The active wallet account changed. Sign in again before signing.");
  }
  return found;
}

export async function signPartialTransaction(
  unsignedTxBase64: string,
  expectedPayer: string,
  network: NetworkState,
): Promise<string> {
  const found = preflightWallet(expectedPayer, network);
  if (typeof found.provider.signTransaction !== "function") {
    throw fail("WALLET_NO_SIGN_TX", "This wallet does not support signing Solana transactions.");
  }

  let tx: Transaction;
  try {
    tx = Transaction.from(base64ToBytes(unsignedTxBase64));
  } catch {
    throw fail("CHAIN_ERROR", "The transaction from the server could not be decoded.");
  }

  let signed: Transaction;
  try {
    signed = await found.provider.signTransaction(tx);
  } catch (cause) {
    const err = cause as { code?: number; message?: string };
    const text = String(err?.message || cause || "");
    if (err?.code === 4001 || /reject|denied|cancel/i.test(text)) {
      throw fail("WALLET_REJECTED", "The wallet rejected the signature.");
    }
    throw fail(
      "WALLET_PARTIAL_SIGN",
      "This wallet would not sign a transaction that still needs the desk co-signature." +
        (text ? ` Wallet said: ${text.slice(0, 220)}` : ""),
    );
  }

  let raw: Uint8Array | null = null;
  try {
    raw = signed.serialize({ requireAllSignatures: false, verifySignatures: false });
  } catch {
    raw = null;
  }
  if (!raw) {
    throw fail("WALLET_PARTIAL_SIGN", "The wallet returned a transaction with no signature.");
  }
  return bytesToBase64(raw);
}

export async function signTelegramLinkMessage(code: string): Promise<{
  wallet: string;
  message: string;
  signature: string;
}> {
  const found = detectWallet();
  if (!found) {
    throw fail("WALLET_NOT_FOUND", "No Solana wallet found. Open this link in Phantom or Solflare.");
  }
  if (typeof found.provider.signMessage !== "function") {
    throw fail("WALLET_NO_SIGN_MESSAGE", "This wallet cannot sign messages.");
  }

  const res = await found.provider.connect();
  const pk = (res && "publicKey" in res ? res.publicKey : undefined) ?? found.provider.publicKey;
  const wallet = pk && typeof pk === "object" ? pk.toString() : String(pk || "");
  if (!wallet) {
    throw fail("WALLET_NOT_CONNECTED", "The wallet did not return an address.");
  }

  const issued = new Date().toISOString();
  const message = `NairaRail link\nCode: ${code.trim().toUpperCase()}\nWallet: ${wallet}\nIssued: ${issued}`;

  let signed: { signature?: Uint8Array } | Uint8Array;
  try {
    signed = await found.provider.signMessage(new TextEncoder().encode(message), "utf8");
  } catch (cause) {
    const err = cause as { code?: number; message?: string };
    const text = String(err?.message || cause || "");
    if (err?.code === 4001 || /reject|denied|cancel/i.test(text)) {
      throw fail("WALLET_REJECTED", "You cancelled the signature in your wallet.");
    }
    throw fail("BAD_SIGNATURE", "Could not sign the link message.");
  }

  const sigBytes =
    signed && typeof signed === "object" && "signature" in signed && signed.signature
      ? signed.signature
      : (signed as Uint8Array);
  if (!sigBytes || typeof sigBytes.length !== "number") {
    throw fail("BAD_SIGNATURE", "The wallet did not return a signature.");
  }

  return {
    wallet,
    message,
    signature: bytesToBase64(sigBytes),
  };
}
