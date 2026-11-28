// Offline probe for the fill builder / inspector / receipt parser.
//
//   node fill_probe.mjs build [--create]     build an unsigned fill, no RPC
//   node fill_probe.mjs inspect              build, re-parse, inspect
//   node fill_probe.mjs refuse --mode M      build a tampered tx, prove refusal
//                                            M = amount | extra | destination
//   node fill_probe.mjs parse --file F       parse a parsed-tx JSON fixture
//
// No transaction is sent. No secret is printed. Prints one JSON object.

import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  CNGN_MINT,
  ChainError,
  MANDATE_PROGRAM_ID,
  USDC_MINT,
  ataFor,
  buildFill,
  buildVaultFill,
  inspectFillTx,
  inspectVaultFillTx,
  parseReceiptTx,
  postSendOutcome,
  sha256Hex,
  TOKEN_2022_PROGRAM_ID,
  TOKEN_PROGRAM_ID,
  vaultTokenPda,
} from "../../chain/fill.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const requireFromHere = createRequire(import.meta.url);
const WEB3_PATH = path.resolve(
  HERE,
  "../../../programs/mandate/client/node_modules/@solana/web3.js",
);
const web3 = (() => {
  try {
    return requireFromHere("@solana/web3.js");
  } catch {
    return requireFromHere(WEB3_PATH);
  }
})();
const { Keypair, PublicKey, Transaction, TransactionInstruction, SystemProgram } = web3;

const env = process.env;
const BLOCKHASH = "EkSnNWid2cvwEVnVx9aBqawnmiCNiDgp3gUdkDPTKN1N";
const USDC = 100_000n; // 0.1 USDC
const CNGN = 137_200_000n; // 137.2 cNGN at 1400 with a 200 bps spread
const RATE_MICRO = 1_400_000_000n;

const kp = (file) =>
  Keypair.fromSecretKey(Uint8Array.from(JSON.parse(fs.readFileSync(file, "utf8"))));

const payer = kp(env.NR_TEST_PAYER_KEYPAIR || "/tmp/giro-test.json");
const desk = kp(env.NR_DESK_KEYPAIR || "/tmp/giro-recipient.json");
const recipient = env.NR_RECIPIENT_WALLET
  ? new PublicKey(env.NR_RECIPIENT_WALLET)
  : kp(env.NR_RECIPIENT_KEYPAIR || "/tmp/giro-recipient2.json").publicKey;

const out = (obj, code = 0) => {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
  process.exit(code);
};

const args = process.argv.slice(2);
const command = args[0] || "build";
const flag = (name) => args.includes(`--${name}`);
const option = (name) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : null;
};

const baseBuild = async (createAll = false) =>
  buildFill({
    payer: payer.publicKey,
    desk: desk.publicKey,
    recipient,
    usdc: USDC,
    cngn: CNGN,
    rateMicro: RATE_MICRO,
    nonce: "q_probe0001",
    blockhash: BLOCKHASH,
    lastValidBlockHeight: 111_111,
    now: Date.parse("2026-11-28T12:00:00.000Z"),
    accountExists: async (key) => {
      if (!createAll) return true;
      const payerUsdc = ataFor(payer.publicKey, USDC_MINT, TOKEN_PROGRAM_ID);
      return key.equals(payerUsdc); // desk USDC + recipient cNGN are missing
    },
  });

// Vault mode uses the deployed devnet mandate. No keypair is needed here: the
// agent/owner are public keys and the transaction is never signed.
const VAULT_MANDATE = env.NR_MANDATE || "3yPe3MWdbwCqAYVMhib7H5Kc54G5jyq5th7Z4wVZoNZy";
const VAULT_AGENT = env.NR_AGENT_WALLET || "H26vhtKFFhHrg4azsQtAzZ9NGi7h9cRaGRkpQ2RVkWLS";
const VAULT_OWNER = env.NR_OWNER || "eawtR1hhW8tckcnheFUnEtsNehwo5NCiW8N9p8drYgq";
const VAULT_CNGN = 140_000_000n; // 140 cNGN for 0.1 USDC
const VAULT_POLICY_VERSION = 4n;
const VAULT_INTENT_SEQ = 2n;

