//! On-chain account layouts for the Sealed Mandate program.
//!
//! Every account is a fixed-size `#[repr(C)]` zero-copy struct. There are no
//! `Vec`s, no `String`s, no `Option`s and no variable-length data: the byte
//! layout is the interface (see `INTERFACE.md`). All fields are little-endian
//! through `bytemuck`, and each account is prefixed with an 8-byte
//! discriminator derived as `sha256("account:<Name>")[..8]` (Anchor-style) so
//! that a wrong account type can never be reinterpreted as another.
//!
//! Audit notes:
//! * `Pubkey` is stored as `[u8; 32]` (not `Pubkey`) so the layouts are
//!   provably `Pod` without depending on a `bytemuck` impl inside the SDK.
//! * No struct may contain `u64` after a `u8` without explicit padding; the
//!   current layouts are exactly sized and a unit test asserts
//!   `size_of::<T>() % 8 == 0` for each.
//! * `amount` fields are `u64`, not the design's `u128`. SOL has 2^64 lamports
//!   and the largest SPL supply at 9 decimals is far below `u64::MAX` base
//!   units; using `u64` keeps the account 16-byte-aligned-free and lets every
//!   sum use `checked_add`. See INTERFACE.md "Deviations".

use bytemuck::{Pod, Zeroable};

/// Maximum number of mints with a spend slot (design §6.1: <= 8).
pub const MAX_MINTS: usize = 8;
/// Maximum number of allowed destination accounts (design §6.1: <= 32).
pub const MAX_DESTS: usize = 32;
/// Maximum number of allowed CPI/route programs (design §6.1: closed set).
pub const MAX_PROGRAMS: usize = 8;
/// Maximum number of owner-approved route templates.
pub const MAX_ROUTES: usize = 8;
/// Maximum number of guardians (2-of-3 recovery).
pub const MAX_GUARDIANS: usize = 3;
/// Rolling window is 24 hourly buckets (design §6.1, §7.2).
pub const BUCKETS: usize = 24;
/// On-chain log anchor ring buffer: 168 hourly roots = 7 days (board note #26).
pub const LOG_RING: usize = 168;

pub const HOUR: i64 = 3_600;
pub const DAY: i64 = 86_400;
/// Mandate expiry is capped at 365 days (design §6.3).
pub const MAX_EXPIRY_SECS: i64 = 365 * DAY;
/// Guardian-driven owner rotation has a 7-day timelock (design §4.8).
pub const GUARDIAN_TIMELOCK_SECS: i64 = 7 * DAY;
/// Clock skew allowance for a registrar-issued attestation.
pub const ATTEST_FUTURE_SKEW_SECS: i64 = 300;
/// Minimum and maximum attestation freshness window.
pub const MIN_ATTEST_MAX_AGE: i64 = 60;
pub const MAX_ATTEST_MAX_AGE: i64 = 7 * DAY;

pub const MAX_CPI_DATA: usize = 24;
pub const MAX_CPI_ACCOUNTS: usize = 16;

/// No route selected in `execute`.
pub const NO_ROUTE: u16 = 0xFFFF;

// Status values. `Expired` is derived from `expires_at` and never stored:
// keeping it out of the state machine means no one has to be online at expiry.
pub const STATUS_ACTIVE: u8 = 0;
pub const STATUS_FROZEN: u8 = 1;
pub const STATUS_CLOSED: u8 = 2;

// Attestation modes.
/// Registrar mode (default): an owner-pinned registrar key signs a freshness
/// record in the `AttestationRecord` PDA. This is the P2 implementation of the
/// freshness gate. It has the same trust shape as an SAS credential issuer.
pub const ATTEST_MODE_REGISTRAR: u8 = 1;
/// Reserved for P4: read a Solana Attestation Service account (board #22).
/// Setting it is allowed and fails closed until the adapter lands.
pub const ATTEST_MODE_SAS_RESERVED: u8 = 2;

// Action kinds.
pub const KIND_TRANSFER: u8 = 0;
/// Only allowed while frozen when `policy.reduce_only_on_freeze == 1`.
pub const KIND_REDUCE_ONLY: u8 = 1;

pub type Key = [u8; 32];

/// Canonical native-SOL mint identifier used as the spend-tracker key and the
/// vault seed. The vault in P2 holds lamports, not wrapped SOL; the mint key is
/// the ledger namespace, not an SPL token account.
pub const NATIVE_MINT: solana_program::pubkey::Pubkey =
    solana_program::pubkey!("So11111111111111111111111111111111111111112");

