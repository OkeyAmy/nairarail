//! Stable error codes. The number is part of the interface: clients, the TEE
//! policy mirror and the test suite all match on `ProgramError::Custom(n)`.
//! Never renumber; only append.
#![allow(dead_code)]

use solana_program::program_error::ProgramError;

pub const E_INVALID_INSTRUCTION: u32 = 1;
pub const E_INVALID_ACCOUNT_DATA: u32 = 2;
pub const E_INVALID_PDA: u32 = 3;
pub const E_UNAUTHORIZED: u32 = 4;
pub const E_OWNER_MISMATCH: u32 = 5;
pub const E_AGENT_MISMATCH: u32 = 6;
pub const E_MANDATE_FROZEN: u32 = 7;
pub const E_MANDATE_EXPIRED: u32 = 8;
pub const E_MANDATE_CLOSED: u32 = 9;
pub const E_POLICY_VERSION_MISMATCH: u32 = 10;
pub const E_ATTESTATION_MISSING: u32 = 11;
pub const E_ATTESTATION_EXPIRED: u32 = 12;
pub const E_ATTESTATION_CODE_MISMATCH: u32 = 13;
pub const E_ATTESTATION_MODE_UNSUPPORTED: u32 = 14;
pub const E_MINT_NOT_ALLOWED: u32 = 15;
pub const E_DEST_NOT_ALLOWED: u32 = 16;
pub const E_PROGRAM_NOT_ALLOWED: u32 = 17;
pub const E_ROUTE_NOT_ALLOWED: u32 = 18;
pub const E_METAS_HASH_MISMATCH: u32 = 19;
pub const E_PER_TX_MAX: u32 = 20;
pub const E_WINDOW_CAP: u32 = 21;
pub const E_APPROVAL_REQUIRED: u32 = 22;
pub const E_COOLDOWN: u32 = 23;
pub const E_OUTSIDE_HOURS: u32 = 24;
pub const E_INTENT_SEQ_NOT_MONOTONIC: u32 = 25;
pub const E_INSUFFICIENT_VAULT: u32 = 26;
pub const E_BELOW_RENT_MINIMUM: u32 = 27;
pub const E_MATH_OVERFLOW: u32 = 28;
pub const E_INVALID_AMOUNT: u32 = 29;
pub const E_REDUCE_ONLY_VIOLATION: u32 = 30;
pub const E_TIMELOCK_NOT_ELAPSED: u32 = 31;
pub const E_MIGRATION_NOT_ENABLED: u32 = 32;
pub const E_SLOT_CAPACITY: u32 = 33;
pub const E_DUPLICATE_ENTRY: u32 = 34;
pub const E_INVALID_CONFIG: u32 = 35;
pub const E_ACTION_RATE_LIMIT: u32 = 36;
pub const E_VAULT_IN_CPI_FORBIDDEN: u32 = 37;
pub const E_CPI_ACCOUNT_INVALID: u32 = 38;
pub const E_LOG_NOT_MONOTONIC: u32 = 39;
pub const E_WRONG_MINT: u32 = 40;
pub const E_ACCOUNT_NOT_WRITABLE: u32 = 41;
pub const E_ATTESTATION_SELF: u32 = 42;
pub const E_UNSUPPORTED_MINT: u32 = 43;
pub const E_GUARDIAN_NOT_AUTHORIZED: u32 = 44;
pub const E_NOT_SIGNER: u32 = 45;
pub const E_NOT_FOUND: u32 = 46;

#[inline(always)]
pub fn e(code: u32) -> ProgramError {
    ProgramError::Custom(code)
}