const baseVault = async () => {
  const missing = option("missing-ata");
  const deskUsdc = ataFor(desk.publicKey, USDC_MINT, TOKEN_PROGRAM_ID);
  const recipientCngn = ataFor(recipient, CNGN_MINT, TOKEN_2022_PROGRAM_ID);
  return buildVaultFill({
    mandate: VAULT_MANDATE,
    agent: VAULT_AGENT,
    owner: VAULT_OWNER,
    desk: desk.publicKey,
    recipient,
    usdc: USDC,
    cngn: VAULT_CNGN,
    rateMicro: RATE_MICRO,
    nonce: "q_probe0001",
    blockhash: BLOCKHASH,
    lastValidBlockHeight: 111_111,
    now: Date.parse("2026-11-28T12:00:00.000Z"),
    policyVersion: VAULT_POLICY_VERSION,
    intentSeq: VAULT_INTENT_SEQ,
    accountExists: async (key) => {
      if ((missing === "desk" || missing === "both") && key.equals(deskUsdc)) return false;
      if ((missing === "recipient" || missing === "both") && key.equals(recipientCngn)) return false;
      return true;
    },
  });
};

const summarizeVault = (built) => ({
  ok: true,
  command,
  mode: built.mode,
  mandate: VAULT_MANDATE,
  agent: VAULT_AGENT,
  owner: VAULT_OWNER,
  desk: desk.publicKey.toBase58(),
  recipient: recipient.toBase58(),
  usdc: USDC.toString(),
  cngn: VAULT_CNGN.toString(),
  tx_base64: built.txBase64,
  tx_bytes: Buffer.from(built.txBase64, "base64").length,
  blockhash: built.blockhash,
  last_valid_block_height: built.lastValidBlockHeight,
  memo: built.memoText,
  memo_json: built.memo,
  memo_hash: built.memoHash,
  recomputed_hash: sha256Hex(built.memoText),
  legs: built.legs,
  created: built.created,
  vault: built.vault,
  vault_token: built.vaultToken,
  tracker: built.tracker,
  attestation: built.attestation,
  policy_version: built.policyVersion,
  intent_seq: built.intentSeq,
  required_signatures: built.tx.compileMessage().header.numRequiredSignatures,
  signer_keys: built.tx.signatures.map((s) => s.publicKey.toBase58()),
  instruction_programs: built.tx.instructions.map((ix) => ix.programId.toBase58()),
});

const summarize = (built) => ({
  ok: true,
  command,
  payer: payer.publicKey.toBase58(),
  desk: desk.publicKey.toBase58(),
  recipient: recipient.toBase58(),
  usdc: USDC.toString(),
  cngn: CNGN.toString(),
  rate_micro: RATE_MICRO.toString(),
  tx_base64: built.txBase64,
  tx_bytes: Buffer.from(built.txBase64, "base64").length,
  blockhash: built.blockhash,
  last_valid_block_height: built.lastValidBlockHeight,
  memo: built.memoText,
  memo_json: built.memo,
  memo_hash: built.memoHash,
  recomputed_hash: sha256Hex(built.memoText),
  legs: built.legs,
  created: built.created,
  required_signatures: built.tx.compileMessage().header.numRequiredSignatures,
  signer_keys: built.tx.signatures.map((s) => s.publicKey.toBase58()),
  instruction_programs: built.tx.instructions.map((ix) => ix.programId.toBase58()),
});

// Mutate a built fill into something the desk must never co-sign.
const tamper = (tx, mode) => {
  if (mode === "amount") {
    const ix = tx.instructions.find(
      (candidate) =>
        candidate.programId.equals(TOKEN_2022_PROGRAM_ID) && candidate.data[0] === 12,
    );
    const data = Buffer.from(ix.data);
    data.writeBigUInt64LE(BigInt(CNGN) + 1n, 1);
    ix.data = data;
  } else if (mode === "extra") {
    tx.add(
      new TransactionInstruction({
        programId: SystemProgram.programId,
        keys: [
          { pubkey: payer.publicKey, isSigner: true, isWritable: true },
          { pubkey: desk.publicKey, isSigner: false, isWritable: true },
        ],
        data: Buffer.from([2, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0]),
      }),
    );
  } else if (mode === "destination") {
    const ix = tx.instructions.find(
      (candidate) =>
        candidate.programId.equals(TOKEN_2022_PROGRAM_ID) && candidate.data[0] === 12,
    );
    ix.keys[2] = { pubkey: payer.publicKey, isSigner: false, isWritable: true };
  } else {
    throw new Error(`unknown mode ${mode}`);
  }
  return tx;
};

