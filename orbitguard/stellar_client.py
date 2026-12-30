"""Stellar TESTNET execution. This module refuses mainnet by construction:
the Horizon URL and network passphrase are hard-coded to testnet, and there
is no code path that accepts a mainnet passphrase."""
from __future__ import annotations

import json
import urllib.request

from stellar_sdk import Asset, HashMemo, Keypair, Network, Server, TransactionBuilder

HORIZON_TESTNET = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"


def fund_with_friendbot(public_key: str) -> dict:
    url = f"{FRIENDBOT}/?addr={public_key}"
    # friendbot returns 403 to the default urllib user-agent
    req = urllib.request.Request(url, headers={"User-Agent": "orbitguard/0.1"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def account_exists(public_key: str) -> bool:
    try:
        Server(HORIZON_TESTNET).accounts().account_id(public_key).call()
        return True
    except Exception:
        return False


def ensure_funded(public_key: str) -> bool:
    """Returns True if friendbot funding was needed."""
    if account_exists(public_key):
        return False
    fund_with_friendbot(public_key)
    return True


def balance_xlm(public_key: str) -> str:
    acct = Server(HORIZON_TESTNET).accounts().account_id(public_key).call()
    for bal in acct["balances"]:
        if bal["asset_type"] == "native":
            return bal["balance"]
    return "0"


def pay_xlm(
    secret: str, destination: str, amount_xlm: str, memo_hash_hex: str
) -> dict:
    """Submit a native-XLM payment with MEMO_HASH = invoice hash."""
    server = Server(HORIZON_TESTNET)
    source = Keypair.from_secret(secret)
    account = server.load_account(source.public_key)
    tx = (
        TransactionBuilder(
            source_account=account,
            network_passphrase=Network.TESTNET_NETWORK_PASSPHRASE,
            base_fee=100,
        )
        .append_payment_op(
            destination=destination, amount=str(amount_xlm), asset=Asset.native()
        )
        .add_memo(HashMemo(bytes.fromhex(memo_hash_hex)))
        .set_timeout(60)
        .build()
    )
    tx.sign(source)
    tx_hash = tx.hash_hex()
    try:
        return server.submit_transaction(tx)
    except Exception:
        # A submit timeout does not mean the tx failed: the hash is known
        # before submission, so poll Horizon for it before giving up.
        import time

        for _ in range(12):
            time.sleep(5)
            try:
                found = fetch_tx(tx_hash)
                if found.get("successful"):
                    return found
            except Exception:
                continue
        raise


def fetch_tx(tx_hash: str) -> dict:
    url = f"{HORIZON_TESTNET}/transactions/{tx_hash}"
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read())