pub const ACCOUNT_DISC_MANDATE: [u8; 8] = [113, 216, 98, 159, 185, 63, 55, 18];
pub const ACCOUNT_DISC_VAULT: [u8; 8] = [211, 8, 232, 43, 2, 152, 117, 119];
pub const ACCOUNT_DISC_TRACKER: [u8; 8] = [180, 17, 195, 180, 162, 207, 239, 205];
pub const ACCOUNT_DISC_LOG: [u8; 8] = [10, 198, 197, 33, 121, 40, 140, 253];
pub const ACCOUNT_DISC_ATTEST: [u8; 8] = [33, 137, 13, 193, 39, 232, 216, 63];

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct MintLimit {
    pub mint: Key,
    /// Maximum single-transaction outflow, base units.
    pub per_tx_max: u64,
    /// Rolling 24h cap, base units.
    pub window_cap: u64,
    /// Above this amount the owner must co-sign the same transaction. 0 = never.
    pub approval_threshold: u64,
    pub used: u8,
    pub _pad: [u8; 7],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct Destination {
    pub key: Key,
    pub used: u8,
    pub _pad: [u8; 7],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct ProgramRule {
    pub program_id: Key,
    /// The only instruction discriminator the agent may invoke on this program.
    pub discriminator: [u8; 8],
    /// Additional per-action ceiling for this route (0 = only the mint caps).
    pub max_outflow: u64,
    pub used: u8,
    pub _pad: [u8; 7],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct RouteTemplate {
    /// Canonical hash of the account metas the owner approved for this route.
    pub metas_hash: Key,
    pub program_id: Key,
    pub route_id: u16,
    pub max_slippage_bps: u16,
    pub used: u8,
    pub _pad: [u8; 3],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct Policy {
    pub mints: [MintLimit; MAX_MINTS],
    pub destinations: [Destination; MAX_DESTS],
    pub programs: [ProgramRule; MAX_PROGRAMS],
    pub routes: [RouteTemplate; MAX_ROUTES],
    /// Minimum seconds between two agent actions. 0 = off.
    pub cooldown_secs: u32,
    /// Max agent actions in a wall-clock hour. 0 = off.
    pub max_actions_per_hour: u16,
    /// UTC hour window [start, end). 0/0 = no window.
    pub hours_start: u8,
    pub hours_end: u8,
    /// Whether a freeze still permits KIND_REDUCE_ONLY.
    pub reduce_only_on_freeze: u8,
    pub _pad: [u8; 3],
    pub _tail: [u8; 4],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct AttestationPolicy {
    pub mode: u8,
    pub _pad0: [u8; 7],
    /// The only key allowed to write `AttestationRecord` (mode 1).
    pub registrar: Key,
    /// Maximum age of an attestation, seconds.
    pub max_age_secs: i64,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct Mandate {
    /// Monotonic policy version. Every owner mutation increments it; `execute`
    /// must present the current value (design §6.1, §9.3).
    pub version: u64,
    pub owner: Key,
    pub agent_signer: Key,
    /// Timelocked owner rotation (guardians / lost key). Zero = none.
    pub pending_owner: Key,
    pub owner_rotate_after: i64,
    /// compose hash the owner approved (S4 / Q14).
    pub code_hash: Key,
    /// Hash of the human-readable mandate document (IPFS/Arweave).
    pub policy_hash: Key,
    pub created_at: i64,
    /// Hard stop, independent of anyone being online (design §6.3).
    pub expires_at: i64,
    pub status: u8,
    pub bump: u8,
    pub guardian_threshold: u8,
    pub flags: u8,
    pub _pad0: [u8; 4],
    pub policy: Policy,
    pub guardians: [Key; MAX_GUARDIANS],
    pub attestation: AttestationPolicy,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct Bucket {
    /// Bucket start, unix seconds, floored to the hour.
    pub start: i64,
    pub amount: u64,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct MintSpend {
    pub mint: Key,
    pub buckets: [Bucket; BUCKETS],
    pub used: u8,
    pub _pad: [u8; 7],
}

/// Authoritative spend state (board decision #18). Updated in the same
/// instruction that moves the funds; there is no window in which money has
/// moved but the counter has not.
#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct SpendTracker {
    pub mandate: Key,
    /// Monotonic intent sequence. The program accepts only strictly larger
    /// values, so a replayed or stale intent fails (design §5.4).
    pub intent_seq: u64,
    pub last_action_ts: i64,
    /// Start of the hour used for `actions_this_hour`.
    pub window_hour_ts: i64,
    pub actions_this_hour: u16,
    pub bump: u8,
    pub _pad: [u8; 5],
    pub mints: [MintSpend; MAX_MINTS],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct Vault {
    pub mandate: Key,
    pub mint: Key,
    pub total_deposited: u64,
    pub total_withdrawn: u64,
    pub total_spent: u64,
    /// Rent-exempt minimum computed at initialize; the vault can never be
    /// drained below it, so the account (and anyone's deposited funds) survives.
    pub rent_exempt_min: u64,
    pub bump: u8,
    pub _pad: [u8; 7],
}

/// One anchored root. `slot`/`ts` are deliberately not stored: they are on the
/// transaction that wrote the root, and keeping the entry at 56 bytes keeps the
/// whole ring at 9,456 bytes, below Solana's 10,240-byte per-account growth
/// limit for a CPI-created account. See INTERFACE.md "Deviations" #11.
#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct LogEntry {
    pub root: Key,
    pub event_count: u64,
    pub first_seq: u64,
    pub last_seq: u64,
}

/// 168-entry ring buffer of hourly Merkle roots (board note #26).
///
/// `Pod` is implemented manually: `bytemuck`'s derive does not cover arrays
/// with more than 32 elements, and the ring is 168. The layout is checked by
/// the size assertions below and contains only integers and byte arrays, so
/// every bit pattern is valid and there is no padding.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct LogAnchor {
    pub mandate: Key,
    /// Total anchors ever written; strictly increasing. A lower value is a
    /// rewind attempt and is rejected.
    pub total: u64,
    /// Program-controlled ring cursor. A client can never choose the slot.
    pub next_index: u16,
    pub bump: u8,
    pub _pad: [u8; 5],
    pub entries: [LogEntry; LOG_RING],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct AttestationRecord {
    pub mandate: Key,
    pub registrar: Key,
    pub code_hash: Key,
    pub quote_sha256: Key,
    pub issued_at: i64,
    pub expires_at: i64,
    pub seq: u64,
    pub bump: u8,
    pub _pad: [u8; 7],
}

// SAFETY: LogAnchor is `repr(C)`, contains only integers, `Key` byte arrays and
// `[LogEntry; 168]` (LogEntry is itself all integers), has no padding (size is
// 56 + 168*72 = 12152, a multiple of 8), and every bit pattern is a valid value.
unsafe impl Zeroable for LogAnchor {}
unsafe impl Pod for LogAnchor {}

pub const MANDATE_SPACE: usize = 8 + core::mem::size_of::<Mandate>();
pub const VAULT_SPACE: usize = 8 + core::mem::size_of::<Vault>();
pub const TRACKER_SPACE: usize = 8 + core::mem::size_of::<SpendTracker>();
pub const LOG_SPACE: usize = 8 + core::mem::size_of::<LogAnchor>();
pub const ATTEST_SPACE: usize = 8 + core::mem::size_of::<AttestationRecord>();

// Compile-time proof that every layout is a whole number of 8-byte words, so
// zero-copy casts cannot straddle an alignment boundary.
const _: () = assert!(core::mem::size_of::<Mandate>() % 8 == 0);
const _: () = assert!(core::mem::size_of::<Vault>() % 8 == 0);
const _: () = assert!(core::mem::size_of::<SpendTracker>() % 8 == 0);
const _: () = assert!(core::mem::size_of::<LogAnchor>() % 8 == 0);
const _: () = assert!(core::mem::size_of::<AttestationRecord>() % 8 == 0);
const _: () = assert!(core::mem::size_of::<Policy>() % 8 == 0);
const _: () = assert!(core::mem::size_of::<MintLimit>() == 64);
const _: () = assert!(core::mem::size_of::<Destination>() == 40);
const _: () = assert!(core::mem::size_of::<ProgramRule>() == 56);
const _: () = assert!(core::mem::size_of::<RouteTemplate>() == 72);
const _: () = assert!(core::mem::size_of::<Bucket>() == 16);
const _: () = assert!(core::mem::size_of::<MintSpend>() == 424);
const _: () = assert!(core::mem::size_of::<LogEntry>() == 56);

#[cfg(test)]
mod layout_tests {
    use super::*;
    use core::mem::size_of;

    /// The client (JS), the IDL and this program must agree on these numbers.
    /// A change here is an interface change and must bump INTERFACE.md.
    #[test]
    fn exact_layout_sizes() {
        assert_eq!(size_of::<MintLimit>(), 64);
        assert_eq!(size_of::<Destination>(), 40);
        assert_eq!(size_of::<ProgramRule>(), 56);
        assert_eq!(size_of::<RouteTemplate>(), 72);
        assert_eq!(size_of::<Policy>(), 2832);
        assert_eq!(size_of::<Mandate>(), 3176);
        assert_eq!(size_of::<Bucket>(), 16);
        assert_eq!(size_of::<MintSpend>(), 424);
        assert_eq!(size_of::<SpendTracker>(), 3456);
        assert_eq!(size_of::<LogEntry>(), 56);
        assert_eq!(size_of::<LogAnchor>(), 9456);
        assert_eq!(size_of::<Vault>(), 104);
        assert_eq!(size_of::<AttestationRecord>(), 160);
        assert_eq!(MANDATE_SPACE, 3184);
        assert_eq!(VAULT_SPACE, 112);
        assert_eq!(TRACKER_SPACE, 3464);
        assert_eq!(LOG_SPACE, 9464);
        assert_eq!(ATTEST_SPACE, 168);
    }
}
