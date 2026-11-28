// Shared end-to-end flow, no TEE: initialize -> deposit -> execute ->
// block over-cap -> freeze -> withdraw. Used by e2e-local.mjs and
// e2e-devnet.mjs so the same assertions run on both clusters.

import {
  Connection, Keypair, NATIVE_MINT, SPACE,
  SOL, rand32, nowTs,
  vaultPda, trackerPda, logPda, attestPda,
  ixInitialize, ixDeposit, ixExecute, ixWithdraw, ixFreeze,
  ixSetAttestation, ixSetLimits, ixAddDestination, ixAttest,
  decodeMandateInfo, decodeVault, decodeTracker, errorCode,
  send, sendExpectFail, assertError, airdrop,
} from "./lib.mjs";

export async function runE2E({ connection, owner, agent, registrar, destination, log = console.log }) {
  const steps = [];
  const record = (step, extra = {}) => {
    steps.push({ step, at: new Date().toISOString(), ...extra });
    log(`${extra.status || "OK"}  ${step}${extra.signature ? `  ${extra.signature}` : ""}`);
  };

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
  const vault = vaultPda(mandate);
  const tracker = trackerPda(mandate);
  const attestation = attestPda(mandate);

  // 1. initialize
  let sig = await send(connection, [init.ix], owner.publicKey, [owner]);
  const md0 = decodeMandateInfo(await connection.getAccountInfo(mandate));
  record("initialize", { status: "ALLOW", signature: sig, mandate: mandate.toBase58(), vault: vault.toBase58(), version: String(md0.version) });

  // 2. owner pins the registrar and the registrar attests the code hash
  sig = await send(connection,
    [ixSetAttestation({ owner: owner.publicKey, mandate, expectedVersion: 1n, mode: 1, registrar: registrar.publicKey, maxAgeSecs: 3600 })],
    owner.publicKey, [owner]);
  record("set_attestation(registrar)", { status: "ALLOW", signature: sig });

  sig = await send(connection,
    [ixAttest({ registrar: registrar.publicKey, mandate, attestation, codeHash, quoteSha256: rand32(), issuedAt: nowTs(-1), expiresAt: nowTs(1800), seq: 1n })],
    registrar.publicKey, [registrar]);
  record("attest(code_hash pinned)", { status: "ALLOW", signature: sig });

  // 3. policy: 0.1 SOL per tx, 0.5 SOL rolling 24h, one destination
  sig = await send(connection,
    [ixSetLimits({ owner: owner.publicKey, mandate, expectedVersion: 2n, mint: NATIVE_MINT, perTxMax: SOL(0.1), windowCap: SOL(0.5), approvalThreshold: 0n })],
    owner.publicKey, [owner]);
  record("set_limits(0.1/tx, 0.5/24h)", { status: "ALLOW", signature: sig });

  sig = await send(connection,
    [ixAddDestination({ owner: owner.publicKey, mandate, expectedVersion: 3n, destination: destination.publicKey })],
    owner.publicKey, [owner]);
  record("add_destination", { status: "ALLOW", signature: sig });

  // 4. deposit
  const vaultBefore = (await connection.getAccountInfo(vault)).lamports;
  sig = await send(connection,
    [ixDeposit({ depositor: owner.publicKey, vault, amount: SOL(1) })],
    owner.publicKey, [owner]);
  const vaultAfter = (await connection.getAccountInfo(vault)).lamports;
  record("deposit(1 SOL)", { status: "ALLOW", signature: sig, vaultDeltaLamports: String(vaultAfter - vaultBefore) });

  // 5. execute at the per-tx maximum
  const destBefore = (await connection.getAccountInfo(destination.publicKey)).lamports;
  sig = await send(connection,
    [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: destination.publicKey, owner: owner.publicKey, attestation, amount: SOL(0.1), intentSeq: 1n, policyVersion: 4n })],
    agent.publicKey, [agent]);
  const destAfter = (await connection.getAccountInfo(destination.publicKey)).lamports;
  record("execute(0.1 SOL, exactly per_tx_max)", { status: "ALLOW", signature: sig, destinationDeltaLamports: String(destAfter - destBefore) });

  // 6. fill the 24h window to exactly the cap, then block cap+1
  let seq = 2n;
  for (let i = 0; i < 4; i++) {
    sig = await send(connection,
      [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: destination.publicKey, owner: owner.publicKey, attestation, amount: SOL(0.1), intentSeq: seq++, policyVersion: 4n })],
      agent.publicKey, [agent]);
    record(`execute(0.1 SOL, window ${(i + 2) * 0.1}/0.5)`, { status: "ALLOW", signature: sig });
  }
  const t = decodeTracker(await connection.getAccountInfo(tracker));
  const spent = t.mints[0].buckets.reduce((a, b) => a + b.amount, 0n);
  if (spent !== SOL(0.5)) throw new Error(`expected exactly 0.5 SOL spent, got ${spent}`);

  const denied = await sendExpectFail(connection,
    [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: destination.publicKey, owner: owner.publicKey, attestation, amount: 1n, intentSeq: seq++, policyVersion: 4n })],
    agent.publicKey, [agent]);
  assertError(denied, errorCode("WindowCap"), "cap+1");
  record("execute(0.5 SOL + 1 lamport) -> denied", {
    status: "DENY", expected: "WindowCap", got: "WindowCap", signature: denied.sig, err: denied.err,
  });

  // 7. freeze blocks the agent
  sig = await send(connection, [ixFreeze({ signer: owner.publicKey, mandate, frozen: true })], owner.publicKey, [owner]);
  record("freeze", { status: "ALLOW", signature: sig });

  const frozenDenied = await sendExpectFail(connection,
    [ixExecute({ agent: agent.publicKey, mandate, vault, tracker, destination: destination.publicKey, owner: owner.publicKey, attestation, amount: 1000n, intentSeq: seq++, policyVersion: 5n })],
    agent.publicKey, [agent]);
  assertError(frozenDenied, errorCode("MandateFrozen"), "frozen execute");
  record("execute while frozen -> denied", {
    status: "DENY", expected: "MandateFrozen", got: "MandateFrozen", signature: frozenDenied.sig, err: frozenDenied.err,
  });

  // 8. owner withdraws with the open-source program, no platform involved
  sig = await send(connection,
    [ixWithdraw({ owner: owner.publicKey, mandate, vault, destination: destination.publicKey, amount: SOL(0.2) })],
    owner.publicKey, [owner]);
  const v = decodeVault(await connection.getAccountInfo(vault));
  record("withdraw(0.2 SOL) while frozen", { status: "ALLOW", signature: sig, vaultBalanceAfter: String(v.lamports - Number(v.rentExemptMin) * 0) });

  const finalState = decodeMandateInfo(await connection.getAccountInfo(mandate));
  return {
    mandate: mandate.toBase58(),
    vault: vault.toBase58(),
    tracker: tracker.toBase58(),
    codeHash: codeHash.toString("hex"),
    version: String(finalState.version),
    status: finalState.status,
    steps,
  };
}

export { Keypair, airdrop, Connection };
