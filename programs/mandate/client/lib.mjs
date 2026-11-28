// Sealed Mandate — minimal JS client for the hand-written program ABI.
// Mirrors programs/mandate/INTERFACE.md byte for byte. No Anchor dependency:
// instructions are tag + fixed little-endian fields, accounts are fixed-size
// structs with an 8-byte discriminator.

import {
  Connection,
  Keypair,
  PublicKey,
  SystemProgram,
  Transaction,
  TransactionInstruction,
  ComputeBudgetProgram,
  sendAndConfirmTransaction,
} from "@solana/web3.js";
import crypto from "node:crypto";

export const PROGRAM_ID = new PublicKey(
  process.env.MANDATE_PROGRAM_ID || "7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8",
);
export const MOCK_PROGRAM_ID = new PublicKey(
  process.env.MOCK_PROGRAM_ID || "3zgF5ThYJG3TaKdMSdDxPW3PEVFbApbRkVMVKbJ7oR2v",
);
// Canonical native-SOL mint used as the tracker namespace / vault seed.
export const NATIVE_MINT = new PublicKey("So11111111111111111111111111111111111111112");
// Token programs accepted by the SPL vault instructions (closed set).
export const TOKEN_PROGRAM_ID = new PublicKey("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
export const TOKEN_2022_PROGRAM_ID = new PublicKey("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");
export const ASSOCIATED_TOKEN_PROGRAM_ID = new PublicKey(
  "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
);

export const IX = {
  initialize: 0,
  deposit: 1,
  execute: 2,
  withdraw: 3,
  freeze: 4,
  updatePolicy: 5,
  setGuardians: 6,
  logAnchor: 7,
  setLimits: 8,
  addDestination: 9,
  removeDestination: 10,
  addProgram: 11,
  removeProgram: 12,
  setRoute: 13,
  removeRoute: 14,
  setWindow: 15,
  setAttestation: 16,
  proposeOwner: 17,
  acceptOwner: 18,
  guardianRotateOwner: 19,
  cancelOwnerProposal: 20,
  attest: 21,
  migrate: 22,
  depositSpl: 23,
  executeSpl: 24,
  withdrawSpl: 25,
};

export const E = {
  1: "InvalidInstruction",
  2: "InvalidAccountData",
  3: "InvalidPda",
  4: "Unauthorized",
  5: "OwnerMismatch",
  6: "AgentMismatch",
  7: "MandateFrozen",
  8: "MandateExpired",
  9: "MandateClosed",
  10: "PolicyVersionMismatch",
  11: "AttestationMissing",
  12: "AttestationExpired",
  13: "AttestationCodeMismatch",
  14: "AttestationModeUnsupported",
  15: "MintNotAllowed",
  16: "DestNotAllowed",
  17: "ProgramNotAllowed",
  18: "RouteNotAllowed",
  19: "MetasHashMismatch",
  20: "PerTxMax",
  21: "WindowCap",
  22: "ApprovalRequired",
  23: "Cooldown",
  24: "OutsideHours",
  25: "IntentSeqNotMonotonic",
  26: "InsufficientVault",
  27: "BelowRentMinimum",
  28: "MathOverflow",
  29: "InvalidAmount",
  30: "ReduceOnlyViolation",
  31: "TimelockNotElapsed",
  32: "MigrationNotEnabled",
  33: "SlotCapacity",
  34: "DuplicateEntry",
  35: "InvalidConfig",
  36: "ActionRateLimit",
  37: "VaultInCpiForbidden",
  38: "CpiAccountInvalid",
  39: "LogNotMonotonic",
  40: "WrongMint",
  41: "AccountNotWritable",
  42: "AttestationSignerNotRegistrar",
  43: "UnsupportedMint",
  44: "GuardianNotAuthorized",
  45: "NotSigner",
  46: "NotFound",
};

export const SPACE = {
  mandate: 3184,
  vault: 112,
  tracker: 3464,
  log: 9464,
  attestation: 168,
};

export const ACCOUNT_DISC = {
  mandate: Buffer.from([113, 216, 98, 159, 185, 63, 55, 18]),
  vault: Buffer.from([211, 8, 232, 43, 2, 152, 117, 119]),
  tracker: Buffer.from([180, 17, 195, 180, 162, 207, 239, 205]),
  log: Buffer.from([10, 198, 197, 33, 121, 40, 140, 253]),
  attestation: Buffer.from([33, 137, 13, 193, 39, 232, 216, 63]),
};

export const STATUS = { Active: 0, Frozen: 1, Closed: 2 };
export const ATTEST_MODE = { Registrar: 1, SasReserved: 2 };
export const KIND = { Transfer: 0, ReduceOnly: 1 };
export const NO_ROUTE = 0xffff;

// ---------------------------------------------------------------------------
// Encoding helpers
// ---------------------------------------------------------------------------

const u8 = (v) => Buffer.from([v & 0xff]);
const u16 = (v) => {
  const b = Buffer.alloc(2);
  b.writeUInt16LE(v, 0);
  return b;
};
const u32 = (v) => {
  const b = Buffer.alloc(4);
  b.writeUInt32LE(v, 0);
  return b;
};
const u64 = (v) => {
  const b = Buffer.alloc(8);
  b.writeBigUInt64LE(BigInt(v), 0);
  return b;
};
const i64 = (v) => {
  const b = Buffer.alloc(8);
  b.writeBigInt64LE(BigInt(v), 0);
  return b;
};
const key = (pk) => (pk instanceof PublicKey ? pk.toBuffer() : Buffer.from(pk));
const cat = (...parts) => Buffer.concat(parts);

export const SOL = (n) => BigInt(Math.round(n * 1e9));

// ---------------------------------------------------------------------------
// PDAs
// ---------------------------------------------------------------------------

export function pda(seeds, programId = PROGRAM_ID) {
  return PublicKey.findProgramAddressSync(seeds, programId)[0];
}
export const mandatePda = (owner, agent, programId) =>
  pda([Buffer.from("mandate"), key(owner), key(agent)], programId);
export const vaultPda = (mandate, mint = NATIVE_MINT, programId) =>
  pda([Buffer.from("vault"), key(mandate), key(mint)], programId);
export const trackerPda = (mandate, programId) =>
  pda([Buffer.from("spend"), key(mandate)], programId);
export const logPda = (mandate, programId) =>
  pda([Buffer.from("log"), key(mandate)], programId);
export const attestPda = (mandate, programId) =>
  pda([Buffer.from("attestation"), key(mandate)], programId);
/// Per-mint SPL vault token account; the authority is `vaultPda(mandate, mint)`.
export const vaultTokenPda = (mandate, mint, programId) =>
  pda([Buffer.from("vault-token"), key(mandate), key(mint)], programId);
/// Associated token account address for `owner`, computed under the ATA program.
export const associatedTokenAddress = (
  mint,
  owner,
  tokenProgram = TOKEN_PROGRAM_ID,
  ataProgram = ASSOCIATED_TOKEN_PROGRAM_ID,
) => pda([key(owner), key(tokenProgram), key(mint)], ataProgram);
/// The `[b"vault-token", mandate, mint]` token account that holds a mandate's
/// SPL vault for `mint`; its authority is `vaultPda(mandate, mint)`. The
/// token-program arguments are accepted and ignored for caller convenience.
export const vaultTokenAccount = (
  mandate,
  mint,
  _tokenProgram = TOKEN_PROGRAM_ID,
  _ataProgram = ASSOCIATED_TOKEN_PROGRAM_ID,
  programId,
) => vaultTokenPda(mandate, mint, programId);

/// Canonical metas hash used by the route templates:
/// for each meta, pubkey(32) || is_signer(1) || is_writable(1).
export function metasHash(metas) {
  const parts = [];
  for (const m of metas) {
    parts.push(key(m.pubkey));
    parts.push(Buffer.from([m.isSigner ? 1 : 0, m.isWritable ? 1 : 0]));
  }
  return crypto.createHash("sha256").update(Buffer.concat(parts)).digest();
}

// ---------------------------------------------------------------------------
// Instruction builders
// ---------------------------------------------------------------------------

export function ixInitialize({
  owner,
  agent,
  codeHash,
  policyHash,
  expiresAt,
  attestMaxAge = 86400,
}) {
  const mandate = mandatePda(owner, agent);
  const data = cat(
    u8(IX.initialize),
    key(agent),
    key(codeHash),
    key(policyHash),
    i64(expiresAt),
    i64(attestMaxAge),
  );
  return {
    mandate,
    ix: new TransactionInstruction({
      programId: PROGRAM_ID,
      keys: [
        { pubkey: owner, isSigner: true, isWritable: true },
        { pubkey: mandate, isSigner: false, isWritable: true },
        { pubkey: vaultPda(mandate), isSigner: false, isWritable: true },
        { pubkey: trackerPda(mandate), isSigner: false, isWritable: true },
        { pubkey: logPda(mandate), isSigner: false, isWritable: true },
        { pubkey: attestPda(mandate), isSigner: false, isWritable: true },
        { pubkey: SystemProgram.programId, isSigner: false, isWritable: false },
      ],
      data,
    }),
  };
}

export function ixDeposit({ depositor, vault, amount, mint = NATIVE_MINT }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: depositor, isSigner: true, isWritable: true },
      { pubkey: vault, isSigner: false, isWritable: true },
      { pubkey: SystemProgram.programId, isSigner: false, isWritable: false },
    ],
    data: cat(u8(IX.deposit), key(mint), u64(amount)),
  });
}

