#!/usr/bin/env node
// SPL vault tests for the Sealed Mandate program (tags 23/24/25).
//
// Everything here is real: a real SPL mint is created on a local validator, real
// token accounts are funded, and every ALLOW case confirms with a balance delta
// while every DENY case is submitted with skipPreflight and must fail with a
// specific custom error code.
//
// The token program instructions used by the fixture (InitializeMint2, MintTo,
// CreateIdempotent) are encoded by hand on purpose: the client has no
// @solana/spl-token dependency, and the program under test builds its own
// TransferChecked the same way.
//
// Usage:
//   solana-test-validator --reset --quiet --ledger /tmp/mandate-spl-ledger \
//     --rpc-port 18899 --faucet-port 18897 --gossip-port 18800 \
//     --bpf-program 7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8 \
//       programs/mandate/target/deploy/mandate.so
//   node programs/mandate/tests/spl/run-spl-tests.mjs --url http://127.0.0.1:18899
//
// Nothing is deployed anywhere: local validator only.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));

import {
  Connection, Keypair, PublicKey, SystemProgram, TransactionInstruction,
  PROGRAM_ID, TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID,
  ASSOCIATED_TOKEN_PROGRAM_ID,
  KIND,
  vaultPda, trackerPda, attestPda,
  vaultTokenAccount, associatedTokenAddress,
  ixInitialize, ixAttest, ixSetLimits, ixAddDestination, ixFreeze,
  ixDepositSpl, ixExecuteSpl, ixWithdrawSpl,
  decodeMandateInfo, decodeVault, decodeTracker,
  decodeTokenAccount, decodeMint, tokenBalance,
  send, sendExpectFail, assertError, airdrop, nowTs, rand32,
} from "../../client/lib.mjs";

// ---------------------------------------------------------------------------
// CLI + reporting
// ---------------------------------------------------------------------------

function arg(name, fallback) {
  const i = process.argv.indexOf(name);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}
const RPC = arg("--url", process.env.RPC_URL || "http://127.0.0.1:8899");
const OUT = arg("--out", process.env.SPL_EVIDENCE_DIR || path.resolve(HERE, "out"));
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
function ok(cond, what) {
  if (!cond) throw new Error(what);
}
function eqBig(actual, expected, what) {
  if (BigInt(actual) !== BigInt(expected)) {
    throw new Error(`${what}: expected ${expected}, got ${actual}`);
  }
}
function eq(actual, expected, what) {
  if (actual !== expected) throw new Error(`${what}: expected ${expected}, got ${actual}`);
}

async function expectAllow(name, ixs, payer, signers, detail = {}) {
  const sig = await send(conn, ixs, payer, signers);
  const info = await conn.getTransaction(sig, {
    commitment: "confirmed",
    maxSupportedTransactionVersion: 0,
  });
  ok(info, "confirmed transaction not found");
  ok(info.meta.err == null, `transaction failed: ${JSON.stringify(info.meta.err)}`);
  pass(
    name,
    { ...detail, logs: info.meta.logMessages.filter((l) => l.includes("MANDATE_EVENT")) },
    sig,
  );
  return { sig, info };
}

async function expectDeny(name, ixs, payer, signers, code) {
  const r = await sendExpectFail(conn, ixs, payer, signers);
  const ce = assertError(r, code, name);
  txLog.push({ name, signature: r.sig, error: r.err });
  pass(name, { rejectedWith: ce.name, code: ce.code });
  return r;
}

// ---------------------------------------------------------------------------
// Hand-encoded SPL Token / ATA fixtures
// ---------------------------------------------------------------------------

const u8 = (v) => Buffer.from([v & 0xff]);
const u64 = (v) => {
  const b = Buffer.alloc(8);
  b.writeBigUInt64LE(BigInt(v), 0);
  return b;
};
const key = (pk) => (pk instanceof PublicKey ? pk.toBuffer() : Buffer.from(pk));

const SPL_IX = {
  initializeMint2: 20,
  mintTo: 7,
};

const ATA_IX = { createIdempotent: 1 };

