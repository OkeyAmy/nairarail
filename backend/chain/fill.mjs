// NairaRail chain core — the atomic USDC -> cNGN fill.
//
// One transaction:
//   1. create desk USDC ATA if missing (payer pays rent)
//   2. create recipient cNGN ATA if missing (payer pays rent)
//   3. USDC TransferChecked  payer -> desk      (classic SPL)
//   4. cNGN TransferChecked  desk  -> recipient (Token-2022)
//   5. SPL Memo with the receipt JSON
//
// This is the proven shape from evidence/verify-stack/usdc-cngn-fill.mjs,
// re-expressed as pure functions so the HTTP service and the tests share it.
// Devnet only. The desk key never leaves chaind.mjs.

import crypto from "node:crypto";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

// Vault mode reuses the sealed-mandate client for PDAs and the execute_spl
// builder so the account order cannot drift from the program ABI.
import {
  PROGRAM_ID as MANDATE_PROGRAM_ID,
  IX as MANDATE_IX,
  decodeMandateInfo,
  decodeTracker,
  ixExecuteSpl,
  trackerPda,
  attestPda,
  vaultPda,
  vaultTokenPda,
} from "../../programs/mandate/client/lib.mjs";

export { MANDATE_PROGRAM_ID, vaultPda, vaultTokenPda, trackerPda, attestPda };
export const IX_EXECUTE_SPL = MANDATE_IX.executeSpl;

const HERE = path.dirname(fileURLToPath(import.meta.url));
// @solana/web3.js lives in the mandate client's node_modules. backend/chain
// has a symlink to it; fall back to an absolute require if the symlink is gone.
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

const {
  PublicKey,
  SystemProgram,
  Transaction,
  TransactionInstruction,
} = web3;

export const USDC_MINT = new PublicKey(
  process.env.NR_USDC_MINT || "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU",
);
export const CNGN_MINT = new PublicKey(
  process.env.NR_CNGN_MINT || "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg",
);
export const TOKEN_PROGRAM_ID = new PublicKey(
  "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
);
export const TOKEN_2022_PROGRAM_ID = new PublicKey(
  "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
);
export const ATA_PROGRAM_ID = new PublicKey(
  "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
);
export const MEMO_PROGRAM_ID = new PublicKey(
  "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
);

export const DECIMALS = 6;
export const TRANSFER_CHECKED = 12;

// The owner wallet is allowed as a *payer* or recipient. It must never be the
// desk signer; chaind refuses to start if NR_DESK_WALLET is this address.
export const DENIED_WALLETS = [];

export class ChainError extends Error {
  constructor(code, message, detail = undefined, status = null) {
    super(message);
    this.name = "ChainError";
    this.code = code;
    this.detail = detail;
    this.status = status;
  }
  toJSON() {
    const out = { ok: false, code: this.code, message: this.message };
    if (this.detail !== undefined) out.detail = this.detail;
    return out;
  }
}

export const toBaseUnits = (value, field = "amount") => {
  if (typeof value === "bigint") {
    if (value < 0n) throw new ChainError("VALIDATION", `${field} must be >= 0`);
    return value;
  }
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value) || value < 0) {
      throw new ChainError(
        "VALIDATION",
        `${field} must be a non-negative integer in base units`,
      );
    }
    return BigInt(value);
  }
  if (typeof value === "string" && /^[0-9]+$/.test(value)) {
    return BigInt(value);
  }
  throw new ChainError(
    "VALIDATION",
    `${field} must be a non-negative integer (number or digit string) in base units`,
  );
};

export const parsePubkey = (value, field = "pubkey") => {
  if (value instanceof PublicKey) {
    if (DENIED_WALLETS.includes(value.toBase58())) {
      throw new ChainError(
        "SIGNING_REFUSED",
        `${field} is the protected owner wallet; this service will not build or sign for it`,
        { wallet: value.toBase58() },
      );
    }
    return value;
  }
  if (typeof value !== "string" || value.length < 32 || value.length > 44) {
    throw new ChainError("VALIDATION", `${field} is not a base58 public key`);
  }
  let key;
  try {
    key = new PublicKey(value);
  } catch {
    throw new ChainError("VALIDATION", `${field} is not a base58 public key`);
  }
  if (DENIED_WALLETS.includes(key.toBase58())) {
    throw new ChainError(
      "SIGNING_REFUSED",
      `${field} is the protected owner wallet; this service will not build or sign for it`,
      { wallet: key.toBase58() },
    );
  }
  return key;
};

export const sha256Hex = (text) =>
  crypto.createHash("sha256").update(text, "utf8").digest("hex");

export const ataFor = (owner, mint, tokenProgram) =>
  PublicKey.findProgramAddressSync(
    [owner.toBuffer(), tokenProgram.toBuffer(), mint.toBuffer()],
    ATA_PROGRAM_ID,
  )[0];

export const u64le = (n) => {
  const b = Buffer.alloc(8);
  b.writeBigUInt64LE(BigInt(n));
  return b;
};

const readU64le = (buf, offset) => buf.readBigUInt64LE(offset);

// cNGN per USDC as a decimal string with at most 6 dp, integer math only.
export const rateDecimalString = (cngn, usdc) => {
  if (usdc === 0n) return "0";
  const scaled = (cngn * 1_000_000n) / usdc;
  const whole = scaled / 1_000_000n;
  const frac = scaled % 1_000_000n;
  if (frac === 0n) return whole.toString();
  return `${whole}.${frac.toString().padStart(6, "0").replace(/0+$/, "")}`;
};

/**
 * The receipt payload. Key order is part of the hash, so build it once here.
 * `memoHash = sha256(JSON.stringify(payload))`.
 */
export const buildMemo = ({
  payer,
  desk,
  recipient,
  usdc,
  cngn,
  rateMicro,
  nonce,
  ts,
}) => {
  const payload = {
    v: 1,
    kind: "usdc-cngn-fill",
    payer: payer.toBase58(),
    desk: desk.toBase58(),
    recipient: recipient.toBase58(),
    usdc: usdc.toString(),
    cngn: cngn.toString(),
    decimals: DECIMALS,
    rate: rateDecimalString(cngn, usdc),
    rate_micro: rateMicro.toString(),
    nonce: nonce,
    ts: ts,
  };
  const text = JSON.stringify(payload);
  return { payload, text, hash: sha256Hex(text) };
};

/**
 * Vault-mode receipt payload. The mandate's own USDC vault funds the fill, so
 * there is no payer signature: the memo records the mandate, its agent and the
 * owner instead of `payer`. The rate is not repeated here: it is bound into the
 * quote and derivable from the two amounts, and the memo has to fit the 1232-byte
 * transaction envelope alongside execute_spl. Payer-mode memos are unchanged.
 */
export const buildVaultMemo = ({
  mandate,
  agent,
  owner,
  desk,
  recipient,
  usdc,
  cngn,
  nonce,
  ts,
}) => {
  const payload = {
    v: 1,
    kind: "usdc-cngn-fill",
    mode: "vault",
    mandate: mandate.toBase58(),
    agent: agent.toBase58(),
    owner: owner.toBase58(),
    desk: desk.toBase58(),
    recipient: recipient.toBase58(),
    usdc: usdc.toString(),
    cngn: cngn.toString(),
    decimals: DECIMALS,
    nonce: nonce,
    ts: ts,
  };
  const text = JSON.stringify(payload);
  return { payload, text, hash: sha256Hex(text) };
};

