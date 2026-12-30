#![no_std]
//! OrbitGuard policy contract v2 (Soroban, Stellar testnet).
//!
//! v1 enforced on-chain with custody: allowlist, per-tx cap,
//! invoice-hash binding, replay burn. v2 closes the two rules that
//! were still off-chain only in v1:
//!   5. Daily cap: total paid per UTC day (ledger timestamp / 86400)
//!      can never exceed the admin-set daily cap.
//!   6. Invoice expiry: an invoice registered with `expires_at`
//!      (unix seconds) cannot be paid after that time.
//!
//! Anyone may call `pay` (e.g. the AI agent): the worst a caller can
//! do is trigger the exact registered payment to the exact
//! allowlisted vendor, once, before expiry, inside both caps.
//! There is no withdrawal path.

use soroban_sdk::{
    contract, contracterror, contractimpl, contracttype, symbol_short, token, Address, BytesN,
    Env,
};

const SECONDS_PER_DAY: u64 = 86_400;

#[contracterror]
#[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd, Ord)]
#[repr(u32)]
pub enum Error {
    AlreadyInitialized = 1,
    NotInitialized = 2,
    NotAllowlisted = 3,
    OverCap = 4,
    UnknownInvoice = 5,
    InvoiceMismatch = 6,
    AlreadyPaid = 7,
    InvalidAmount = 8,
    OverDailyCap = 9,
    InvoiceExpired = 10,
}

#[contracttype]
#[derive(Clone)]
pub struct Invoice {
    pub payee: Address,
    pub amount: i128,
    pub expires_at: u64, // unix seconds; pay allowed while ledger time <= expires_at
}

#[contracttype]
#[derive(Clone)]
enum DataKey {
    Admin,
    Cap,
    DailyCap,
    Token,
    Allowed(Address),
    Invoice(BytesN<32>),
    Paid(BytesN<32>),
    SpentDay(u64), // UTC day number -> stroops paid that day
}

#[contract]
pub struct OrbitGuardPolicy;

#[contractimpl]
impl OrbitGuardPolicy {
    /// One-time setup: admin (policy owner), per-tx cap and daily cap
    /// in stroops, and the token contract paid out in (native XLM SAC).
    pub fn init(
        env: Env,
        admin: Address,
        cap: i128,
        daily_cap: i128,
        token: Address,
    ) -> Result<(), Error> {
        if env.storage().instance().has(&DataKey::Admin) {
            return Err(Error::AlreadyInitialized);
        }
        if cap <= 0 || daily_cap <= 0 {
            return Err(Error::InvalidAmount);
        }
        let s = env.storage().instance();
        s.set(&DataKey::Admin, &admin);
        s.set(&DataKey::Cap, &cap);
        s.set(&DataKey::DailyCap, &daily_cap);
        s.set(&DataKey::Token, &token);
        Ok(())
    }

    /// Admin: add or remove a vendor from the allowlist.
    pub fn set_allowlist(env: Env, vendor: Address, allowed: bool) -> Result<(), Error> {
        Self::require_admin(&env)?;
        env.storage()
            .persistent()
            .set(&DataKey::Allowed(vendor), &allowed);
        Ok(())
    }

    /// Admin: register an invoice the agent may settle before
    /// `expires_at`. `invoice_hash` is SHA-256 of the canonical invoice.
    pub fn register_invoice(
        env: Env,
        invoice_hash: BytesN<32>,
        payee: Address,
        amount: i128,
        expires_at: u64,
    ) -> Result<(), Error> {
        Self::require_admin(&env)?;
        if amount <= 0 {
            return Err(Error::InvalidAmount);
        }
        env.storage().persistent().set(
            &DataKey::Invoice(invoice_hash),
            &Invoice {
                payee,
                amount,
                expires_at,
            },
        );
        Ok(())
    }

