//! Small, explicit helpers: instruction-data reading, zero-copy casts, PDA
//! derivation and the single lamport-movement primitive.
//!
//! Every read is length-checked and every arithmetic operation is checked.
//! There is no `unwrap`, `expect`, `panic` or slice-index-without-check on any
//! value path in this program.

use crate::error::*;
use crate::state::{self, Key};
use bytemuck::{Pod, try_from_bytes, try_from_bytes_mut};
use solana_program::{
    account_info::AccountInfo,
    entrypoint::ProgramResult,
    instruction::{AccountMeta, Instruction},
    program::{invoke, invoke_signed},
    program_error::ProgramError,
    pubkey::Pubkey,
};

/// Cursor over instruction data with checked reads.
pub struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn take(&mut self, n: usize) -> Result<&'a [u8], ProgramError> {
        let end = self
            .pos
            .checked_add(n)
            .ok_or_else(|| e(E_INVALID_INSTRUCTION))?;
        if end > self.data.len() {
            return Err(e(E_INVALID_INSTRUCTION));
        }
        let out = &self.data[self.pos..end];
        self.pos = end;
        Ok(out)
    }

    pub fn u8(&mut self) -> Result<u8, ProgramError> {
        Ok(self.take(1)?[0])
    }

    pub fn u16(&mut self) -> Result<u16, ProgramError> {
        let b = self.take(2)?;
        Ok(u16::from_le_bytes([b[0], b[1]]))
    }

    pub fn u32(&mut self) -> Result<u32, ProgramError> {
        let b = self.take(4)?;
        Ok(u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
    }

    pub fn u64(&mut self) -> Result<u64, ProgramError> {
        let b = self.take(8)?;
        Ok(u64::from_le_bytes([
            b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7],
        ]))
    }

    pub fn i64(&mut self) -> Result<i64, ProgramError> {
        self.u64().map(|v| v as i64)
    }

    pub fn key(&mut self) -> Result<Key, ProgramError> {
        let b = self.take(32)?;
        let mut k = [0u8; 32];
        k.copy_from_slice(b);
        Ok(k)
    }

    pub fn bytes8(&mut self) -> Result<[u8; 8], ProgramError> {
        let b = self.take(8)?;
        let mut k = [0u8; 8];
        k.copy_from_slice(b);
        Ok(k)
    }

    pub fn fixed(&mut self, n: usize) -> Result<&'a [u8], ProgramError> {
        self.take(n)
    }

    /// Reject trailing bytes: an instruction is either exactly its layout or
    /// it is malformed. This stops hidden fields from being smuggled in.
    pub fn finish(&self) -> Result<(), ProgramError> {
        if self.pos == self.data.len() {
            Ok(())
        } else {
            Err(e(E_INVALID_INSTRUCTION))
        }
    }
}

pub fn account<'a, 'b>(
    accounts: &'a [AccountInfo<'b>],
    index: usize,
) -> Result<&'a AccountInfo<'b>, ProgramError> {
    accounts.get(index).ok_or_else(|| e(E_INVALID_INSTRUCTION))
}

pub fn require_signer(ai: &AccountInfo) -> ProgramResult {
    if !ai.is_signer {
        return Err(e(E_NOT_SIGNER));
    }
    Ok(())
}

pub fn require_writable(ai: &AccountInfo) -> ProgramResult {
    if !ai.is_writable {
        return Err(e(E_ACCOUNT_NOT_WRITABLE));
    }
    Ok(())
}

pub fn key_matches(k: &Key, who: &Pubkey) -> bool {
    *k == who.to_bytes()
}

pub fn is_zero(k: &Key) -> bool {
    let mut acc = 0u8;
    for b in k.iter() {
        acc |= *b;
    }
    acc == 0
}

pub fn as_pubkey(k: &Key) -> Pubkey {
    Pubkey::new_from_array(*k)
}

/// Derive a PDA and assert that the supplied account is that PDA.
pub fn expect_pda(
    program_id: &Pubkey,
    seeds: &[&[u8]],
    account: &AccountInfo,
    code: u32,
) -> Result<u8, ProgramError> {
    let (expected, bump) = Pubkey::find_program_address(seeds, program_id);
    if expected != *account.key {
        return Err(e(code));
    }
    Ok(bump)
}

pub fn cast_mut<'a, T: Pod>(
    data: &'a mut [u8],
    disc: [u8; 8],
    space: usize,
) -> Result<&'a mut T, ProgramError> {
    if data.len() != space {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    if data[..8] != disc {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    try_from_bytes_mut(&mut data[8..]).map_err(|_| e(E_INVALID_ACCOUNT_DATA))
}

pub fn cast_ref<'a, T: Pod>(
    data: &'a [u8],
    disc: [u8; 8],
    space: usize,
) -> Result<&'a T, ProgramError> {
    if data.len() != space {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    if data[..8] != disc {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    try_from_bytes(&data[8..]).map_err(|_| e(E_INVALID_ACCOUNT_DATA))
}

/// Create a program-owned PDA account, paid for by `payer`. The PDA signs the
/// `create_account` CPI with its own seeds; no external key can do this.
/// `seeds_with_bump` must end with the bump byte slice.
pub fn create_pda<'a>(
    program_id: &Pubkey,
    payer: &AccountInfo<'a>,
    new_account: &AccountInfo<'a>,
    system_program: &AccountInfo<'a>,
    space: usize,
    rent_min: u64,
    seeds_with_bump: &[&[u8]],
) -> ProgramResult {
    create_pda_owned(
        payer,
        new_account,
        system_program,
        space,
        rent_min,
        program_id,
        seeds_with_bump,
    )
}

