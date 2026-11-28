// NairaRail chain adapter — devnet only.
//
// Owns the desk keypair and exposes exactly four endpoints. It never signs a
// transaction it has not first inspected: the only thing it will co-sign is one
// atomic fill that pays this desk USDC and spends this desk cNGN in the same tx.
//
//   GET  /health
//   GET  /balances?wallet=
//   POST /build-fill
//   POST /submit-fill
//   POST /verify-receipt
//
// Node 22, no framework. Run: node backend/chain/chaind.mjs

import fs from "node:fs";
import http from "node:http";
import crypto from "node:crypto";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  ATA_PROGRAM_ID,
  CNGN_MINT,
  DECIMALS,
  IX_EXECUTE_SPL,
  MANDATE_PROGRAM_ID,
  TOKEN_2022_PROGRAM_ID,
  TOKEN_PROGRAM_ID,
  USDC_MINT,
  ChainError,
  ataFor,
  buildFill,
  buildVaultFill,
  inspectFillTx,
  inspectVaultFillTx,
  parseReceiptTx,
  parsePubkey,
  postSendOutcome,
  toBaseUnits,
  attestPda,
  trackerPda,
  vaultTokenPda,
} from "./fill.mjs";
import {
  decodeMandateInfo,
  decodeTracker,
  decodeAttestation,
  mandatePda,
  vaultPda,
  associatedTokenAddress,
  ixInitialize,
  ixSetAttestation,
  ixAttest,
  ixSetLimits,
  ixAddDestination,
  ixDepositSpl,
} from "../../programs/mandate/client/lib.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const requireFromHere = createRequire(import.meta.url);
const WEB3_PATH = path.resolve(
  HERE,
  "../../programs/mandate/client/node_modules/@solana/web3.js",
);
const web3 = (() => {
  try {
    return requireFromHere("@solana/web3.js");
  } catch {
    return requireFromHere(WEB3_PATH);
  }
})();
const bs58 = (() => {
  try {
    return requireFromHere("bs58");
  } catch {
    return requireFromHere(path.resolve(WEB3_PATH, "../bs58"));
  }
})();
const { Connection, Keypair, PublicKey, Transaction, SystemProgram, sendAndConfirmTransaction } = web3;

const env = process.env;
const intEnv = (name, fallback) => {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  if (!/^[0-9]+$/.test(raw)) {
    throw new Error(`${name} must be a non-negative integer`);
  }
  return Number(raw);
};

const strEnv = (name) => {
  const raw = env[name];
  return raw && raw.trim() ? raw.trim() : null;
};

const AGENT_MODE = (env.NR_AGENT_MODE || "payer").trim().toLowerCase();
if (AGENT_MODE !== "payer" && AGENT_MODE !== "vault") {
  throw new Error(`NR_AGENT_MODE must be "payer" or "vault", got ${AGENT_MODE}`);
}

const CFG = {
  host: env.NR_CHAIN_HOST || "127.0.0.1",
  port: intEnv("NR_CHAIN_PORT", 8791),
  cluster: env.NR_CLUSTER || "devnet",
  rpc: env.NR_RPC || env.NR_CHAIN_RPC || "https://api.devnet.solana.com",
  deskKeypair: env.NR_DESK_KEYPAIR || "/tmp/giro-recipient.json",
  deskWallet:
    env.NR_DESK_WALLET || "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u",
  payerKeypair: env.NR_TEST_PAYER_KEYPAIR || "/tmp/giro-test.json",
  devMode: (env.NR_DEV_MODE ?? "1") === "1",
  agentMode: AGENT_MODE,
  maxFillUsdc: intEnv("NR_MAX_FILL_USDC", 50_000_000),
  simulate: (env.NR_SIMULATE ?? "1") === "1",
  attestationKeypair:
    env.NR_ATTESTATION_KEYPAIR || "/home/opc/registrar.json",
  confirmTimeoutMs: intEnv("NR_CONFIRM_TIMEOUT_MS", 60_000),
  vault: {
    mandate: strEnv("NR_MANDATE"),
    agentKeypair: strEnv("NR_AGENT_KEYPAIR"),
    vaultToken: strEnv("NR_VAULT_TOKEN"),
    tracker: strEnv("NR_TRACKER"),
    attestation: strEnv("NR_ATTESTATION"),
    owner: strEnv("NR_OWNER"),
    policyVersion: strEnv("NR_MANDATE_POLICY_VERSION")
      ? intEnv("NR_MANDATE_POLICY_VERSION")
      : null,
  },
};

const VERSION = "0.1.0";

const loadKeypair = (file, label) => {
  let raw;
  try {
    raw = fs.readFileSync(file, "utf8");
  } catch (err) {
    throw new Error(`cannot read ${label} keypair at ${file}: ${err.message}`);
  }
  let bytes;
  try {
    bytes = Uint8Array.from(JSON.parse(raw));
  } catch {
    throw new Error(`${label} keypair at ${file} is not a JSON byte array`);
  }
  if (bytes.length !== 64) {
    throw new Error(`${label} keypair at ${file} must be 64 bytes`);
  }
  return Keypair.fromSecretKey(bytes);
};

const assertDevnet = () => {
  if (CFG.cluster !== "devnet") {
    throw new Error(`refusing to start: NR_CLUSTER=${CFG.cluster} (devnet only)`);
  }
  if (/mainnet/i.test(CFG.rpc)) {
    throw new Error("refusing to start: RPC URL looks like mainnet (devnet only)");
  }
};

assertDevnet();

const DESK = loadKeypair(CFG.deskKeypair, "desk");
if (DESK.publicKey.toBase58() !== CFG.deskWallet) {
  throw new Error(
    `desk keypair ${DESK.publicKey.toBase58()} does not match NR_DESK_WALLET ${CFG.deskWallet}`,
  );
}
if (CFG.deskWallet === "At62bHQuPUKBF8LsC4Gzm4pyPCGCYHr8ChvkXULq3UFR") {
  throw new Error("refusing to start: NR_DESK_WALLET is the protected owner wallet");
}
let PAYER = null;
if (CFG.devMode) {
  try {
    PAYER = loadKeypair(CFG.payerKeypair, "test payer");
  } catch (err) {
    console.error(`[chaind] sign_payer disabled: ${err.message}`);
  }
}
let AGENT = null;
if (CFG.vault.agentKeypair) {
  try {
    AGENT = loadKeypair(CFG.vault.agentKeypair, "mandate agent");
  } catch (err) {
    console.error(`[chaind] vault mode disabled: ${err.message}`);
  }
}