const createAtaInstruction = (rentPayer, ata, owner, mint, tokenProgram) =>
  new TransactionInstruction({
    programId: ATA_PROGRAM_ID,
    keys: [
      { pubkey: rentPayer, isSigner: true, isWritable: true },
      { pubkey: ata, isSigner: false, isWritable: true },
      { pubkey: owner, isSigner: false, isWritable: false },
      { pubkey: mint, isSigner: false, isWritable: false },
      { pubkey: SystemProgram.programId, isSigner: false, isWritable: false },
      { pubkey: tokenProgram, isSigner: false, isWritable: false },
    ],
    data: Buffer.alloc(0),
  });

const transferCheckedInstruction = (
  source,
  mint,
  destination,
  authority,
  amount,
  tokenProgram,
) =>
  new TransactionInstruction({
    programId: tokenProgram,
    keys: [
      { pubkey: source, isSigner: false, isWritable: true },
      { pubkey: mint, isSigner: false, isWritable: false },
      { pubkey: destination, isSigner: false, isWritable: true },
      { pubkey: authority, isSigner: true, isWritable: false },
    ],
    data: Buffer.concat([
      Buffer.from([TRANSFER_CHECKED]),
      u64le(amount),
      Buffer.from([DECIMALS]),
    ]),
  });

const memoInstruction = (signer, text) =>
  new TransactionInstruction({
    programId: MEMO_PROGRAM_ID,
    keys: [{ pubkey: signer, isSigner: true, isWritable: false }],
    data: Buffer.from(text, "utf8"),
  });

/**
 * Build the unsigned fill transaction.
 *
 * `connection` is used for the blockhash, the last-valid height and the ATA
 * existence probe unless `blockhash` / `accountExists` are supplied (tests).
 *
 * Returns { tx, txBase64, blockhash, lastValidBlockHeight, memoText, memoHash,
 *           memo, legs, created }.
 */
export async function buildFill({
  payer,
  desk,
  recipient,
  usdc,
  cngn,
  rateMicro,
  nonce,
  connection = null,
  blockhash = null,
  lastValidBlockHeight = null,
  accountExists = null,
  now = null,
  maxUsdc = null,
}) {
  const payerKey = payer instanceof PublicKey ? payer : parsePubkey(payer, "payer");
  const deskKey = desk instanceof PublicKey ? desk : parsePubkey(desk, "desk");
  const recipientKey =
    recipient instanceof PublicKey ? recipient : parsePubkey(recipient, "recipient");

  const usdcAmount = toBaseUnits(usdc, "usdc");
  const cngnAmount = toBaseUnits(cngn, "cngn");
  const rate = toBaseUnits(rateMicro, "rate_micro");

  if (usdcAmount <= 0n) throw new ChainError("VALIDATION", "usdc must be > 0");
  if (cngnAmount <= 0n) throw new ChainError("VALIDATION", "cngn must be > 0");
  if (rate <= 0n) throw new ChainError("VALIDATION", "rate_micro must be > 0");
  if (maxUsdc !== null && usdcAmount > toBaseUnits(maxUsdc, "max_usdc")) {
    throw new ChainError("VALIDATION", "fill exceeds the desk maximum size", {
      usdc: usdcAmount.toString(),
      max_usdc: toBaseUnits(maxUsdc, "max_usdc").toString(),
    });
  }
  if (payerKey.equals(deskKey)) {
    throw new ChainError("VALIDATION", "payer and desk must be different wallets");
  }

  const payerUsdc = ataFor(payerKey, USDC_MINT, TOKEN_PROGRAM_ID);
  const deskUsdc = ataFor(deskKey, USDC_MINT, TOKEN_PROGRAM_ID);
  const deskCngn = ataFor(deskKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID);
  const recipientCngn = ataFor(recipientKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID);

  if (!blockhash) {
    if (!connection) {
      throw new ChainError("CHAIN_ERROR", "build requires a connection or a blockhash");
    }
    blockhash = await connection.getLatestBlockhash("confirmed");
    lastValidBlockHeight =
      blockhash.lastValidBlockHeight ?? (await connection.getBlockHeight("confirmed")) + 150;
    blockhash = blockhash.blockhash;
  }
  if (lastValidBlockHeight === null || lastValidBlockHeight === undefined) {
    if (!connection) lastValidBlockHeight = 0;
    else lastValidBlockHeight = (await connection.getBlockHeight("confirmed")) + 150;
  }

  const exists =
    accountExists ||
    (connection
      ? async (key) => Boolean(await connection.getAccountInfo(key, "confirmed"))
      : async () => true);

  const [payerOk, deskUsdcOk, recipientOk] = await Promise.all([
    exists(payerUsdc),
    exists(deskUsdc),
    exists(recipientCngn),
  ]);

  if (!payerOk) {
    throw new ChainError(
      "INSUFFICIENT_USDC",
      "payer has no USDC token account; fund the payer before filling",
      { wallet: payerKey.toBase58(), account: payerUsdc.toBase58() },
    );
  }

  const created = [];
  const ixs = [];
  if (!deskUsdcOk) {
    ixs.push(
      createAtaInstruction(payerKey, deskUsdc, deskKey, USDC_MINT, TOKEN_PROGRAM_ID),
    );
    created.push({ kind: "desk-usdc-ata", account: deskUsdc.toBase58() });
  }
  if (!recipientOk) {
    ixs.push(
      createAtaInstruction(
        payerKey,
        recipientCngn,
        recipientKey,
        CNGN_MINT,
        TOKEN_2022_PROGRAM_ID,
      ),
    );
    created.push({ kind: "recipient-cngn-ata", account: recipientCngn.toBase58() });
  }

  ixs.push(
    transferCheckedInstruction(
      payerUsdc,
      USDC_MINT,
      deskUsdc,
      payerKey,
      usdcAmount,
      TOKEN_PROGRAM_ID,
    ),
  );
  ixs.push(
    transferCheckedInstruction(
      deskCngn,
      CNGN_MINT,
      recipientCngn,
      deskKey,
      cngnAmount,
      TOKEN_2022_PROGRAM_ID,
    ),
  );

  const ts = new Date(now === null ? Date.now() : now).toISOString();
  const memo = buildMemo({
    payer: payerKey,
    desk: deskKey,
    recipient: recipientKey,
    usdc: usdcAmount,
    cngn: cngnAmount,
    rateMicro: rate,
    nonce: nonce ? String(nonce) : crypto.randomBytes(8).toString("hex"),
    ts,
  });
  ixs.push(memoInstruction(payerKey, memo.text));

  const tx = new Transaction();
  tx.feePayer = payerKey;
  tx.recentBlockhash = blockhash;
  tx.add(...ixs);

  const txBase64 = tx
    .serialize({ requireAllSignatures: false, verifySignatures: false })
    .toString("base64");

  const legs = [
    {
      kind: "usdc",
      mint: USDC_MINT.toBase58(),
      program: "token",
      from: payerKey.toBase58(),
      to: deskKey.toBase58(),
      source_ata: payerUsdc.toBase58(),
      dest_ata: deskUsdc.toBase58(),
      amount: usdcAmount.toString(),
      decimals: DECIMALS,
    },
    {
      kind: "cngn",
      mint: CNGN_MINT.toBase58(),
      program: "token-2022",
      from: deskKey.toBase58(),
      to: recipientKey.toBase58(),
      source_ata: deskCngn.toBase58(),
      dest_ata: recipientCngn.toBase58(),
      amount: cngnAmount.toString(),
      decimals: DECIMALS,
    },
  ];

  return {
    tx,
    txBase64,
    blockhash,
    lastValidBlockHeight: Number(lastValidBlockHeight),
    memoText: memo.text,
    memoHash: memo.hash,
    memo: memo.payload,
    legs,
    created,
  };
}