/// execute accounts: agent, mandate, vault, tracker, destination, owner,
/// attestation, [routeProgram, ...routeMetas]
export function ixExecute({
  agent,
  mandate,
  vault,
  tracker,
  destination,
  owner,
  attestation,
  mint = NATIVE_MINT,
  amount,
  intentSeq,
  policyVersion,
  kind = KIND.Transfer,
  routeId = NO_ROUTE,
  cpiData = Buffer.alloc(0),
  routeProgram,
  routeMetas = [],
  ownerSigns = false,
}) {
  if (cpiData.length > 24) throw new Error("cpiData > 24 bytes");
  const keys = [
    { pubkey: agent, isSigner: true, isWritable: false },
    { pubkey: mandate, isSigner: false, isWritable: false },
    { pubkey: vault, isSigner: false, isWritable: true },
    { pubkey: tracker, isSigner: false, isWritable: true },
    { pubkey: destination, isSigner: false, isWritable: true },
    { pubkey: owner, isSigner: ownerSigns, isWritable: false },
    { pubkey: attestation, isSigner: false, isWritable: false },
  ];
  if (routeId !== NO_ROUTE) {
    keys.push({ pubkey: routeProgram, isSigner: false, isWritable: false });
    for (const m of routeMetas) {
      keys.push({
        pubkey: m.pubkey,
        isSigner: !!m.isSigner,
        isWritable: !!m.isWritable,
      });
    }
  }
  const data = cat(
    u8(IX.execute),
    key(mint),
    u64(amount),
    u64(intentSeq),
    u64(policyVersion),
    u8(kind),
    u16(routeId),
    u8(cpiData.length),
    cpiData,
  );
  return new TransactionInstruction({ programId: PROGRAM_ID, keys, data });
}