/// Same as `create_pda` but with an explicit owning program. Used to create an
/// SPL token account (owner = the token program) at a PDA of this program; the
/// PDA still signs its own `create_account`.
pub fn create_pda_owned<'a>(
    payer: &AccountInfo<'a>,
    new_account: &AccountInfo<'a>,
    system_program: &AccountInfo<'a>,
    space: usize,
    rent_min: u64,
    owner: &Pubkey,
    seeds_with_bump: &[&[u8]],
) -> ProgramResult {
    // System instruction `CreateAccount`, encoded by hand (tag 0 + lamports +
    // space + owner). Keeping the encoding local avoids pulling serde/bincode
    // into the program and keeps the deployed binary small.
    let mut data = [0u8; 4 + 8 + 8 + 32];
    data[..4].copy_from_slice(&0u32.to_le_bytes()); // SystemInstruction::CreateAccount
    data[4..12].copy_from_slice(&rent_min.to_le_bytes());
    data[12..20].copy_from_slice(&(space as u64).to_le_bytes());
    data[20..52].copy_from_slice(owner.as_ref());
    let ix = Instruction {
        program_id: solana_system_interface::program::id(),
        accounts: vec![
            AccountMeta::new(*payer.key, true),
            AccountMeta::new(*new_account.key, true),
        ],
        data: data.to_vec(),
    };
    invoke_signed(
        &ix,
        &[payer.clone(), new_account.clone(), system_program.clone()],
        &[seeds_with_bump],
    )
}

/// Move lamports between two accounts owned by this program or by the system
/// program. This is the ONLY place funds leave a vault.
///
/// Checks performed by the caller (order matters, see `execute`):
/// amount > 0, amount <= per-tx max, amount <= remaining window, destination
/// allowed, vault stays rent-exempt. This function additionally refuses
/// self-transfers and any unchecked arithmetic.
pub fn move_lamports(
    from: &AccountInfo,
    to: &AccountInfo,
    amount: u64,
    min_from_remaining: u64,
) -> ProgramResult {
    if from.key == to.key {
        return Err(e(E_INVALID_AMOUNT));
    }
    if !from.is_writable || !to.is_writable {
        return Err(e(E_ACCOUNT_NOT_WRITABLE));
    }
    if amount == 0 {
        return Err(e(E_INVALID_AMOUNT));
    }
    let from_balance = from.lamports();
    let new_from = from_balance
        .checked_sub(amount)
        .ok_or_else(|| e(E_INSUFFICIENT_VAULT))?;
    if new_from < min_from_remaining {
        return Err(e(E_BELOW_RENT_MINIMUM));
    }
    let new_to = to
        .lamports()
        .checked_add(amount)
        .ok_or_else(|| e(E_MATH_OVERFLOW))?;

    // Both balances are computed before either write, so an error can never
    // leave a half-applied move (the runtime would roll back anyway).
    **from
        .try_borrow_mut_lamports()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))? = new_from;
    **to
        .try_borrow_mut_lamports()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))? = new_to;
    Ok(())
}

/// Canonical hash of an ordered account-metas list: for each meta,
/// `pubkey(32) || is_signer(1) || is_writable(1)`.
pub fn metas_hash(metas: &[AccountMeta], count: usize) -> Result<[u8; 32], ProgramError> {
    if count > state::MAX_CPI_ACCOUNTS {
        return Err(e(E_CPI_ACCOUNT_INVALID));
    }
    let mut buf = [0u8; state::MAX_CPI_ACCOUNTS * 34];
    let mut n = 0usize;
    for i in 0..count {
        let m = metas.get(i).ok_or_else(|| e(E_CPI_ACCOUNT_INVALID))?;
        let bytes = m.pubkey.to_bytes();
        let need = n.checked_add(34).ok_or_else(|| e(E_MATH_OVERFLOW))?;
        if need > buf.len() {
            return Err(e(E_CPI_ACCOUNT_INVALID));
        }
        buf[n..n + 32].copy_from_slice(&bytes);
        buf[n + 32] = u8::from(m.is_signer);
        buf[n + 33] = u8::from(m.is_writable);
        n = need;
    }
    let h = solana_program::hash::hashv(&[&buf[..n]]).to_bytes();
    Ok(h)
}

pub fn invoke_cpi<'a>(
    ix: &Instruction,
    accounts: &[AccountInfo<'a>],
    signer_seeds: &[&[&[u8]]],
) -> ProgramResult {
    if signer_seeds.is_empty() {
        invoke(ix, accounts)
    } else {
        invoke_signed(ix, accounts, signer_seeds)
    }
}
