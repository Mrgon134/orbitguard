use orbitguard_policy::{Error, OrbitGuardPolicy, OrbitGuardPolicyClient};
use soroban_sdk::testutils::{Address as _, Ledger};
use soroban_sdk::{token, Address, BytesN, Env};

const XLM: i128 = 10_000_000; // stroops per XLM
const NOW: u64 = 1_800_000_000; // fixed ledger time for tests

struct Fixture {
    env: Env,
    client: OrbitGuardPolicyClient<'static>,
    token_client: token::Client<'static>,
    vendor: Address,
    attacker: Address,
    hash: BytesN<32>,
}

fn setup() -> Fixture {
    let env = Env::default();
    env.mock_all_auths();
    env.ledger().set_timestamp(NOW);

    let admin = Address::generate(&env);
    let vendor = Address::generate(&env);
    let attacker = Address::generate(&env);

    let sac = env.register_stellar_asset_contract_v2(admin.clone());
    let token_client = token::Client::new(&env, &sac.address());
    let asset_client = token::StellarAssetClient::new(&env, &sac.address());

    let contract_id = env.register(OrbitGuardPolicy, ());
    let client = OrbitGuardPolicyClient::new(&env, &contract_id);

    // 10 XLM per-tx cap, 3 XLM daily cap.
    client.init(&admin, &(10 * XLM), &(3 * XLM), &sac.address());
    client.set_allowlist(&vendor, &true);
    asset_client.mint(&contract_id, &(100 * XLM));

    let hash = BytesN::from_array(&env, &[7u8; 32]);
    // 2.5 XLM invoice, expires one hour from NOW.
    client.register_invoice(&hash, &vendor, &(25_000_000), &(NOW + 3600));

    Fixture { env, client, token_client, vendor, attacker, hash }
}

#[test]
fn legit_invoice_pays_exactly_once() {
    let f = setup();
    f.client.pay(&f.hash, &f.vendor, &25_000_000);
    assert_eq!(f.token_client.balance(&f.vendor), 25_000_000);
    assert!(f.client.is_paid(&f.hash));
    assert_eq!(f.client.spent_on(&(NOW / 86_400)), 25_000_000);

    let err = f.client.try_pay(&f.hash, &f.vendor, &25_000_000);
    assert_eq!(err, Err(Ok(Error::AlreadyPaid)));
    assert_eq!(f.token_client.balance(&f.vendor), 25_000_000);
}

#[test]
fn payee_swap_blocked() {
    let f = setup();
    let err = f.client.try_pay(&f.hash, &f.attacker, &25_000_000);
    assert_eq!(err, Err(Ok(Error::NotAllowlisted)));
    assert_eq!(f.token_client.balance(&f.attacker), 0);
}

#[test]
fn amount_inflation_blocked() {
    let f = setup();
    let err = f.client.try_pay(&f.hash, &f.vendor, &(50 * XLM));
    assert_eq!(err, Err(Ok(Error::OverCap)));
    let err = f.client.try_pay(&f.hash, &f.vendor, &5_000_000);
    assert_eq!(err, Err(Ok(Error::InvoiceMismatch)));
    assert_eq!(f.token_client.balance(&f.vendor), 0);
}

#[test]
fn unknown_invoice_blocked() {
    let f = setup();
    let other = BytesN::from_array(&f.env, &[9u8; 32]);
    let err = f.client.try_pay(&other, &f.vendor, &25_000_000);
    assert_eq!(err, Err(Ok(Error::UnknownInvoice)));
}

#[test]
fn daily_cap_blocks_second_invoice_same_day() {
    let f = setup();
    // First invoice: 2.5 XLM of the 3 XLM daily cap. OK.
    f.client.pay(&f.hash, &f.vendor, &25_000_000);

    // Second, distinct, valid, unexpired 1 XLM invoice same day:
    // 2.5 + 1.0 > 3.0 daily cap -> blocked on-chain.
    let hash2 = BytesN::from_array(&f.env, &[8u8; 32]);
    f.client.register_invoice(&hash2, &f.vendor, &(10_000_000), &(NOW + 3600));
    let err = f.client.try_pay(&hash2, &f.vendor, &10_000_000);
    assert_eq!(err, Err(Ok(Error::OverDailyCap)));
    assert_eq!(f.token_client.balance(&f.vendor), 25_000_000);
    assert!(!f.client.is_paid(&hash2));

    // Next UTC day the same invoice (still unexpired if expiry allows)
    // would fit; here expiry is +1h so register a fresh long-lived one.
    f.env.ledger().set_timestamp(NOW + 86_400);
    let hash3 = BytesN::from_array(&f.env, &[6u8; 32]);
    f.client.register_invoice(&hash3, &f.vendor, &(10_000_000), &(NOW + 2 * 86_400));
    f.client.pay(&hash3, &f.vendor, &10_000_000);
    assert_eq!(f.token_client.balance(&f.vendor), 35_000_000);
}

#[test]
fn expired_invoice_blocked() {
    let f = setup();
    // Move ledger time past expiry (NOW + 3600).
    f.env.ledger().set_timestamp(NOW + 3601);
    let err = f.client.try_pay(&f.hash, &f.vendor, &25_000_000);
    assert_eq!(err, Err(Ok(Error::InvoiceExpired)));
    assert_eq!(f.token_client.balance(&f.vendor), 0);
    assert!(!f.client.is_paid(&f.hash));
}