export function ixWithdraw({ owner, mandate, vault, destination, amount }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: false },
      { pubkey: vault, isSigner: false, isWritable: true },
      { pubkey: destination, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.withdraw), u64(amount)),
  });
}

// --- SPL vault (tags 23/24/25) --------------------------------------------
//
// The `vault` data account is passed writable by these builders so the client
// always mirrors the ledger totals. The program accepts it read-only too (the
// authoritative spend counter is the SpendTracker); the account order is fixed.

/// deposit_spl accounts: depositor, mandate, vault, mint, depositorToken,
/// vaultToken, tokenProgram, associatedTokenProgram, systemProgram.
export function ixDepositSpl({
  depositor,
  mandate,
  vault,
  mint,
  depositorToken,
  vaultToken,
  tokenProgram = TOKEN_PROGRAM_ID,
  associatedTokenProgram = ASSOCIATED_TOKEN_PROGRAM_ID,
  amount,
}) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: depositor, isSigner: true, isWritable: true },
      { pubkey: mandate, isSigner: false, isWritable: false },
      { pubkey: vault, isSigner: false, isWritable: true },
      { pubkey: mint, isSigner: false, isWritable: false },
      { pubkey: depositorToken, isSigner: false, isWritable: true },
      { pubkey: vaultToken, isSigner: false, isWritable: true },
      { pubkey: tokenProgram, isSigner: false, isWritable: false },
      { pubkey: associatedTokenProgram, isSigner: false, isWritable: false },
      { pubkey: SystemProgram.programId, isSigner: false, isWritable: false },
    ],
    data: cat(u8(IX.depositSpl), u64(amount)),
  });
}