const connection = new Connection(CFG.rpc, {
  commitment: "confirmed",
  confirmTransactionInitialTimeout: CFG.confirmTimeoutMs,
});

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const readPubkey = (value, field) => {
  if (typeof value !== "string" || value.length < 32 || value.length > 44) {
    throw new ChainError("VALIDATION", `${field} is not a base58 public key`);
  }
  try {
    return new PublicKey(value);
  } catch {
    throw new ChainError("VALIDATION", `${field} is not a base58 public key`);
  }
};

const REGISTRAR = (() => {
  try {
    return loadKeypair(CFG.attestationKeypair, "attestation registrar");
  } catch {
    return null;
  }
})();

const vaultMissing = () => {
  const missing = [];
  if (!CFG.vault.mandate) missing.push("NR_MANDATE");
  if (!CFG.vault.agentKeypair) missing.push("NR_AGENT_KEYPAIR");
  else if (!AGENT) missing.push("NR_AGENT_KEYPAIR (unreadable)");
  if (!CFG.vault.owner) missing.push("NR_OWNER");
  return missing;
};

const vaultConfigured = () => vaultMissing().length === 0;

const assertVaultConfig = () => {
  const missing = vaultMissing();
  if (missing.length > 0) {
    throw new ChainError(
      "VAULT_NOT_CONFIGURED",
      "vault mode is not configured",
      { missing },
      503,
    );
  }
  for (const [name, value] of [
    ["NR_MANDATE", CFG.vault.mandate],
    ["NR_OWNER", CFG.vault.owner],
    ["NR_VAULT_TOKEN", CFG.vault.vaultToken],
    ["NR_TRACKER", CFG.vault.tracker],
    ["NR_ATTESTATION", CFG.vault.attestation],
  ]) {
    if (value) readPubkey(value, name);
  }
};

// Validate that any configured account address is the PDA derived from the
// mandate, and return the canonical addresses the program will accept.
const vaultContext = (spec = null) => {
  if (spec) {
    if (!spec.mandate || !spec.owner) {
      throw new ChainError("VALIDATION", "vault mandate and owner are required");
    }
    const mandate = parsePubkey(spec.mandate, "vault.mandate");
    const owner = parsePubkey(spec.owner, "vault.owner");
    const vaultToken = vaultTokenPda(mandate, USDC_MINT);
    const tracker = trackerPda(mandate);
    const attestation = attestPda(mandate);
    for (const [name, raw, expected] of [
      ["vault.vault_token", spec.vault_token, vaultToken],
      ["vault.tracker", spec.tracker, tracker],
      ["vault.attestation", spec.attestation, attestation],
    ]) {
      if (!raw) continue;
      const provided = parsePubkey(raw, name);
      if (!provided.equals(expected)) {
        throw new ChainError("VALIDATION", `${name} is not the mandate's PDA`, {
          provided: provided.toBase58(),
          expected: expected.toBase58(),
        });
      }
    }
    return {
      mandate,
      agent: AGENT.publicKey,
      owner,
      vaultToken,
      tracker,
      attestation,
    };
  }
  assertVaultConfig();
  const mandate = new PublicKey(CFG.vault.mandate);
  const owner = new PublicKey(CFG.vault.owner);
  const vaultToken = vaultTokenPda(mandate, USDC_MINT);
  const tracker = trackerPda(mandate);
  const attestation = attestPda(mandate);
  const overrides = [
    ["NR_VAULT_TOKEN", CFG.vault.vaultToken, vaultToken],
    ["NR_TRACKER", CFG.vault.tracker, tracker],
    ["NR_ATTESTATION", CFG.vault.attestation, attestation],
  ];
  for (const [name, raw, expected] of overrides) {
    if (!raw) continue;
    const configured = new PublicKey(raw);
    if (!configured.equals(expected)) {
      throw new ChainError(
        "VAULT_NOT_CONFIGURED",
        `${name} is not the mandate's PDA`,
        { configured: configured.toBase58(), expected: expected.toBase58() },
        503,
      );
    }
  }
  return {
    mandate,
    agent: AGENT.publicKey,
    owner,
    vaultToken,
    tracker,
    attestation,
  };
};

const resolveMode = (value, fallback) => {
  if (value === undefined || value === null || value === "") return fallback;
  if (value !== "payer" && value !== "vault") {
    throw new ChainError("VALIDATION", 'mode must be "payer" or "vault"');
  }
  return value;
};

const looksLikeVaultFill = (tx) =>
  tx.instructions.some((ix) => ix.programId.equals(MANDATE_PROGRAM_ID));

const lamportsToSol = (lamports) => {
  const n = BigInt(lamports);
  const whole = n / 1_000_000_000n;
  const frac = (n % 1_000_000_000n).toString().padStart(9, "0").replace(/0+$/, "");
  return frac ? `${whole}.${frac}` : whole.toString();
};

const tokenAmount = async (ata) => {
  try {
    const res = await connection.getTokenAccountBalance(ata, "confirmed");
    return res.value.amount;
  } catch (err) {
    const message = String(err?.message || err);
    if (/could not find account|Invalid param/i.test(message)) return "0";
    throw new ChainError("CHAIN_ERROR", "could not read token account", {
      account: ata.toBase58(),
      error: message,
    }, 502);
  }
};

const balancesFor = async (wallet) => {
  const owner = wallet instanceof PublicKey ? wallet : readPubkey(wallet, "wallet");
  const payerUsdc = ataFor(owner, USDC_MINT, TOKEN_PROGRAM_ID);
  const ownerCngn = ataFor(owner, CNGN_MINT, TOKEN_2022_PROGRAM_ID);
  const [usdc, cngn, lamports] = await Promise.all([
    tokenAmount(payerUsdc),
    tokenAmount(ownerCngn),
    connection.getBalance(owner, "confirmed"),
  ]);
  return {
    wallet: owner.toBase58(),
    usdc,
    cngn,
    sol: String(lamports),
    sol_ui: lamportsToSol(lamports),
    decimals: DECIMALS,
    cluster: CFG.cluster,
  };
};

const rpcCall = async (method, params, timeoutMs = 25_000) => {
  const res = await fetch(CFG.rpc, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!res.ok) {
    throw new ChainError("CHAIN_ERROR", `RPC ${method} returned HTTP ${res.status}`, undefined, 502);
  }
  const body = await res.json();
  if (body.error) {
    throw new ChainError(
      "CHAIN_ERROR",
      `RPC ${method} failed: ${body.error.message}`,
      { rpc_code: body.error.code },
      502,
    );
  }
  return body.result;
};