function initializeMint2Ix({ mint, decimals, mintAuthority, freezeAuthority = null, tokenProgram }) {
  const parts = [u8(SPL_IX.initializeMint2), u8(decimals), key(mintAuthority)];
  if (freezeAuthority) {
    parts.push(u8(1), key(freezeAuthority));
  } else {
    parts.push(u8(0));
  }
  return new TransactionInstruction({
    programId: tokenProgram,
    keys: [{ pubkey: mint, isSigner: false, isWritable: true }],
    data: Buffer.concat(parts),
  });
}

function mintToIx({ mint, destination, authority, amount, tokenProgram }) {
  return new TransactionInstruction({
    programId: tokenProgram,
    keys: [
      { pubkey: mint, isSigner: false, isWritable: true },
      { pubkey: destination, isSigner: false, isWritable: true },
      { pubkey: authority, isSigner: true, isWritable: false },
    ],
    data: Buffer.concat([u8(SPL_IX.mintTo), u64(amount)]),
  });
}

function createAtaIx({ payer, ata, owner, mint, tokenProgram, ataProgram }) {
  return new TransactionInstruction({
    programId: ataProgram,
    keys: [
      { pubkey: payer, isSigner: true, isWritable: true },
      { pubkey: ata, isSigner: false, isWritable: true },
      { pubkey: owner, isSigner: false, isWritable: false },
      { pubkey: mint, isSigner: false, isWritable: false },
      { pubkey: SystemProgram.programId, isSigner: false, isWritable: false },
      { pubkey: tokenProgram, isSigner: false, isWritable: false },
    ],
    data: u8(ATA_IX.createIdempotent),
  });
}

/// Create a mint, its rent account, and (optionally) mint `supply` into `to`.
async function makeMint({ payer, decimals = 6, tokenProgram = TOKEN_PROGRAM_ID, supply = 0n, to }) {
  const mint = Keypair.generate();
  const space = 82;
  const rent = await conn.getMinimumBalanceForRentExemption(space);
  const ixs = [
    SystemProgram.createAccount({
      fromPubkey: payer.publicKey,
      newAccountPubkey: mint.publicKey,
      space,
      lamports: rent,
      programId: tokenProgram,
    }),
    initializeMint2Ix({
      mint: mint.publicKey,
      decimals,
      mintAuthority: payer.publicKey,
      tokenProgram,
    }),
  ];
  if (supply > 0n) {
    ixs.push(mintToIx({ mint: mint.publicKey, destination: to, authority: payer.publicKey, amount: supply, tokenProgram }));
  }
  await send(conn, ixs, payer.publicKey, [payer, mint]);
  return mint.publicKey;
}

async function ataFor(payer, owner, mint, tokenProgram = TOKEN_PROGRAM_ID) {
  const ata = associatedTokenAddress(mint, owner, tokenProgram);
  await send(
    conn,
    [createAtaIx({ payer: payer.publicKey, ata, owner, mint, tokenProgram, ataProgram: ASSOCIATED_TOKEN_PROGRAM_ID })],
    payer.publicKey,
    [payer],
  );
  return ata;
}

// ---------------------------------------------------------------------------
// Suite
// ---------------------------------------------------------------------------