/// execute_spl accounts: agent, mandate, vault, tracker, destinationWallet,
/// owner, attestation, vaultToken, destinationToken, mint, tokenProgram.
export function ixExecuteSpl({
  agent,
  mandate,
  vault,
  tracker,
  destinationWallet,
  owner,
  attestation,
  vaultToken,
  destinationToken,
  mint,
  tokenProgram = TOKEN_PROGRAM_ID,
  amount,
  intentSeq,
  policyVersion,
  kind = KIND.Transfer,
  ownerSigns = false,
}) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: agent, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: false },
      { pubkey: vault, isSigner: false, isWritable: true },
      { pubkey: tracker, isSigner: false, isWritable: true },
      { pubkey: destinationWallet, isSigner: false, isWritable: false },
      { pubkey: owner, isSigner: ownerSigns, isWritable: false },
      { pubkey: attestation, isSigner: false, isWritable: false },
      { pubkey: vaultToken, isSigner: false, isWritable: true },
      { pubkey: destinationToken, isSigner: false, isWritable: true },
      { pubkey: mint, isSigner: false, isWritable: false },
      { pubkey: tokenProgram, isSigner: false, isWritable: false },
    ],
    data: cat(
      u8(IX.executeSpl),
      u64(amount),
      u64(intentSeq),
      u64(policyVersion),
      u8(kind),
    ),
  });
}

/// withdraw_spl accounts: owner, mandate, vault, vaultToken, ownerToken, mint,
/// tokenProgram. Owner-only, no policy checks (exit guarantee).
export function ixWithdrawSpl({
  owner,
  mandate,
  vault,
  vaultToken,
  ownerToken,
  mint,
  tokenProgram = TOKEN_PROGRAM_ID,
  amount,
}) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: false },
      { pubkey: vault, isSigner: false, isWritable: true },
      { pubkey: vaultToken, isSigner: false, isWritable: true },
      { pubkey: ownerToken, isSigner: false, isWritable: true },
      { pubkey: mint, isSigner: false, isWritable: false },
      { pubkey: tokenProgram, isSigner: false, isWritable: false },
    ],
    data: cat(u8(IX.withdrawSpl), u64(amount)),
  });
}

export function ixFreeze({ signer, mandate, frozen }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: signer, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.freeze), u8(frozen ? 1 : 0)),
  });
}

export function ixUpdatePolicy({
  owner,
  mandate,
  expectedVersion,
  codeHash,
  policyHash,
  expiresAt,
  reduceOnlyOnFreeze = 0,
}) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(
      u8(IX.updatePolicy),
      u64(expectedVersion),
      key(codeHash),
      key(policyHash),
      i64(expiresAt),
      u8(reduceOnlyOnFreeze),
    ),
  });
}

export function ixSetGuardians({ owner, mandate, expectedVersion, guardians, threshold }) {
  const g = [guardians[0], guardians[1], guardians[2]];
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(
      u8(IX.setGuardians),
      u64(expectedVersion),
      key(g[0]),
      key(g[1]),
      key(g[2]),
      u8(threshold),
    ),
  });
}

