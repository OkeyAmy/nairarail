//! Test fixture: a minimal "allowlisted program" used to prove that
//! `execute` only performs a CPI into an owner-approved program with the
//! owner-approved discriminator and account-metas shape.
//!
//! It moves no value and touches no account data. It logs
//! `MOCK_ROUTE_OK <disc-hex> <payload-len>` so the test suite can assert that
//! the CPI actually ran.

use solana_program::{
    account_info::AccountInfo, entrypoint, entrypoint::ProgramResult, msg, program_error::ProgramError,
    pubkey::Pubkey,
};

entrypoint!(process);

pub fn process(_program_id: &Pubkey, _accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    if data.len() < 8 {
        return Err(ProgramError::InvalidInstructionData);
    }
    let mut hex = [0u8; 16];
    const HEX: &[u8; 16] = b"0123456789abcdef";
    for i in 0..8 {
        hex[i * 2] = HEX[(data[i] >> 4) as usize];
        hex[i * 2 + 1] = HEX[(data[i] & 0x0f) as usize];
    }
    let disc = core::str::from_utf8(&hex).unwrap_or("badhex");
    msg!("MOCK_ROUTE_OK disc={} payload_len={}", disc, data.len() - 8);
    Ok(())
}