async function main() {
  console.log(`RPC ${RPC}`);
  console.log(`program ${PROGRAM_ID.toBase58()}`);

  const programAccount = await conn.getAccountInfo(PROGRAM_ID);
  if (!programAccount?.executable) {
    throw new Error(
      `program ${PROGRAM_ID.toBase58()} is not deployed on ${RPC}; boot a local validator with --bpf-program (see the header of this file)`,
    );
  }

  // --- keys ---------------------------------------------------------------
  const owner = Keypair.generate();
  const agent = Keypair.generate();
  const destination = Keypair.generate(); // allowlisted wallet
  const stranger = Keypair.generate(); // never allowlisted
  const stranger2 = Keypair.generate(); // wrong destination for the wrong-mint test

  for (const kp of [owner, agent, destination, stranger, stranger2]) {
    await airdrop(conn, kp.publicKey, kp === owner ? 20 : 2);
  }

  const TOKEN = 10n ** 6n; // 6 decimals
  const PER_TX = 100n * TOKEN;
  const WINDOW = 250n * TOKEN;
  const DEPOSIT = 500n * TOKEN;

  // --- mint + token accounts ---------------------------------------------
  // The mint must exist before its ATAs can be derived.
  const mint = await makeMint({ payer: owner, decimals: 6, supply: 0n });
  const ownerToken = await ataFor(owner, owner.publicKey, mint);
  await send(
    conn,
    [
      mintToIx({
        mint,
        destination: ownerToken,
        authority: owner.publicKey,
        amount: 1_000n * TOKEN,
        tokenProgram: TOKEN_PROGRAM_ID,
      }),
    ],
    owner.publicKey,
    [owner],
  );
  const destToken = await ataFor(owner, destination.publicKey, mint);
  const strangerToken = await ataFor(owner, stranger.publicKey, mint);

  // A stranger token account for a *different* mint: proves the mint pin.
  const otherMint = await makeMint({ payer: owner, decimals: 6, supply: 0n });
  const wrongMintToken = await ataFor(owner, stranger2.publicKey, otherMint);

  const mintInfo = decodeMint(await conn.getAccountInfo(mint));
  eq(mintInfo.decimals, 6, "mint decimals");
  eq(mintInfo.isInitialized, true, "mint initialized");
  pass("S01 test SPL mint created (6 decimals) and funded", {
    mint: mint.toBase58(),
    ownerBalance: (await tokenBalance(conn, ownerToken)).toString(),
  });

  // --- mandate ------------------------------------------------------------
  const codeHash = rand32();
  const policyHash = rand32();
  const init = ixInitialize({
    owner: owner.publicKey,
    agent: agent.publicKey,
    codeHash,
    policyHash,
    expiresAt: nowTs(30 * 86400),
    attestMaxAge: 3600,
  });
  const mandate = init.mandate;
  const vault = vaultPda(mandate, mint);
  const vaultToken = vaultTokenAccount(mandate, mint);
  const tracker = trackerPda(mandate);
  const attestation = attestPda(mandate);

  await expectAllow("S02 initialize mandate", [init.ix], owner.publicKey, [owner]);
  eq(decodeMandateInfo(await conn.getAccountInfo(mandate)).version, 1n, "mandate version");

  // Default registrar is the owner; attesting does not bump the version.
  await expectAllow(
    "S03 owner (default registrar) attests the pinned code hash",
    [
      ixAttest({
        registrar: owner.publicKey,
        mandate,
        attestation,
        codeHash,
        quoteSha256: rand32(),
        issuedAt: nowTs(-5),
        expiresAt: nowTs(1800),
        seq: 1n,
      }),
    ],
    owner.publicKey,
    [owner],
  );

  await expectAllow(
    "S04 set_limits: 100 per tx, 250 per 24h, no approval",
    [
      ixSetLimits({
        owner: owner.publicKey,
        mandate,
        expectedVersion: 1n,
        mint,
        perTxMax: PER_TX,
        windowCap: WINDOW,
        approvalThreshold: 0n,
      }),
    ],
    owner.publicKey,
    [owner],
  );

  await expectAllow(
    "S05 add_destination: the destination wallet",
    [
      ixAddDestination({
        owner: owner.publicKey,
        mandate,
        expectedVersion: 2n,
        destination: destination.publicKey,
      }),
    ],
    owner.publicKey,
    [owner],
  );

  // --- deposit ------------------------------------------------------------
  {
    ok(!(await conn.getAccountInfo(vaultToken)), "vault token account should not exist yet");
    const { sig } = await expectAllow(
      "S06 deposit_spl 500 tokens, creating the vault token PDA (payer = depositor)",
      [
        ixDepositSpl({
          depositor: owner.publicKey,
          mandate,
          vault,
          mint,
          depositorToken: ownerToken,
          vaultToken,
          amount: DEPOSIT,
        }),
      ],
      owner.publicKey,
      [owner],
      { amount: "500" },
    );
    const vt = await conn.getAccountInfo(vaultToken);
    ok(vt, "vault token account was created");
    const decoded = decodeTokenAccount(vt);
    ok(decoded.owner.equals(vault), "vault token authority is the vault PDA");
    ok(decoded.mint.equals(mint), "vault token mint");
    eqBig(decoded.amount, DEPOSIT, "vault token balance");
    eqBig((await tokenBalance(conn, ownerToken)), 500n * TOKEN, "depositor balance after deposit");
    const v = decodeVault(await conn.getAccountInfo(vault));
    eqBig(v.totalDeposited, DEPOSIT, "vault total_deposited mirror");
    pass("S06b vault token authority is the Vault PDA and totals mirror", { sig });
  }

  await expectDeny(
    "S07 deposit_spl from an account of a different mint -> DENY WrongMint",
    [
      ixDepositSpl({
        depositor: owner.publicKey,
        mandate,
        vault,
        mint,
        depositorToken: wrongMintToken,
        vaultToken,
        amount: 1n,
      }),
    ],
    owner.publicKey,
    [owner],
    40,
  );

  await expectDeny(
    "S08 deposit_spl with a non-token program -> DENY InvalidInstruction",
    [
      ixDepositSpl({
        depositor: owner.publicKey,
        mandate,
        vault,
        mint,
        depositorToken: ownerToken,
        vaultToken,
        tokenProgram: SystemProgram.programId,
        amount: 1n,
      }),
    ],
    owner.publicKey,
    [owner],
    1,
  );

  // --- execute within cap -------------------------------------------------
  async function nextSeq() {
    return decodeTracker(await conn.getAccountInfo(tracker)).intentSeq + 1n;
  }
  async function policyVersion() {
    return decodeMandateInfo(await conn.getAccountInfo(mandate)).version;
  }
  const exec = (amount, extra = {}) =>
    ixExecuteSpl({
      agent: agent.publicKey,
      mandate,
      vault,
      tracker,
      destinationWallet: destination.publicKey,
      owner: owner.publicKey,
      attestation,
      vaultToken,
      destinationToken: destToken,
      mint,
      amount,
      intentSeq: extra.intentSeq,
      policyVersion: extra.policyVersion,
      ownerSigns: !!extra.ownerSigns,
      kind: extra.kind ?? KIND.Transfer,
    });

  {
    await expectAllow(
      "S09 execute_spl 100 tokens -> ALLOW (exactly per_tx_max)",
      [exec(PER_TX, { intentSeq: await nextSeq(), policyVersion: await policyVersion() })],
      agent.publicKey,
      [agent],
    );
    eqBig(await tokenBalance(conn, destToken), 100n * TOKEN, "destination balance");
    eqBig(await tokenBalance(conn, vaultToken), 400n * TOKEN, "vault balance");
    const t = decodeTracker(await conn.getAccountInfo(tracker));
    eqBig(t.intentSeq, 1n, "tracker intent_seq");
    eqBig(t.mints[0].buckets.reduce((a, b) => a + b.amount, 0n), 100n * TOKEN, "bucket sum");
    const v = decodeVault(await conn.getAccountInfo(vault));
    eqBig(v.totalSpent, 100n * TOKEN, "vault total_spent mirror");
    pass("S09b tracker and vault ledger updated in the same instruction");
  }

  await expectDeny(
    "S10 execute_spl per_tx_max + 1 base unit -> DENY PerTxMax",
    [
      ixExecuteSpl({
        agent: agent.publicKey,
        mandate,
        vault,
        tracker,
        destinationWallet: destination.publicKey,
        owner: owner.publicKey,
        attestation,
        vaultToken,
        destinationToken: destToken,
        mint,
        amount: PER_TX + 1n,
        intentSeq: await nextSeq(),
        policyVersion: await policyVersion(),
      }),
    ],
    agent.publicKey,
    [agent],
    20,
  );

  await expectDeny(
    "S11 execute_spl to a non-allowlisted destination wallet -> DENY DestNotAllowed",
    [
      ixExecuteSpl({
        agent: agent.publicKey,
        mandate,
        vault,
        tracker,
        destinationWallet: stranger.publicKey,
        owner: owner.publicKey,
        attestation,
        vaultToken,
        destinationToken: strangerToken,
        mint,
        amount: 1n,
        intentSeq: await nextSeq(),
        policyVersion: await policyVersion(),
      }),
    ],
    agent.publicKey,
    [agent],
    16,
  );

  await expectDeny(
    "S12 execute_spl with a destination token account of another mint -> DENY WrongMint",
    [
      ixExecuteSpl({
        agent: agent.publicKey,
        mandate,
        vault,
        tracker,
        destinationWallet: stranger2.publicKey,
        owner: owner.publicKey,
        attestation,
        vaultToken,
        destinationToken: wrongMintToken,
        mint,
        amount: 1n,
        intentSeq: await nextSeq(),
        policyVersion: await policyVersion(),
      }),
    ],
    agent.publicKey,
    [agent],
    40,
  );

  await expectDeny(
    "S13 execute_spl with a mismatched agent -> DENY AgentMismatch",
    [
      ixExecuteSpl({
        agent: owner.publicKey,
        mandate,
        vault,
        tracker,
        destinationWallet: destination.publicKey,
        owner: owner.publicKey,
        attestation,
        vaultToken,
        destinationToken: destToken,
        mint,
        amount: 1n,
        intentSeq: await nextSeq(),
        policyVersion: await policyVersion(),
      }),
    ],
    owner.publicKey,
    [owner],
    6,
  );

  await expectDeny(
    "S14 replayed intent_seq -> DENY IntentSeqNotMonotonic",
    [
      exec(1n, {
        intentSeq: decodeTracker(await conn.getAccountInfo(tracker)).intentSeq,
        policyVersion: await policyVersion(),
      }),
    ],
    agent.publicKey,
    [agent],
    25,
  );

  // --- rolling cap --------------------------------------------------------
  {
    await expectAllow(
      "S15 execute_spl 100 tokens (200 of 250) -> ALLOW",
      [exec(100n * TOKEN, { intentSeq: await nextSeq(), policyVersion: await policyVersion() })],
      agent.publicKey,
      [agent],
    );
    await expectDeny(
      "S16 execute_spl 51 tokens (251 of 250) -> DENY WindowCap",
      [exec(51n * TOKEN, { intentSeq: await nextSeq(), policyVersion: await policyVersion() })],
      agent.publicKey,
      [agent],
      21,
    );
    await expectAllow(
      "S17 execute_spl 50 tokens lands exactly on the 250 cap -> ALLOW (equality)",
      [exec(50n * TOKEN, { intentSeq: await nextSeq(), policyVersion: await policyVersion() })],
      agent.publicKey,
      [agent],
    );
    const t = decodeTracker(await conn.getAccountInfo(tracker));
    eqBig(t.mints[0].buckets.reduce((a, b) => a + b.amount, 0n), WINDOW, "window exactly at cap");
    await expectDeny(
      "S18 1 base unit past the 24h cap -> DENY WindowCap",
      [exec(1n, { intentSeq: await nextSeq(), policyVersion: await policyVersion() })],
      agent.publicKey,
      [agent],
      21,
    );
    eqBig(await tokenBalance(conn, vaultToken), 250n * TOKEN, "vault holds 250 after the cap");
  }

  // --- approval threshold on the SPL path --------------------------------
  {
    await expectAllow(
      "S18a set an approval threshold of 10 tokens",
      [
        ixSetLimits({
          owner: owner.publicKey,
          mandate,
          expectedVersion: await policyVersion(),
          mint,
          perTxMax: PER_TX,
          windowCap: WINDOW,
          approvalThreshold: 10n * TOKEN,
        }),
      ],
      owner.publicKey,
      [owner],
    );
    await expectDeny(
      "S18b execute above the threshold without the owner -> DENY ApprovalRequired",
      [exec(20n * TOKEN, { intentSeq: await nextSeq(), policyVersion: await policyVersion() })],
      agent.publicKey,
      [agent],
      22,
    );
    // With the owner co-signing, the approval gate passes and the full window
    // is the next stop: proves the signature was accepted, not skipped.
    await expectDeny(
      "S18c same amount with the owner co-signing -> DENY WindowCap (signature accepted)",
      [
        exec(20n * TOKEN, {
          intentSeq: await nextSeq(),
          policyVersion: await policyVersion(),
          ownerSigns: true,
        }),
      ],
      agent.publicKey,
      [agent, owner],
      21,
    );
  }

  // --- freeze + exit guarantee -------------------------------------------
  {
    await expectAllow(
      "S19 owner freezes the mandate",
      [ixFreeze({ signer: owner.publicKey, mandate, frozen: true })],
      owner.publicKey,
      [owner],
    );
    await expectDeny(
      "S20 execute_spl while frozen -> DENY MandateFrozen",
      [exec(1n, { intentSeq: await nextSeq(), policyVersion: await policyVersion() })],
      agent.publicKey,
      [agent],
      7,
    );
    await expectDeny(
      "S21 a stranger cannot withdraw_spl -> DENY OwnerMismatch",
      [
        ixWithdrawSpl({
          owner: stranger.publicKey,
          mandate,
          vault,
          vaultToken,
          ownerToken: strangerToken,
          mint,
          amount: 1n,
        }),
      ],
      stranger.publicKey,
      [stranger],
      5,
    );
    await expectAllow(
      "S22 owner withdraw_spl 250 while frozen -> ALLOW (exit guarantee)",
      [
        ixWithdrawSpl({
          owner: owner.publicKey,
          mandate,
          vault,
          vaultToken,
          ownerToken,
          mint,
          amount: 250n * TOKEN,
        }),
      ],
      owner.publicKey,
      [owner],
    );
    eqBig(await tokenBalance(conn, vaultToken), 0n, "vault token drained");
    eqBig(
      await tokenBalance(conn, ownerToken),
      750n * TOKEN,
      "owner balance after deposit+withdraw (1000 - 500 + 250)",
    );
    const v = decodeVault(await conn.getAccountInfo(vault));
    eqBig(v.totalWithdrawn, 250n * TOKEN, "vault total_withdrawn mirror");
  }

  await expectAllow(
    "S23 owner unfreezes",
    [ixFreeze({ signer: owner.publicKey, mandate, frozen: false })],
    owner.publicKey,
    [owner],
  );

  // --- Token-2022 (the cNGN/USDC-class token program) ---------------------
  //
  // The vault is token-program agnostic: the same instructions work for the
  // Token-2022 program, which is what an issuer token such as cNGN uses.
  {
    const agent2 = Keypair.generate();
    await airdrop(conn, agent2.publicKey, 2);

    const t22mint = await makeMint({
      payer: owner,
      decimals: 6,
      tokenProgram: TOKEN_2022_PROGRAM_ID,
      supply: 0n,
    });
    const ownerT22 = await ataFor(owner, owner.publicKey, t22mint, TOKEN_2022_PROGRAM_ID);
    await send(
      conn,
      [
        mintToIx({
          mint: t22mint,
          destination: ownerT22,
          authority: owner.publicKey,
          amount: 100n * TOKEN,
          tokenProgram: TOKEN_2022_PROGRAM_ID,
        }),
      ],
      owner.publicKey,
      [owner],
    );
    const destT22 = await ataFor(owner, destination.publicKey, t22mint, TOKEN_2022_PROGRAM_ID);

    const codeHash2 = rand32();
    const init2 = ixInitialize({
      owner: owner.publicKey,
      agent: agent2.publicKey,
      codeHash: codeHash2,
      policyHash: rand32(),
      expiresAt: nowTs(30 * 86400),
      attestMaxAge: 3600,
    });
    const m2 = init2.mandate;
    const v2 = vaultPda(m2, t22mint);
    const vt2 = vaultTokenAccount(m2, t22mint, TOKEN_2022_PROGRAM_ID);
    const tr2 = trackerPda(m2);
    const at2 = attestPda(m2);

    await expectAllow("S24 initialize a second mandate for a Token-2022 mint", [init2.ix], owner.publicKey, [owner]);
    await expectAllow(
      "S25 attest for the Token-2022 mandate",
      [
        ixAttest({
          registrar: owner.publicKey,
          mandate: m2,
          attestation: at2,
          codeHash: codeHash2,
          quoteSha256: rand32(),
          issuedAt: nowTs(-5),
          expiresAt: nowTs(1800),
          seq: 1n,
        }),
      ],
      owner.publicKey,
      [owner],
    );
    await expectAllow(
      "S26 Token-2022 limits: 10 per tx, 20 per 24h",
      [
        ixSetLimits({
          owner: owner.publicKey,
          mandate: m2,
          expectedVersion: 1n,
          mint: t22mint,
          perTxMax: 10n * TOKEN,
          windowCap: 20n * TOKEN,
          approvalThreshold: 0n,
        }),
      ],
      owner.publicKey,
      [owner],
    );
    await expectAllow(
      "S27 Token-2022 destination",
      [
        ixAddDestination({
          owner: owner.publicKey,
          mandate: m2,
          expectedVersion: 2n,
          destination: destination.publicKey,
        }),
      ],
      owner.publicKey,
      [owner],
    );
    await expectAllow(
      "S28 deposit_spl 10 Token-2022 units",
      [
        ixDepositSpl({
          depositor: owner.publicKey,
          mandate: m2,
          vault: v2,
          mint: t22mint,
          depositorToken: ownerT22,
          vaultToken: vt2,
          tokenProgram: TOKEN_2022_PROGRAM_ID,
          amount: 10n * TOKEN,
        }),
      ],
      owner.publicKey,
      [owner],
    );
    await expectAllow(
      "S29 execute_spl 5 Token-2022 units -> ALLOW",
      [
        ixExecuteSpl({
          agent: agent2.publicKey,
          mandate: m2,
          vault: v2,
          tracker: tr2,
          destinationWallet: destination.publicKey,
          owner: owner.publicKey,
          attestation: at2,
          vaultToken: vt2,
          destinationToken: destT22,
          mint: t22mint,
          tokenProgram: TOKEN_2022_PROGRAM_ID,
          amount: 5n * TOKEN,
          intentSeq: 1n,
          policyVersion: 3n,
        }),
      ],
      agent2.publicKey,
      [agent2],
    );
    eqBig(await tokenBalance(conn, destT22), 5n * TOKEN, "Token-2022 destination balance");
    eqBig(await tokenBalance(conn, vt2), 5n * TOKEN, "Token-2022 vault balance");

    await expectDeny(
      "S30 Token-2022 execute over the per-tx cap -> DENY PerTxMax",
      [
        ixExecuteSpl({
          agent: agent2.publicKey,
          mandate: m2,
          vault: v2,
          tracker: tr2,
          destinationWallet: destination.publicKey,
          owner: owner.publicKey,
          attestation: at2,
          vaultToken: vt2,
          destinationToken: destT22,
          mint: t22mint,
          tokenProgram: TOKEN_2022_PROGRAM_ID,
          amount: 11n * TOKEN,
          intentSeq: 2n,
          policyVersion: 3n,
        }),
      ],
      agent2.publicKey,
      [agent2],
      20,
    );

    const t22Info = decodeMint(await conn.getAccountInfo(t22mint));
    ok(t22Info.programId.equals(TOKEN_2022_PROGRAM_ID), "Token-2022 mint owner");
    pass("S31 Token-2022 (cNGN-class) vault spend is enforced by the same policy");
  }

  // --- summary ------------------------------------------------------------
  const failed = results.filter((r) => r.status === "FAIL");
  const summary = {
    startedAt,
    finishedAt: new Date().toISOString(),
    rpc: RPC,
    programId: PROGRAM_ID.toBase58(),
    mandate: mandate.toBase58(),
    mint: mint.toBase58(),
    tokenProgram: TOKEN_PROGRAM_ID.toBase58(),
    decimals: 6,
    policy: {
      perTxMax: PER_TX.toString(),
      windowCap: WINDOW.toString(),
      approvalThreshold: "0",
    },
    results,
    transactions: txLog,
    passed: results.filter((r) => r.status === "PASS").length,
    failed: failed.length,
  };
  fs.writeFileSync(path.join(OUT, "spl-tests.json"), JSON.stringify(summary, null, 2));
  fs.writeFileSync(
    path.join(OUT, "spl-tests.txt"),
    results
      .map(
        (r) =>
          `${r.status} ${r.name}${r.signature ? " sig=" + r.signature : ""}${r.error ? "\n  " + r.error : ""}`,
      )
      .join("\n") + "\n",
  );
  console.log(`\n${summary.passed} passed, ${summary.failed} failed — evidence in ${OUT}`);
  if (failed.length) process.exit(1);
}

main().catch((e) => {
  console.error("SPL SUITE ABORTED:", e);
  fs.writeFileSync(
    path.join(OUT, "spl-tests.json"),
    JSON.stringify({ startedAt, rpc: RPC, aborted: String(e?.stack || e), results, transactions: txLog }, null, 2),
  );
  process.exit(2);
});