export function ixLogAnchor({ signer, mandate, log, root, eventCount, firstSeq, lastSeq }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: signer, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: false },
      { pubkey: log, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.logAnchor), key(root), u64(eventCount), u64(firstSeq), u64(lastSeq)),
  });
}

export function ixSetLimits({ owner, mandate, expectedVersion, mint, perTxMax, windowCap, approvalThreshold }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(
      u8(IX.setLimits),
      u64(expectedVersion),
      key(mint),
      u64(perTxMax),
      u64(windowCap),
      u64(approvalThreshold),
    ),
  });
}

export function ixAddDestination({ owner, mandate, expectedVersion, destination }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.addDestination), u64(expectedVersion), key(destination)),
  });
}

export function ixRemoveDestination({ owner, mandate, expectedVersion, destination }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.removeDestination), u64(expectedVersion), key(destination)),
  });
}

export function ixAddProgram({ owner, mandate, expectedVersion, programId, discriminator, maxOutflow = 0n }) {
  if (discriminator.length !== 8) throw new Error("discriminator must be 8 bytes");
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(
      u8(IX.addProgram),
      u64(expectedVersion),
      key(programId),
      discriminator,
      u64(maxOutflow),
    ),
  });
}

export function ixRemoveProgram({ owner, mandate, expectedVersion, programId }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.removeProgram), u64(expectedVersion), key(programId)),
  });
}

export function ixSetRoute({
  owner,
  mandate,
  expectedVersion,
  routeId,
  programId,
  metasHash: mh,
  maxSlippageBps = 0,
}) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(
      u8(IX.setRoute),
      u64(expectedVersion),
      u16(routeId),
      key(programId),
      key(mh),
      u16(maxSlippageBps),
    ),
  });
}

export function ixRemoveRoute({ owner, mandate, expectedVersion, routeId }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.removeRoute), u64(expectedVersion), u16(routeId)),
  });
}

export function ixSetWindow({
  owner,
  mandate,
  expectedVersion,
  cooldownSecs = 0,
  maxActionsPerHour = 0,
  hoursStart = 0,
  hoursEnd = 0,
}) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(
      u8(IX.setWindow),
      u64(expectedVersion),
      u32(cooldownSecs),
      u16(maxActionsPerHour),
      u8(hoursStart),
      u8(hoursEnd),
    ),
  });
}

export function ixSetAttestation({ owner, mandate, expectedVersion, mode, registrar, maxAgeSecs }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.setAttestation), u64(expectedVersion), u8(mode), key(registrar), i64(maxAgeSecs)),
  });
}

export function ixProposeOwner({ owner, mandate, expectedVersion, newOwner, executeAfter }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: cat(u8(IX.proposeOwner), u64(expectedVersion), key(newOwner), i64(executeAfter)),
  });
}

export function ixAcceptOwner({ newOwner, mandate }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: newOwner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: u8(IX.acceptOwner),
  });
}

export function ixGuardianRotateOwner({ mandate, guardians, newOwner, executeAfter }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: mandate, isSigner: false, isWritable: true },
      ...guardians.map((g) => ({ pubkey: g, isSigner: true, isWritable: false })),
    ],
    data: cat(u8(IX.guardianRotateOwner), key(newOwner), i64(executeAfter)),
  });
}

export function ixCancelOwnerProposal({ owner, mandate }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: owner, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: true },
    ],
    data: u8(IX.cancelOwnerProposal),
  });
}

export function ixAttest({ registrar, mandate, attestation, codeHash, quoteSha256, issuedAt, expiresAt, seq }) {
  return new TransactionInstruction({
    programId: PROGRAM_ID,
    keys: [
      { pubkey: registrar, isSigner: true, isWritable: false },
      { pubkey: mandate, isSigner: false, isWritable: false },
      { pubkey: attestation, isSigner: false, isWritable: true },
    ],
    data: cat(
      u8(IX.attest),
      key(codeHash),
      key(quoteSha256),
      i64(issuedAt),
      i64(expiresAt),
      u64(seq),
    ),
  });
}

