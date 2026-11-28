// Devnet setup helper for the vault-mode e2e test.
//
//   node vault_e2e_probe.mjs info
//   node vault_e2e_probe.mjs fund [--amount 100000]
//   node vault_e2e_probe.mjs attest
//
// It reads the deployed mandate, funds its USDC vault from the test payer and
// refreshes the registrar attestation when it is about to expire. No secret is
// printed. Devnet only.

import fs from "node:fs";
import crypto from "node:crypto";
import { createRequire } from "node:module";

const require = createRequire(
  new URL("../../../programs/mandate/client/lib.mjs", import.meta.url),
);
const {
  Connection,
  Keypair,
  PublicKey,
  SystemProgram,
  TransactionInstruction,
} = require("@solana/web3.js");
import {
  ASSOCIATED_TOKEN_PROGRAM_ID,
  TOKEN_PROGRAM_ID,
  associatedTokenAddress,
  attestPda,
  decodeAttestation,
  decodeMandateInfo,
  decodeTracker,
  ixAttest,
  ixDepositSpl,
  send,
  trackerPda,
  vaultPda,
  vaultTokenPda,
} from "../../../programs/mandate/client/lib.mjs";

const RPC = process.env.NR_RPC || process.env.RPC_URL || "https://api.devnet.solana.com";
const MANDATE = new PublicKey(
  process.env.NR_MANDATE || "3yPe3MWdbwCqAYVMhib7H5Kc54G5jyq5th7Z4wVZoNZy",
);
const USDC = new PublicKey(
  process.env.NR_USDC_MINT || "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU",
);
const CNGN = new PublicKey(
  process.env.NR_CNGN_MINT || "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg",
);
const TOKEN_2022 = new PublicKey("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");
const MEMO = new PublicKey("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr");

const PAYER_KEYPAIR = process.env.NR_TEST_PAYER_KEYPAIR || "/tmp/giro-test.json";
const REGISTRAR_KEYPAIR = process.env.REGISTRAR_KEYPAIR || "/tmp/giro-registrar.json";
const AGENT_KEYPAIR =
  process.env.NR_AGENT_KEYPAIR || "/tmp/giro-agent-1795867369611.json";
const DESK_KEYPAIR = process.env.NR_DESK_KEYPAIR || "/tmp/giro-recipient.json";
const RECIPIENT_KEYPAIR =
  process.env.NR_RECIPIENT_KEYPAIR || "/tmp/giro-recipient2.json";

const kp = (file) => {
  try {
    return Keypair.fromSecretKey(
      Uint8Array.from(JSON.parse(fs.readFileSync(file, "utf8"))),
    );
  } catch (err) {
    throw new Error(`cannot load keypair ${file}: ${err.message}`);
  }
};

const arg = (name, fallback) => {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 ? process.argv[i + 1] : fallback;
};

const connection = new Connection(RPC, "confirmed");
const vault = vaultPda(MANDATE, USDC);
const vaultToken = vaultTokenPda(MANDATE, USDC);
const tracker = trackerPda(MANDATE);
const attestation = attestPda(MANDATE);

const balanceOrZero = async (tokenAccount) => {
  try {
    const result = await retry(
      () => connection.getTokenAccountBalance(tokenAccount),
      "getTokenAccountBalance",
    );
    return BigInt(result.value.amount);
  } catch (err) {
    if (/could not find account|Invalid param/i.test(String(err?.message || err))) return 0n;
    throw err;
  }
};

const retry = async (fn, label) => {
  let last = null;
  for (let attempt = 0; attempt < 5; attempt += 1) {
    try {
      return await fn();
    } catch (err) {
      last = err;
      await new Promise((resolve) => setTimeout(resolve, 600 * (attempt + 1)));
    }
  }
  throw new Error(`${label} failed after retries: ${last?.message || last}`);
};

const accountExists = async (key) =>
  Boolean(await retry(() => connection.getAccountInfo(key, "confirmed"), "getAccountInfo"));

const snapshot = async () => {
  const [mandateAi, trackerAi, attestationAi] = await Promise.all([
    retry(() => connection.getAccountInfo(MANDATE, "confirmed"), "getAccountInfo(mandate)"),
    retry(() => connection.getAccountInfo(tracker, "confirmed"), "getAccountInfo(tracker)"),
    retry(
      () => connection.getAccountInfo(attestation, "confirmed"),
      "getAccountInfo(attestation)",
    ),
  ]);
  if (!mandateAi) throw new Error("mandate account does not exist");
  const info = decodeMandateInfo(mandateAi);
  const trackerInfo = trackerAi ? decodeTracker(trackerAi) : null;
  const attestationInfo = attestationAi ? decodeAttestation(attestationAi) : null;
  const desk = kp(DESK_KEYPAIR);
  const recipient = kp(RECIPIENT_KEYPAIR).publicKey;
  const [vaultUsdc, deskCngn, recipientCngn] = await Promise.all([
    balanceOrZero(vaultToken),
    balanceOrZero(associatedTokenAddress(CNGN, desk.publicKey, TOKEN_2022)),
    balanceOrZero(associatedTokenAddress(CNGN, recipient, TOKEN_2022)),
  ]);
  return {
    ok: true,
    mandate: MANDATE.toBase58(),
    version: Number(info.version),
    owner: info.owner.toBase58(),
    agent: info.agent.toBase58(),
    status: info.status,
    expires_at: info.expiresAt,
    code_hash: info.codeHash.toString("hex"),
    vault: vault.toBase58(),
    vault_token: vaultToken.toBase58(),
    vault_usdc: vaultUsdc.toString(),
    tracker: tracker.toBase58(),
    tracker_intent_seq: trackerInfo ? trackerInfo.intentSeq.toString() : null,
    attestation: attestation.toBase58(),
    attestation_expires_at: attestationInfo ? attestationInfo.expiresAt : null,
    attestation_seq: attestationInfo ? attestationInfo.seq.toString() : null,
    desk: desk.publicKey.toBase58(),
    desk_cngn: deskCngn.toString(),
    recipient: recipient.toBase58(),
    recipient_cngn: recipientCngn.toString(),
    desk_usdc_ata: associatedTokenAddress(USDC, desk.publicKey, TOKEN_PROGRAM_ID).toBase58(),
    desk_usdc_ata_exists: await accountExists(
      associatedTokenAddress(USDC, desk.publicKey, TOKEN_PROGRAM_ID),
    ),
    recipient_cngn_ata_exists: await accountExists(
      associatedTokenAddress(CNGN, recipient, TOKEN_2022),
    ),
    now: Math.floor(Date.now() / 1000),
  };
};

