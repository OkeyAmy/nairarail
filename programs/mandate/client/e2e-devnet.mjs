#!/usr/bin/env node
// Devnet end-to-end run (no TEE). Zero-cost: public devnet RPC + faucet only.
//
// The payer keypair must live OUTSIDE the repo (default
// ~/.config/solana/dev3hack/devnet-owner.json). If the faucet is rate-limited
// this script exits 3 and prints the exact blocker; it never asks for funds.

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
import { Connection, Keypair } from "@solana/web3.js";
import { PROGRAM_ID, SOL } from "./lib.mjs";
import { runE2E } from "./flow.mjs";

const url = process.env.DEVNET_RPC || "https://api.devnet.solana.com";
const payerPath =
  process.env.DEVNET_KEYPAIR ||
  path.join(os.homedir(), ".config/solana/dev3hack/devnet-owner.json");
const out = process.env.EVIDENCE_DIR || path.resolve(HERE, "../../../evidence/A2");
fs.mkdirSync(out, { recursive: true });

if (!fs.existsSync(payerPath)) {
  console.error(
    `BLOCKER: devnet payer keypair not found at ${payerPath}\n` +
      `Create one with: solana-keygen new --no-bip39-passphrase -o ${payerPath}\n` +
      `then fund it from the free devnet faucet (solana airdrop 2 --url devnet).`,
  );
  process.exit(3);
}
const owner = Keypair.fromSecretKey(Uint8Array.from(JSON.parse(fs.readFileSync(payerPath, "utf8"))));
const connection = new Connection(url, { commitment: "confirmed" });

console.log(`devnet RPC ${url}`);
console.log(`payer ${owner.publicKey.toBase58()}`);

let balance = await connection.getBalance(owner.publicKey);
console.log(`payer balance ${balance / 1e9} SOL`);

async function tryAirdrop(pubkey, sol, attempts = 8) {
  for (let i = 0; i < attempts; i++) {
    try {
      const sig = await connection.requestAirdrop(pubkey, Number(SOL(sol)));
      const conf = await connection.confirmTransaction(sig, "confirmed");
      if (conf.value.err) throw new Error(JSON.stringify(conf.value.err));
      return sig;
    } catch (e) {
      console.log(`  airdrop attempt ${i + 1}/${attempts} failed: ${String(e.message || e).slice(0, 160)}`);
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
  return null;
}

if (balance < Number(SOL(1.5))) {
  console.log("payer balance low; requesting a free devnet airdrop");
  const sig = await tryAirdrop(owner.publicKey, 2);
  if (!sig) {
    console.error(
      "BLOCKER: devnet faucet refused the airdrop after 8 attempts (rate limit). " +
        "No funds were paid for. Re-run later, or fund the keypair from a free faucet. " +
        "The local-validator suite is complete and is the P2 evidence of record.",
    );
    process.exit(3);
  }
  balance = await connection.getBalance(owner.publicKey);
  console.log(`payer balance now ${balance / 1e9} SOL`);
}

const agent = Keypair.generate();
const registrar = Keypair.generate();
const destination = Keypair.generate();
for (const kp of [agent, registrar, destination]) {
  const sig = await tryAirdrop(kp.publicKey, 0.5, 3);
  if (!sig) {
    console.error(`BLOCKER: could not fund ${kp.publicKey.toBase58()} on devnet (faucet rate limit).`);
    process.exit(3);
  }
}

const result = await runE2E({ connection, owner, agent, registrar, destination });
const explorer = (sig) => `https://explorer.solana.com/tx/${sig}?cluster=devnet`;
const evidence = {
  cluster: "devnet",
  rpc: url,
  programId: PROGRAM_ID.toBase58(),
  finishedAt: new Date().toISOString(),
  owner: owner.publicKey.toBase58(),
  agent: agent.publicKey.toBase58(),
  ...result,
  explorer: result.steps
    .filter((s) => s.signature)
    .map((s) => ({ step: s.step, status: s.status, url: explorer(s.signature) })),
};
fs.writeFileSync(path.join(out, "e2e-devnet.json"), JSON.stringify(evidence, null, 2));
console.log(`\nDEVNET E2E complete: ${result.steps.length} steps, evidence in ${out}/e2e-devnet.json`);