// ---------------------------------------------------------------------------
// State decoding (fixed offsets; keep in sync with state.rs)
// ---------------------------------------------------------------------------

export function decodeMandate(conn, address) {
  return conn.getAccountInfo(address).then((ai) => decodeMandateInfo(ai));
}

export function decodeMandateInfo(ai) {
  if (!ai) return null;
  const d = ai.data;
  if (!d.subarray(0, 8).equals(ACCOUNT_DISC.mandate)) throw new Error("not a Mandate");
  // Field offsets (discriminator at 0..8): see INTERFACE.md.
  const policyOff = 208;
  const mintsOff = policyOff;
  const destOff = mintsOff + 8 * 64;
  const progOff = destOff + 32 * 40;
  const routeOff = progOff + 8 * 56;
  const windowOff = routeOff + 8 * 72;
  const guardiansOff = policyOff + 2832;
  const attOff = guardiansOff + 3 * 32;
  return {
    address: ai.owner, // not used; kept explicit below
    lamports: ai.lamports,
    version: d.readBigUInt64LE(8),
    owner: new PublicKey(d.subarray(16, 48)),
    agent: new PublicKey(d.subarray(48, 80)),
    pendingOwner: new PublicKey(d.subarray(80, 112)),
    ownerRotateAfter: Number(d.readBigInt64LE(112)),
    codeHash: d.subarray(120, 152),
    policyHash: d.subarray(152, 184),
    createdAt: Number(d.readBigInt64LE(184)),
    expiresAt: Number(d.readBigInt64LE(192)),
    status: d[200],
    bump: d[201],
    guardianThreshold: d[202],
    _pad: d[203],
    policy: {
      mints: [...Array(8)].map((_, i) => {
        const o = mintsOff + i * 64;
        return {
          mint: new PublicKey(d.subarray(o, o + 32)),
          perTxMax: d.readBigUInt64LE(o + 32),
          windowCap: d.readBigUInt64LE(o + 40),
          approvalThreshold: d.readBigUInt64LE(o + 48),
          used: d[o + 56],
        };
      }),
      destinations: [...Array(32)].map((_, i) => {
        const o = destOff + i * 40;
        return { key: new PublicKey(d.subarray(o, o + 32)), used: d[o + 32] };
      }),
      programs: [...Array(8)].map((_, i) => {
        const o = progOff + i * 56;
        return {
          programId: new PublicKey(d.subarray(o, o + 32)),
          discriminator: d.subarray(o + 32, o + 40),
          maxOutflow: d.readBigUInt64LE(o + 40),
          used: d[o + 48],
        };
      }),
      routes: [...Array(8)].map((_, i) => {
        const o = routeOff + i * 72;
        return {
          metasHash: d.subarray(o, o + 32),
          programId: new PublicKey(d.subarray(o + 32, o + 64)),
          routeId: d.readUInt16LE(o + 64),
          maxSlippageBps: d.readUInt16LE(o + 66),
          used: d[o + 68],
        };
      }),
      cooldownSecs: d.readUInt32LE(windowOff),
      maxActionsPerHour: d.readUInt16LE(windowOff + 4),
      hoursStart: d[windowOff + 6],
      hoursEnd: d[windowOff + 7],
      reduceOnlyOnFreeze: d[windowOff + 8],
    },
    guardians: [...Array(3)].map((_, i) =>
      new PublicKey(d.subarray(guardiansOff + i * 32, guardiansOff + i * 32 + 32)),
    ),
    attestation: {
      mode: d[attOff],
      registrar: new PublicKey(d.subarray(attOff + 8, attOff + 40)),
      maxAgeSecs: Number(d.readBigInt64LE(attOff + 40)),
    },
  };
}