const createAta = (rentPayer, ata, owner, mint, tokenProgram) =>
  new TransactionInstruction({
    programId: ASSOCIATED_TOKEN_PROGRAM_ID,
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

const ensureAtas = async () => {
  const agent = kp(AGENT_KEYPAIR);
  const desk = kp(DESK_KEYPAIR);
  const recipient = kp(RECIPIENT_KEYPAIR).publicKey;
  const deskUsdc = associatedTokenAddress(USDC, desk.publicKey, TOKEN_PROGRAM_ID);
  const recipientCngn = associatedTokenAddress(CNGN, recipient, TOKEN_2022);
  const ixs = [];
  const created = [];
  if (!(await accountExists(deskUsdc))) {
    ixs.push(createAta(agent.publicKey, deskUsdc, desk.publicKey, USDC, TOKEN_PROGRAM_ID));
    created.push("desk-usdc-ata");
  }
  if (!(await accountExists(recipientCngn))) {
    ixs.push(createAta(agent.publicKey, recipientCngn, recipient, CNGN, TOKEN_2022));
    created.push("recipient-cngn-ata");
  }
  if (ixs.length === 0) return { ok: true, action: "atas-present", created: [] };
  const signature = await send(connection, ixs, agent.publicKey, [agent]);
  return { ok: true, action: "atas-created", created, signature };
};

const fund = async () => {
  const amount = BigInt(arg("amount", "100000"));
  const state = await snapshot();
  if (BigInt(state.vault_usdc) >= amount) {
    return { ok: true, action: "already-funded", vault_usdc: state.vault_usdc };
  }
  const payer = kp(PAYER_KEYPAIR);
  const payerAta = associatedTokenAddress(USDC, payer.publicKey, TOKEN_PROGRAM_ID);
  if (!(await accountExists(payerAta))) {
    throw new Error("payer has no USDC token account");
  }
  const ix = ixDepositSpl({
    depositor: payer.publicKey,
    mandate: MANDATE,
    vault,
    mint: USDC,
    depositorToken: payerAta,
    vaultToken,
    tokenProgram: TOKEN_PROGRAM_ID,
    associatedTokenProgram: ASSOCIATED_TOKEN_PROGRAM_ID,
    amount,
  });
  const signature = await send(connection, [ix], payer.publicKey, [payer]);
  const after = await snapshot();
  return {
    ok: true,
    action: "funded",
    amount: amount.toString(),
    signature,
    vault_usdc: after.vault_usdc,
  };
};

const attest = async () => {
  const state = await snapshot();
  const now = Math.floor(Date.now() / 1000);
  const expiresAt = state.attestation_expires_at;
  const force = process.argv.includes("--force");
  if (!force && expiresAt && expiresAt - now > 180) {
    return { ok: true, action: "attestation-fresh", expires_at: expiresAt, now };
  }
  const mandateAi = await retry(
    () => connection.getAccountInfo(MANDATE, "confirmed"),
    "getAccountInfo(mandate)",
  );
  const info = decodeMandateInfo(mandateAi);
  const seq = state.attestation_seq ? BigInt(state.attestation_seq) + 1n : 1n;
  const payer = kp(PAYER_KEYPAIR);
  const registrar = kp(REGISTRAR_KEYPAIR);
  const ix = ixAttest({
    registrar: registrar.publicKey,
    mandate: MANDATE,
    attestation,
    codeHash: info.codeHash,
    quoteSha256: crypto.randomBytes(32),
    issuedAt: now - 1,
    expiresAt: now + 1800,
    seq,
  });
  const signature = await send(connection, [ix], payer.publicKey, [registrar, payer]);
  const after = await snapshot();
  return {
    ok: true,
    action: "attested",
    signature,
    seq: seq.toString(),
    expires_at: after.attestation_expires_at,
  };
};

try {
  const command = process.argv[2] || "info";
  if (command === "info") {
    process.stdout.write(`${JSON.stringify(await snapshot())}\n`);
  } else if (command === "fund") {
    process.stdout.write(`${JSON.stringify(await fund())}\n`);
  } else if (command === "attest") {
    process.stdout.write(`${JSON.stringify(await attest())}\n`);
  } else if (command === "ensure-atas") {
    process.stdout.write(`${JSON.stringify(await ensureAtas())}\n`);
  } else {
    process.stdout.write(
      `${JSON.stringify({ ok: false, error: `unknown command ${command}` })}\n`,
    );
    process.exitCode = 2;
  }
} catch (err) {
  process.stdout.write(
    `${JSON.stringify({ ok: false, error: String(err?.message || err) })}\n`,
  );
  process.exitCode = 1;
}