/**
 * Build the unsigned vault-mode fill transaction.
 *
 * One atomic transaction:
 *   1. `execute_spl` — the mandate's agent authorises the vault to move USDC
 *      from the vault token account to the desk (agent signs, owner does not)
 *   2. cNGN `TransferChecked` desk -> recipient (desk signs)
 *   3. SPL Memo with the vault receipt JSON
 *
 * Vault mode cannot also create token accounts: the three instructions above
 * already fill the 1232-byte envelope. The desk USDC ATA and the recipient
 * cNGN ATA must exist before the fill (the desk onboarding creates them).
 * The payer wallet is not involved at all. `policyVersion` and `intentSeq` are
 * read from the mandate and its spend tracker when a connection is supplied;
 * tests pass them explicitly to stay offline.
 */
export async function buildVaultFill({
  mandate,
  agent,
  owner,
  desk,
  recipient,
  usdc,
  cngn,
  rateMicro,
  nonce,
  vaultToken = null,
  tracker = null,
  attestation = null,
  policyVersion = null,
  intentSeq = null,
  connection = null,
  blockhash = null,
  lastValidBlockHeight = null,
  accountExists = null,
  now = null,
  maxUsdc = null,
}) {
  const mandateKey = parsePubkey(mandate, "mandate");
  const agentKey = parsePubkey(agent, "agent");
  const ownerKey = parsePubkey(owner, "owner");
  const deskKey = desk instanceof PublicKey ? desk : parsePubkey(desk, "desk");
  const recipientKey =
    recipient instanceof PublicKey ? recipient : parsePubkey(recipient, "recipient");

  const usdcAmount = toBaseUnits(usdc, "usdc");
  const cngnAmount = toBaseUnits(cngn, "cngn");
  const rate = toBaseUnits(rateMicro, "rate_micro");

  if (usdcAmount <= 0n) throw new ChainError("VALIDATION", "usdc must be > 0");
  if (cngnAmount <= 0n) throw new ChainError("VALIDATION", "cngn must be > 0");
  if (rate <= 0n) throw new ChainError("VALIDATION", "rate_micro must be > 0");
  if (maxUsdc !== null && usdcAmount > toBaseUnits(maxUsdc, "max_usdc")) {
    throw new ChainError("VALIDATION", "fill exceeds the desk maximum size", {
      usdc: usdcAmount.toString(),
      max_usdc: toBaseUnits(maxUsdc, "max_usdc").toString(),
    });
  }
  if (deskKey.equals(recipientKey)) {
    throw new ChainError("VALIDATION", "desk and recipient must be different wallets");
  }
  if (agentKey.equals(deskKey)) {
    throw new ChainError("VALIDATION", "agent and desk must be different wallets");
  }
  if (mandateKey.equals(deskKey)) {
    throw new ChainError("VALIDATION", "mandate and desk must be different wallets");
  }

  const vault = vaultPda(mandateKey, USDC_MINT);
  const derivedVaultToken = vaultTokenPda(mandateKey, USDC_MINT);
  const vaultTokenKey = vaultToken
    ? parsePubkey(vaultToken, "vault_token")
    : derivedVaultToken;
  if (!vaultTokenKey.equals(derivedVaultToken)) {
    throw new ChainError(
      "VALIDATION",
      "vault_token is not the mandate's USDC vault token PDA",
      { vault_token: vaultTokenKey.toBase58(), expected: derivedVaultToken.toBase58() },
    );
  }
  const derivedTracker = trackerPda(mandateKey);
  const trackerKey = tracker ? parsePubkey(tracker, "tracker") : derivedTracker;
  if (!trackerKey.equals(derivedTracker)) {
    throw new ChainError("VALIDATION", "tracker is not the mandate's spend tracker PDA", {
      tracker: trackerKey.toBase58(),
      expected: derivedTracker.toBase58(),
    });
  }
  const derivedAttestation = attestPda(mandateKey);
  const attestationKey = attestation
    ? parsePubkey(attestation, "attestation")
    : derivedAttestation;
  if (!attestationKey.equals(derivedAttestation)) {
    throw new ChainError(
      "VALIDATION",
      "attestation is not the mandate's attestation PDA",
      { attestation: attestationKey.toBase58(), expected: derivedAttestation.toBase58() },
    );
  }

  let policy = policyVersion === null ? null : Number(toBaseUnits(policyVersion, "policy_version"));
  let seq = intentSeq === null ? null : Number(toBaseUnits(intentSeq, "intent_seq"));

  if (policy === null || seq === null) {
    if (!connection) {
      throw new ChainError(
        "VALIDATION",
        "policy_version and intent_seq are required without a connection",
      );
    }
    const [mandateAi, trackerAi] = await Promise.all([
      connection.getAccountInfo(mandateKey, "confirmed"),
      seq === null ? connection.getAccountInfo(trackerKey, "confirmed") : Promise.resolve(null),
    ]);
    if (!mandateAi) {
      throw new ChainError("NOT_FOUND", "mandate account does not exist", {
        mandate: mandateKey.toBase58(),
      });
    }
    if (policy === null) policy = Number(decodeMandateInfo(mandateAi).version);
    if (seq === null) {
      if (!trackerAi) {
        throw new ChainError("NOT_FOUND", "mandate spend tracker does not exist", {
          tracker: trackerKey.toBase58(),
        });
      }
      seq = Number(decodeTracker(trackerAi).intentSeq) + 1;
    }
  }
  if (!Number.isSafeInteger(policy) || policy < 1) {
    throw new ChainError("VALIDATION", "policy_version must be a positive integer");
  }
  if (!Number.isSafeInteger(seq) || seq < 1) {
    throw new ChainError("VALIDATION", "intent_seq must be a positive integer");
  }

  const deskUsdc = ataFor(deskKey, USDC_MINT, TOKEN_PROGRAM_ID);
  const deskCngn = ataFor(deskKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID);
  const recipientCngn = ataFor(recipientKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID);

  if (!blockhash) {
    if (!connection) {
      throw new ChainError("CHAIN_ERROR", "build requires a connection or a blockhash");
    }
    blockhash = await connection.getLatestBlockhash("confirmed");
    lastValidBlockHeight =
      blockhash.lastValidBlockHeight ?? (await connection.getBlockHeight("confirmed")) + 150;
    blockhash = blockhash.blockhash;
  }
  if (lastValidBlockHeight === null || lastValidBlockHeight === undefined) {
    if (!connection) lastValidBlockHeight = 0;
    else lastValidBlockHeight = (await connection.getBlockHeight("confirmed")) + 150;
  }

  const exists =
    accountExists ||
    (connection
      ? async (key) => Boolean(await connection.getAccountInfo(key, "confirmed"))
      : async () => true);

  const [vaultTokenOk, deskUsdcOk, recipientOk] = await Promise.all([
    exists(vaultTokenKey),
    exists(deskUsdc),
    exists(recipientCngn),
  ]);
  if (!vaultTokenOk) {
    throw new ChainError(
      "INSUFFICIENT_USDC",
      "vault has no USDC token account; deposit USDC before filling",
      { mandate: mandateKey.toBase58(), vault_token: vaultTokenKey.toBase58() },
    );
  }
  // execute_spl + the cNGN transfer + the receipt memo already fill most of the
  // 1232-byte envelope, so vault mode cannot also carry ATA creations.
  const missingAtas = [];
  if (!deskUsdcOk) missingAtas.push({ kind: "desk-usdc-ata", account: deskUsdc.toBase58() });
  if (!recipientOk) {
    missingAtas.push({ kind: "recipient-cngn-ata", account: recipientCngn.toBase58() });
  }
  if (missingAtas.length > 0) {
    throw new ChainError(
      "VALIDATION",
      "vault mode requires the desk USDC and recipient cNGN token accounts to exist; create them first",
      { missing: missingAtas },
    );
  }

  const created = [];
  const ixs = [];

  ixs.push(
    ixExecuteSpl({
      agent: agentKey,
      mandate: mandateKey,
      vault,
      tracker: trackerKey,
      destinationWallet: deskKey,
      owner: ownerKey,
      attestation: attestationKey,
      vaultToken: vaultTokenKey,
      destinationToken: deskUsdc,
      mint: USDC_MINT,
      tokenProgram: TOKEN_PROGRAM_ID,
      amount: usdcAmount,
      intentSeq: BigInt(seq),
      policyVersion: BigInt(policy),
      kind: 0,
      ownerSigns: false,
    }),
  );

  ixs.push(
    transferCheckedInstruction(
      deskCngn,
      CNGN_MINT,
      recipientCngn,
      deskKey,
      cngnAmount,
      TOKEN_2022_PROGRAM_ID,
    ),
  );

  const ts = new Date(now === null ? Date.now() : now).toISOString();
  const nonceText = nonce ? String(nonce) : crypto.randomBytes(8).toString("hex");
  if (nonceText.length > 64) {
    throw new ChainError("VALIDATION", "nonce must be at most 64 characters");
  }
  const memo = buildVaultMemo({
    mandate: mandateKey,
    agent: agentKey,
    owner: ownerKey,
    desk: deskKey,
    recipient: recipientKey,
    usdc: usdcAmount,
    cngn: cngnAmount,
    nonce: nonceText,
    ts,
  });
  ixs.push(memoInstruction(agentKey, memo.text));

  const tx = new Transaction();
  tx.feePayer = agentKey;
  tx.recentBlockhash = blockhash;
  tx.add(...ixs);

  let txBase64;
  try {
    txBase64 = tx
      .serialize({ requireAllSignatures: false, verifySignatures: false })
      .toString("base64");
  } catch (err) {
    throw new ChainError(
      "VALIDATION",
      `vault fill does not fit the transaction envelope: ${err.message}`,
      { nonce_length: nonceText.length },
    );
  }

  const legs = [
    {
      kind: "usdc",
      mint: USDC_MINT.toBase58(),
      program: "token",
      from: mandateKey.toBase58(),
      to: deskKey.toBase58(),
      source_ata: vaultTokenKey.toBase58(),
      dest_ata: deskUsdc.toBase58(),
      amount: usdcAmount.toString(),
      decimals: DECIMALS,
    },
    {
      kind: "cngn",
      mint: CNGN_MINT.toBase58(),
      program: "token-2022",
      from: deskKey.toBase58(),
      to: recipientKey.toBase58(),
      source_ata: deskCngn.toBase58(),
      dest_ata: recipientCngn.toBase58(),
      amount: cngnAmount.toString(),
      decimals: DECIMALS,
    },
  ];

  return {
    mode: "vault",
    tx,
    txBase64,
    blockhash,
    lastValidBlockHeight: Number(lastValidBlockHeight),
    memoText: memo.text,
    memoHash: memo.hash,
    memo: memo.payload,
    legs,
    created,
    mandate: mandateKey.toBase58(),
    agent: agentKey.toBase58(),
    owner: ownerKey.toBase58(),
    vault: vault.toBase58(),
    vaultToken: vaultTokenKey.toBase58(),
    tracker: trackerKey.toBase58(),
    attestation: attestationKey.toBase58(),
    policyVersion: policy,
    intentSeq: seq,
  };
}