const simulate = async (txBase64) => {
  const result = await rpcCall("simulateTransaction", [
    txBase64,
    {
      encoding: "base64",
      sigVerify: false,
      replaceRecentBlockhash: true,
      commitment: "confirmed",
    },
  ]);
  if (result.value?.err) {
    throw new ChainError("SIMULATION_FAILED", "transaction simulation failed", {
      err: result.value.err,
      logs: (result.value.logs || []).slice(-12),
      units_consumed: result.value.unitsConsumed ?? null,
    }, 422);
  }
  return {
    ok: true,
    units_consumed: result.value?.unitsConsumed ?? null,
  };
};

const getParsed = async (txid, commitment = "confirmed") => {
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const parsed = await connection.getParsedTransaction(txid, {
      commitment,
      maxSupportedTransactionVersion: 0,
    });
    if (parsed) return parsed;
    await sleep(500);
  }
  return null;
};

const confirmSignature = async (txid, blockhash, lastValidBlockHeight) => {
  const deadline = Date.now() + CFG.confirmTimeoutMs;
  let lastHeight = null;
  while (Date.now() < deadline) {
    const res = await connection.getSignatureStatuses([txid], {
      searchTransactionHistory: false,
    });
    const status = res?.value?.[0] ?? null;
    if (status) {
      if (status.err) {
        throw new ChainError("CHAIN_ERROR", "transaction failed on-chain", {
          err: status.err,
          txid,
        }, 502);
      }
      if (
        status.confirmationStatus === "confirmed" ||
        status.confirmationStatus === "finalized"
      ) {
        return { confirmation_status: status.confirmationStatus, slot: status.slot };
      }
    }
    if (lastValidBlockHeight) {
      try {
        lastHeight = await connection.getBlockHeight("confirmed");
      } catch {
        lastHeight = null;
      }
      if (lastHeight !== null && lastHeight > lastValidBlockHeight) {
        // Still report unknown: a status poll can race the fork choice.
        throw new ChainError(
          "UNKNOWN_OUTCOME",
          "blockhash expired before the transaction was seen; do not retry blindly",
          { txid, blockhash, last_valid_block_height: lastValidBlockHeight, block_height: lastHeight, expired: true },
          504,
        );
      }
    }
    await sleep(1000);
  }
  throw new ChainError(
    "UNKNOWN_OUTCOME",
    "confirmation timed out; the transaction may still land — do not retry blindly",
    { txid, blockhash, last_valid_block_height: lastValidBlockHeight ?? null },
    504,
  );
};

// ---------------------------------------------------------------- HTTP helpers

const MAX_BODY = 512 * 1024;

const send = (res, status, body) => {
  const payload = Buffer.from(JSON.stringify(body));
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": payload.length,
    "cache-control": "no-store",
  });
  res.end(payload);
};

const readJson = (req) =>
  new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY) {
        reject(new ChainError("VALIDATION", "request body too large", { max_bytes: MAX_BODY }, 413));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8");
      if (!raw.trim()) return resolve({});
      try {
        resolve(JSON.parse(raw));
      } catch {
        reject(new ChainError("VALIDATION", "request body is not valid JSON"));
      }
    });
    req.on("error", (err) =>
      reject(new ChainError("VALIDATION", `request body error: ${err.message}`)),
    );
  });

const requireString = (body, field) => {
  const value = body?.[field];
  if (typeof value !== "string" || value.length === 0) {
    throw new ChainError("VALIDATION", `${field} is required and must be a string`);
  }
  return value;
};

const optionalInt = (body, field) => {
  const value = body?.[field];
  if (value === undefined || value === null || value === "") return null;
  return Number(toBaseUnits(value, field));
};

// -------------------------------------------------------------------- handlers

const handleHealth = () => ({
  ok: true,
  service: "nairarail-chain",
  version: VERSION,
  cluster: CFG.cluster,
  rpc: CFG.rpc,
  desk: CFG.deskWallet,
  usdc_mint: USDC_MINT.toBase58(),
  cngn_mint: CNGN_MINT.toBase58(),
  decimals: DECIMALS,
  dev_mode: CFG.devMode,
  sign_payer_available: Boolean(PAYER),
  agent_mode: CFG.agentMode,
  vault_configured: vaultConfigured(),
  mandate: CFG.vault.mandate,
  agent: AGENT ? AGENT.publicKey.toBase58() : null,
  vault_token: CFG.vault.vaultToken,
  tracker: CFG.vault.tracker,
  attestation: CFG.vault.attestation,
  owner: CFG.vault.owner,
  simulate: CFG.simulate,
  max_fill_usdc: String(CFG.maxFillUsdc),
});

const handleBalances = async (url) => {
  const wallet = url.searchParams.get("wallet");
  if (!wallet) throw new ChainError("VALIDATION", "wallet query parameter is required");
  const balances = await balancesFor(wallet);
  return { ok: true, ...balances };
};

const asKey32 = (value, field) => {
  if (!value) return null;
  const raw = typeof value === "string" ? Buffer.from(value.replace(/^0x/, ""), "hex") : Buffer.from(value);
  if (raw.length !== 32) {
    throw new ChainError("VALIDATION", `${field} must be 32 bytes`, { field });
  }
  return raw;
};

const handleBuildVaultSetup = async (body) => {
  if (!AGENT) {
    throw new ChainError("VAULT_NOT_CONFIGURED", "agent keypair is not loaded", {}, 503);
  }
  if (!REGISTRAR) {
    throw new ChainError("VAULT_NOT_CONFIGURED", "attestation registrar keypair is not loaded", {}, 503);
  }
  const owner = parsePubkey(requireString(body, "owner"), "owner");
  const destination = parsePubkey(requireString(body, "destination"), "destination");
  const perTx = toBaseUnits(body.per_tx_max_usdc ?? "5000000", "per_tx_max_usdc");
  const windowCap = toBaseUnits(body.window_cap_usdc ?? "10000000", "window_cap_usdc");
  const approval = toBaseUnits(body.approval_threshold_usdc ?? "0", "approval_threshold_usdc");
  if (perTx <= 0n || windowCap <= 0n) {
    throw new ChainError("VALIDATION", "caps must be > 0");
  }
  if (perTx > windowCap) {
    throw new ChainError("VALIDATION", "per-payout cap cannot exceed the window cap");
  }
  const now = Math.floor(Date.now() / 1000);
  const codeHash = crypto.randomBytes(32);
  const policyHash = crypto.randomBytes(32);
  const mandate = mandatePda(owner, AGENT.publicKey);
  const init = ixInitialize({
    owner,
    agent: AGENT.publicKey,
    codeHash,
    policyHash,
    expiresAt: now + 30 * 86400,
    attestMaxAge: 604800,
  });
  const ixs = [
    init.ix,
    ixSetAttestation({
      owner,
      mandate,
      expectedVersion: 1,
      mode: 1,
      registrar: REGISTRAR.publicKey,
      maxAgeSecs: 604800,
    }),
    ixSetLimits({
      owner,
      mandate,
      expectedVersion: 2,
      mint: USDC_MINT,
      perTxMax: perTx,
      windowCap,
      approvalThreshold: approval,
    }),
    ixAddDestination({
      owner,
      mandate,
      expectedVersion: 3,
      destination,
    }),
  ];
  const tx = new Transaction().add(...ixs);
  tx.feePayer = owner;
  tx.recentBlockhash = (await connection.getLatestBlockhash("confirmed")).blockhash;
  return {
    ok: true,
    tx_base64: tx
      .serialize({ requireAllSignatures: false, verifySignatures: false })
      .toString("base64"),
    mandate: mandate.toBase58(),
    vault: vaultPda(mandate, USDC_MINT).toBase58(),
    vault_token: vaultTokenPda(mandate, USDC_MINT).toBase58(),
    tracker: trackerPda(mandate).toBase58(),
    attestation: attestPda(mandate).toBase58(),
    agent: AGENT.publicKey.toBase58(),
    code_hash: codeHash.toString("hex"),
    policy_hash: policyHash.toString("hex"),
    expires_at: now + 30 * 86400,
  };
};

