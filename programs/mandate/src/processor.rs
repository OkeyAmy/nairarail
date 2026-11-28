//! Instruction handlers. The order of checks inside `execute` is the security
//! argument, so it is written out linearly and every branch returns a specific
//! error code. See INTERFACE.md for the full invariant list.

use crate::error::*;
use crate::state::*;
use crate::util::*;
use bytemuck::Zeroable;
use solana_program::{
    account_info::AccountInfo,
    clock::Clock,
    entrypoint::ProgramResult,
    instruction::{AccountMeta, Instruction},
    program::{invoke, invoke_signed},
    program_error::ProgramError,
    pubkey::Pubkey,
    rent::Rent,
    sysvar::Sysvar,
};

// SPL token programs this program is willing to route value through. Accepting
// an arbitrary "token program" account would let a caller fake a successful
// transfer, so the set is closed (deny by default).
const TOKEN_PROGRAM_ID: Pubkey = solana_program::pubkey!("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
const TOKEN_2022_PROGRAM_ID: Pubkey =
    solana_program::pubkey!("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");
const ASSOCIATED_TOKEN_PROGRAM_ID: Pubkey =
    solana_program::pubkey!("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL");

/// Base (legacy) token-account layout: 165 bytes. Token-2022 accounts are this
/// prefix plus account extensions, so a `>=` length check is the correct one.
const TOKEN_ACCOUNT_MIN_LEN: usize = 165;
/// Base mint layout: 82 bytes (extensions follow in Token-2022).
const MINT_MIN_LEN: usize = 82;
/// SPL Token instruction `TransferChecked` (also supported by Token-2022).
const TOKEN_IX_TRANSFER_CHECKED: u8 = 12;
/// SPL Token instruction `InitializeAccount3` (owner passed as data, no rent
/// sysvar account required).
const TOKEN_IX_INITIALIZE_ACCOUNT3: u8 = 18;

// ---------------------------------------------------------------------------
// Dispatch
// ---------------------------------------------------------------------------

pub const IX_INITIALIZE: u8 = 0;
pub const IX_DEPOSIT: u8 = 1;
pub const IX_EXECUTE: u8 = 2;
pub const IX_WITHDRAW: u8 = 3;
pub const IX_FREEZE: u8 = 4;
pub const IX_UPDATE_POLICY: u8 = 5;
pub const IX_SET_GUARDIANS: u8 = 6;
pub const IX_LOG_ANCHOR: u8 = 7;
pub const IX_SET_LIMITS: u8 = 8;
pub const IX_ADD_DESTINATION: u8 = 9;
pub const IX_REMOVE_DESTINATION: u8 = 10;
pub const IX_ADD_PROGRAM: u8 = 11;
pub const IX_REMOVE_PROGRAM: u8 = 12;
pub const IX_SET_ROUTE: u8 = 13;
pub const IX_REMOVE_ROUTE: u8 = 14;
pub const IX_SET_WINDOW: u8 = 15;
pub const IX_SET_ATTESTATION: u8 = 16;
pub const IX_PROPOSE_OWNER: u8 = 17;
pub const IX_ACCEPT_OWNER: u8 = 18;
pub const IX_GUARDIAN_ROTATE_OWNER: u8 = 19;
pub const IX_CANCEL_OWNER_PROPOSAL: u8 = 20;
pub const IX_ATTEST: u8 = 21;
pub const IX_MIGRATE: u8 = 22;
pub const IX_DEPOSIT_SPL: u8 = 23;
pub const IX_EXECUTE_SPL: u8 = 24;
pub const IX_WITHDRAW_SPL: u8 = 25;

pub fn process(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let tag = *data.first().ok_or_else(|| e(E_INVALID_INSTRUCTION))?;
    let payload = &data[1..];
    match tag {
        IX_INITIALIZE => initialize(program_id, accounts, payload),
        IX_DEPOSIT => deposit(program_id, accounts, payload),
        IX_EXECUTE => execute(program_id, accounts, payload),
        IX_WITHDRAW => withdraw(program_id, accounts, payload),
        IX_FREEZE => freeze(program_id, accounts, payload),
        IX_UPDATE_POLICY => update_policy(program_id, accounts, payload),
        IX_SET_GUARDIANS => set_guardians(program_id, accounts, payload),
        IX_LOG_ANCHOR => log_anchor(program_id, accounts, payload),
        IX_SET_LIMITS => set_limits(program_id, accounts, payload),
        IX_ADD_DESTINATION => add_destination(program_id, accounts, payload),
        IX_REMOVE_DESTINATION => remove_destination(program_id, accounts, payload),
        IX_ADD_PROGRAM => add_program(program_id, accounts, payload),
        IX_REMOVE_PROGRAM => remove_program(program_id, accounts, payload),
        IX_SET_ROUTE => set_route(program_id, accounts, payload),
        IX_REMOVE_ROUTE => remove_route(program_id, accounts, payload),
        IX_SET_WINDOW => set_window(program_id, accounts, payload),
        IX_SET_ATTESTATION => set_attestation(program_id, accounts, payload),
        IX_PROPOSE_OWNER => propose_owner(program_id, accounts, payload),
        IX_ACCEPT_OWNER => accept_owner(program_id, accounts, payload),
        IX_GUARDIAN_ROTATE_OWNER => guardian_rotate_owner(program_id, accounts, payload),
        IX_CANCEL_OWNER_PROPOSAL => cancel_owner_proposal(program_id, accounts, payload),
        IX_ATTEST => attest(program_id, accounts, payload),
        IX_MIGRATE => migrate(program_id, accounts, payload),
        IX_DEPOSIT_SPL => deposit_spl(program_id, accounts, payload),
        IX_EXECUTE_SPL => execute_spl(program_id, accounts, payload),
        IX_WITHDRAW_SPL => withdraw_spl(program_id, accounts, payload),
        _ => Err(e(E_INVALID_INSTRUCTION)),
    }
}

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------

fn load_mandate_ro<'a>(
    program_id: &Pubkey,
    ai: &'a AccountInfo,
) -> Result<core::cell::Ref<'a, &'a mut [u8]>, ProgramError> {
    if ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    ai.try_borrow_data().map_err(|_| e(E_INVALID_ACCOUNT_DATA))
}