const keyString = (entry) => {
  if (entry === null || entry === undefined) return null;
  if (typeof entry === "string") return entry;
  if (typeof entry.pubkey === "string") return entry.pubkey;
  if (entry.pubkey && typeof entry.pubkey.toBase58 === "function") {
    return entry.pubkey.toBase58();
  }
  if (typeof entry.toBase58 === "function") return entry.toBase58();
  return null;
};

const sameKey = (a, b) => a !== null && b !== null && a === b;

/**
 * Refuse to co-sign anything that is not exactly one fill that pays this desk.
 * Throws ChainError("SIGNING_REFUSED") on any unexpected instruction, amount
 * mismatch, wrong destination or unknown program.
 */
export function inspectFillTx(tx, { desk, maxUsdc = null } = {}) {
  if (!tx || typeof tx.compileMessage !== "function") {
    throw new ChainError("VALIDATION", "not a legacy transaction");
  }
  const deskKey = desk instanceof PublicKey ? desk : parsePubkey(desk, "desk");

  const usdcTransfers = [];
  const cngnTransfers = [];
  const ataCreates = [];
  const memos = [];
  const unknown = [];

  for (const ix of tx.instructions) {
    const program = ix.programId;
    if (program.equals(MEMO_PROGRAM_ID)) {
      memos.push(ix);
      continue;
    }
    if (program.equals(ATA_PROGRAM_ID)) {
      if (ix.data.length !== 0) {
        unknown.push({ program: "ata", reason: "non-empty data" });
        continue;
      }
      ataCreates.push(ix);
      continue;
    }
    if (program.equals(TOKEN_PROGRAM_ID) || program.equals(TOKEN_2022_PROGRAM_ID)) {
      const type = ix.data.length > 0 ? ix.data[0] : null;
      if (type !== TRANSFER_CHECKED || ix.data.length !== 10) {
        unknown.push({ program: program.toBase58(), reason: "only TransferChecked is allowed" });
        continue;
      }
      const record = {
        program: program.toBase58(),
        source: ix.keys[0]?.pubkey.toBase58(),
        mint: ix.keys[1]?.pubkey.toBase58(),
        destination: ix.keys[2]?.pubkey.toBase58(),
        authority: ix.keys[3]?.pubkey.toBase58(),
        amount: readU64le(ix.data, 1).toString(),
        decimals: ix.data[9],
        signer: Boolean(ix.keys[3]?.isSigner),
      };
      if (record.mint === USDC_MINT.toBase58()) usdcTransfers.push(record);
      else if (record.mint === CNGN_MINT.toBase58()) cngnTransfers.push(record);
      else unknown.push({ program: program.toBase58(), reason: "unknown mint", mint: record.mint });
      continue;
    }
    unknown.push({ program: program.toBase58(), reason: "program not allowed" });
  }

  if (unknown.length > 0) {
    throw new ChainError("SIGNING_REFUSED", "transaction contains instructions the desk will not sign", {
      offending: unknown,
    });
  }
  if (memos.length !== 1) {
    throw new ChainError("SIGNING_REFUSED", "transaction must contain exactly one receipt memo", {
      memos: memos.length,
    });
  }
  const memoText = memos[0].data.toString("utf8");
  let memo;
  try {
    memo = JSON.parse(memoText);
  } catch {
    throw new ChainError("SIGNING_REFUSED", "receipt memo is not JSON");
  }
  if (!memo || memo.v !== 1 || memo.kind !== "usdc-cngn-fill") {
    throw new ChainError("SIGNING_REFUSED", "receipt memo is not a usdc-cngn-fill v1");
  }

  let payer;
  let recipient;
  try {
    payer = parsePubkey(memo.payer, "memo.payer");
    recipient = parsePubkey(memo.recipient, "memo.recipient");
    if (memo.desk !== deskKey.toBase58()) {
      throw new ChainError("SIGNING_REFUSED", "memo desk is not this desk", {
        memo_desk: memo.desk,
        desk: deskKey.toBase58(),
      });
    }
  } catch (err) {
    if (err instanceof ChainError) throw err;
    throw new ChainError("SIGNING_REFUSED", "receipt memo has invalid wallets");
  }

  const usdcAmount = toBaseUnits(memo.usdc, "memo.usdc");
  const cngnAmount = toBaseUnits(memo.cngn, "memo.cngn");
  if (usdcAmount <= 0n || cngnAmount <= 0n) {
    throw new ChainError("SIGNING_REFUSED", "receipt memo amounts must be > 0");
  }
  if (maxUsdc !== null && usdcAmount > toBaseUnits(maxUsdc, "max_usdc")) {
    throw new ChainError("SIGNING_REFUSED", "fill exceeds the desk maximum size", {
      usdc: usdcAmount.toString(),
    });
  }

  if (tx.feePayer && !tx.feePayer.equals(payer)) {
    throw new ChainError("SIGNING_REFUSED", "fee payer must be the payer in the memo", {
      fee_payer: tx.feePayer.toBase58(),
      payer: payer.toBase58(),
    });
  }

  const payerUsdc = ataFor(payer, USDC_MINT, TOKEN_PROGRAM_ID).toBase58();
  const deskUsdc = ataFor(deskKey, USDC_MINT, TOKEN_PROGRAM_ID).toBase58();
  const deskCngn = ataFor(deskKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID).toBase58();
  const recipientCngn = ataFor(recipient, CNGN_MINT, TOKEN_2022_PROGRAM_ID).toBase58();

  if (usdcTransfers.length !== 1) {
    throw new ChainError("SIGNING_REFUSED", "expected exactly one USDC transfer", {
      found: usdcTransfers.length,
    });
  }
  if (cngnTransfers.length !== 1) {
    throw new ChainError("SIGNING_REFUSED", "expected exactly one cNGN transfer", {
      found: cngnTransfers.length,
    });
  }

  const usdcLeg = usdcTransfers[0];
  if (
    !sameKey(usdcLeg.source, payerUsdc) ||
    !sameKey(usdcLeg.destination, deskUsdc) ||
    !sameKey(usdcLeg.authority, payer.toBase58()) ||
    !sameKey(usdcLeg.program, TOKEN_PROGRAM_ID.toBase58()) ||
    usdcLeg.decimals !== DECIMALS ||
    usdcLeg.amount !== usdcAmount.toString() ||
    !usdcLeg.signer
  ) {
    throw new ChainError("SIGNING_REFUSED", "USDC leg does not pay this desk", {
      leg: usdcLeg,
      expected: {
        source: payerUsdc,
        destination: deskUsdc,
        authority: payer.toBase58(),
        amount: usdcAmount.toString(),
      },
    });
  }

  const cngnLeg = cngnTransfers[0];
  if (
    !sameKey(cngnLeg.source, deskCngn) ||
    !sameKey(cngnLeg.destination, recipientCngn) ||
    !sameKey(cngnLeg.authority, deskKey.toBase58()) ||
    !sameKey(cngnLeg.program, TOKEN_2022_PROGRAM_ID.toBase58()) ||
    cngnLeg.decimals !== DECIMALS ||
    cngnLeg.amount !== cngnAmount.toString() ||
    !cngnLeg.signer
  ) {
    throw new ChainError("SIGNING_REFUSED", "cNGN leg does not pay the recipient from this desk", {
      leg: cngnLeg,
      expected: {
        source: deskCngn,
        destination: recipientCngn,
        authority: deskKey.toBase58(),
        amount: cngnAmount.toString(),
      },
    });
  }

  const allowedAta = new Map([
    [
      deskUsdc,
      { owner: deskKey, mint: USDC_MINT, tokenProgram: TOKEN_PROGRAM_ID },
    ],
    [
      recipientCngn,
      { owner: recipient, mint: CNGN_MINT, tokenProgram: TOKEN_2022_PROGRAM_ID },
    ],
  ]);
  for (const ix of ataCreates) {
    if (ix.keys.length !== 6) {
      throw new ChainError("SIGNING_REFUSED", "ATA creation has the wrong account list");
    }
    const [rentPayer, account, owner, mint, systemProgram, tokenProgram] = ix.keys;
    const expected = allowedAta.get(account.pubkey.toBase58());
    const ok =
      Boolean(expected) &&
      rentPayer.pubkey.equals(payer) &&
      rentPayer.isSigner &&
      owner.pubkey.equals(expected.owner) &&
      mint.pubkey.equals(expected.mint) &&
      systemProgram.pubkey.equals(SystemProgram.programId) &&
      tokenProgram.pubkey.equals(expected.tokenProgram) &&
      ataFor(owner.pubkey, mint.pubkey, tokenProgram.pubkey).equals(account.pubkey);
    if (!ok) {
      throw new ChainError("SIGNING_REFUSED", "ATA creation is not part of this fill", {
        account: account.pubkey.toBase58(),
      });
    }
  }

  const memoKeys = memos[0].keys ?? [];
  for (const key of memoKeys) {
    if (!key.pubkey.equals(payer)) {
      throw new ChainError("SIGNING_REFUSED", "receipt memo must only reference the payer", {
        key: key.pubkey.toBase58(),
      });
    }
  }

  const memoHash = sha256Hex(memoText);
  if (memo.rate_micro !== undefined) {
    const expectedRate = toBaseUnits(memo.rate_micro, "memo.rate_micro");
    if (expectedRate <= 0n) {
      throw new ChainError("SIGNING_REFUSED", "memo rate_micro must be > 0");
    }
  }

  return {
    memo,
    memoText,
    memoHash,
    payer: payer.toBase58(),
    desk: deskKey.toBase58(),
    recipient: recipient.toBase58(),
    usdc: usdcAmount.toString(),
    cngn: cngnAmount.toString(),
    feePayer: tx.feePayer ? tx.feePayer.toBase58() : null,
    legs: [
      {
        kind: "usdc",
        mint: USDC_MINT.toBase58(),
        program: "token",
        from: payer.toBase58(),
        to: deskKey.toBase58(),
        source_ata: usdcLeg.source,
        dest_ata: usdcLeg.destination,
        amount: usdcLeg.amount,
        decimals: usdcLeg.decimals,
      },
      {
        kind: "cngn",
        mint: CNGN_MINT.toBase58(),
        program: "token-2022",
        from: deskKey.toBase58(),
        to: recipient.toBase58(),
        source_ata: cngnLeg.source,
        dest_ata: cngnLeg.destination,
        amount: cngnLeg.amount,
        decimals: cngnLeg.decimals,
      },
    ],
    created: ataCreates.length,
  };
}