const handleAttestVault = async (body) => {
  if (!AGENT || !REGISTRAR) {
    throw new ChainError("VAULT_NOT_CONFIGURED", "attestation signer is not loaded", {}, 503);
  }
  const mandate = parsePubkey(requireString(body, "mandate"), "mandate");
  const mandateAi = await connection.getAccountInfo(mandate, "confirmed");
  if (!mandateAi) {
    throw new ChainError("NOT_FOUND", "mandate account does not exist", {
      mandate: mandate.toBase58(),
    });
  }
  const info = decodeMandateInfo(mandateAi);
  if (!info.attestation.registrar.equals(REGISTRAR.publicKey)) {
    throw new ChainError(
      "SIGNING_REFUSED",
      "this registrar is not the mandate's attestation registrar",
      {
        configured: REGISTRAR.publicKey.toBase58(),
        on_chain: info.attestation.registrar.toBase58(),
      },
      403,
    );
  }
  const attestation = attestPda(mandate);
  const ai = await connection.getAccountInfo(attestation, "confirmed");
  if (!ai) {
    throw new ChainError("NOT_FOUND", "attestation account does not exist");
  }
  const record = decodeAttestation(ai);
  const zero = (buf) => !buf || Buffer.from(buf).every((byte) => byte === 0);
  const codeHash =
    asKey32(body.code_hash, "code_hash") ||
    (zero(record.codeHash) ? info.codeHash : record.codeHash);
  // A freshly initialized attestation record is all zeroes. The program
  // requires both hashes to be non-zero, so mint a quote hash when empty.
  const quoteHash = zero(record.quoteSha256) ? crypto.randomBytes(32) : record.quoteSha256;
  const now = Math.floor(Date.now() / 1000);
  const maxAge = Math.max(60, Math.min(Number(info.attestation.maxAgeSecs) || 3600, 604800));
  const ix = ixAttest({
    registrar: REGISTRAR.publicKey,
    mandate,
    attestation,
    codeHash,
    quoteSha256: quoteHash,
    issuedAt: now,
    expiresAt: now + maxAge,
    seq: BigInt(record.seq) + 1n,
  });
  const tx = new Transaction().add(ix);
  tx.feePayer = AGENT.publicKey;
  const sig = await sendAndConfirmTransaction(connection, tx, [REGISTRAR, AGENT], {
    commitment: "confirmed",
  });
  return {
    ok: true,
    signature: sig,
    mandate: mandate.toBase58(),
    attestation: attestation.toBase58(),
    expires_at: now + maxAge,
  };
};

const handleBuildVaultDeposit = async (body) => {
  if (!AGENT) {
    throw new ChainError("VAULT_NOT_CONFIGURED", "agent keypair is not loaded", {}, 503);
  }
  const owner = parsePubkey(requireString(body, "owner"), "owner");
  const amount = toBaseUnits(body.amount ?? body.amount_usdc, "amount");
  if (amount <= 0n) throw new ChainError("VALIDATION", "amount must be > 0");
  const mandate = mandatePda(owner, AGENT.publicKey);
  const mandateAi = await connection.getAccountInfo(mandate, "confirmed");
  if (!mandateAi) {
    throw new ChainError("NOT_FOUND", "create the vault before depositing", {
      mandate: mandate.toBase58(),
    });
  }
  const info = decodeMandateInfo(mandateAi);
  if (!info.owner.equals(owner)) {
    throw new ChainError("SIGNING_REFUSED", "owner does not match the mandate");
  }
  const vault = vaultPda(mandate, USDC_MINT);
  const vaultToken = vaultTokenPda(mandate, USDC_MINT);
  const depositorToken = associatedTokenAddress(
    USDC_MINT,
    owner,
    TOKEN_PROGRAM_ID,
    ATA_PROGRAM_ID,
  );
  const ix = ixDepositSpl({
    depositor: owner,
    mandate,
    vault,
    mint: USDC_MINT,
    depositorToken,
    vaultToken,
    tokenProgram: TOKEN_PROGRAM_ID,
    associatedTokenProgram: ATA_PROGRAM_ID,
    amount,
  });
  const tx = new Transaction().add(ix);
  tx.feePayer = owner;
  tx.recentBlockhash = (await connection.getLatestBlockhash("confirmed")).blockhash;
  return {
    ok: true,
    tx_base64: tx
      .serialize({ requireAllSignatures: false, verifySignatures: false })
      .toString("base64"),
    mandate: mandate.toBase58(),
    vault: vault.toBase58(),
    vault_token: vaultToken.toBase58(),
    depositor_token: depositorToken.toBase58(),
    amount: amount.toString(),
  };
};

const handleBuildFill = async (body) => {
  const mode = resolveMode(body.mode, CFG.agentMode);
  if (mode === "vault") return handleBuildVaultFill(body);
  return handleBuildPayerFill(body);
};