// Mutate a built vault fill into something the desk must never co-sign.
const tamperVault = (tx, mode) => {
  if (mode === "amount") {
    const ix = tx.instructions.find((candidate) =>
      candidate.programId.equals(MANDATE_PROGRAM_ID),
    );
    const data = Buffer.from(ix.data);
    data.writeBigUInt64LE(BigInt(USDC) + 1n, 1);
    ix.data = data;
  } else if (mode === "destination") {
    const ix = tx.instructions.find(
      (candidate) =>
        candidate.programId.equals(TOKEN_2022_PROGRAM_ID) && candidate.data[0] === 12,
    );
    ix.keys[2] = { pubkey: payer.publicKey, isSigner: false, isWritable: true };
  } else if (mode === "extra") {
    tx.add(
      new TransactionInstruction({
        programId: new PublicKey("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"),
        keys: [],
        data: Buffer.from("x", "utf8"),
      }),
    );
  } else if (mode === "program") {
    const ix = tx.instructions.find(
      (candidate) =>
        candidate.programId.equals(TOKEN_2022_PROGRAM_ID) && candidate.data[0] === 12,
    );
    ix.programId = SystemProgram.programId;
  } else if (mode === "memo") {
    const ix = tx.instructions.find((candidate) =>
      candidate.programId.equals(
        new PublicKey("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"),
      ),
    );
    const memo = JSON.parse(ix.data.toString("utf8"));
    memo.usdc = String(BigInt(USDC) + 1n);
    ix.data = Buffer.from(JSON.stringify(memo), "utf8");
  } else {
    throw new Error(`unknown vault tamper mode ${mode}`);
  }
  return tx;
};