/**
 * Refuse to co-sign anything that is not exactly one vault fill that spends
 * this mandate's USDC vault and pays this desk. Throws
 * ChainError("SIGNING_REFUSED") on any unexpected instruction, amount mismatch,
 * wrong destination or unknown program.
 */
export function inspectVaultFillTx(
  tx,
  { desk, agent, mandate, owner, maxUsdc = null } = {},
) {
  if (!tx || typeof tx.compileMessage !== "function") {
    throw new ChainError("VALIDATION", "not a legacy transaction");
  }
  const deskKey = desk instanceof PublicKey ? desk : parsePubkey(desk, "desk");
  const agentKey = parsePubkey(agent, "agent");
  const mandateKey = parsePubkey(mandate, "mandate");
  const ownerKey = parsePubkey(owner, "owner");

  const vault = vaultPda(mandateKey, USDC_MINT);
  const vaultToken = vaultTokenPda(mandateKey, USDC_MINT);
  const tracker = trackerPda(mandateKey);
  const attestation = attestPda(mandateKey);
  const deskUsdc = ataFor(deskKey, USDC_MINT, TOKEN_PROGRAM_ID);
  const deskCngn = ataFor(deskKey, CNGN_MINT, TOKEN_2022_PROGRAM_ID);

  const executes = [];
  const cngnTransfers = [];
  const ataCreates = [];
  const memos = [];
  const unknown = [];

  for (const ix of tx.instructions) {
    const program = ix.programId;
    if (program.equals(MANDATE_PROGRAM_ID)) {
      if (ix.data.length !== 26 || ix.data[0] !== IX_EXECUTE_SPL) {
        unknown.push({
          program: "mandate",
          reason: "only execute_spl is allowed",
          tag: ix.data.length > 0 ? ix.data[0] : null,
        });
        continue;
      }
      executes.push({
        amount: readU64le(ix.data, 1),
        intentSeq: readU64le(ix.data, 9),
        policyVersion: readU64le(ix.data, 17),
        kind: ix.data[25],
        keys: ix.keys,
      });
      continue;
    }
    if (program.equals(MEMO_PROGRAM_ID)) {
      memos.push(ix);
      continue;
    }
    if (program.equals(ATA_PROGRAM_ID)) {
      if (ix.data.length !== 0) {
        unknown.push({ program: "ata", reason: "non-empty data" });
        continue;
      }
      ataCreates.push(ix);
      continue;
    }
    if (program.equals(TOKEN_2022_PROGRAM_ID) || program.equals(TOKEN_PROGRAM_ID)) {
      const type = ix.data.length > 0 ? ix.data[0] : null;
      if (
        !program.equals(TOKEN_2022_PROGRAM_ID) ||
        type !== TRANSFER_CHECKED ||
        ix.data.length !== 10
      ) {
        unknown.push({
          program: program.toBase58(),
          reason: "only the cNGN TransferChecked may be top-level",
        });
        continue;
      }
      const record = {
        program: program.toBase58(),
        source: ix.keys[0]?.pubkey.toBase58(),
        mint: ix.keys[1]?.pubkey.toBase58(),
        destination: ix.keys[2]?.pubkey.toBase58(),
        authority: ix.keys[3]?.pubkey.toBase58(),
        amount: readU64le(ix.data, 1).toString(),
        decimals: ix.data[9],
        signer: Boolean(ix.keys[3]?.isSigner),
      };
      if (record.mint !== CNGN_MINT.toBase58()) {
        unknown.push({
          program: program.toBase58(),
          reason: "unexpected top-level mint",
          mint: record.mint,
        });
        continue;
      }
      cngnTransfers.push(record);
      continue;
    }
    unknown.push({ program: program.toBase58(), reason: "program not allowed" });
  }

  if (unknown.length > 0) {
    throw new ChainError(
      "SIGNING_REFUSED",
      "transaction contains instructions the desk will not sign",
      { offending: unknown },
    );
  }
  if (executes.length !== 1) {
    throw new ChainError("SIGNING_REFUSED", "expected exactly one execute_spl", {
      found: executes.length,
    });
  }
  if (memos.length !== 1) {
    throw new ChainError("SIGNING_REFUSED", "transaction must contain exactly one receipt memo", {
      memos: memos.length,
    });
  }
  if (cngnTransfers.length !== 1) {
    throw new ChainError("SIGNING_REFUSED", "expected exactly one cNGN transfer", {
      found: cngnTransfers.length,
    });
  }

  const memoText = memos[0].data.toString("utf8");
  let memo;
  try {
    memo = JSON.parse(memoText);
  } catch {
    throw new ChainError("SIGNING_REFUSED", "receipt memo is not JSON");
  }
  if (
    !memo ||
    memo.v !== 1 ||
    memo.kind !== "usdc-cngn-fill" ||
    memo.mode !== "vault"
  ) {
    throw new ChainError("SIGNING_REFUSED", "receipt memo is not a vault usdc-cngn-fill v1");
  }
  for (const [field, expected] of [
    ["mandate", mandateKey],
    ["agent", agentKey],
    ["owner", ownerKey],
    ["desk", deskKey],
  ]) {
    if (memo[field] !== expected.toBase58()) {
      throw new ChainError("SIGNING_REFUSED", `memo ${field} does not match this fill`, {
        memo: memo[field],
        expected: expected.toBase58(),
      });
    }
  }
  let recipient;
  try {
    recipient = parsePubkey(memo.recipient, "memo.recipient");
  } catch {
    throw new ChainError("SIGNING_REFUSED", "receipt memo has an invalid recipient");
  }

  const usdcAmount = toBaseUnits(memo.usdc, "memo.usdc");
  const cngnAmount = toBaseUnits(memo.cngn, "memo.cngn");
  if (usdcAmount <= 0n || cngnAmount <= 0n) {
    throw new ChainError("SIGNING_REFUSED", "receipt memo amounts must be > 0");
  }
  if (maxUsdc !== null && usdcAmount > toBaseUnits(maxUsdc, "max_usdc")) {
    throw new ChainError("SIGNING_REFUSED", "fill exceeds the desk maximum size", {
      usdc: usdcAmount.toString(),
    });
  }
  if (tx.feePayer && !tx.feePayer.equals(agentKey)) {
    throw new ChainError("SIGNING_REFUSED", "fee payer must be the mandate agent", {
      fee_payer: tx.feePayer.toBase58(),
      agent: agentKey.toBase58(),
    });
  }

  const execute = executes[0];
  if (execute.kind !== 0) {
    throw new ChainError("SIGNING_REFUSED", "execute_spl kind must be a normal transfer", {
      kind: execute.kind,
    });
  }
  if (execute.amount !== usdcAmount) {
    throw new ChainError("SIGNING_REFUSED", "execute_spl amount does not match the memo", {
      amount: execute.amount.toString(),
      memo: usdcAmount.toString(),
    });
  }
  if (execute.keys.length !== 11) {
    throw new ChainError("SIGNING_REFUSED", "execute_spl has the wrong account list");
  }
  const [
    agentAcc,
    mandateAcc,
    vaultAcc,
    trackerAcc,
    destWalletAcc,
    ownerAcc,
    attestationAcc,
    vaultTokenAcc,
    destTokenAcc,
    mintAcc,
    tokenProgramAcc,
  ] = execute.keys;
  const executeOk =
    agentAcc.pubkey.equals(agentKey) &&
    agentAcc.isSigner &&
    mandateAcc.pubkey.equals(mandateKey) &&
    vaultAcc.pubkey.equals(vault) &&
    trackerAcc.pubkey.equals(tracker) &&
    destWalletAcc.pubkey.equals(deskKey) &&
    ownerAcc.pubkey.equals(ownerKey) &&
    !ownerAcc.isSigner &&
    attestationAcc.pubkey.equals(attestation) &&
    vaultTokenAcc.pubkey.equals(vaultToken) &&
    destTokenAcc.pubkey.equals(deskUsdc) &&
    mintAcc.pubkey.equals(USDC_MINT) &&
    tokenProgramAcc.pubkey.equals(TOKEN_PROGRAM_ID);
  if (!executeOk) {
    throw new ChainError("SIGNING_REFUSED", "execute_spl does not spend this mandate's vault into this desk", {
      expected: {
        agent: agentKey.toBase58(),
        mandate: mandateKey.toBase58(),
        vault: vault.toBase58(),
        tracker: tracker.toBase58(),
        destination_wallet: deskKey.toBase58(),
        owner: ownerKey.toBase58(),
        attestation: attestation.toBase58(),
        vault_token: vaultToken.toBase58(),
        destination_token: deskUsdc.toBase58(),
        mint: USDC_MINT.toBase58(),
        token_program: TOKEN_PROGRAM_ID.toBase58(),
      },
    });
  }

  const cngnLeg = cngnTransfers[0];
  if (
    !sameKey(cngnLeg.source, deskCngn.toBase58()) ||
    !sameKey(cngnLeg.destination, ataFor(recipient, CNGN_MINT, TOKEN_2022_PROGRAM_ID).toBase58()) ||
    !sameKey(cngnLeg.authority, deskKey.toBase58()) ||
    cngnLeg.decimals !== DECIMALS ||
    cngnLeg.amount !== cngnAmount.toString() ||
    !cngnLeg.signer
  ) {
    throw new ChainError("SIGNING_REFUSED", "cNGN leg does not pay the recipient from this desk", {
      leg: cngnLeg,
      expected: {
        source: deskCngn.toBase58(),
        destination: ataFor(recipient, CNGN_MINT, TOKEN_2022_PROGRAM_ID).toBase58(),
        authority: deskKey.toBase58(),
        amount: cngnAmount.toString(),
      },
    });
  }

  const allowedAta = new Map([
    [deskUsdc.toBase58(), { owner: deskKey, mint: USDC_MINT, tokenProgram: TOKEN_PROGRAM_ID }],
    [
      ataFor(recipient, CNGN_MINT, TOKEN_2022_PROGRAM_ID).toBase58(),
      { owner: recipient, mint: CNGN_MINT, tokenProgram: TOKEN_2022_PROGRAM_ID },
    ],
  ]);
  for (const ix of ataCreates) {
    if (ix.keys.length !== 6) {
      throw new ChainError("SIGNING_REFUSED", "ATA creation has the wrong account list");
    }
    const [rentPayer, account, ataOwner, mint, systemProgram, tokenProgram] = ix.keys;
    const expected = allowedAta.get(account.pubkey.toBase58());
    const ok =
      Boolean(expected) &&
      rentPayer.pubkey.equals(agentKey) &&
      rentPayer.isSigner &&
      ataOwner.pubkey.equals(expected.owner) &&
      mint.pubkey.equals(expected.mint) &&
      systemProgram.pubkey.equals(SystemProgram.programId) &&
      tokenProgram.pubkey.equals(expected.tokenProgram) &&
      ataFor(ataOwner.pubkey, mint.pubkey, tokenProgram.pubkey).equals(account.pubkey);
    if (!ok) {
      throw new ChainError("SIGNING_REFUSED", "ATA creation is not part of this fill", {
        account: account.pubkey.toBase58(),
      });
    }
  }

  for (const key of memos[0].keys ?? []) {
    if (!key.pubkey.equals(agentKey)) {
      throw new ChainError("SIGNING_REFUSED", "receipt memo must only reference the agent", {
        key: key.pubkey.toBase58(),
      });
    }
  }

  return {
    mode: "vault",
    memo,
    memoText,
    memoHash: sha256Hex(memoText),
    mandate: mandateKey.toBase58(),
    agent: agentKey.toBase58(),
    owner: ownerKey.toBase58(),
    desk: deskKey.toBase58(),
    recipient: recipient.toBase58(),
    usdc: usdcAmount.toString(),
    cngn: cngnAmount.toString(),
    feePayer: tx.feePayer ? tx.feePayer.toBase58() : null,
    policyVersion: execute.policyVersion.toString(),
    intentSeq: execute.intentSeq.toString(),
    vault: vault.toBase58(),
    vaultToken: vaultToken.toBase58(),
    tracker: tracker.toBase58(),
    attestation: attestation.toBase58(),
    legs: [
      {
        kind: "usdc",
        mint: USDC_MINT.toBase58(),
        program: "token",
        from: mandateKey.toBase58(),
        to: deskKey.toBase58(),
        source_ata: vaultToken.toBase58(),
        dest_ata: deskUsdc.toBase58(),
        amount: usdcAmount.toString(),
        decimals: DECIMALS,
      },
      {
        kind: "cngn",
        mint: CNGN_MINT.toBase58(),
        program: "token-2022",
        from: deskKey.toBase58(),
        to: recipient.toBase58(),
        source_ata: deskCngn.toBase58(),
        dest_ata: cngnLeg.destination,
        amount: cngnLeg.amount,
        decimals: cngnLeg.decimals,
      },
    ],
    created: ataCreates.length,
  };
}

