// Guard layer — offline ABI checks for the SPL vault client builders.
//
// These are pure encoding/account-layout assertions: no validator, no network.
// They pin the parts of `programs/mandate/INTERFACE.md` §3.2 that a backend
// (chain adapter / desk) will call, so a client change that silently reorders an
// account or a field fails here before it can reach a live mandate.
//
// Run: node --test backend/tests/guard/

import test from "node:test";
import assert from "node:assert/strict";

import {
  PublicKey,
  SystemProgram,
  Keypair,
  IX,
  PROGRAM_ID,
  TOKEN_PROGRAM_ID,
  TOKEN_2022_PROGRAM_ID,
  ASSOCIATED_TOKEN_PROGRAM_ID,
  KIND,
  E,
  mandatePda,
  vaultPda,
  vaultTokenPda,
  vaultTokenAccount,
  ixDepositSpl,
  ixExecuteSpl,
  ixWithdrawSpl,
  decodeTokenAccount,
  decodeMint,
  errorCode,
} from "../../../programs/mandate/client/lib.mjs";

const u64 = (v) => {
  const b = Buffer.alloc(8);
  b.writeBigUInt64LE(BigInt(v), 0);
  return b;
};
const pk = (n) => new PublicKey(Buffer.alloc(32, n));
const tags = { depositSpl: 23, executeSpl: 24, withdrawSpl: 25 };

test("IX tag map exposes the SPL instructions at 23/24/25", () => {
  assert.equal(IX.depositSpl, tags.depositSpl);
  assert.equal(IX.executeSpl, tags.executeSpl);
  assert.equal(IX.withdrawSpl, tags.withdrawSpl);
  // The native tags must not move.
  assert.equal(IX.deposit, 1);
  assert.equal(IX.execute, 2);
  assert.equal(IX.withdraw, 3);
  assert.equal(IX.migrate, 22);
});

test("vault token account is the [b'vault-token', mandate, mint] PDA, not an ATA", () => {
  const owner = pk(1);
  const agent = pk(2);
  const mint = pk(3);
  const mandate = mandatePda(owner, agent);
  const vault = vaultPda(mandate, mint);
  const vaultToken = vaultTokenPda(mandate, mint);

  assert.ok(vaultTokenAccount(mandate, mint).equals(vaultToken));
  assert.ok(vaultTokenAccount(mandate, mint, TOKEN_2022_PROGRAM_ID).equals(vaultToken));
  assert.notEqual(vaultToken.toBase58(), vault.toBase58());
  // ATA derivation is a different address space; it must not be used for the
  // vault token account (the program pins the Pda address).
  const ata = PublicKey.findProgramAddressSync(
    [vault.toBuffer(), TOKEN_PROGRAM_ID.toBuffer(), mint.toBuffer()],
    ASSOCIATED_TOKEN_PROGRAM_ID,
  )[0];
  assert.notEqual(ata.toBase58(), vaultToken.toBase58());
});

test("deposit_spl data and account list match INTERFACE.md §3.2", () => {
  const depositor = pk(10);
  const mandate = pk(11);
  const vault = pk(12);
  const mint = pk(13);
  const depositorToken = pk(14);
  const vaultToken = pk(15);
  const ix = ixDepositSpl({
    depositor,
    mandate,
    vault,
    mint,
    depositorToken,
    vaultToken,
    amount: 500n,
  });

  assert.ok(ix.programId.equals(PROGRAM_ID));
  assert.deepEqual([...ix.data], [...Buffer.concat([Buffer.from([23]), u64(500n)])]);

  assert.equal(ix.keys.length, 9);
  const [k0, k1, k2, k3, k4, k5, k6, k7, k8] = ix.keys;
  assert.ok(k0.pubkey.equals(depositor) && k0.isSigner && k0.isWritable);
  assert.ok(k1.pubkey.equals(mandate) && !k1.isSigner && !k1.isWritable);
  assert.ok(k2.pubkey.equals(vault) && !k2.isSigner);
  assert.ok(k3.pubkey.equals(mint) && !k3.isWritable);
  assert.ok(k4.pubkey.equals(depositorToken) && k4.isWritable);
  assert.ok(k5.pubkey.equals(vaultToken) && k5.isWritable);
  assert.ok(k6.pubkey.equals(TOKEN_PROGRAM_ID));
  assert.ok(k7.pubkey.equals(ASSOCIATED_TOKEN_PROGRAM_ID));
  assert.ok(k8.pubkey.equals(SystemProgram.programId));
});

