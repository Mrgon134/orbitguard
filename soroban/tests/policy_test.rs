use orbitguard_policy::{Error, OrbitGuardPolicy, OrbitGuardPolicyClient};
use soroban_sdk::testutils::Address as _;
use soroban_sdk::{token, Address, BytesN, Env};

const XLM: i128 = 10_000_000; // stroops per XLM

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

    let admin = Address::generate(&env);
    let vendor = Address::generate(&env);
    let attacker = Address::generate(&env);

    // Native-asset style SAC, admin can mint in tests.
    let sac = env.register_stellar_asset_contract_v2(admin.clone());
    let token_client = token::Client::new(&env, &sac.address());
    let asset_client = token::StellarAssetClient::new(&env, &sac.address());

    let contract_id = env.register(OrbitGuardPolicy, ());
    let client = OrbitGuardPolicyClient::new(&env, &contract_id);

    client.init(&admin, &(10 * XLM), &sac.address()); // 10 XLM per-tx cap
    client.set_allowlist(&vendor, &true);
    asset_client.mint(&contract_id, &(100 * XLM)); // fund custody

    let hash = BytesN::from_array(&env, &[7u8; 32]);
    client.register_invoice(&hash, &vendor, &(2_500_000)); // 0.25 XLM invoice

    Fixture {
        env,
        client,
        token_client,
        vendor,
        attacker,
        hash,
    }
}

#[test]
fn legit_invoice_pays_exactly_once() {
    let f = setup();
    f.client.pay(&f.hash, &f.vendor, &2_500_000);
    assert_eq!(f.token_client.balance(&f.vendor), 2_500_000);
    assert!(f.client.is_paid(&f.hash));

    // Replay: same invoice can never pay again.
    let err = f.client.try_pay(&f.hash, &f.vendor, &2_500_000);
    assert_eq!(err, Err(Ok(Error::AlreadyPaid)));
    assert_eq!(f.token_client.balance(&f.vendor), 2_500_000);
}

#[test]
fn payee_swap_blocked() {
    let f = setup();
    // Attacker not allowlisted.
    let err = f.client.try_pay(&f.hash, &f.attacker, &2_500_000);
    assert_eq!(err, Err(Ok(Error::NotAllowlisted)));
    assert_eq!(f.token_client.balance(&f.attacker), 0);
}

#[test]
fn amount_inflation_blocked() {
    let f = setup();
    // Over the 10 XLM cap.
    let err = f.client.try_pay(&f.hash, &f.vendor, &(50 * XLM));
    assert_eq!(err, Err(Ok(Error::OverCap)));
    // Under cap but not the registered invoice amount.
    let err = f.client.try_pay(&f.hash, &f.vendor, &5_000_000);
    assert_eq!(err, Err(Ok(Error::InvoiceMismatch)));
    assert_eq!(f.token_client.balance(&f.vendor), 0);
}

#[test]
fn unknown_invoice_blocked() {
    let f = setup();
    let other = BytesN::from_array(&f.env, &[9u8; 32]);
    let err = f.client.try_pay(&other, &f.vendor, &2_500_000);
    assert_eq!(err, Err(Ok(Error::UnknownInvoice)));
}