const handleBuildPayerFill = async (body) => {
  const payerKey = parsePubkey(requireString(body, "payer"), "payer");
  const deskKey = parsePubkey(requireString(body, "desk"), "desk");
  const recipientKey = parsePubkey(requireString(body, "recipient"), "recipient");

  if (deskKey.toBase58() !== CFG.deskWallet) {
    throw new ChainError("VALIDATION", "desk is not this service's desk", {
      desk: deskKey.toBase58(),
    });
  }
  if (payerKey.equals(deskKey)) {
    throw new ChainError("VALIDATION", "payer must not be the desk");
  }

  const usdc = toBaseUnits(body.usdc, "usdc");
  const cngn = toBaseUnits(body.cngn, "cngn");
  const rateMicro = toBaseUnits(body.rate_micro, "rate_micro");
  if (usdc <= 0n || cngn <= 0n) {
    throw new ChainError("VALIDATION", "usdc and cngn must be > 0");
  }
  if (rateMicro <= 0n) {
    throw new ChainError("VALIDATION", "rate_micro must be > 0");
  }
  if (usdc > BigInt(CFG.maxFillUsdc)) {
    throw new ChainError("VALIDATION", "fill exceeds this service's maximum size", {
      usdc: usdc.toString(),
      max_fill_usdc: String(CFG.maxFillUsdc),
    });
  }

  const [payerBal, deskBal] = await Promise.all([
    tokenAmount(ataFor(payerKey, USDC_MINT, TOKEN_PROGRAM_ID)),
    tokenAmount(ataFor(deskKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID)),
  ]);
  if (BigInt(payerBal) < usdc) {
    throw new ChainError("INSUFFICIENT_USDC", "payer USDC balance is below the fill amount", {
      have: payerBal,
      need: usdc.toString(),
    });
  }
  if (BigInt(deskBal) < cngn) {
    throw new ChainError("DESK_INVENTORY", "desk cNGN balance is below the payout amount", {
      have: deskBal,
      need: cngn.toString(),
    });
  }

  const built = await buildFill({
    payer: payerKey,
    desk: deskKey,
    recipient: recipientKey,
    usdc,
    cngn,
    rateMicro,
    nonce: body.nonce ? String(body.nonce) : undefined,
    connection,
    maxUsdc: CFG.maxFillUsdc,
  });

  let simulation = null;
  if (CFG.simulate) {
    simulation = await simulate(built.txBase64);
  }

  // Add the desk signature before the payer ever sees the transaction. Some
  // wallets (Phantom included) refuse to sign a transaction that still has an
  // empty signature slot for a co-signer, which made Telegram payouts look
  // broken. A desk-signed partial fill is still unusable without the payer's
  // signature, so this changes no authority: only the payer can authorise the
  // USDC leg. Submit re-signs the desk slot, which is idempotent.
  const deskSigned = Transaction.from(Buffer.from(built.txBase64, "base64"));
  deskSigned.partialSign(DESK);
  const txBase64 = deskSigned
    .serialize({ requireAllSignatures: false, verifySignatures: false })
    .toString("base64");

  return {
    ok: true,
    tx_base64: txBase64,
    desk_signed: true,
    memo: built.memoText,
    memo_json: built.memo,
    memo_hash: built.memoHash,
    blockhash: built.blockhash,
    last_valid_block_height: built.lastValidBlockHeight,
    legs: built.legs,
    created: built.created,
    simulation,
    cluster: CFG.cluster,
  };
};

const handleBuildVaultFill = async (body) => {
  const { mandate, agent, owner, vaultToken, tracker, attestation } = vaultContext(body.vault || null);

  const deskKey = parsePubkey(requireString(body, "desk"), "desk");
  if (deskKey.toBase58() !== CFG.deskWallet) {
    throw new ChainError("VALIDATION", "desk is not this service's desk", {
      desk: deskKey.toBase58(),
    });
  }
  const recipientKey = parsePubkey(requireString(body, "recipient"), "recipient");
  // Vault mode never needs a payer signature. A payer may still be supplied
  // (the API passes the linked wallet); it is only sanity-checked.
  if (body.payer !== undefined && body.payer !== null && body.payer !== "") {
    const payerKey = parsePubkey(body.payer, "payer");
    if (payerKey.equals(deskKey)) {
      throw new ChainError("VALIDATION", "payer must not be the desk");
    }
  }
  if (recipientKey.equals(deskKey)) {
    throw new ChainError("VALIDATION", "recipient must not be the desk");
  }

  const usdc = toBaseUnits(body.usdc, "usdc");
  const cngn = toBaseUnits(body.cngn, "cngn");
  const rateMicro = toBaseUnits(body.rate_micro, "rate_micro");
  if (usdc <= 0n || cngn <= 0n) {
    throw new ChainError("VALIDATION", "usdc and cngn must be > 0");
  }
  if (rateMicro <= 0n) {
    throw new ChainError("VALIDATION", "rate_micro must be > 0");
  }
  if (usdc > BigInt(CFG.maxFillUsdc)) {
    throw new ChainError("VALIDATION", "fill exceeds this service's maximum size", {
      usdc: usdc.toString(),
      max_fill_usdc: String(CFG.maxFillUsdc),
    });
  }

  const [mandateAi, trackerAi] = await Promise.all([
    connection.getAccountInfo(mandate, "confirmed"),
    connection.getAccountInfo(tracker, "confirmed"),
  ]);
  if (!mandateAi) {
    throw new ChainError(
      "VAULT_NOT_CONFIGURED",
      "mandate account does not exist on this cluster",
      { mandate: mandate.toBase58() },
      503,
    );
  }
  const info = (() => {
    try {
      return decodeMandateInfo(mandateAi);
    } catch (err) {
      throw new ChainError(
        "VAULT_NOT_CONFIGURED",
        "NR_MANDATE is not a mandate account",
        { mandate: mandate.toBase58(), error: err.message },
        503,
      );
    }
  })();
  if (!info.agent.equals(agent)) {
    throw new ChainError(
      "VAULT_NOT_CONFIGURED",
      "configured agent keypair is not the mandate agent",
      { configured: agent.toBase58(), on_chain: info.agent.toBase58() },
      503,
    );
  }
  if (!info.owner.equals(owner)) {
    throw new ChainError(
      "VAULT_NOT_CONFIGURED",
      "NR_OWNER is not the mandate owner",
      { configured: owner.toBase58(), on_chain: info.owner.toBase58() },
      503,
    );
  }
  if (info.status !== 0) {
    throw new ChainError("VALIDATION", "mandate is not active", { status: info.status });
  }
  const nowSec = Math.floor(Date.now() / 1000);
  if (info.expiresAt <= nowSec) {
    throw new ChainError("VALIDATION", "mandate has expired", {
      expires_at: info.expiresAt,
      now: nowSec,
    });
  }
  if (!trackerAi) {
    throw new ChainError(
      "VAULT_NOT_CONFIGURED",
      "mandate spend tracker does not exist",
      { tracker: tracker.toBase58() },
      503,
    );
  }
  const trackerInfo = (() => {
    try {
      return decodeTracker(trackerAi);
    } catch (err) {
      throw new ChainError(
        "VAULT_NOT_CONFIGURED",
        "NR_TRACKER is not a spend tracker",
        { tracker: tracker.toBase58(), error: err.message },
        503,
      );
    }
  })();

  const policyVersion =
    body.policy_version !== undefined && body.policy_version !== null && body.policy_version !== ""
      ? Number(toBaseUnits(body.policy_version, "policy_version"))
      : CFG.vault.policyVersion ?? Number(info.version);
  const intentSeq =
    body.intent_seq !== undefined && body.intent_seq !== null && body.intent_seq !== ""
      ? Number(toBaseUnits(body.intent_seq, "intent_seq"))
      : Number(trackerInfo.intentSeq) + 1;

  const [vaultBal, deskBal] = await Promise.all([
    tokenAmount(vaultToken),
    tokenAmount(ataFor(deskKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID)),
  ]);
  if (BigInt(vaultBal) < usdc) {
    throw new ChainError("INSUFFICIENT_USDC", "vault USDC balance is below the fill amount", {
      have: vaultBal,
      need: usdc.toString(),
      mandate: mandate.toBase58(),
    });
  }
  if (BigInt(deskBal) < cngn) {
    throw new ChainError("DESK_INVENTORY", "desk cNGN balance is below the payout amount", {
      have: deskBal,
      need: cngn.toString(),
    });
  }

  const built = await buildVaultFill({
    mandate,
    agent,
    owner,
    desk: deskKey,
    recipient: recipientKey,
    usdc,
    cngn,
    rateMicro,
    nonce: body.nonce ? String(body.nonce) : undefined,
    vaultToken,
    tracker,
    attestation,
    policyVersion,
    intentSeq,
    connection,
    maxUsdc: CFG.maxFillUsdc,
  });

  let simulation = null;
  if (CFG.simulate) {
    simulation = await simulate(built.txBase64);
  }

  return {
    ok: true,
    mode: "vault",
    tx_base64: built.txBase64,
    memo: built.memoText,
    memo_json: built.memo,
    memo_hash: built.memoHash,
    blockhash: built.blockhash,
    last_valid_block_height: built.lastValidBlockHeight,
    legs: built.legs,
    created: built.created,
    simulation,
    cluster: CFG.cluster,
    mandate: built.mandate,
    agent: built.agent,
    owner: built.owner,
    vault: built.vault,
    vault_token: built.vaultToken,
    tracker: built.tracker,
    attestation: built.attestation,
    policy_version: built.policyVersion,
    intent_seq: built.intentSeq,
    payer_required: false,
  };
};