export function decodeVault(ai) {
  if (!ai) return null;
  const d = ai.data;
  if (!d.subarray(0, 8).equals(ACCOUNT_DISC.vault)) throw new Error("not a Vault");
  return {
    lamports: ai.lamports,
    mandate: new PublicKey(d.subarray(8, 40)),
    mint: new PublicKey(d.subarray(40, 72)),
    totalDeposited: d.readBigUInt64LE(72),
    totalWithdrawn: d.readBigUInt64LE(80),
    totalSpent: d.readBigUInt64LE(88),
    rentExemptMin: d.readBigUInt64LE(96),
  };
}

export function decodeTracker(ai) {
  if (!ai) return null;
  const d = ai.data;
  if (!d.subarray(0, 8).equals(ACCOUNT_DISC.tracker)) throw new Error("not a SpendTracker");
  const mintsOff = 72;
  return {
    mandate: new PublicKey(d.subarray(8, 40)),
    intentSeq: d.readBigUInt64LE(40),
    lastActionTs: Number(d.readBigInt64LE(48)),
    windowHourTs: Number(d.readBigInt64LE(56)),
    actionsThisHour: d.readUInt16LE(64),
    mints: [...Array(8)].map((_, i) => {
      const o = mintsOff + i * 424;
      return {
        mint: new PublicKey(d.subarray(o, o + 32)),
        used: d[o + 416],
        buckets: [...Array(24)].map((_, j) => {
          const b = o + 32 + j * 16;
          return { start: Number(d.readBigInt64LE(b)), amount: d.readBigUInt64LE(b + 8) };
        }),
      };
    }),
  };
}

export function decodeLog(ai) {
  if (!ai) return null;
  const d = ai.data;
  if (!d.subarray(0, 8).equals(ACCOUNT_DISC.log)) throw new Error("not a LogAnchor");
  return {
    mandate: new PublicKey(d.subarray(8, 40)),
    total: d.readBigUInt64LE(40),
    nextIndex: d.readUInt16LE(48),
    entries: [...Array(168)].map((_, i) => {
      const o = 56 + i * 56;
      return {
        root: d.subarray(o, o + 32),
        eventCount: d.readBigUInt64LE(o + 32),
        firstSeq: d.readBigUInt64LE(o + 40),
        lastSeq: d.readBigUInt64LE(o + 48),
      };
    }),
  };
}

export function decodeAttestation(ai) {
  if (!ai) return null;
  const d = ai.data;
  if (!d.subarray(0, 8).equals(ACCOUNT_DISC.attestation)) throw new Error("not an AttestationRecord");
  return {
    mandate: new PublicKey(d.subarray(8, 40)),
    registrar: new PublicKey(d.subarray(40, 72)),
    codeHash: d.subarray(72, 104),
    quoteSha256: d.subarray(104, 136),
    issuedAt: Number(d.readBigInt64LE(136)),
    expiresAt: Number(d.readBigInt64LE(144)),
    seq: d.readBigUInt64LE(152),
  };
}

// ---------------------------------------------------------------------------
// SPL token account / mint decoding (base layout; Token-2022 extensions follow)
// ---------------------------------------------------------------------------

export function decodeTokenAccount(ai) {
  if (!ai) return null;
  const d = ai.data;
  if (d.length < 165) throw new Error("not a token account");
  return {
    programId: ai.owner,
    mint: new PublicKey(d.subarray(0, 32)),
    owner: new PublicKey(d.subarray(32, 64)),
    amount: d.readBigUInt64LE(64),
    state: d[108],
  };
}

export async function tokenAccount(connection, address) {
  return decodeTokenAccount(await connection.getAccountInfo(address));
}

export async function tokenBalance(connection, address) {
  const t = await tokenAccount(connection, address);
  return t ? t.amount : 0n;
}

export function decodeMint(ai) {
  if (!ai) return null;
  const d = ai.data;
  if (d.length < 82) throw new Error("not a mint");
  return {
    programId: ai.owner,
    mintAuthority: d.readUInt32LE(0) === 1 ? new PublicKey(d.subarray(4, 36)) : null,
    supply: d.readBigUInt64LE(36),
    decimals: d[44],
    isInitialized: d[45] === 1,
    freezeAuthority: d.readUInt32LE(46) === 1 ? new PublicKey(d.subarray(50, 82)) : null,
  };
}