/**
 * Parse a confirmed transaction (getParsedTransaction / jsonParsed shape or the
 * web3.js ParsedTransactionWithMeta) into memo + legs + checks. Pure; used by
 * /verify-receipt and by the offline fixture tests.
 */
export function parseReceiptTx(parsed) {
  if (!parsed || !parsed.transaction || !parsed.transaction.message) {
    throw new ChainError("NOT_FOUND", "transaction not found");
  }
  const slot = parsed.slot ?? null;
  const txid = parsed.transaction.signatures?.[0] ?? null;
  const err = parsed.meta?.err ?? null;
  const message = parsed.transaction.message;

  const memos = [];
  const transfers = [];

  const collect = (list, { memo = false } = {}) => {
    for (const ix of list) {
      const programId = keyString(ix.programId) || keyString(ix.program);
      if (memo) {
        const isMemo =
          sameKey(keyString(ix.programId), MEMO_PROGRAM_ID.toBase58()) ||
          ix.program === "spl-memo";
        if (isMemo && typeof ix.parsed === "string") {
          memos.push(ix.parsed);
          continue;
        }
      }
      const info = ix.parsed?.info;
      const type = ix.parsed?.type;
      if (info && (type === "transferChecked" || type === "transfer")) {
        const amount = info.tokenAmount?.amount ?? info.amount;
        const decimals = info.tokenAmount?.decimals ?? info.decimals;
        if (amount === undefined) continue;
        transfers.push({
          programId,
          mint: keyString(info.mint),
          source: keyString(info.source),
          destination: keyString(info.destination),
          authority: keyString(info.authority),
          amount: String(amount),
          decimals: decimals === undefined ? null : Number(decimals),
        });
      }
    }
  };

  collect(message.instructions ?? [], { memo: true });

  if (memos.length === 0) {
    throw new ChainError("VALIDATION", "transaction has no receipt memo");
  }
  const memoText = memos[memos.length - 1];
  let memo;
  try {
    memo = JSON.parse(memoText);
  } catch {
    throw new ChainError("VALIDATION", "receipt memo is not JSON", { memo: memoText });
  }
  const memoHash = sha256Hex(memoText);

  // In vault mode the USDC leg is a CPI inside `execute_spl`, so it only
  // appears in `meta.innerInstructions`. Payer mode stays top-level only.
  const vaultMode = memo.mode === "vault";
  if (vaultMode) {
    const inner = (parsed.meta?.innerInstructions ?? []).flatMap(
      (group) => group.instructions ?? [],
    );
    collect(inner);
  }

  const byMint = (mint) => transfers.filter((t) => sameKey(t.mint, mint));
  const usdcTransfers = byMint(USDC_MINT.toBase58());
  const cngnTransfers = byMint(CNGN_MINT.toBase58());

  const usdcLeg = usdcTransfers.length === 1 ? usdcTransfers[0] : null;
  const cngnLeg = cngnTransfers.length === 1 ? cngnTransfers[0] : null;

  let ataOk = true;
  if (usdcLeg && memo.desk) {
    try {
      const desk = new PublicKey(memo.desk);
      if (vaultMode && memo.mandate) {
        const mandate = new PublicKey(memo.mandate);
        ataOk =
          ataOk &&
          sameKey(usdcLeg.source, vaultTokenPda(mandate, USDC_MINT).toBase58()) &&
          sameKey(usdcLeg.destination, ataFor(desk, USDC_MINT, TOKEN_PROGRAM_ID).toBase58());
      } else if (!vaultMode && memo.payer) {
        const payer = new PublicKey(memo.payer);
        ataOk =
          ataOk &&
          sameKey(usdcLeg.source, ataFor(payer, USDC_MINT, TOKEN_PROGRAM_ID).toBase58()) &&
          sameKey(usdcLeg.destination, ataFor(desk, USDC_MINT, TOKEN_PROGRAM_ID).toBase58());
      } else {
        ataOk = false;
      }
    } catch {
      ataOk = false;
    }
  }
  if (cngnLeg && memo.desk && memo.recipient) {
    try {
      const desk = new PublicKey(memo.desk);
      const recipient = new PublicKey(memo.recipient);
      ataOk =
        ataOk &&
        sameKey(cngnLeg.source, ataFor(desk, CNGN_MINT, TOKEN_2022_PROGRAM_ID).toBase58()) &&
        sameKey(
          cngnLeg.destination,
          ataFor(recipient, CNGN_MINT, TOKEN_2022_PROGRAM_ID).toBase58(),
        );
    } catch {
      ataOk = false;
    }
  }

  const amountsOk = Boolean(
    usdcLeg &&
      cngnLeg &&
      sameKey(usdcLeg.amount, String(memo.usdc ?? "")) &&
      sameKey(cngnLeg.amount, String(memo.cngn ?? "")),
  );

  const legs = [];
  if (usdcLeg) {
    legs.push({
      kind: "usdc",
      mint: USDC_MINT.toBase58(),
      program: "token",
      from: vaultMode ? (memo.mandate ?? null) : (memo.payer ?? null),
      to: memo.desk ?? null,
      source_ata: usdcLeg.source,
      dest_ata: usdcLeg.destination,
      amount: usdcLeg.amount,
      decimals: usdcLeg.decimals,
    });
  }
  if (cngnLeg) {
    legs.push({
      kind: "cngn",
      mint: CNGN_MINT.toBase58(),
      program: "token-2022",
      from: memo.desk ?? null,
      to: memo.recipient ?? null,
      source_ata: cngnLeg.source,
      dest_ata: cngnLeg.destination,
      amount: cngnLeg.amount,
      decimals: cngnLeg.decimals,
    });
  }

  const checks = {
    memo_ok:
      memo.v === 1 &&
      memo.kind === "usdc-cngn-fill" &&
      (vaultMode
        ? Boolean(memo.mandate && memo.agent && memo.owner)
        : Boolean(memo.payer)),
    hash_ok: null, // filled by the caller when an expected hash is supplied
    usdc_leg_ok: Boolean(usdcLeg),
    cngn_leg_ok: Boolean(cngnLeg),
    amounts_ok: amountsOk,
    ata_ok: ataOk,
    err_ok: err === null,
  };

  return {
    slot,
    txid,
    err,
    mode: vaultMode ? "vault" : "payer",
    vault_mode: vaultMode,
    memo: memoText,
    memo_json: memo,
    memo_hash: memoHash,
    legs,
    transfers,
    checks,
    memo_count: memos.length,
  };
}