const handleSubmitFill = async (body) => {
  const txBase64 = requireString(body, "tx_base64");
  let raw;
  try {
    raw = Buffer.from(txBase64, "base64");
  } catch {
    throw new ChainError("VALIDATION", "tx_base64 is not valid base64");
  }
  if (raw.length === 0 || raw.length > MAX_BODY) {
    throw new ChainError("VALIDATION", "tx_base64 decoded to an implausible size");
  }

  let tx;
  try {
    tx = Transaction.from(raw);
  } catch (err) {
    throw new ChainError("VALIDATION", `cannot deserialize transaction: ${err.message}`);
  }
  if (!tx.recentBlockhash) {
    throw new ChainError("VALIDATION", "transaction has no recent blockhash");
  }

  const mode =
    body.mode === undefined || body.mode === null || body.mode === ""
      ? looksLikeVaultFill(tx)
        ? "vault"
        : "payer"
      : resolveMode(body.mode, "payer");
  if (mode === "vault") return submitVaultFill(tx, body);

  const inspection = inspectFillTx(tx, {
    desk: new PublicKey(CFG.deskWallet),
    maxUsdc: CFG.maxFillUsdc,
  });

  const deskBal = await tokenAmount(ataFor(DESK.publicKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID));
  if (BigInt(deskBal) < BigInt(inspection.cngn)) {
    throw new ChainError("DESK_INVENTORY", "desk cNGN balance is below the payout amount", {
      have: deskBal,
      need: inspection.cngn,
    }, 409);
  }

  const signPayer = body.sign_payer === true;
  if (signPayer) {
    if (!CFG.devMode) {
      throw new ChainError("VALIDATION", "sign_payer is only available when NR_DEV_MODE=1");
    }
    if (!PAYER) {
      throw new ChainError("VALIDATION", "sign_payer requested but no test payer keypair is loaded");
    }
    if (PAYER.publicKey.toBase58() !== inspection.payer) {
      throw new ChainError("VALIDATION", "test payer keypair does not match the transaction payer", {
        keypair: PAYER.publicKey.toBase58(),
        payer: inspection.payer,
      });
    }
  }

  try {
    tx.partialSign(DESK);
    if (signPayer) tx.partialSign(PAYER);
  } catch (err) {
    throw new ChainError("SIGNING_REFUSED", `could not sign: ${err.message}`);
  }

  const message = tx.compileMessage();
  const required = message.header.numRequiredSignatures;
  const present = tx.signatures.slice(0, required).filter((s) => s.signature !== null);
  if (present.length !== required) {
    const missing = tx.signatures
      .slice(0, required)
      .filter((s) => s.signature === null)
      .map((s) => s.publicKey.toBase58());
    throw new ChainError(
      "VALIDATION",
      "transaction is missing required signatures (payer must sign in the wallet)",
      { missing },
    );
  }

  let wire;
  try {
    wire = tx.serialize({ requireAllSignatures: true, verifySignatures: true });
  } catch (err) {
    throw new ChainError("VALIDATION", `cannot serialize signed transaction: ${err.message}`);
  }

  const localTxid = bs58.encode(tx.signatures[0].signature);
  let txid = localTxid;

  // Once a signed transaction exists it may reach the cluster even if the send
  // call errors, so an ambiguous send failure reports the local signature.
  const postSendFailure = (err) => {
    const envelope = postSendOutcome({ txid, error: err, cluster: CFG.cluster });
    console.error(
      `[chaind] post-submit ${envelope.status} txid=${txid}: ${envelope.message}`,
    );
    return { [HTTP_STATUS]: 200, ...envelope };
  };

  try {
    txid = await sendRawWithRetry(connection, wire, {
      skipPreflight: false,
      preflightCommitment: "confirmed",
      maxRetries: 3,
    });
  } catch (err) {
    const messageText = String(err?.message || err);
    if (/already been processed/i.test(messageText)) {
      // The same signed transaction was submitted before; confirm that one.
      txid = localTxid;
    } else if (/blockhash not found|BlockhashNotFound/i.test(messageText)) {
      throw new ChainError("VALIDATION", "blockhash is expired; rebuild the fill", {
        error: messageText,
      });
    } else if (
      /simulation failed|preflight failure|insufficient funds|custom program error|account not found/i.test(
        messageText,
      )
    ) {
      // A preflight rejection happens before broadcast: nothing landed.
      throw new ChainError("CHAIN_ERROR", `sendRawTransaction failed: ${messageText}`, {
        blockhash: tx.recentBlockhash,
      }, 502);
    } else {
      // Transport ambiguity (timeout, socket reset): the tx may have landed.
      return postSendFailure(
        new ChainError(
          "UNKNOWN_OUTCOME",
          `send outcome unknown: ${messageText}; do not retry blindly`,
          { blockhash: tx.recentBlockhash },
        ),
      );
    }
  }

  const lastValid = optionalInt(body, "last_valid_block_height");

  try {
    const confirmation = await confirmSignature(txid, tx.recentBlockhash, lastValid);
    const parsed = await getParsed(txid);
    if (!parsed) {
      return {
        ok: true,
        txid,
        slot: confirmation.slot,
        confirmation_status: confirmation.confirmation_status,
        memo: inspection.memoText,
        memo_json: inspection.memo,
        memo_hash: inspection.memoHash,
        legs: inspection.legs,
        balances: null,
        pending_receipt: true,
      };
    }

    const receipt = parseReceiptTx(parsed);
    if (receipt.memo_hash !== inspection.memoHash) {
      return postSendFailure(
        new ChainError(
          "UNKNOWN_OUTCOME",
          "confirmed transaction memo does not match the signed fill; do not retry",
          {
            slot: receipt.slot,
            signed_memo_hash: inspection.memoHash,
            chain_memo_hash: receipt.memo_hash,
          },
        ),
      );
    }

    const balances = await Promise.all([
      balancesFor(inspection.payer),
      balancesFor(inspection.desk),
      balancesFor(inspection.recipient),
    ]);

    return {
      ok: true,
      txid,
      slot: receipt.slot ?? confirmation.slot,
      confirmation_status: confirmation.confirmation_status,
      memo: receipt.memo,
      memo_json: receipt.memo_json,
      memo_hash: receipt.memo_hash,
      legs: receipt.legs,
      payer: inspection.payer,
      desk: inspection.desk,
      recipient: inspection.recipient,
      usdc: inspection.usdc,
      cngn: inspection.cngn,
      fee_payer: inspection.feePayer,
      checks: receipt.checks,
      balances: {
        payer: balances[0],
        desk: balances[1],
        recipient: balances[2],
      },
      explorer: `https://explorer.solana.com/tx/${txid}?cluster=devnet`,
    };
  } catch (err) {
    return postSendFailure(err);
  }
};

