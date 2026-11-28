#!/usr/bin/env node
// Program-layer test suite for the Sealed Mandate program.
//
// Runs against a local validator (or any RPC) that has the mandate and the
// mock-route programs loaded. Every assertion is a real transaction: ALLOW
// cases confirm on chain and prove the lamport delta; DENY cases are submitted
// with skipPreflight and must fail with a specific custom error code.
//
// Usage: node run-tests.mjs [--url http://127.0.0.1:8899] [--out DIR]

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
import {
  Connection, Keypair, PublicKey,
  PROGRAM_ID, MOCK_PROGRAM_ID, NATIVE_MINT, SPACE,
  E, IX, NO_ROUTE, KIND, STATUS,
  SOL,
  mandatePda, vaultPda, trackerPda, logPda, attestPda,
  metasHash, nowTs, rand32,
  ixInitialize, ixDeposit, ixExecute, ixWithdraw, ixFreeze,
  ixUpdatePolicy, ixSetGuardians, ixLogAnchor, ixSetLimits,
  ixAddDestination, ixRemoveDestination, ixAddProgram, ixRemoveProgram,
  ixSetRoute, ixRemoveRoute, ixSetWindow, ixSetAttestation,
  ixProposeOwner, ixAcceptOwner, ixGuardianRotateOwner, ixCancelOwnerProposal,
  ixAttest,
  decodeMandateInfo, decodeVault, decodeTracker, decodeLog, decodeAttestation,
  send, sendExpectFail, assertError, customError, airdrop,
} from "./lib.mjs";

// ---------------------------------------------------------------------------
// CLI + output
// ---------------------------------------------------------------------------

function arg(name, fallback) {
  const i = process.argv.indexOf(name);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}
const RPC = arg("--url", process.env.RPC_URL || "http://127.0.0.1:8899");
const OUT = arg("--out", process.env.EVIDENCE_DIR || path.resolve(HERE, "../../../evidence/A2"));
fs.mkdirSync(OUT, { recursive: true });

const conn = new Connection(RPC, { commitment: "confirmed" });
const startedAt = new Date().toISOString();
const results = [];
const txLog = [];

function pass(name, detail = {}, signature = null) {
  results.push({ name, status: "PASS", detail, signature, at: new Date().toISOString() });
  console.log(`PASS  ${name}${signature ? `  (${signature.slice(0, 16)}…)` : ""}  ${JSON.stringify(detail)}`);
  if (signature) txLog.push({ name, signature, error: null });
}
function fail(name, error) {
  results.push({ name, status: "FAIL", error: String(error?.stack || error) });
  console.error(`FAIL  ${name}\n${error?.stack || error}`);
}
function eq(actual, expected, what) {
  if (actual !== expected) throw new Error(`${what}: expected ${expected}, got ${actual}`);
}
function eqBig(actual, expected, what) {
  if (BigInt(actual) !== BigInt(expected)) throw new Error(`${what}: expected ${expected}, got ${actual}`);
}
function ok(cond, what) {
  if (!cond) throw new Error(what);
}
function lamportsEq(actual, expected, what) {
  // exact equality on lamports; BigInt to avoid float rounding
  if (BigInt(actual) !== BigInt(expected)) throw new Error(`${what}: expected ${expected} got ${actual}`);
}

// ---------------------------------------------------------------------------
// Helpers bound to the main mandate
// ---------------------------------------------------------------------------

let M; // main context

async function account(addr) {
  return conn.getAccountInfo(addr);
}
async function mandateState(addr = M.mandate) {
  return decodeMandateInfo(await account(addr));
}
async function trackerState(addr = M.tracker) {
  return decodeTracker(await account(addr));
}
async function vaultState(addr = M.vault) {
  return decodeVault(await account(addr));
}
async function nextSeq() {
  return (await trackerState()).intentSeq + 1n;
}
async function version(addr = M.mandate) {
  return (await mandateState(addr)).version;
}

async function expectDeny(name, ixs, payer, signers, code) {
  const r = await sendExpectFail(conn, ixs, payer, signers);
  const ce = assertError(r, code, name);
  txLog.push({ name, signature: r.sig, error: r.err });
  const errLine = r.logs.find((l) => l.includes("custom program error")) || "";
  pass(name, { rejectedWith: ce.name, code: ce.code, errorLine: errLine.trim(), logs: r.logs.slice(-4) }, r.sig);
  return r;
}