export const TX_SIGNATURE_COUNT = (tx) => {
  const header = tx.compileMessage().header;
  return header.numRequiredSignatures;
};

/**
 * Normalise a failure that happened *after* a transaction was sent.
 *
 * Once `sendRawTransaction` returns a signature the fill may have landed (it may
 * even have been the post-read that failed, after the payer's USDC moved). Such
 * a failure must never be reported as a retryable pre-send error without a
 * txid: the caller has to be able to mark the payout `unknown` and keep the
 * signature. Returns a body meant to be served with HTTP 200.
 *
 * A *confirmed* on-chain `err` is definitive (nothing moved atomically), so it
 * keeps `code: "CHAIN_ERROR"` with `status: "failed"`; everything else is
 * `UNKNOWN_OUTCOME`.
 */
export function postSendOutcome({
  txid,
  error,
  cluster = "devnet",
  explorerBase = "https://explorer.solana.com/tx",
}) {
  const chainError =
    error instanceof ChainError
      ? error
      : new ChainError(
          "UNKNOWN_OUTCOME",
          `post-submit read failed: ${String(error?.message || error)}`,
          { error: String(error?.message || error).slice(0, 400) },
        );
  const failedOnChain =
    chainError.code === "CHAIN_ERROR" &&
    chainError.detail &&
    typeof chainError.detail === "object" &&
    "err" in chainError.detail;
  const detail = {
    ...(chainError.detail && typeof chainError.detail === "object" ? chainError.detail : {}),
    txid,
  };
  return {
    ok: false,
    code: failedOnChain ? "CHAIN_ERROR" : "UNKNOWN_OUTCOME",
    status: failedOnChain ? "failed" : "unknown",
    txid,
    message: chainError.message,
    detail,
    cluster,
    explorer: `${explorerBase}/${txid}?cluster=${cluster}`,
  };
}

export default {
  USDC_MINT,
  CNGN_MINT,
  buildFill,
  inspectFillTx,
  parseReceiptTx,
  buildMemo,
  sha256Hex,
  ataFor,
  ChainError,
};