/// Owner-only mutation preamble: the signer is the on-chain owner and the
/// expected policy version matches (design §9.3: an old signed transaction
/// cannot replay against a newer policy).
fn require_owner_version(
    program_id: &Pubkey,
    owner_ai: &AccountInfo,
    mandate_ai: &AccountInfo,
    expected_version: u64,
) -> Result<(), ProgramError> {
    require_signer(owner_ai)?;
    if mandate_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let data = mandate_ai
        .try_borrow_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_ref::<Mandate>(&data[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    if !key_matches(&md.owner, owner_ai.key) {
        return Err(e(E_OWNER_MISMATCH));
    }
    if md.version != expected_version {
        return Err(e(E_POLICY_VERSION_MISMATCH));
    }
    if md.status == STATUS_CLOSED {
        return Err(e(E_MANDATE_CLOSED));
    }
    Ok(())
}

/// Owner-only preamble for setters that carry no version.
fn require_owner(program_id: &Pubkey, owner_ai: &AccountInfo, mandate_ai: &AccountInfo) -> ProgramResult {
    require_signer(owner_ai)?;
    if mandate_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let data = mandate_ai
        .try_borrow_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_ref::<Mandate>(&data[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    if !key_matches(&md.owner, owner_ai.key) {
        return Err(e(E_OWNER_MISMATCH));
    }
    if md.status == STATUS_CLOSED {
        return Err(e(E_MANDATE_CLOSED));
    }
    Ok(())
}

fn bump_version(md: &mut Mandate) -> ProgramResult {
    md.version = md.version.checked_add(1).ok_or_else(|| e(E_MATH_OVERFLOW))?;
    Ok(())
}

fn find_mint_slot(policy: &Policy, mint: &Key) -> Option<usize> {
    policy
        .mints
        .iter()
        .position(|m| m.used != 0 && m.mint == *mint)
}

fn dest_allowed(policy: &Policy, dest: &Pubkey) -> bool {
    let k = dest.to_bytes();
    policy
        .destinations
        .iter()
        .any(|d| d.used != 0 && d.key == k)
}

fn first_free_mint(policy: &Policy) -> Option<usize> {
    policy.mints.iter().position(|m| m.used == 0)
}

fn first_free_dest(policy: &Policy) -> Option<usize> {
    policy.destinations.iter().position(|d| d.used == 0)
}

fn first_free_program(policy: &Policy) -> Option<usize> {
    policy.programs.iter().position(|p| p.used == 0)
}

fn first_free_route(policy: &Policy) -> Option<usize> {
    policy.routes.iter().position(|r| r.used == 0)
}

fn read_clock() -> Result<Clock, ProgramError> {
    Clock::get()
}

/// Hour floor: `now - now % 3600`.
fn hour_start(now: i64) -> i64 {
    now - now.rem_euclid(HOUR)
}

fn utc_hour(now: i64) -> u8 {
    (now.rem_euclid(86_400) / HOUR) as u8
}

/// Rent-exempt minimum without the panic path in `minimum_balance`: the
/// program must never abort on a value path.
fn rent_minimum(rent: &Rent, space: usize) -> Result<u64, ProgramError> {
    rent.try_minimum_balance(space).ok_or_else(|| e(E_INVALID_CONFIG))
}

// ---------------------------------------------------------------------------
// SPL token helpers (no `spl-token` crate: the two instructions and the two
// account layouts this program needs are small, fixed, and written out here)
// ---------------------------------------------------------------------------

fn is_token_program(key: &Pubkey) -> bool {
    *key == TOKEN_PROGRAM_ID || *key == TOKEN_2022_PROGRAM_ID
}

/// Read `(mint, owner)` from a token account. The account must be owned by the
/// token program the caller supplied, and the supplied program must be one of
/// the two known token programs. Token-2022 accounts carry extensions after the
/// 165-byte base layout, so only the prefix is read.
fn parse_token_account(
    ai: &AccountInfo,
    token_program: &Pubkey,
) -> Result<(Key, Key), ProgramError> {
    if !is_token_program(token_program) || ai.owner != token_program {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let d = ai
        .try_borrow_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    if d.len() < TOKEN_ACCOUNT_MIN_LEN {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let mut mint = [0u8; 32];
    mint.copy_from_slice(&d[0..32]);
    let mut owner = [0u8; 32];
    owner.copy_from_slice(&d[32..64]);
    Ok((mint, owner))
}

/// Read the decimals field of a mint. Layout (both token programs, base):
/// `mint_authority COption<Pubkey> (36) | supply u64 (8) | decimals u8 (1) |
/// is_initialized u8 (1)` → decimals at offset 44.
fn read_mint_decimals(ai: &AccountInfo, token_program: &Pubkey) -> Result<u8, ProgramError> {
    if !is_token_program(token_program) || ai.owner != token_program {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let d = ai
        .try_borrow_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    if d.len() < MINT_MIN_LEN || d[45] != 1 {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    Ok(d[44])
}

/// `[b"vault-token", mandate, mint]` — the SPL token account whose authority is
/// the `Vault` PDA. One per (mandate, mint). Note: this is a program PDA, not an
/// associated token account (see INTERFACE.md §8 #11).
fn vault_token_address(
    program_id: &Pubkey,
    mandate_key: &Pubkey,
    mint: &Key,
) -> (Pubkey, u8) {
    Pubkey::find_program_address(
        &[b"vault-token", mandate_key.as_ref(), &mint[..]],
        program_id,
    )
}

/// SPL Token `TransferChecked`: tag 12, amount u64 LE, decimals u8.
/// Accounts: source (w), mint (r), destination (w), authority (signer).
fn transfer_checked_ix(
    token_program: &Pubkey,
    source: &Pubkey,
    mint: &Pubkey,
    destination: &Pubkey,
    authority: &Pubkey,
    amount: u64,
    decimals: u8,
) -> Instruction {
    let mut data = [0u8; 10];
    data[0] = TOKEN_IX_TRANSFER_CHECKED;
    data[1..9].copy_from_slice(&amount.to_le_bytes());
    data[9] = decimals;
    Instruction {
        program_id: *token_program,
        accounts: vec![
            AccountMeta::new(*source, false),
            AccountMeta::new_readonly(*mint, false),
            AccountMeta::new(*destination, false),
            AccountMeta::new_readonly(*authority, true),
        ],
        data: data.to_vec(),
    }
}

/// SPL Token `InitializeAccount3`: tag 18, owner[32]. Accounts: account (w),
/// mint (r). Used once, when the vault token PDA is created. `InitializeAccount3`
/// avoids the rent sysvar (which is not in the deposit account list).
fn initialize_account3_ix(
    token_program: &Pubkey,
    account: &Pubkey,
    mint: &Pubkey,
    owner: &Pubkey,
) -> Instruction {
    let mut data = [0u8; 33];
    data[0] = TOKEN_IX_INITIALIZE_ACCOUNT3;
    data[1..33].copy_from_slice(owner.as_ref());
    Instruction {
        program_id: *token_program,
        accounts: vec![
            AccountMeta::new(*account, false),
            AccountMeta::new_readonly(*mint, false),
        ],
        data: data.to_vec(),
    }
}

// Per-mint Vault ledger fields, used by `mirror_vault_total`.
const VAULT_TOTAL_DEPOSITED: u8 = 0;
const VAULT_TOTAL_WITHDRAWN: u8 = 1;
const VAULT_TOTAL_SPENT: u8 = 2;

/// Mirror a movement into the per-mint `Vault` ledger when the caller supplied
/// the vault account as writable. The enforcement state is the `SpendTracker`;
/// these totals are bookkeeping and `MANDATE_EVENT` is the authoritative
/// history, so the read-only vault shape documented for the SPL instructions
/// is valid and simply skips the mirror. Never a value path.
fn mirror_vault_total(
    vault_ai: &AccountInfo,
    program_id: &Pubkey,
    mandate_key: &Pubkey,
    mint: &Key,
    which: u8,
    amount: u64,
) -> ProgramResult {
    if !vault_ai.is_writable {
        return Ok(());
    }
    if vault_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let mut d = vault_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let v = cast_mut::<Vault>(&mut d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
    if !key_matches(&v.mandate, mandate_key) || v.mint != *mint {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let field = match which {
        VAULT_TOTAL_DEPOSITED => &mut v.total_deposited,
        VAULT_TOTAL_WITHDRAWN => &mut v.total_withdrawn,
        VAULT_TOTAL_SPENT => &mut v.total_spent,
        _ => return Err(e(E_INVALID_INSTRUCTION)),
    };
    *field = field.checked_add(amount).ok_or_else(|| e(E_MATH_OVERFLOW))?;
    Ok(())
}

// ---------------------------------------------------------------------------
// Shared policy checks (native `execute` and `execute_spl` must not drift)
// ---------------------------------------------------------------------------

/// Steps 1–3 of the execute gate: agent identity, mandate state, policy
/// version. Order is part of the interface (INTERFACE.md §4).
fn check_agent_and_state(
    md: &Mandate,
    agent: &AccountInfo,
    policy_version: u64,
    kind: u8,
    now: i64,
) -> ProgramResult {
    if !key_matches(&md.agent_signer, agent.key) {
        return Err(e(E_AGENT_MISMATCH));
    }
    if md.status == STATUS_CLOSED {
        return Err(e(E_MANDATE_CLOSED));
    }
    if now >= md.expires_at {
        return Err(e(E_MANDATE_EXPIRED));
    }
    match md.status {
        STATUS_ACTIVE => {}
        STATUS_FROZEN => {
            if !(md.policy.reduce_only_on_freeze != 0 && kind == KIND_REDUCE_ONLY) {
                return Err(e(E_MANDATE_FROZEN));
            }
        }
        _ => return Err(e(E_MANDATE_FROZEN)),
    }
    if policy_version != md.version {
        return Err(e(E_POLICY_VERSION_MISMATCH));
    }
    Ok(())
}

/// Steps 4–5: the mint must have a closed-set limit slot and the amount must
/// respect the per-transaction maximum.
fn check_mint_limit<'a>(
    md: &'a Mandate,
    mint: &Key,
    amount: u64,
) -> Result<&'a MintLimit, ProgramError> {
    let slot = find_mint_slot(&md.policy, mint).ok_or_else(|| e(E_MINT_NOT_ALLOWED))?;
    let lim = &md.policy.mints[slot];
    if amount > lim.per_tx_max {
        return Err(e(E_PER_TX_MAX));
    }
    Ok(lim)
}

/// Step 6: the owner account must match, and above the threshold it must have
/// signed this exact transaction.
fn check_owner_approval(
    md: &Mandate,
    owner: &AccountInfo,
    amount: u64,
    lim: &MintLimit,
) -> ProgramResult {
    if !key_matches(&md.owner, owner.key) {
        return Err(e(E_OWNER_MISMATCH));
    }
    if lim.approval_threshold > 0 && amount > lim.approval_threshold && !owner.is_signer {
        return Err(e(E_APPROVAL_REQUIRED));
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// Spend tracker (rolling 24 h). Shared by `execute` and `execute_spl` so the
// counter, cooldown, rate and hours rules cannot diverge between the two
// value paths.
// ---------------------------------------------------------------------------

struct SpendPlan {
    slot: usize,
    hour: i64,
}

/// Steps 10–11 of the execute gate. Every check runs before any value moves;
/// the mint slot and hour reset written here are rolled back with the
/// instruction if a later check or the transfer fails.
#[allow(clippy::too_many_arguments)]
fn plan_spend(
    program_id: &Pubkey,
    tracker_ai: &AccountInfo,
    mandate_key: &Pubkey,
    mint: &Key,
    amount: u64,
    intent_seq: u64,
    now: i64,
    window_cap: u64,
    cooldown_secs: i64,
    max_actions_per_hour: u16,
    hours_start: u8,
    hours_end: u8,
) -> Result<SpendPlan, ProgramError> {
    if tracker_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let mut d = tracker_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let t = cast_mut::<SpendTracker>(&mut d[..], ACCOUNT_DISC_TRACKER, TRACKER_SPACE)?;
    if !key_matches(&t.mandate, mandate_key) {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    // Replay protection: strictly increasing.
    if intent_seq <= t.intent_seq {
        return Err(e(E_INTENT_SEQ_NOT_MONOTONIC));
    }
    // Cooldown (a backwards clock counts as no elapsed time).
    if t.last_action_ts > 0 && now.saturating_sub(t.last_action_ts) < cooldown_secs {
        return Err(e(E_COOLDOWN));
    }
    let hour = hour_start(now);
    // Per-hour action rate.
    if t.window_hour_ts != hour {
        t.window_hour_ts = hour;
        t.actions_this_hour = 0;
    }
    if max_actions_per_hour != 0 && t.actions_this_hour >= max_actions_per_hour {
        return Err(e(E_ACTION_RATE_LIMIT));
    }
    // UTC hours window (may wrap, e.g. 22..6).
    if hours_start != 0 || hours_end != 0 {
        let h = utc_hour(now);
        let in_window = if hours_start < hours_end {
            h >= hours_start && h < hours_end
        } else {
            h >= hours_start || h < hours_end
        };
        if !in_window {
            return Err(e(E_OUTSIDE_HOURS));
        }
    }

    let slot_mint = *mint;
    let mut slot = None;
    for (i, m) in t.mints.iter().enumerate() {
        if m.used != 0 && m.mint == slot_mint {
            slot = Some(i);
            break;
        }
    }
    let slot = match slot {
        Some(i) => i,
        None => {
            let free = t.mints.iter().position(|m| m.used == 0);
            match free {
                Some(i) => {
                    t.mints[i] = MintSpend {
                        mint: slot_mint,
                        buckets: [Bucket::zeroed(); BUCKETS],
                        used: 1,
                        _pad: [0u8; 7],
                    };
                    i
                }
                None => return Err(e(E_SLOT_CAPACITY)),
            }
        }
    };

    // Sum the last 24 hourly buckets (including the current hour).
    let mut spent: u64 = 0;
    let oldest = hour.saturating_sub((BUCKETS as i64 - 1) * HOUR);
    for b in t.mints[slot].buckets.iter() {
        if b.start >= oldest && b.amount != 0 {
            spent = spent.checked_add(b.amount).ok_or_else(|| e(E_MATH_OVERFLOW))?;
        }
    }
    let new_total = spent.checked_add(amount).ok_or_else(|| e(E_MATH_OVERFLOW))?;
    if new_total > window_cap {
        return Err(e(E_WINDOW_CAP));
    }
    Ok(SpendPlan { slot, hour })
}

/// Step 13: commit the spend. Runs in the same instruction as the transfer, so
/// a failed transfer or a failed write reverts both.
fn commit_spend(
    program_id: &Pubkey,
    tracker_ai: &AccountInfo,
    plan: SpendPlan,
    intent_seq: u64,
    now: i64,
    amount: u64,
) -> ProgramResult {
    if tracker_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let mut d = tracker_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let t = cast_mut::<SpendTracker>(&mut d[..], ACCOUNT_DISC_TRACKER, TRACKER_SPACE)?;
    t.intent_seq = intent_seq;
    t.last_action_ts = now;
    let bi = plan.hour.div_euclid(HOUR).rem_euclid(BUCKETS as i64) as usize;
    let b = &mut t.mints[plan.slot].buckets[bi];
    if b.start != plan.hour {
        b.start = plan.hour;
        b.amount = 0;
    }
    b.amount = b
        .amount
        .checked_add(amount)
        .ok_or_else(|| e(E_MATH_OVERFLOW))?;
    t.actions_this_hour = t
        .actions_this_hour
        .checked_add(1)
        .ok_or_else(|| e(E_MATH_OVERFLOW))?;
    Ok(())
}

// ---------------------------------------------------------------------------
// initialize
// ---------------------------------------------------------------------------

/// accounts:
/// 0 owner (signer, writable, payer)
/// 1 mandate PDA (writable)
/// 2 vault PDA (writable)
/// 3 spend tracker PDA (writable)
/// 4 log anchor PDA (writable)
/// 5 attestation record PDA (writable)
/// 6 system program
pub fn initialize(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let vault_ai = account(accounts, 2)?;
    let tracker_ai = account(accounts, 3)?;
    let log_ai = account(accounts, 4)?;
    let att_ai = account(accounts, 5)?;
    let system_ai = account(accounts, 6)?;

    require_signer(owner)?;
    require_writable(owner)?;
    if *system_ai.key != solana_system_interface::program::id() {
        return Err(e(E_INVALID_INSTRUCTION));
    }

    let mut r = Reader::new(data);
    let agent_signer = r.key()?;
    let code_hash = r.key()?;
    let policy_hash = r.key()?;
    let expires_at = r.i64()?;
    let attest_max_age = r.i64()?;
    r.finish()?;

    let clock = read_clock()?;
    let now = clock.unix_timestamp;
    if is_zero(&agent_signer) || is_zero(&code_hash) || is_zero(&policy_hash) {
        return Err(e(E_INVALID_CONFIG));
    }
    if expires_at <= now {
        return Err(e(E_MANDATE_EXPIRED));
    }
    if expires_at > now.saturating_add(MAX_EXPIRY_SECS) {
        return Err(e(E_INVALID_CONFIG));
    }
    if !(MIN_ATTEST_MAX_AGE..=MAX_ATTEST_MAX_AGE).contains(&attest_max_age) {
        return Err(e(E_INVALID_CONFIG));
    }

    let owner_key = owner.key.to_bytes();
    let rent = Rent::get()?;

    // --- mandate ---
    let mand_seeds: [&[u8]; 3] = [b"mandate", &owner_key[..], &agent_signer[..]];
    let mbump = expect_pda(program_id, &mand_seeds, mandate_ai, E_INVALID_PDA)?;
    let mb = [mbump];
    let seeds: [&[u8]; 4] = [b"mandate", &owner_key[..], &agent_signer[..], &mb];
    create_pda(
        program_id,
        owner,
        mandate_ai,
        system_ai,
        MANDATE_SPACE,
        rent_minimum(&rent, MANDATE_SPACE)?,
        &seeds,
    )?;

    // --- vault (native SOL slot) ---
    let native = NATIVE_MINT.to_bytes();
    let vault_seeds: [&[u8]; 3] = [b"vault", mandate_ai.key.as_ref(), &native[..]];
    let vbump = expect_pda(program_id, &vault_seeds, vault_ai, E_INVALID_PDA)?;
    let vb = [vbump];
    let seeds: [&[u8]; 4] = [b"vault", mandate_ai.key.as_ref(), &native[..], &vb];
    create_pda(
        program_id,
        owner,
        vault_ai,
        system_ai,
        VAULT_SPACE,
        rent_minimum(&rent, VAULT_SPACE)?,
        &seeds,
    )?;

    // --- spend tracker ---
    let tr_seeds: [&[u8]; 2] = [b"spend", mandate_ai.key.as_ref()];
    let tbump = expect_pda(program_id, &tr_seeds, tracker_ai, E_INVALID_PDA)?;
    let tb = [tbump];
    let seeds: [&[u8]; 3] = [b"spend", mandate_ai.key.as_ref(), &tb];
    create_pda(
        program_id,
        owner,
        tracker_ai,
        system_ai,
        TRACKER_SPACE,
        rent_minimum(&rent, TRACKER_SPACE)?,
        &seeds,
    )?;

    // --- log anchor ---
    let lg_seeds: [&[u8]; 2] = [b"log", mandate_ai.key.as_ref()];
    let lbump = expect_pda(program_id, &lg_seeds, log_ai, E_INVALID_PDA)?;
    let lb = [lbump];
    let seeds: [&[u8]; 3] = [b"log", mandate_ai.key.as_ref(), &lb];
    create_pda(
        program_id,
        owner,
        log_ai,
        system_ai,
        LOG_SPACE,
        rent_minimum(&rent, LOG_SPACE)?,
        &seeds,
    )?;

    // --- attestation record ---
    let at_seeds: [&[u8]; 2] = [b"attestation", mandate_ai.key.as_ref()];
    let abump = expect_pda(program_id, &at_seeds, att_ai, E_INVALID_PDA)?;
    let ab = [abump];
    let seeds: [&[u8]; 3] = [b"attestation", mandate_ai.key.as_ref(), &ab];
    create_pda(
        program_id,
        owner,
        att_ai,
        system_ai,
        ATTEST_SPACE,
        rent_minimum(&rent, ATTEST_SPACE)?,
        &seeds,
    )?;

    // --- write state, only after every account exists ---
    //
    // Every account is written field by field after a zero fill. Large struct
    // literals (a 3.1 KB Mandate, a 12.1 KB LogAnchor) would exceed the SBF
    // 4 KB stack frame, so the layout is never materialised on the stack.
    {
        let mut d = mandate_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        d[..8].copy_from_slice(&ACCOUNT_DISC_MANDATE);
        d[8..].fill(0);
        let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
        md.version = 1;
        md.owner = owner_key;
        md.agent_signer = agent_signer;
        md.code_hash = code_hash;
        md.policy_hash = policy_hash;
        md.created_at = now;
        md.expires_at = expires_at;
        md.status = STATUS_ACTIVE;
        md.bump = mbump;
        md.attestation.mode = ATTEST_MODE_REGISTRAR;
        md.attestation.registrar = owner_key;
        md.attestation.max_age_secs = attest_max_age;
    }
    {
        let mut d = vault_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        d[..8].copy_from_slice(&ACCOUNT_DISC_VAULT);
        d[8..].fill(0);
        let v = cast_mut::<Vault>(&mut d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        v.mandate = mandate_ai.key.to_bytes();
        v.mint = native;
        v.rent_exempt_min = rent_minimum(&rent, VAULT_SPACE)?;
        v.bump = vbump;
    }
    {
        let mut d = tracker_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        d[..8].copy_from_slice(&ACCOUNT_DISC_TRACKER);
        d[8..].fill(0);
        let t = cast_mut::<SpendTracker>(&mut d[..], ACCOUNT_DISC_TRACKER, TRACKER_SPACE)?;
        t.mandate = mandate_ai.key.to_bytes();
        t.bump = tbump;
    }
    {
        let mut d = log_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        d[..8].copy_from_slice(&ACCOUNT_DISC_LOG);
        d[8..].fill(0);
        let l = cast_mut::<LogAnchor>(&mut d[..], ACCOUNT_DISC_LOG, LOG_SPACE)?;
        l.mandate = mandate_ai.key.to_bytes();
        l.bump = lbump;
    }
    {
        let mut d = att_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        d[..8].copy_from_slice(&ACCOUNT_DISC_ATTEST);
        d[8..].fill(0);
        let a = cast_mut::<AttestationRecord>(&mut d[..], ACCOUNT_DISC_ATTEST, ATTEST_SPACE)?;
        a.mandate = mandate_ai.key.to_bytes();
        a.bump = abump;
    }

    solana_program::msg!(
        "MANDATE_EVENT|kind=initialize|mandate={}|owner={}|agent={}|expires_at={}|version=1",
        mandate_ai.key,
        owner.key,
        as_pubkey(&agent_signer),
        expires_at
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// deposit
// ---------------------------------------------------------------------------

/// accounts: 0 depositor (signer, writable), 1 vault (writable), 2 system program
/// args: mint[32], amount u64
pub fn deposit(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let depositor = account(accounts, 0)?;
    let vault_ai = account(accounts, 1)?;
    let system_ai = account(accounts, 2)?;

    require_signer(depositor)?;
    require_writable(depositor)?;
    require_writable(vault_ai)?;
    if *system_ai.key != solana_system_interface::program::id() {
        return Err(e(E_INVALID_INSTRUCTION));
    }
    if vault_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }

    let mut r = Reader::new(data);
    let mint = r.key()?;
    let amount = r.u64()?;
    r.finish()?;
    if amount == 0 {
        return Err(e(E_INVALID_AMOUNT));
    }

    // Validate the vault before moving any money into it.
    let (mandate_key, vault_mint) = {
        let d = vault_ai
            .try_borrow_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_ref::<Vault>(&d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        (as_pubkey(&v.mandate), v.mint)
    };
    if vault_mint != mint {
        return Err(e(E_WRONG_MINT));
    }
    // Re-derive the vault PDA from its own recorded mandate+mint.
    let seeds: [&[u8]; 3] = [b"vault", mandate_key.as_ref(), &mint[..]];
    expect_pda(program_id, &seeds, vault_ai, E_INVALID_PDA)?;

    // System instruction `Transfer`, encoded by hand (tag 2 + lamports).
    let mut data = [0u8; 4 + 8];
    data[..4].copy_from_slice(&2u32.to_le_bytes()); // SystemInstruction::Transfer
    data[4..12].copy_from_slice(&amount.to_le_bytes());
    let ix = Instruction {
        program_id: solana_system_interface::program::id(),
        accounts: vec![
            AccountMeta::new(*depositor.key, true),
            AccountMeta::new(*vault_ai.key, false),
        ],
        data: data.to_vec(),
    };
    invoke(&ix, &[depositor.clone(), vault_ai.clone(), system_ai.clone()])?;

    {
        let mut d = vault_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_mut::<Vault>(&mut d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        v.total_deposited = v
            .total_deposited
            .checked_add(amount)
            .ok_or_else(|| e(E_MATH_OVERFLOW))?;
    }

    solana_program::msg!(
        "MANDATE_EVENT|kind=deposit|mandate={}|mint={}|amount={}",
        mandate_key,
        as_pubkey(&mint),
        amount
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// execute — the only path by which agent-signed funds leave the vault
// ---------------------------------------------------------------------------

/// accounts:
/// 0 agent_signer (signer, read-only)
/// 1 mandate (read-only)
/// 2 vault (writable)
/// 3 spend tracker (writable)
/// 4 destination (writable)
/// 5 owner (read-only; must be a signer iff amount > approval_threshold)
/// 6 attestation record (read-only)
/// 7 route program (optional; required iff a route is used)
/// 8.. route account metas (optional)
///
/// args: mint[32], amount u64, intent_seq u64, policy_version u64,
///       kind u8, route_id u16, cpi_len u8, cpi_data[cpi_len]
#[allow(unused_assignments)]
pub fn execute(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let agent = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let vault_ai = account(accounts, 2)?;
    let tracker_ai = account(accounts, 3)?;
    let dest = account(accounts, 4)?;
    let owner = account(accounts, 5)?;
    let att_ai = account(accounts, 6)?;

    require_signer(agent)?;
    require_writable(vault_ai)?;
    require_writable(tracker_ai)?;
    require_writable(dest)?;

    let mut r = Reader::new(data);
    let mint = r.key()?;
    let amount = r.u64()?;
    let intent_seq = r.u64()?;
    let policy_version = r.u64()?;
    let kind = r.u8()?;
    let route_id = r.u16()?;
    let cpi_len = r.u8()? as usize;
    if cpi_len > MAX_CPI_DATA {
        return Err(e(E_INVALID_INSTRUCTION));
    }
    let cpi_data = r.fixed(cpi_len)?;
    r.finish()?;

    if amount == 0 || is_zero(&mint) {
        return Err(e(E_INVALID_AMOUNT));
    }
    if kind != KIND_TRANSFER && kind != KIND_REDUCE_ONLY {
        return Err(e(E_INVALID_INSTRUCTION));
    }

    let now = read_clock()?.unix_timestamp;
    let mandate_key = mandate_ai.key.to_bytes();

    // Policy values needed by the tracker phase, copied out so the mandate
    // data borrow is released before the CPI.
    let mut window_cap: u64 = 0;
    let mut cooldown_secs: i64 = 0;
    let mut max_actions_per_hour: u16 = 0;
    let mut hours_start: u8 = 0;
    let mut hours_end: u8 = 0;

    // Route details, likewise copied out.
    let mut route_program: Option<Pubkey> = None;
    let mut route_disc: [u8; 8] = [0u8; 8];
    let mut route_metas_hash: [u8; 32] = [0u8; 32];

    {
        let d = load_mandate_ro(program_id, mandate_ai)?;
        let md = cast_ref::<Mandate>(&d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;

        // 1–3. Agent identity, mandate state (closed/expired/frozen), and the
        // policy version the TEE actually read.
        check_agent_and_state(md, agent, policy_version, kind, now)?;

        // 4. Only the native-SOL vault exists in the lamport path; any other
        //    mint fails closed even if it is present in the policy. SPL mints
        //    use `execute_spl` (tag 24).
        if mint != NATIVE_MINT.to_bytes() {
            return Err(e(E_UNSUPPORTED_MINT));
        }
        // 4–5. Mint must be in the closed set and within the per-tx maximum.
        let lim = check_mint_limit(md, &mint, amount)?;

        // 6. Owner account is part of the execute shape, and every action
        //    above the threshold needs the owner's signature on this exact tx.
        check_owner_approval(md, owner, amount, lim)?;

        // 7. Destination allowlist (closed set, no wildcard).
        if !dest_allowed(&md.policy, dest.key) {
            return Err(e(E_DEST_NOT_ALLOWED));
        }
        if dest.key == vault_ai.key {
            return Err(e(E_DEST_NOT_ALLOWED));
        }

        // 8. Attestation freshness + code-hash pin. This is the on-chain half
        //    of Q14: the pinned compose hash is accepted only from a fresh
        //    record written by the owner-pinned registrar.
        check_attestation(program_id, att_ai, md, &mandate_key, now)?;

        window_cap = lim.window_cap;
        cooldown_secs = md.policy.cooldown_secs as i64;
        max_actions_per_hour = md.policy.max_actions_per_hour;
        hours_start = md.policy.hours_start;
        hours_end = md.policy.hours_end;

        // 9. Route template (owner-approved program + account shape).
        if route_id != NO_ROUTE {
            if accounts.len() < 8 {
                return Err(e(E_INVALID_INSTRUCTION));
            }
            let rt = md
                .policy
                .routes
                .iter()
                .find(|rt| rt.used != 0 && rt.route_id == route_id)
                .ok_or_else(|| e(E_ROUTE_NOT_ALLOWED))?;
            let rule = md
                .policy
                .programs
                .iter()
                .find(|p| p.used != 0 && p.program_id == rt.program_id)
                .ok_or_else(|| e(E_PROGRAM_NOT_ALLOWED))?;
            if rule.max_outflow != 0 && amount > rule.max_outflow {
                return Err(e(E_PER_TX_MAX));
            }
            route_program = Some(as_pubkey(&rt.program_id));
            route_disc = rule.discriminator;
            route_metas_hash = rt.metas_hash;
        } else if accounts.len() != 7 {
            // Deny-by-default: extra accounts without an approved route are
            // never forwarded anywhere.
            return Err(e(E_INVALID_INSTRUCTION));
        }
    }

    // 10. Vault bookkeeping and the rent floor that keeps deposits safe.
    let rent_min = {
        if vault_ai.owner != program_id {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        let d = vault_ai
            .try_borrow_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_ref::<Vault>(&d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        if !key_matches(&v.mandate, mandate_ai.key) {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        if v.mint != mint {
            return Err(e(E_WRONG_MINT));
        }
        v.rent_exempt_min
    };

    // 11. Spend tracker: sequence, cooldown, rate, hours, rolling 24h window.
    let plan = plan_spend(
        program_id,
        tracker_ai,
        mandate_ai.key,
        &mint,
        amount,
        intent_seq,
        now,
        window_cap,
        cooldown_secs,
        max_actions_per_hour,
        hours_start,
        hours_end,
    )?;

    // 12. Move the money. All checks have passed; this is the only outflow.
    move_lamports(vault_ai, dest, amount, rent_min)?;

    // 13. Commit the spend and the sequence atomically with the transfer.
    commit_spend(program_id, tracker_ai, plan, intent_seq, now, amount)?;
    {
        let mut d = vault_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_mut::<Vault>(&mut d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        v.total_spent = v
            .total_spent
            .checked_add(amount)
            .ok_or_else(|| e(E_MATH_OVERFLOW))?;
    }

    // 14. Optional CPI to an owner-approved program with an exact metas shape.
    if let Some(prog) = route_program {
        let cpi_prog_ai = account(accounts, 7)?;
        if *cpi_prog_ai.key != prog || !cpi_prog_ai.executable {
            return Err(e(E_PROGRAM_NOT_ALLOWED));
        }
        let meta_count = accounts.len() - 8;
        if meta_count > MAX_CPI_ACCOUNTS {
            return Err(e(E_CPI_ACCOUNT_INVALID));
        }
        let cpi_accounts = &accounts[8..];
        for ai in cpi_accounts.iter() {
            if ai.key == vault_ai.key || ai.key == mandate_ai.key || ai.key == tracker_ai.key {
                return Err(e(E_VAULT_IN_CPI_FORBIDDEN));
            }
        }
        let mut metas: [AccountMeta; MAX_CPI_ACCOUNTS] = core::array::from_fn(|_| AccountMeta {
            pubkey: Pubkey::default(),
            is_signer: false,
            is_writable: false,
        });
        for (i, ai) in cpi_accounts.iter().enumerate() {
            metas[i] = AccountMeta {
                pubkey: *ai.key,
                is_signer: ai.is_signer,
                is_writable: ai.is_writable,
            };
        }
        let computed = metas_hash(&metas[..meta_count], meta_count)?;
        if computed != route_metas_hash {
            return Err(e(E_METAS_HASH_MISMATCH));
        }
        let mut buf = [0u8; 8 + MAX_CPI_DATA];
        buf[..8].copy_from_slice(&route_disc);
        buf[8..8 + cpi_len].copy_from_slice(cpi_data);
        let ix = Instruction {
            program_id: prog,
            accounts: metas[..meta_count].to_vec(),
            data: buf[..8 + cpi_len].to_vec(),
        };
        let mut infos: [AccountInfo; 1 + MAX_CPI_ACCOUNTS] =
            core::array::from_fn(|_| cpi_prog_ai.clone());
        infos[0] = cpi_prog_ai.clone();
        for (i, ai) in cpi_accounts.iter().enumerate() {
            infos[i + 1] = ai.clone();
        }
        invoke(&ix, &infos[..1 + meta_count])?;
    }

    solana_program::msg!(
        "MANDATE_EVENT|kind=execute|mandate={}|mint={}|amount={}|dest={}|seq={}|kind_code={}|version={}",
        mandate_ai.key,
        as_pubkey(&mint),
        amount,
        dest.key,
        intent_seq,
        kind,
        policy_version
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// withdraw — owner-only, always available (exit guarantee)
// ---------------------------------------------------------------------------

/// accounts: 0 owner (signer), 1 mandate, 2 vault (writable), 3 destination (writable)
pub fn withdraw(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let vault_ai = account(accounts, 2)?;
    let dest = account(accounts, 3)?;

    require_signer(owner)?;
    require_writable(vault_ai)?;
    require_writable(dest)?;

    let mut r = Reader::new(data);
    let amount = r.u64()?;
    r.finish()?;
    if amount == 0 {
        return Err(e(E_INVALID_AMOUNT));
    }

    {
        let d = load_mandate_ro(program_id, mandate_ai)?;
        let md = cast_ref::<Mandate>(&d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
        if !key_matches(&md.owner, owner.key) {
            return Err(e(E_OWNER_MISMATCH));
        }
    }

    let rent_min = {
        if vault_ai.owner != program_id {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        let d = vault_ai
            .try_borrow_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_ref::<Vault>(&d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        if !key_matches(&v.mandate, mandate_ai.key) {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        v.rent_exempt_min
    };

    move_lamports(vault_ai, dest, amount, rent_min)?;

    {
        let mut d = vault_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_mut::<Vault>(&mut d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        v.total_withdrawn = v
            .total_withdrawn
            .checked_add(amount)
            .ok_or_else(|| e(E_MATH_OVERFLOW))?;
    }

    solana_program::msg!(
        "MANDATE_EVENT|kind=withdraw|mandate={}|amount={}|dest={}",
        mandate_ai.key,
        amount,
        dest.key
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// deposit_spl — permissionless funding of a per-mint SPL vault
// ---------------------------------------------------------------------------

/// accounts:
/// 0 depositor (signer, writable; pays the vault/vault-token rent)
/// 1 mandate (read-only)
/// 2 vault (read-only; writable only to mirror `total_deposited`)
/// 3 mint (read-only)
/// 4 depositor token account (writable)
/// 5 vault token account (writable) — `[b"vault-token", mandate, mint]` PDA
/// 6 token program (read-only)
/// 7 associated token program (read-only)
/// 8 system program (read-only)
///
/// args: amount u64 (base units)
///
/// The vault token account is created on first deposit (payer = depositor) and
/// its authority is the `Vault` PDA, which no key controls. `TransferChecked`
/// moves the tokens; the depositor must be the source account's authority or
/// delegate, which the token program enforces with the depositor's signature.
/// The per-mint `Vault` PDA itself is also created here on first deposit.
pub fn deposit_spl(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let depositor = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let vault_ai = account(accounts, 2)?;
    let mint_ai = account(accounts, 3)?;
    let depositor_token = account(accounts, 4)?;
    let vault_token = account(accounts, 5)?;
    let token_program = account(accounts, 6)?;
    let ata_program = account(accounts, 7)?;
    let system_ai = account(accounts, 8)?;

    require_signer(depositor)?;
    require_writable(depositor)?;
    require_writable(depositor_token)?;
    require_writable(vault_token)?;
    if !is_token_program(token_program.key) {
        return Err(e(E_INVALID_INSTRUCTION));
    }
    if *ata_program.key != ASSOCIATED_TOKEN_PROGRAM_ID {
        return Err(e(E_INVALID_INSTRUCTION));
    }
    if *system_ai.key != solana_system_interface::program::id() {
        return Err(e(E_INVALID_INSTRUCTION));
    }

    let mut r = Reader::new(data);
    let amount = r.u64()?;
    r.finish()?;
    if amount == 0 {
        return Err(e(E_INVALID_AMOUNT));
    }

    let mint = mint_ai.key.to_bytes();
    // The native mint has its own lamport vault and its own instructions
    // (`deposit`/`execute`/`withdraw`); never create a second SPL vault for it.
    if mint == NATIVE_MINT.to_bytes() {
        return Err(e(E_UNSUPPORTED_MINT));
    }
    let decimals = read_mint_decimals(mint_ai, token_program.key)?;

    // The per-mint Vault PDA must be the canonical address for this mandate and
    // mint. `initialize` only creates the native-SOL vault, so the first SPL
    // deposit creates this one (payer = depositor, authority = this program).
    let vault_seeds: [&[u8]; 3] = [b"vault", mandate_ai.key.as_ref(), &mint[..]];
    let vault_bump = expect_pda(program_id, &vault_seeds, vault_ai, E_INVALID_PDA)?;
    if vault_ai.data_is_empty() {
        require_writable(vault_ai)?;
        let rent = Rent::get()?;
        let rent_min = rent_minimum(&rent, VAULT_SPACE)?;
        let bump_slice = [vault_bump];
        let seeds: [&[u8]; 4] = [
            b"vault",
            mandate_ai.key.as_ref(),
            &mint[..],
            &bump_slice[..],
        ];
        create_pda(
            program_id,
            depositor,
            vault_ai,
            system_ai,
            VAULT_SPACE,
            rent_min,
            &seeds,
        )?;
        let mut d = vault_ai
            .try_borrow_mut_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        d[..8].copy_from_slice(&ACCOUNT_DISC_VAULT);
        d[8..].fill(0);
        let v = cast_mut::<Vault>(&mut d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        v.mandate = mandate_ai.key.to_bytes();
        v.mint = mint;
        v.rent_exempt_min = rent_min;
        v.bump = vault_bump;
    }

    // The vault must belong to this mandate and mint, and be the canonical PDA.
    {
        if vault_ai.owner != program_id {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        let d = vault_ai
            .try_borrow_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_ref::<Vault>(&d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        if !key_matches(&v.mandate, mandate_ai.key) {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        if v.mint != mint {
            return Err(e(E_WRONG_MINT));
        }
    }

    // The source must be a token account for this mint. Authority is checked by
    // the token program (owner or delegate) against the depositor's signature.
    let (src_mint, _src_owner) = parse_token_account(depositor_token, token_program.key)?;
    if src_mint != mint {
        return Err(e(E_WRONG_MINT));
    }

    // The vault token account is the `[b"vault-token", mandate, mint]` PDA with
    // the vault PDA as authority. On first deposit it does not exist yet: create
    // it (owned by the token program, rent paid by the depositor) and initialise
    // it with the vault PDA as owner.
    let (expected_vault_token, vt_bump) = vault_token_address(program_id, mandate_ai.key, &mint);
    if *vault_token.key != expected_vault_token {
        return Err(e(E_INVALID_PDA));
    }
    if vault_token.data_is_empty() {
        require_writable(vault_token)?;
        let rent = Rent::get()?;
        let rent_min = rent_minimum(&rent, TOKEN_ACCOUNT_MIN_LEN)?;
        let vt_bump_slice = [vt_bump];
        let seeds: [&[u8]; 4] = [
            b"vault-token",
            mandate_ai.key.as_ref(),
            &mint[..],
            &vt_bump_slice[..],
        ];
        create_pda_owned(
            depositor,
            vault_token,
            system_ai,
            TOKEN_ACCOUNT_MIN_LEN,
            rent_min,
            token_program.key,
            &seeds,
        )?;
        let ix = initialize_account3_ix(
            token_program.key,
            vault_token.key,
            mint_ai.key,
            vault_ai.key,
        );
        invoke(&ix, &[vault_token.clone(), mint_ai.clone()])?;
    }
    let (vt_mint, vt_owner) = parse_token_account(vault_token, token_program.key)?;
    if vt_mint != mint {
        return Err(e(E_WRONG_MINT));
    }
    // A vault token account that is not controlled by the vault PDA is not a
    // vault: refuse to fund it.
    if vt_owner != vault_ai.key.to_bytes() {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }

    let ix = transfer_checked_ix(
        token_program.key,
        depositor_token.key,
        mint_ai.key,
        vault_token.key,
        depositor.key,
        amount,
        decimals,
    );
    invoke(
        &ix,
        &[
            depositor_token.clone(),
            mint_ai.clone(),
            vault_token.clone(),
            depositor.clone(),
        ],
    )?;

    mirror_vault_total(
        vault_ai,
        program_id,
        mandate_ai.key,
        &mint,
        VAULT_TOTAL_DEPOSITED,
        amount,
    )?;

    solana_program::msg!(
        "MANDATE_EVENT|kind=deposit_spl|mandate={}|mint={}|amount={}",
        mandate_ai.key,
        mint_ai.key,
        amount
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// execute_spl — agent spend from an SPL vault, under the same policy
// ---------------------------------------------------------------------------

/// accounts:
/// 0 agent_signer (signer, read-only)
/// 1 mandate (read-only)
/// 2 vault (read-only; writable only to mirror `total_spent`)
/// 3 spend tracker (writable)
/// 4 destination wallet (read-only; must own the destination token account)
/// 5 owner (read-only; signer iff amount > approval_threshold)
/// 6 attestation record (read-only)
/// 7 vault token account (writable)
/// 8 destination token account (writable)
/// 9 mint (read-only)
/// 10 token program (read-only)
///
/// args: amount u64, intent_seq u64, policy_version u64, kind u8
///
/// The policy path is the native `execute` path: same checks, same order, same
/// tracker. The destination allowlist is evaluated on the *owner* of the
/// destination token account, and the declared destination wallet must be that
/// owner. The transfer is `TransferChecked` signed by the Vault PDA.
pub fn execute_spl(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let agent = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let vault_ai = account(accounts, 2)?;
    let tracker_ai = account(accounts, 3)?;
    let dest_wallet = account(accounts, 4)?;
    let owner = account(accounts, 5)?;
    let att_ai = account(accounts, 6)?;
    let vault_token = account(accounts, 7)?;
    let dest_token = account(accounts, 8)?;
    let mint_ai = account(accounts, 9)?;
    let token_program = account(accounts, 10)?;

    require_signer(agent)?;
    require_writable(tracker_ai)?;
    require_writable(vault_token)?;
    require_writable(dest_token)?;
    if !is_token_program(token_program.key) {
        return Err(e(E_INVALID_INSTRUCTION));
    }

    let mut r = Reader::new(data);
    let amount = r.u64()?;
    let intent_seq = r.u64()?;
    let policy_version = r.u64()?;
    let kind = r.u8()?;
    r.finish()?;
    if amount == 0 {
        return Err(e(E_INVALID_AMOUNT));
    }
    if kind != KIND_TRANSFER && kind != KIND_REDUCE_ONLY {
        return Err(e(E_INVALID_INSTRUCTION));
    }

    let now = read_clock()?.unix_timestamp;
    let mandate_key = mandate_ai.key.to_bytes();
    let mint = mint_ai.key.to_bytes();
    if mint == NATIVE_MINT.to_bytes() {
        return Err(e(E_UNSUPPORTED_MINT));
    }
    let decimals = read_mint_decimals(mint_ai, token_program.key)?;

    // Policy values needed after the mandate borrow is released.
    let (window_cap, cooldown_secs, max_actions_per_hour, hours_start, hours_end) = {
        let d = load_mandate_ro(program_id, mandate_ai)?;
        let md = cast_ref::<Mandate>(&d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;

        // 1–3. Agent identity, mandate state, policy version.
        check_agent_and_state(md, agent, policy_version, kind, now)?;

        // 4–5. Mint in the closed set, within the per-tx maximum.
        let lim = check_mint_limit(md, &mint, amount)?;

        // 6. Owner account and the co-signature above the approval threshold.
        check_owner_approval(md, owner, amount, lim)?;

        // 7. Destination: a token account for this mint owned by the declared
        // destination wallet, whose wallet key is in the closed allowlist.
        let (dt_mint, dt_owner) = parse_token_account(dest_token, token_program.key)?;
        if dt_mint != mint {
            return Err(e(E_WRONG_MINT));
        }
        if dt_owner != dest_wallet.key.to_bytes() {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        if dest_wallet.key == vault_ai.key {
            return Err(e(E_DEST_NOT_ALLOWED));
        }
        if !dest_allowed(&md.policy, dest_wallet.key) {
            return Err(e(E_DEST_NOT_ALLOWED));
        }

        // 8. Attestation freshness + code-hash pin (same gate as native).
        check_attestation(program_id, att_ai, md, &mandate_key, now)?;

        (
            lim.window_cap,
            md.policy.cooldown_secs as i64,
            md.policy.max_actions_per_hour,
            md.policy.hours_start,
            md.policy.hours_end,
        )
    };

    // 10. Vault bookkeeping: the account belongs to this mandate and mint.
    {
        if vault_ai.owner != program_id {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        let d = vault_ai
            .try_borrow_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_ref::<Vault>(&d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        if !key_matches(&v.mandate, mandate_ai.key) {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        if v.mint != mint {
            return Err(e(E_WRONG_MINT));
        }
    }
    let vault_seeds: [&[u8]; 3] = [b"vault", mandate_ai.key.as_ref(), &mint[..]];
    let vault_bump = expect_pda(program_id, &vault_seeds, vault_ai, E_INVALID_PDA)?;

    // The source must be the vault token PDA, with the vault PDA as authority.
    let (expected_vault_token, _vt_bump) = vault_token_address(program_id, mandate_ai.key, &mint);
    if *vault_token.key != expected_vault_token {
        return Err(e(E_INVALID_PDA));
    }
    let (vt_mint, vt_owner) = parse_token_account(vault_token, token_program.key)?;
    if vt_mint != mint {
        return Err(e(E_WRONG_MINT));
    }
    if vt_owner != vault_ai.key.to_bytes() {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    if dest_token.key == vault_token.key {
        return Err(e(E_DEST_NOT_ALLOWED));
    }

    // 11. Spend tracker: sequence, cooldown, rate, hours, rolling 24h window.
    let plan = plan_spend(
        program_id,
        tracker_ai,
        mandate_ai.key,
        &mint,
        amount,
        intent_seq,
        now,
        window_cap,
        cooldown_secs,
        max_actions_per_hour,
        hours_start,
        hours_end,
    )?;

    // 12/13. Move the tokens and commit the spend in one instruction. The
    // vault PDA signs; no key holds it.
    let bump_slice = [vault_bump];
    let signer_seeds: [&[u8]; 4] = [
        b"vault",
        mandate_ai.key.as_ref(),
        &mint[..],
        &bump_slice[..],
    ];
    let ix = transfer_checked_ix(
        token_program.key,
        vault_token.key,
        mint_ai.key,
        dest_token.key,
        vault_ai.key,
        amount,
        decimals,
    );
    invoke_signed(
        &ix,
        &[
            vault_token.clone(),
            mint_ai.clone(),
            dest_token.clone(),
            vault_ai.clone(),
        ],
        &[&signer_seeds[..]],
    )?;

    commit_spend(program_id, tracker_ai, plan, intent_seq, now, amount)?;
    mirror_vault_total(
        vault_ai,
        program_id,
        mandate_ai.key,
        &mint,
        VAULT_TOTAL_SPENT,
        amount,
    )?;

    solana_program::msg!(
        "MANDATE_EVENT|kind=execute_spl|mandate={}|mint={}|amount={}|dest={}|seq={}|kind_code={}|version={}",
        mandate_ai.key,
        mint_ai.key,
        amount,
        dest_wallet.key,
        intent_seq,
        kind,
        policy_version
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// withdraw_spl — owner-only exit from an SPL vault (always available)
// ---------------------------------------------------------------------------

/// accounts:
/// 0 owner (signer, read-only)
/// 1 mandate (read-only)
/// 2 vault (read-only; writable only to mirror `total_withdrawn`)
/// 3 vault token account (writable)
/// 4 owner token account (writable)
/// 5 mint (read-only)
/// 6 token program (read-only)
///
/// args: amount u64
///
/// Deliberately not subject to the agent policy: no per-tx max, no allowlist,
/// no freeze/expiry/attestation check, no tracker mutation. It is the owner's
/// own money (exit guarantee, decision #23(d)).
pub fn withdraw_spl(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let vault_ai = account(accounts, 2)?;
    let vault_token = account(accounts, 3)?;
    let owner_token = account(accounts, 4)?;
    let mint_ai = account(accounts, 5)?;
    let token_program = account(accounts, 6)?;

    require_signer(owner)?;
    require_writable(vault_token)?;
    require_writable(owner_token)?;
    if !is_token_program(token_program.key) {
        return Err(e(E_INVALID_INSTRUCTION));
    }

    let mut r = Reader::new(data);
    let amount = r.u64()?;
    r.finish()?;
    if amount == 0 {
        return Err(e(E_INVALID_AMOUNT));
    }

    let mint = mint_ai.key.to_bytes();
    if mint == NATIVE_MINT.to_bytes() {
        return Err(e(E_UNSUPPORTED_MINT));
    }
    let decimals = read_mint_decimals(mint_ai, token_program.key)?;

    {
        let d = load_mandate_ro(program_id, mandate_ai)?;
        let md = cast_ref::<Mandate>(&d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
        if !key_matches(&md.owner, owner.key) {
            return Err(e(E_OWNER_MISMATCH));
        }
    }
    {
        if vault_ai.owner != program_id {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        let d = vault_ai
            .try_borrow_data()
            .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
        let v = cast_ref::<Vault>(&d[..], ACCOUNT_DISC_VAULT, VAULT_SPACE)?;
        if !key_matches(&v.mandate, mandate_ai.key) {
            return Err(e(E_INVALID_ACCOUNT_DATA));
        }
        if v.mint != mint {
            return Err(e(E_WRONG_MINT));
        }
    }
    let vault_seeds: [&[u8]; 3] = [b"vault", mandate_ai.key.as_ref(), &mint[..]];
    let vault_bump = expect_pda(program_id, &vault_seeds, vault_ai, E_INVALID_PDA)?;

    let (expected_vault_token, _vt_bump) = vault_token_address(program_id, mandate_ai.key, &mint);
    if *vault_token.key != expected_vault_token {
        return Err(e(E_INVALID_PDA));
    }
    let (vt_mint, vt_owner) = parse_token_account(vault_token, token_program.key)?;
    if vt_mint != mint {
        return Err(e(E_WRONG_MINT));
    }
    if vt_owner != vault_ai.key.to_bytes() {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let (ot_mint, _ot_owner) = parse_token_account(owner_token, token_program.key)?;
    if ot_mint != mint {
        return Err(e(E_WRONG_MINT));
    }
    if owner_token.key == vault_token.key {
        return Err(e(E_INVALID_AMOUNT));
    }

    let bump_slice = [vault_bump];
    let signer_seeds: [&[u8]; 4] = [
        b"vault",
        mandate_ai.key.as_ref(),
        &mint[..],
        &bump_slice[..],
    ];
    let ix = transfer_checked_ix(
        token_program.key,
        vault_token.key,
        mint_ai.key,
        owner_token.key,
        vault_ai.key,
        amount,
        decimals,
    );
    invoke_signed(
        &ix,
        &[
            vault_token.clone(),
            mint_ai.clone(),
            owner_token.clone(),
            vault_ai.clone(),
        ],
        &[&signer_seeds[..]],
    )?;

    mirror_vault_total(
        vault_ai,
        program_id,
        mandate_ai.key,
        &mint,
        VAULT_TOTAL_WITHDRAWN,
        amount,
    )?;

    solana_program::msg!(
        "MANDATE_EVENT|kind=withdraw_spl|mandate={}|mint={}|amount={}|dest={}",
        mandate_ai.key,
        mint_ai.key,
        amount,
        owner_token.key
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// freeze / unfreeze
// ---------------------------------------------------------------------------

/// accounts: 0 signer (owner or any guardian), 1 mandate
/// args: frozen u8. One guardian may freeze; only the owner may unfreeze.
pub fn freeze(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let signer = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    require_signer(signer)?;
    if mandate_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }

    let mut r = Reader::new(data);
    let frozen = r.u8()?;
    r.finish()?;
    if frozen > 1 {
        return Err(e(E_INVALID_CONFIG));
    }

    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    if md.status == STATUS_CLOSED {
        return Err(e(E_MANDATE_CLOSED));
    }
    let is_owner = key_matches(&md.owner, signer.key);
    if frozen == 1 {
        let is_guardian = md
            .guardians
            .iter()
            .any(|g| !is_zero(g) && key_matches(g, signer.key));
        if !is_owner && !is_guardian {
            return Err(e(E_GUARDIAN_NOT_AUTHORIZED));
        }
    } else if !is_owner {
        return Err(e(E_OWNER_MISMATCH));
    }
    md.status = if frozen == 1 { STATUS_FROZEN } else { STATUS_ACTIVE };
    bump_version(md)?;

    solana_program::msg!(
        "MANDATE_EVENT|kind=freeze|mandate={}|frozen={}|by={}",
        mandate_ai.key,
        frozen,
        signer.key
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// update_policy — owner-only scalar changes (code pin, expiry, doc hash)
// ---------------------------------------------------------------------------

/// accounts: 0 owner (signer), 1 mandate
/// args: expected_version u64, code_hash[32], policy_hash[32], expires_at i64,
///       reduce_only_on_freeze u8
pub fn update_policy(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;

    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let code_hash = r.key()?;
    let policy_hash = r.key()?;
    let expires_at = r.i64()?;
    let reduce_only_on_freeze = r.u8()?;
    r.finish()?;

    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    let now = read_clock()?.unix_timestamp;
    if is_zero(&code_hash) || is_zero(&policy_hash) {
        return Err(e(E_INVALID_CONFIG));
    }
    if expires_at <= now || expires_at > now.saturating_add(MAX_EXPIRY_SECS) {
        return Err(e(E_INVALID_CONFIG));
    }
    if reduce_only_on_freeze > 1 {
        return Err(e(E_INVALID_CONFIG));
    }

    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    let old_code = md.code_hash;
    md.code_hash = code_hash;
    md.policy_hash = policy_hash;
    md.expires_at = expires_at;
    md.policy.reduce_only_on_freeze = reduce_only_on_freeze;
    bump_version(md)?;

    solana_program::msg!(
        "MANDATE_EVENT|kind=update_policy|mandate={}|old_code={}|new_code={}|expires_at={}|version={}",
        mandate_ai.key,
        as_pubkey(&old_code),
        as_pubkey(&code_hash),
        expires_at,
        md.version
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// set_guardians
// ---------------------------------------------------------------------------

pub fn set_guardians(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;

    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let mut guardians = [[0u8; 32]; MAX_GUARDIANS];
    for g in guardians.iter_mut() {
        *g = r.key()?;
    }
    let threshold = r.u8()?;
    r.finish()?;

    require_owner_version(program_id, owner, mandate_ai, expected_version)?;

    let mut count = 0usize;
    for i in 0..MAX_GUARDIANS {
        if !is_zero(&guardians[i]) {
            count += 1;
            for j in 0..i {
                if guardians[i] == guardians[j] {
                    return Err(e(E_DUPLICATE_ENTRY));
                }
            }
        }
    }
    if threshold as usize > count || (count > 0 && threshold == 0) {
        return Err(e(E_INVALID_CONFIG));
    }

    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    md.guardians = guardians;
    md.guardian_threshold = threshold;
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=set_guardians|mandate={}|count={}|threshold={}|version={}",
        mandate_ai.key,
        count,
        threshold,
        md.version
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// log_anchor
// ---------------------------------------------------------------------------

/// accounts: 0 signer (agent or owner), 1 mandate, 2 log anchor (writable)
/// args: root[32], event_count u64, first_seq u64, last_seq u64
pub fn log_anchor(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let signer = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let log_ai = account(accounts, 2)?;
    require_signer(signer)?;
    require_writable(log_ai)?;
    if log_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }

    let mut r = Reader::new(data);
    let root = r.key()?;
    let event_count = r.u64()?;
    let first_seq = r.u64()?;
    let last_seq = r.u64()?;
    r.finish()?;

    if is_zero(&root) || event_count == 0 || first_seq > last_seq {
        return Err(e(E_INVALID_CONFIG));
    }

    let clock = read_clock()?;
    {
        let d = load_mandate_ro(program_id, mandate_ai)?;
        let md = cast_ref::<Mandate>(&d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
        if md.status == STATUS_CLOSED {
            return Err(e(E_MANDATE_CLOSED));
        }
        let allowed =
            key_matches(&md.agent_signer, signer.key) || key_matches(&md.owner, signer.key);
        if !allowed {
            return Err(e(E_UNAUTHORIZED));
        }
    }

    let mut d = log_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let log = cast_mut::<LogAnchor>(&mut d[..], ACCOUNT_DISC_LOG, LOG_SPACE)?;
    if !key_matches(&log.mandate, mandate_ai.key) {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    // Append-only: a lower or equal count is a rewind, not an anchor.
    if event_count <= log.total {
        return Err(e(E_LOG_NOT_MONOTONIC));
    }
    let idx = log.next_index as usize;
    if idx >= LOG_RING {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    log.entries[idx] = LogEntry {
        root,
        event_count,
        first_seq,
        last_seq,
    };
    log.total = event_count;
    log.next_index = ((idx + 1) % LOG_RING) as u16;

    solana_program::msg!(
        "MANDATE_EVENT|kind=log_anchor|mandate={}|index={}|total={}|root={}|slot={}",
        mandate_ai.key,
        idx,
        event_count,
        as_pubkey(&root),
        clock.slot
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// Policy setters (owner-only, version-checked)
// ---------------------------------------------------------------------------

/// args: expected_version, mint[32], per_tx_max, window_cap, approval_threshold
pub fn set_limits(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let mint = r.key()?;
    let per_tx_max = r.u64()?;
    let window_cap = r.u64()?;
    let approval_threshold = r.u64()?;
    r.finish()?;

    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    if is_zero(&mint) {
        return Err(e(E_INVALID_CONFIG));
    }
    if window_cap != 0 && per_tx_max > window_cap {
        return Err(e(E_INVALID_CONFIG));
    }
    if per_tx_max != 0 && window_cap == 0 {
        return Err(e(E_INVALID_CONFIG));
    }
    if approval_threshold > window_cap {
        return Err(e(E_INVALID_CONFIG));
    }

    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    let slot = match find_mint_slot(&md.policy, &mint) {
        Some(i) => i,
        None => {
            let free = first_free_mint(&md.policy).ok_or_else(|| e(E_SLOT_CAPACITY))?;
            md.policy.mints[free] = MintLimit {
                mint,
                per_tx_max: 0,
                window_cap: 0,
                approval_threshold: 0,
                used: 1,
                _pad: [0u8; 7],
            };
            free
        }
    };
    md.policy.mints[slot].per_tx_max = per_tx_max;
    md.policy.mints[slot].window_cap = window_cap;
    md.policy.mints[slot].approval_threshold = approval_threshold;
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=set_limits|mandate={}|mint={}|per_tx={}|window={}|approval={}|version={}",
        mandate_ai.key,
        as_pubkey(&mint),
        per_tx_max,
        window_cap,
        approval_threshold,
        md.version
    );
    Ok(())
}

/// args: expected_version, destination[32]
pub fn add_destination(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let dest = r.key()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    if is_zero(&dest) {
        return Err(e(E_INVALID_CONFIG));
    }
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    if md
        .policy
        .destinations
        .iter()
        .any(|x| x.used != 0 && x.key == dest)
    {
        return Err(e(E_DUPLICATE_ENTRY));
    }
    let free = first_free_dest(&md.policy).ok_or_else(|| e(E_SLOT_CAPACITY))?;
    md.policy.destinations[free] = Destination {
        key: dest,
        used: 1,
        _pad: [0u8; 7],
    };
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=add_destination|mandate={}|dest={}|version={}",
        mandate_ai.key,
        as_pubkey(&dest),
        md.version
    );
    Ok(())
}

/// args: expected_version, destination[32]
pub fn remove_destination(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let dest = r.key()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    let pos = md
        .policy
        .destinations
        .iter()
        .position(|x| x.used != 0 && x.key == dest)
        .ok_or_else(|| e(E_NOT_FOUND))?;
    md.policy.destinations[pos] = Destination::zeroed();
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=remove_destination|mandate={}|dest={}|version={}",
        mandate_ai.key,
        as_pubkey(&dest),
        md.version
    );
    Ok(())
}

/// args: expected_version, program_id[32], discriminator[8], max_outflow u64
pub fn add_program(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let prog = r.key()?;
    let disc = r.bytes8()?;
    let max_outflow = r.u64()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    if is_zero(&prog) {
        return Err(e(E_INVALID_CONFIG));
    }
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    if md
        .policy
        .programs
        .iter()
        .any(|x| x.used != 0 && x.program_id == prog)
    {
        return Err(e(E_DUPLICATE_ENTRY));
    }
    let free = first_free_program(&md.policy).ok_or_else(|| e(E_SLOT_CAPACITY))?;
    md.policy.programs[free] = ProgramRule {
        program_id: prog,
        discriminator: disc,
        max_outflow,
        used: 1,
        _pad: [0u8; 7],
    };
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=add_program|mandate={}|program={}|version={}",
        mandate_ai.key,
        as_pubkey(&prog),
        md.version
    );
    Ok(())
}

/// args: expected_version, program_id[32]
pub fn remove_program(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let prog = r.key()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    let pos = md
        .policy
        .programs
        .iter()
        .position(|x| x.used != 0 && x.program_id == prog)
        .ok_or_else(|| e(E_NOT_FOUND))?;
    md.policy.programs[pos] = ProgramRule::zeroed();
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=remove_program|mandate={}|program={}|version={}",
        mandate_ai.key,
        as_pubkey(&prog),
        md.version
    );
    Ok(())
}

/// args: expected_version, route_id u16, program_id[32], metas_hash[32],
///       max_slippage_bps u16
pub fn set_route(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let route_id = r.u16()?;
    let prog = r.key()?;
    let mhash = r.key()?;
    let slippage = r.u16()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    if route_id == NO_ROUTE || is_zero(&prog) || is_zero(&mhash) || slippage > 10_000 {
        return Err(e(E_INVALID_CONFIG));
    }
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    // A route may only name a program the owner has already allowlisted.
    if !md
        .policy
        .programs
        .iter()
        .any(|p| p.used != 0 && p.program_id == prog)
    {
        return Err(e(E_PROGRAM_NOT_ALLOWED));
    }
    let slot = match md
        .policy
        .routes
        .iter()
        .position(|rt| rt.used != 0 && rt.route_id == route_id)
    {
        Some(i) => i,
        None => first_free_route(&md.policy).ok_or_else(|| e(E_SLOT_CAPACITY))?,
    };
    md.policy.routes[slot] = RouteTemplate {
        metas_hash: mhash,
        program_id: prog,
        route_id,
        max_slippage_bps: slippage,
        used: 1,
        _pad: [0u8; 3],
    };
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=set_route|mandate={}|route_id={}|program={}|version={}",
        mandate_ai.key,
        route_id,
        as_pubkey(&prog),
        md.version
    );
    Ok(())
}

/// args: expected_version, route_id u16
pub fn remove_route(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let route_id = r.u16()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    let pos = md
        .policy
        .routes
        .iter()
        .position(|x| x.used != 0 && x.route_id == route_id)
        .ok_or_else(|| e(E_NOT_FOUND))?;
    md.policy.routes[pos] = RouteTemplate::zeroed();
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=remove_route|mandate={}|route_id={}|version={}",
        mandate_ai.key,
        route_id,
        md.version
    );
    Ok(())
}

/// args: expected_version, cooldown_secs u32, max_actions_per_hour u16,
///       hours_start u8, hours_end u8
pub fn set_window(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let cooldown = r.u32()?;
    let max_actions = r.u16()?;
    let hs = r.u8()?;
    let he = r.u8()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    let no_window = hs == 0 && he == 0;
    if !no_window && (hs >= 24 || he >= 24 || hs == he) {
        return Err(e(E_INVALID_CONFIG));
    }
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    md.policy.cooldown_secs = cooldown;
    md.policy.max_actions_per_hour = max_actions;
    md.policy.hours_start = hs;
    md.policy.hours_end = he;
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=set_window|mandate={}|cooldown={}|max_actions_hour={}|hours={}-{}|version={}",
        mandate_ai.key,
        cooldown,
        max_actions,
        hs,
        he,
        md.version
    );
    Ok(())
}

/// args: expected_version, mode u8, registrar[32], max_age_secs i64
pub fn set_attestation(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let mode = r.u8()?;
    let registrar = r.key()?;
    let max_age = r.i64()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    if mode != ATTEST_MODE_REGISTRAR && mode != ATTEST_MODE_SAS_RESERVED {
        return Err(e(E_INVALID_CONFIG));
    }
    if mode == ATTEST_MODE_REGISTRAR && is_zero(&registrar) {
        return Err(e(E_INVALID_CONFIG));
    }
    if !(MIN_ATTEST_MAX_AGE..=MAX_ATTEST_MAX_AGE).contains(&max_age) {
        return Err(e(E_INVALID_CONFIG));
    }
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    md.attestation.mode = mode;
    md.attestation.registrar = registrar;
    md.attestation.max_age_secs = max_age;
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=set_attestation|mandate={}|mode={}|registrar={}|max_age={}|version={}",
        mandate_ai.key,
        mode,
        as_pubkey(&registrar),
        max_age,
        md.version
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// Owner rotation (lost key / guardians)
// ---------------------------------------------------------------------------

/// args: expected_version, new_owner[32], execute_after i64
pub fn propose_owner(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let mut r = Reader::new(data);
    let expected_version = r.u64()?;
    let new_owner = r.key()?;
    let execute_after = r.i64()?;
    r.finish()?;
    require_owner_version(program_id, owner, mandate_ai, expected_version)?;
    let now = read_clock()?.unix_timestamp;

    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;

    if is_zero(&new_owner) {
        // Cancel.
        md.pending_owner = [0u8; 32];
        md.owner_rotate_after = 0;
    } else {
        if new_owner == md.owner || execute_after < now {
            return Err(e(E_INVALID_CONFIG));
        }
        if execute_after > now.saturating_add(30 * DAY) {
            return Err(e(E_INVALID_CONFIG));
        }
        md.pending_owner = new_owner;
        md.owner_rotate_after = execute_after;
    }
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=propose_owner|mandate={}|pending={}|execute_after={}|version={}",
        mandate_ai.key,
        as_pubkey(&new_owner),
        execute_after,
        md.version
    );
    Ok(())
}

/// accounts: 0 new owner (signer), 1 mandate
pub fn accept_owner(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let new_owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    require_signer(new_owner)?;
    Reader::new(data).finish()?;
    if mandate_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let now = read_clock()?.unix_timestamp;
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    if md.status == STATUS_CLOSED {
        return Err(e(E_MANDATE_CLOSED));
    }
    if is_zero(&md.pending_owner) || !key_matches(&md.pending_owner, new_owner.key) {
        return Err(e(E_OWNER_MISMATCH));
    }
    if now < md.owner_rotate_after {
        return Err(e(E_TIMELOCK_NOT_ELAPSED));
    }
    let old = md.owner;
    md.owner = md.pending_owner;
    md.pending_owner = [0u8; 32];
    md.owner_rotate_after = 0;
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=accept_owner|mandate={}|old={}|new={}|version={}",
        mandate_ai.key,
        as_pubkey(&old),
        new_owner.key,
        md.version
    );
    Ok(())
}

/// accounts: 0 mandate, 1.. guardian signers
/// args: new_owner[32], execute_after i64
pub fn guardian_rotate_owner(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let mandate_ai = account(accounts, 0)?;
    if mandate_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    let mut r = Reader::new(data);
    let new_owner = r.key()?;
    let execute_after = r.i64()?;
    r.finish()?;
    if is_zero(&new_owner) {
        return Err(e(E_INVALID_CONFIG));
    }
    let now = read_clock()?.unix_timestamp;
    if execute_after < now.saturating_add(GUARDIAN_TIMELOCK_SECS) {
        return Err(e(E_TIMELOCK_NOT_ELAPSED));
    }

    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    if md.status == STATUS_CLOSED {
        return Err(e(E_MANDATE_CLOSED));
    }
    if md.guardian_threshold == 0 {
        return Err(e(E_GUARDIAN_NOT_AUTHORIZED));
    }

    let mut approvals = 0u8;
    for ai in accounts.iter().skip(1) {
        if !ai.is_signer {
            continue;
        }
        if md
            .guardians
            .iter()
            .any(|g| !is_zero(g) && key_matches(g, ai.key))
        {
            approvals = approvals.saturating_add(1);
        }
    }
    if approvals < md.guardian_threshold {
        return Err(e(E_GUARDIAN_NOT_AUTHORIZED));
    }
    md.pending_owner = new_owner;
    md.owner_rotate_after = execute_after;
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=guardian_rotate_owner|mandate={}|pending={}|execute_after={}|approvals={}|version={}",
        mandate_ai.key,
        as_pubkey(&new_owner),
        execute_after,
        approvals,
        md.version
    );
    Ok(())
}

/// accounts: 0 owner (signer), 1 mandate
pub fn cancel_owner_proposal(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    Reader::new(data).finish()?;
    require_owner(program_id, owner, mandate_ai)?;
    let mut d = mandate_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let md = cast_mut::<Mandate>(&mut d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
    md.pending_owner = [0u8; 32];
    md.owner_rotate_after = 0;
    bump_version(md)?;
    solana_program::msg!(
        "MANDATE_EVENT|kind=cancel_owner_proposal|mandate={}|version={}",
        mandate_ai.key,
        md.version
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// attest — registrar-signed freshness record (P2 gate; SAS swap is P4)
// ---------------------------------------------------------------------------

/// accounts: 0 registrar (signer), 1 mandate, 2 attestation record (writable)
/// args: code_hash[32], quote_sha256[32], issued_at i64, expires_at i64, seq u64
pub fn attest(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let registrar = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    let att_ai = account(accounts, 2)?;
    require_signer(registrar)?;
    require_writable(att_ai)?;
    if att_ai.owner != program_id {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }

    let mut r = Reader::new(data);
    let code_hash = r.key()?;
    let quote_sha256 = r.key()?;
    let issued_at = r.i64()?;
    let expires_at = r.i64()?;
    let seq = r.u64()?;
    r.finish()?;

    let now = read_clock()?.unix_timestamp;
    let max_age;
    {
        let d = load_mandate_ro(program_id, mandate_ai)?;
        let md = cast_ref::<Mandate>(&d[..], ACCOUNT_DISC_MANDATE, MANDATE_SPACE)?;
        if md.status == STATUS_CLOSED {
            return Err(e(E_MANDATE_CLOSED));
        }
        if md.attestation.mode != ATTEST_MODE_REGISTRAR {
            return Err(e(E_ATTESTATION_MODE_UNSUPPORTED));
        }
        if !key_matches(&md.attestation.registrar, registrar.key) {
            return Err(e(E_ATTESTATION_SELF));
        }
        max_age = md.attestation.max_age_secs;
    }
    if is_zero(&code_hash) || is_zero(&quote_sha256) {
        return Err(e(E_INVALID_CONFIG));
    }
    if issued_at > now.saturating_add(ATTEST_FUTURE_SKEW_SECS) {
        return Err(e(E_INVALID_CONFIG));
    }
    if now.saturating_sub(issued_at) > max_age {
        return Err(e(E_ATTESTATION_EXPIRED));
    }
    if expires_at <= issued_at || expires_at <= now {
        return Err(e(E_ATTESTATION_EXPIRED));
    }
    if expires_at.saturating_sub(issued_at) > max_age {
        return Err(e(E_INVALID_CONFIG));
    }

    let mut d = att_ai
        .try_borrow_mut_data()
        .map_err(|_| e(E_INVALID_ACCOUNT_DATA))?;
    let rec = cast_mut::<AttestationRecord>(&mut d[..], ACCOUNT_DISC_ATTEST, ATTEST_SPACE)?;
    if !key_matches(&rec.mandate, mandate_ai.key) {
        return Err(e(E_INVALID_ACCOUNT_DATA));
    }
    if seq <= rec.seq {
        return Err(e(E_LOG_NOT_MONOTONIC));
    }
    rec.registrar = registrar.key.to_bytes();
    rec.code_hash = code_hash;
    rec.quote_sha256 = quote_sha256;
    rec.issued_at = issued_at;
    rec.expires_at = expires_at;
    rec.seq = seq;

    solana_program::msg!(
        "MANDATE_EVENT|kind=attest|mandate={}|registrar={}|code_hash={}|expires_at={}|seq={}",
        mandate_ai.key,
        registrar.key,
        as_pubkey(&code_hash),
        expires_at,
        seq
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// migrate — reserved hook
// ---------------------------------------------------------------------------

/// Reserved for the owner-signed migration path (design §16.3). It exists so
/// the ABI and the account layout are stable, and fails closed until a reviewed
/// migration implementation replaces it. Do not enable by weakening this.
pub fn migrate(program_id: &Pubkey, accounts: &[AccountInfo], data: &[u8]) -> ProgramResult {
    let owner = account(accounts, 0)?;
    let mandate_ai = account(accounts, 1)?;
    require_owner(program_id, owner, mandate_ai)?;
    Reader::new(data).finish()?;
    Err(e(E_MIGRATION_NOT_ENABLED))
}

// ---------------------------------------------------------------------------
// Attestation gate
// ---------------------------------------------------------------------------

fn check_attestation(
    program_id: &Pubkey,
    att_ai: &AccountInfo,
    md: &Mandate,
    mandate_key: &Key,
    now: i64,
) -> ProgramResult {
    match md.attestation.mode {
        ATTEST_MODE_REGISTRAR => {
            if att_ai.owner != program_id {
                return Err(e(E_ATTESTATION_MISSING));
            }
            let d = att_ai
                .try_borrow_data()
                .map_err(|_| e(E_ATTESTATION_MISSING))?;
            let rec = cast_ref::<AttestationRecord>(&d[..], ACCOUNT_DISC_ATTEST, ATTEST_SPACE)?;
            if rec.mandate != *mandate_key {
                return Err(e(E_ATTESTATION_MISSING));
            }
            if rec.code_hash != md.code_hash {
                return Err(e(E_ATTESTATION_CODE_MISMATCH));
            }
            if rec.expires_at <= now {
                return Err(e(E_ATTESTATION_EXPIRED));
            }
            if now.saturating_sub(rec.issued_at) > md.attestation.max_age_secs {
                return Err(e(E_ATTESTATION_EXPIRED));
            }
            Ok(())
        }
        // Fail closed until the SAS adapter is built and verified in P4.
        ATTEST_MODE_SAS_RESERVED => Err(e(E_ATTESTATION_MODE_UNSUPPORTED)),
        _ => Err(e(E_ATTESTATION_MODE_UNSUPPORTED)),
    }
}