// ---------------------------------------------------------------------------
// Transaction helpers
// ---------------------------------------------------------------------------

export function buildTx(connection, ixs, payer, signers) {
  const tx = new Transaction();
  tx.add(ComputeBudgetProgram.setComputeUnitLimit({ units: 800_000 }));
  for (const ix of ixs) tx.add(ix);
  tx.feePayer = payer;
  return connection
    .getLatestBlockhash("confirmed")
    .then(({ blockhash }) => {
      tx.recentBlockhash = blockhash;
      tx.sign(...signers);
      return tx;
    });
}

export async function send(connection, ixs, payer, signers, commitment = "confirmed") {
  const tx = await buildTx(connection, ixs, payer, signers);
  return sendAndConfirmTransaction(connection, tx, signers, {
    commitment,
    skipPreflight: false,
  });
}

/// Send a transaction that is expected to fail. Returns the signature, the
/// structured error and the logs; throws if it unexpectedly succeeds.
export async function sendExpectFail(connection, ixs, payer, signers) {
  const tx = await buildTx(connection, ixs, payer, signers);
  const raw = tx.serialize();
  const sig = await connection.sendRawTransaction(raw, {
    skipPreflight: true,
    maxRetries: 2,
  });
  // Do not call `confirmTransaction` on an expected failure: web3.js rejects
  // the promise when the transaction lands with an InstructionError, which
  // aborts the suite instead of recording the expected deny. Poll the signature
  // status and read the error directly.
  let landed = null;
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    const res = await connection.getSignatureStatus(sig, {
      searchTransactionHistory: true,
    });
    if (res?.value) {
      landed = res.value;
      if (landed.err) break;
      if (landed.confirmationStatus === "confirmed" || landed.confirmationStatus === "finalized") break;
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  if (!landed) throw new Error(`expected failure but transaction ${sig} did not land within 30s`);
  const err = landed.err;
  if (!err) throw new Error(`expected failure but transaction ${sig} succeeded`);
  const txInfo = await connection.getTransaction(sig, {
    commitment: "confirmed",
    maxSupportedTransactionVersion: 0,
  });
  const logs = txInfo?.meta?.logMessages ?? [];
  return { sig, err, logs };
}

/// Resolve an error name (e.g. "WindowCap") to its numeric code.
export function errorCode(name) {
  for (const [code, n] of Object.entries(E)) {
    if (n === name) return Number(code);
  }
  throw new Error(`unknown error name ${name}`);
}

export function customError(err) {
  if (!err) return null;
  const ie = err.InstructionError;
  if (Array.isArray(ie) && ie[1] && typeof ie[1] === "object" && "Custom" in ie[1]) {
    return { code: ie[1].Custom, name: E[ie[1].Custom] || `Custom${ie[1].Custom}` };
  }
  return { code: null, name: JSON.stringify(err) };
}

export function assertError(result, expectedCode, label) {
  const ce = customError(result.err);
  if (ce.code !== expectedCode) {
    throw new Error(
      `${label}: expected error ${expectedCode} (${E[expectedCode]}), got ${JSON.stringify(
        result.err,
      )} logs=${result.logs.join(" | ")}`,
    );
  }
  return ce;
}

export function conn(url) {
  return new Connection(url, { commitment: "confirmed" });
}

export async function airdrop(connection, pubkey, sol = 10) {
  const sig = await connection.requestAirdrop(pubkey, Number(SOL(sol)));
  await connection.confirmTransaction(sig, "confirmed");
  return sig;
}

export function nowTs(offset = 0) {
  return Math.floor(Date.now() / 1000) + offset;
}

export function rand32() {
  return crypto.randomBytes(32);
}

export { Connection, Keypair, PublicKey, SystemProgram, TransactionInstruction, ComputeBudgetProgram };
