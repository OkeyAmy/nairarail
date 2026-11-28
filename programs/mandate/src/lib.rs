//! Sealed Mandate — on-chain custody and policy program.
//!
//! The authoritative half of the hybrid enforcement model (board decisions
//! #17/#18): the chain bounds *value*; the TEE bounds *meaning*. No key can
//! move the vault directly: every outflow is an instruction that re-checks the
//! owner-signed policy and updates the rolling spend counter in the same
//! instruction that moves the lamports.
//!
//! Built without Anchor: the account layout and instruction ABI are fixed-size,
//! hand-written and documented in `INTERFACE.md`. That keeps the audited
//! surface small and the byte layout stable for the TEE and the dashboard.

#![allow(unexpected_cfgs)]

pub mod error;
pub mod processor;
pub mod state;
pub mod util;

use solana_program::{
    account_info::AccountInfo, entrypoint, entrypoint::ProgramResult, pubkey::Pubkey,
};

entrypoint!(process_instruction);

/// The devnet deployment address. The program logic always uses the runtime
/// `program_id` (so a rebuild deployed elsewhere still derives its own PDAs);
/// this constant is the published address clients bind to.
pub const ID: Pubkey = solana_program::pubkey!("7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8");

pub fn process_instruction(
    program_id: &Pubkey,
    accounts: &[AccountInfo],
    instruction_data: &[u8],
) -> ProgramResult {
    processor::process(program_id, accounts, instruction_data)
}