    /// Settle a registered invoice. Callable by anyone (the agent);
    /// policy decides. On success the token moves contract -> payee,
    /// the invoice hash is burned against replay, and the amount is
    /// added to today's spent total.
    pub fn pay(
        env: Env,
        invoice_hash: BytesN<32>,
        payee: Address,
        amount: i128,
    ) -> Result<(), Error> {
        let s = env.storage().instance();
        let cap: i128 = s.get(&DataKey::Cap).ok_or(Error::NotInitialized)?;
        let daily_cap: i128 = s.get(&DataKey::DailyCap).ok_or(Error::NotInitialized)?;
        let token_id: Address = s.get(&DataKey::Token).ok_or(Error::NotInitialized)?;

        if amount <= 0 {
            return Err(Error::InvalidAmount);
        }
        // Rule 1: allowlist.
        let allowed: bool = env
            .storage()
            .persistent()
            .get(&DataKey::Allowed(payee.clone()))
            .unwrap_or(false);
        if !allowed {
            return Err(Error::NotAllowlisted);
        }
        // Rule 2: per-transaction cap.
        if amount > cap {
            return Err(Error::OverCap);
        }
        // Rule 3: invoice binding (exact payee + amount for this hash).
        let invoice: Invoice = env
            .storage()
            .persistent()
            .get(&DataKey::Invoice(invoice_hash.clone()))
            .ok_or(Error::UnknownInvoice)?;
        if invoice.payee != payee || invoice.amount != amount {
            return Err(Error::InvoiceMismatch);
        }
        // Rule 4 (v2): expiry. Ledger timestamp is unix seconds.
        let now = env.ledger().timestamp();
        if now > invoice.expires_at {
            return Err(Error::InvoiceExpired);
        }
        // Rule 5: replay protection.
        if env
            .storage()
            .persistent()
            .has(&DataKey::Paid(invoice_hash.clone()))
        {
            return Err(Error::AlreadyPaid);
        }
        // Rule 6 (v2): daily cap, accounted per UTC day on-chain.
        let day = now / SECONDS_PER_DAY;
        let spent: i128 = env
            .storage()
            .persistent()
            .get(&DataKey::SpentDay(day))
            .unwrap_or(0);
        let new_spent = spent.checked_add(amount).ok_or(Error::OverDailyCap)?;
        if new_spent > daily_cap {
            return Err(Error::OverDailyCap);
        }

        // Effects before transfer: burn replay + book daily spend.
        env.storage()
            .persistent()
            .set(&DataKey::Paid(invoice_hash.clone()), &true);
        env.storage()
            .persistent()
            .set(&DataKey::SpentDay(day), &new_spent);

        token::Client::new(&env, &token_id).transfer(
            &env.current_contract_address(),
            &payee,
            &amount,
        );

        env.events().publish(
            (symbol_short!("paid"), invoice_hash),
            (payee, amount),
        );
        Ok(())
    }

    /// Read-only helpers for judges / the off-chain engine.
    pub fn is_allowlisted(env: Env, vendor: Address) -> bool {
        env.storage()
            .persistent()
            .get(&DataKey::Allowed(vendor))
            .unwrap_or(false)
    }

    pub fn is_paid(env: Env, invoice_hash: BytesN<32>) -> bool {
        env.storage().persistent().has(&DataKey::Paid(invoice_hash))
    }

    pub fn cap(env: Env) -> Result<i128, Error> {
        env.storage()
            .instance()
            .get(&DataKey::Cap)
            .ok_or(Error::NotInitialized)
    }

    pub fn daily_cap(env: Env) -> Result<i128, Error> {
        env.storage()
            .instance()
            .get(&DataKey::DailyCap)
            .ok_or(Error::NotInitialized)
    }

    /// Stroops already paid on the given UTC day number
    /// (unix timestamp / 86400).
    pub fn spent_on(env: Env, day: u64) -> i128 {
        env.storage()
            .persistent()
            .get(&DataKey::SpentDay(day))
            .unwrap_or(0)
    }

    fn require_admin(env: &Env) -> Result<(), Error> {
        let admin: Address = env
            .storage()
            .instance()
            .get(&DataKey::Admin)
            .ok_or(Error::NotInitialized)?;
        admin.require_auth();
        Ok(())
    }
}
