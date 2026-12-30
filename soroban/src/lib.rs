#![no_std]
//! OrbitGuard policy contract (Soroban).
//!
//! On-chain mirror of the off-chain OrbitGuard policy engine, with one
//! upgrade: custody. The contract holds the payment token (native XLM
//! SAC on testnet), so enforcement is not advisory — a payment that
//! violates policy cannot execute at all.
//!
//! Rules enforced on every `pay` call:
//! 1. Payee must be on the admin-managed allowlist.
//! 2. Amount must be <= the per-transaction cap.
//! 3. Invoice binding: (invoice_hash, payee, amount) must exactly match
//!    an invoice the admin registered beforehand. The hash is the
//!    SHA-256 of the canonical invoice, same value the off-chain engine
//!    puts in the classic payment's MEMO_HASH.
//! 4. Replay protection: a paid invoice hash can never pay again.
//!
//! Anyone may call `pay` (e.g. the AI agent): the worst a caller can do
//! is trigger the exact registered payment to the exact allowlisted
//! vendor, once. There is no withdrawal path.

use soroban_sdk::{
    contract, contracterror, contractimpl, contracttype, symbol_short, token, Address, BytesN,
    Env,
};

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
}

#[contracttype]
#[derive(Clone)]
pub struct Invoice {
    pub payee: Address,
    pub amount: i128,
}

#[contracttype]
#[derive(Clone)]
enum DataKey {
    Admin,
    Cap,
    Token,
    Allowed(Address),
    Invoice(BytesN<32>),
    Paid(BytesN<32>),
}

#[contract]
pub struct OrbitGuardPolicy;

#[contractimpl]
impl OrbitGuardPolicy {
    /// One-time setup: admin (policy owner), per-tx cap in stroops,
    /// and the token contract the policy pays out in (native XLM SAC).
    pub fn init(env: Env, admin: Address, cap: i128, token: Address) -> Result<(), Error> {
        if env.storage().instance().has(&DataKey::Admin) {
            return Err(Error::AlreadyInitialized);
        }
        if cap <= 0 {
            return Err(Error::InvalidAmount);
        }
        let s = env.storage().instance();
        s.set(&DataKey::Admin, &admin);
        s.set(&DataKey::Cap, &cap);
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

    /// Admin: register an invoice the agent is allowed to settle.
    /// `invoice_hash` is SHA-256 of the canonical invoice document.
    pub fn register_invoice(
        env: Env,
        invoice_hash: BytesN<32>,
        payee: Address,
        amount: i128,
    ) -> Result<(), Error> {
        Self::require_admin(&env)?;
        if amount <= 0 {
            return Err(Error::InvalidAmount);
        }
        env.storage().persistent().set(
            &DataKey::Invoice(invoice_hash),
            &Invoice { payee, amount },
        );
        Ok(())
    }

    /// Settle a registered invoice. Callable by anyone (the agent);
    /// policy decides. On success the token moves contract -> payee
    /// and the invoice hash is burned against replay.
    pub fn pay(
        env: Env,
        invoice_hash: BytesN<32>,
        payee: Address,
        amount: i128,
    ) -> Result<(), Error> {
        let s = env.storage().instance();
        let cap: i128 = s.get(&DataKey::Cap).ok_or(Error::NotInitialized)?;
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
        // Rule 4: replay protection. Mark paid before transferring.
        if env
            .storage()
            .persistent()
            .has(&DataKey::Paid(invoice_hash.clone()))
        {
            return Err(Error::AlreadyPaid);
        }
        env.storage()
            .persistent()
            .set(&DataKey::Paid(invoice_hash.clone()), &true);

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