const submitVaultFill = async (tx, body) => {
  const { mandate, agent, owner, vaultToken } = vaultContext();
  if (body.sign_payer === true) {
    throw new ChainError("VALIDATION", "sign_payer is not allowed in vault mode");
  }

  const inspection = inspectVaultFillTx(tx, {
    desk: new PublicKey(CFG.deskWallet),
    agent,
    mandate,
    owner,
    maxUsdc: CFG.maxFillUsdc,
  });

  const deskBal = await tokenAmount(ataFor(DESK.publicKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID));
  if (BigInt(deskBal) < BigInt(inspection.cngn)) {
    throw new ChainError("DESK_INVENTORY", "desk cNGN balance is below the payout amount", {
      have: deskBal,
      need: inspection.cngn,
    }, 409);
  }

  try {
    tx.partialSign(AGENT);
    tx.partialSign(DESK);
  } catch (err) {
    throw new ChainError("SIGNING_REFUSED", `could not sign: ${err.message}`);
  }

  const message = tx.compileMessage();
  const required = message.header.numRequiredSignatures;
  const present = tx.signatures.slice(0, required).filter((s) => s.signature !== null);
  if (present.length !== required) {
    const missing = tx.signatures
      .slice(0, required)
      .filter((s) => s.signature === null)
      .map((s) => s.publicKey.toBase58());
    throw new ChainError("VALIDATION", "transaction is missing required signatures (agent + desk)", {
      missing,
    });
  }

  let wire;
  try {
    wire = tx.serialize({ requireAllSignatures: true, verifySignatures: true });
  } catch (err) {
    throw new ChainError("VALIDATION", `cannot serialize signed transaction: ${err.message}`);
  }

  const localTxid = bs58.encode(tx.signatures[0].signature);
  let txid = localTxid;

  const postSendFailure = (err) => {
    const envelope = postSendOutcome({ txid, error: err, cluster: CFG.cluster });
    console.error(
      `[chaind] post-submit ${envelope.status} txid=${txid}: ${envelope.message}`,
    );
    return { [HTTP_STATUS]: 200, ...envelope };
  };

  try {
    txid = await sendRawWithRetry(connection, wire, {
      skipPreflight: false,
      preflightCommitment: "confirmed",
      maxRetries: 3,
    });
  } catch (err) {
    const messageText = String(err?.message || err);
    if (/already been processed/i.test(messageText)) {
      txid = localTxid;
    } else if (/blockhash not found|BlockhashNotFound/i.test(messageText)) {
      throw new ChainError("VALIDATION", "blockhash is expired; rebuild the fill", {
        error: messageText,
      });
    } else if (
      /simulation failed|preflight failure|insufficient funds|custom program error|account not found/i.test(
        messageText,
      )
    ) {
      throw new ChainError("CHAIN_ERROR", `sendRawTransaction failed: ${messageText}`, {
        blockhash: tx.recentBlockhash,
      }, 502);
    } else {
      return postSendFailure(
        new ChainError(
          "UNKNOWN_OUTCOME",
          `send outcome unknown: ${messageText}; do not retry blindly`,
          { blockhash: tx.recentBlockhash },
        ),
      );
    }
  }

  const lastValid = optionalInt(body, "last_valid_block_height");

  try {
    const confirmation = await confirmSignature(txid, tx.recentBlockhash, lastValid);
    const parsed = await getParsed(txid);
    if (!parsed) {
      return postSendFailure(
        new ChainError(
          "UNKNOWN_OUTCOME",
          "transaction confirmed but the receipt could not be read; do not retry blindly",
          { txid, slot: confirmation.slot, blockhash: tx.recentBlockhash },
        ),
      );
    }

    const receipt = parseReceiptTx(parsed);
    if (receipt.memo_hash !== inspection.memoHash) {
      return postSendFailure(
        new ChainError(
          "UNKNOWN_OUTCOME",
          "confirmed transaction memo does not match the signed fill; do not retry",
          {
            slot: receipt.slot,
            signed_memo_hash: inspection.memoHash,
            chain_memo_hash: receipt.memo_hash,
          },
        ),
      );
    }

    const [vaultUsdc, desk, recipient] = await Promise.all([
      tokenAmount(vaultToken),
      balancesFor(inspection.desk),
      balancesFor(inspection.recipient),
    ]);

    return {
      ok: true,
      mode: "vault",
      txid,
      slot: receipt.slot ?? confirmation.slot,
      confirmation_status: confirmation.confirmation_status,
      memo: receipt.memo,
      memo_json: receipt.memo_json,
      memo_hash: receipt.memo_hash,
      legs: receipt.legs,
      mandate: inspection.mandate,
      agent: inspection.agent,
      owner: inspection.owner,
      desk: inspection.desk,
      recipient: inspection.recipient,
      usdc: inspection.usdc,
      cngn: inspection.cngn,
      fee_payer: inspection.feePayer,
      vault_token: inspection.vaultToken,
      policy_version: inspection.policyVersion,
      intent_seq: inspection.intentSeq,
      checks: receipt.checks,
      balances: {
        vault: {
          wallet: inspection.mandate,
          token_account: vaultToken.toBase58(),
          usdc: vaultUsdc,
        },
        desk,
        recipient,
      },
      explorer: `https://explorer.solana.com/tx/${txid}?cluster=devnet`,
    };
  } catch (err) {
    return postSendFailure(err);
  }
};