try {
  if (command === "build") {
    const built = await baseBuild(flag("create"));
    out(summarize(built));
  } else if (command === "inspect") {
    const built = await baseBuild(false);
    const roundTrip = Transaction.from(Buffer.from(built.txBase64, "base64"));
    const inspected = inspectFillTx(roundTrip, { desk: desk.publicKey, maxUsdc: 50_000_000 });
    out({
      ...summarize(built),
      inspected: {
        payer: inspected.payer,
        desk: inspected.desk,
        recipient: inspected.recipient,
        usdc: inspected.usdc,
        cngn: inspected.cngn,
        fee_payer: inspected.feePayer,
        memo_hash: inspected.memoHash,
        legs: inspected.legs,
      },
    });
  } else if (command === "refuse") {
    const mode = option("mode") || "amount";
    const built = await baseBuild(false);
    const tx = tamper(Transaction.from(Buffer.from(built.txBase64, "base64")), mode);

    const wire = tx.serialize({ requireAllSignatures: false, verifySignatures: false });
    const reloaded = Transaction.from(wire);
    try {
      inspectFillTx(reloaded, { desk: desk.publicKey, maxUsdc: 50_000_000 });
      out({ ok: false, refused: false, reason: "inspector accepted a tampered transaction" }, 1);
    } catch (err) {
      if (err instanceof ChainError && err.code === "SIGNING_REFUSED") {
        out({ ok: true, refused: true, mode, code: err.code, message: err.message });
      } else {
        out({ ok: false, refused: false, reason: err.message }, 1);
      }
    }
  } else if (command === "tamper-tx") {
    const mode = option("mode") || "extra";
    const built = await baseBuild(false);
    const tx = tamper(Transaction.from(Buffer.from(built.txBase64, "base64")), mode);
    const wire = tx.serialize({ requireAllSignatures: false, verifySignatures: false });
    out({ ok: true, mode, tx_base64: wire.toString("base64"), memo_hash: built.memoHash });
  } else if (command === "post-send") {
    // Prove that a failure after the signature exists is never a bare 502.
    const mode = option("mode") || "read";
    const txid = "5".repeat(88);
    const error =
      mode === "read"
        ? new Error("failed to get token account balance")
        : mode === "timeout"
          ? new ChainError("UNKNOWN_OUTCOME", "confirmation timed out", { expired: false })
          : mode === "onchain"
            ? new ChainError("CHAIN_ERROR", "transaction failed on-chain", {
                err: { InstructionError: [1, "Custom"] },
                txid,
              })
            : null;
    if (!error) out({ ok: false, reason: `unknown mode ${mode}` }, 2);
    const envelope = postSendOutcome({ txid, error, cluster: "devnet" });
    out({ ok: true, mode, envelope });
  } else if (command === "vault-build") {
    const built = await baseVault();
    out(summarizeVault(built));
  } else if (command === "vault-inspect") {
    const built = await baseVault();
    const roundTrip = Transaction.from(Buffer.from(built.txBase64, "base64"));
    const inspected = inspectVaultFillTx(roundTrip, {
      desk: desk.publicKey,
      agent: VAULT_AGENT,
      mandate: VAULT_MANDATE,
      owner: VAULT_OWNER,
      maxUsdc: 50_000_000,
    });
    out({
      ...summarizeVault(built),
      inspected: {
        mode: inspected.mode,
        mandate: inspected.mandate,
        agent: inspected.agent,
        owner: inspected.owner,
        desk: inspected.desk,
        recipient: inspected.recipient,
        usdc: inspected.usdc,
        cngn: inspected.cngn,
        fee_payer: inspected.feePayer,
        memo_hash: inspected.memoHash,
        policy_version: inspected.policyVersion,
        intent_seq: inspected.intentSeq,
        legs: inspected.legs,
      },
    });
  } else if (command === "vault-refuse") {
    const mode = option("mode") || "amount";
    const built = await baseVault();
    const tx = tamperVault(
      Transaction.from(Buffer.from(built.txBase64, "base64")),
      mode,
    );
    const wire = tx.serialize({ requireAllSignatures: false, verifySignatures: false });
    const reloaded = Transaction.from(wire);
    try {
      inspectVaultFillTx(reloaded, {
        desk: desk.publicKey,
        agent: VAULT_AGENT,
        mandate: VAULT_MANDATE,
        owner: VAULT_OWNER,
        maxUsdc: 50_000_000,
      });
      out({ ok: false, refused: false, reason: "inspector accepted a tampered transaction" }, 1);
    } catch (err) {
      if (err instanceof ChainError && err.code === "SIGNING_REFUSED") {
        out({ ok: true, refused: true, mode, code: err.code, message: err.message });
      } else {
        out({ ok: false, refused: false, reason: err.message }, 1);
      }
    }
  } else if (command === "vault-missing-ata") {
    // baseVault() throws before returning when an ATA is reported missing.
    await baseVault();
    out({ ok: false, reason: "build did not refuse a missing token account" }, 1);
  } else if (command === "parse") {
    const file = option("file");
    if (!file) out({ ok: false, reason: "--file is required" }, 2);
    const fixture = JSON.parse(fs.readFileSync(path.resolve(process.cwd(), file), "utf8"));
    const parsed = parseReceiptTx(fixture);
    out({
      ok: parsed.checks.err_ok && parsed.checks.amounts_ok && parsed.checks.ata_ok,
      slot: parsed.slot,
      txid: parsed.txid,
      memo: parsed.memo,
      memo_json: parsed.memo_json,
      memo_hash: parsed.memo_hash,
      recomputed_hash: sha256Hex(parsed.memo),
      legs: parsed.legs,
      checks: parsed.checks,
      err: parsed.err,
      memo_count: parsed.memo_count,
    });
  } else {
    out({ ok: false, reason: `unknown command ${command}` }, 2);
  }
} catch (err) {
  if (err instanceof ChainError) {
    out({ ok: false, code: err.code, message: err.message, detail: err.detail }, 1);
  }
  out({ ok: false, code: "PROBE_ERROR", message: String(err?.message || err) }, 1);
}