test("execute_spl data and account list match INTERFACE.md §3.2", () => {
  const agent = Keypair.generate().publicKey;
  const mandate = pk(21);
  const vault = pk(22);
  const tracker = pk(23);
  const destinationWallet = pk(24);
  const owner = pk(25);
  const attestation = pk(26);
  const vaultToken = pk(27);
  const destinationToken = pk(28);
  const mint = pk(29);

  const ix = ixExecuteSpl({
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
    amount: 123n,
    intentSeq: 7n,
    policyVersion: 4n,
    kind: KIND.Transfer,
  });

  assert.deepEqual(
    [...ix.data],
    [
      ...Buffer.concat([
        Buffer.from([24]),
        u64(123n),
        u64(7n),
        u64(4n),
        Buffer.from([KIND.Transfer]),
      ]),
    ],
  );

  assert.equal(ix.keys.length, 11);
  assert.ok(ix.keys[0].pubkey.equals(agent) && ix.keys[0].isSigner);
  assert.ok(ix.keys[1].pubkey.equals(mandate) && !ix.keys[1].isWritable);
  assert.ok(ix.keys[2].pubkey.equals(vault));
  assert.ok(ix.keys[3].pubkey.equals(tracker) && ix.keys[3].isWritable);
  assert.ok(ix.keys[4].pubkey.equals(destinationWallet) && !ix.keys[4].isWritable);
  assert.ok(ix.keys[5].pubkey.equals(owner) && !ix.keys[5].isSigner);
  assert.ok(ix.keys[6].pubkey.equals(attestation));
  assert.ok(ix.keys[7].pubkey.equals(vaultToken) && ix.keys[7].isWritable);
  assert.ok(ix.keys[8].pubkey.equals(destinationToken) && ix.keys[8].isWritable);
  assert.ok(ix.keys[9].pubkey.equals(mint));
  assert.ok(ix.keys[10].pubkey.equals(TOKEN_PROGRAM_ID));

  const coSigned = ixExecuteSpl({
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
    amount: 123n,
    intentSeq: 7n,
    policyVersion: 4n,
    ownerSigns: true,
  });
  assert.ok(coSigned.keys[5].isSigner, "owner co-signs above the threshold");
});

test("withdraw_spl data and account list match INTERFACE.md §3.2", () => {
  const owner = Keypair.generate().publicKey;
  const ix = ixWithdrawSpl({
    owner,
    mandate: pk(31),
    vault: pk(32),
    vaultToken: pk(33),
    ownerToken: pk(34),
    mint: pk(35),
    amount: 250n,
  });

  assert.deepEqual([...ix.data], [...Buffer.concat([Buffer.from([25]), u64(250n)])]);
  assert.equal(ix.keys.length, 7);
  assert.ok(ix.keys[0].pubkey.equals(owner) && ix.keys[0].isSigner && !ix.keys[0].isWritable);
  assert.ok(ix.keys[1].pubkey.equals(pk(31)));
  assert.ok(ix.keys[2].pubkey.equals(pk(32)));
  assert.ok(ix.keys[3].pubkey.equals(pk(33)) && ix.keys[3].isWritable);
  assert.ok(ix.keys[4].pubkey.equals(pk(34)) && ix.keys[4].isWritable);
  assert.ok(ix.keys[5].pubkey.equals(pk(35)));
  assert.ok(ix.keys[6].pubkey.equals(TOKEN_PROGRAM_ID));
});

test("token account / mint decoders read the base layout", () => {
  const mint = pk(41);
  const authority = pk(42);
  const buf = Buffer.alloc(165);
  mint.toBuffer().copy(buf, 0);
  authority.toBuffer().copy(buf, 32);
  buf.writeBigUInt64LE(987654321n, 64);
  buf[108] = 1;

  const t = decodeTokenAccount({ data: buf, owner: TOKEN_PROGRAM_ID, lamports: 2039280 });
  assert.ok(t.mint.equals(mint));
  assert.ok(t.owner.equals(authority));
  assert.equal(t.amount, 987654321n);
  assert.equal(t.state, 1);
  assert.ok(t.programId.equals(TOKEN_PROGRAM_ID));

  const mbuf = Buffer.alloc(82);
  mbuf.writeUInt32LE(1, 0); // mint authority present
  authority.toBuffer().copy(mbuf, 4);
  mbuf.writeBigUInt64LE(1_000_000_000n, 36);
  mbuf[44] = 6;
  mbuf[45] = 1;
  mbuf.writeUInt32LE(0, 46); // no freeze authority

  const m = decodeMint({ data: mbuf, owner: TOKEN_2022_PROGRAM_ID, lamports: 1461600 });
  assert.equal(m.decimals, 6);
  assert.equal(m.isInitialized, true);
  assert.equal(m.supply, 1_000_000_000n);
  assert.ok(m.mintAuthority.equals(authority));
  assert.equal(m.freezeAuthority, null);
  assert.ok(m.programId.equals(TOKEN_2022_PROGRAM_ID));
});

test("error codes used by the SPL path are stable", () => {
  assert.equal(errorCode("UnsupportedMint"), 43);
  assert.equal(errorCode("WrongMint"), 40);
  assert.equal(errorCode("InvalidPda"), 3);
  assert.equal(errorCode("DestNotAllowed"), 16);
  assert.equal(errorCode("WindowCap"), 21);
  assert.equal(E[43], "UnsupportedMint");
  assert.equal(E[40], "WrongMint");
});