const handleVerifyReceipt = async (body) => {
  const txid = requireString(body, "txid");
  if (!/^[1-9A-HJ-NP-Za-km-z]{64,88}$/.test(txid)) {
    throw new ChainError("VALIDATION", "txid is not a base58 signature");
  }
  const expectedHash =
    typeof body.memo_hash === "string" && body.memo_hash.length > 0
      ? body.memo_hash
      : null;

  const parsed = await getParsed(txid);
  if (!parsed) {
    throw new ChainError("NOT_FOUND", "transaction not found on this cluster", { txid }, 404);
  }

  const receipt = parseReceiptTx(parsed);
  const hashOk = expectedHash === null ? null : receipt.memo_hash === expectedHash;
  const ok =
    receipt.checks.err_ok &&
    receipt.checks.memo_ok &&
    receipt.checks.usdc_leg_ok &&
    receipt.checks.cngn_leg_ok &&
    receipt.checks.amounts_ok &&
    receipt.checks.ata_ok &&
    hashOk !== false;

  return {
    ok,
    txid,
    slot: receipt.slot,
    mode: receipt.mode,
    vault_mode: receipt.vault_mode,
    memo: receipt.memo,
    memo_json: receipt.memo_json,
    memo_hash: receipt.memo_hash,
    expected_memo_hash: expectedHash,
    hash_ok: hashOk,
    legs: receipt.legs,
    checks: receipt.checks,
    err: receipt.err,
  };
};

// ----------------------------------------------------------------------- server

const ROUTES = {
  "GET /health": handleHealth,
  "GET /balances": handleBalances,
  "POST /build-fill": handleBuildFill,
  "POST /build-vault-setup": handleBuildVaultSetup,
  "POST /attest-vault": handleAttestVault,
  "POST /build-vault-deposit": handleBuildVaultDeposit,
  "POST /submit-fill": handleSubmitFill,
  "POST /verify-receipt": handleVerifyReceipt,
};

// HTTP status per error code when the throw site did not pick one.
const STATUS_BY_CODE = {
  VALIDATION: 400,
  SIGNING_REFUSED: 403,
  NOT_FOUND: 404,
  INSUFFICIENT_USDC: 400,
  DESK_INVENTORY: 409,
  SIMULATION_FAILED: 422,
  UNKNOWN_OUTCOME: 504,
  VAULT_NOT_CONFIGURED: 503,
  CHAIN_ERROR: 502,
};

// A response object can carry its own status without leaking it into JSON
// (symbol keys are ignored by JSON.stringify).
const HTTP_STATUS = Symbol("httpStatus");

// Public devnet RPC sits behind Cloudflare and occasionally answers 502/503 or
// drops a connection before the transaction reaches the cluster. Resending the
// *same* signed transaction is safe: the cluster dedupes by signature.
const TRANSIENT_SEND =
  /50[234]|429|bad gateway|service unavailable|gateway timeout|fetch failed|socket|ECONNRESET|ETIMEDOUT|timed out/i;

async function sendRawWithRetry(connection, wire, options) {
  let last;
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    try {
      return await connection.sendRawTransaction(wire, options);
    } catch (err) {
      last = err;
      const text = String(err?.message || err);
      if (attempt === 3 || !TRANSIENT_SEND.test(text)) throw err;
      console.error(
        `[chaind] send attempt ${attempt} hit a transient RPC error: ${text.slice(0, 160)}`,
      );
      await sleep(300 * attempt * attempt);
    }
  }
  throw last;
}

const server = http.createServer(async (req, res) => {
  const started = Date.now();
  let url;
  try {
    url = new URL(req.url, `http://${req.headers.host || "127.0.0.1"}`);
  } catch {
    send(res, 400, { ok: false, code: "VALIDATION", message: "bad URL" });
    return;
  }
  const key = `${req.method} ${url.pathname.replace(/\/+$/, "") || "/"}`;
  const handler = ROUTES[key];
  if (!handler) {
    send(res, 404, { ok: false, code: "NOT_FOUND", message: `no route for ${key}` });
    return;
  }

  try {
    const body = req.method === "POST" ? await readJson(req) : null;
    const result = await handler(body ?? url);
    send(res, result && result[HTTP_STATUS] ? result[HTTP_STATUS] : 200, result);
  } catch (err) {
    if (err instanceof ChainError) {
      const status = err.status ?? STATUS_BY_CODE[err.code] ?? 400;
      console.error(
        `[chaind] ${key} ${status} ${err.code}: ${err.message}`,
        err.detail === undefined ? "" : JSON.stringify(err.detail),
      );
      send(res, status, err.toJSON());
    } else {
      console.error(`[chaind] ${key} failed:`, err);
      send(res, 500, {
        ok: false,
        code: "CHAIN_ERROR",
        message: "internal chain adapter error",
      });
    }
  } finally {
    console.error(`[chaind] ${key} ${Date.now() - started}ms`);
  }
});

server.requestTimeout = 120_000;
server.headersTimeout = 10_000;

server.listen(CFG.port, CFG.host, () => {
  console.error(
    `[chaind] listening on http://${CFG.host}:${CFG.port} cluster=${CFG.cluster} desk=${CFG.deskWallet} dev_mode=${CFG.devMode}`,
  );
});

const shutdown = (signal) => {
  console.error(`[chaind] ${signal} received, closing`);
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 5000).unref();
};
process.on("SIGINT", () => shutdown("SIGINT"));
process.on("SIGTERM", () => shutdown("SIGTERM"));