async function expectAllow(name, ixs, payer, signers, detail = {}) {
  const sig = await send(conn, ixs, payer, signers);
  const info = await conn.getTransaction(sig, { commitment: "confirmed", maxSupportedTransactionVersion: 0 });
  ok(info, "confirmed transaction not found");
  pass(name, { ...detail, logs: info.meta.logMessages.filter((l) => l.includes("MANDATE_EVENT")) }, sig);
  return { sig, info };
}

// ---------------------------------------------------------------------------
// Suite
// ---------------------------------------------------------------------------

async function main() {
  console.log(`RPC ${RPC}`);
  console.log(`program ${PROGRAM_ID.toBase58()}`);

  // --- keys ---------------------------------------------------------------
  const owner = Keypair.generate();
  const ownerBytes = owner.publicKey;
  const agent = Keypair.generate(); // the "TEE agent" key
  const walletB = Keypair.generate(); // second wallet, no authority
  const dest1 = Keypair.generate();
  const dest2 = Keypair.generate();
  const dest3 = Keypair.generate(); // never allowlisted
  const guardian1 = Keypair.generate();
  const guardian2 = Keypair.generate();
  const guardian3 = Keypair.generate();
  const registrar = Keypair.generate();
  const newOwner = Keypair.generate();

  for (const kp of [owner, agent, walletB, dest1, dest2, dest3, guardian1, guardian2, guardian3, registrar, newOwner]) {
    await airdrop(conn, kp.publicKey, kp === owner ? 40 : 5);
  }

  const codeH1 = rand32();
  const codeH2 = rand32();
  const policyH = rand32();
  const expiry = nowTs(30 * 86400);

  const init = ixInitialize({
    owner: owner.publicKey,
    agent: agent.publicKey,
    codeHash: codeH1,
    policyHash: policyH,
    expiresAt: expiry,
    attestMaxAge: 3600,
  });
  const mandate = init.mandate;
  const vault = vaultPda(mandate);
  const tracker = trackerPda(mandate);
  const log = logPda(mandate);
  const attestation = attestPda(mandate);
  M = { mandate, vault, tracker, log, attestation, owner, agent, dest1, dest2, dest3, registrar };

  // === 1. initialize =====================================================
  {
    const sig = await send(conn, [init.ix], owner.publicKey, [owner]);
    const md = decodeMandateInfo(await account(mandate));
    eq(md.version, 1n, "version");
    ok(md.owner.equals(owner.publicKey), "owner");
    ok(md.agent.equals(agent.publicKey), "agent_signer");
    eq(md.status, STATUS.Active, "status");
    ok(Buffer.from(md.codeHash).equals(codeH1), "code_hash pin");
    eq(md.attestation.mode, 1, "attestation mode default");
    ok(md.attestation.registrar.equals(owner.publicKey), "default registrar=owner");
    const v = decodeVault(await account(vault));
    ok(v.mint.equals(NATIVE_MINT), "vault mint");
    lamportsEq(v.rentExemptMin, (await conn.getAccountInfo(vault)).lamports, "vault starts rent-exempt");
    const t = decodeTracker(await account(tracker));
    eq(t.intentSeq, 0n, "tracker seq 0");
    const l = decodeLog(await account(log));
    eq(l.total, 0n, "log total 0");
    eq((await account(attestation)).data.length, SPACE.attestation, "attestation space");
    pass("T01 initialize creates Mandate+Vault+SpendTracker+LogAnchor+Attestation", {
      version: "1", status: "Active", accounts: 5,
    }, sig);
  }

  // === 2. policy setup ===================================================
  await expectAllow("T02 set_attestation pins a registrar (mode=1)",
    [ixSetAttestation({ owner: ownerBytes, mandate, expectedVersion: await version(), mode: 1, registrar: registrar.publicKey, maxAgeSecs: 3600 })],
    ownerBytes, [owner]);

  await expectAllow("T03 registrar attests code hash H1",
    [ixAttest({ registrar: registrar.publicKey, mandate, attestation, codeHash: codeH1, quoteSha256: rand32(), issuedAt: nowTs(-5), expiresAt: nowTs(1800), seq: 1n })],
    registrar.publicKey, [registrar]);

  await expectAllow("T04 set_limits 0.1 SOL/tx, 10 SOL/24h, no approval",
    [ixSetLimits({ owner: ownerBytes, mandate, expectedVersion: await version(), mint: NATIVE_MINT, perTxMax: SOL(0.1), windowCap: SOL(10), approvalThreshold: 0n })],
    ownerBytes, [owner]);

  await expectAllow("T05 add_destination d1",
    [ixAddDestination({ owner: ownerBytes, mandate, expectedVersion: await version(), destination: dest1.publicKey })],
    ownerBytes, [owner]);
  await expectAllow("T06 add_destination d2",
    [ixAddDestination({ owner: ownerBytes, mandate, expectedVersion: await version(), destination: dest2.publicKey })],
    ownerBytes, [owner]);

  const disc = Buffer.from([1, 2, 3, 4, 5, 6, 7, 8]);
  const routeMetas = [{ pubkey: dest1.publicKey, isSigner: false, isWritable: false }];
  const routeHash = metasHash(routeMetas);
  await expectAllow("T07 add_program mock-route (discriminator pinned by owner)",
    [ixAddProgram({ owner: ownerBytes, mandate, expectedVersion: await version(), programId: MOCK_PROGRAM_ID, discriminator: disc })],
    ownerBytes, [owner]);
  await expectAllow("T08 set_route 1 -> mock-route with exact metas hash",
    [ixSetRoute({ owner: ownerBytes, mandate, expectedVersion: await version(), routeId: 1, programId: MOCK_PROGRAM_ID, metasHash: routeHash })],
    ownerBytes, [owner]);

  // === 3. funding =======================================================
  {
    const before = (await account(vault)).lamports;
    const { sig } = await expectAllow("T09 deposit 1 SOL into the vault",
      [ixDeposit({ depositor: ownerBytes, vault, amount: SOL(1) })], ownerBytes, [owner]);
    const after = (await account(vault)).lamports;
    lamportsEq(after, before + Number(SOL(1)), "vault lamports after deposit");
    const v = await vaultState();
    eqBig(v.totalDeposited, SOL(1), "total_deposited");
  }

  // === 4. execute: ALLOW at per-tx maximum ==============================
  {
    const before = (await account(vault)).lamports;
    const { sig } = await expectAllow("T10 execute exactly per_tx_max (0.1 SOL) -> ALLOW",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: SOL(0.1), intentSeq: await nextSeq(), policyVersion: await version() })],
      agent.publicKey, [agent], { amount: "0.1 SOL" });
    lamportsEq((await account(vault)).lamports, before - Number(SOL(0.1)), "vault delta");
    const t = await trackerState();
    eqBig(t.intentSeq, 1n, "intent_seq stored");
    eqBig(t.mints[0].used, 1n, "mint slot allocated");
    const spent = t.mints[0].buckets.reduce((a, b) => a + b.amount, 0n);
    eqBig(spent, SOL(0.1), "rolling bucket sum");
  }

  // === 5. per-tx max DENY ==============================================
  await expectDeny("T11 execute per_tx_max + 1 lamport -> DENY PerTxMax",
    [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: SOL(0.1) + 1n, intentSeq: await nextSeq(), policyVersion: await version() })],
    agent.publicKey, [agent], 20);

  // === 6. allowed program CPI ==========================================
  {
    const { info } = await expectAllow("T12 execute with allowlisted route -> CPI runs (mock)",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest2.publicKey, owner: ownerBytes, attestation, amount: SOL(0.1), intentSeq: await nextSeq(), policyVersion: await version(), routeId: 1, routeProgram: MOCK_PROGRAM_ID, routeMetas, cpiData: Buffer.from([9, 9]) })],
      agent.publicKey, [agent]);
    const mockLine = info.meta.logMessages.find((l) => l.includes("MOCK_ROUTE_OK"));
    ok(mockLine, "mock route was invoked");
    ok(mockLine.includes("0102030405060708"), "pinned discriminator reached the CPI");
    pass("T12b CPI used the owner-pinned discriminator", { line: mockLine.trim() });
  }

  // === 7. destination allowlist ========================================
  await expectDeny("T13 execute to non-allowlisted destination -> DENY DestNotAllowed",
    [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest3.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version() })],
    agent.publicKey, [agent], 16);

  // === 8. program allowlist ============================================
  {
    await expectAllow("T14a remove the route program from the allowlist",
      [ixRemoveProgram({ owner: ownerBytes, mandate, expectedVersion: await version(), programId: MOCK_PROGRAM_ID })],
      ownerBytes, [owner]);
    await expectDeny("T14b execute through a route whose program was removed -> DENY ProgramNotAllowed",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest2.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version(), routeId: 1, routeProgram: MOCK_PROGRAM_ID, routeMetas })],
      agent.publicKey, [agent], 17);
    await expectAllow("T14c re-add the program",
      [ixAddProgram({ owner: ownerBytes, mandate, expectedVersion: await version(), programId: MOCK_PROGRAM_ID, discriminator: disc })],
      ownerBytes, [owner]);
  }

  // === 9. deny-by-default for unapproved extra accounts ================
  {
    const ix = ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version() });
    ix.keys.push({ pubkey: dest2.publicKey, isSigner: false, isWritable: false });
    await expectDeny("T15 execute with extra accounts but no route -> DENY InvalidInstruction",
      [ix], agent.publicKey, [agent], 1);
  }

  // === 10. metas hash tamper ===========================================
  await expectDeny("T16 execute route with tampered metas -> DENY MetasHashMismatch",
    [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest2.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version(), routeId: 1, routeProgram: MOCK_PROGRAM_ID, routeMetas: [{ pubkey: dest3.publicKey, isSigner: false, isWritable: false }] })],
    agent.publicKey, [agent], 19);

  // === 11. replay ======================================================
  {
    const seq = (await trackerState()).intentSeq;
    await expectDeny("T17 replayed intent_seq -> DENY IntentSeqNotMonotonic",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: seq, policyVersion: await version() })],
      agent.publicKey, [agent], 25);
  }

  // === 12. approval threshold =========================================
  {
    await expectAllow("T18a set approval threshold 0.02 SOL",
      [ixSetLimits({ owner: ownerBytes, mandate, expectedVersion: await version(), mint: NATIVE_MINT, perTxMax: SOL(0.1), windowCap: SOL(10), approvalThreshold: SOL(0.02) })],
      ownerBytes, [owner]);
    await expectDeny("T18b execute above threshold without owner signature -> DENY ApprovalRequired",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: SOL(0.03), intentSeq: await nextSeq(), policyVersion: await version() })],
      agent.publicKey, [agent], 22);
    await expectAllow("T18c same amount with the owner co-signing -> ALLOW",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: SOL(0.03), intentSeq: await nextSeq(), policyVersion: await version(), ownerSigns: true })],
      agent.publicKey, [agent, owner]);
  }

  // === 13. freeze =====================================================
  {
    await expectAllow("T19a owner freezes",
      [ixFreeze({ signer: ownerBytes, mandate, frozen: true })], ownerBytes, [owner]);
    await expectDeny("T19b execute while frozen -> DENY MandateFrozen",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version() })],
      agent.publicKey, [agent], 7);
    const before = (await account(dest2.publicKey)).lamports;
    await expectAllow("T19c owner can still withdraw while frozen (exit guarantee)",
      [ixWithdraw({ owner: ownerBytes, mandate, vault, destination: dest2.publicKey, amount: SOL(0.2) })], ownerBytes, [owner]);
    lamportsEq((await account(dest2.publicKey)).lamports, before + Number(SOL(0.2)), "withdraw delta");
  }

  // === 14. guardian freeze / unfreeze asymmetry =======================
  {
    await expectAllow("T20a owner unfreezes",
      [ixFreeze({ signer: ownerBytes, mandate, frozen: false })], ownerBytes, [owner]);
    await expectAllow("T20b set 2-of-3 guardians",
      [ixSetGuardians({ owner: ownerBytes, mandate, expectedVersion: await version(), guardians: [guardian1.publicKey, guardian2.publicKey, guardian3.publicKey], threshold: 2 })],
      ownerBytes, [owner]);
    await expectAllow("T20c one guardian may freeze (protective asymmetry)",
      [ixFreeze({ signer: guardian1.publicKey, mandate, frozen: true })], guardian1.publicKey, [guardian1]);
    await expectDeny("T20d a guardian may NOT unfreeze -> DENY OwnerMismatch",
      [ixFreeze({ signer: guardian1.publicKey, mandate, frozen: false })], guardian1.publicKey, [guardian1], 5);
    await expectAllow("T20e owner unfreezes",
      [ixFreeze({ signer: ownerBytes, mandate, frozen: false })], ownerBytes, [owner]);
  }

  // === 15. second-wallet rejection (test:c10) =========================
  {
    await expectDeny("T21a second wallet cannot update_policy -> DENY OwnerMismatch",
      [ixUpdatePolicy({ owner: walletB.publicKey, mandate, expectedVersion: await version(), codeHash: rand32(), policyHash: rand32(), expiresAt: nowTs(30 * 86400) })],
      walletB.publicKey, [walletB], 5);
    await expectDeny("T21b second wallet cannot freeze -> DENY GuardianNotAuthorized",
      [ixFreeze({ signer: walletB.publicKey, mandate, frozen: true })], walletB.publicKey, [walletB], 44);
    await expectDeny("T21c second wallet cannot withdraw -> DENY OwnerMismatch",
      [ixWithdraw({ owner: walletB.publicKey, mandate, vault, destination: walletB.publicKey, amount: 1000n })],
      walletB.publicKey, [walletB], 5);
    // The owner account passed as a non-signer must fail the program's own
    // signer check (the runtime would reject a declared-but-missing signature).
    const { TransactionInstruction } = await import("@solana/web3.js");
    const noSigWithdraw = new TransactionInstruction({
      programId: PROGRAM_ID,
      keys: [
        { pubkey: ownerBytes, isSigner: false, isWritable: false },
        { pubkey: mandate, isSigner: false, isWritable: false },
        { pubkey: vault, isSigner: false, isWritable: true },
        { pubkey: dest1.publicKey, isSigner: false, isWritable: true },
      ],
      data: Buffer.from([IX.withdraw, 0, 0, 0, 0, 0, 0, 0, 0]),
    });
    await expectDeny("T21d withdraw with the owner account as a non-signer -> DENY NotSigner",
      [noSigWithdraw], walletB.publicKey, [walletB], 45);
    await expectDeny("T21e agent cannot withdraw -> DENY OwnerMismatch",
      [ixWithdraw({ owner: agent.publicKey, mandate, vault, destination: agent.publicKey, amount: 1000n })],
      agent.publicKey, [agent], 5);
  }

  // === 16. log anchoring ==============================================
  {
    const root1 = rand32();
    const root2 = rand32();
    await expectAllow("T22a agent anchors root 1 (event_count=10)",
      [ixLogAnchor({ signer: agent.publicKey, mandate, log, root: root1, eventCount: 10n, firstSeq: 1n, lastSeq: 10n })],
      agent.publicKey, [agent]);
    await expectDeny("T22b agent cannot rewind the log (event_count=9) -> DENY LogNotMonotonic",
      [ixLogAnchor({ signer: agent.publicKey, mandate, log, root: rand32(), eventCount: 9n, firstSeq: 1n, lastSeq: 9n })],
      agent.publicKey, [agent], 39);
    await expectDeny("T22c third party cannot write the log -> DENY Unauthorized",
      [ixLogAnchor({ signer: dest1.publicKey, mandate, log, root: rand32(), eventCount: 11n, firstSeq: 1n, lastSeq: 11n })],
      dest1.publicKey, [dest1], 4);
    await expectAllow("T22d owner anchors root 2 (event_count=11)",
      [ixLogAnchor({ signer: ownerBytes, mandate, log, root: root2, eventCount: 11n, firstSeq: 1n, lastSeq: 11n })],
      ownerBytes, [owner]);
    const l = decodeLog(await account(log));
    ok(Buffer.from(l.entries[0].root).equals(root1), "entry 0 root");
    ok(Buffer.from(l.entries[1].root).equals(root2), "entry 1 root");
    eqBig(l.total, 11n, "log total");
    eq(l.nextIndex, 2, "ring cursor");
    pass("T22e anchored roots are stored and the ring cursor is program-controlled", {
      total: "11", nextIndex: 2,
    });
  }

  // === 17. attestation gate ===========================================
  {
    await expectAllow("T23a registrar attests a different code hash H2",
      [ixAttest({ registrar: registrar.publicKey, mandate, attestation, codeHash: codeH2, quoteSha256: rand32(), issuedAt: nowTs(-1), expiresAt: nowTs(1800), seq: 2n })],
      registrar.publicKey, [registrar]);
    await expectDeny("T23b execute with a mismatched attested code hash -> DENY AttestationCodeMismatch",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version() })],
      agent.publicKey, [agent], 13);
    await expectAllow("T23c re-attest H1 restores spending",
      [ixAttest({ registrar: registrar.publicKey, mandate, attestation, codeHash: codeH1, quoteSha256: rand32(), issuedAt: nowTs(-1), expiresAt: nowTs(1800), seq: 3n })],
      registrar.publicKey, [registrar]);
    await expectAllow("T23d execute within a fresh attestation -> ALLOW",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version() })],
      agent.publicKey, [agent]);
  }

  // === 18. attestation expiry =========================================
  {
    await expectAllow("T24a registrar issues a 2-second attestation",
      [ixAttest({ registrar: registrar.publicKey, mandate, attestation, codeHash: codeH1, quoteSha256: rand32(), issuedAt: nowTs(0), expiresAt: nowTs(2), seq: 4n })],
      registrar.publicKey, [registrar]);
    await new Promise((r) => setTimeout(r, 3200));
    await expectDeny("T24b execute after the attestation expired -> DENY AttestationExpired",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version() })],
      agent.publicKey, [agent], 12);
    await expectAllow("T24c fresh attestation restores spending",
      [ixAttest({ registrar: registrar.publicKey, mandate, attestation, codeHash: codeH1, quoteSha256: rand32(), issuedAt: nowTs(-1), expiresAt: nowTs(1800), seq: 5n })],
      registrar.publicKey, [registrar]);
  }

  // === 19. SAS mode fails closed ======================================
  {
    await expectAllow("T25a owner sets attestation mode to SAS (reserved)",
      [ixSetAttestation({ owner: ownerBytes, mandate, expectedVersion: await version(), mode: 2, registrar: registrar.publicKey, maxAgeSecs: 3600 })],
      ownerBytes, [owner]);
    await expectDeny("T25b execute fails closed while the SAS adapter is not implemented -> DENY AttestationModeUnsupported",
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: dest1.publicKey, owner: ownerBytes, attestation, amount: 1000n, intentSeq: await nextSeq(), policyVersion: await version() })],
      agent.publicKey, [agent], 14);
    await expectAllow("T25c restore registrar mode",
      [ixSetAttestation({ owner: ownerBytes, mandate, expectedVersion: await version(), mode: 1, registrar: registrar.publicKey, maxAgeSecs: 3600 })],
      ownerBytes, [owner]);
    await expectAllow("T25d re-attest",
      [ixAttest({ registrar: registrar.publicKey, mandate, attestation, codeHash: codeH1, quoteSha256: rand32(), issuedAt: nowTs(-1), expiresAt: nowTs(1800), seq: 6n })],
      registrar.publicKey, [registrar]);
  }

  // === 20. exactly-at-cap ALLOW / cap+1 DENY + leaked key ==============
  {
    const capOwner = owner.publicKey; // reuse owner as payer; separate mandate
    const capAgent = Keypair.generate();
    await airdrop(conn, capAgent.publicKey, 2);
    const capInit = ixInitialize({ owner: capOwner, agent: capAgent.publicKey, codeHash: codeH1, policyHash: policyH, expiresAt: nowTs(30 * 86400), attestMaxAge: 3600 });
    const cm = capInit.mandate;
    const cv = vaultPda(cm), ct = trackerPda(cm), ca = attestPda(cm);
    await expectAllow("T26a initialize cap mandate", [capInit.ix], capOwner, [owner]);
    await expectAllow("T26b pin registrar", [ixSetAttestation({ owner: capOwner, mandate: cm, expectedVersion: 1n, mode: 1, registrar: registrar.publicKey, maxAgeSecs: 3600 })], capOwner, [owner]);
    await expectAllow("T26c attest", [ixAttest({ registrar: registrar.publicKey, mandate: cm, attestation: ca, codeHash: codeH1, quoteSha256: rand32(), issuedAt: nowTs(-1), expiresAt: nowTs(1800), seq: 1n })], registrar.publicKey, [registrar]);
    await expectAllow("T26d limits: 0.1 per tx, 0.5 per 24h",
      [ixSetLimits({ owner: capOwner, mandate: cm, expectedVersion: 2n, mint: NATIVE_MINT, perTxMax: SOL(0.1), windowCap: SOL(0.5), approvalThreshold: 0n })], capOwner, [owner]);
    await expectAllow("T26e allow destination d1", [ixAddDestination({ owner: capOwner, mandate: cm, expectedVersion: 3n, destination: dest1.publicKey })], capOwner, [owner]);
    await expectAllow("T26f deposit 1 SOL", [ixDeposit({ depositor: capOwner, vault: cv, amount: SOL(1) })], capOwner, [owner]);

    let seq = 1n;
    for (let i = 0; i < 5; i++) {
      await expectAllow(`T27.${i + 1} execute 0.1 SOL (window spend ${(i + 1) * 0.1} of 0.5) -> ALLOW`,
        [ixExecute({ agent: capAgent.publicKey, mandate: cm, vault: cv, tracker: ct, destination: dest1.publicKey, owner: capOwner, attestation: ca, amount: SOL(0.1), intentSeq: seq++, policyVersion: await version(cm) })],
        capAgent.publicKey, [capAgent]);
    }
    const t = decodeTracker(await account(ct));
    const spent = t.mints[0].buckets.reduce((a, b) => a + b.amount, 0n);
    eqBig(spent, SOL(0.5), "window total exactly at cap");
    pass("T27.6 window total is exactly the 0.5 SOL cap (equality is allowed)");

    await expectDeny("T28a leaked agent key: direct execute per_tx_max + 0.1 SOL -> DENY PerTxMax",
      [ixExecute({ agent: capAgent.publicKey, mandate: cm, vault: cv, tracker: ct, destination: dest1.publicKey, owner: capOwner, attestation: ca, amount: SOL(0.2), intentSeq: seq++, policyVersion: await version(cm) })],
      capAgent.publicKey, [capAgent], 20);
    await expectDeny("T28b leaked agent key: direct execute 1 lamport past the 24h cap -> DENY WindowCap",
      [ixExecute({ agent: capAgent.publicKey, mandate: cm, vault: cv, tracker: ct, destination: dest1.publicKey, owner: capOwner, attestation: ca, amount: 1n, intentSeq: seq++, policyVersion: await version(cm) })],
      capAgent.publicKey, [capAgent], 21);
    const cvState = decodeVault(await account(cv));
    lamportsEq((await account(cv)).lamports, cvState.rentExemptMin + SOL(0.5), "vault holds exactly rent + 0.5 after the cap");
  }

  // === 21. expiry =====================================================
  {
    const expAgent = Keypair.generate();
    await airdrop(conn, expAgent.publicKey, 2);
    const init = ixInitialize({ owner: ownerBytes, agent: expAgent.publicKey, codeHash: codeH1, policyHash: policyH, expiresAt: nowTs(30 * 86400), attestMaxAge: 3600 });
    const em = init.mandate;
    const ev = vaultPda(em), et = trackerPda(em), ea = attestPda(em);
    await expectAllow("T29a initialize a mandate that expires in 3s", [init.ix], ownerBytes, [owner]);
    await expectAllow("T29b pin registrar", [ixSetAttestation({ owner: ownerBytes, mandate: em, expectedVersion: 1n, mode: 1, registrar: registrar.publicKey, maxAgeSecs: 3600 })], ownerBytes, [owner]);
    await expectAllow("T29c attest", [ixAttest({ registrar: registrar.publicKey, mandate: em, attestation: ea, codeHash: codeH1, quoteSha256: rand32(), issuedAt: nowTs(-1), expiresAt: nowTs(1800), seq: 1n })], registrar.publicKey, [registrar]);
    await expectAllow("T29d limits", [ixSetLimits({ owner: ownerBytes, mandate: em, expectedVersion: 2n, mint: NATIVE_MINT, perTxMax: SOL(0.1), windowCap: SOL(1), approvalThreshold: 0n })], ownerBytes, [owner]);
    await expectAllow("T29e allow destination", [ixAddDestination({ owner: ownerBytes, mandate: em, expectedVersion: 3n, destination: dest1.publicKey })], ownerBytes, [owner]);
    await expectAllow("T29f deposit", [ixDeposit({ depositor: ownerBytes, vault: ev, amount: SOL(0.5) })], ownerBytes, [owner]);
    await expectAllow("T29g set expiry to now+2 via owner update_policy",
      [ixUpdatePolicy({ owner: ownerBytes, mandate: em, expectedVersion: await version(em), codeHash: codeH1, policyHash: policyH, expiresAt: nowTs(2) })], ownerBytes, [owner]);
    await new Promise((r) => setTimeout(r, 4200));
    await expectDeny("T29h execute after expiry -> DENY MandateExpired",
      [ixExecute({ agent: expAgent.publicKey, mandate: em, vault: ev, tracker: et, destination: dest1.publicKey, owner: ownerBytes, attestation: ea, amount: 1000n, intentSeq: 1n, policyVersion: await version(em) })],
      expAgent.publicKey, [expAgent], 8);
  }

  // === 22. owner rotation hooks =======================================
  {
    await expectAllow("T30a propose owner rotation to a new wallet",
      [ixProposeOwner({ owner: ownerBytes, mandate, expectedVersion: await version(), newOwner: newOwner.publicKey, executeAfter: nowTs(2) })],
      ownerBytes, [owner]);
    await expectDeny("T30b new owner cannot accept before the timelock -> DENY TimelockNotElapsed",
      [ixAcceptOwner({ newOwner: newOwner.publicKey, mandate })], newOwner.publicKey, [newOwner], 31);
    await new Promise((r) => setTimeout(r, 3200));
    await expectAllow("T30c new owner accepts after the timelock",
      [ixAcceptOwner({ newOwner: newOwner.publicKey, mandate })], newOwner.publicKey, [newOwner]);
    eq((await mandateState()).owner.toBase58(), newOwner.publicKey.toBase58(), "owner rotated");
    await expectDeny("T30d the old owner can no longer withdraw -> DENY OwnerMismatch",
      [ixWithdraw({ owner: ownerBytes, mandate, vault, destination: dest1.publicKey, amount: 1000n })],
      ownerBytes, [owner], 5);
  }

  // === 23. guardian rotation proposal =================================
  {
    const gnew = Keypair.generate();
    await expectDeny("T31a a single guardian cannot rotate the owner (2-of-3) -> DENY GuardianNotAuthorized",
      [ixGuardianRotateOwner({ mandate, guardians: [guardian1.publicKey], newOwner: gnew.publicKey, executeAfter: nowTs(8 * 86400) })],
      guardian1.publicKey, [guardian1], 44);
    await expectAllow("T31b 2-of-3 guardians propose a rotation with a 7-day timelock",
      [ixGuardianRotateOwner({ mandate, guardians: [guardian1.publicKey, guardian2.publicKey], newOwner: gnew.publicKey, executeAfter: nowTs(8 * 86400) })],
      guardian1.publicKey, [guardian1, guardian2]);
    await expectDeny("T31c a guardian proposal with a shorter timelock -> DENY TimelockNotElapsed",
      [ixGuardianRotateOwner({ mandate, guardians: [guardian1.publicKey, guardian2.publicKey], newOwner: gnew.publicKey, executeAfter: nowTs(3600) })],
      guardian1.publicKey, [guardian1, guardian2], 31);
  }

  // === 24. reserved migrate hook ======================================
  {
    const { TransactionInstruction } = await import("@solana/web3.js");
    const ix = new TransactionInstruction({
      programId: PROGRAM_ID,
      keys: [
        { pubkey: newOwner.publicKey, isSigner: true, isWritable: false },
        { pubkey: mandate, isSigner: false, isWritable: true },
      ],
      data: Buffer.from([IX.migrate]),
    });
    await expectDeny("T32 reserved migrate hook fails closed -> DENY MigrationNotEnabled",
      [ix], newOwner.publicKey, [newOwner], 32);
  }

  // --- summary ---------------------------------------------------------
  const failed = results.filter((r) => r.status === "FAIL");
  const summary = {
    startedAt,
    finishedAt: new Date().toISOString(),
    rpc: RPC,
    programId: PROGRAM_ID.toBase58(),
    mockProgramId: MOCK_PROGRAM_ID.toBase58(),
    mandate: mandate.toBase58(),
    results,
    transactions: txLog,
    passed: results.filter((r) => r.status === "PASS").length,
    failed: failed.length,
  };
  fs.writeFileSync(path.join(OUT, "local-tests.json"), JSON.stringify(summary, null, 2));
  fs.writeFileSync(
    path.join(OUT, "local-tests.txt"),
    results.map((r) => `${r.status} ${r.name}${r.signature ? " sig=" + r.signature : ""}${r.error ? "\n  " + r.error : ""}`).join("\n") + "\n",
  );
  console.log(`\n${summary.passed} passed, ${summary.failed} failed — evidence in ${OUT}`);
  if (failed.length) process.exit(1);
}

main().catch((e) => {
  console.error("SUITE ABORTED:", e);
  fs.writeFileSync(
    path.join(OUT, "local-tests.json"),
    JSON.stringify({ startedAt, rpc: RPC, aborted: String(e?.stack || e), results, transactions: txLog }, null, 2),
  );
  process.exit(2);
});
