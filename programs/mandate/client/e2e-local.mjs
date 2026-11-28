#!/usr/bin/env node
// Local-validator end-to-end run (no TEE): initialize -> deposit -> execute ->
// block over-cap -> freeze -> withdraw. Writes evidence/A2/e2e-local.json.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
import { Connection, Keypair } from "@solana/web3.js";
import { PROGRAM_ID, airdrop } from "./lib.mjs";
import { runE2E } from "./flow.mjs";

function arg(name, fallback) {
  const i = process.argv.indexOf(name);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}
const url = arg("--url", process.env.RPC_URL || "http://127.0.0.1:8899");
const out = process.env.EVIDENCE_DIR || path.resolve(HERE, "../../../evidence/A2");
fs.mkdirSync(out, { recursive: true });

const connection = new Connection(url, { commitment: "confirmed" });
const owner = Keypair.generate();
const agent = Keypair.generate();
const registrar = Keypair.generate();
const destination = Keypair.generate();

for (const [kp, sol] of [[owner, 10], [agent, 2], [registrar, 2], [destination, 1]]) {
  await airdrop(connection, kp.publicKey, sol);
}

const result = await runE2E({ connection, owner, agent, registrar, destination });
const evidence = {
  cluster: "local-validator",
  rpc: url,
  programId: PROGRAM_ID.toBase58(),
  finishedAt: new Date().toISOString(),
  ...result,
};
fs.writeFileSync(path.join(out, "e2e-local.json"), JSON.stringify(evidence, null, 2));
console.log(`\nE2E complete: ${result.steps.length} steps, evidence in ${out}/e2e-local.json`);
